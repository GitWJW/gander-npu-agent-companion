const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
class Element{
  constructor(){this.children=[];this.textContent='';this.value='';this.checked=false;this.disabled=false;this.dataset={};this.style={};this.width=100;this.height=50;this.clicks=0;this.listeners={};}
  append(...nodes){this.children.push(...nodes);}click(){this.clicks++;if(this.onclick)this.onclick();}
  addEventListener(name,fn){this.listeners[name]=fn;}getContext(){return {clearRect(){},beginPath(){},moveTo(){},lineTo(){},stroke(){}};}
  hasAttribute(){return false;}
  showModal(){this.open=true;}close(){this.open=false;}remove(){}
}
const elements=new Map(),storage=new Map(),$=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
let messages=[],clears=0,fetches=0;const scheduled=[];
const context={document:{getElementById:$,createElement(){return new Element();},querySelectorAll(){return [];},body:new Element()},
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  MutationObserver:class{observe(){}},BrainChat:{export:()=>messages,clearConversation(){messages=[];clears++;}},
  Date,Map,JSON,Number,Math,Uint8Array,DataView,URL,URLSearchParams,WebSocket:{OPEN:1,CLOSED:3},
  atob:s=>Buffer.from(s,'base64').toString('binary'),btoa:s=>Buffer.from(s,'binary').toString('base64'),
  setTimeout(fn){scheduled.push(fn);return scheduled.length;},setInterval(){return 1;},fetch:async()=>(fetches++,{ok:true,json:async()=>({workspace:'/fixture',path:'',entries:[],upload_enabled:true})})};
vm.createContext(context);vm.runInContext(fs.readFileSync(__dirname+'/ui/adapter.js','utf8'),context);
const consoleUi=context.GanderConsole,sent=[],listeners={};
const socket={readyState:1,send:raw=>sent.push(JSON.parse(raw)),addEventListener:(name,fn)=>listeners[name]=fn};
consoleUi.attach(socket);consoleUi.receive({type:'brain.ready',asr_language:'zh',deployment_os:'windows'});consoleUi.receive({type:'brain.live_enabled'});
assert.equal($('deploymentOS').textContent,'Windows');
assert.equal(sent.length,0,'server default language must not be overwritten');
$('languageSelect').value='zh';$('languageSelect').onchange();
assert.equal(sent[0].type,'brain.asr_language');assert.equal(sent[0].language,'zh');
const audio=Buffer.alloc(640);audio.writeInt16LE(100,0);const packet={type:'input_audio_buffer.append',audio:audio.toString('base64'),sample_rate_hz:16000,format:'pcm16'};
$('gateSlider').value='-46';socket.send(JSON.stringify(packet));assert.deepEqual(sent.at(-1),packet);
$('gateEnabled').checked=true;socket.send(JSON.stringify(packet));assert.equal(sent.at(-1).audio,Buffer.alloc(640).toString('base64'));
const loud=Buffer.alloc(640);for(let i=0;i<640;i+=2)loud.writeInt16LE(5000,i);
socket.send(JSON.stringify({...packet,audio:loud.toString('base64')}));
for(let i=0;i<25;i++){socket.send(JSON.stringify(packet));assert.equal(sent.at(-1).audio,packet.audio);}
socket.send(JSON.stringify(packet));assert.equal(sent.at(-1).audio,Buffer.alloc(640).toString('base64'));
const ack={type:'playback.ack',response_id:'real-response',played_ms:1234};socket.send(JSON.stringify(ack));assert.deepEqual(sent.at(-1),ack);
messages=[{role:'user',text:'Query workspace',time:'12:00'},{role:'assistant',text:'Actual result',time:'12:01'}];
const before=sent.length;$('resetBtn').click();assert.equal(clears,1);assert.equal(sent.length,before);
assert.equal(JSON.parse(storage.get('gander-vllm-console-history-v1'))[0].messages[1].text,'Actual result');
$('stopBtn').click();assert.equal($('callButton').clicks,1);
listeners.close();assert.equal($('startBtn').disabled,false);assert.equal($('stopBtn').disabled,true);
console.log('Console protocol, gate, playback ACK, history and reset checks passed');

(async()=>{
  await new Promise(resolve=>setImmediate(resolve));const before=fetches;
  consoleUi.receive({type:'brain.task_snapshot'});consoleUi.receive({type:'brain.task_notification'});
  assert.equal(scheduled.length,1,'task events must coalesce');
  scheduled.shift()();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(fetches,before+1,'completed task refreshes workspace automatically');
  console.log('Workspace automatic refresh and event coalescing passed');
  $('uploadFilesBtn').click();assert.equal($('uploadDialog').open,true);
  assert.equal($('uploadFilesInput').clicks,0,'main upload button should open dialog, not file picker');
  $('chooseFilesBtn').click();assert.equal($('uploadFilesInput').clicks,1);
  $('uploadFilesInput').files=[{name:'attachment.txt',size:10}];
  await $('uploadFilesInput').onchange();assert.match($('uploadStatus').textContent,/1\/1/);
  $('closeUploadBtn').click();assert.equal($('uploadDialog').open,false);
  $('openSettingsBtn').click();assert.equal($('settingsDialog').open,true);
  $('closeSettingsBtn').click();assert.equal($('settingsDialog').open,false);
  console.log('On-demand upload and settings dialog checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
