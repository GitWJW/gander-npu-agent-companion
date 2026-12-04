"""Loopback HTTP/WS integration with real native Runtime and fake model/App Server."""
import asyncio
import json
from pathlib import Path
import socket
import base64
import struct
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from urllib.request import urlopen, Request
from urllib.error import HTTPError
import unittest

import uvicorn
import websockets
from server import build_app
from test_bridge import NATIVE, FakeAppServer
from runtime import make_gateway


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_sessions_capacity_isolation_and_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); directories=[]
            async def model(ws):
                async for raw in ws:
                    event=json.loads(raw)
                    await ws.send(json.dumps({'type':'test.echo','value':event.get('value')}))
            async with websockets.serve(model,'127.0.0.1',0) as backend:
                args=SimpleNamespace(backend=f'ws://127.0.0.1:{backend.sockets[0].getsockname()[1]}',
                    model='test-gander',ref_audio=None,runtime_dir=str(root/'runtime'),workspace=str(root),max_sessions=2)
                def factory(directory):
                    directories.append(directory)
                    return make_gateway(NATIVE,workspace=root,directory=directory,binary='fake',
                        model=None,sandbox='read-only',transport='default',app_server_factory=FakeAppServer)
                app=build_app(args,NATIVE,'default',gateway_factory=factory)
                listener=socket.socket();listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
                server=uvicorn.Server(uvicorn.Config(app,log_level='error'))
                serving=asyncio.create_task(server.serve(sockets=[listener]))
                peers=[]
                try:
                    while not server.started: await asyncio.sleep(.02)
                    url=f'ws://127.0.0.1:{port}/v1/realtime'
                    for _ in range(2):
                        peer=await websockets.connect(url);peers.append(peer)
                        self.assertEqual(json.loads(await peer.recv())['type'],'brain.ready')
                    self.assertEqual(len(set(directories)),2)
                    async with websockets.connect(url) as overflow:
                        self.assertEqual(json.loads(await overflow.recv())['code'],'resource_exhausted')
                    for index,peer in enumerate(peers):
                        await peer.send(json.dumps({'type':'session.heartbeat','value':index}))
                        self.assertEqual(json.loads(await peer.recv())['value'],index)
                    await peers[0].close();await asyncio.sleep(.1)
                    replacement=await websockets.connect(url);peers.append(replacement)
                    self.assertEqual(json.loads(await replacement.recv())['type'],'brain.ready')
                    await peers[1].send(json.dumps({'type':'session.heartbeat','value':'still-alive'}))
                    self.assertEqual(json.loads(await peers[1].recv())['value'],'still-alive')
                finally:
                    for peer in peers: await peer.close()
                    server.should_exit=True;await serving;listener.close()

    async def test_direct_access_model_call_native_runtime_and_forwarding(self):
        await self.run_flow(False)

    async def test_voice_transcript_binding_native_runtime_and_feedback(self):
        await self.run_flow(True)

    async def test_live_audio_task_waits_for_asr_and_returns_result(self):
        # Synthetic constant-amplitude PCM is not speech to Silero. Mock only
        # the acoustic classifier so this test exercises the full live gateway.
        class Detector:
            frame_ms = 32
            min_voiced_ms = 160
            candidate_ms = 192

            def __call__(self, frame, active):
                self.strong = struct.unpack_from('<h', frame)[0] != 0
                return self.strong

        with patch('live_voice.transcribe',new=AsyncMock(return_value='List workspace read-only')) as asr,                 patch('server.StreamingSpeechDetector', return_value=Detector()):
            await self.run_flow(False, live=True)
            self.assertTrue(asr.await_count)
            self.assertTrue(all(call.kwargs['context']=='' for call in asr.await_args_list))

    async def run_flow(self, voice, live=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'server-fixture.txt').write_text('fixture', encoding='utf-8')
            received = []
            async def model(ws):
                self.assertIn('duplex=1', ws.request.path)
                epoch = 0
                async for raw in ws:
                    event = json.loads(raw)
                    received.append(event)
                    if event['type'] == 'session.update':
                        self.assertEqual(event['session']['tools'][0]['name'], 'task_start')
                        self.assertEqual(event['session']['initial_user_text'], '' if live else 'List workspace read-only')
                        if live:
                            self.assertEqual([t['name'] for t in event['session']['tools']],
                                             ['task_start','task_send','task_resolve'])
                        self.assertEqual(event['session']['extra_body']['gander_task_slate'], '')
                        await ws.send(json.dumps({'type':'session.created','session':{'id':'model-session'}}))
                        await ws.send(json.dumps({'type':'session.updated','session':{'id':'model-session'}}))
                        call={'type':'response.output_item.done','item':{'type':'function_call',
                              'name':'task_start','call_id':'call-test','arguments':'{"name":"directory"}'}}
                        if not live:
                            await ws.send(json.dumps(call))
                            await ws.send(json.dumps(call))
                        # Actual Realtime response events may contain explicit nulls.
                        # Receiving them after a model tool call must preserve the task.
                        await ws.send(json.dumps({'type': 'response.created', 'response': {
                            'id': 'next-response', 'status_details': None, 'output': None,
                            'metadata': {'duplex_event': None}}}))
                        await ws.send(json.dumps({'type': 'response.done', 'response': {
                            'id': 'next-response', 'status': 'completed', 'output': []}}))
                    elif event['type'] == 'conversation.item.create':
                        await ws.send(json.dumps({'type': 'duplex.input.context.applied',
                            'event': {'event_id': event['item']['id'], 'epoch': epoch}}))
                    elif event['type'] == 'input.context.append':
                        ctx=event['context']
                        kind='replaced' if ctx['kind']=='task_slate' else 'applied'
                        epoch += kind=='replaced'
                        await ws.send(json.dumps({'type':'duplex.input.context.'+kind,
                            'event':{'event_id':ctx['event_id'],'epoch':epoch}}))
                    elif event['type'] == 'input_audio_buffer.append':
                        await ws.send(json.dumps({'type':'test.audio_received'}))
                        if live and not any(e['type']=='conversation.item.create' for e in received):
                            await ws.send(json.dumps({'type':'response.output_item.done','item':{
                                'type':'function_call','name':'task_start','call_id':'call-test',
                                'arguments':'{"name":"directory"}'}}))
            async with websockets.serve(model,'127.0.0.1',0) as backend:
                port=backend.sockets[0].getsockname()[1]
                args=SimpleNamespace(backend=f'ws://127.0.0.1:{port}', model='test-gander',ref_audio=None,
                    runtime_dir=str(root/'runtime'),workspace=str(root),
                    asr_url='http://native-asr.test' if voice or live else None)
                def factory(directory):
                    return make_gateway(NATIVE,workspace=root,directory=directory,binary='fake',
                        model=None,sandbox='read-only',transport='default',app_server_factory=FakeAppServer)
                app=build_app(args,NATIVE,'default',gateway_factory=factory)
                listener=socket.socket();listener.bind(('127.0.0.1',0))
                ui_port=listener.getsockname()[1]
                server=uvicorn.Server(uvicorn.Config(app,log_level='error'))
                serve=asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    for _ in range(100):
                        if server.started: break
                        await asyncio.sleep(.02)
                    self.assertTrue(server.started)
                    def assets():
                        base=f'http://127.0.0.1:{ui_port}'
                        with urlopen(base,timeout=5) as response:
                            html=response.read().decode()
                            self.assertIn('brainTaskList',html)
                            self.assertNotIn('Brain controls',html)
                            self.assertNotIn('brainChatExport',html)
                            self.assertNotIn('Latest transcript',html)
                            self.assertNotIn('brainToken',html)
                            self.assertIn('Realtime Agent',html)
                            self.assertIn('id="taskNotice"',html)
                            self.assertIn('id="uploadDialog"',html)
                            self.assertIn('id="settingsDialog"',html)
                            self.assertIn('legacy-shell',html)
                            self.assertNotIn('__BRIDGE_',html)
                            ids=re.findall(r'\bid="([^"]+)"',html)
                            self.assertEqual(len(ids),len(set(ids)))
                        with urlopen(base+'/static/app.js',timeout=5) as response:
                            self.assertIn('window.BrainUI.attach(current)',response.read().decode())
                        with urlopen(base+'/brain.js',timeout=5) as response:
                            self.assertIn('brain.live',response.read().decode())
                        with urlopen(base+'/brain-chat.js',timeout=5) as response:
                            self.assertIn('BrainChat',response.read().decode())
                        for asset in ('app.css','adapter.css','adapter.js'):
                            with urlopen(base+'/console/'+asset,timeout=5) as response:
                                self.assertGreater(len(response.read()),100)
                        with urlopen(base+'/brain/workspace',timeout=5) as response:
                            listing=json.load(response)
                            self.assertFalse(listing['upload_enabled'])
                            self.assertTrue(any(e['name']=='server-fixture.txt' for e in listing['entries']))
                        with urlopen(base+'/brain/workspace/file?path=server-fixture.txt',timeout=5) as response:
                            self.assertEqual(response.read(),b'fixture')
                        with self.assertRaises(HTTPError) as outside:
                            urlopen(base+'/brain/workspace/file?path=..%2Foutside.txt',timeout=5)
                        self.assertEqual(outside.exception.code,403)
                        with self.assertRaises(HTTPError) as upload:
                            urlopen(Request(base+'/brain/workspace/upload?name=new.txt',data=b'new'),timeout=5)
                        self.assertEqual(upload.exception.code,403)
                    await asyncio.to_thread(assets)
                    transcript = None
                    if voice:
                        def post(body=b'\x00\x01'*1600):
                            req=Request(f'http://127.0.0.1:{ui_port}/brain/transcribe',data=body)
                            with urlopen(req,timeout=5) as response: return json.load(response)
                        with patch('server.transcribe',new=AsyncMock(return_value='List workspace read-only')) as asr:
                            transcript=await asyncio.to_thread(post)
                            self.assertEqual(asr.await_args.args[1],b'\x00\x01'*1600)
                        with self.assertRaises(HTTPError) as empty:
                            await asyncio.to_thread(post,b'')
                        self.assertEqual(empty.exception.code,400)
                    url=f'ws://127.0.0.1:{ui_port}/v1/realtime'
                    self.assertEqual(received,[])
                    with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root):
                        async with websockets.connect(url) as client:
                            for invalid in ['not json','[]']:
                                await client.send(invalid)
                            startup=[]
                            while sum(e['type']=='brain.error' for e in startup)<2:
                                startup.append(json.loads(await asyncio.wait_for(client.recv(),5)))
                            binding=({'type':'brain.bind','transcript_id':transcript['transcript_id'],
                                      'text':'untrusted replacement'} if voice else
                                     {'type':'brain.bind','text':'List workspace read-only'})
                            await client.send(json.dumps({'type':'brain.live'} if live else binding))
                            await client.send(json.dumps({'type':'session.update','session':{}}))
                            if live:
                                await client.send(json.dumps({'type':'brain.asr_language','language':'en'}))
                                await client.send(json.dumps({'type':'brain.asr_context',
                                    'context':'legacy client vocabulary'}))
                                speech=struct.pack('<h',6000)*8000
                                await client.send(json.dumps({'type':'input_audio_buffer.append',
                                    'audio':base64.b64encode(speech).decode()}))
                                await asyncio.sleep(.05)  # tool arrives before ASR final
                                await client.send(json.dumps({'type':'input_audio_buffer.append',
                                    'audio':base64.b64encode(b'\0\0'*16000).decode()}))
                            else:
                                await client.send(json.dumps({'type':'input_audio_buffer.append','audio':'AA=='}))
                            events=list(startup)
                            for _ in range(40):
                                event=json.loads(await asyncio.wait_for(client.recv(),5));events.append(event)
                                if event['type']=='brain.applied': break
                            self.assertTrue(any(e['type']=='brain.applied' for e in events))
                            self.assertTrue(any(e['type']=='test.audio_received' for e in events))
                            snapshots=[e for e in events if e['type']=='brain.task_snapshot']
                            self.assertEqual(snapshots[-1]['status'],'completed')
                            self.assertIn('server-fixture.txt',snapshots[-1]['result'])
                            bound=next(e for e in events if e['type']==('brain.turn_final' if live else 'brain.bound'))
                            self.assertEqual(bound['source'],'live_voice_asr' if live else 'voice_asr' if voice else 'explicit_text')
                            if live:
                                accepted=next(e for e in events if e['type']=='brain.accepted')
                                self.assertEqual(accepted['objective'],'List workspace read-only')
                                self.assertEqual(accepted['turn_id'],bound['turn_id'])
                                self.assertTrue(any(e['type']=='brain.turn_waiting' for e in events))
                                self.assertTrue(any(e['type']=='brain.asr_language' and e['language']=='en' for e in events))
                                detected=next(i for i,e in enumerate(events) if e['type']=='brain.task_detected')
                                accepted_index=next(i for i,e in enumerate(events) if e['type']=='brain.accepted')
                                final_index=next(i for i,e in enumerate(events) if e['type']=='brain.turn_final')
                                self.assertLess(detected,final_index)
                                self.assertLess(detected,accepted_index)
                            if voice:
                                self.assertEqual(bound['audio_sha256'],transcript['audio_sha256'])
                                await client.send(json.dumps(binding))
                                while True:
                                    event=json.loads(await asyncio.wait_for(client.recv(),5))
                                    if event['type']=='brain.error': break
                                self.assertIn('immutable',event['message'])
                    self.assertEqual(len([e for e in received if e['type']=='conversation.item.create']),1)
                    contexts = [e['context'] for e in received if e['type']=='input.context.append']
                    self.assertTrue(contexts)
                    self.assertTrue(all(c['kind']=='runtime_event' for c in contexts))
                    self.assertTrue(all(c['epoch']==0 and c['call_id']=='call-test' for c in contexts))
                    self.assertIn('server-fixture（文本文件）', contexts[-1]['output']['content'])
                finally:
                    server.should_exit=True
                    await asyncio.wait_for(serve,10)


if __name__=='__main__':
    unittest.main()
