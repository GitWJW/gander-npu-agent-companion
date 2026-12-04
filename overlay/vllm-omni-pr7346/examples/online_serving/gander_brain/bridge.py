# SPDX-License-Identifier: Apache-2.0
"""One explicit task per realtime session, executed by the native lean Gateway."""
from __future__ import annotations

import asyncio
import ast
import base64
from collections import Counter
import contextlib
from functools import lru_cache
import json
import logging
import math
from pathlib import Path
import time
import uuid

from conversation_interrupt import directed_intent
from task_presentation import task_timing, spoken_delivery, speech_text
from task_intent import (incomplete_task_followup, needs_task_clarification,
    explicit_clarification_reply, existing_task_continuation, clarification_candidate,
    report_subject_conflict, generic_term_answer, task_status_question)
from voice import transcribe

LOGGER = logging.getLogger('uvicorn.error')


@lru_cache(maxsize=1)
def gander_system_instructions():
    """Read this checkout's native prompt without importing the GPU stack."""
    path = Path(__file__).parent.parents[2] / 'vllm_omni/model_executor/models/minicpmo_4_5/gander_tools.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == 'GANDER_TOOL_SYSTEM_PROMPT'
                for target in statement.targets):
            prompt = ast.literal_eval(statement.value)
            if not isinstance(prompt, str) or '<tool_call>' not in prompt:
                raise ValueError('Native Gander tool prompt is invalid: ' + str(path))
            return prompt + (
                '\n\n# 本次应用委派约定\n'
                '你是 Gander 中文实时助手。开场文字是用户的完整后台任务。'
                '查询实际文件系统需要外部执行，不能依靠猜测回答。'
                '请调用 task_start 委派给后台 Brain，name 仅为简短任务名称；每会话只创建一次。'
                '使用上面的 <tool_call> JSON 格式，不要只用口语声称已调用。'
                '工具受理不代表完成，依据后续 worker_delivery 报告进度、问题和最终结果。'
                '用户插话或问进度不应重复创建任务。询问已委派任务进度时，只依据真实的后台状态和结果回答，不能要求用户重新提供已经委派的报告内容。')
    raise ValueError('Cannot find native Gander tool prompt: ' + str(path))


class BrainBridge:
    def __init__(self, native, gateway, provider, send_backend, send_browser, directory,
                 *, ack_timeout=60, task_slate_mode='off'):
        if task_slate_mode not in {'off', 'rebuild'}:
            raise ValueError('Unsupported task slate mode: ' + task_slate_mode)
        self.native, self.gateway, self.provider = native, gateway, provider
        self.to_backend, self.to_browser = send_backend, send_browser
        self.owner = uuid.uuid4().hex
        self.handler = native['TaskToolHandler'](gateway, self.owner, provider_name=provider.name)
        self.turn = None
        self.session_id = None
        self.epoch = 0
        self.call_id = None
        self.task_ids = []
        self.seen_calls = set()
        self.jobs = set()
        self.pending = {}
        self.context_lock = asyncio.Lock()
        self.control_lock = asyncio.Lock()
        self.ack_timeout = ack_timeout
        self.task_slate_mode = task_slate_mode
        self.slate_version = 0
        self.last_slate = None
        self.retired = False
        self.ready = False
        self.session_update_sent = False
        self.deployment_instructions = ''
        self.trace_path = directory / 'bridge.jsonl'
        self.audio_packets = 0
        self.last_audio_response = None
        self.backend_events = Counter()
        self.live_voice = None
        self.used_voice_turns = set()
        self.task_calls = {}
        self.call_times = {}
        self.speaking = set()
        self.playback = {}
        self.last_output_at = 0
        self.deferred_deliveries = set()
        self.delivery_payloads = {}
        self.last_listen = {}
        self.live_request = None
        self.response_stall_seconds = 15
        self.progress_voice = False
        self.turn_calls = {}
        self.progress_pending = {}
        self.last_progress_voice = 0
        self.published_results = set()
        self.planning_calls = set()
        self.provisional_planning_calls = set()
        self.coordinator_start_lock = asyncio.Lock()
        self.coordinator_delivery_calls = {}
        self.output_serial = 0
        self.last_output_response_id = None
        self.latest_speech_turn = None
        self.response_voice_bindings = {}
        self.speech_activity = {}
        self.recovery = None
        self.pending_tool_calls = set()
        self.dispatching_calls = set()
        self.latest_response_id = None
        self.ignored_replies = set()
        self.announced_interactions = set()
        self.interaction_announced_ms = {}
        self.clarification_candidates = {}
        self.status_query_turns = set()
        self.clarification_voice_turns = set()

    def can_recover(self):
        # An outstanding tool receipt is a transaction, not spoken output.
        return not (self.pending_tool_calls or self.dispatching_calls or self.pending or (self.planning_calls-self.provisional_planning_calls))

    async def on_transcript(self, turn_id, pcm, text):
        if turn_id in self.clarification_voice_turns:
            return
        candidate = self.clarification_candidates.get(turn_id)
        if candidate and getattr(self.live_voice, 'language', None) == 'zh' and 16000 <= len(pcm) <= 8*32000:
            if not any(c.isascii() and c.isalpha() for c in text):
                self.spawn(self.alternate_clarification(candidate, pcm, text))
        if self.recovery:
            self.spawn(self.recover_live_turn(turn_id, pcm, text))

    def pending_clarifications(self):
        return [item for item in self.gateway.ledger.list_interactions(self.owner)
                if item.audience=='user' and item.state=='pending' and item.kind in {'question','choice'}
                and item.task_id in self.task_ids]

    def prepare_clarification(self, payload):
        if not self.live_voice or self.latest_speech_turn not in (None, payload.get('turn_id')):
            return None
        pending=self.pending_clarifications()
        if len(pending)!=1:
            return None
        interaction=pending[0]
        onset=payload.get('speech_started_ms')
        announced=self.interaction_announced_ms.get(interaction.interaction_id)
        if not announced or not isinstance(onset,(int,float)) or onset<announced:
            return None
        text=payload['text']
        explicit=explicit_clarification_reply(text)
        if explicit and generic_term_answer(explicit,interaction.prompt):
            explicit=None
        if not explicit and not clarification_candidate(text):
            return None
        candidate={'task_id':interaction.task_id,'interaction_id':interaction.interaction_id,
                   'turn_id':payload['turn_id'],'text':explicit or text}
        self.clarification_candidates[payload['turn_id']]=candidate
        if len(self.clarification_candidates)>128:
            self.clarification_candidates.pop(next(iter(self.clarification_candidates)))
        if explicit:
            self.used_voice_turns.add(payload['turn_id'])
            self.clarification_voice_turns.add(payload['turn_id'])
            if self.live_request and self.live_request['turn_id']==payload['turn_id']:
                self.live_request=None
        return candidate, bool(explicit)

    async def alternate_clarification(self, candidate, pcm, text):
        interaction=self.gateway.ledger.get_interaction(candidate['interaction_id'])
        if not interaction or interaction.state!='pending' or not any(
                word in interaction.prompt for word in ('名称','术语','缩写','英文','技术','name','term','acronym')):
            return
        try:
            alternative=await transcribe(self.live_voice.url, pcm, '', self.live_voice.timeout, context='')
        except Exception:
            return
        current=self.gateway.ledger.get_interaction(candidate['interaction_id'])
        if current and current.state=='pending' and alternative.strip('。！？ ')!=text.strip('。！？ '):
            await self.emit('task_reply_candidate', **candidate, alternative=alternative)

    async def recover_live_turn(self, turn_id, pcm, text):
        # Native Gander can start a new reply just after ASR final. Give it
        # priority before replaying, particularly around tool receipt units.
        await asyncio.sleep(1.2)
        if self.recovery is None or self.recovery.turn_id != turn_id:
            return
        await self.recovery.recover(turn_id, pcm, text)
        if directed_intent(text) != 'request':
            return
        await asyncio.sleep(2.0)
        async with self.recovery.lock:
            request = self.live_request
            if (not request or request['turn_id'] != turn_id or self.recovery.turn_id != turn_id
                    or self.recovery.recovered_turn == turn_id or turn_id in self.used_voice_turns
                    or not self.can_recover() or self.live_voice.active or self.speaking):
                return
            # A directed question can receive only LISTEN, including after a
            # tool call. Replay once, without cancelling background workers.
            self.recovery.recovered_turn = turn_id
            request['at'] = time.monotonic()
            await self.emit('speech_retry', turn_id=turn_id, reason='directed_no_response')
            audio = pcm + bytes(32000)
            serial = self.output_serial
            for offset in range(0, len(audio), 32000):
                if self.recovery.turn_id != turn_id or self.output_serial != serial:
                    break
                await self.recovery.send({'type': 'input_audio_buffer.append',
                    'audio': base64.b64encode(audio[offset:offset+32000]).decode('ascii'),
                    'format': 'pcm16', 'sample_rate_hz': 16000})

    def task_clock(self, task, runs=None):
        if runs is None:
            runs = self.gateway.ledger.list_runs(self.owner)
        return task_timing(task, runs)

    def task_status(self, task, runs=None, interactions=None):
        """Project actual pending user interaction separately from Worker status."""
        if interactions is None:
            interactions = self.gateway.ledger.list_interactions(self.owner)
        interaction = next((item for item in interactions
            if item.task_id == task.task_id and item.audience == 'user'
            and item.state in {'pending', 'resolving'} and not task.terminal), None)
        status = task.status
        if interaction:
            status = 'waiting_permission' if interaction.kind == 'permission' else 'waiting_user'
        return {'task_id': task.task_id, 'status': status, 'generation': task.generation,
                'name': task.name or task.title, 'objective': task.objective, 'task_kind': task.kind,
                'created_at_ms': task.created_at_ms, 'updated_at_ms': task.updated_at_ms,
                'interaction_id': interaction.interaction_id if interaction else None,
                'interaction_state': interaction.state if interaction else None,
                **self.task_clock(task, runs)}

    async def announce_interaction(self, task, state):
        interaction_id = state.get('interaction_id')
        if not interaction_id or state.get('interaction_state') != 'pending' or interaction_id in self.announced_interactions:
            return
        interaction = self.gateway.ledger.get_interaction(interaction_id)
        if not interaction or interaction.state != 'pending' or interaction.audience != 'user':
            return
        detail = {'kind': interaction.kind, 'choices': list(interaction.choices)}
        full = interaction.prompt
        payload = {'type': 'worker_delivery', 'topic': 'interaction', 'interaction': detail, 'content': full}
        self.announced_interactions.add(interaction_id)
        self.interaction_announced_ms[interaction_id]=time.time_ns()//1_000_000
        await self.emit('task_interaction', task_id=task.task_id,
            call_id=self.task_calls.get(task.task_id), generation=task.generation,
            interaction_id=interaction_id, interaction=detail, message=full,
            speech_message=spoken_delivery(payload, task)['content'])

    async def publish_result(self,task):
        key=(task.task_id,task.generation)
        if key in self.published_results:return
        contract=self.gateway.ledger.get_contract(task.task_id)
        timing=contract.body.delivery_policy.final if contract else None
        await self.emit('task_result',task_id=task.task_id,generation=task.generation,
            status=task.status, name=getattr(task,'name','') or getattr(task,'title','') or '后台任务', objective=task.objective,
            result=task.result, error=task.error,
            artifacts=[artifact.ref for artifact in self.gateway.ledger.list_artifacts(self.owner)
                       if artifact.task_id == task.task_id],
            final_delivery_timing=timing,
            **self.task_clock(task),
            message='后台实际结果已就绪；状态展示不等待语音投递')
        self.published_results.add(key)

    def progress_call(self,event):
        if event.get('turn_id'):
            return self.turn_calls.get(event['turn_id']), None
        if not event.get('thread_id'):return None,None
        for run in self.gateway.ledger.list_runs(self.owner):
            if run.backend_session_id == event.get('thread_id'):
                return self.task_calls.get(run.task_id), run.task_id
        return None, None

    async def progress_tick(self):
        queue=getattr(self.gateway,'presentation_queue',None)
        if queue is None:return
        while not queue.empty():
            event=queue.get_nowait()
            seen=getattr(self,'progress_seen',None)
            if seen is None:self.progress_seen=seen={}
            event_key=(event['kind'],event.get('thread_id'),event.get('event_id'))
            if event_key in seen:continue
            seen[event_key]=True
            if len(seen)>512:seen.pop(next(iter(seen)))
            call_id, task_id = self.progress_call(event)
            task = self.gateway.ledger.get_task(task_id) if task_id else None
            await self.emit(event['kind'], **{key:value for key,value in event.items() if key!='kind'},
                            task_id=task_id, call_id=call_id, generation=task.generation if task else None)
            if self.progress_voice and event['kind']=='coordinator_plan':
                key=event.get('turn_id') or event.get('thread_id')
                if key:self.progress_pending[key]=event
                if len(self.progress_pending)>32:self.progress_pending.pop(next(iter(self.progress_pending)))
        if (not self.progress_voice or not self.progress_pending or not self.safe_pause() or self.pending
                or self.gateway.pending_deliveries(self.owner) or time.monotonic()-self.last_progress_voice<15):return
        voice=getattr(self,'live_voice',None)
        future=voice.current() if voice else None
        if future is not None and not future.done():return
        for key,event in list(self.progress_pending.items()):
            call_id,task_id=self.progress_call(event)
            if not call_id:continue
            ids=[task_id] if task_id else [tid for tid,cid in self.task_calls.items() if cid==call_id]
            tasks=[self.gateway.ledger.get_task(tid) for tid in ids]
            if tasks and all(task and task.status in {'completed','partial','failed','cancelled'} for task in tasks):
                self.progress_pending.pop(key,None);continue
            if event['kind']=='coordinator_plan':
                text='任务协调方案：'+(event.get('summary') or '；'.join(event.get('steps',[])))
            else:text=event['message']
            self.progress_pending.pop(key,None)
            self.last_progress_voice=time.monotonic()
            await self.append_context('runtime_event',event_id='brain_progress_'+uuid.uuid4().hex,
                call_id=call_id,output={'type':'worker_delivery','topic':'activity',
                    'content':'规划进度：'+speech_text(text,180)})
            break

    async def present_progress(self):
        while True:
            await asyncio.sleep(.25)
            try:await self.progress_tick()
            except asyncio.CancelledError:raise
            except Exception as exc:self.log('progress.failed',error=str(exc))

    def task_status_summary(self):
        tasks=list(self.gateway.ledger.list_tasks(self.owner))
        tasks.sort(key=lambda t:getattr(t,'updated_at_ms',0),reverse=True)
        labels={'completed':'已完成','partial':'部分完成','failed':'执行失败','cancelled':'已取消',
                'running':'正在执行','queued':'等待执行','waiting_permission':'等待权限确认',
                'waiting_user':'等待补充信息','waiting':'等待处理'}
        parts=[]
        for task in tasks[:3]:
            state=self.task_status(task)
            item=f'{speech_text(state["name"],45)}，{labels.get(state["status"],"正在处理")}'
            if state['status'] in {'completed','partial'} and task.result:
                item+='，'+speech_text(task.result,100)
            parts.append(item.rstrip('。')+'。')
        if not tasks:return '当前没有后台任务。'
        prefix='当前没有正在执行的任务。' if all(t.terminal for t in tasks) else ''
        return prefix+' '.join(parts)

    async def report_task_status(self, turn_id):
        # Read the owner's ledger only, never create a new Worker. Wait for
        # a safe pause instead of interrupting an unrelated response.
        deadline=time.monotonic()+30
        try:
            while not self.retired and time.monotonic()<deadline:
                if turn_id not in self.status_query_turns or self.latest_speech_turn not in (None,turn_id):
                    return
                if not self.pending_tool_calls and self.safe_pause():
                    if not self.call_id:return
                    if any(d.topic=='final' for d in self.gateway.pending_deliveries(self.owner)):
                        # Pending final delivery is richer and already scheduled.
                        return
                    await self.append_context('runtime_event',event_id='brain_status_'+turn_id,
                        call_id=self.call_id,output={'type':'worker_delivery','topic':'activity',
                            'content':'用户询问任务状态。'+self.task_status_summary()})
                    await self.emit('task_status_answered',turn_id=turn_id,message='已使用后台真实任务状态回答')
                    return
                await asyncio.sleep(.15)
        finally:
            self.status_query_turns.discard(turn_id)

    async def check_live_response(self):
        request = self.live_request
        if (self.planning_calls-self.provisional_planning_calls) or not request or request['warned'] or not request.get('directed', True) or time.monotonic()-request['at'] < self.response_stall_seconds:
            return
        request['warned'] = True
        await self.emit('response_stalled', turn_id=request['turn_id'],
            message='语音已识别，但模型尚未回复或发起任务。请重说；持续无响应时重新连接会话。',
            elapsed_seconds=round(time.monotonic()-request['at']),
            last_listen=self.last_listen, pending_event_ids=list(self.pending),
            speaking=list(self.speaking), playback=self.playback)

    def safe_pause(self):
        """Native safe_pause equivalent: user quiet, model ended, playback drained."""
        if self.live_voice:
            future = self.live_voice.current() if hasattr(self.live_voice, "current") else None
            if getattr(self.live_voice, "active", False) or (future is not None and not future.done()):
                return False
        if self.live_request and time.monotonic() - self.live_request['at'] < 4.0:
            return False
        return (not self.speaking and time.monotonic()-self.last_output_at >= .35
                and all(max(p['played'],p.get('client_played',0)) + 30 >= p['sent'] for p in self.playback.values()))

    async def warmup(self):
        await self.emit('warming', message='正在预热 Brain')
        try:
            warmups = [self.provider.warmup()]
            coordinator = getattr(self.gateway, 'coordinator', None)
            if coordinator is not None:
                warmups.append(coordinator.warmup())
            await asyncio.wait_for(asyncio.gather(*warmups), 30)
            await self.emit('warmed', message='Brain 已就绪')
        except Exception as exc:
            await self.emit('warmup_failed', message=str(exc))

    def log(self, stage, **fields):
        # Curated fields only: never log raw realtime/audio/auth envelopes.
        record = {'stage': stage, 'owner': self.owner, 'model_session': self.session_id,
                  'call_id': self.call_id, 'task_ids': self.task_ids, 'epoch': self.epoch}
        for key, value in fields.items():
            text = json.dumps(value, ensure_ascii=False, default=str)
            record[key] = value if len(text) <= 1200 else text[:1200] + ' [truncated; see bridge.jsonl]'
        LOGGER.log(logging.ERROR if stage in {'error', 'context.failed'} else logging.INFO,
                   '[brain] %s', json.dumps(record, ensure_ascii=False, default=str))

    async def watch_status(self):
        previous = {}
        while True:
            await asyncio.sleep(.4)
            await self.check_live_response()
            runs = self.gateway.ledger.list_runs(self.owner)
            interactions = self.gateway.ledger.list_interactions(self.owner)
            tasks = self.gateway.ledger.list_tasks(self.owner)
            states = [self.task_status(t, runs, interactions) for t in tasks]
            for state in states:
                version=(state['status'],state['generation'],state['run_started_at_ms'],state['run_ended_at_ms'],
                         state['interaction_id'],state['interaction_state'])
                if previous.get(state['task_id']) != version:
                    previous[state['task_id']] = version
                    await self.emit('task_state', **state,
                        call_id=self.task_calls.get(state['task_id']))
                task=self.gateway.ledger.get_task(state['task_id'])
                await self.announce_interaction(task, state)
                if state['status'] in {'completed','partial','failed','cancelled'}:
                    await self.publish_result(task)
            if time.monotonic() - getattr(self, '_last_status_log', 0) < 15:
                continue
            self._last_status_log = time.monotonic()
            self.log('status', audio_packets=self.audio_packets, tasks=states,
                     backend_events=dict(self.backend_events),
                     waiting=('gander_task_start' if not self.call_id else
                              'context_confirmation' if self.pending else 'runtime_or_next_model_output'),
                     pending_event_ids=list(self.pending))

    def trace(self, direction, event):
        safe = dict(event)
        if safe.get('type') == 'brain.auth':
            safe = {'type': 'brain.auth', 'token': '[redacted]'}
        if 'audio' in safe:
            safe['audio'] = '[omitted]'
        if 'video_frames' in safe:
            safe['video_frames'] = '[omitted]'
        if 'delta' in safe and 'audio.delta' in safe.get('type', ''):
            safe['delta'] = '[omitted]'
        if isinstance(safe.get('session'), dict) and 'ref_audio' in safe['session']:
            safe['session'] = {**safe['session'], 'ref_audio': '[omitted]'}
        with self.trace_path.open('a', encoding='utf-8') as output:
            output.write(json.dumps({'time': time.time(), 'direction': direction, 'event': safe},
                ensure_ascii=False) + '\n')

    async def emit(self, kind, **payload):
        clarification=None
        if kind in {'speech_started', 'asr_started', 'turn_final','subtitle_unavailable'} and self.live_voice:
            payload['ambient_capture'] = True
        if kind == 'reply_interrupted':
            target = payload.get('response_id')
            self.speaking.discard(target)
            self.playback.pop(target, None)
            if target:self.ignored_replies.add(target)
        if kind=='speech_started':
            if self.recovery:
                self.recovery.speech_started(payload['turn_id'], payload['speech_started_ms'])
            self.latest_speech_turn=payload['turn_id']
            self.speech_activity[payload['turn_id']]=(self.output_serial,self.latest_response_id)
            if len(self.speech_activity)>128:self.speech_activity.pop(next(iter(self.speech_activity)))
        if kind == 'speech_discarded':
            self.speech_activity.pop(payload.get('turn_id'), None)
            if self.live_request and self.live_request['turn_id'] == payload.get('turn_id'):
                self.live_request = None
        if kind == 'turn_final' and payload.get('source')!='model_hint_asr' and str(payload.get('text') or '').strip():
            turn_id=payload['turn_id']
            baseline,old_response=self.speech_activity.pop(turn_id,(self.output_serial,self.latest_response_id))
            # Old streaming audio can continue while the user is speaking. It
            # is not a reply to that turn. Never let late ASR replace a newer turn.
            answered=(baseline!=self.output_serial and
                      (old_response is None or self.last_output_response_id!=old_response))
            if self.latest_speech_turn in (None,turn_id):
                self.live_request = (None if answered or turn_id in self.used_voice_turns else
                    {'turn_id':turn_id,'at':time.monotonic(),'warned':False,
                     'old_response_id':old_response,'directed':directed_intent(payload['text'])=='request'})
            if (self.live_voice and self.call_id and turn_id not in self.used_voice_turns
                and self.latest_speech_turn in (None,turn_id) and task_status_question(payload['text'])):
                self.used_voice_turns.add(turn_id)
                self.status_query_turns.add(turn_id)
                self.live_request=None
                self.spawn(self.report_task_status(turn_id))
            else:
                clarification=self.prepare_clarification(payload)
        event = {'type': 'brain.' + kind, **payload}
        self.trace('bridge', event)
        self.log(kind, **payload)
        await self.to_browser(event)
        if clarification:
            candidate, explicit=clarification
            await self.emit('task_reply_candidate', **candidate)
            if explicit:
                self.spawn(self.control({'action':'reply', **candidate}, voice_turn=candidate['turn_id']))

    def spawn(self, coro):
        async def guarded():
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.emit('error', message=str(exc))
        job = asyncio.create_task(guarded())
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)

    async def client(self, event):
        self.trace('client', event)
        kind = event.get('type')
        if kind == 'brain.bind':
            text = event.get('text')
            if self.turn is not None or self.ready or self.session_update_sent:
                raise ValueError('Task binding is immutable; start a new session')
            if not isinstance(text, str) or not text.strip() or len(text) > 8000:
                raise ValueError('Provide an explicit task between 1 and 8000 characters')
            self.turn = self.native['TurnEnvelope'](owner_id=self.owner,
                voice_session_id=self.owner, turn_id=uuid.uuid4().hex, final_asr=text.strip())
            await self.emit('bound', text=self.turn.final_asr,
                source=event.get('source', 'explicit_text'),
                transcript_id=event.get('transcript_id'), audio_sha256=event.get('audio_sha256'))
            return
        if kind == 'brain.control':
            self.spawn(self.control(event))
            return
        if kind == 'session.update':
            if self.turn is None and self.live_voice is None:
                raise ValueError('brain.bind must precede session.update')
            if self.ready or self.session_update_sent:
                raise ValueError('Session updates are not supported in this MVP')
            session = dict(event.get('session') or {})
            session['tools'] = (list(self.native['TASK_TOOL_SCHEMAS']) if self.live_voice
                                else [self.native['TASK_START_SCHEMA']])
            session['tool_choice'] = 'auto'
            session['initial_user_text'] = self.turn.final_asr if self.turn else ''
            session['instructions'] = gander_system_instructions()
            if self.live_voice:
                # Retain native tool grammar but remove the opening-task-only contract.
                session['instructions'] = session['instructions'].split('\n\n# 本次应用委派约定')[0] + (
                    '\n普通聊天直接回答；只有用户明确要求实际后台操作时才调用任务工具。'
                    '任务名仅为标签，网关绑定当前语音指令。任务执行不妨碍继续聊天。'
                    '受理后简短确认；收到后台结果时在自然停顿简短口语汇报。'
                    '收到后台问题后，清晰的答复必须通过 task_send 继续原任务，不能仅口头确认。'
                    '如无法确定术语，提示用户在原任务卡片修改并确认，或说任务确认加准确名称；不要猜测或新建重复任务。'
                    '权限只说用途并询问是否允许；不要念脚本、表格符号或链接。')
            session['instructions']+=self.deployment_instructions
            session['overlap_policy'] = 'listen_only'
            session['playback_commit_policy'] = 'ack_only'
            session['turn_detection'] = None
            session['extra_body'] = {'force_listen_count': 0, 'auto_response': True,
                                     'gander_task_slate': ('当前没有后台任务。'
                                         if self.task_slate_mode == 'rebuild' else '')}
            self.session_update_sent=True
            try:await self.to_backend({**event, 'session': session})
            except BaseException:
                self.session_update_sent=False
                raise
            self.log('session.update_sent', tool='task_start', tool_choice='auto',
                     prompt='native_gander_tool_prompt_plus_delegation',
                     task_slate_mode=self.task_slate_mode,
                     initial_user_text_chars=len(session['initial_user_text']))
            return
        if kind == 'response.cancel' and self.live_voice:
            target = event.get('response_id')
            if self.can_recover() and target and target == self.latest_response_id:
                self.speaking.discard(target)
                self.playback.pop(target, None)
                await self.to_backend(event)
            return
        if kind in {'response.cancel', 'barge_in', 'input_audio_buffer.clear', 'output_audio_buffer.clear'}:
            raise ValueError('Unsupported conversation control; use brain.control to cancel a task')
        if kind not in {'input_audio_buffer.append', 'playback.ack', 'session.heartbeat',
                        'session.close', 'input.context.get'}:
            raise ValueError('Unsupported client event: ' + str(kind))
        if kind == 'input_audio_buffer.append':
            self.audio_packets += 1
            if self.audio_packets == 1:
                self.log('audio.input_started')
        if kind == 'playback.ack':
            value=event.get('played_ms',event.get('committed_ms',0))
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
                raise ValueError('Playback cursor must be a finite nonnegative number')
            target = event.get('response_id')
            if target in self.playback:
                self.playback[target]['client_played'] = max(self.playback[target].get('client_played',0), value)
        await self.to_backend(event)

    async def server(self, event):
        if self.recovery:
            self.recovery.observe(event)
        self.trace('server', event)
        self.backend_events[event['type']] += 1
        if event['type'] == 'response.listen':
            listen = {key: event.get(key) for key in
                      ('reason', 'model_listen', 'buffering', 'listen_source', 'epoch')}
            if listen != self.last_listen:
                self.last_listen = listen
                self.log('model.listen_state', **listen)
        if event['type'] in {'response.audio.delta', 'response.output_audio.delta',
                              'response.audio_transcript.delta', 'response.output_audio_transcript.delta',
                              'response.text.delta', 'response.output_text.delta'}:
            output_id=event.get('response_id') or (event.get('response') or {}).get('id')
            if (output_id not in self.ignored_replies and
                    (not self.latest_response_id or not output_id or output_id==self.latest_response_id)):
                self.output_serial+=1
                self.last_output_response_id=output_id
                if self.live_request and (not self.live_request.get('old_response_id') or
                                          output_id!=self.live_request['old_response_id']):
                    self.live_request = None
        inner = event.get('event') or event
        reason = ((event.get('response') or {}).get('status_details') or {}).get('reason')
        metadata = (event.get('response') or {}).get('metadata') or event.get('metadata') or {}
        next_epoch = inner.get('epoch', metadata.get('epoch', (metadata.get('duplex_event') or {}).get('epoch')))
        if isinstance(next_epoch, int) and next_epoch > self.epoch:
            if event['type'].endswith('input.context.replaced') or reason == 'context_replaced':
                self.epoch = next_epoch
            else:
                self.epoch = next_epoch
                if self.live_voice:
                    await self.emit('conversation_advanced', epoch=self.epoch,
                        message='对话已切换，后台任务及完成通知继续保留')
                else:
                    self.retired = True
                    await self.emit('error', message='Model epoch invalidated call; result stays in UI/ledger. Reopen session.')
        response_id = event.get('response_id') or (event.get('response') or {}).get('id')
        if (event['type']=='response.speak' and self.live_voice
                and hasattr(self.live_voice,'model_reply_fallback')
                and response_id not in self.ignored_replies):
            if self.live_voice.model_reply_fallback(response_id,time.time_ns()//1_000_000):
                # Observational recovery must not bind a subsequent tool to
                # the last (unrelated) primary transcript.
                self.response_voice_bindings[response_id]=None
                await self.emit('subtitle_recovery_queued',response_id=response_id,
                                message='常规分段未检测到语音，尝试补写现场字幕')
        if event['type'] == 'response.created' and response_id:
            if self.live_voice and hasattr(self.live_voice, 'current'):
                future=(self.live_voice.observed() if self.live_voice.active else self.live_voice.current())
                self.response_voice_bindings[response_id]=future
                if len(self.response_voice_bindings)>64:
                    self.response_voice_bindings.pop(next(iter(self.response_voice_bindings)))
            self.latest_response_id = response_id
            # Browser playback is latest-response-only in this console.
            self.speaking.intersection_update({response_id})
            self.playback = {rid: cursor for rid, cursor in self.playback.items() if rid == response_id}
            self.speaking.add(response_id)
            self.last_output_at = time.monotonic()
        if event['type']=='playback.acknowledged':
            playback=inner.get('playback') or {}
            target=inner.get('response_id') or playback.get('response_id')
            if not target and str(inner.get('item_id','')).startswith('item_'):
                target=inner['item_id'][5:]
            committed=inner.get('committed_ms')
            if target in self.playback and isinstance(committed,(int,float)) and not isinstance(committed,bool) and math.isfinite(committed):
                self.playback[target]['played']=max(self.playback[target]['played'],max(0,committed))
        current_reply = response_id and response_id not in self.ignored_replies and (
            self.latest_response_id is None or response_id == self.latest_response_id)
        if current_reply and event['type'] in {'response.speak', 'response.audio.delta',
                'response.output_audio.delta', 'response.audio_transcript.delta',
                'response.output_audio_transcript.delta', 'response.text.delta', 'response.output_text.delta'}:
            self.speaking.add(response_id); self.last_output_at = time.monotonic()
        if current_reply and event['type'] in {'response.audio.delta', 'response.output_audio.delta'}:
            entry = self.playback.setdefault(response_id, {'sent': 0, 'played': 0})
            try:
                audio = base64.b64decode(event.get('delta') or event.get('audio') or '')
                entry['sent'] += len(audio) / (2 * float(event.get('sample_rate_hz') or 24000)) * 1000
            except (ValueError, TypeError):
                pass
        if event['type'] == 'response.done' and response_id:
            self.speaking.discard(response_id)
            if (event.get('response') or {}).get('status') == 'cancelled':
                self.playback.pop(response_id, None)
                self.ignored_replies.add(response_id)
            playback = metadata.get('playback') or (metadata.get('duplex_event') or {}).get('playback') or {}
            if response_id in self.playback and isinstance(playback.get('sent_ms'), (int, float)):
                self.playback[response_id]['sent'] = playback['sent_ms']
        if event['type'] == 'output_audio_buffer.cleared':
            if response_id:
                self.speaking.discard(response_id);self.playback.pop(response_id,None)
                self.ignored_replies.add(response_id)
            else:
                self.speaking.clear(); self.playback.clear()
        if event['type'] == 'session.created':
            self.session_id = event['session']['id']
            self.ready = True
            self.log('session.created')
            self.spawn(self.deliveries())
            self.spawn(self.watch_status())
            self.spawn(self.warmup())
            self.spawn(self.present_progress())
        if event['type'] == 'session.updated':
            self.log('session.updated')
        if event['type'] in {'response.created', 'response.listen', 'response.speak',
                             'response.function_call_arguments.delta'} and self.backend_events[event['type']] == 1:
            self.log('model.event_first', event_type=event['type'])
        if event['type'] == 'response.done':
            response = event.get('response') or {}
            self.log('model.response_done', response_id=response.get('id'), status=response.get('status'),
                     status_details=response.get('status_details'),
                     output_types=[item.get('type') for item in (response.get('output') or [])])
        if event['type'].endswith('audio.delta'):
            response_id = event.get('response_id') or 'unknown'
            if response_id != self.last_audio_response:
                self.last_audio_response = response_id
                self.log('audio.output_started', response_id=response_id)
        item=event.get('item') or {}
        if event['type'] == 'response.output_item.done' and isinstance(item,dict) and item.get('type') == 'function_call':
            item = event['item']
            if not isinstance(item.get('call_id'),str) or not item['call_id']:
                await self.emit('error',source='task_tool',message='Model function call is missing call_id')
                return
            if item.get('call_id') not in self.seen_calls:
                self.seen_calls.add(item.get('call_id'))
                if self.live_voice and response_id in self.response_voice_bindings:
                    future=self.response_voice_bindings[response_id]
                else:
                    future = ((self.live_voice.observed() if self.live_voice.active else self.live_voice.current())
                              if self.live_voice else None)
                self.pending_tool_calls.add(item['call_id'])
                self.dispatching_calls.add(item['call_id'])
                self.call_times[item['call_id']] = time.monotonic()
                try:
                    args = json.loads(item.get('arguments', '{}'))
                except (ValueError, TypeError):
                    args = {}
                if not isinstance(args, dict): args = {}
                display_name=args.get('name') or args.get('task') or item.get('name')
                if self.live_voice and item.get('name')=='task_start' and '调研报告' in str(display_name):
                    display_name='调研报告（语音待确认）'
                await self.emit('task_detected', call_id=item['call_id'], tool=item.get('name'),
                    name=display_name,
                    message='已收到任务，正在确认完整语音指令' if self.live_voice else '已收到任务，准备提交 Brain')
                self.spawn(self.dispatch_call(item, future))
        if event['type'].endswith(('input.context.applied', 'input.context.replaced')):
            event_id = str(inner.get('event_id') or '')
            if event_id.startswith('item_result_'):
                self.pending_tool_calls.discard(event_id.removeprefix('item_result_'))
            future = self.pending.get(inner.get('event_id'))
            if future and not future.done():
                future.set_result(inner)
        if event['type'] == 'error':
            error = event.get('error')
            self.log('error', source='vllm_backend', error=error)
            event_id = error.get('event_id') if isinstance(error, dict) else event.get('event_id')
            if isinstance(event_id, str) and event_id.startswith('item_result_'):
                self.pending_tool_calls.discard(event_id.removeprefix('item_result_'))
            future = self.pending.get(event_id)
            if future and not future.done():
                future.set_exception(RuntimeError(str(error)))

    async def dispatch_call(self, item, future):
        try:
            await self.start_call(item, future)
        finally:
            self.dispatching_calls.discard(item['call_id'])

    async def send_tool_receipt(self, call_id, output):
        if self.live_voice and hasattr(self.live_voice,'note_context'):
            self.live_voice.note_context()
        await self.to_backend({'type': 'conversation.item.create', 'item': {
            'id': 'item_result_' + call_id, 'type': 'function_call_output',
            'call_id': call_id, 'output': json.dumps(output, ensure_ascii=False)}})

    async def start_coordinator_call(self, item, turn, asr_wait_ms):
        """Release the front-brain tool transaction before the native planner runs.

        The native planner still validates and creates exactly one main task.
        The provisional receipt never claims that a Worker has started; the
        final native receipt is a separate UI event, not a second tool output.
        """
        call_id=item['call_id']
        async with self.control_lock:
            try:
                validated=self.handler.validate_native_tool_call({
                    'name':item['name'],'arguments':json.loads(item.get('arguments','{}'))})
                if turn.turn_id in self.used_voice_turns:
                    raise ValueError('Speech turn already consumed')
            except Exception as exc:
                await self.send_tool_receipt(call_id,{'status':'rejected','reason':str(exc)})
                await self.emit('error',source='voice_binding',call_id=call_id,message=str(exc))
                return
            arguments=validated['arguments']
            self.used_voice_turns.add(turn.turn_id)
            self.turn_calls[turn.turn_id]=call_id
            self.planning_calls.add(call_id)
            self.provisional_planning_calls.add(call_id)
            self.call_id=call_id
            if self.live_request and self.live_request['turn_id']==turn.turn_id:
                self.live_request=None
            await self.emit('model_call',call_id=call_id,name=item['name'],arguments=arguments)
            await self.emit('planning',call_id=call_id,turn_id=turn.turn_id,
                            objective=turn.final_asr,asr_wait_ms=asr_wait_ms,
                            message='语音已确认，正在规划任务')
            try:
                await self.send_tool_receipt(call_id,{'status':'pending','task_ids':[],
                    'content':'任务已进入规划，尚未开始执行。'})
            except BaseException:
                self.planning_calls.discard(call_id)
                self.provisional_planning_calls.discard(call_id)
                raise
            # pending_tool_calls still fences any hard cancellation until the
            # provisional receipt is actually committed by the model backend.
            self.dispatching_calls.discard(call_id)
        started=time.monotonic()
        try:
            # The native ledger has one pending coordination job per owner.
            # Serialize native task_start requests, but not existing Worker
            # delivery, task control, or microphone/audio forwarding.
            async with self.coordinator_start_lock:
                try:
                    receipt=await self.handler.handle_native_tool_call(item['name'],arguments,turn)
                except Exception as exc:
                    receipt={'status':'failed','task_ids':[],'reason':str(exc)}
                ids=list(receipt.get('task_ids',[]))
                async with self.control_lock:
                    self.task_ids=list(dict.fromkeys(self.task_ids+ids))
                    for task_id in ids:
                        self.task_calls[task_id]=call_id
                    if ids:
                        self.turn_calls[turn.turn_id]=call_id
                    else:
                        # Native coordinator rejection can enqueue a final
                        # notice without a task id or terminal worker status.
                        notices=[d for d in self.gateway.pending_deliveries(self.owner)
                                 if d.task_id is None and d.delivery_id not in self.coordinator_delivery_calls]
                        for notice in notices:
                            self.coordinator_delivery_calls[notice.delivery_id]=call_id
                        if not notices:
                            self.spawn(self.coordinator_failure_notice(call_id,arguments.get('name','后台任务')))
                await self.emit('accepted',call_id=call_id,receipt=receipt,workspace=self.provider.config.cwd,
                                turn_id=turn.turn_id,objective=turn.final_asr,asr_wait_ms=asr_wait_ms,
                                task_dispatch_ms=round((time.monotonic()-started)*1000),
                                coordinator_planning_ms=round((time.monotonic()-started)*1000))
        finally:
            self.planning_calls.discard(call_id)
            self.provisional_planning_calls.discard(call_id)

    async def coordinator_failure_notice(self,call_id,name):
        deadline=time.monotonic()+90
        while not self.retired and time.monotonic()<deadline:
            if self.safe_pause() and not self.pending_tool_calls:
                await self.append_context('runtime_event',event_id='brain_plan_failure_'+call_id,
                    call_id=call_id,output={'type':'worker_delivery','task_name':name,'topic':'final',
                        'status':'failed','content':'后台任务未能完成规划，没有开始执行。'})
                return
            await asyncio.sleep(.2)

    async def start_call(self, item, voice_future=None):
        binding_started = time.monotonic()
        turn = self.turn
        if self.live_voice:
            try:
                if voice_future is None:
                    raise ValueError('No current user speech for this task call')
                await self.emit('turn_waiting', call_id=item['call_id'])
                turn = await asyncio.wait_for(asyncio.shield(voice_future), self.live_voice.timeout + 65)
                if task_status_question(turn.final_asr) and self.call_id:
                    self.used_voice_turns.add(turn.turn_id)
                    self.status_query_turns.discard(turn.turn_id)
                    self.live_request=None
                    await self.send_tool_receipt(item['call_id'],{'status':'ok','content':self.task_status_summary(),'task_ids':[]})
                    await self.emit('task_status_answered',turn_id=turn.turn_id,message='已使用后台真实任务状态回答')
                    return
                if turn.turn_id in self.used_voice_turns:
                    if turn.turn_id in self.clarification_voice_turns:
                        await self.send_tool_receipt(item['call_id'], {'status':'pending',
                            'content':'该补充已进入原任务确认流程，请等待实际回执，不要新建任务。'})
                        await self.emit('task_ignored',call_id=item['call_id'],turn_id=turn.turn_id,
                                        message='补充信息已绑定原任务')
                        return
                    raise ValueError('This speech turn already consumed a task action')
                if item.get('name') not in {'task_start', 'task_send', 'task_resolve'}:
                    raise ValueError('Unsupported task tool')
                if item['name']=='task_start' and self.pending_clarifications() and existing_task_continuation(turn.final_asr):
                    self.used_voice_turns.add(turn.turn_id)
                    if self.live_request and self.live_request['turn_id']==turn.turn_id:self.live_request=None
                    await self.send_tool_receipt(item['call_id'], {'status':'rejected',
                        'reason':'原任务仍在等待补充信息，请用户在原任务卡片填写准确名称，或说任务确认加具体答案。不要新建重复任务。'})
                    await self.emit('task_ignored',call_id=item['call_id'],turn_id=turn.turn_id,
                                    message='原任务仍等待补充，请明确回答后继续')
                    return
                if item['name']=='task_send':
                    candidate=self.clarification_candidates.get(turn.turn_id)
                    interaction=self.gateway.ledger.get_interaction(candidate['interaction_id']) if candidate else None
                    if interaction and interaction.state=='pending' and generic_term_answer(turn.final_asr,interaction.prompt):
                        self.used_voice_turns.add(turn.turn_id)
                        await self.send_tool_receipt(item['call_id'], {'status':'rejected',
                            'reason':'补充语音仍未包含准确名称，请用户修正任务卡片中的文字，或说出完整英文名称。'})
                        await self.emit('task_ignored',call_id=item['call_id'],turn_id=turn.turn_id,
                                        message='请补充准确术语，原任务保持等待')
                        return
                if item['name']=='task_start':
                    arguments=json.loads(item.get('arguments','{}'))
                    if report_subject_conflict(turn.final_asr, arguments.get('name','')):
                        arguments={**arguments,'name':'技术调研报告（主题待确认）'}
                        item={**item,'arguments':json.dumps(arguments,ensure_ascii=False)}
                        await self.emit('task_topic_uncertain',call_id=item['call_id'],
                            name=arguments['name'],message='语音转写与任务主题不一致，请先确认准确术语')
                ambiguous_start = item['name']=='task_start' and needs_task_clarification(
                        turn.final_asr, json.loads(item.get('arguments','{}')).get('name',''))
                ambiguous_followup = (item['name']=='task_send'
                    and incomplete_task_followup(turn.final_asr)
                    and not any(interaction.state == 'pending' and interaction.kind != 'permission'
                                for interaction in self.gateway.ledger.list_interactions(self.owner)))
                if ambiguous_start or ambiguous_followup:
                    self.used_voice_turns.add(turn.turn_id)
                    if self.live_request and self.live_request['turn_id']==turn.turn_id:
                        self.live_request=None
                    await self.send_tool_receipt(item['call_id'], {'status':'rejected',
                        'reason': ('当前语音指令不完整，请简短询问用户具体要执行什么操作。'
                                   if ambiguous_followup else
                                   '当前语音未确认后台操作。普通聊天请直接回答；若需要执行任务，请简短询问具体目标。')})
                    await self.emit('task_ignored',call_id=item['call_id'],turn_id=turn.turn_id,
                                    message='未确认后台任务意图，继续自然对话')
                    return
            except Exception as exc:
                await self.send_tool_receipt(item['call_id'], {'status': 'rejected', 'reason': str(exc)})
                await self.emit('error', source='voice_binding', call_id=item['call_id'], message=str(exc))
                return
        asr_wait_ms = round((time.monotonic()-binding_started)*1000)
        if self.live_voice and getattr(self.gateway,'mode','lean')=='coordinator' and item['name']=='task_start':
            await self.start_coordinator_call(item, turn, asr_wait_ms)
            return
        async with self.control_lock:
            if self.live_voice and turn.turn_id in self.used_voice_turns:
                await self.send_tool_receipt(item['call_id'], {'status': 'rejected', 'reason': 'Speech turn already consumed'})
                await self.emit('error', source='voice_binding', call_id=item['call_id'],
                                message='Speech turn already consumed')
                return
            if turn is None or (not self.live_voice and item.get('name') != 'task_start'):
                raise ValueError('Unbound or unsupported model task call')
            if self.call_id and not self.live_voice:
                self.log('call.rejected', rejected_call_id=item['call_id'], reason='one_task_per_session')
                await self.send_tool_receipt(item['call_id'], {'status': 'rejected', 'reason': 'one_task_per_session'})
                return
            try:
                arguments = json.loads(item.get('arguments', '{}'))
                await self.emit('model_call', call_id=item['call_id'], name=item['name'], arguments=arguments)
                if self.live_voice:
                    self.used_voice_turns.add(turn.turn_id)
                dispatch_started = time.monotonic()
                self.planning_calls.add(item['call_id'])
                if getattr(self.gateway,'mode','lean') == 'coordinator' and item['name']=='task_start':
                    await self.emit('planning',call_id=item['call_id'],turn_id=turn.turn_id,
                        message='语音已确认，正在规划任务',asr_wait_ms=asr_wait_ms)
                try:
                    candidate=self.clarification_candidates.get(turn.turn_id)
                    if self.live_voice and item['name']=='task_send' and arguments.get('lane')=='main' and candidate:
                        target=self.gateway.ledger.get_task(candidate['task_id'])
                        ref=arguments.get('task')
                        if target and (not ref or ref in {target.task_id,target.name,target.title}):
                            result=await self.gateway.task_send('main',owner_id=self.owner,turn=turn,
                                ref=ref,expected_task_id=candidate['task_id'],
                                expected_interaction_id=candidate['interaction_id'])
                            receipt=self.native['control_tool_response'](result)
                        else:
                            receipt={'status':'invalid_action','reason':'no_pending_interaction','task_ids':[]}
                    else:
                        receipt = await self.handler.handle_native_tool_call(item['name'], arguments, turn)
                finally:
                    self.planning_calls.discard(item['call_id'])
                    if self.live_request and self.live_request['turn_id']==turn.turn_id:
                        self.live_request=None
                dispatch_ms = round((time.monotonic()-dispatch_started)*1000)
            except Exception as exc:
                await self.send_tool_receipt(item['call_id'], {'status': 'failed', 'reason': str(exc)})
                await self.emit('error', source='task_tool', call_id=item['call_id'], message=str(exc))
                return
            ids = list(receipt.get('task_ids', []))
            self.task_ids = list(dict.fromkeys(self.task_ids + ids))
            for task_id in ids:
                if item['name'] == 'task_start' or task_id not in self.task_calls:
                    self.task_calls[task_id] = item['call_id']
            self.call_id = item['call_id']
            if ids:self.turn_calls[turn.turn_id]=self.call_id
            await self.send_tool_receipt(item['call_id'], receipt)
            await self.emit('accepted', call_id=self.call_id, receipt=receipt,
                            workspace=self.provider.config.cwd, turn_id=turn.turn_id,
                            objective=turn.final_asr,
                            asr_wait_ms=asr_wait_ms, task_dispatch_ms=dispatch_ms,
                            detection_to_accept_ms=round(1000*(time.monotonic()-self.call_times.get(
                                self.call_id,time.monotonic()))))

    async def append_context(self, kind, *, event_id=None, **payload):
        async with self.context_lock:
            if self.retired:
                raise RuntimeError('Model call retired; context injection stopped')
            event_id = event_id or uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            self.pending[event_id] = future
            context = {'kind': kind, 'epoch': self.epoch, 'event_id': event_id, **payload}
            event = {'type': 'input.context.append', 'event_id': event_id, 'context': context}
            self.trace('runtime_to_model', event)
            try:
                self.log('context.sent', kind=kind, event_id=event_id)
                if kind=='runtime_event' and self.live_voice and hasattr(self.live_voice,'note_context'):
                    self.live_voice.note_context()
                await self.to_backend(event)
                receipt = await asyncio.wait_for(future, self.ack_timeout)
                self.log('context.confirmed', kind=kind, event_id=event_id)
                return receipt
            except Exception as exc:
                self.log('context.failed', kind=kind, event_id=event_id,
                         error=f'{type(exc).__name__}: {exc}', timeout_seconds=self.ack_timeout)
                raise
            finally:
                self.pending.pop(event_id, None)

    async def sync_slate(self):
        if self.task_slate_mode == 'off':
            self.log('slate.skipped', reason='lean_append_only; final results use runtime_event')
            return
        slate = self.handler.system_prompt_slate()
        # Bounded summary; full task state remains in SQLite/UI.
        slate = slate[:160]
        if slate != self.last_slate:
            version = self.slate_version + 1
            await self.append_context('task_slate', version=version, slate=slate)
            self.slate_version, self.last_slate = version, slate

    async def deliveries(self):
        while True:
            await asyncio.sleep(.1)
            if not self.call_id or self.pending_tool_calls:
                continue
            pending = self.gateway.pending_deliveries(self.owner)
            if pending and self.planning_calls:
                first=pending[0]
                if (first.task_id and first.task_id not in self.task_calls) or (
                    first.task_id is None and first.delivery_id not in self.coordinator_delivery_calls):
                    continue
            if pending and pending[0].timing != 'interrupt' and not self.safe_pause():
                first = pending[0]
                if first.delivery_id not in self.deferred_deliveries:
                    self.deferred_deliveries.add(first.delivery_id)
                    task = self.gateway.ledger.get_task(first.task_id) if first.task_id else None
                    if task:
                        await self.emit('task_snapshot', **self.task_status(task),
                            result=task.result, error=task.error)
                    await self.emit('delivery_deferred', delivery_id=first.delivery_id, task_id=first.task_id,
                        message='后台任务消息已就绪，当前对话和播放结束后主动补报')
                continue
            # A newly created task can emit before its synchronous tool receipt.
            # Wait for dispatch to finish registering its originating call.
            async with self.control_lock:
                delivery = self.gateway.delivery.claim(self.owner)
                delivery_call = ((self.task_calls.get(delivery.task_id, self.call_id) if delivery.task_id else
                                  self.coordinator_delivery_calls.get(delivery.delivery_id,self.call_id))
                                 if delivery else None)
            if delivery is None:
                continue
            delivered = False
            try:
                if delivery.topic == 'interaction':
                    interaction = self.gateway.ledger.get_interaction(delivery.interaction_id)
                    if not interaction or interaction.state != 'pending':
                        # The user may already have clicked the independently
                        # displayed approval while voice delivery was deferred.
                        delivered = True
                        continue
                if getattr(self.gateway,'mode','lean')=='coordinator' and delivery.task_id is None and delivery.topic=='final':
                    payload={'type':'worker_delivery','task_name':'后台任务规划','topic':'final',
                             'status':delivery.status or 'failed',
                             'content':delivery.speech_hint or '后台任务规划未完成。'}
                else:
                    payload = self.native['worker_delivery_response'](self.gateway, delivery)
                task = self.gateway.ledger.get_task(delivery.task_id) if delivery.task_id else None
                if task:
                    state = self.task_status(task)
                    await self.emit('task_snapshot', **state, result=task.result, error=task.error)
                    await self.announce_interaction(task, state)
                await self.emit('delivery', delivery_id=delivery.delivery_id, payload=payload)
                voice_payload = spoken_delivery(payload, task, delivery.delivery_id)
                if self.retired:
                    raise RuntimeError('Delivery retained; model epoch retired')
                await self.sync_slate()
                if delivery.topic == 'interaction':
                    interaction = self.gateway.ledger.get_interaction(delivery.interaction_id)
                    if not interaction or interaction.state != 'pending':
                        delivered = True
                        continue
                # Full command/result text is retained for display and the ledger.
                # Only the separate natural-language projection reaches Gander.
                payload = voice_payload
                payload = self.delivery_payloads.setdefault(delivery.delivery_id, payload)
                await self.append_context('runtime_event',
                    event_id='brain_delivery_' + delivery.delivery_id, call_id=delivery_call, output=payload)
                delivered = True
                current_delivery = self.gateway.ledger.get_delivery(delivery.delivery_id)
                if current_delivery and current_delivery.state == 'cancelled':
                    # A click resolved this permission while the model applied
                    # its notice. The native ledger already cancelled the claim.
                    continue
                await self.emit('applied', delivery_id=delivery.delivery_id, task_id=delivery.task_id,
                                message='后台任务结果已回注，等待 Gander 补充汇报')
                if task and delivery.topic == 'final':
                    await self.emit('task_notification', delivery_id=delivery.delivery_id,
                        task_id=task.task_id, generation=task.generation, objective=task.objective, status=task.status,
                        result=task.result, error=task.error, **self.task_clock(task))
                self.delivery_payloads.pop(delivery.delivery_id, None)
                self.coordinator_delivery_calls.pop(delivery.delivery_id,None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.emit('delivery_retry', delivery_id=delivery.delivery_id, task_id=delivery.task_id,
                    attempt=delivery.attempts, message=str(exc))
            finally:
                current_delivery = self.gateway.ledger.get_delivery(delivery.delivery_id)
                if current_delivery and current_delivery.state == 'cancelled':
                    self.delivery_payloads.pop(delivery.delivery_id, None)
                    self.coordinator_delivery_calls.pop(delivery.delivery_id,None)
                else:
                    self.gateway.delivery.acknowledge_consumed(delivery.delivery_id, delivery.claim_token,
                        claim_attempt=delivery.attempts, delivered=delivered)
            if not delivered:
                if self.retired:
                    return
                await asyncio.sleep(min(5, .5 * 2**min(delivery.attempts, 4)))

    async def control(self, event, voice_turn=None):
        async with self.control_lock:
            if not self.task_ids:
                raise ValueError('No Brain task exists yet')
            action = event.get('action')
            text = event.get('text', '')
            if not isinstance(text, str) or len(text) > 8000:
                raise ValueError('Control text must contain at most 8000 characters')
            turn = self.native['TurnEnvelope'](owner_id=self.owner, voice_session_id=self.owner,
                turn_id=voice_turn or uuid.uuid4().hex, final_asr=text.strip() or str(action))
            arguments = {}
            task = None
            if event.get('task_id'):
                task = self.gateway.ledger.get_task(event['task_id'])
                if task is None or task.owner_id != self.owner:
                    raise ValueError('Unknown task in this session')
                arguments['task'] = task.name or task.title
            interaction_id = event.get('interaction_id')
            if action in {'allow_once', 'deny'}:
                if task is None or not isinstance(interaction_id, str) or not interaction_id:
                    receipt = {'status': 'invalid_action', 'reason': 'permission_not_pending',
                               'task_ids': [task.task_id] if task else []}
                else:
                    result = await self.gateway.task_resolve(action, owner_id=self.owner, turn=turn,
                        ref=arguments['task'], expected_task_id=task.task_id,
                        expected_interaction_id=interaction_id)
                    receipt = self.native['control_tool_response'](result)
            elif action == 'cancel':
                receipt = await self.handler.handle_task_resolve({**arguments, 'action': action}, turn)
            elif action == 'reply':
                if task is None or not isinstance(interaction_id,str) or not interaction_id or not text.strip():
                    receipt={'status':'invalid_action','reason':'no_pending_interaction',
                             'task_ids':[task.task_id] if task else []}
                else:
                    result=await self.gateway.task_send('main',owner_id=self.owner,turn=turn,
                        ref=arguments['task'],expected_task_id=task.task_id,expected_interaction_id=interaction_id)
                    receipt=self.native['control_tool_response'](result)
            elif action in {'main', 'fork'} and isinstance(text, str) and text.strip():
                receipt = await self.handler.handle_task_send({**arguments, 'lane': action}, turn)
            else:
                raise ValueError('Unsupported control action or empty text')
            current = self.gateway.ledger.get_task(task.task_id) if task else None
            state = self.task_status(current) if current else None
            await self.emit('control_result', action=action, receipt=receipt,
                task_id=task.task_id if task else None, interaction_id=interaction_id,
                current_state=state)
            if state:
                await self.emit('task_state', **state, call_id=self.task_calls.get(task.task_id))
                await self.announce_interaction(current, state)

    async def close(self):
        self.log('session.closing')
        for job in list(self.jobs):
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        for future in self.pending.values():
            if not future.done():
                future.cancel()
        try:
            await self.gateway.close()
        finally:
            self.gateway.ledger.close()
            self.log('session.closed', trace=str(self.trace_path))
