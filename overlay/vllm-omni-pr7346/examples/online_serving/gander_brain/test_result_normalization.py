import asyncio,json,tempfile,unittest
from pathlib import Path
from result_normalization import normalize_result,WorkerResultQueue


def result(status='completed'):
    return {'status':status,'full_result':'actual output: brain-proof.txt','artifacts':[], 'assumptions':[], 'unresolved':[],
        'work_state':{'completed':['real tool ran'],'artifacts':[],'decisions':[],'next_step':None}}

class ResultNormalizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_evidence_write_failure_does_not_drop_worker_completion(self):
        from unittest.mock import patch
        queue=asyncio.Queue()
        wrapper=WorkerResultQueue(queue,Path('unused.jsonl'),lambda:False)
        await queue.put({'method':'item/completed','params':{'item':{
            'type':'agentMessage','text':'Result:\n'+json.dumps(result())}}})
        with patch('pathlib.Path.open',side_effect=OSError('disk error')):
            message=await wrapper.get()
        self.assertEqual(json.loads(message['params']['item']['text']),result())
    def test_valid_result_unchanged(self):
        raw=json.dumps(result(),indent=2);self.assertEqual(normalize_result(raw),raw)

    def test_prefix_fence_and_string_wrappers(self):
        raw=json.dumps(result())
        for text in ['Here is the result:\n'+raw,'```json\n'+raw+'\n```',json.dumps('Here is the result:\n'+raw)]:
            self.assertEqual(json.loads(normalize_result(text)),result())

    def test_invalid_ambiguous_and_empty_are_not_success(self):
        raw=json.dumps(result())
        invalid=result();invalid['full_result']=''
        for text in [raw+'\n'+raw,'prefix {"status":"unknown"}',
                     'prefix '+raw[:-3],'prefix '+raw+' extra commentary','prefix '+json.dumps({'message':'plan','actions':[]})]:
            self.assertEqual(normalize_result(text),text)

    def test_empty_success_is_downgraded(self):
        value=result();value['full_result']=''
        fixed=json.loads(normalize_result(json.dumps(value)))
        self.assertEqual(fixed['status'],'partial')
        self.assertIn('Empty or missing full_result',fixed['unresolved'])

    def test_failure_status_preserved(self):
        raw='Summary:\n'+json.dumps(result('failed'))
        self.assertEqual(json.loads(normalize_result(raw))['status'],'failed')

    def test_duplicate_keys_and_invalid_types_not_repaired(self):
        raw=json.dumps(result()).replace('"status": "completed"','"status": "failed", "status": "completed"')
        self.assertEqual(normalize_result('prefix '+raw),'prefix '+raw)
        invalid=result();invalid['status']=[]
        raw='prefix '+json.dumps(invalid)
        self.assertEqual(normalize_result(raw),raw)

    async def test_native_worker_receives_normalized_terminal_result(self):
        from unittest.mock import patch
        from runtime import make_gateway
        from test_bridge import NATIVE,FakeAppServer
        class FramedWorker(FakeAppServer):
            async def request(self,method,params,**kwargs):
                if method!='turn/start': return await super().request(method,params,**kwargs)
                async def done():
                    await asyncio.sleep(.01)
                    await self.notifications.put({'method':'turn/completed','params':{'threadId':'fake-thread','turn':{
                        'id':'fake-turn','status':'completed','items':[{'type':'agentMessage','phase':'final_answer',
                        'text':'Here is the result:\n'+json.dumps(result())}]}}})
                self.tasks.append(asyncio.create_task(done()))
                return {'turn':{'id':'fake-turn'}}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);native={**NATIVE,'CodexAppServer':FramedWorker}
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root):
                gateway,provider=make_gateway(native,workspace=root,directory=root/'runtime',binary='fake',
                    model=None,sandbox='read-only',transport='default',output_mode='prompt')
                try:
                    handler=native['TaskToolHandler'](gateway,'owner',provider_name=provider.name)
                    turn=native['TurnEnvelope'](owner_id='owner',voice_session_id='session',turn_id='turn',final_asr='Inspect fixture')
                    receipt=await handler.handle_native_tool_call('task_start',{'name':'inspection'},turn)
                    task=await gateway.wait_task(receipt['task_ids'][0],timeout=3)
                    self.assertEqual(task.status,'completed')
                    self.assertEqual(task.result,result()['full_result'])
                    self.assertTrue((root/'runtime/worker-result-repairs.jsonl').exists())
                finally:
                    await gateway.close();gateway.ledger.close()

    async def test_queue_keeps_raw_evidence_and_excludes_coordinator(self):
        with tempfile.TemporaryDirectory() as tmp:
            original=asyncio.Queue();path=Path(tmp)/'repairs.jsonl';coordinator=False
            queue=WorkerResultQueue(original,path,lambda:coordinator)
            raw={'method':'turn/completed','params':{'turn':{'items':[{'type':'agentMessage','text':'Result:\n'+json.dumps(result())}]}}}
            await queue.put(raw);fixed=await queue.get()
            self.assertNotEqual(fixed,raw)
            record=json.loads(path.read_text());self.assertEqual(record['raw'],raw)
            coordinator=True;await queue.put(raw);self.assertEqual(await queue.get(),raw)
            await queue.put(None);self.assertIsNone(await queue.get())
