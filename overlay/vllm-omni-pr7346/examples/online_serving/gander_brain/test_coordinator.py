import asyncio,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
from bridge import BrainBridge
from runtime import make_gateway,coordinator_rpc_params
from test_bridge import NATIVE,FakeAppServer

class CoordinatorAppServer(FakeAppServer):
    instances=[]
    async def request(self,method,params,**kwargs):
        schema=params.get('outputSchema',{})
        if method=='turn/start' and 'actions' in schema.get('properties',{}):
            self.requests.append((method,params))
            plan={'message':'Plan accepted','actions':[{'type':'start','instruction':'Inspect fixture and report actual file names',
                'provider':'codex-app-server','effort':'balanced','policy':None}] if not getattr(self,'planned',False) else [],'question':None}
            self.planned=True
            async def done():
                await asyncio.sleep(.01)
                await self.notifications.put({'method':'turn/completed','params':{'threadId':'fake-thread','turn':{
                    'id':'fake-plan','status':'completed','items':[{'type':'agentMessage','phase':'final_answer','text':json.dumps(plan)}]}}})
            self.tasks.append(asyncio.create_task(done()))
            return {'turn':{'id':'fake-plan'}}
        return await super().request(method,params,**kwargs)

class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_clarification_reply_resumes_original_worker_and_dedupes_voice(self):
        class ClarificationAppServer(CoordinatorAppServer):
            replies=[]
            async def request(self,method,params,**kwargs):
                if method=='turn/start' and 'actions' not in params.get('outputSchema',{}).get('properties',{}):
                    async def first():
                        await asyncio.sleep(.03)
                        await self.question('term')
                    self.tasks.append(asyncio.create_task(first()))
                    return {'turn':{'id':'fake-turn'}}
                return await super().request(method,params,**kwargs)
            async def question(self,rid):
                await self.notifications.put({'id':rid,'method':'item/tool/requestUserInput',
                    'params':{'threadId':'fake-thread','turnId':'fake-turn','itemId':rid,
                    'questions':[{'id':rid,'question':'请确认准确的技术名称或英文缩写', 'isOther':True,
                                  'options':[{'label':'补充准确名称','description':'填写准确名称'}]}]}})
            async def respond_server_request(self,rid,**kwargs):
                self.replies.append((rid,kwargs.get('result')))
                async def next_event():
                    await asyncio.sleep(.1)
                    if rid=='term':await self.question('scope')
                    else:
                        value={'status':'completed','full_result':'verified Java software fixture',
                               'artifacts':[],'assumptions':[],'unresolved':[],'work_state':{}}
                        await self.notifications.put({'method':'turn/completed','params':{'threadId':'fake-thread',
                            'turn':{'id':'fake-turn','status':'completed','items':[
                                {'type':'agentMessage','phase':'final_answer','text':json.dumps(value)}]}}})
                self.tasks.append(asyncio.create_task(next_event()))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);workspace=root/'workspace';workspace.mkdir()
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root),patch('gander_runtime.codex_coordinator._prepare_codex_home',return_value=root):
                gw,provider=make_gateway(NATIVE,workspace=workspace,directory=root/'run',binary='fake',
                    model=None,sandbox='workspace-write',transport='default',mode='coordinator',
                    app_server_factory=ClarificationAppServer)
                browser=[];sent=[]
                async def capture(e):browser.append(e)
                async def send(e):sent.append(e)
                bridge=BrainBridge(NATIVE,gw,provider,send,capture,root/'run',task_slate_mode='off')
                try:
                    def turn(text,tid):
                        return NATIVE['TurnEnvelope'](owner_id=bridge.owner,voice_session_id=bridge.owner,
                            turn_id=tid,final_asr=text)
                    receipt=await bridge.handler.handle_native_tool_call('task_start',{'name':'技术调研报告'},turn('编写技术报告','initial'))
                    tid=receipt['task_ids'][0];bridge.task_ids=[tid];bridge.task_calls[tid]='original';bridge.call_id='original'
                    bridge.live_voice=SimpleNamespace(timeout=.1,language='zh',active=False)
                    bridge.spawn(bridge.watch_status())
                    async def wait_question(count):
                        for _ in range(100):
                            events=[e for e in browser if e['type']=='brain.task_interaction']
                            if len(events)>=count:return events[-1]
                            await asyncio.sleep(.05)
                        self.fail('question was not displayed')
                    first=await wait_question(1);iid=first['interaction_id']
                    onset=bridge.interaction_announced_ms[iid]+1
                    await bridge.emit('speech_started',turn_id='candidate',speech_started_ms=onset)
                    await bridge.emit('turn_final',turn_id='candidate',text='开发技术。',speech_started_ms=onset)
                    self.assertEqual(ClarificationAppServer.replies,[])
                    self.assertTrue(any(e['type']=='brain.task_reply_candidate' and e['text']=='开发技术。' for e in browser))
                    bridge.live_voice.url='http://fake-asr'
                    with patch('bridge.transcribe',new=AsyncMock(return_value='Java 开发技术')):
                        await bridge.alternate_clarification(bridge.clarification_candidates['candidate'],
                            bytes(32000),'开发技术。')
                    self.assertTrue(any(e.get('alternative')=='Java 开发技术' for e in browser))
                    self.assertEqual(ClarificationAppServer.replies,[])
                    generic=asyncio.get_running_loop().create_future()
                    generic.set_result(turn('开发技术。','candidate'))
                    await bridge.start_call({'name':'task_send','call_id':'generic','arguments':'{"task":"技术调研报告","lane":"main"}'},generic)
                    self.assertEqual(ClarificationAppServer.replies,[])
                    # An ambiguous "continue this report" must not create a duplicate.
                    future=asyncio.get_running_loop().create_future()
                    future.set_result(turn('我继续完成这个调研报告的内容。','continue'))
                    await bridge.start_call({'name':'task_start','call_id':'duplicate','arguments':'{"name":"完成报告"}'},future)
                    self.assertEqual(len(gw.ledger.list_tasks(bridge.owner)),1)
                    self.assertTrue(any(e['type']=='brain.task_ignored' and e.get('call_id')=='duplicate' for e in browser))
                    await bridge.control({'action':'reply','task_id':tid,'interaction_id':iid,'text':'Java 开发技术'})
                    self.assertIn('Java 开发技术',json.dumps(ClarificationAppServer.replies,ensure_ascii=False))
                    self.assertEqual(len(ClarificationAppServer.replies),1)
                    second=await wait_question(2); iid2=second['interaction_id']
                    await bridge.control({'action':'reply','task_id':tid,'interaction_id':iid,'text':'stale answer'})
                    self.assertEqual(len(ClarificationAppServer.replies),1)
                    onset=bridge.interaction_announced_ms[iid2]+1
                    await bridge.emit('speech_started',turn_id='explicit',speech_started_ms=onset)
                    await bridge.emit('turn_final',turn_id='explicit',text='任务确认：Java 17 软件开发。',speech_started_ms=onset)
                    task=await gw.wait_task(tid,timeout=3)
                    self.assertEqual(task.status,'completed')
                    self.assertIn('Java 17 软件开发',json.dumps(ClarificationAppServer.replies,ensure_ascii=False))
                    self.assertEqual(len(gw.ledger.list_tasks(bridge.owner)),1)
                    self.assertEqual(len(ClarificationAppServer.replies),2)
                finally:
                    bridge.live_voice=None
                    await bridge.close()

    async def test_permission_buttons_show_while_busy_and_resolve_exact_request(self):
        # Simulated app-server RPCs only: no shell command is executed.
        class ApprovalAppServer(CoordinatorAppServer):
            decisions = []

            async def request(self, method, params, **kwargs):
                if method == 'turn/start' and 'actions' not in params.get('outputSchema', {}).get('properties', {}):
                    self.requests.append((method, params))
                    async def first():
                        await asyncio.sleep(.03)
                        await self.approval('first')
                    self.tasks.append(asyncio.create_task(first()))
                    return {'turn': {'id': 'fake-turn'}}
                return await super().request(method, params, **kwargs)

            async def approval(self, request_id):
                await self.notifications.put({'id': request_id, 'method': 'item/commandExecution/requestApproval',
                    'params': {'threadId': 'fake-thread', 'turnId': 'fake-turn', 'itemId': request_id,
                               'command': 'read-only simulated fixture', 'reason': 'test approval',
                               'availableDecisions': ['accept', 'decline']}})

            async def respond_server_request(self, request_id, **kwargs):
                self.decisions.append((request_id, kwargs.get('result')))
                async def next_event():
                    await asyncio.sleep(.1)
                    if request_id == 'first':
                        await self.approval('second')
                    else:
                        value={'status':'completed','full_result':'verified simulated decision',
                               'artifacts':[],'assumptions':[],'unresolved':[],'work_state':{}}
                        await self.notifications.put({'method':'turn/completed','params':{'threadId':'fake-thread',
                            'turn':{'id':'fake-turn','status':'completed','items':[
                                {'type':'agentMessage','phase':'final_answer','text':json.dumps(value)}]}}})
                self.tasks.append(asyncio.create_task(next_event()))

        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); workspace=root/'workspace'; workspace.mkdir()
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root),patch('gander_runtime.codex_coordinator._prepare_codex_home',return_value=root):
                gateway,provider=make_gateway(NATIVE,workspace=workspace,directory=root/'run',binary='fake',
                    model=None,sandbox='workspace-write',transport='default',mode='coordinator',
                    coordinator_timeout=2,app_server_factory=ApprovalAppServer)
                browser=[]
                async def capture(event): browser.append(event)
                async def send(event): pass
                bridge=BrainBridge(NATIVE,gateway,provider,send,capture,root/'run',task_slate_mode='off')
                try:
                    turn=NATIVE['TurnEnvelope'](owner_id=bridge.owner,voice_session_id=bridge.owner,
                        turn_id='permission-test',final_asr='Inspect fixture read only')
                    receipt=await bridge.handler.handle_native_tool_call('task_start',{'name':'fixture inspection'},turn)
                    task_id=receipt['task_ids'][0]
                    bridge.task_ids=[task_id];bridge.call_id='approval-test';bridge.task_calls[task_id]='approval-test'
                    bridge.speaking.add('old-response')
                    bridge.spawn(bridge.watch_status())
                    async def wait_permission(count):
                        for _ in range(100):
                            events=[e for e in browser if e['type']=='brain.task_interaction']
                            if len(events)>=count:return events[-1]
                            await asyncio.sleep(.05)
                        self.fail(f'No permission notice {count}')
                    first=await wait_permission(1)
                    self.assertFalse(bridge.safe_pause())
                    self.assertEqual(first['task_id'],task_id)
                    first_id=first['interaction_id']
                    await bridge.control({'action':'allow_once','task_id':task_id,'interaction_id':first_id})
                    self.assertEqual(ApprovalAppServer.decisions,[('first',{'decision':'accept'})])
                    result=[e for e in browser if e['type']=='brain.control_result'][-1]
                    self.assertEqual(result['receipt']['status'],'ok')
                    self.assertNotEqual(result['current_state']['interaction_id'],first_id)
                    second=await wait_permission(2)
                    second_id=second['interaction_id']
                    self.assertNotEqual(first_id,second_id)
                    await bridge.control({'action':'allow_once','task_id':task_id,'interaction_id':first_id})
                    self.assertEqual(len(ApprovalAppServer.decisions),1)
                    result=[e for e in browser if e['type']=='brain.control_result'][-1]
                    self.assertEqual(result['receipt']['reason'],'permission_not_pending')
                    self.assertEqual(result['current_state']['interaction_id'],second_id)
                    # Race: a permission speech delivery has already been
                    # claimed when the browser denies it. Native cancellation
                    # of that claim must not kill the delivery loop.
                    claimed=asyncio.Event(); release=asyncio.Event(); final_applied=asyncio.Event()
                    async def append(kind, **kwargs):
                        if kwargs['output']['topic']=='interaction':
                            claimed.set(); await release.wait()
                        elif kwargs['output']['topic']=='final':
                            final_applied.set()
                    bridge.append_context=append
                    bridge.speaking.clear(); bridge.spawn(bridge.deliveries())
                    await asyncio.wait_for(claimed.wait(),3)
                    await bridge.control({'action':'deny','task_id':task_id,'interaction_id':second_id})
                    release.set()
                    self.assertEqual(ApprovalAppServer.decisions,[('first',{'decision':'accept'}),('second',{'decision':'decline'})])
                    task=await gateway.wait_task(task_id,timeout=3)
                    self.assertEqual(task.status,'completed')
                    await asyncio.wait_for(final_applied.wait(),3)
                    self.assertFalse(any(e['type']=='brain.error' for e in browser))
                finally:
                    await bridge.close()

    def test_coordinator_contract_is_not_worker_contract(self):
        params={'developerInstructions':'Native planner instructions'}
        instructions=coordinator_rpc_params('thread/start',params,'prompt')['developerInstructions']
        self.assertIn('authoritative user instruction',instructions)
        self.assertNotIn('Gander Brain result contract',instructions)
        self.assertEqual(params['developerInstructions'],'Native planner instructions')
        turn={'input':[{'type':'text','text':'Complex request'}],
              'outputSchema':{'type':'object','properties':{'message':{},'actions':{},'question':{}}}}
        self.assertIs(coordinator_rpc_params('turn/start',turn,'schema'),turn)
        prompt=coordinator_rpc_params('turn/start',turn,'prompt')
        self.assertNotIn('outputSchema',prompt)
        self.assertIn('outputSchema',turn)
        self.assertIn('"actions"',prompt['input'][-1]['text'])
        self.assertEqual(prompt['input'][0],turn['input'][0])

    async def test_native_coordinator_plan_worker_and_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'coordinator-proof.txt').write_text('proof')
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root),patch('gander_runtime.codex_coordinator._prepare_codex_home',return_value=root):
                gateway,provider=make_gateway(NATIVE,workspace=root,directory=root/'run',binary='fake',model=None,
                    sandbox='read-only',transport='default',mode='coordinator',coordinator_timeout=2,
                    app_server_factory=CoordinatorAppServer)
                try:
                    self.assertEqual(gateway.mode,'coordinator')
                    handler=NATIVE['TaskToolHandler'](gateway,'owner',provider_name=provider.name)
                    turn=NATIVE['TurnEnvelope'](owner_id='owner',voice_session_id='session',turn_id='turn',final_asr='Inspect fixture')
                    receipt=await handler.handle_native_tool_call('task_start',{'name':'complex inspection'},turn)
                    self.assertEqual(receipt['status'],'ok',receipt)
                    presentation=gateway.presentation_queue.get_nowait()
                    self.assertEqual(presentation['kind'],'coordinator_plan')
                    self.assertEqual(presentation['turn_id'],'turn')
                    self.assertTrue(presentation['steps'])
                    self.assertTrue((root/'run/coordinator-plans.jsonl').exists())
                    task=await gateway.wait_task(receipt['task_ids'][0],timeout=3)
                    self.assertEqual(task.status,'completed')
                    self.assertIn('coordinator-proof.txt',task.result)
                    self.assertNotEqual(gateway.coordinator.config.runtime_dir,provider.config.runtime_dir)
                finally:
                    await gateway.close();gateway.ledger.close()

    async def test_rejected_native_plan_is_delivered_without_fake_worker_task(self):
        class RejectingPlanner(CoordinatorAppServer):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs);self.planned=True
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root),patch('gander_runtime.codex_coordinator._prepare_codex_home',return_value=root):
                gateway,provider=make_gateway(NATIVE,workspace=root,directory=root/'run',binary='fake',model=None,
                    sandbox='read-only',transport='default',mode='coordinator',coordinator_timeout=2,
                    app_server_factory=RejectingPlanner)
                sent=[];browser=[]
                async def send(event):
                    sent.append(event)
                    if event['type']=='conversation.item.create':
                        await bridge.server({'type':'duplex.input.context.applied','event':{'event_id':event['item']['id'],'epoch':0}})
                    elif event['type']=='input.context.append':
                        await bridge.server({'type':'duplex.input.context.applied','event':{'event_id':event['context']['event_id'],'epoch':0}})
                async def show(event):browser.append(event)
                bridge=BrainBridge(NATIVE,gateway,provider,send,show,root/'run',ack_timeout=.5)
                bridge.live_voice=SimpleNamespace(timeout=1,active=False)
                turn=NATIVE['TurnEnvelope'](owner_id=bridge.owner,voice_session_id=bridge.owner,
                    turn_id='reject-turn',final_asr='List workspace files')
                future=asyncio.get_running_loop().create_future();future.set_result(turn)
                bridge.pending_tool_calls.add('reject')
                try:
                    bridge.spawn(bridge.deliveries())
                    await bridge.start_call({'name':'task_start','call_id':'reject','arguments':'{"name":"file query"}'},future)
                    for _ in range(30):
                        if any(e['type']=='brain.applied' for e in browser):break
                        await asyncio.sleep(.05)
                    self.assertFalse(gateway.ledger.list_tasks(bridge.owner))
                    self.assertTrue(any(e['type']=='brain.applied' for e in browser))
                    failure=next(e['context'] for e in sent if e['type']=='input.context.append')
                    self.assertEqual(failure['call_id'],'reject')
                    self.assertEqual(failure['output']['status'],'failed')
                    self.assertEqual(sum(e['type']=='conversation.item.create' for e in sent),1)
                finally:
                    bridge.live_voice=None
                    await bridge.close()

    async def test_native_coordinator_task_cancel_and_owner_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root),patch('gander_runtime.codex_coordinator._prepare_codex_home',return_value=root):
                gateway,provider=make_gateway(NATIVE,workspace=root,directory=root/'run',binary='fake',model=None,
                    sandbox='read-only',transport='default',mode='coordinator',coordinator_timeout=2,
                    app_server_factory=CoordinatorAppServer)
                try:
                    handler=NATIVE['TaskToolHandler'](gateway,'owner',provider_name=provider.name)
                    other=NATIVE['TaskToolHandler'](gateway,'other',provider_name=provider.name)
                    turn=NATIVE['TurnEnvelope'](owner_id='owner',voice_session_id='session',turn_id='start',final_asr='List workspace files')
                    receipt=await handler.handle_native_tool_call('task_start',{'name':'file query'},turn)
                    self.assertEqual(receipt['status'],'ok')
                    task_id=receipt['task_ids'][0]
                    other_turn=NATIVE['TurnEnvelope'](owner_id='other',voice_session_id='other',turn_id='attempt',final_asr='Cancel task')
                    denied=await other.handle_native_tool_call('task_resolve',{'task':'file query','action':'cancel'},other_turn)
                    self.assertNotEqual(denied['status'],'ok')
                    cancel_turn=NATIVE['TurnEnvelope'](owner_id='owner',voice_session_id='session',turn_id='cancel',final_asr='Cancel file query')
                    cancelled=await handler.handle_native_tool_call('task_resolve',{'task':'file query','action':'cancel'},cancel_turn)
                    self.assertEqual(cancelled['status'],'ok')
                    task=await gateway.wait_task(task_id,timeout=3)
                    self.assertEqual(task.status,'cancelled')
                    self.assertFalse(gateway.ledger.list_tasks('other'))
                finally:
                    await gateway.close();gateway.ledger.close()
