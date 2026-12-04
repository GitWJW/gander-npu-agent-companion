"""Fork realtime PCM into bounded utterances; never block Gander audio forwarding."""
import asyncio
import base64
import hashlib
import math
import struct
import time
import uuid
from collections import deque

from voice import AsrNoSpeech, transcribe


class StreamingSpeechDetector:
    """Keep Silero context and recurrent state independent for each microphone."""

    frame_ms = 32
    min_voiced_ms = 160
    candidate_ms = 192

    def __init__(self):
        import numpy as np
        from faster_whisper.vad import get_vad_model

        self.np = np
        self.session = get_vad_model().session
        self.context = np.zeros(64, dtype=np.float32)
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros_like(self.h)
        self.noise_rms = .0015
        self.strong = False
        self.confidence = self.rms = 0.0

    def __call__(self, frame, active):
        audio = self.np.frombuffer(frame, dtype='<i2').astype(self.np.float32) / 32768
        samples = self.np.concatenate((self.context, audio))
        probability, self.h, self.c = self.session.run(
            None, {'input': samples[None, :], 'h': self.h, 'c': self.c}
        )
        self.context = audio[-64:]
        confidence = float(probability.item())
        rms = float(self.np.sqrt(self.np.mean(audio * audio)))
        self.confidence, self.rms = confidence, rms
        if confidence < .20 and not active:
            self.noise_rms = .98 * self.noise_rms + .02 * rms
        # Only the speculative playback pause requires strong acoustic evidence.
        # Keep the normal ASR VAD sensitive to quiet speech.
        self.strong = confidence >= .65 and rms >= max(.0035, min(.025, self.noise_rms * 1.8))
        # The lower acoustic threshold is applied only to model-hint
        # subtitle recovery, not primary task binding or playback decisions.
        return confidence >= (0.30 if active else 0.45)


class LiveVoice:
    def __init__(self, bridge, url, language='', timeout=120, threshold=.012, silence_ms=600,
                 detector=None, short_pause_ms=None, short_phrase_ms=750, context_provider=None):
        self.bridge, self.url, self.language, self.timeout = bridge, url, language, timeout
        self.threshold, self.silence_ms = threshold, silence_ms
        self.short_pause_ms = max(silence_ms, short_pause_ms or silence_ms)
        self.short_phrase_ms = short_phrase_ms
        self.detector = detector
        self.frame_ms = detector.frame_ms if detector is not None else 20
        self.min_voiced_ms = detector.min_voiced_ms if detector is not None else 240
        self.pre = deque(maxlen=640 // self.frame_ms if detector is not None else 10)
        self.context = ""
        self.context_provider = context_provider
        self.pcm = bytearray()
        self.remainder = bytearray()
        self.silent = self.voiced = 0
        self.latest = None
        self.binding_latest = None
        self.active = False
        self.segment_id = None
        self.last_packet = time.monotonic()
        self.queue = asyncio.Queue(maxsize=4)
        self.futures = set()
        self.notifications = set()
        self.interruption_candidates = []
        self.strong_ms = 0
        self.candidate_sent = False
        # Bounded in-memory PCM only. Used once by a native reply hint if
        # streaming VAD missed the preceding speech; never used to bind tasks.
        self.recent_audio = deque(maxlen=20000//self.frame_ms)
        self.last_frame_end_ms = 0
        self.last_confirmed_start_ms = 0
        self.last_primary_end_ms = 0
        self.last_model_reply_ms = 0
        self.last_model_reply_id = None
        self.capture_floor_ms = 0
        self.jobs = [asyncio.create_task(self.worker()), asyncio.create_task(self.timer())]

    def current(self):
        # Short noise does not replace preceding valid speech awaiting ASR.
        # ASR failures for valid speech remain failures, without stale fallback.
        return self.binding_latest

    def observed(self):
        return self.latest

    def feed(self, event):
        if event.get('sample_rate_hz', 16000) != 16000 or event.get('format', 'pcm16') != 'pcm16':
            raise ValueError('Live Brain requires mono 16 kHz PCM16')
        raw = base64.b64decode(event.get('audio', ''), validate=True)
        if len(raw) % 2 or len(raw) > 32000 * 5:
            raise ValueError('Invalid realtime PCM packet')
        self.last_packet = time.monotonic()
        self.remainder.extend(raw)
        confirmed = []
        packet_end_ms = time.time_ns() // 1_000_000
        frame_bytes = self.frame_ms * 32
        while len(self.remainder) >= frame_bytes:
            frame = bytes(self.remainder[:frame_bytes])
            del self.remainder[:frame_bytes]
            if self.detector is not None:
                speech = self.detector(frame, self.active)
            else:
                samples = struct.unpack('<320h', frame)
                rms = math.sqrt(sum(s*s for s in samples) / 320) / 32768
                speech = rms >= self.threshold
            frame_start_ms=max(self.last_frame_end_ms,packet_end_ms-(len(self.remainder)+frame_bytes)//32)
            self.last_frame_end_ms=frame_start_ms+self.frame_ms
            level=getattr(self.detector,'rms',None)
            if level is None:
                samples=struct.unpack('<'+'h'*(len(frame)//2),frame)
                level=math.sqrt(sum(s*s for s in samples)/len(samples))/32768
            self.recent_audio.append((frame_start_ms,frame,float(level),
                float(getattr(self.detector,'confidence',0)),float(getattr(self.detector,'noise_rms',.0015))))
            if not self.active:
                self.pre.append(frame)
                if not speech:
                    continue
                self.active = True
                self.segment_id = uuid.uuid4().hex
                self.segment_started_ms = frame_start_ms
                self.segment_language = self.language
                self.segment_context = self.context or (self.context_provider() if self.context_provider else "")
                self.latest = asyncio.get_running_loop().create_future()
                self.futures.add(self.latest)
                # Retrieve exceptions even when Gander never calls a tool.
                def completed(f):
                    self.futures.discard(f)
                    if not f.cancelled(): f.exception()
                self.latest.add_done_callback(completed)
                self.pcm = bytearray(b''.join(self.pre)); self.pre.clear()
                self.voiced = self.silent = 0
                self.strong_ms = 0
                self.candidate_sent = False
            else:
                self.pcm.extend(frame)
            previous_voiced = self.voiced
            self.voiced += self.frame_ms if speech else 0
            if previous_voiced < self.min_voiced_ms <= self.voiced:
                self.binding_latest = self.latest
                self.last_confirmed_start_ms = self.segment_started_ms
                confirmed.append((self.segment_id, self.segment_started_ms))
            strong = speech and getattr(self.detector, 'strong', False)
            self.strong_ms = self.strong_ms + self.frame_ms if strong else 0
            if (not self.candidate_sent and self.voiced >= self.min_voiced_ms
                    and self.strong_ms >= getattr(self.detector, 'candidate_ms', 192)):
                self.candidate_sent = True
                self.interruption_candidates.append((self.segment_id, self.segment_started_ms))
            self.silent = 0 if speech else self.silent + self.frame_ms
            if len(self.pcm) >= 32000 * 60:
                self.finish(error='Utterance exceeds 60 seconds; speak a shorter task')
            elif self.silent >= self.endpoint_silence_ms():
                self.finish()
        return confirmed

    def take_interruption_candidates(self):
        candidates, self.interruption_candidates = self.interruption_candidates, []
        return candidates

    def endpoint_silence_ms(self):
        return max(self.short_pause_ms, self.silence_ms) if self.voiced <= self.short_phrase_ms else self.silence_ms

    def model_started_reply(self, response_started_ms):
        """Use a new model reply as an endpoint hint after a real pause."""
        if (self.active and self.voiced > self.short_phrase_ms
                and self.silent >= 800 and response_started_ms >= self.segment_started_ms):
            self.finish()

    def note_context(self):
        """Do not interpret a worker result/receipt as microphone speech."""
        self.capture_floor_ms = time.time_ns()//1_000_000

    def model_reply_fallback(self, response_id, response_started_ms):
        """Recover a missing subtitle from recent PCM, never infer text from the reply.

        A native speak event alone is not speech evidence. Require acoustic
        evidence, exclude primary VAD turns and task-context boundaries, and
        enqueue at most one bounded observational decode per reply.
        """
        if not response_id or response_id==self.last_model_reply_id:
            return False
        floor=max(self.capture_floor_ms,self.last_model_reply_ms,response_started_ms-20000)
        self.last_model_reply_id=response_id
        self.last_model_reply_ms=response_started_ms
        if self.active:
            self.model_started_reply(response_started_ms)
            return False
        if self.last_confirmed_start_ms>=floor and self.last_confirmed_start_ms>0:
            return False
        floor=max(floor,self.last_primary_end_ms)
        if self.queue.full() or not self.recent_audio:
            return False
        rows=[row for row in self.recent_audio if floor<=row[0]<response_started_ms]
        if not rows:
            return False
        # A secondary acoustic gate independent of the primary VAD boundary.
        # Ignore stationary noise and very short clicks; use only real PCM.
        groups=[]
        for i,(_,_,rms,prob,noise) in enumerate(rows):
            weak=prob>=.12 and rms>=.0015
            energy=rms>=max(.0035,min(.025,noise*2.5))
            if not (weak or energy):
                continue
            if not groups or (i-groups[-1][-1][0])*self.frame_ms>900:
                groups.append([])
            groups[-1].append((i,weak))
        candidates=[g for g in groups if len(g)*self.frame_ms>=320
                    or sum(weak for _,weak in g)*self.frame_ms>=160]
        if not candidates:
            return False
        group=candidates[-1]
        first=max(0,group[0][0]-500//self.frame_ms)
        last=min(len(rows),group[-1][0]+1+400//self.frame_ms)
        # Bound the retry even for a long noisy scene.
        first=max(first,last-12000//self.frame_ms)
        pcm=b''.join(row[1] for row in rows[first:last])
        if not pcm:
            return False
        turn_id=uuid.uuid4().hex
        self.queue.put_nowait((None,pcm,turn_id,time.monotonic(),rows[group[0][0]][0],
            self.language,len(group)*self.frame_ms,0,'','model_hint_asr'))
        return True

    def finish(self, error=None):
        if not self.active:
            return
        future, pcm = self.latest, bytes(self.pcm)
        self.active = False; self.pcm.clear(); self.pre.clear()
        if error or self.voiced < self.min_voiced_ms:
            future.set_exception(ValueError(error or 'Speech segment too short'))
            self.notify_discard(error or 'Speech segment too short')
        else:
            try:
                self.last_primary_end_ms=self.last_frame_end_ms
                # Retain 400 ms for quiet sentence-final sounds.
                trim = max(0, self.silent - 400) * 32
                if trim: pcm = pcm[:-trim]
                self.queue.put_nowait((future, pcm, self.segment_id, time.monotonic(),
                                       self.segment_started_ms, self.segment_language, self.voiced, self.silent, self.segment_context,
                                       'live_voice_asr'))
            except asyncio.QueueFull:
                future.set_exception(ValueError('ASR queue full; wait before speaking again'))
                self.notify_discard('ASR queue full; wait before speaking again')

    def notify_discard(self, message):
        task = asyncio.create_task(self.bridge.emit(
            'speech_discarded', turn_id=self.segment_id, message=message,
            voiced_ms=self.voiced, confirmed=self.voiced >= self.min_voiced_ms,
        ))
        self.notifications.add(task)
        task.add_done_callback(self.notification_done)

    def notification_done(self, task):
        self.notifications.discard(task)
        if not task.cancelled():
            task.exception()

    async def timer(self):
        while True:
            await asyncio.sleep(.1)
            if self.active and (time.monotonic()-self.last_packet)*1000 >= self.endpoint_silence_ms():
                self.finish()

    async def worker(self):
        while True:
            future, pcm, turn_id, queued_at, speech_started_ms, language, voiced_ms, endpoint_ms, context, source = await self.queue.get()
            fallback=source=='model_hint_asr'
            try:
                started = time.monotonic()
                await self.bridge.emit('asr_started', turn_id=turn_id, speech_started_ms=speech_started_ms,
                    audio_ms=len(pcm)//32, voiced_ms=voiced_ms, endpoint_ms=endpoint_ms,
                    queue_ms=round((started-queued_at)*1000), queue_depth=self.queue.qsize(), source=source)
                result = await transcribe(self.url, pcm, language, self.timeout, return_details=True, context=context,
                    **({'recovery':True} if fallback else {}))
                text = result['text'] if isinstance(result, dict) else result
                server_timing = result.get('timing', {}) if isinstance(result, dict) else {}
                turn = self.bridge.native['TurnEnvelope'](owner_id=self.bridge.owner,
                    voice_session_id=self.bridge.owner, turn_id=turn_id, final_asr=text)
                if future is not None and not future.done(): future.set_result(turn)
                await self.bridge.emit('turn_final', turn_id=turn.turn_id, text=text,
                    speech_started_ms=speech_started_ms,
                    source=source, audio_sha256=hashlib.sha256(pcm).hexdigest(),
                    asr_ms=round((time.monotonic()-started)*1000), server_timing=server_timing,
                    endpoint_ms=endpoint_ms, queue_ms=round((started-queued_at)*1000),
                    asr_language=language,
                    asr_confidence=result.get('confidence') if isinstance(result,dict) else None,
                    audio_metrics=result.get('audio', {}) if isinstance(result, dict) else {},
                    audio_trim=result.get('trim', {}) if isinstance(result, dict) else {},
                    context_used=bool(context))
                on_transcript = getattr(self.bridge, 'on_transcript', None)
                if on_transcript is not None and not fallback:
                    await on_transcript(turn_id, pcm, text)
            except asyncio.CancelledError:
                raise
            except AsrNoSpeech as exc:
                if future is not None and not future.done(): future.set_exception(exc)
                await self.bridge.emit('subtitle_unavailable' if fallback else 'speech_discarded', turn_id=turn_id,
                    speech_started_ms=speech_started_ms, message=str(exc),
                    voiced_ms=voiced_ms, confirmed=True, asr_details=exc.details,source=source)
            except Exception as exc:
                if future is not None and not future.done(): future.set_exception(exc)
                await self.bridge.emit('subtitle_unavailable' if fallback else 'error', source=source if fallback else 'live_asr', turn_id=turn_id, message=str(exc),
                    speech_started_ms=speech_started_ms,
                    asr_details=getattr(exc,'details',None))
            finally:
                self.queue.task_done()
                self.futures.discard(future)

    async def close(self):
        jobs = [*self.jobs, *self.notifications]
        for job in jobs: job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for future in self.futures:
            if not future.done(): future.cancel()
