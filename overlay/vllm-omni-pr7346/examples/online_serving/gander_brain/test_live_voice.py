import asyncio
import base64
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from live_voice import LiveVoice
from voice import AsrNoSpeech


def packet(pcm):
    return {'audio':base64.b64encode(pcm).decode(), 'sample_rate_hz':16000,'format':'pcm16'}


class LiveVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bridge=SimpleNamespace(owner='test',emit=AsyncMock(),native={
            'TurnEnvelope':lambda **kw:SimpleNamespace(**kw)})
        self.voice=LiveVoice(self.bridge,'http://fake',silence_ms=200)

    async def asyncTearDown(self):
        await self.voice.close()

    async def test_model_reply_recovers_missed_utterance_without_task_binding_or_replay(self):
        class MissedDetector:
            frame_ms=20
            min_voiced_ms=160
            confidence=.18
            noise_rms=.0015
            strong=False
            def __call__(self,frame,active):
                return False
        await self.voice.close()
        self.voice=LiveVoice(self.bridge,'http://fake',detector=MissedDetector(),silence_ms=200)
        self.bridge.on_transcript=AsyncMock()
        with patch('live_voice.transcribe',new=AsyncMock(return_value={'text':'太平天国运动'})) as asr:
            pcm=struct.pack('<h',1800)*16000
            self.voice.feed(packet(pcm+bytes(32000)))
            self.assertIsNone(self.voice.current())
            now=self.voice.last_frame_end_ms+1
            self.assertTrue(self.voice.model_reply_fallback('reply1',now))
            self.assertFalse(self.voice.model_reply_fallback('reply1',now))
            await self.voice.queue.join()
            self.assertIsNone(self.voice.current())
            self.bridge.on_transcript.assert_not_awaited()
            self.assertTrue(asr.call_args.kwargs['recovery'])
            self.assertEqual(asr.call_args.kwargs['context'],'')
            final=next(c.kwargs for c in self.bridge.emit.call_args_list if c.args[0]=='turn_final')
            self.assertEqual(final['source'],'model_hint_asr')
            self.assertEqual(final['text'],'太平天国运动')
            self.assertFalse(self.voice.model_reply_fallback('reply2',now+1000))

    async def test_model_hint_does_not_duplicate_primary_or_create_silent_subtitle(self):
        with patch('live_voice.transcribe',new=AsyncMock(return_value='正常语音')) as asr:
            self.voice.feed(packet(struct.pack('<h',5000)*8000))
            self.voice.feed(packet(bytes(32000)))
            await self.voice.queue.join()
            now=self.voice.last_frame_end_ms+1
            self.assertFalse(self.voice.model_reply_fallback('normal',now))
            self.voice.feed(packet(bytes(32000)))
            self.assertFalse(self.voice.model_reply_fallback('silence',self.voice.last_frame_end_ms+2))
            self.assertEqual(asr.call_count,1)

    async def test_model_hint_respects_recent_runtime_context_boundary(self):
        self.voice.threshold=.9
        self.voice.feed(packet(struct.pack('<h',5000)*16000))
        self.voice.capture_floor_ms=self.voice.last_frame_end_ms+1
        self.assertFalse(self.voice.model_reply_fallback('worker_result',self.voice.last_frame_end_ms+2))

    async def test_automatic_context_is_frozen_at_utterance_start(self):
        context=['示例项目计划书']
        self.voice.context_provider=lambda:context[0]
        with patch('live_voice.transcribe',new=AsyncMock(return_value='读取文档')) as asr:
            self.voice.feed(packet(struct.pack('<h',5000)*8000))
            first=self.voice.current()
            context[0]='另一个文件'
            self.voice.feed(packet(bytes(6400)))
            await asyncio.wait_for(first,1)
            self.assertEqual(asr.await_args.kwargs['context'],'示例项目计划书')

    async def test_silence_does_not_create_turn(self):
        self.voice.feed(packet(b'\0\0'*16000))
        self.assertIsNone(self.voice.current())

    async def test_brief_pause_preserves_single_turn_and_keeps_pcm(self):
        self.voice.silence_ms = 900
        speech = struct.pack('<h', 5000) * 6400
        short_pause = bytes(320 * 55)
        with patch('live_voice.transcribe', new=AsyncMock(return_value='同一句话')) as asr:
            self.assertEqual(len(self.voice.feed(packet(speech))), 1)
            turn = self.voice.current()
            self.voice.feed(packet(short_pause))
            self.assertEqual(self.voice.feed(packet(speech)), [])
            self.assertIs(self.voice.current(), turn)
            self.voice.feed(packet(bytes(32000)))
            self.assertEqual((await asyncio.wait_for(turn, 1)).final_asr, '同一句话')
            asr.assert_awaited_once()
            self.assertIn(speech + short_pause + speech, asr.call_args.args[1])

    async def test_short_phrase_waits_for_continuation_but_full_turn_does_not(self):
        self.voice.silence_ms = 900
        self.voice.short_pause_ms = 1500
        half = struct.pack('<h', 5000) * 6400
        pause = bytes(35200)
        with patch('live_voice.transcribe', new=AsyncMock(return_value='一句完整的话')) as asr:
            self.assertEqual(len(self.voice.feed(packet(half))), 1)
            turn = self.voice.current()
            self.voice.feed(packet(pause))
            self.assertTrue(self.voice.active)
            self.assertEqual(self.voice.feed(packet(half)), [])
            self.voice.feed(packet(bytes(28800)))
            self.assertFalse(self.voice.active)
            self.assertEqual((await asyncio.wait_for(turn, 1)).final_asr, '一句完整的话')
            asr.assert_awaited_once()
            self.assertIn(half + pause + half, asr.call_args.args[1])

    async def test_utterance_future_frozen_across_next_speech(self):
        async def asr(*args, **kwargs):
            await asyncio.sleep(.02)
            return 'actual spoken task'
        with patch('live_voice.transcribe',side_effect=asr):
            self.voice.feed(packet(struct.pack('<h',5000)*8000))
            first=self.voice.current()
            self.assertFalse(first.done())
            self.voice.feed(packet(b'\0\0'*3200))
            self.voice.feed(packet(struct.pack('<h',5000)*8000))
            second=self.voice.current()
            self.assertIsNot(first,second)
            self.assertEqual((await asyncio.wait_for(first,1)).final_asr,'actual spoken task')
            self.assertFalse(second.done())

    async def test_asr_failure_no_fabricated_turn(self):
        with patch('live_voice.transcribe',side_effect=RuntimeError('ASR unavailable')):
            self.voice.feed(packet(struct.pack('<h',5000)*8000)); future=self.voice.current()
            self.voice.feed(packet(b'\0\0'*3200))
            with self.assertRaisesRegex(RuntimeError,'unavailable'): await future

    async def test_discarded_context_echo_never_reaches_transcript_or_recovery(self):
        self.bridge.on_transcript=AsyncMock()
        with patch('live_voice.transcribe',side_effect=AsrNoSpeech({'discarded_reason':'context-echo'})):
            self.voice.feed(packet(struct.pack('<h',5000)*8000))
            future=self.voice.current()
            self.voice.feed(packet(bytes(6400)))
            with self.assertRaises(AsrNoSpeech):
                await future
            await self.voice.queue.join()
        events=[call.args[0] for call in self.bridge.emit.await_args_list]
        self.assertIn('speech_discarded',events)
        self.assertNotIn('turn_final',events)
        self.bridge.on_transcript.assert_not_awaited()

    async def test_short_noise_preserves_pending_valid_task_turn(self):
        gate=asyncio.Event()
        async def asr(*args,**kwargs):
            await gate.wait()
            return 'List actual workspace files'
        with patch('live_voice.transcribe',side_effect=asr):
            self.voice.feed(packet(struct.pack('<h',5000)*8000))
            valid=self.voice.current()
            self.voice.feed(packet(b'\0\0'*3200))
            self.voice.feed(packet(struct.pack('<h',5000)*1600))  # 100 ms noise
            noise=self.voice.observed()
            self.voice.feed(packet(b'\0\0'*3200))
            self.assertIsNot(noise,valid)
            self.assertIs(self.voice.current(),valid)
            self.assertFalse(valid.done())
            self.assertIsInstance(noise.exception(),ValueError)
            gate.set()
            self.assertEqual((await valid).final_asr,'List actual workspace files')

    async def test_valid_failed_speech_does_not_fall_back_to_older_turn(self):
        with patch('live_voice.transcribe',side_effect=['old task',ValueError('no speech')]):
            self.voice.feed(packet(struct.pack('<h',5000)*8000));first=self.voice.current()
            self.voice.feed(packet(b'\0\0'*3200));await first
            self.voice.feed(packet(struct.pack('<h',5000)*8000));second=self.voice.current()
            self.voice.feed(packet(b'\0\0'*3200))
            with self.assertRaises(ValueError):await second
            self.assertIs(self.voice.current(),second)

    async def test_invalid_sample_rate_rejected(self):
        with self.assertRaises(ValueError):self.voice.feed({'sample_rate_hz':48000,'audio':''})

    async def test_model_reply_only_endpoints_after_real_pause(self):
        self.voice.silence_ms = 1200
        self.voice.short_pause_ms = 1500
        self.voice.short_phrase_ms = 1500
        speech = struct.pack('<h', 5000) * 32000
        with patch('live_voice.transcribe', new=AsyncMock(return_value='完整语句')) as asr:
            self.voice.feed(packet(speech))
            turn = self.voice.current()
            onset = self.voice.segment_started_ms
            self.voice.model_started_reply(onset + 1)
            self.assertTrue(self.voice.active)
            self.voice.feed(packet(bytes(800 * 32)))
            self.voice.model_started_reply(onset - 1)
            self.assertTrue(self.voice.active)
            self.voice.model_started_reply(onset + 1)
            self.assertFalse(self.voice.active)
            self.assertEqual((await asyncio.wait_for(turn, 1)).final_asr, '完整语句')
            asr.assert_awaited_once()

    async def test_interruption_candidate_requires_sustained_strong_speech(self):
        class Detector:
            frame_ms = 20
            min_voiced_ms = 160
            candidate_ms = 192

            def __call__(self, frame, active):
                level = struct.unpack_from('<h', frame)[0]
                self.strong = level == 5000
                return level != 0

        await self.voice.close()
        self.voice = LiveVoice(self.bridge, 'http://fake', detector=Detector(), silence_ms=200)
        weak = struct.pack('<h', 300) * 320
        strong = struct.pack('<h', 5000) * 320
        # Weak or intermittent voices can produce subtitles, but never pause playback.
        self.assertEqual(len(self.voice.feed(packet(weak * 10))), 1)
        self.assertEqual(self.voice.take_interruption_candidates(), [])
        self.voice.feed(packet((strong + weak) * 10))
        self.assertEqual(self.voice.take_interruption_candidates(), [])
        self.voice.feed(packet(strong * 10))
        self.assertEqual(len(self.voice.take_interruption_candidates()), 1)
        self.voice.feed(packet(strong * 20))
        self.assertEqual(self.voice.take_interruption_candidates(), [])

    async def test_context_is_frozen_at_utterance_start(self):
        self.voice.context = '夏朝、商朝'
        with patch('live_voice.transcribe', new=AsyncMock(return_value='夏朝')) as asr:
            self.voice.feed(packet(struct.pack('<h', 5000) * 8000))
            future = self.voice.current()
            self.voice.context = '身体健康'
            self.voice.feed(packet(bytes(32000)))
            self.assertEqual((await future).final_asr, '夏朝')
            self.assertEqual(asr.call_args.kwargs['context'], '夏朝、商朝')
