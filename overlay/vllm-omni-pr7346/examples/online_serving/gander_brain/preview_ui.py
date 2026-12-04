"""Local UI fixture only: no GPU, no real Codex account, temporary workspace."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import uvicorn
import websockets
from server import build_app
from test_bridge import NATIVE, FakeAppServer
from runtime import make_gateway


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);(root/'brain-proof.txt').write_text('UI fixture: real temporary file',encoding='utf-8')
        (root/'notes').mkdir();(root/'notes'/'readme.txt').write_text('Nested preview',encoding='utf-8')
        async def model(ws):
            async for raw in ws:
                event=json.loads(raw)
                if event['type']=='session.update':
                    await ws.send(json.dumps({'type':'session.created','session':{'id':'ui-fixture'}}))
                    await ws.send(json.dumps({'type':'session.updated','session':{'id':'ui-fixture'}}))
        async with websockets.serve(model,'127.0.0.1',0) as backend:
            args=SimpleNamespace(backend=f'ws://127.0.0.1:{backend.sockets[0].getsockname()[1]}',
                model='gander-ui-fixture',ref_audio=None,workspace=str(root),runtime_dir=str(root/'runtime'),
                asr_url='http://127.0.0.1:8995',allow_workspace_upload=True)
            def factory(directory):return make_gateway(NATIVE,workspace=root,directory=directory,binary='fake',
                model=None,sandbox='read-only',transport='default',app_server_factory=FakeAppServer)
            with patch('gander_runtime.providers.codex._prepare_codex_home',return_value=root):
                app=build_app(args,NATIVE,'default',gateway_factory=factory)
                await uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=18884,log_level='warning')).serve()


if __name__=='__main__':asyncio.run(main())
