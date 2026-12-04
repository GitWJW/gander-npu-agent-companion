import asyncio
import json
import unittest
from unittest.mock import patch
from io import BytesIO
from voice import Transcripts, transcribe


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_asr_protocol(self):
        with patch('voice.urlopen', return_value=BytesIO(json.dumps({'text':'列出文件'}).encode())) as http:
            self.assertEqual(await transcribe('http://localhost:8995', b'\0\1', 'zh'), '列出文件')
            request = http.call_args.args[0]
            self.assertIn('/transcribe?sample_rate=16000&language=zh', request.full_url)
            self.assertEqual(request.data,b'\0\1')

    async def test_empty_speech_rejected(self):
        with patch('voice.urlopen', return_value=BytesIO(b'{"text":""}')):
            with self.assertRaises(ValueError): await transcribe('http://localhost:8995', b'\0\0')

    async def test_empty_speech_preserves_diagnostic_reason(self):
        result={'text':'','discarded_reason':'silence-or-background-noise','audio':{'rms':.001},'timing':{'inference_ms':2}}
        with patch('voice.urlopen',return_value=BytesIO(json.dumps(result).encode())):
            with self.assertRaises(ValueError) as error:await transcribe('http://localhost:8995',b'\0\0')
            self.assertEqual(error.exception.details['discarded_reason'],result['discarded_reason'])

    async def test_transcript_single_use_and_expiry(self):
        cache=Transcripts();key=cache.put('actual task','digest')
        self.assertEqual(cache.take(key)['text'],'actual task')
        with self.assertRaises(ValueError): cache.take(key)
        key=cache.put('expired','digest')
        with patch('voice.time.monotonic',return_value=cache.items[key][0]+1):
            with self.assertRaises(ValueError): cache.take(key)

    async def test_vocabulary_context_is_encoded_only_when_supplied(self):
        from urllib.parse import parse_qs, urlsplit
        with patch('voice.urlopen', return_value=BytesIO(b'{"text":"ok"}')) as http:
            await transcribe('http://localhost:8995', b'\0\1', 'zh', context='夏朝、商朝')
            query = parse_qs(urlsplit(http.call_args.args[0].full_url).query)
            self.assertEqual(query['context'], ['夏朝、商朝'])

    async def test_legacy_sidecar_context_echo_is_not_a_transcript(self):
        result={'text':'参考词汇：sample utils、示例项目计划书。'}
        with patch('voice.urlopen', return_value=BytesIO(json.dumps(result).encode())):
            with self.assertRaises(ValueError) as error:
                await transcribe('http://localhost:8995', b'\0\1', 'zh',
                                 context='sample utils、示例项目计划书')
            self.assertEqual(error.exception.details['discarded_reason'], 'context-echo')
