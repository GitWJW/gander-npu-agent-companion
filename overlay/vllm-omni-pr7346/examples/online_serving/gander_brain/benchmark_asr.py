"""Compare real ASR latency and returned text using the same WAV, without Brain/GPU Gander."""
import argparse
import json
import statistics
import time
from urllib.request import Request, urlopen
from urllib.parse import urlencode
import wave


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--audio',required=True,help='Mono PCM16 16000 Hz WAV containing real speech')
    p.add_argument('--url',default='http://127.0.0.1:8995')
    p.add_argument('--language',default='zh')
    p.add_argument('--runs',type=int,default=5)
    p.add_argument('--warmup-runs',type=int,default=1)
    p.add_argument('--timeout',type=float,default=120)
    p.add_argument('--expect',help='Optional exact substring to check transcription quality')
    args=p.parse_args()
    if args.runs<1 or args.warmup_runs<0 or args.timeout<=0:p.error('Invalid run count or timeout')
    with wave.open(args.audio,'rb') as wav:
        if (wav.getnchannels(),wav.getsampwidth(),wav.getframerate(),wav.getcomptype())!=(1,2,16000,'NONE'):
            p.error('--audio must be mono uncompressed PCM16 16 kHz WAV')
        pcm=wav.readframes(wav.getnframes())
    if not pcm:p.error('Audio is empty')
    base=args.url.rstrip('/')
    with urlopen(base+'/health',timeout=args.timeout) as response:health=json.load(response)
    samples=[]
    for i in range(args.warmup_runs+args.runs):
        request=Request(base+'/transcribe?'+urlencode({'sample_rate':16000,'language':args.language}),
            data=pcm,headers={'Content-Type':'application/octet-stream'})
        start=time.perf_counter()
        with urlopen(request,timeout=args.timeout) as response:result=json.load(response)
        elapsed=round((time.perf_counter()-start)*1000,1)
        if i>=args.warmup_runs:
            samples.append({'request_ms':elapsed,'text':result.get('text',''),
                'timing':result.get('timing'), 'expected_found':args.expect in result.get('text','') if args.expect else None})
    times=sorted(x['request_ms'] for x in samples)
    report={'health':health,'audio_seconds':len(pcm)/32000,'warmup_runs':args.warmup_runs,
        'median_request_ms':statistics.median(times),'max_request_ms':max(times),
        'median_rtf':statistics.median(times)/(len(pcm)/32), 'samples':samples}
    print(json.dumps(report,ensure_ascii=False,indent=2))
    if any(not x['text'].strip() or x['expected_found'] is False for x in samples):
        raise SystemExit(1)


if __name__=='__main__':main()
