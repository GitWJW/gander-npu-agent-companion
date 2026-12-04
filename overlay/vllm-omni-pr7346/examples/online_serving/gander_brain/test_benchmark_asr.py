import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave
from benchmark_asr import main


class BenchmarkTests(unittest.TestCase):
    def test_report_keeps_actual_text_and_expected_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'sample.wav'
            with wave.open(str(path),'wb') as wav:
                wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000);wav.writeframes(b'\0\1'*32000)
            replies=[io.BytesIO(b'{"status":"ok"}'),io.BytesIO(json.dumps(
                {'text':'actual directory','timing':{'inference_ms':10}}).encode())]
            output=io.StringIO()
            with (patch('sys.argv',['benchmark_asr.py','--audio',str(path),'--runs','1',
                '--warmup-runs','0','--expect','directory']),patch('benchmark_asr.urlopen',side_effect=replies),
                contextlib.redirect_stdout(output)):
                main()
            report=json.loads(output.getvalue())
            self.assertEqual(report['audio_seconds'],2)
            self.assertEqual(report['samples'][0]['text'],'actual directory')
            self.assertTrue(report['samples'][0]['expected_found'])
            self.assertEqual(report['samples'][0]['timing']['inference_ms'],10)

    def test_invalid_wav_rejected_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'stereo.wav'
            with wave.open(str(path),'wb') as wav:
                wav.setnchannels(2);wav.setsampwidth(2);wav.setframerate(16000);wav.writeframes(b'\0'*640)
            with (patch('sys.argv',['benchmark_asr.py','--audio',str(path)]),patch('benchmark_asr.urlopen') as http,
                contextlib.redirect_stderr(io.StringIO())):
                with self.assertRaises(SystemExit) as error:main()
                self.assertEqual(error.exception.code,2)
                http.assert_not_called()
