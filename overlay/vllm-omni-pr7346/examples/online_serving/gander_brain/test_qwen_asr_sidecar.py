"""HTTP contract tests without loading model weights or using an NPU."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import sys
import struct

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / 'Omni-Interaction-Agent' / 'minicpm_ft'))
from qwen_asr_sidecar import create_app


class QwenContextTests(TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(workers=1, sample_rate=16000, model_path='fixture',
            device='cpu', vad_threshold=.45, min_active_speech_ms=160)
        self.metrics = {'has_speech': True, 'active_speech_ms': 900, 'duration': 1.0}
        self.vocabulary = 'sample utils、示例项目计划书、示例技术调研报告'
        self.transcriber = Mock()

    def request(self, *, enabled):
        client = TestClient(create_app(self.settings, self.transcriber, enable_context=enabled))
        with patch('qwen_asr_sidecar.analyze_audio', return_value=self.metrics):
            response = client.post('/transcribe', params={'language': 'zh', 'context': self.vocabulary},
                                   content=bytes(32000))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_default_ignores_legacy_context_parameter(self):
        self.transcriber.transcribe.return_value = {'text': '辛亥革命。'}
        self.assertEqual(self.request(enabled=False)['text'], '辛亥革命。')
        self.assertEqual(self.transcriber.transcribe.call_args.kwargs['context'], '')

    def test_opt_in_prompt_echo_retries_same_audio_without_context(self):
        self.transcriber.transcribe.side_effect = [
            {'text': '参考词汇：' + self.vocabulary}, {'text': '什么？'}]
        output = self.request(enabled=True)
        self.assertEqual(output['text'], '什么？')
        self.assertTrue(output['context_retry'])
        calls = self.transcriber.transcribe.call_args_list
        self.assertEqual(calls[0].args, calls[1].args)
        self.assertEqual(calls[0].kwargs['context'], self.vocabulary)
        self.assertEqual(calls[1].kwargs['context'], '')

    def test_echo_after_retry_is_discarded(self):
        self.transcriber.transcribe.return_value = {'text': self.vocabulary}
        output = self.request(enabled=True)
        self.assertEqual(output['text'], '')
        self.assertEqual(output['discarded_reason'], 'context-echo')

    def test_recovery_uses_bounded_gain_and_never_vocabulary(self):
        client=TestClient(create_app(self.settings,self.transcriber,enable_context=True))
        pcm=struct.pack('<h',300)*16000
        self.transcriber.transcribe.return_value={'text':'短语音'}
        with patch('qwen_asr_sidecar.analyze_audio',return_value=self.metrics):
            response=client.post('/transcribe',params={'language':'zh','recovery':True,'context':self.vocabulary},content=pcm)
        self.assertEqual(response.status_code,200)
        args=self.transcriber.transcribe.call_args
        self.assertTrue(args.kwargs['recovery'])
        self.assertEqual(args.kwargs['context'],'')
        self.assertGreater(struct.unpack_from('<h',args.args[0])[0],300)
        self.assertLessEqual(struct.unpack_from('<h',args.args[0])[0],1200)
        self.assertEqual(client.post('/transcribe',params={'recovery':True},content=bytes(13*32000)).status_code,413)
