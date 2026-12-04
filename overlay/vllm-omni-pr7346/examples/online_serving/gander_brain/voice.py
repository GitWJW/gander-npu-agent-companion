"""Native Gander ASR protocol: mono 16 kHz little-endian PCM16."""
import asyncio
import json
import time
import uuid
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from asr_context import is_context_echo

MAX_BYTES = 16000 * 2 * 60


class AsrNoSpeech(ValueError):
    def __init__(self, result):
        self.details = {key:result.get(key) for key in
            ('discarded_reason','audio','confidence','language','language_probability','discarded_segments','timing')}
        reason = result.get('discarded_reason') or 'empty-transcript'
        super().__init__('ASR returned no usable speech: ' + str(reason))


async def transcribe(url, pcm, language='', timeout=120, *, return_details=False, context='', recovery=False):
    def request():
        params = {'sample_rate': 16000, 'language': language}
        if context:
            params['context'] = context
        if recovery:
            params['recovery'] = 'true'
        endpoint = url.rstrip('/') + '/transcribe?' + urlencode(params)
        req = Request(endpoint, data=pcm, headers={'Content-Type': 'application/octet-stream'})
        with urlopen(req, timeout=timeout) as response:
            result = json.load(response)
        text = result.get('text')
        if isinstance(text, str) and context and is_context_echo(text, context):
            raise AsrNoSpeech({**result, 'discarded_reason': 'context-echo'})
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise AsrNoSpeech(result)
        return {**result, 'text':text.strip()} if return_details else text.strip()
    return await asyncio.wait_for(asyncio.to_thread(request), timeout + 1)


class Transcripts:
    """Short-lived, single-use server transcripts; browser cannot replace their text."""
    def __init__(self):
        self.items = {}

    def put(self, text, digest):
        now = time.monotonic()
        self.items = {key: value for key, value in self.items.items() if value[0] > now}
        if len(self.items) >= 128:
            raise ValueError('Too many pending transcripts')
        key = uuid.uuid4().hex
        self.items[key] = (now + 300, text, digest)
        return key

    def take(self, key):
        value = self.items.pop(key, None)
        if not value or value[0] <= time.monotonic():
            raise ValueError('Voice transcript expired or already used; record again')
        return {'type': 'brain.bind', 'text': value[1], 'source': 'voice_asr',
                'transcript_id': key, 'audio_sha256': value[2]}
