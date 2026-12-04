# SPDX-License-Identifier: Apache-2.0
"""Launch an optional CPU lean Brain bridge beside the vLLM-Omni GPU server."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import re
import time
from pathlib import Path
import uuid
import hashlib
from types import SimpleNamespace

import uvicorn
import websockets
from fastapi import WebSocket, WebSocketDisconnect, Request, HTTPException
from fastapi.responses import Response
from examples.online_serving.realtime_web import server as shared

from bridge import BrainBridge
from runtime import load_native, make_gateway, codex_transport
from voice import MAX_BYTES, Transcripts, transcribe
from live_voice import LiveVoice, StreamingSpeechDetector
from asr_context import WorkspaceVocabulary
from conversation_interrupt import ConversationInterruptRecovery
from workspace_ui import install_workspace_routes
from deployment import deployment_os, codex_binary, local_path, configure_asyncio, platform_instructions

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
LOGGER = logging.getLogger('uvicorn.error')


async def conversation_proxy(args, browser, to_browser):
    """Forward Gander events and optionally transcribe a copy of microphone PCM."""
    url = shared._join_ws_url(args.backend, '/v1/realtime', browser.url.query)
    live = None
    recovery = None

    async def emit(kind, **data):
        if kind in {'speech_started', 'speech_candidate', 'asr_started', 'turn_final', 'speech_discarded', 'subtitle_unavailable', 'error'}:
            LOGGER.info('ASR %s turn=%s voiced_ms=%s endpoint_ms=%s queue_ms=%s asr_ms=%s reason=%s',
                        kind, data.get('turn_id'), data.get('voiced_ms'), data.get('endpoint_ms'), data.get('queue_ms'),
                        data.get('asr_ms'), data.get('message'))
        if kind == 'speech_started' and recovery:
            recovery.speech_started(data['turn_id'], data['speech_started_ms'])
        if kind == 'turn_final':
            LOGGER.info('ASR input turn=%s audio=%s trim=%s context=%s', data.get('turn_id'),
                        data.get('audio_metrics'), data.get('audio_trim'), data.get('context_used'))
        # A microphone transcript can include bystanders or overlapping speech.
        if kind in {'speech_started', 'asr_started', 'turn_final','subtitle_unavailable'}:
            data['ambient_capture'] = True
        await to_browser({'type': f'brain.{kind}', **data})

    try:
        async with websockets.connect(url, max_size=16 * 1024 * 1024, open_timeout=15) as backend:
            async def send(event):
                await backend.send(json.dumps(event))

            recovery = ConversationInterruptRecovery(send, emit)
            if args.asr_url:
                observer = SimpleNamespace(
                    native={'TurnEnvelope': SimpleNamespace}, owner=uuid.uuid4().hex, emit=emit,
                    on_transcript=recovery.recover,
                )
                live = LiveVoice(observer, args.asr_url, args.asr_language, args.asr_timeout,
                                 args.asr_vad_threshold, args.asr_silence_ms,
                                 detector=StreamingSpeechDetector(), short_pause_ms=1500, short_phrase_ms=1500)
                await emit('live_enabled')

            async def upload():
                while True:
                    event = await browser.receive_json()
                    kind = event.get('type', '')
                    if kind == 'brain.asr_language':
                        if live and event.get('language') in {'', 'zh', 'en'}:
                            live.language = event['language']
                        continue
                    if kind == 'brain.asr_context':
                        value = event.get('context')
                        if (getattr(args, 'asr_workspace_context', False) and live
                                and isinstance(value, str) and len(value) <= 300):
                            live.context = ' '.join(value.split())
                        continue
                    if kind.startswith('brain.'):
                        continue
                    if live and kind == 'input_audio_buffer.append':
                        try:
                            for turn_id, speech_started_ms in live.feed(event):
                                await emit('speech_started', turn_id=turn_id, speech_started_ms=speech_started_ms)
                            for turn_id, speech_started_ms in live.take_interruption_candidates():
                                await emit('speech_candidate', turn_id=turn_id, speech_started_ms=speech_started_ms)
                        except ValueError as exc:
                            await emit('error', source='live_asr', message=str(exc))
                    await recovery.forward(event)

            async def download():
                response_starts = {}
                async for raw in backend:
                    event = json.loads(raw)
                    recovery.observe(event)
                    kind = event.get('type')
                    response_id = event.get('response_id') or (event.get('response') or {}).get('id')
                    if kind == 'response.created' and response_id:
                        response_starts[response_id] = time.time_ns() // 1_000_000
                    elif kind == 'response.speak' and live and response_id in response_starts:
                        if live.model_reply_fallback(response_id,response_starts[response_id]):
                            await emit('subtitle_recovery_queued',response_id=response_id,
                                       message='常规分段未检测到语音，尝试补写现场字幕')
                    elif kind == 'response.done':
                        response_starts.pop(response_id, None)
                    await to_browser(event)

            tasks = [asyncio.create_task(upload()), asyncio.create_task(download())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        if live:
            await live.close()


def build_app(args, native, transport, gateway_factory=None):
    local_os=deployment_os(getattr(args,'deployment_os','auto'))
    # Reuse the original browser's microphone, camera, resampling and real playback ACK.
    conversation_only = getattr(args, 'conversation_only', False)
    backend_cli=getattr(args,'backend_cli','codex')
    settings=getattr(args,'opencode_settings',None)
    backend_info={'backend_cli':None if conversation_only else backend_cli,
                  'backend_model':None if conversation_only else (settings.model if settings else getattr(args,'brain_model',None) or 'Codex default'),
                  'coordinator_model':(settings.coordinator_model if settings else getattr(args,'coordinator_model',None) or getattr(args,'brain_model',None) or 'Codex default')
                    if not conversation_only and getattr(args,'brain_mode','lean')=='coordinator' else None}
    app = shared.build_app(ws_backend=args.backend, model=args.model, ref_audio=args.ref_audio,
                           profile='gander-native' if conversation_only else 'minicpm-native')
    app.router.routes = [route for route in app.router.routes if getattr(route, 'path', None) != '/v1/realtime']
    max_sessions = getattr(args, 'max_sessions', 1)
    if max_sessions < 1:
        raise ValueError('--max-sessions must be at least 1')
    slot = asyncio.BoundedSemaphore(max_sessions)
    transcripts = Transcripts()
    asr_lock = asyncio.Lock()
    install_workspace_routes(app,args.workspace,getattr(args,'allow_workspace_upload',False))

    @app.get('/console/{name}')
    def console_asset(name: str):
        if name not in {'app.css','adapter.css','adapter.js'}:raise HTTPException(404)
        return Response((HERE/'ui'/name).read_text(encoding='utf-8'),
            media_type='text/javascript' if name.endswith('.js') else 'text/css',headers={'Cache-Control':'no-store'})

    @app.get('/brain/config')
    def voice_config():
        return {'voice_enabled': bool(getattr(args, 'asr_url', None)), 'max_seconds': 60,
                'asr_language': getattr(args, 'asr_language', ''),
                'asr_context_enabled': getattr(args, 'asr_workspace_context', False),
                **backend_info,
                'conversation_only': conversation_only,
                'brain_mode': 'conversation' if conversation_only else getattr(args,'brain_mode','lean'),
                'deployment_os':local_os,
                'max_sessions': max_sessions}

    @app.post('/brain/transcribe')
    async def voice_transcribe(request: Request):
        if not getattr(args, 'asr_url', None):
            raise HTTPException(503, 'Start native ASR and configure --asr-url')
        if asr_lock.locked() or slot.locked():
            raise HTTPException(409, 'Finish the current session or transcription first')
        pcm = bytearray()
        async for chunk in request.stream():
            pcm.extend(chunk)
            if len(pcm) > MAX_BYTES:
                raise HTTPException(413, 'Voice task must be at most 60 seconds')
        if not pcm or len(pcm) % 2:
            raise HTTPException(400, 'Expected nonempty mono 16 kHz PCM16 audio')
        async with asr_lock:
            try:
                text = await transcribe(args.asr_url, bytes(pcm),
                    getattr(args, 'asr_language', ''), getattr(args, 'asr_timeout', 120))
                digest = hashlib.sha256(pcm).hexdigest()
                key = transcripts.put(text, digest)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except Exception as exc:
                LOGGER.exception('[brain] voice.asr_failed')
                raise HTTPException(502, 'Native ASR failed; inspect server logs') from exc
        LOGGER.info('[brain] voice.transcribed transcript_id=%s audio_sha256=%s text=%s', key, digest, text)
        return {'transcript_id': key, 'text': text, 'audio_sha256': digest}
    original_index = next(route for route in app.router.routes if getattr(route, 'path', None) == '/')

    @app.get('/brain.js')
    def brain_js():
        return Response((HERE / 'brain.js').read_text(encoding='utf-8'), media_type='text/javascript',
                        headers={'Cache-Control': 'no-store'})

    @app.get('/brain-chat.js')
    def brain_chat_js():
        return Response((HERE / 'chat.js').read_text(encoding='utf-8'), media_type='text/javascript',
                        headers={'Cache-Control': 'no-store'})

    @app.get('/static/app.js')
    def shell_js():
        source = (shared.STATIC_DIR / 'app.js').read_text(encoding='utf-8')
        # Keep the proven shared audio shell in a hidden, isolated DOM subtree.
        source=re.sub(r"getElementById\('([^']+)'\)",lambda m:
            "getElementById('"+('' if m[1] in {'callButton', 'interruptReplyBtn'} else 'legacy-')+m[1]+"')",source)
        if source.count('const current = new WebSocket(url);') != 1 or source.count(
                'const action = profile.mapEvent(event);') != 1:
            raise RuntimeError('Shared realtime UI changed; update Brain integration hooks')
        source = source.replace('const current = new WebSocket(url);',
            'const current = new WebSocket(url); window.BrainUI.attach(current);')
        source = source.replace('const action = profile.mapEvent(event);',
            'window.BrainUI.receive(event); const action = profile.mapEvent(event);')
        return Response(source, media_type='text/javascript', headers={'Cache-Control': 'no-store'})

    # The static mount otherwise precedes the patched app.js route.
    app.router.routes.insert(0, app.router.routes.pop())
    original = original_index.endpoint
    def index():
        html = original().body.decode('utf-8')
        body=html.split('<body>',1)[1].split('</body>',1)[0]
        scripts='\n'.join(re.findall(r'<script\b.*?</script>',body,flags=re.S))
        body=re.sub(r'<script\b.*?</script>','',body,flags=re.S)
        body=re.sub(r'id="([^"]+)"',lambda m:'id="'+('' if m[1]=='callButton' else 'legacy-')+m[1]+'"',body)
        scripts=scripts.replace('<script src="static/app.js',
            '<script src="/brain-chat.js"></script><script src="/brain.js"></script>'
            '<script src="/console/adapter.js"></script><script src="static/app.js')
        console=(HERE/'ui'/'index.html').read_text(encoding='utf-8')
        console = console.replace('<body>', '<body data-conversation-only>' if conversation_only else '<body data-brain-enabled>')
        console=console.replace('__BRIDGE_SHELL__',
            '<div hidden aria-hidden="true" id="legacy-shell">'+body+'</div>'+scripts)
        return Response(console, media_type='text/html', headers={'Cache-Control': 'no-store'})
    # Replace the route, not only endpoint (FastAPI compiles its request handler).
    app.router.routes.remove(original_index)
    app.add_api_route('/', index, methods=['GET'])

    @app.websocket('/v1/realtime')
    async def realtime(browser: WebSocket):
        await browser.accept()
        bridge = None
        tasks = []
        acquired = False
        browser_lock = asyncio.Lock()
        async def to_browser(event):
            async with browser_lock:
                await browser.send_json({**event, 'console_time_ms': time.time_ns() // 1_000_000})
        try:
            if conversation_only:
                await conversation_proxy(args, browser, to_browser)
                return
            LOGGER.info('[brain] browser.connected; direct access enabled')
            if slot.locked():
                await to_browser({'type': 'error', 'code': 'resource_exhausted',
                    'error': f'Brain gateway session capacity reached ({max_sessions}); close a session and retry'})
                await browser.close(code=1013)
                return
            await slot.acquire()
            acquired = True
            LOGGER.info('[brain] session.opening; backend=%s workspace=%s', args.backend, args.workspace)
            directory = Path(args.runtime_dir) / uuid.uuid4().hex
            directory.mkdir(parents=True, exist_ok=True)
            gateway, provider = (gateway_factory(directory) if gateway_factory else make_gateway(native,
                workspace=Path(args.workspace), directory=directory, binary=args.codex_bin,
                model=args.brain_model, sandbox=args.sandbox, transport=transport,
                output_mode=args.brain_output_mode, mode=getattr(args,'brain_mode','lean'),
                coordinator_model=getattr(args,'coordinator_model',None),
                coordinator_timeout=getattr(args,'coordinator_timeout',60),
                coordinator_max_turns=getattr(args,'coordinator_max_turns',8),
                coordinator_output_mode=getattr(args,'coordinator_output_mode','schema'),deployment=local_os,
                backend_cli=backend_cli,opencode_settings=settings))
            url = args.backend.rstrip('/') + '/v1/realtime?duplex=1&autostart=0'
            url += '&model=' + __import__('urllib.parse', fromlist=['quote']).quote(args.model, safe='')
            async with websockets.connect(url, max_size=16 * 1024 * 1024,
                                          open_timeout=15) as backend:
                backend_lock = asyncio.Lock()
                async def to_backend(event):
                    async with backend_lock:
                        await backend.send(json.dumps(event, ensure_ascii=False))
                bridge = BrainBridge(native, gateway, provider, to_backend, to_browser, directory,
                                     task_slate_mode=getattr(args, 'task_slate_mode', 'off'))
                bridge.progress_voice=getattr(args,'brain_progress_voice',False) and getattr(gateway,'mode','lean')=='coordinator'
                bridge.deployment_instructions=platform_instructions(local_os,args.workspace)
                await bridge.emit('ready', workspace=args.workspace,
                    trace=str(bridge.trace_path), mode=getattr(gateway,'mode','lean'), binding='text_or_live_voice',
                    **backend_info,
                    asr_language=getattr(args,'asr_language',''),
                    progress_voice=bridge.progress_voice,
                    deployment_os=local_os,
                    task_slate_mode=bridge.task_slate_mode)
                async def input_loop():
                    while True:
                        try:
                            event = await browser.receive_json()
                            if not isinstance(event,dict):raise ValueError('Realtime event must be a JSON object')
                            if event.get('type') == 'brain.live':
                                if bridge.turn or bridge.ready or bridge.session_update_sent or bridge.live_voice:
                                    raise ValueError('Choose live voice mode before session.update')
                                if not getattr(args, 'asr_url', None):
                                    raise ValueError('Live voice tasks require --asr-url')
                                bridge.recovery = ConversationInterruptRecovery(to_backend, bridge.emit, bridge.can_recover)
                                bridge.to_backend = bridge.recovery.forward
                                bridge.live_voice = LiveVoice(bridge, args.asr_url,
                                    getattr(args, 'asr_language', ''), getattr(args, 'asr_timeout', 120),
                                    getattr(args, 'asr_vad_threshold', .012), getattr(args, 'asr_silence_ms', 600),
                                    detector=StreamingSpeechDetector(), short_pause_ms=1500, short_phrase_ms=1500,
                                    context_provider=(WorkspaceVocabulary(args.workspace)
                                        if getattr(args, 'asr_workspace_context', False) else None))
                                await bridge.emit('live_enabled')
                                continue
                            if event.get('type') == 'brain.asr_language':
                                if not bridge.live_voice:raise ValueError('Live voice is not enabled')
                                if event.get('language') not in {'','zh','en'}:raise ValueError('Unsupported ASR language')
                                bridge.live_voice.language=event['language']
                                await bridge.emit('asr_language',language=event['language'])
                                continue
                            if event.get('type') == 'brain.asr_context':
                                value = event.get('context')
                                if (getattr(args, 'asr_workspace_context', False) and bridge.live_voice
                                        and isinstance(value, str) and len(value) <= 300):
                                    bridge.live_voice.context = ' '.join(value.split())
                                continue
                            if event.get('type') == 'brain.bind' and bridge.live_voice:
                                raise ValueError('Live voice mode uses server ASR turns, not brain.bind')
                            if event.get('type') == 'brain.bind' and 'transcript_id' in event:
                                if bridge.turn is not None or bridge.ready:
                                    raise ValueError('Task binding is immutable; start a new session')
                                event = transcripts.take(event['transcript_id'])
                            elif event.get('type') == 'brain.bind':
                                event = {'type': 'brain.bind', 'text': event.get('text'),
                                         'source': 'explicit_text'}
                            if event.get('type') == 'input_audio_buffer.append' and bridge.live_voice:
                                for turn_id, started_ms in bridge.live_voice.feed(event):
                                    await bridge.emit('speech_started', turn_id=turn_id, speech_started_ms=started_ms)
                                for turn_id, started_ms in bridge.live_voice.take_interruption_candidates():
                                    await bridge.emit('speech_candidate', turn_id=turn_id, speech_started_ms=started_ms)
                            await bridge.client(event)
                        except (ValueError, TypeError) as exc:
                            bridge.log('error', source='browser_event', message=str(exc))
                            await to_browser({'type': 'brain.error', 'message': str(exc)})
                async def output_loop():
                    async for raw in backend:
                        event = json.loads(raw)
                        await bridge.server(event)
                        await to_browser(event)
                tasks = [asyncio.create_task(input_loop()), asyncio.create_task(output_loop())]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
        except WebSocketDisconnect as exc:
            LOGGER.info('[brain] browser.disconnected code=%s', exc.code)
        except Exception as exc:
            LOGGER.exception('[brain] session.failed: %s', exc)
            with contextlib.suppress(Exception):
                await to_browser({'type': 'brain.error', 'message': str(exc)})
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                if bridge:
                    if bridge.live_voice:
                        await bridge.live_voice.close()
                    await bridge.close()
                elif acquired and 'gateway' in locals():
                    try:
                        await gateway.close()
                    finally:
                        gateway.ledger.close()
            finally:
                if acquired:
                    slot.release()
            with contextlib.suppress(Exception):
                await browser.close()
    return app


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--native-source', default=str(REPO.parent / 'Omni-Interaction-Agent'))
    p.add_argument('--conversation-only', action='store_true',
                   help='Use the full console with direct Gander dialogue and optional ASR, without a Brain provider')
    p.add_argument('--deployment-os',choices=['auto','windows','linux'],default='auto',
                   help='Local gateway/Codex host OS, not the remote model server OS')
    p.add_argument('--max-sessions', type=int, default=1,
                   help='Concurrent gateway sessions; backend duplex/stage capacity must also support this value')
    p.add_argument('--backend', default='ws://127.0.0.1:8091')
    p.add_argument('--model', required=True)
    p.add_argument('--ref-audio', required=True)
    p.add_argument('--workspace', required=True)
    p.add_argument('--runtime-dir', default=str(REPO / 'var/gander-brain'))
    p.add_argument('--codex-bin', default='codex')
    p.add_argument('--brain-model')
    p.add_argument('--backend-cli',choices=['codex','opencode'],default='codex')
    p.add_argument('--opencode-bin',default='opencode')
    p.add_argument('--opencode-base-url',help='OpenAI-compatible API base URL, e.g. http://host:8000/v1')
    p.add_argument('--opencode-model',help='Exact model ID served by the configured API')
    p.add_argument('--opencode-coordinator-model',help='Optional planner model ID at the same API')
    p.add_argument('--opencode-api-key-env',default='GANDER_OPENCODE_API_KEY')
    p.add_argument('--opencode-context-tokens',type=int,default=32768)
    p.add_argument('--opencode-output-tokens',type=int,default=4096)
    p.add_argument('--opencode-timeout',type=float,default=600)
    p.add_argument('--opencode-write-approval',choices=['allow','ask'],default='allow')
    p.add_argument('--asr-url', help='Native ASR base URL, e.g. http://127.0.0.1:8995')
    p.add_argument('--asr-language', default='', help='Language hint, e.g. zh; empty auto-detects')
    p.add_argument('--asr-workspace-context', action='store_true',
                   help='Experimental vocabulary biasing; disabled by default to avoid prompt echo')
    p.add_argument('--asr-timeout', type=float, default=120)
    p.add_argument('--allow-workspace-upload',action='store_true',help='Enable UI uploads into workspace; no overwrites')
    p.add_argument('--asr-vad-threshold', type=float, default=.012,
                   help='Normalized PCM RMS speech threshold (0..1)')
    p.add_argument('--asr-silence-ms', type=int, default=600,
                   help='Silence duration ending a live ASR utterance')
    p.add_argument('--brain-output-mode', choices=['schema', 'prompt'], default='schema')
    p.add_argument('--brain-mode', choices=['lean','coordinator'], default='lean')
    p.add_argument('--brain-progress-voice',action='store_true',
                   help='Coordinator plan speech at safe pauses; no tool-progress speech')
    p.add_argument('--coordinator-model', help='Coordinator Codex model; defaults to --brain-model')
    p.add_argument('--coordinator-timeout', type=float, default=60)
    p.add_argument('--coordinator-max-turns', type=int, default=8)
    p.add_argument('--coordinator-output-mode', choices=['schema','prompt'], default='schema')
    p.add_argument('--task-slate-mode', choices=['off', 'rebuild'], default='off',
                   help='off appends worker results without task-slate KV reconstruction (lean MVP default)')
    p.add_argument('--sandbox', choices=['read-only', 'workspace-write'], default='read-only')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8084)
    p.add_argument('--log-level', choices=['debug', 'info', 'warning', 'error'], default='info')
    p.add_argument('--check-config', action='store_true')
    return p


def main():
    args = parser().parse_args()
    try:
        args.deployment_os=deployment_os(args.deployment_os)
        if not args.conversation_only and args.backend_cli=='codex':
            args.codex_bin=codex_binary(args.codex_bin,args.deployment_os)
    except ValueError as exc:raise SystemExit(str(exc)) from exc
    configure_asyncio(args.deployment_os)
    if not 0 < args.asr_vad_threshold < 1 or not 200 <= args.asr_silence_ms <= 5000 or args.asr_timeout <= 0:
        raise SystemExit('ASR requires 0 < vad-threshold < 1, silence-ms 200..5000, timeout > 0')
    args.workspace = str(local_path(args.workspace))
    args.native_source=str(local_path(args.native_source))
    args.ref_audio=str(local_path(args.ref_audio))
    if not Path(args.workspace).is_dir():
        raise SystemExit('--workspace must be a directory')
    native = None if args.conversation_only else load_native(Path(args.native_source))
    args.opencode_settings=None
    if not args.conversation_only and args.backend_cli=='opencode':
        from opencode_provider import OpenCodeSettings,resolve_opencode_binary
        try:
            args.opencode_settings=OpenCodeSettings(resolve_opencode_binary(args.opencode_bin),
                args.opencode_base_url or '',args.opencode_model or '',args.opencode_coordinator_model,
                args.opencode_api_key_env,args.opencode_context_tokens,args.opencode_output_tokens,
                args.opencode_timeout,args.opencode_write_approval)
        except ValueError as exc:raise SystemExit(str(exc)) from exc
    transport = None if args.conversation_only or args.backend_cli=='opencode' else asyncio.run(codex_transport(args.codex_bin))
    if not Path(args.ref_audio).is_file():
        raise SystemExit('--ref-audio must be readable on this machine')
    if args.check_config:
        print(json.dumps({'status': 'configuration_valid', 'mode': args.brain_mode, 'workspace': args.workspace,
                          'deployment_os':args.deployment_os,'backend_cli':args.backend_cli,
                          'backend_model':args.opencode_model if args.backend_cli=='opencode' else args.brain_model,
                          'codex_bin':args.codex_bin if args.backend_cli=='codex' else None,
                          'codex_transport': transport, 'inference_or_login_verified': False}))
        return
    options={'loop':'asyncio','workers':1} if args.deployment_os=='windows' else {}
    uvicorn.run(build_app(args, native, transport), host=args.host, port=args.port,
                log_level=args.log_level,**options)


if __name__ == '__main__':
    main()
