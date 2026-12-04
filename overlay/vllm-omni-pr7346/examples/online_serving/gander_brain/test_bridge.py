"""Native Gateway/provider tests with an explicitly fake App Server (no model inference)."""
import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
import time

from runtime import load_native, make_gateway
from bridge import BrainBridge, gander_system_instructions

REPO = Path(__file__).resolve().parents[3]
NATIVE = load_native(REPO.parent / 'Omni-Interaction-Agent')


class FakeAppServer:
    instances = []
    def __init__(self, command, **kwargs):
        self.command = command
        self.cwd = Path(kwargs['cwd'])
        self.notifications = asyncio.Queue()
        self.requests = []
        self.tasks = []
        self.instances.append(self)

    async def start(self):
        pass

    async def request(self, method, params, **kwargs):
        self.requests.append((method, params))
        if method.startswith('thread/'):
            return {'thread': {'id': 'fake-thread'}}
        if method == 'turn/start':
            async def done():
                await asyncio.sleep(.05)
                value = {'status': 'completed', 'full_result': ', '.join(sorted(p.name for p in self.cwd.iterdir())),
                         'artifacts': [], 'assumptions': [], 'unresolved': [], 'work_state': {}}
                await self.notifications.put({'method': 'turn/completed', 'params': {'threadId': 'fake-thread',
                    'turn': {'id': 'fake-turn', 'status': 'completed', 'items': [
                        {'type': 'agentMessage', 'phase': 'final_answer', 'text': json.dumps(value)}]}}})
            self.tasks.append(asyncio.create_task(done()))
            return {'turn': {'id': 'fake-turn'}}
        return {}

    async def notify(self, *args):
        pass

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.notifications.put(None)


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_cancel_preserves_new_playback_and_requires_confirmed_ack(self):
        self.bridge.playback={'old':{'sent':100,'played':0},'new':{'sent':1000,'played':0}}
        self.bridge.speaking={'old','new'}
        await self.bridge.server({'type':'output_audio_buffer.cleared','response_id':'old'})
        self.assertEqual(self.bridge.speaking,{'new'})
        self.assertIn('new',self.bridge.playback)
        await self.bridge.client({'type':'playback.ack','response_id':'new','played_ms':1000})
        self.assertEqual(self.bridge.playback['new']['played'],0)
        await self.bridge.server({'type':'playback.acknowledged','event':{'item_id':'item_new','committed_ms':1000}})
        self.assertEqual(self.bridge.playback['new']['played'],1000)
        for value in [float('nan'),float('inf'),-1,True,'invalid']:
            with self.assertRaises(ValueError):
                await self.bridge.client({'type':'playback.ack','response_id':'new','played_ms':value})

    async def test_duplicate_initialization_is_rejected_before_ready(self):
        await self.bridge.client({'type':'brain.bind','text':'List files'})
        await self.bridge.client({'type':'session.update','session':{}})
        with self.assertRaises(ValueError):await self.bridge.client({'type':'session.update','session':{}})
        self.assertEqual(sum(e['type']=='session.update' for e in self.sent),1)

    async def test_late_asr_after_model_answer_does_not_report_stall(self):
        await self.bridge.emit('speech_started',turn_id='answered')
        await self.bridge.server({'type':'response.output_audio_transcript.delta','response_id':'reply','delta':'hello'})
        await self.bridge.emit('turn_final',turn_id='answered',text='hello')
        self.assertIsNone(self.bridge.live_request)

    async def test_model_hint_caption_is_observational_only(self):
        self.bridge.live_voice=SimpleNamespace()
        self.bridge.latest_speech_turn='real-turn'
        self.bridge.live_request={'turn_id':'real-turn','at':time.monotonic()}
        before=self.bridge.live_request
        await self.bridge.emit('turn_final',turn_id='recovered',text='帮我读取文件',
                               source='model_hint_asr',speech_started_ms=1000)
        self.assertIs(self.bridge.live_request,before)
        self.assertEqual(self.bridge.latest_speech_turn,'real-turn')
        self.assertFalse(self.bridge.clarification_candidates)
        self.assertFalse(self.bridge.used_voice_turns)
        self.bridge.live_voice=None

    async def test_malformed_model_tool_does_not_stop_event_handling(self):
        await self.bridge.server({'type':'response.output_item.done','item':{'type':'function_call','name':'task_start'}})
        await self.bridge.server({'type':'response.output_item.done','item':None})
        await self.bridge.server({'type':'response.output_audio_transcript.delta','response_id':'reply','delta':'still responding'})
        self.assertIn('reply',self.bridge.speaking)
        self.assertFalse(self.bridge.seen_calls)
    async def test_terminal_result_is_published_without_voice_delivery(self):
        task=SimpleNamespace(task_id='completed-task',generation=1,status='completed',
            objective='List directory',result='brain-proof.txt',error='')
        await self.bridge.publish_result(task)
        await self.bridge.publish_result(task)
        events=[event for event in self.browser if event['type']=='brain.task_result']
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]['result'],'brain-proof.txt')
        self.assertFalse(self.sent)
    async def test_live_response_stall_reports_once_without_dispatching_work(self):
        await self.bridge.emit('turn_final', turn_id='stalled', text='List actual files')
        self.bridge.live_request['at'] = time.monotonic()-20
        await self.bridge.server({'type':'response.listen','reason':'model_listen','model_listen':True})
        await self.bridge.check_live_response()
        await self.bridge.check_live_response()
        alerts=[e for e in self.browser if e['type']=='brain.response_stalled']
        self.assertEqual(len(alerts),1)
        self.assertEqual(alerts[0]['last_listen']['reason'],'model_listen')
        self.assertFalse(self.gateway.ledger.list_tasks(self.bridge.owner))
        self.assertFalse(self.sent)

    async def test_live_response_progress_clears_stall(self):
        await self.bridge.emit('turn_final', turn_id='answered', text='hello')
        self.bridge.live_request['at'] = time.monotonic()-20
        await self.bridge.server({'type':'response.output_audio_transcript.delta',
                                  'response_id':'answer','delta':'Hello'})
        await self.bridge.check_live_response()
        self.assertFalse(any(e['type']=='brain.response_stalled' for e in self.browser))
    async def test_post_tool_silent_directed_turn_replays_once_without_cancel(self):
        from conversation_interrupt import ConversationInterruptRecovery
        self.bridge.task_ids = ['running-task']
        self.bridge.live_voice = SimpleNamespace(active=False)
        self.bridge.recovery = ConversationInterruptRecovery(
            self.bridge.to_backend, self.bridge.emit, self.bridge.can_recover)
        self.bridge.recovery.speech_started('new-turn', 1)
        await self.bridge.emit('turn_final', turn_id='new-turn', text='请告诉我答案')
        with patch('bridge.asyncio.sleep', new=AsyncMock()):
            await self.bridge.recover_live_turn('new-turn', bytes(6400), '请告诉我答案')
            await self.bridge.recover_live_turn('new-turn', bytes(6400), '请告诉我答案')
        self.assertEqual(sum(e['type']=='brain.speech_retry' for e in self.browser), 1)
        self.assertTrue(self.sent)
        self.assertTrue(all(e['type']=='input_audio_buffer.append' for e in self.sent))
        self.bridge.live_voice = None

    async def test_post_tool_turn_never_replays_consumed_or_answered_turn(self):
        from conversation_interrupt import ConversationInterruptRecovery
        self.bridge.task_ids = ['running-task']
        self.bridge.live_voice = SimpleNamespace(active=False)
        self.bridge.recovery = ConversationInterruptRecovery(
            self.bridge.to_backend, self.bridge.emit, self.bridge.can_recover)
        self.bridge.recovery.speech_started('turn', 1)
        await self.bridge.emit('turn_final', turn_id='turn', text='请告诉我答案')
        self.bridge.used_voice_turns.add('turn')
        with patch('bridge.asyncio.sleep', new=AsyncMock()):
            await self.bridge.recover_live_turn('turn', bytes(6400), '请告诉我答案')
            self.bridge.used_voice_turns.clear()
            self.bridge.live_request = None
            await self.bridge.recover_live_turn('turn', bytes(6400), '请告诉我答案')
        self.assertFalse(self.sent)
        self.bridge.live_voice = None

    async def test_old_audio_does_not_count_as_reply_to_new_question(self):
        await self.bridge.server({'type':'response.created','response':{'id':'old'}})
        await self.bridge.emit('speech_started',turn_id='new-question')
        await self.bridge.server({'type':'response.output_audio_transcript.delta','response_id':'old','delta':'old text'})
        await self.bridge.emit('turn_final',turn_id='new-question',text='请告诉我答案')
        self.assertIsNotNone(self.bridge.live_request)
        await self.bridge.server({'type':'response.output_audio_transcript.delta','response_id':'old','delta':'old text'})
        self.assertIsNotNone(self.bridge.live_request)
        await self.bridge.server({'type':'response.created','response':{'id':'new'}})
        await self.bridge.server({'type':'response.output_audio_transcript.delta','response_id':'new','delta':'new answer'})
        self.assertIsNone(self.bridge.live_request)

    async def test_late_asr_cannot_replace_newer_request(self):
        await self.bridge.emit('speech_started',turn_id='old')
        await self.bridge.emit('speech_started',turn_id='new')
        await self.bridge.emit('turn_final',turn_id='new',text='请告诉我答案')
        await self.bridge.emit('turn_final',turn_id='old',text='后到达的转写')
        self.assertEqual(self.bridge.live_request['turn_id'],'new')

    async def test_plain_chat_proposal_is_not_dispatched(self):
        self.bridge.live_voice=SimpleNamespace(timeout=1,active=False)
        f=asyncio.get_running_loop().create_future()
        f.set_result(NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,voice_session_id=self.bridge.owner,
                     turn_id='chat',final_asr='模型，你随便讲点内容。'))
        await self.bridge.start_call({'name':'task_start','call_id':'wrong','arguments':'{"name":"读取文档内容"}'},f)
        self.assertFalse(self.gateway.ledger.list_tasks(self.bridge.owner))
        self.assertTrue(any(e['type']=='brain.task_ignored' for e in self.browser))
        self.assertEqual(json.loads(self.sent[-1]['item']['output'])['status'],'rejected')
        self.bridge.live_voice=None

    async def test_normal_silent_directed_request_replays_once_without_tasks(self):
        from conversation_interrupt import ConversationInterruptRecovery
        self.bridge.live_voice=SimpleNamespace(active=False)
        self.bridge.recovery=ConversationInterruptRecovery(self.bridge.to_backend,self.bridge.emit,self.bridge.can_recover)
        self.bridge.recovery.speech_started('normal',1)
        await self.bridge.emit('turn_final',turn_id='normal',text='请告诉我答案')
        with patch('bridge.asyncio.sleep',new=AsyncMock()):
            await self.bridge.recover_live_turn('normal',bytes(6400),'请告诉我答案')
            await self.bridge.recover_live_turn('normal',bytes(6400),'请告诉我答案')
        self.assertEqual(sum(e['type']=='brain.speech_retry' for e in self.browser),1)
        self.assertTrue(all(e['type']=='input_audio_buffer.append' for e in self.sent))
        self.bridge.live_voice=None

    async def test_model_tool_uses_response_opening_voice_future(self):
        loop=asyncio.get_running_loop();first=loop.create_future();second=loop.create_future()
        current=[first]
        self.bridge.live_voice=SimpleNamespace(active=False,current=lambda:current[0])
        await self.bridge.server({'type':'response.created','response':{'id':'task-reply'}})
        current[0]=second
        with patch.object(self.bridge,'dispatch_call',new=AsyncMock()) as dispatch:
            await self.bridge.server({'type':'response.output_item.done','response_id':'task-reply',
                'item':{'type':'function_call','call_id':'tool','name':'task_start','arguments':'{"name":"文件查询"}'}})
            await asyncio.sleep(0)
            self.assertIs(dispatch.await_args.args[1],first)
        self.bridge.live_voice=None
        first.cancel();second.cancel()

    async def test_coordinator_provisional_receipt_releases_realtime_guard(self):
        self.gateway.mode='coordinator'
        self.bridge.live_voice=SimpleNamespace(timeout=1,active=False)
        first=asyncio.get_running_loop().create_future()
        first.set_result(NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,voice_session_id=self.bridge.owner,
            turn_id='planning-turn',final_asr='请查询工作区文件'))
        started=asyncio.Event();proceed=asyncio.Event()
        async def plan(*args):
            started.set();await proceed.wait();return {'status':'ok','task_ids':['actual-worker-task']}
        self.bridge.pending_tool_calls.add('planning-call')
        self.bridge.dispatching_calls.add('planning-call')
        with patch.object(self.bridge.handler,'handle_native_tool_call',side_effect=plan):
            work=asyncio.create_task(self.bridge.start_call({'name':'task_start','call_id':'planning-call',
                'arguments':'{"name":"文件查询"}'},first))
            await asyncio.wait_for(started.wait(),1)
            self.assertTrue(self.bridge.can_recover())
            self.assertFalse(self.bridge.control_lock.locked())
            self.assertFalse(self.bridge.task_ids)
            self.assertTrue(any(e['type']=='brain.planning' for e in self.browser))
            self.assertEqual(json.loads(self.sent[-1]['item']['output'])['status'],'pending')
            proceed.set();await asyncio.wait_for(work,1)
            self.assertEqual(self.bridge.task_calls['actual-worker-task'],'planning-call')
            self.assertEqual(sum(e['type']=='conversation.item.create' for e in self.sent),1)
            self.assertTrue(any(e['type']=='brain.accepted' and e['receipt']['status']=='ok' for e in self.browser))
            self.assertFalse(self.bridge.planning_calls)
        self.bridge.live_voice=None

    async def test_two_coordinator_plans_queue_without_superseding_each_other(self):
        self.gateway.mode='coordinator';self.bridge.live_voice=SimpleNamespace(timeout=1,active=False)
        entered=[];release=asyncio.Event()
        async def plan(name,args,turn):
            entered.append(turn.turn_id)
            if turn.turn_id=='first':await release.wait()
            return {'status':'ok','task_ids':['task-'+turn.turn_id]}
        async def call(label):
            future=asyncio.get_running_loop().create_future()
            future.set_result(NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,voice_session_id=self.bridge.owner,
                turn_id=label,final_asr='查询工作区文件'))
            await self.bridge.start_call({'name':'task_start','call_id':'call-'+label,
                'arguments':'{"name":"文件查询"}'},future)
        with patch.object(self.bridge.handler,'handle_native_tool_call',side_effect=plan):
            first=asyncio.create_task(call('first'));second=asyncio.create_task(call('second'))
            for _ in range(20):
                if sum(e['type']=='conversation.item.create' for e in self.sent)==2:break
                await asyncio.sleep(.01)
            self.assertEqual(entered,['first'])
            self.assertEqual(sum(e['type']=='conversation.item.create' for e in self.sent),2)
            release.set();await asyncio.wait_for(asyncio.gather(first,second),1)
            self.assertEqual(entered,['first','second'])
            self.assertEqual(self.bridge.task_calls,{'task-first':'call-first','task-second':'call-second'})
        self.bridge.live_voice=None

    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        workspace = self.root / 'workspace'
        workspace.mkdir()
        (workspace / 'actual-file.txt').write_text('fixture', encoding='utf-8')
        directory = self.root / 'runtime'
        self.home_patch = patch('gander_runtime.providers.codex._prepare_codex_home', return_value=self.root)
        self.home_patch.start()  # tests never read/copy the user's Codex credentials
        self.gateway, self.provider = make_gateway(NATIVE, workspace=workspace, directory=directory,
            binary='fake-codex', model=None, sandbox='read-only', transport='default',
            app_server_factory=FakeAppServer)
        self.sent, self.browser = [], []
        async def to_backend(event):
            self.sent.append(event)
            if event['type'] == 'input.context.append':
                ctx = event['context']
                async def ack():
                    await asyncio.sleep(.01)
                    kind = 'replaced' if ctx['kind'] == 'task_slate' else 'applied'
                    epoch = ctx['epoch'] + (kind == 'replaced')
                    await self.bridge.server({'type': 'duplex.input.context.' + kind,
                        'event': {'event_id': ctx['event_id'], 'epoch': epoch}})
                asyncio.create_task(ack())
            elif event['type'] == 'conversation.item.create' and event.get('item', {}).get('type') == 'function_call_output':
                await self.bridge.server({'type': 'duplex.input.context.applied',
                    'event': {'event_id': event['item']['id'], 'epoch': self.bridge.epoch}})
        async def to_browser(event):
            self.browser.append(event)
        self.bridge = BrainBridge(NATIVE, self.gateway, self.provider, to_backend, to_browser,
                                  directory, ack_timeout=.3, task_slate_mode='rebuild')

    async def asyncTearDown(self):
        await self.bridge.close()
        self.home_patch.stop()
        self.temp.cleanup()

    async def bind(self):
        await self.bridge.client({'type': 'brain.bind', 'text': 'List the workspace, read-only.'})
        await self.bridge.client({'type': 'session.update', 'session': {'tools': [], 'tool_choice': 'none'}})
        await self.bridge.server({'type': 'session.created', 'session': {'id': 'model-session'}})

    async def test_live_multiple_tasks_freeze_turns_and_reject_replay(self):
        self.bridge.live_voice=SimpleNamespace(timeout=.1)
        self.bridge.task_slate_mode='off'
        await self.bridge.client({'type':'session.update','session':{}})
        await self.bridge.server({'type':'session.created','session':{'id':'live'}})
        futures=[]
        for i in range(2):
            future=asyncio.get_running_loop().create_future()
            turn=NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,voice_session_id=self.bridge.owner,
                turn_id=f'voice-{i}',final_asr=f'List actual files, request {i}, read only')
            future.set_result(turn);futures.append(future)
            await self.bridge.start_call({'name':'task_start','call_id':f'call-{i}',
                'arguments':json.dumps({'name':f'files-{i}'})},future)
            for _ in range(100):
                if sum(e['type']=='brain.task_snapshot' and e['status']=='completed' for e in self.browser)>i: break
                await asyncio.sleep(.025)
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)),2)
        self.assertEqual(set(self.task_objectives()),{
            'List actual files, request 0, read only','List actual files, request 1, read only'})
        await self.bridge.start_call({'name':'task_start','call_id':'duplicate-turn',
            'arguments':'{"name":"duplicate"}'},futures[-1])
        output=json.loads(self.sent[-1]['item']['output'])
        self.assertEqual(output['status'],'rejected')
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)),2)
        contexts=[e['context'] for e in self.sent if e['type']=='input.context.append']
        self.assertEqual({c['call_id'] for c in contexts},{'call-0','call-1'})

    def task_objectives(self):
        return [t.objective for t in self.gateway.ledger.list_tasks(self.bridge.owner)]

    async def test_fragment_does_not_start_native_task_continuation(self):
        self.bridge.live_voice=SimpleNamespace(timeout=.1)
        await self.bridge.client({'type':'session.update','session':{}})
        await self.bridge.server({'type':'session.created','session':{'id':'live'}})
        future=asyncio.get_running_loop().create_future()
        future.set_result(NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,
            voice_session_id=self.bridge.owner,turn_id='fragment',final_asr='建设方案的。'))
        await self.bridge.start_call({'name':'task_send','call_id':'fragment-call',
            'arguments':json.dumps({'task':'列出当前工作区文件','lane':'main'})},future)
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)),0)
        self.assertTrue(any(e['type']=='brain.task_ignored' and e['call_id']=='fragment-call' for e in self.browser))
        receipts=[json.loads(e['item']['output']) for e in self.sent
                  if e['type']=='conversation.item.create' and e['item']['type']=='function_call_output']
        self.assertEqual(receipts[-1]['status'],'rejected')
        self.assertIn('指令不完整',receipts[-1]['reason'])

    async def test_live_asr_failure_returns_tool_error_without_task(self):
        self.bridge.live_voice=SimpleNamespace(timeout=.1)
        future=asyncio.get_running_loop().create_future();future.set_exception(ValueError('silent audio'))
        await self.bridge.start_call({'name':'task_start','call_id':'failed-asr','arguments':'{"name":"files"}'},future)
        self.assertEqual(json.loads(self.sent[-1]['item']['output'])['status'],'rejected')
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)),0)

    async def test_pending_asr_does_not_block_previous_task_delivery(self):
        self.bridge.live_voice=SimpleNamespace(timeout=1)
        self.bridge.task_slate_mode='off'
        await self.bridge.client({'type':'session.update','session':{}})
        await self.bridge.server({'type':'session.created','session':{'id':'live'}})
        first=asyncio.get_running_loop().create_future()
        first.set_result(NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,voice_session_id=self.bridge.owner,
            turn_id='first',final_asr='List actual files read only'))
        await self.bridge.start_call({'name':'task_start','call_id':'first-call','arguments':'{"name":"files"}'},first)
        pending=asyncio.get_running_loop().create_future()
        waiting=asyncio.create_task(self.bridge.start_call({'name':'task_start','call_id':'next-call',
            'arguments':'{"name":"next"}'},pending))
        try:
            for _ in range(100):
                if any(e['type']=='brain.applied' for e in self.browser):break
                await asyncio.sleep(.025)
            self.assertFalse(waiting.done())
            self.assertFalse(self.bridge.control_lock.locked())
            self.assertTrue(any(e['type']=='brain.applied' for e in self.browser))
        finally:
            waiting.cancel();await asyncio.gather(waiting,return_exceptions=True)

    async def test_finished_task_waits_for_story_and_playback_then_reports(self):
        self.bridge.live_voice=SimpleNamespace(timeout=1,active=False)
        self.bridge.task_slate_mode='off'
        await self.bridge.client({'type':'session.update','session':{}})
        await self.bridge.server({'type':'session.created','session':{'id':'live'}})
        first=asyncio.get_running_loop().create_future()
        first.set_result(NATIVE['TurnEnvelope'](owner_id=self.bridge.owner,voice_session_id=self.bridge.owner,
            turn_id='path-question',final_asr='What is the actual working directory?'))
        await self.bridge.start_call({'name':'task_start','call_id':'path-call','arguments':'{"name":"working directory"}'},first)
        await self.bridge.server({'type':'response.speak','response_id':'story','metadata':{'epoch':2}})
        await self.bridge.server({'type':'response.output_audio.delta','response_id':'story',
            'delta':base64.b64encode(b'\0'*48000).decode(),'sample_rate_hz':24000})
        for _ in range(80):
            if any(e['type']=='brain.delivery_deferred' for e in self.browser):break
            await asyncio.sleep(.025)
        self.assertFalse(self.bridge.retired)
        self.assertTrue(any(e['type']=='brain.delivery_deferred' for e in self.browser))
        self.assertFalse(any(e['type']=='brain.task_notification' for e in self.browser))
        await self.bridge.server({'type':'response.done','response':{'id':'story','status':'completed'}})
        await asyncio.sleep(.4)
        self.assertFalse(any(e['type']=='brain.task_notification' for e in self.browser))
        await self.bridge.client({'type':'playback.ack','response_id':'story','played_ms':1000})
        await self.bridge.server({'type':'playback.acknowledged','event':{'item_id':'item_story','committed_ms':1000}})
        for _ in range(100):
            if any(e['type']=='brain.task_notification' for e in self.browser):break
            await asyncio.sleep(.025)
        notification=next(e for e in self.browser if e['type']=='brain.task_notification')
        self.assertEqual(notification['objective'],'What is the actual working directory?')
        contexts=[e['context'] for e in self.sent if e['type']=='input.context.append']
        self.assertTrue(contexts)
        self.assertEqual(contexts[-1]['call_id'],'path-call')
        self.assertEqual(contexts[-1]['epoch'],2)
        self.assertNotIn('主动补报',contexts[-1]['output']['content'])
        self.assertTrue(contexts[-1]['output']['content'])

    async def test_failed_delivery_retries_with_stable_event_id(self):
        await self.bind()
        self.bridge.task_slate_mode='off'
        original=self.bridge.to_backend
        failed=False
        async def transient(event):
            nonlocal failed
            if event['type']=='input.context.append' and not failed:
                failed=True;self.sent.append(event)
                await self.bridge.server({'type':'error','error':{
                    'event_id':event['context']['event_id'],'message':'temporary append failure'}})
            else:
                await original(event)
        self.bridge.to_backend=transient
        await self.bridge.start_call({'name':'task_start','call_id':'retry-call','arguments':'{"name":"files"}'})
        for _ in range(120):
            if any(e['type']=='brain.task_notification' for e in self.browser):break
            await asyncio.sleep(.025)
        self.assertTrue(any(e['type']=='brain.delivery_retry' for e in self.browser))
        self.assertTrue(any(e['type']=='brain.task_notification' for e in self.browser))
        contexts=[e['context'] for e in self.sent if e['type']=='input.context.append']
        self.assertEqual(contexts[0]['event_id'],contexts[1]['event_id'])
        self.assertEqual(contexts[0]['output'],contexts[1]['output'])

    async def test_native_gateway_provider_and_model_delivery(self):
        await self.bind()
        call = {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': 'real-call',
                'name': 'task_start', 'arguments': '{"name":"directory"}'}}
        await self.bridge.server(call)
        await self.bridge.server(call)
        for _ in range(100):
            if any(e['type'] == 'brain.applied' for e in self.browser):
                break
            await asyncio.sleep(.025)
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)), 1)
        self.assertEqual(self.gateway.ledger.list_tasks(self.bridge.owner)[0].status, 'completed')
        self.assertEqual(self.gateway.ledger.get_turn(self.bridge.turn.turn_id).final_asr,
                         'List the workspace, read-only.')
        receipts = [e for e in self.sent if e['type'] == 'conversation.item.create']
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]['item']['call_id'], 'real-call')
        observations = [e['context'] for e in self.sent if e['type'] == 'input.context.append'
                        and e['context']['kind'] == 'runtime_event']
        self.assertTrue(observations)
        self.assertEqual(observations[-1]['call_id'], 'real-call')
        self.assertIn('actual-file', observations[-1]['output']['content'])
        self.assertIn('文本文件', observations[-1]['output']['content'])
        self.assertTrue(any(e['type'] == 'brain.applied' for e in self.browser))
        self.assertGreater(self.bridge.epoch, 0)
        self.assertTrue(any(method == 'turn/start' for method, _ in FakeAppServer.instances[-1].requests))

    async def test_explicit_status_question_uses_ledger_no_new_task(self):
        await self.bind()
        await self.bridge.server({'type':'response.output_item.done','item':{'type':'function_call',
            'call_id':'query-test','name':'task_start','arguments':'{"name":"文件查询"}'}})
        for _ in range(100):
            if any(e['type']=='brain.applied' for e in self.browser):break
            await asyncio.sleep(.025)
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)),1)
        self.bridge.live_voice=SimpleNamespace(active=False,timeout=1)
        await self.bridge.emit('turn_final',turn_id='status-turn',text='刚才的任务完成了吗？')
        for _ in range(100):
            if any(e['type']=='brain.task_status_answered' for e in self.browser):break
            await asyncio.sleep(.025)
        events=[e['context'] for e in self.sent if e['type']=='input.context.append' and e['context']['event_id']=='brain_status_status-turn']
        self.assertEqual(len(events),1)
        self.assertIn('已完成',events[0]['output']['content'])
        self.assertIn('actual-file',events[0]['output']['content'])
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)),1)
        self.bridge.live_voice=None

    async def test_no_task_without_explicit_binding(self):
        with self.assertRaises(ValueError):
            await self.bridge.client({'type': 'session.update', 'session': {}})
        self.assertEqual(self.gateway.ledger.list_tasks(), ())

    async def test_nullable_response_fields_do_not_close_or_retire_session(self):
        await self.bind()
        for kind in ('response.created', 'response.done'):
            await self.bridge.server({'type': kind, 'response': {
                'id': 'nullable-response', 'status_details': None, 'output': None,
                'metadata': {'duplex_event': None}}})
        await self.bridge.server({'type': 'response.created', 'response': None, 'metadata': None})
        self.assertFalse(self.bridge.retired)
        self.assertTrue(self.bridge.ready)
        self.assertEqual(self.bridge.epoch, 0)

    async def test_session_preserves_native_tool_prompt_and_bound_task(self):
        await self.bind()
        session = next(e['session'] for e in self.sent if e['type'] == 'session.update')
        self.assertIn('<tool_call>', session['instructions'])
        self.assertIn('</tool_call>', session['instructions'])
        self.assertIn('<listen>', session['instructions'])
        self.assertIn('{{运行时动态注入的 JSON Schema}}', session['instructions'])
        self.assertIn('task_start', session['instructions'])
        self.assertEqual(session['initial_user_text'], self.bridge.turn.final_asr)
        self.assertEqual(session['tools'], [NATIVE['TASK_START_SCHEMA']])
        self.assertEqual(session['tool_choice'], 'auto')
        self.assertEqual(session['instructions'], gander_system_instructions())

    async def test_second_call_rejected_and_task_cancelled(self):
        await self.bind()
        item = {'type': 'function_call', 'call_id': 'first', 'name': 'task_start',
                'arguments': '{"name":"directory"}'}
        await self.bridge.start_call(item)
        await self.bridge.start_call({**item, 'call_id': 'second'})
        self.assertEqual(len(self.gateway.ledger.list_tasks(self.bridge.owner)), 1)
        self.assertIn('one_task_per_session', self.sent[-1]['item']['output'])
        await self.bridge.control({'action': 'cancel'})
        task = await self.gateway.wait_task(self.bridge.task_ids[0], timeout=2)
        self.assertEqual(task.status, 'cancelled')
        self.assertTrue(any(e['type'] == 'brain.control_result' for e in self.browser))

    async def test_unrelated_ack_cannot_confirm_delivery(self):
        async def wrong_ack(event):
            await self.bridge.server({'type': 'duplex.input.context.applied',
                'event': {'event_id': 'another-event', 'epoch': 0}})
        self.bridge.to_backend = wrong_ack
        with self.assertRaises(asyncio.TimeoutError):
            await self.bridge.append_context('runtime_event', call_id='first', output='result')
        self.assertFalse(self.bridge.pending)

    async def test_binding_immutable_and_browser_cannot_execute_tools(self):
        await self.bind()
        with self.assertRaises(ValueError):
            await self.bridge.client({'type': 'brain.bind', 'text': 'another instruction'})
        with self.assertRaises(ValueError):
            await self.bridge.client({'type': 'conversation.item.create', 'item': {'type': 'function_call_output'}})
        with self.assertRaises(ValueError):
            await self.bridge.client({'type': 'response.cancel'})

    async def test_model_applied_required_and_timeout_not_success(self):
        async def drop_ack(event):
            self.sent.append(event)
        self.bridge.to_backend = drop_ack
        with self.assertRaises(asyncio.TimeoutError):
            await self.bridge.append_context('runtime_event', call_id='call', output={'status': 'completed'})
        self.assertFalse(any(e['type'] == 'brain.applied' for e in self.browser))
        self.assertFalse(self.bridge.pending)

    async def test_audio_and_ack_passthrough_and_secrets_redacted(self):
        await self.bind()
        audio = {'type': 'input_audio_buffer.append', 'audio': 'SECRET_PCM'}
        with self.assertLogs('uvicorn.error', level='INFO') as logs:
            await self.bridge.client(audio)
            self.bridge.trace('client', {'type': 'brain.auth', 'token': 'SECRET_TOKEN'})
        console = '\n'.join(logs.output)
        self.assertIn('audio.input_started', console)
        self.assertIn(self.bridge.owner, console)
        self.assertNotIn('SECRET_PCM', console)
        self.assertNotIn('SECRET_TOKEN', console)
        self.assertEqual(self.sent[-1], audio)
        self.bridge.trace('client', {'type': 'brain.auth', 'token': 'SECRET_TOKEN'})
        trace = self.bridge.trace_path.read_text(encoding='utf-8')
        self.assertNotIn('SECRET_TOKEN', trace)
        self.assertNotIn('SECRET_PCM', trace)


if __name__ == '__main__':
    unittest.main()
