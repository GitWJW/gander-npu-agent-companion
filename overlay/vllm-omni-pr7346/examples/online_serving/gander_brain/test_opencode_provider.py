"""Provider contract tests; opt-in actual OpenCode CLI with a local fake LLM.

The model fixture produces deterministic, harmless workspace tool calls. It
is not a Qwen/DeepSeek accuracy test. The CLI and MCP tools are real.
"""
import asyncio
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from runtime import load_native, make_gateway
from test_bridge import NATIVE, REPO
from opencode_provider import OpenCodeSettings, opencode_config, parse_worker_result, completed_workspace_tools, realtime_delivery_plan
from types import SimpleNamespace

MARKER='OpenCode real MCP verification'

class ModelFixture:
    def __init__(self):
        self.app=FastAPI();self.calls=[];self.counter=0
        @self.app.get('/v1/models')
        async def models():return {'object':'list','data':[{'id':'gander-fixture','object':'model','owned_by':'fixture'}]}
        @self.app.post('/v1/chat/completions')
        async def chat(req:Request):
            body=await req.json();self.calls.append(body);self.counter+=1
            tools={t['function']['name'] for t in body.get('tools') or [] if t.get('type')=='function'}
            msgs=body['messages'];users=[m for m in msgs if m['role']=='user'];last=users[-1]['content'] if users else ''
            text=last if isinstance(last,str) else json.dumps(last,ensure_ascii=False)
            tool_result=msgs[-1]['role']=='tool'
            names=[m.get('tool_calls',[{}])[0].get('function',{}).get('name') for m in msgs if m.get('tool_calls')]
            content=None;call=None
            if 'Authoritative snapshot:' in text:
                snapshot=json.loads(text.split('Authoritative snapshot:\n',1)[1]);turn=snapshot.get('turn') or {}
                instruction=turn.get('final_asr') or 'Create opencode-proof.md and verify it'
                policy=None
                if 'HOLD_POLICY_TEST' in instruction:
                    policy={'notify':[],'ask':[],'delegate':[],'allow':[],'confirm':[],'deny':[],
                            'delivery':{'milestone':'hold','interaction':'safe_pause','final':'hold','activity':'hold','activity_window_ms':0}}
                content=json.dumps({'message':'准备执行测试工作区任务','actions':[{'type':'start','instruction':instruction,'provider':'opencode','effort':'balanced','policy':policy}],'question':None},ensure_ascii=False)
                if 'MALFORMED_PLAN_TEST' in instruction and 'previous planning response failed' not in text:
                    content='invalid planner JSON'
            elif 'Gander result-format correction only' in text:
                assert not any(name.startswith('gander_workspace_') for name in tools),tools
                content=json.dumps(self.result('__KEEP_PREVIOUS_ANSWER__' if 'set full_result exactly to' in text else MARKER,[]))
            elif 'CONTINUE_FORMAT_TEST' in text:
                content='{"status":"completed","full_result":"quoted "value""}'
            elif 'FORMAT_RETRY_TEST' in text:
                if tool_result:
                    content=MARKER
                else:call=('gander_workspace_read_text',{'path':'proof.md'})
            elif 'Gander\'s execution Worker' not in text and not tool_result:
                content='fixture title'
            elif 'SLOW_TEST' in text and not tool_result:
                await asyncio.sleep(5);content=json.dumps(self.result('delayed',[]))
            elif 'STEER_TEST' in text and not tool_result:
                await asyncio.sleep(2);content=json.dumps(self.result('initial response',[]))
            elif 'BAD_RESULT' in text:
                content='not structured'
            elif '取货' in text:
                if tool_result and names and names[-1]=='gander_workspace_read_text':
                    await asyncio.sleep(10)  # Keep task active during the browser voice replay.
                    actual=json.dumps(msgs[-1].get('content'),ensure_ascii=False)
                    content=json.dumps(self.result('本地测试记录：松柏七号。' if '松柏七号' in actual else '未找到测试暗号',[]),ensure_ascii=False)
                else:call=('gander_workspace_read_text',{'path':'pickup-code.md'})
            elif 'QUESTION_TEST' in text and 'question' not in names:
                call=('question',{'questions':[{'question':'请提供准确的软件技术名称','header':'确认主题','options':[{'label':'Java 17','description':'Java 软件开发'},{'label':'Python','description':'Python 软件开发'}],'multiple':False}]})
            elif tool_result and names and names[-1]=='question':
                call=('gander_workspace_write_text',{'path':'opencode-proof.md','content':MARKER+' Java 17'})
            elif tool_result and names and names[-1]=='gander_workspace_write_text':
                call=('gander_workspace_read_text',{'path':'opencode-proof.md'})
            elif tool_result and names and names[-1]=='gander_workspace_read_text':
                content=json.dumps(self.result(MARKER,[{'name':'proof','ref':'opencode-proof.md','description':'verified file'}]),ensure_ascii=False)
            elif 'CONTINUE_TEST' in text:
                content=json.dumps(self.result('续接成功',[]),ensure_ascii=False)
            else:
                call=('gander_workspace_write_text',{'path':'opencode-proof.md','content':MARKER})
            if call and call[0] not in tools:
                # Never simulate an unavailable tool as a success.
                content=json.dumps({'status':'failed','full_result':'fixture expected tool missing: '+call[0]});call=None
            if call:
                delta={'role':'assistant','tool_calls':[{'index':0,'id':f'call_{self.counter}','type':'function','function':{'name':call[0],'arguments':json.dumps(call[1],ensure_ascii=False)}}]};finish='tool_calls'
            else:delta={'role':'assistant','content':content};finish='stop'
            out={'id':f'chatcmpl-{self.counter}','object':'chat.completion.chunk','created':1,'model':'gander-fixture','choices':[{'index':0,'delta':delta,'finish_reason':None}]}
            end={**out,'choices':[{'index':0,'delta':{},'finish_reason':finish}]}
            async def stream():
                yield 'data: '+json.dumps(out,ensure_ascii=False)+'\n\n'
                yield 'data: '+json.dumps(end)+'\n\n'
                yield 'data: [DONE]\n\n'
            return StreamingResponse(stream(),media_type='text/event-stream')
    @staticmethod
    def result(text,artifacts):
        return {'status':'completed','full_result':text,'artifacts':artifacts,'assumptions':[],'unresolved':[],
                'work_state':{'completed':[],'artifacts':[],'decisions':[],'next_step':None}}

class OpenCodeUnitTests(unittest.TestCase):
    def test_configure_custom_model_and_isolation(self):
        settings=OpenCodeSettings('opencode','http://localhost:8000/v1','Qwen/Qwen3-32B','DeepSeek-R1',write_approval='ask')
        cfg=opencode_config(settings,Path('/tmp'), 'workspace-write')
        self.assertEqual(cfg['model'],'gander-local/Qwen/Qwen3-32B')
        self.assertEqual(cfg['provider']['gander-local']['options']['baseURL'],'http://localhost:8000/v1')
        self.assertEqual(cfg['agent']['gander-planner']['permission'],{'*':'deny'})
        self.assertEqual(cfg['agent']['gander-worker']['permission']['gander_workspace_write_text'],'ask')
        self.assertNotIn('gander_workspace_write_text',opencode_config(settings,Path('/tmp'),'read-only')['agent']['gander-worker']['permission'])
        self.assertIn('DeepSeek-R1',cfg['provider']['gander-local']['models'])
    def test_delivery_keeps_explicit_silence_but_not_quiet_progress(self):
        from gander_runtime.coordination import CoordinatorPlan, CreateTaskCommand, ContractBody, DeliveryPolicy, SendTaskCommand
        from dataclasses import replace
        body=replace(ContractBody.default(),delivery_policy=DeliveryPolicy(final='hold',interaction='safe_pause'))
        plan=CoordinatorPlan('accepted',commands=(CreateTaskCommand('report','report','report','opencode',contract_body=body),))
        def normalized(text):
            return realtime_delivery_plan(plan,SimpleNamespace(turn=SimpleNamespace(final_asr=text))).commands[0].contract_body
        self.assertEqual(normalized('不用汇报进度，完成后告诉我').delivery_policy.final,'safe_pause')
        self.assertEqual(normalized('编写报告，完成后不用告诉我').delivery_policy.final,'hold')
        self.assertEqual(normalized('编写报告，完成后不用告诉我').delivery_policy.interaction,'safe_pause')
        self.assertTrue(any(r.key=='final.completed' for r in normalized('帮我编写报告').notify_policy.milestones))
        extra=replace(plan,commands=(*plan.commands,SendTaskCommand('not-a-task','progress')))
        repaired=realtime_delivery_plan(extra,SimpleNamespace(turn=SimpleNamespace(final_asr='写报告',frontbrain_action='task_start')))
        self.assertEqual(len(repaired.commands),1)
        self.assertIsInstance(repaired.commands[0],CreateTaskCommand)

    def test_format_correction_evidence_is_current_and_successful(self):
        def msg(parent,status):
            return {'info':{'parentID':parent},'parts':[{'type':'tool','tool':'gander_workspace_read_text',
                'state':{'status':status,'input':{'path':'proof.md'}}}]}
        self.assertEqual(completed_workspace_tools([msg('old','completed')],'new'),[])
        self.assertEqual(completed_workspace_tools([msg('new','completed'),msg('new','error')],'new'),[])
        self.assertEqual(completed_workspace_tools([msg('old','error'),msg('new','completed')],'new'),
            [{'tool':'gander_workspace_read_text','path':'proof.md'}])

    def test_no_secret_in_url_and_no_fabricated_result(self):
        with self.assertRaises(ValueError):OpenCodeSettings('opencode','http://user:secret@localhost/v1','name')
        req=SimpleNamespace(task_id='task',lineage_id='lineage',generation=1)
        self.assertEqual(parse_worker_result(req,{'parts':[{'type':'text','text':'not json'}]},Path('/tmp')).status,'partial')
        self.assertEqual(parse_worker_result(req,{'parts':[]},Path('/tmp')).status,'failed')

@unittest.skipUnless(os.environ.get('GANDER_TEST_OPENCODE_BIN'),'requires explicit actual OpenCode binary')
class OpenCodeRealTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.fixture=ModelFixture()
        self.listener=socket.socket();self.listener.bind(('127.0.0.1',0));self.listener.listen(128)
        self.port=self.listener.getsockname()[1]
        self.uv=uvicorn.Server(uvicorn.Config(self.fixture.app,log_level='warning'))
        self.serving=asyncio.create_task(self.uv.serve(sockets=[self.listener]))
        while not self.uv.started:await asyncio.sleep(.02)
        self.gateways=[]
    async def asyncTearDown(self):
        for gw in self.gateways:
            await gw.close();gw.ledger.close()
        self.uv.should_exit=True;await self.serving;self.listener.close();self.temp.cleanup()
    def gateway(self,mode,approval='allow',sandbox='workspace-write'):
        work=self.root/(mode+'-'+approval+'-'+sandbox);work.mkdir()
        settings=OpenCodeSettings(os.environ['GANDER_TEST_OPENCODE_BIN'],f'http://127.0.0.1:{self.port}/v1','gander-fixture',write_approval=approval,timeout=60)
        gw,provider=make_gateway(NATIVE,workspace=work,directory=work/'runtime',binary='not-codex',model=None,sandbox=sandbox,transport=None,mode=mode,backend_cli='opencode',opencode_settings=settings,coordinator_timeout=30)
        self.gateways.append(gw)
        owner='owner-'+mode+'-'+approval
        handler=NATIVE['TaskToolHandler'](gw,owner,provider_name=provider.name)
        def turn(text,tid):return NATIVE['TurnEnvelope'](owner_id=owner,voice_session_id=owner,turn_id=tid,final_asr=text)
        return gw,provider,handler,turn,work,owner
    async def wait_interaction(self,gw,owner,kind):
        async with asyncio.timeout(50):
            while True:
                items=[i for i in gw.ledger.list_interactions(owner) if i.state=='pending' and i.kind==kind]
                if items:return items[0]
                await asyncio.sleep(.2)
    async def test_real_lean_and_coordinator_file_and_continuation(self):
        for mode in ('lean','coordinator'):
            gw,p,h,turn,work,owner=self.gateway(mode)
            try:
                receipt=await h.handle_native_tool_call('task_start',{'name':'fixture document'},turn('Create opencode-proof.md and verify its contents','start'))
                self.assertEqual(receipt['status'],'ok',receipt)
                task=await gw.wait_task(receipt['task_ids'][0],timeout=60)
                self.assertEqual(task.status,'completed',task.result)
                self.assertEqual((work/'opencode-proof.md').read_text(),MARKER)
                follow=await h.handle_native_tool_call('task_send',{'task':task.name,'lane':'main'},turn('CONTINUE_TEST report completion','follow'))
                self.assertEqual(follow['status'],'ok',follow)
                follow_task=await gw.wait_task(follow['task_ids'][0],timeout=60)
                self.assertEqual(follow_task.status,'completed',follow_task.result)
                self.assertEqual(len({run.backend_session_id for run in gw.ledger.list_runs(owner)}),1)
                print('REAL',mode,task.status,task.result,'continuation',follow_task.status,flush=True)
                if mode=='coordinator':
                    self.assertTrue(any('Authoritative snapshot:' in str(c.get('messages')) for c in self.fixture.calls))
            finally:await gw.close()
        for call in self.fixture.calls:
            names={t['function']['name'] for t in call.get('tools') or [] if t.get('type')=='function'}
            self.assertFalse(names & {'bash','edit','write','task','webfetch','read'})
    async def test_real_coordinator_hold_recovers_final_delivery(self):
        gw,p,h,turn,work,owner=self.gateway('coordinator')
        r=await h.handle_native_tool_call('task_start',{'name':'report'},turn('HOLD_POLICY_TEST MALFORMED_PLAN_TEST create opencode-proof.md and verify; 不用汇报进度','start'))
        self.assertEqual(r['status'],'ok',r)
        tid=r['task_ids'][0]
        task=await gw.wait_task(tid,timeout=60)
        self.assertEqual(task.status,'completed')
        contract=gw.ledger.get_contract(tid)
        self.assertEqual(contract.body.delivery_policy.final,'safe_pause')
        self.assertEqual(contract.body.delivery_policy.aggregate,'hold')
        self.assertTrue(any(x.key=='final.completed' for x in contract.body.notify_policy.milestones))
        self.assertTrue(any(d.task_id==tid and d.topic=='final' for d in gw.pending_deliveries(owner)))
        print('PASS planner hold normalized; actual final delivery queued',flush=True)

    async def test_real_question_and_permission(self):
        gw,p,h,turn,work,owner=self.gateway('lean','ask')
        r=await h.handle_native_tool_call('task_start',{'name':'question fixture'},turn('QUESTION_TEST ask name then create a report','start'))
        tid=r['task_ids'][0];question=await self.wait_interaction(gw,owner,'choice')
        answer=await gw.task_send('main',owner_id=owner,turn=turn('Java 17','answer'),expected_task_id=tid,expected_interaction_id=question.interaction_id)
        self.assertEqual(answer.status,'ok')
        approval=await self.wait_interaction(gw,owner,'permission')
        self.assertFalse((work/'opencode-proof.md').exists())
        result=await gw.task_resolve('allow_once',owner_id=owner,turn=turn('allow_once','allow'),ref='question fixture',expected_task_id=tid,expected_interaction_id=approval.interaction_id)
        self.assertEqual(result.status,'ok',result)
        task=await gw.wait_task(tid,timeout=60)
        self.assertEqual(task.status,'completed',task.result)
        self.assertIn('Java 17',(work/'opencode-proof.md').read_text());print('REAL question and scoped permission',task.status,flush=True)

    async def test_real_cancel_active_update_and_invalid_result(self):
        gw,p,h,turn,work,owner=self.gateway('lean')
        r=await h.handle_native_tool_call('task_start',{'name':'delayed'},turn('SLOW_TEST wait','start'))
        tid=r['task_ids'][0]
        async with asyncio.timeout(30):
            while not any('SLOW_TEST' in str(c.get('messages')) for c in self.fixture.calls):await asyncio.sleep(.1)
        cancelled=await h.handle_native_tool_call('task_resolve',{'action':'cancel','task':'delayed'},turn('取消','cancel'))
        self.assertEqual(cancelled['status'],'ok')
        self.assertEqual((await gw.wait_task(tid,timeout=30)).status,'cancelled')
        r=await h.handle_native_tool_call('task_start',{'name':'steered'},turn('STEER_TEST initial task','steer-start'))
        async with asyncio.timeout(30):
            while not any('STEER_TEST' in str(c.get('messages')) for c in self.fixture.calls):await asyncio.sleep(.1)
        update=await h.handle_native_tool_call('task_send',{'task':'steered','lane':'main'},turn('CONTINUE_TEST additional instruction','update'))
        self.assertEqual(update['status'],'ok',update)
        t=await gw.wait_task(r['task_ids'][0],timeout=30)
        self.assertEqual(t.status,'completed',t.result);self.assertIn('续接成功',t.result)
        r=await h.handle_native_tool_call('task_start',{'name':'bad'},turn('BAD_RESULT invalid output','bad'))
        self.assertEqual((await gw.wait_task(r['task_ids'][0],timeout=30)).status,'partial')
        print('REAL cancel, next-turn steering, invalid result classification passed',flush=True)

    async def test_real_format_correction_no_tool_reexecution(self):
        gw,p,h,turn,work,owner=self.gateway('lean')
        (work/'proof.md').write_text(MARKER)
        r=await h.handle_native_tool_call('task_start',{'name':'format correction'},turn('FORMAT_RETRY_TEST read proof.md','start'))
        task=await gw.wait_task(r['task_ids'][0],timeout=60)
        self.assertEqual(task.status,'completed',task.result)
        self.assertIn(MARKER,task.result)
        retries=[c for c in self.fixture.calls if 'Gander result-format correction only' in str(c.get('messages',[])[-1])]
        self.assertEqual(len(retries),1)
        self.assertEqual((work/'proof.md').read_text(),MARKER)
        follow=await h.handle_native_tool_call('task_send',{'task':task.name,'lane':'main'},turn('CONTINUE_FORMAT_TEST summarize prior result','follow'))
        self.assertEqual(follow['status'],'ok',follow)
        later=await gw.wait_task(follow['task_ids'][0],timeout=60)
        self.assertEqual(later.status,'completed',later.result)
        self.assertEqual(len({run.backend_session_id for run in gw.ledger.list_runs(owner)}),1)

    async def test_real_read_only_and_permission_denied(self):
        gw,p,h,turn,work,owner=self.gateway('lean',sandbox='read-only')
        r=await h.handle_native_tool_call('task_start',{'name':'read-only'},turn('Create opencode-proof.md','start'))
        self.assertNotEqual((await gw.wait_task(r['task_ids'][0],timeout=30)).status,'completed')
        self.assertFalse((work/'opencode-proof.md').exists())
        await gw.close()
        gw,p,h,turn,work,owner=self.gateway('lean','ask')
        r=await h.handle_native_tool_call('task_start',{'name':'denied'},turn('Create opencode-proof.md','start'))
        tid=r['task_ids'][0];approval=await self.wait_interaction(gw,owner,'permission')
        result=await gw.task_resolve('deny',owner_id=owner,turn=turn('deny','deny'),ref='denied',expected_task_id=tid,expected_interaction_id=approval.interaction_id)
        self.assertEqual(result.status,'ok',result)
        t=await gw.wait_task(tid,timeout=30)
        self.assertNotEqual(t.status,'completed',t.result);self.assertFalse((work/'opencode-proof.md').exists())
        print('REAL read-only and declined permission passed',flush=True)
