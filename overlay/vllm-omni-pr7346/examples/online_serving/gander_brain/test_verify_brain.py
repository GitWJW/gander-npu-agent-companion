"""Acceptance status must not be inferred from provider completion alone."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from verify_brain import assess_result, command_evidence
from runtime import EvidenceQueue, brain_rpc_params, make_gateway


class VerificationTests(unittest.TestCase):
    def test_prompt_mode_removes_only_final_schema_and_preserves_task(self):
        task = {'type': 'text', 'text': 'Run pwd and ls -la'}
        params = {'threadId': 'thread', 'effort': 'medium', 'input': [task],
                  'outputSchema': {'properties': {'full_result': {'type': 'string'}}}}
        result = brain_rpc_params('turn/start', params, 'prompt')
        self.assertNotIn('outputSchema', result)
        self.assertEqual(result['input'][0], task)
        self.assertIn('full_result', result['input'][1]['text'])
        self.assertEqual(result['threadId'], 'thread')
        self.assertEqual(result['effort'], 'medium')
        self.assertIn('outputSchema', params)
        self.assertEqual(params['input'], [task])
        side = {'input': [task]}
        self.assertEqual(brain_rpc_params('turn/start', side, 'prompt'), side)
        thread = brain_rpc_params('thread/start', {'sandbox': 'read-only'}, 'prompt')
        self.assertEqual(thread['sandbox'], 'read-only')
        self.assertNotIn('turn/start.outputSchema', thread['developerInstructions'])

    def test_contract_preserves_native_instructions_schema_and_task(self):
        params = {'developerInstructions': 'native policy', 'sandbox': 'read-only'}
        result = brain_rpc_params('thread/start', params)
        self.assertTrue(result['developerInstructions'].startswith('native policy'))
        self.assertEqual(result['sandbox'], 'read-only')
        schema = {'properties': {'full_result': {'type': 'string'}}}
        turn = {'input': [{'type': 'text', 'text': 'actual task'}], 'outputSchema': schema}
        result = brain_rpc_params('turn/start', turn)
        self.assertEqual(result['input'], turn['input'])
        self.assertIn('description', result['outputSchema']['properties']['full_result'])
        self.assertNotIn('description', schema['properties']['full_result'])

    def test_command_evidence_requires_actual_command_notification(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            path.write_text(json.dumps({'method': 'item/completed', 'params': {'item': {
                'type': 'agentMessage', 'text': 'I ran ls'}}}) + '\n', encoding='utf-8')
            self.assertEqual(command_evidence(path), [])
            with path.open('a', encoding='utf-8') as output:
                output.write(json.dumps({'method': 'item/completed', 'params': {'item': {
                    'type': 'commandExecution', 'command': 'ls', 'exitCode': 0}}}) + '\n')
            self.assertEqual(command_evidence(path)[0]['exitCode'], 0)

    def test_reported_status_only_result_fails_marker_check(self):
        errors, hints = assess_result('completed', '{\n  &quot;status&quot;: &quot;success&quot;\n}', 'brain-proof.txt')
        self.assertTrue(errors)
        self.assertTrue(any('status object' in hint for hint in hints))
        self.assertTrue(assess_result('completed', '{"status":"success"}', None)[0])

    def test_actual_listing_passes_and_empty_completion_fails(self):
        self.assertFalse(assess_result('completed', 'cwd=/fixture\nfile brain-proof.txt', 'brain-proof.txt')[0])
        self.assertTrue(assess_result('completed', '', None)[0])
        self.assertTrue(assess_result('failed', 'brain-proof.txt', 'brain-proof.txt')[0])


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_approval_request_preserved_and_traced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            queue = EvidenceQueue(path)
            request = {'id': 7, 'method': 'item/commandExecution/requestApproval',
                       'params': {'command': 'ls', 'turnId': 'turn'}}
            await queue.put(request)
            self.assertEqual(await queue.get(), request)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), request)

    async def test_adapter_forwards_contract_and_records_request(self):
        class Client:
            def __init__(self, command, **kwargs):
                self.command = command
            async def request(self, method, params, **kwargs):
                return params
        native = {
            'CodexAppServer': Client,
            'CodexProviderConfig': lambda **kw: SimpleNamespace(**kw),
            'CodexWorkerProvider': lambda config, app_server_factory: SimpleNamespace(
                config=config, factory=app_server_factory),
            'TaskLedger': lambda path: path,
            'ProviderRegistry': lambda value: value,
            'GanderGateway': lambda **kw: SimpleNamespace(**kw),
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = root / 'events.jsonl'
            _, provider = make_gateway(native, workspace=root, directory=root,
                binary='fake', model=None, sandbox='read-only', transport='listen', trace_path=trace)
            client = provider.factory(['fake', 'app-server', '--stdio'])
            self.assertEqual(client.command[-3:], ['app-server', '--listen', 'stdio://'])
            result = await client.request('thread/start', {'developerInstructions': 'native', 'cwd': tmp})
            self.assertIn('full_result', result['developerInstructions'])
            await client.request('initialize', {'token': 'SECRET'})
            self.assertNotIn('SECRET', trace.read_text(encoding='utf-8'))
            self.assertEqual(json.loads(trace.read_text(encoding='utf-8'))['direction'], 'request')

    async def test_notifications_preserved_without_logging_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'events.jsonl'
            queue = EvidenceQueue(path)
            ignored = {'method': 'account/login/completed', 'params': {'token': 'SECRET'}}
            final = {'method': 'item/completed', 'params': {'item': {
                'type': 'agentMessage', 'text': '{"status":"completed","full_result":"actual listing"}'}}}
            await queue.put(ignored)
            await queue.put(final)
            self.assertEqual(await queue.get(), ignored)
            self.assertEqual(await queue.get(), final)
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('SECRET', text)
            self.assertEqual(json.loads(text), final)
