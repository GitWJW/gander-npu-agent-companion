# SPDX-License-Identifier: Apache-2.0
"""Real CLI/native Runtime smoke test, independent of GPU/audio inference."""
import argparse
import asyncio
import hashlib
import html
import inspect
import json
from pathlib import Path
import uuid

from runtime import load_native, codex_transport, make_gateway
from deployment import deployment_os,codex_binary,configure_asyncio

REPO = Path(__file__).resolve().parents[3]


def assess_result(status, result, expect):
    """Keep provider terminal status separate from acceptance-test success."""
    text = str(result or '')
    errors, hints = [], []
    if status != 'completed':
        errors.append('Brain task did not complete')
    if not text.strip():
        errors.append('Brain returned no task result')
    if expect and expect not in text:
        errors.append('Completed result does not contain --expect marker: ' + expect)
    try:
        value = json.loads(html.unescape(text))
        if isinstance(value, dict) and value and set(value) <= {'status'}:
            errors.append('Brain returned only a status acknowledgement, not task content')
            hints.append('Result contains only a status object, not the requested file listing. '
                         'Inspect raw agentMessage and commandExecution evidence; do not treat status as execution proof.')
    except (ValueError, TypeError):
        pass
    if '&quot;' in text:
        hints.append('Result contains HTML entities; check raw notifications to distinguish provider output from display escaping.')
    return errors, hints


def command_evidence(path):
    commands = []
    if Path(path).is_file():
        for line in Path(path).read_text(encoding='utf-8').splitlines():
            event = json.loads(line)
            item = (event.get('params') or {}).get('item') or {}
            if event.get('method') == 'item/completed' and item.get('type') == 'commandExecution':
                commands.append({k: item.get(k) for k in ('id', 'command', 'cwd', 'status', 'exitCode')})
    return commands


async def verify(args):
    native = load_native(Path(args.native_source))
    workspace = Path(args.workspace).resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError('--workspace must be a directory')
    directory = Path(args.runtime_dir).resolve() / ('verify-' + uuid.uuid4().hex)
    settings = None
    if args.backend_cli == 'opencode':
        from opencode_provider import OpenCodeSettings, resolve_opencode_binary
        settings = OpenCodeSettings(resolve_opencode_binary(args.opencode_bin),
            args.opencode_base_url or '', args.opencode_model or '',
            args.opencode_coordinator_model, args.opencode_api_key_env,
            timeout=args.timeout)
    gateway, provider = make_gateway(native, workspace=workspace, directory=directory,
        binary=args.codex_bin, model=args.brain_model, sandbox=args.sandbox,
        transport=await codex_transport(args.codex_bin) if settings is None else None,
        trace_path=directory / 'codex-events.jsonl' if args.trace_codex else None,
        output_mode=args.brain_output_mode, mode=args.brain_mode,
        coordinator_model=args.coordinator_model, coordinator_timeout=args.coordinator_timeout,
        coordinator_output_mode=args.coordinator_output_mode,deployment=args.deployment_os,
        backend_cli=args.backend_cli,opencode_settings=settings)
    owner = uuid.uuid4().hex
    handler = native['TaskToolHandler'](gateway, owner, provider_name=provider.name)
    turn = native['TurnEnvelope'](owner_id=owner, voice_session_id=owner,
        turn_id=uuid.uuid4().hex, final_asr=args.task)
    try:
        receipt = await handler.handle_native_tool_call('task_start', {'name': 'directory verification'}, turn)
        ids = receipt.get('task_ids', [])
        if not ids:
            raise RuntimeError('Native Runtime did not accept task: ' + json.dumps(receipt))
        task = await gateway.wait_task(ids[0], timeout=args.timeout)
        errors, hints = assess_result(task.status, task.result, args.expect)
        commands = command_evidence(directory / 'codex-events.jsonl')
        if args.require_command_execution and not any(
                c['exitCode'] == 0 and not isinstance(c['exitCode'], bool) for c in commands):
            errors.append('No successful commandExecution completion was recorded; actual filesystem execution is unverified')
        provider_file = Path(inspect.getfile(type(provider)))
        report = {'status': task.status, 'task_id': task.task_id, 'objective': task.objective,
                  'result': task.result, 'error': task.error, 'evidence_directory': str(directory),
                  'verification_status': 'failed' if errors else 'passed',
                  'validation_errors': errors, 'diagnostic_hints': hints,
                  'workspace': str(workspace), 'expected_marker': args.expect,
                  'brain_output_mode': args.brain_output_mode,
                  'brain_mode': args.brain_mode,
                  'deployment_os':args.deployment_os,
                  'command_execution_evidence': commands,
                  'native_provider_file': str(provider_file),
                  'native_provider_sha256': hashlib.sha256(provider_file.read_bytes()).hexdigest(),
                  'backend_cli': args.backend_cli, 'backend_model': settings.model if settings else args.brain_model,
                  'verification_scope': f'real native Runtime + {args.backend_cli}; no Gander/audio'}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        (directory / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        if errors:
            raise RuntimeError('; '.join(errors) + '. Inspect verification.json and CLI logs')
    finally:
        if not (directory / 'verification.json').exists():
            snapshot = [{'task_id': t.task_id, 'status': t.status, 'error': t.error}
                        for t in gateway.ledger.list_tasks(owner)]
            (directory / 'verification.json').write_text(json.dumps({
                'status': 'verification_incomplete', 'tasks': snapshot,
                'evidence_directory': str(directory)}, ensure_ascii=False, indent=2), encoding='utf-8')
            print('Evidence directory: ' + str(directory))
        try:
            await gateway.close()
        finally:
            gateway.ledger.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--native-source', default=str(REPO.parent / 'Omni-Interaction-Agent'))
    p.add_argument('--deployment-os',choices=['auto','windows','linux'],default='auto')
    p.add_argument('--workspace', required=True)
    p.add_argument('--runtime-dir', default=str(REPO / 'var/gander-brain'))
    p.add_argument('--codex-bin', default='codex')
    p.add_argument('--brain-model')
    p.add_argument('--backend-cli', choices=['codex','opencode'], default='codex')
    p.add_argument('--opencode-bin', default='opencode')
    p.add_argument('--opencode-base-url')
    p.add_argument('--opencode-model')
    p.add_argument('--opencode-coordinator-model')
    p.add_argument('--opencode-api-key-env', default='GANDER_OPENCODE_API_KEY')
    p.add_argument('--brain-mode', choices=['lean','coordinator'], default='lean')
    p.add_argument('--coordinator-model')
    p.add_argument('--coordinator-timeout', type=float, default=60)
    p.add_argument('--coordinator-output-mode', choices=['schema','prompt'], default='schema')
    p.add_argument('--brain-output-mode', choices=['schema', 'prompt'], default='schema',
                   help='schema sends outputSchema; prompt sends the same JSON contract as text for compatible tool calling')
    p.add_argument('--sandbox', choices=['read-only','workspace-write'], default='read-only')
    p.add_argument('--timeout', type=float, default=180)
    p.add_argument('--expect', help='Expected fixture filename in the actual result')
    p.add_argument('--trace-codex', action='store_true', help='Save raw final-message and tool notifications; may contain workspace content')
    p.add_argument('--require-command-execution', action='store_true',
                   help='Require a recorded commandExecution with exit code 0; implies --trace-codex')
    p.add_argument('--task', default='List the files and directories in the current working directory. Use a real filesystem tool. Read only; do not modify anything. In the required final output schema, put the actual names, entry types and working directory in full_result. Do not return only a status acknowledgement. If tool execution fails, report the actual failure instead of claiming success.')
    args = p.parse_args()
    if args.backend_cli == 'opencode' and (args.require_command_execution or args.trace_codex):
        p.error('Codex command tracing flags are only supported with --backend-cli codex')
    if args.require_command_execution:
        args.trace_codex = True
    try:
        args.deployment_os=deployment_os(args.deployment_os)
        if args.backend_cli == 'codex':
            args.codex_bin=codex_binary(args.codex_bin,args.deployment_os)
        configure_asyncio(args.deployment_os)
        asyncio.run(verify(args))
    except Exception as exc:
        raise SystemExit(f'Brain verification FAILED: {type(exc).__name__}: {exc}') from exc


if __name__ == '__main__':
    main()
