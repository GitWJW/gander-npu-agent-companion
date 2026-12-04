/* Event-flow UI regression without a microphone or inference backend. */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
class Element{
  constructor(){this.children=[];this.dataset={};this._text='';this.scrollHeight=100;this.scrollTop=100;this.clientHeight=100;}
  append(...items){for(const item of items){if(item.parent&&item.parent.children.includes(item))item.remove();item.parent=this;this.children.push(item);}}
  insertBefore(node,next){if(node.parent&&node.parent.children.includes(node))node.remove();this.children.splice(this.children.indexOf(next),0,node);node.parent=this;}
  remove(){if(this.parent)this.parent.children.splice(this.parent.children.indexOf(this),1);}
  set textContent(value){this._text=value;this.children=[];}
  get textContent(){return this._text;}
}
const elements=new Map(),frames=[],timeouts=new Map();let nextTimer=0,now=0,tick;
const context={document:{getElementById(id){if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},
  createElement(){return new Element();}},Date,Map,Number,JSON,Blob,URL,
  performance:{now:()=>now},requestAnimationFrame(fn){frames.push(fn);return frames.length;},setInterval(fn){tick=fn;return 1;},clearInterval(){},setTimeout(fn){timeouts.set(++nextTimer,fn);return nextTimer;},clearTimeout(id){timeouts.delete(id);}};
vm.createContext(context);vm.runInContext(fs.readFileSync(__dirname+'/chat.js','utf8'),context);
const chat=context.BrainChat,receive=event=>{chat.receive(event);while(frames.length)frames.shift()();};
chat.reset();
receive({type:'brain.speech_started',turn_id:'u1'});
receive({type:'response.created',response:{id:'r1'}});
receive({type:'response.output_audio_transcript.delta',response_id:'r1',delta:'已收到，'});
receive({type:'response.output_audio_transcript.delta',response_id:'r1',delta:'正在处理。'});
receive({type:'response.output_audio_transcript.done',response_id:'r1',transcript:'已收到，正在处理。'});
receive({type:'response.output_text.done',response_id:'r1',text:'duplicate alternative'});
receive({type:'brain.turn_final',turn_id:'u1',text:'<script>列出真实文件</script>',asr_ms:125});
const messages=chat.export();assert.equal(messages.length,2);assert.equal(messages[0].role,'user');
assert.equal(messages[0].text,'<script>列出真实文件</script>');assert.equal(messages[1].text,'已收到，正在处理。');
receive({type:'brain.task_detected',call_id:'c1',name:'目录查询',message:'已收到，等待完整指令'});
let card=elements.get('brainTaskList').children[0];assert.match(card.children[1].textContent,/等待完整指令/);
assert.doesNotMatch(card.children[1].textContent,/正在执行/);
receive({type:'brain.planning',call_id:'c1'});assert.match(card.children[1].textContent,/正在规划/);
receive({type:'brain.accepted',call_id:'c1',objective:'列出实际文件',receipt:{status:'accepted',task_ids:['t1']}});
receive({type:'brain.task_state',call_id:'c1',task_id:'t1',status:'running',created_at_ms:Date.now()-94000,elapsed_ms:500,timing_as_of_ms:1000,clock_running:true});
assert.match(card.children[1].textContent,/正在执行 · 0 秒/);
now=4500;tick();assert.match(card.children[1].textContent,/正在执行 · 5 秒/);
receive({type:'brain.task_interaction',task_id:'t1',delivery_id:'permission-1',interaction:{kind:'permission'},message:'Allow creating abc.txt?',speech_message:'请确认是否允许创建文件。'});
assert.match(card.children[1].textContent,/等待权限确认/);assert.equal(card.children.length,5);
assert.match(chat.export().at(-1).text,/请确认是否允许创建文件/);
assert.match(elements.get('brainConversation').children.at(-1).children[2].children[1].textContent,/Allow creating abc.txt/);
// Native Worker may remain running throughout approval. Bind a click to the
// displayed interaction, disable repeat clicks, and consume the actual receipt.
const controls=[];context.BrainUI={control(event){controls.push(event);return true;}};
receive({type:'brain.task_state',task_id:'t1',status:'waiting_permission',interaction_id:'p1',interaction_state:'pending',timing_as_of_ms:1100});
const [cancel,allow,deny]=card.children[4].children;
assert.equal(allow.disabled,true);
receive({type:'brain.task_interaction',task_id:'t1',interaction_id:'p1',interaction:{kind:'permission'},message:'first approval'});
assert.equal(allow.disabled,false);allow.onclick();allow.onclick();deny.onclick();
assert.equal(controls.length,1);assert.equal(controls[0].interaction_id,'p1');assert.equal(allow.disabled,true);
assert.match(card.children[1].textContent,/正在提交权限决定/);
receive({type:'brain.control_result',action:'allow_once',task_id:'t1',interaction_id:'p1',
  receipt:{status:'ok',task_ids:['t1']},current_state:{task_id:'t1',status:'running',interaction_id:null,interaction_state:null,timing_as_of_ms:1200}});
assert.match(card.children[1].textContent,/正在执行/);assert.equal(allow.hidden,true);
receive({type:'brain.task_interaction',task_id:'t1',interaction_id:'p1',interaction:{kind:'permission'},message:'stale'});
assert.equal(allow.hidden,true,'late voice notice cannot resurrect approved permission');
receive({type:'brain.task_state',task_id:'t1',status:'waiting_permission',interaction_id:'p2',interaction_state:'pending',timing_as_of_ms:1300});
receive({type:'brain.task_interaction',task_id:'t1',interaction_id:'p2',interaction:{kind:'permission'},message:'second approval'});
assert.equal(allow.disabled,false);
receive({type:'brain.control_result',action:'allow_once',task_id:'t1',interaction_id:'p1',
  receipt:{status:'invalid_action',reason:'permission_not_pending'},current_state:{task_id:'t1',status:'waiting_permission',interaction_id:'p2',interaction_state:'pending',timing_as_of_ms:1301}});
assert.equal(allow.disabled,false);deny.onclick();assert.equal(controls[1].interaction_id,'p2');
receive({type:'brain.control_result',action:'deny',task_id:'t1',interaction_id:'p2',
  receipt:{status:'ok'},current_state:{task_id:'t1',status:'running',interaction_id:null,interaction_state:null,timing_as_of_ms:1400}});
assert.equal(deny.hidden,true);
receive({type:'brain.task_snapshot',task_id:'t1',status:'completed',result:'brain-proof.txt',elapsed_ms:14734,timing_as_of_ms:2000,clock_running:false});
receive({type:'brain.task_state',call_id:'c1',task_id:'t1',status:'running'});
assert.match(card.children[1].textContent,/已完成 · 14.7 秒/);assert.equal(card.children.length,5);
now=80000;tick();assert.match(card.children[1].textContent,/已完成 · 14.7 秒/);
receive({type:'response.done',response:{id:'r2',output:[{type:'message',content:[{type:'output_text',text:'最终完整回答'}]}]}});
assert.equal(chat.export().at(-1).text,'最终完整回答');
const notification={type:'brain.task_notification',delivery_id:'d1',task_id:'t1',
  objective:'查询实际工作目录',status:'completed',result:'/actual/workspace'};
receive({...notification,type:'brain.task_result',generation:1});
receive(notification);receive(notification);
assert.equal(chat.export().length,6,'completion notice must not enter conversation history');
assert.match(elements.get('taskNotice').textContent,/目录查询.*已完成/);
assert.equal(elements.get('taskNotice').hidden,false);
assert.equal(timeouts.size,1,'duplicate notification must not prolong the toast');
for(const fn of [...timeouts.values()])fn();
assert.equal(elements.get('taskNotice').hidden,true);
receive(notification);assert.equal(elements.get('taskNotice').hidden,true);
assert.equal(card.children.length,5);
assert.equal(card.children.some(child=>child.textContent.includes('actual/workspace')),false);
receive({type:'brain.task_state',task_id:'t1',generation:2,status:'running'});
assert.match(card.children[1].textContent,/正在执行/);
receive({type:'brain.task_snapshot',task_id:'t1',generation:1,status:'completed'});
assert.match(card.children[1].textContent,/正在执行/);
receive({type:'brain.closed'});assert.equal(elements.get('brainDialogueStatus').textContent,'会话已结束');
chat.clearConversation();assert.equal(chat.export().length,0);assert.equal(elements.get('brainTaskList').children.length,1);
chat.reset();assert.equal(chat.export().length,0);
receive({type:'brain.speech_started',turn_id:'quiet'});
receive({type:'brain.asr_started',turn_id:'quiet'});
assert.equal(chat.export().length,0);assert.equal(elements.get('brainConversation').children[0].hidden,false);
receive({type:'brain.error',source:'live_asr',turn_id:'quiet',message:'ASR returned no usable speech: no-speech'});
receive({type:'brain.speech_discarded',turn_id:'quiet'});assert.equal(chat.export().length,0);
receive({type:'brain.planning',call_id:'plan'});
receive({type:'brain.coordinator_plan',call_id:'plan',event_id:'plan',message:'协调方案（待校验）',summary:'读取并核验',steps:['读取文件','核验报告']});
assert.equal(chat.export().length,0);
assert.match(elements.get('brainTaskList').children[0].children[3].textContent,/2 项调度动作/);
receive({type:'brain.execution_progress',thread_id:'thread',item_id:'cmd',message:'执行命令开始：pwd'});
receive({type:'brain.execution_progress',thread_id:'thread',item_id:'cmd',message:'执行命令结束：pwd'});
assert.equal(chat.export().length,0);
chat.reset();
receive({type:'response.created',response:{id:'fast'},console_time_ms:2000});
receive({type:'response.output_audio_transcript.done',response_id:'fast',transcript:'快速回复'});
receive({type:'brain.turn_final',turn_id:'late',text:'较早的提问',speech_started_ms:1000});
const timeline=elements.get('brainConversation').children;
assert.equal(timeline[0].children[1].textContent,'较早的提问');
assert.equal(chat.export()[0].role,'user');
console.log('Dialogue/task event-flow and speech-time ordering checks passed');

chat.reset();
receive({type:'brain.speech_started',turn_id:'u1',speech_started_ms:1000});
receive({type:'brain.asr_started',turn_id:'u1',speech_started_ms:1000});
receive({type:'brain.speech_started',turn_id:'u2',speech_started_ms:3000});
receive({type:'brain.turn_final',turn_id:'u1',text:'第一句',speech_started_ms:1000});
assert.equal(elements.get('brainDialogueStatus').textContent,'正在聆听');
receive({type:'response.created',response:{id:'r'},console_time_ms:4000});
receive({type:'response.output_audio_transcript.delta',response_id:'r',delta:'正在回复'});
receive({type:'brain.reply_interrupted',response_id:'r'});
assert.match(elements.get('brainConversation').children.at(-1).children[0].textContent,/已打断/);
console.log('Overlapping ASR and interruption timeline checked');

chat.reset();
receive({type:'brain.task_detected',call_id:'wrong',name:'读取文档内容'});
receive({type:'brain.task_ignored',call_id:'wrong'});
assert.equal(elements.get('brainTaskList').children.length,0);
chat.reset();
receive({type:'brain.speech_started',turn_id:'ambient',ambient_capture:true,speech_started_ms:1000});
receive({type:'brain.turn_final',turn_id:'ambient',ambient_capture:true,text:'旁人说话',speech_started_ms:1000});
assert.match(elements.get('brainConversation').children[0].children[0].textContent,/现场语音/);
assert.equal(chat.export()[0].ambient,true);

chat.reset();controls.length=0;
receive({type:'brain.task_detected',call_id:'topic',name:'incorrect topic'});
receive({type:'brain.task_topic_uncertain',call_id:'topic',name:'技术调研报告（主题待确认）'});
assert.match(elements.get('brainTaskList').children[0].children[0].textContent,/主题待确认/);
receive({type:'brain.accepted',call_id:'topic',receipt:{status:'ok',task_ids:['report']}});
receive({type:'brain.task_state',task_id:'report',status:'waiting_user',interaction_id:'q1',interaction_state:'pending',timing_as_of_ms:1});
receive({type:'brain.task_interaction',task_id:'report',interaction_id:'q1',interaction:{kind:'choice'},message:'请确认准确的英文名称'});
const replyGroup=elements.get('brainTaskList').children[0].children[4].children[3];
const [,replyInput,alternate,submit]=replyGroup.children;
assert.equal(replyGroup.hidden,false);assert.equal(submit.disabled,true);
receive({type:'brain.task_reply_candidate',task_id:'report',interaction_id:'q1',turn_id:'voice1',text:'开发技术。'});
assert.equal(replyInput.value,'开发技术。');assert.equal(controls.length,0,'ASR candidate alone cannot submit task');
replyInput.value='Java 开发技术';replyInput.oninput();
receive({type:'brain.task_reply_candidate',task_id:'report',interaction_id:'q1',turn_id:'voice1',text:'开发技术。',alternative:'Java 技术'});
assert.equal(replyInput.value,'Java 开发技术');assert.equal(alternate.hidden,false);
submit.onclick();submit.onclick();
assert.equal(controls.length,1);assert.equal(controls[0].action,'reply');assert.equal(controls[0].text,'Java 开发技术');assert.equal(controls[0].interaction_id,'q1');
receive({type:'brain.control_result',task_id:'report',action:'reply',interaction_id:'q1',receipt:{status:'ok'},
  current_state:{task_id:'report',status:'running',interaction_id:null,interaction_state:null,timing_as_of_ms:2}});
assert.equal(replyGroup.hidden,true);

chat.reset();
receive({type:'brain.task_detected',call_id:'old',name:'旧任务',console_time_ms:1000});
receive({type:'brain.accepted',call_id:'old',receipt:{status:'ok',task_ids:['old-id']}});
receive({type:'brain.task_state',task_id:'old-id',name:'旧任务',status:'running',created_at_ms:1000});
receive({type:'brain.task_detected',call_id:'new',name:'新任务',console_time_ms:2000});
assert.equal(elements.get('brainTaskList').children[0].children[0].textContent,'新任务');
receive({type:'brain.accepted',call_id:'new',receipt:{status:'ok',task_ids:['new-id']}});
receive({type:'brain.task_state',task_id:'new-id',name:'新任务',status:'running',created_at_ms:2000});
receive({type:'brain.task_state',task_id:'old-id',name:'旧任务',status:'completed',created_at_ms:1000});
assert.deepEqual(elements.get('brainTaskList').children.map(n=>n.children[0].textContent),['新任务','旧任务']);
// A delayed snapshot must use creation time, rather than arrival time.
receive({type:'brain.task_state',task_id:'older-id',name:'更早任务',status:'completed',created_at_ms:500});
assert.deepEqual(elements.get('brainTaskList').children.map(n=>n.children[0].textContent),['新任务','旧任务','更早任务']);
chat.reset();
receive({type:'response.created',response:{id:'answer'},console_time_ms:4000});
receive({type:'response.output_audio_transcript.done',response_id:'answer',transcript:'正常回复',console_time_ms:4000});
receive({type:'brain.asr_started',source:'model_hint_asr',turn_id:'missing',speech_started_ms:2000,ambient_capture:true});
receive({type:'brain.turn_final',source:'model_hint_asr',turn_id:'missing',text:'补写的真实语音',speech_started_ms:2000,ambient_capture:true});
assert.equal(chat.export()[0].text,'补写的真实语音');
assert.match(elements.get('brainConversation').children[0].children[0].textContent,/补写/);
receive({type:'brain.subtitle_unavailable',source:'model_hint_asr',turn_id:'failed',speech_started_ms:6000});
assert.match(chat.export().at(-1).text,/未生成可靠字幕/);
receive({type:'brain.task_reply_candidate',task_id:'report',interaction_id:'q1',turn_id:'late',text:'stale'});
assert.equal(replyGroup.hidden,true);
