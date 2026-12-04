# SPDX-License-Identifier: Apache-2.0
"""Optional native lean Runtime dependency; no native model is loaded."""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
import sys
import time
from pathlib import Path
from result_normalization import WorkerResultQueue
from progress import record_plan, observe_worker
from deployment import platform_instructions


BRAIN_RESULT_CONTRACT = '''Gander Brain result contract for main-task turns with a status/full_result output schema:
The runtime supplies the JSON schema through turn/start.outputSchema; the user does not need to define it.
full_result is the actual user-facing answer, including requested facts and tool observations. It must not be empty.
Return exactly one JSON object as the final answer: no preamble, Markdown fences, or JSON string wrapper.
Use the user's requested language for full_result. Keep bookkeeping outside full_result.
work_state.completed is bookkeeping, not a substitute for the answer. Do not put the only answer in work_state or commentary.
Return status=completed only when the requested work was actually performed and full_result contains the result.
Use real available tools for external facts such as filesystem contents. Never infer a directory listing from a path.
If tools are unavailable or fail, return status=failed or partial and explain the actual limitation in full_result and unresolved.
The other fields are artifacts (array), assumptions (array), unresolved (array), and work_state
(object with completed, artifacts, decisions arrays and next_step string or null).'''


def brain_rpc_params(method, params, output_mode='schema'):
    """Add an explicit result contract without rewriting user tasks or results."""
    if output_mode not in {'schema', 'prompt'}:
        raise ValueError('Unknown Brain output mode: ' + output_mode)
    if method in {'thread/start', 'thread/resume'}:
        contract = BRAIN_RESULT_CONTRACT
        if output_mode == 'prompt':
            contract = contract.replace('with a status/full_result output schema', 'with a status/full_result final JSON contract').replace(
                'The runtime supplies the JSON schema through turn/start.outputSchema; the user does not need to define it.',
                'The runtime supplies the final JSON contract as a text input; the user does not need to define it. '
                'Execute necessary tools first. Only the final answer must be one valid JSON object, without Markdown fences.')
        params = {**params, 'developerInstructions':
                  str(params.get('developerInstructions') or '') + '\n\n' + contract}
    elif method == 'turn/start' and isinstance(params.get('outputSchema'), dict):
        schema = copy.deepcopy(params['outputSchema'])
        properties = schema.get('properties') or {}
        if 'full_result' in properties:
            properties['full_result']['description'] = (
                'Non-empty actual answer to the user task, including requested facts and real tool results. '
                'Never use an empty string or a status-only acknowledgement. If execution fails, explain the failure here.')
            params = {**params, 'outputSchema': schema}
            if output_mode == 'prompt':
                params = dict(params)
                params.pop('outputSchema')
                params['input'] = [*params.get('input', []), {'type': 'text', 'text': (
                    'Runtime final answer contract: Execute real tools as needed before answering. '
                    'Then return exactly one valid JSON object matching the schema below. '
                    'This is a final-answer format, not a request to skip tool execution. '
                    'Place actual results in full_result; if execution fails report failed or partial with the actual error. '
                    'Use completed only for a completed requested objective; if real artifacts exist but requested work '
                    'remains, use partial and list what is missing. If user input is needed, use native interactive '
                    'questions/approval before finalizing rather than a terminal awaiting_confirmation status. '
                    'Do not invent tool outputs, completed work, or artifact references.\n'
                    + json.dumps(schema, ensure_ascii=True))}]
    return params


class EvidenceQueue(asyncio.Queue):
    """Opt-in final-message/tool evidence; never record authentication RPCs."""
    def __init__(self, path):
        super().__init__()
        self.path = Path(path)

    async def put(self, message):
        if isinstance(message, dict) and message.get('method') in {
                'item/started', 'item/completed', 'turn/completed', 'error',
                'item/commandExecution/requestApproval', 'item/fileChange/requestApproval',
                'item/permissions/requestApproval', 'item/tool/requestUserInput',
                'item/tool/call', 'execCommandApproval', 'applyPatchApproval'}:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('a', encoding='utf-8') as output:
                output.write(json.dumps(message, ensure_ascii=False) + '\n')
        await super().put(message)


def load_native(source: Path):
    source = source.resolve(strict=True)
    for directory in (source / 'minicpm_ft', source / 'gander_runtime'):
        if not directory.is_dir():
            raise ValueError(f'Missing native source directory: {directory}')
        sys.path.insert(0, str(directory))
    from gander_runtime.gateway import GanderGateway, ProviderRegistry
    from gander_runtime.lean_realtime import TaskToolHandler, TASK_START_SCHEMA, TASK_TOOL_SCHEMAS, worker_delivery_response, control_tool_response
    from gander_runtime.coordination import TurnEnvelope
    from gander_runtime.supervision import TaskLedger
    from gander_runtime.providers.codex import CodexWorkerProvider, CodexProviderConfig
    from gander_runtime.app_server import CodexAppServer
    from gander_runtime.codex_coordinator import CodexCoordinator, CodexCoordinatorConfig
    return locals()


async def codex_transport(binary: str) -> str:
    """Select a supported stdio spelling instead of assuming --stdio exists."""
    proc = await asyncio.create_subprocess_exec(binary, 'app-server', '--help',
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), 15)
    except BaseException:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise RuntimeError('codex app-server --help failed: ' + output.decode(errors='replace')[-1000:])
    help_text = output.decode(errors='replace')
    if '--stdio' in help_text:
        return 'legacy'
    if '--listen' in help_text:
        return 'listen'
    return 'default'


def coordinator_rpc_params(method, params, output_mode='schema'):
    """Preserve the native plan contract, independent of Worker result JSON."""
    if output_mode not in {'schema', 'prompt'}:
        raise ValueError('Unknown coordinator output mode')
    if method in {'thread/start','thread/resume'}:
        params = {**params,'developerInstructions':str(params.get('developerInstructions') or '')+
            '\nThe bound final ASR is the authoritative user instruction. The front-brain task name is only a label. '
            'Do not replace the objective with a guess from that label. For a frontbrain task_start, the native '
            'contract requires exactly one create action and no coordinator question; delegate material ambiguity '
            'to the Worker for native clarification before acting. For worker-event supervision, use the native question contract. '
            'For a task label containing 主题待确认, treat the spoken topic as unconfirmed; the Worker must ask for '
            'the exact term or spelling before doing any substantive research, writing or other action. '
            'For workspace facts and file tasks, start with the configured workspace and delegate actual local file tools. '
            'Do not add unrelated acceptance criteria, independent external verification or additional deliverables '
            'that the user did not request. Report actual limitations without inventing facts. '
            'Preserve the user requested language in worker instructions and user-facing summaries. '
            'In message, give a short user-facing outline of concrete planned steps for complex tasks. '
            'Distinguish plans from completed actions; do not disclose private reasoning or create extra actions just for progress reporting. '
            'Keep final result delivery at safe_pause unless the user explicitly requests withholding final results. '
            'Disabling activity/tool progress announcements does not disable final result or permission delivery.'}
    if method == 'turn/start' and output_mode == 'prompt' and 'outputSchema' in params:
        params = dict(params)
        schema = params.pop('outputSchema')
        params['input'] = [*params.get('input', []), {'type': 'text', 'text':
            'Return only one valid JSON coordinator plan matching this schema. '
            'Do not use the worker status/full_result contract. Schema: '+json.dumps(schema)}]
    return params


def make_gateway(native, *, workspace: Path, directory: Path, binary: str,
                 model: str | None, sandbox: str, transport: str, app_server_factory=None,
                 trace_path=None, output_mode='schema', mode='lean', coordinator_model=None,
                 coordinator_timeout=60, coordinator_max_turns=8, coordinator_output_mode='schema', deployment=None,
                 backend_cli='codex', opencode_settings=None):
    if mode not in {'lean', 'coordinator'}:
        raise ValueError('Unknown Brain mode: ' + mode)
    if coordinator_output_mode not in {'schema', 'prompt'}:
        raise ValueError('Unknown coordinator output mode')
    if mode == 'coordinator' and (coordinator_timeout <= 0 or coordinator_max_turns < 1):
        raise ValueError('Coordinator timeout and max turns must be positive')
    if output_mode not in {'schema', 'prompt'}:
        raise ValueError('Unknown Brain output mode: ' + output_mode)
    directory.mkdir(parents=True, exist_ok=True)
    presentation_queue=asyncio.Queue(maxsize=128)
    def observe_coordination(metric):
        record=dataclasses.asdict(metric)
        with (directory/'coordinator-metrics.jsonl').open('a',encoding='utf-8') as out:
            out.write(json.dumps(record,ensure_ascii=False)+'\n')
        logging.getLogger('uvicorn.error').info('[brain.coordinator] owner=%s status=%s elapsed_ms=%d commands=%d',
            metric.owner_id,metric.status,round(metric.elapsed_ms),metric.command_count)
    if backend_cli=='opencode':
        if opencode_settings is None:raise ValueError('OpenCode settings required')
        from opencode_provider import OpenCodeServer, OpenCodeProvider, OpenCodeCoordinator
        server=OpenCodeServer(opencode_settings,workspace,directory/'opencode',sandbox)
        provider=OpenCodeProvider(server,presentation_queue)
        coordinator=OpenCodeCoordinator(server,directory,presentation_queue,coordinator_timeout) if mode=='coordinator' else None
        ledger=native['TaskLedger'](directory/'ledger.sqlite')
        gateway=native['GanderGateway'](coordinator=coordinator,providers=native['ProviderRegistry']((provider,)),
            ledger=ledger,mode=mode,coordinator_timeout_s=coordinator_timeout+5,
            coordinator_observer=observe_coordination if mode=='coordinator' else None)
        gateway.presentation_queue=presentation_queue
        return gateway,provider
    if backend_cli!='codex':raise ValueError('Unknown backend CLI: '+backend_cli)
    real_app_server = app_server_factory is None
    if real_app_server:
        class BrainAppServer(native['CodexAppServer']):
            async def respond_server_request(self, request_id, **kwargs):
                if trace_path:
                    with Path(trace_path).open('a', encoding='utf-8') as output:
                        output.write(json.dumps({'direction': 'server_request_response',
                            'id': request_id, **kwargs}, ensure_ascii=False) + '\n')
                return await super().respond_server_request(request_id, **kwargs)

            async def request(self, method, params, **kwargs):
                started = time.monotonic()
                if getattr(self, 'is_coordinator', False):
                    params = coordinator_rpc_params(method, params, coordinator_output_mode)
                else:
                    params = brain_rpc_params(method, params, output_mode)
                if method in {'thread/start','thread/resume'} and not getattr(self, 'is_coordinator', False):
                    params = {**params, 'developerInstructions': str(params.get('developerInstructions') or '') +
                        '\nFor workspace file listing, reading, creating and editing documents or source code, '
                        'use the gander_workspace MCP tools. Paths are relative to the configured workspace. '
                        'For a lookup with no explicit external source, inspect the workspace first. '
                        'Do not access unrelated connected accounts, email, private data or external services; '
                        'do not transmit information or publish changes unless the user explicitly authorizes it. '
                        'Read a file and supply its SHA-256 before replacing it. If the user clearly asked to modify a '
                        'workspace file, perform that scoped, reversible edit rather than inventing an additional approval. '
                        'Preserve unrequested content and ask if the write target or scope is ambiguous. '
                        'If a task topic, technical name, acronym or ASR transcription is uncertain, ask for the exact '
                        'name or spelling via native user input before substantive work. Do not infer a topic from a '
                        'generic answer like 开发技术; ask again if the response does not identify the subject. '
                        'For Python code, check_python '
                        'validates syntax without executing the code. Do not claim tools succeeded without their results.'}
                if method in {'thread/start','thread/resume'} and deployment:
                    params={**params,'developerInstructions':str(params.get('developerInstructions') or '')+
                            platform_instructions(deployment,workspace)}
                if trace_path and method in {'thread/start', 'thread/resume', 'turn/start'}:
                    # Authentication/environment/configuration secrets are not captured.
                    keys = ('cwd', 'model', 'sandbox', 'approvalPolicy', 'developerInstructions',
                            'threadId', 'input', 'outputSchema')
                    record = {'method': method, 'direction': 'request',
                              'role': 'coordinator' if getattr(self,'is_coordinator',False) else 'worker',
                              'params': {k: params[k] for k in keys if k in params}}
                    with Path(trace_path).open('a', encoding='utf-8') as output:
                        output.write(json.dumps(record, ensure_ascii=False) + '\n')
                try:
                    return await super().request(method, params, **kwargs)
                finally:
                    if method in {'thread/start','thread/resume','turn/start'}:
                        logging.getLogger('uvicorn.error').info('[brain.rpc] role=%s method=%s request_ms=%d',
                            'coordinator' if getattr(self,'is_coordinator',False) else 'worker', method,
                            round((time.monotonic()-started)*1000))

        def app_server_factory(command, *, coordinator_role=False, **kwargs):
            command = list(command)
            if command[-2:] == ['app-server', '--stdio']:
                command[-2:] = ['app-server', '--listen', 'stdio://'] if transport == 'listen' else (
                    ['app-server'] if transport == 'default' else ['app-server', '--stdio'])
            # Only the Worker receives workspace file tools. Coordinator is
            # the native read-only planner, not a second executor.
            if not coordinator_role:
                position = command.index('app-server')
                workspace_args = [str(Path(__file__).with_name('workspace_mcp.py').resolve()),
                                  '--workspace', str(workspace.resolve())]
                if sandbox == 'workspace-write':
                    workspace_args.append('--write')
                command[position:position] = [
                    '-c', 'mcp_servers.gander_workspace.command=' + json.dumps(sys.executable),
                    '-c', 'mcp_servers.gander_workspace.args=' + json.dumps(workspace_args),
                    '-c', 'mcp_servers.gander_workspace.default_tools_approval_mode="approve"',
                ]
            client = BrainAppServer(command, **kwargs)
            client.is_coordinator = coordinator_role
            if trace_path:
                client.notifications = EvidenceQueue(trace_path)
            client.notifications = WorkerResultQueue(client.notifications,
                directory/'worker-result-repairs.jsonl', lambda: getattr(client,'is_coordinator',False),
                observer=lambda message: observe_worker(message,presentation_queue))
            return client
    provider = native['CodexWorkerProvider'](native['CodexProviderConfig'](
        cwd=str(workspace), runtime_dir=str(directory / 'codex'), codex_bin=binary,
        model=model, runtime_profile='full', sandbox=sandbox, approval_policy='on-request'),
        app_server_factory=app_server_factory)
    ledger = native['TaskLedger'](directory / 'ledger.sqlite')
    coordinator = None
    if mode == 'coordinator':
        def coordinator_factory(command, **kwargs):
            client = (app_server_factory(command, coordinator_role=True, **kwargs) if real_app_server
                      else app_server_factory(command, **kwargs))
            client.is_coordinator = True
            return client
        class PresentedCoordinator(native['CodexCoordinator']):
            async def coordinate(self,context):
                plan=await super().coordinate(context)
                try: record_plan(directory,presentation_queue,context,plan)
                except Exception: logging.getLogger('uvicorn.error').warning('Coordinator presentation failed',exc_info=True)
                return plan
        coordinator = PresentedCoordinator(native['CodexCoordinatorConfig'](
            cwd=str(workspace), runtime_dir=str(directory/'coordinator'), codex_bin=binary,
            model=coordinator_model or model, turn_timeout_s=coordinator_timeout,
            max_turns_per_thread=coordinator_max_turns), ledger,
            app_server_factory=coordinator_factory)
    gateway = native['GanderGateway'](coordinator=coordinator,
        providers=native['ProviderRegistry']((provider,)), ledger=ledger, mode=mode,
        coordinator_observer=observe_coordination if mode=='coordinator' else None,
        coordinator_timeout_s=coordinator_timeout+5)
    gateway.presentation_queue=presentation_queue
    return gateway, provider
