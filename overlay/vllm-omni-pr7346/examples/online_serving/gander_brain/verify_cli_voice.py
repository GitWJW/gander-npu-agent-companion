"""Optional real Gander browser replay against a test gateway with pickup-code.md.
Usage: python verify_cli_voice.py PORT LABEL (requires Playwright Chromium).
"""
import asyncio,base64,json,sys,time
from pathlib import Path
from playwright.async_api import async_playwright,expect
import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly

ROOT=Path(__file__).resolve().parents[3]
def audio(path,start=0,stop=None):
    sr,x=wavfile.read(path)
    x=x.astype(np.float32)
    if x.ndim>1:x=x.mean(axis=1)
    if abs(x).max()>1:x/=32768
    x=resample_poly(x,16000,sr)[int(start*16000):int(stop*16000) if stop is not None else None]
    return base64.b64encode((np.clip(x,-.99,.99)*32767).astype('<i2').tobytes()).decode()
async def main():
    port=sys.argv[1] if len(sys.argv)>1 else '7863'
    async with async_playwright() as p:
        browser=await p.chromium.launch(args=['--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream'])
        context=await browser.new_context(permissions=['microphone','camera'])
        await context.add_init_script("""(() => {
          let micContext,destination;
          const orig=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          navigator.mediaDevices.getUserMedia=async c=>{
            if(!c.audio||c.video)return orig(c);
            micContext=new AudioContext({sampleRate:16000});
            destination=micContext.createMediaStreamDestination();
            await micContext.resume();return destination.stream;
          };
          window.feedPCM=raw=>{
            const bytes=Uint8Array.from(atob(raw),c=>c.charCodeAt(0));
            const pcm=new Int16Array(bytes.buffer);
            const buffer=micContext.createBuffer(1,pcm.length,16000);
            const channel=buffer.getChannelData(0);
            for(let i=0;i<pcm.length;i++)channel[i]=pcm[i]/32768;
            const source=micContext.createBufferSource();source.buffer=buffer;source.connect(destination);source.start();
          };
        })()""")
        page=await context.new_page()
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        await page.goto(f'http://127.0.0.1:{port}/')
        await expect(page.locator('#brainTaskList')).to_be_visible()
        await expect(page.locator('#brainModeLabel')).to_contain_text(sys.argv[2] if len(sys.argv)>2 else 'OpenCode',timeout=20000)
        assert await page.locator('#consoleCameraBtn').count()==0
        await page.evaluate("""() => {
          window.uxEvents=[];
          const orig=BrainUI.receive.bind(BrainUI);
          BrainUI.receive=e=>{
            const event={...e,at:performance.now()};
            delete event.audio; if(e.type.endsWith('audio.delta'))delete event.delta;
            uxEvents.push(event);return orig(e);
          };
        }""")
        await page.locator('#startBtn').click()
        await expect(page.locator('#stopBtn')).to_be_enabled(timeout=30000)
        await page.evaluate('raw=>feedPCM(raw)',audio(ROOT/'tests/assets/minicpmo_4_5/tool_request_16k.wav'))
        # Wait for native model tool call/acceptance; then ask an unrelated ordinary question
        try:
            await page.wait_for_function("uxEvents.some(e=>e.type==='brain.planning'||(e.type==='brain.accepted'&&e.receipt?.task_ids?.length))",timeout=60000)
            await page.evaluate('raw=>feedPCM(raw)',audio(ROOT/'tests/assets/minicpmo_4_5/soft_interrupt_16k.wav',13.5,18.8))
            await page.wait_for_function("uxEvents.some(e=>e.type==='brain.accepted' && e.receipt?.task_ids?.length)",timeout=60000)
            accepted=await page.evaluate("uxEvents.find(e=>e.type==='brain.accepted'&&e.receipt?.task_ids?.length)")
            print('ACCEPTED',json.dumps(accepted,ensure_ascii=False),flush=True)

            await page.wait_for_function("uxEvents.some(e=>e.type==='brain.task_result')",timeout=120000)
            # Wait for actual result delivery to Gander and spoken response.
            try: await page.wait_for_function("uxEvents.some(e=>e.type==='brain.applied')",timeout=45000)
            except Exception: pass
            await page.wait_for_function("uxEvents.some(e=>e.type==='response.output_audio_transcript.done'&&e.transcript?.includes('松柏七号'))",timeout=45000)
            await expect(page.locator('#taskNotice')).not_to_be_visible(timeout=10000)
            final=await page.evaluate("uxEvents.find(e=>e.type==='brain.task_result')")
            assert final['elapsed_ms']>=0 and final['clock_running'] is False
            expected=f"{final['elapsed_ms']/1000:.1f} 秒" if final['elapsed_ms']<60000 else f"{final['elapsed_ms']//1000} 秒"
            await expect(page.locator('#brainTaskList')).to_contain_text(expected)
            print('AUTHORITATIVE CLOCK',final['elapsed_ms'],expected,flush=True)
            answers=await page.evaluate("uxEvents.filter(e=>e.type==='response.output_audio_transcript.done').map(e=>({text:e.transcript,at:e.at}))")
            print('SPOKEN ANSWERS',json.dumps(answers,ensure_ascii=False),flush=True)
            assert any(('二' in a['text'] or '2' in a['text']) and a['at']<final['at'] for a in answers),answers
            assert not any('主动补报' in a['text'] for a in answers),answers
        finally:
            events=await page.evaluate('uxEvents')
            Path('gander-browser-'+port+'-events.json').write_text(json.dumps(events,ensure_ascii=False,indent=2))
            for e in events:
                if e['type'] in ['brain.ready','brain.warmed','brain.warmup_failed','brain.speech_started','brain.turn_final','brain.task_detected','brain.accepted','brain.task_state','brain.execution_progress','brain.task_result','brain.delivery_deferred','brain.applied','brain.delivery_retry','brain.error','error','response.created','response.done','playback-started','playback-drained','output_audio_buffer.cleared','brain.reply_interrupted']:
                    print(json.dumps({k:v for k,v in e.items() if k not in ('session','response','audio_metrics')},ensure_ascii=False)[:800],flush=True)
            print('TASKS:',await page.locator('#brainTaskList').inner_text(),flush=True)
            print('DIALOGUE:',await page.locator('#brainConversation').inner_text(),flush=True)
            print('ERRORS:',errors,flush=True)
            await page.locator('#stopBtn').click()
            await browser.close()
        assert not errors
        assert any(e['type']=='brain.task_result' and e.get('status')=='completed' and '松柏七号' in e.get('result','') for e in events)
        assert any(e['type']=='brain.applied' for e in events)
asyncio.run(main())
