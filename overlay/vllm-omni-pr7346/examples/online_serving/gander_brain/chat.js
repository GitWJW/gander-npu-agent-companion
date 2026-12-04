/* Dialogue and task timeline. UI feedback is distinct from Gander's spoken answer. */
(function(root){
  'use strict';
  const $=id=>document.getElementById(id), messages=new Map(), tasks=new Map(), taskCalls=new Map();
  let activeResponse='opening', latestSpeech=null, frame, timer, noticeTimer;
  let taskOrdinal=0;
  const noticedTasks=new Set();
  const mono=()=>root.performance?.now?.()??Date.now();
  function elapsed(value){return Math.max(0,(value.elapsedMs||0)+(value.clockRunning?mono()-value.clockAnchor:0));}
  function duration(value){const seconds=elapsed(value)/1000;return (value.done&&seconds<60?seconds.toFixed(1):Math.floor(seconds))+' 秒';}
  function hideNotice(){clearTimeout(noticeTimer);noticeTimer=null;const notice=$('taskNotice');if(notice){notice.hidden=true;notice.textContent='';}}
  function notifyTask(event,value){
    const key=event.task_id+':'+(event.generation||1);
    if(noticedTasks.has(key))return;noticedTasks.add(key);
    const notice=$('taskNotice');if(!notice)return;
    clearTimeout(noticeTimer);notice.textContent=compact(value?.name||event.name||'后台任务',60)+' · '+(labels[event.status]||event.status);
    notice.hidden=false;noticeTimer=setTimeout(hideNotice,4000);
  }
  const labels={queued:'排队中',pending:'等待执行',running:'正在执行',completed:'已完成',
    failed:'执行失败',cancelled:'已取消',canceled:'已取消',blocked:'等待处理',
    partial:'部分完成',finalizing:'正在整理结果',cancelling:'正在取消',
    ambiguous:'需要明确任务目标',no_such_task:'未找到目标任务',unsupported:'操作不支持',
    invalid_action:'操作无效',rejected:'未受理',waiting_permission:'等待权限决定',waiting_user:'等待补充信息'};
  function compact(value,limit){const text=String(value||'').replace(/\s+/g,' ').trim();return text.length>limit?text.slice(0,limit)+'…':text;}
  function schedule(){
    if(frame) return;
    frame=requestAnimationFrame(()=>{
      frame=null;
      const view=$('brainConversation'),nearBottom=view.scrollHeight-view.scrollTop-view.clientHeight<80;
      for(const msg of messages.values()){
        msg.body.textContent=msg.text;
        msg.meta.textContent=`${msg.role==='user'?(msg.ambient?'现场语音':'你'):msg.role==='assistant'?'Gander':'系统'} · ${msg.time}${msg.pending?' · '+msg.pending:msg.interrupted?' · 已打断':msg.recovered?' · 补写':''}`;
      }
      if(nearBottom) view.scrollTop=view.scrollHeight;
    });
  }
  function message(key,role,text,pending=false,startedAt){
    let msg=messages.get(key);
    if(!msg){
      const node=document.createElement('article'),meta=document.createElement('div'),body=document.createElement('p');
      node.className='message brain-message '+role;meta.className='message-meta brain-message-meta';body.className='message-text';node.append(meta,body);
      const timestamp = Number.isFinite(startedAt) ? startedAt : Date.now();
      const view = $('brainConversation');
      const next = [...messages.values()].filter(item => item.timestamp > timestamp)
        .sort((a,b)=>a.timestamp-b.timestamp)[0];
      if (next) view.insertBefore(node, next.node);
      else view.append(node);
      msg={role,text:'',timestamp,time:new Date(timestamp).toLocaleTimeString(),meta,body,node,pending};messages.set(key,msg);
    }
    msg.text=text||'';msg.pending=pending;msg.node.hidden=!pending&&!msg.text.trim();schedule();return msg;
  }
  function task(call, id){
    if(!id&&call){for(const [taskId,taskCall] of taskCalls){if(taskCall===call){id=taskId;break;}}}
    const callKey='call:'+call, key=id?'task:'+id:callKey;
    let value=tasks.get(key), pending=call&&tasks.get(callKey);
    if(id&&pending&&pending!==value){
      if(value)pending.node.remove();
      else{value=pending;tasks.set(key,value);}
      tasks.delete(callKey);
    }
    if(!value){
      const node=document.createElement('article'),title=document.createElement('strong'),state=document.createElement('p');
      const objective=document.createElement('p'),progress=document.createElement('p'),actions=document.createElement('div');
      const cancel=document.createElement('button'),allow=document.createElement('button'),deny=document.createElement('button');
      const replyGroup=document.createElement('div'),replyHint=document.createElement('p'),replyInput=document.createElement('textarea');
      const replyButton=document.createElement('button'),alternativeButton=document.createElement('button');
      node.className='brain-task';objective.className='task-objective';progress.className='task-progress';
      actions.className='task-actions';cancel.textContent='取消';allow.textContent='允许一次';deny.textContent='拒绝';
      cancel.type=allow.type=deny.type='button';actions.append(cancel,allow,deny);
      replyGroup.className='task-reply';replyHint.textContent='可直接输入准确名称，或说“任务确认：…”';
      replyInput.rows=2;replyInput.value='';replyInput.placeholder='输入或修正识别内容';
      replyInput.setAttribute?.('aria-label','补充任务信息');replyButton.type=alternativeButton.type='button';
      replyButton.textContent='确认并继续';alternativeButton.hidden=true;
      replyGroup.append(replyHint,replyInput,alternativeButton,replyButton);actions.append(replyGroup);
      node.append(title,state,objective,progress,actions);const list=$('brainTaskList');
      if(list.children.length)list.insertBefore(node,list.children[0]);else list.append(node);
      value={node,title,state,objective,progress,cancel,allow,deny,replyGroup,replyInput,replyButton,alternativeButton,
        name:'后台任务',phase:'等待确认',elapsedMs:0,clockAnchor:mono(),clockRunning:false,done:false,
        createdAt:Date.now(),ordinal:++taskOrdinal};
      tasks.set(key,value);
      cancel.onclick=()=>submitControl(value,'cancel');
      allow.onclick=()=>submitControl(value,'allow_once');
      deny.onclick=()=>submitControl(value,'deny');
      replyInput.oninput=()=>{value.replyDirty=true;drawTasks();};
      replyButton.onclick=()=>submitControl(value,'reply');
      alternativeButton.onclick=()=>{if(value.alternative){replyInput.value=value.alternative;value.replyDirty=true;drawTasks();}};
    }
    if(id)value.id=id;
    return value;
  }
  function submitControl(value,action){
    if(value.done||value.controlPending||!value.id)return;
    if(action!=='cancel'&&(!value.interactionId||value.interactionState!=='pending'||value.presentedInteraction!==value.interactionId))return;
    if(action==='reply'&&!value.replyInput.value.trim())return;
    const interactionId=action==='cancel'?null:value.interactionId;
    value.controlPending={action,interactionId};
    drawTasks();
    if(!root.BrainUI?.control({action,task_id:value.id,interaction_id:interactionId,
      ...(action==='reply'?{text:value.replyInput.value.trim()}:{})})){
      value.controlPending=null;drawTasks();
      $('brainDialogueStatus').textContent='连接已断开，操作未提交，请重新连接';
    }
  }
  function drawTasks(){
    // Newest creation first, never reorder simply because an old task
    // received progress or approval. Move DOM nodes only if necessary.
    const list=$('brainTaskList'),ordered=[...tasks.values()].sort((a,b)=>b.createdAt-a.createdAt||b.ordinal-a.ordinal);
    for(let i=0;i<ordered.length;i++){
      const node=ordered[i].node;
      if(list.children[i]!==node){
        if(list.children[i])list.insertBefore(node,list.children[i]);else list.append(node);
      }
    }
    for(const value of tasks.values()){
      value.title.textContent=value.name;
      const phase=value.controlPending?(value.controlPending.action==='cancel'?'正在提交取消':value.controlPending.action==='reply'?'正在提交补充信息':'正在提交权限决定'):value.interactionState==='resolving'?'正在提交确认':value.phase;
      value.state.textContent=phase+' · '+(value.status==='planning'?Math.floor((mono()-(value.planStartedAt??mono()))/1000)+' 秒':Number.isFinite(value.planFailedMs)?(value.planFailedMs/1000).toFixed(1)+' 秒':duration(value));
      value.state.title=value.status==='planning'?'从任务进入规划开始计时，尚未启动 Worker。':'Worker 开始至结束的实际耗时，包含等待确认，不含后续语音播报。';
      value.state.dataset.status=value.status||'pending';
      value.cancel.hidden=!value.id||value.done;
      value.allow.hidden=value.deny.hidden=!value.id||value.done||value.status!=='waiting_permission';
      value.cancel.disabled=Boolean(value.controlPending);
      value.allow.disabled=value.deny.disabled=Boolean(value.controlPending)||!value.interactionId||value.interactionState!=='pending'||value.presentedInteraction!==value.interactionId;
      value.replyGroup.hidden=value.replyButton.hidden=!value.id||value.done||value.status!=='waiting_user'||value.presentedInteraction!==value.interactionId;
      value.replyInput.disabled=Boolean(value.controlPending)||value.interactionState!=='pending';
      value.replyButton.disabled=value.replyInput.disabled||!value.replyInput.value.trim();
      value.alternativeButton.hidden=value.replyGroup.hidden||!value.alternative;
      value.alternativeButton.disabled=value.replyInput.disabled;
    }
    const count=$('taskCount');
    if(count)count.textContent=String([...tasks.values()].filter(t=>!t.done).length)+' / '+tasks.size;
  }
  function taskForEvent(event){
    const call=event.call_id||taskCalls.get(event.task_id);
    const value=task(call,event.task_id),generation=event.generation||1;
    if(generation<(value.generation||1))return null;
    if(generation>(value.generation||1)){
      value.done=false;value.clockRunning=false;value.elapsedMs=0;value.clockAnchor=mono();value.timingAsOf=null;
      value.controlPending=null;value.interactionId=null;value.interactionState=null;
      value.presentedInteraction=null;
      value.progress.textContent='';
    }
    value.generation=generation;
    if(Number.isFinite(event.created_at_ms))value.createdAt=event.created_at_ms;
    if(event.name)value.name=event.name;
    if(event.objective)value.objective.textContent=compact(event.objective,110);
    if(!(value.done&&event.clock_running)&&Number.isFinite(event.elapsed_ms)&&Number.isFinite(event.timing_as_of_ms)&&
        (value.timingAsOf==null||event.timing_as_of_ms>=value.timingAsOf)){
      value.elapsedMs=Math.max(0,event.elapsed_ms);value.clockAnchor=mono();
      value.clockRunning=Boolean(event.clock_running)&&!value.done;value.timingAsOf=event.timing_as_of_ms;
    }
    return value;
  }
  function setPhase(value,phase,done=false,status){
    if(value.done && !done) return;
    value.phase=phase;if(status)value.status=status;
    if(done&&!value.done){value.elapsedMs=elapsed(value);value.clockRunning=false;value.progress.textContent='';value.controlPending=null;value.interactionId=null;value.interactionState=null;}
    value.done=done;drawTasks();
  }
  function applyTaskState(event){
    const value=taskForEvent(event);if(!value)return null;
    if(Number.isFinite(event.timing_as_of_ms)&&value.timingAsOf!=null&&event.timing_as_of_ms<value.timingAsOf)return value;
    if(Object.hasOwn(event,'interaction_id')){
      if(value.interactionId!==event.interaction_id){
        value.replyInput.value='';value.replyDirty=false;value.alternative=null;value.candidateTurn=null;
      }
      value.interactionId=event.interaction_id;value.interactionState=event.interaction_state;
      if(value.controlPending?.interactionId&&value.controlPending.interactionId!==value.interactionId)value.controlPending=null;
    }
    setPhase(value,labels[event.status]||event.status,['completed','partial','failed','cancelled','canceled'].includes(event.status),event.status);
    return value;
  }
  function assistant(event,text,final,channel){
    const id=event.response_id||event.response?.id||activeResponse;
    const key='assistant:'+id;let msg=messages.get(key);
    // Audio transcription is the authoritative spoken answer; avoid duplicate text/audio rendering.
    if(msg?.channel==='audio' && channel==='text')return;
    const previous=msg && msg.channel===channel ? msg.text : '';
    msg=message(key,'assistant',final?(text||previous):previous+text,false,event.console_time_ms);
    msg.channel=channel;
  }
  function content(event,item){
    const parts=(item?.content||[]);
    const audio=parts.filter(p=>p.transcript).map(p=>p.transcript).join('');
    const text=parts.filter(p=>typeof p.text==='string').map(p=>p.text).join('');
    if(audio||text)assistant(event,audio||text,true,audio?'audio':'text');
  }
  root.BrainChat={reset(){
    hideNotice();noticedTasks.clear();messages.clear();tasks.clear();taskCalls.clear();taskOrdinal=0;$('brainConversation').textContent='';$('brainTaskList').textContent='';
    activeResponse='opening';latestSpeech=null;clearInterval(timer);timer=setInterval(drawTasks,1000);
    $('brainDialogueStatus').textContent='正在连接…';
  },clearConversation(){hideNotice();messages.clear();$('brainConversation').textContent='';},receive(event){
    const type=event.type;
    if(type==='response.created'){
      activeResponse=event.response?.id||event.response_id||'response:'+Date.now();
      message('assistant:'+activeResponse,'assistant','',false,event.console_time_ms);
    }
    if(['response.audio_transcript.delta','response.output_audio_transcript.delta'].includes(type))assistant(event,event.delta||'',false,'audio');
    if(['response.audio_transcript.done','response.output_audio_transcript.done'].includes(type))assistant(event,event.transcript||'',true,'audio');
    if(['response.text.delta','response.output_text.delta'].includes(type))assistant(event,event.delta||'',false,'text');
    if(['response.text.done','response.output_text.done'].includes(type))assistant(event,event.text||'',true,'text');
    if(type==='response.output_item.done' && event.item?.type==='message')content(event,event.item);
    if(type==='response.done'&&event.response?.status!=='cancelled')content(event,{content:(event.response?.output||[])
      .filter(item=>item.type==='message').flatMap(item=>item.content||[])});
    if(type==='brain.reply_interrupted'||type==='output_audio_buffer.cleared'||(type==='response.done'&&event.response?.status==='cancelled')){
      const msg=messages.get('assistant:'+(event.response_id||event.response?.id));
      if(msg){msg.interrupted=true;schedule();}
      if(type==='brain.reply_interrupted'&&event.reason==='asr_directed_request'){
        $('brainDialogueStatus').textContent=event.intent==='stop'?'已停止当前回复':'已打断，正在处理新问题';
      }
    }
    if(type==='brain.speech_started'){
      latestSpeech=event.turn_id;
      message('user:'+event.turn_id,'user','', '聆听中',event.speech_started_ms).ambient=Boolean(event.ambient_capture);
      $('brainDialogueStatus').textContent='正在聆听';
    }
    if(type==='brain.asr_started'){
      const msg=message('user:'+event.turn_id,'user','',event.source==='model_hint_asr'?'补写字幕中':'转写中',event.speech_started_ms);
      msg.ambient=Boolean(event.ambient_capture);msg.recovered=event.source==='model_hint_asr';
      if(latestSpeech===event.turn_id||!latestSpeech)$('brainDialogueStatus').textContent='语音转写中';
    }
    if(type==='brain.turn_final'){
      const msg=message('user:'+event.turn_id,'user',event.text,false,event.speech_started_ms);
      msg.ambient=Boolean(event.ambient_capture);msg.recovered=event.source==='model_hint_asr';
      if(msg.recovered)return;
      if(latestSpeech&&latestSpeech!==event.turn_id)return;
      $('brainDialogueStatus').textContent=`转写完成${Number.isFinite(event.asr_ms)?' · ASR '+(event.asr_ms/1000).toFixed(1)+' 秒':''}`;
      if(Number.isFinite(event.server_timing?.inference_ms))$('brainDialogueStatus').textContent+=
        `（推理 ${(event.server_timing.inference_ms/1000).toFixed(1)} 秒，服务排队 ${event.server_timing.queue_ms||0} ms）`;
    }
    if(type==='brain.subtitle_unavailable'){
      const msg=message('user:'+event.turn_id,'user','（现场声音未生成可靠字幕）',false,event.speech_started_ms);
      msg.ambient=true;msg.recovered=true;return;
    }
    if ((type==='brain.speech_discarded'||(type==='brain.error'&&event.source==='live_asr'))&&event.turn_id){
      const key='user:'+event.turn_id, pending=messages.get(key);
      if(pending?.pending){
        if(type==='brain.error'&&!/no usable speech|no-speech|segment too short/i.test(event.message||'')){
          message(key,'user','字幕识别失败，请重试',false,event.speech_started_ms);
        }else{pending.node.remove();messages.delete(key);}
      }
    }
    if(type==='brain.bound')message('user:'+event.transcript_id,'user',event.text);
    if(type==='brain.task_detected'){
      const value=task(event.call_id);value.name=event.name||event.tool;value.tool=event.tool;
      if(Number.isFinite(event.console_time_ms))value.createdAt=event.console_time_ms;
      setPhase(value,event.message||'已收到，等待完整指令');
      $('brainDialogueStatus').textContent='已收到：'+value.name;
    }
    if(type==='brain.task_ignored'){
      const key='call:'+event.call_id,value=tasks.get(key);
      if(value&&!value.id){value.node.remove();tasks.delete(key);drawTasks();}
      $('brainDialogueStatus').textContent=event.message||'已连接，可以直接说话';
    }
    if(type==='brain.task_topic_uncertain'){
      const value=task(event.call_id);value.name=event.name||'技术调研报告（主题待确认）';
      value.progress.textContent=event.message||'请先确认准确术语';drawTasks();
    }
    if(type==='brain.turn_waiting')setPhase(task(event.call_id),'已收到，正在确认语音指令');
    if(type==='brain.planning'){
      const value=task(event.call_id);value.planStartedAt=mono();
      if(event.objective)value.objective.textContent=compact(event.objective,110);
      setPhase(value,'正在规划任务',false,'planning');
      $('brainDialogueStatus').textContent='语音已确认，正在规划任务';
    }
    if(type==='brain.coordinator_plan'&&event.call_id){
      const value=task(event.call_id,event.task_id);
      if(!value.done&&value.status==='planning'){value.progress.textContent='协调方案已生成 · '+(event.steps?.length||0)+' 项调度动作，等待校验';drawTasks();}
    }
    if(type==='brain.accepted'){
      const value=task(event.call_id);
      const ids=event.receipt?.task_ids||[], status=event.receipt?.status;
      const success=['accepted','created','queued','running','ok'].includes(status);
      if(ids.length&&success){
        for(const id of ids){
          taskCalls.set(id,event.call_id);
          const card=task(event.call_id,id);
          if(event.objective&&!card.objective.textContent)card.objective.textContent=compact(event.objective,110);
          if(!card.status||['pending','planning'].includes(card.status))setPhase(card,'任务已提交 Brain',false,'queued');
          if(Number.isFinite(event.coordinator_planning_ms)&&!card.done&&(!card.progress.textContent||card.progress.textContent.startsWith('协调方案已生成')))card.progress.textContent='规划完成 · '+(event.coordinator_planning_ms/1000).toFixed(1)+' 秒';
        }
      }else{
        if(Number.isFinite(event.coordinator_planning_ms)&&!success){value.planFailedMs=event.coordinator_planning_ms;setPhase(value,'规划未完成',true,status);value.progress.textContent='未启动 Worker，请重新明确任务要求。';}
        else setPhase(value,'任务响应：'+(labels[status]||status||'已受理'),!success||value.tool==='task_resolve',status);
      }
    }
    if(type==='brain.task_state'){
      applyTaskState(event);
    }
    if(type==='brain.task_snapshot'){
      applyTaskState(event);
    }
    if(type==='brain.delivery_deferred'){
      const value=task(taskCalls.get(event.task_id),event.task_id);
      if(value.done){value.progress.textContent='结果已就绪，等待自然停顿后播报';drawTasks();}
      $('brainDialogueStatus').textContent='后台任务消息已就绪，当前对话结束后补报';
    }
    if(type==='brain.delivery_retry')$('brainDialogueStatus').textContent='结果回注未确认，正在重试；任务结果仍保留';
    if(type==='brain.speech_retry')$('brainDialogueStatus').textContent='模型正在重新接收刚才的语音';
    if(type==='brain.response_stalled')$('brainDialogueStatus').textContent='模型未响应 · 请重说或重新连接';
    if(type==='brain.task_notification'||type==='brain.task_result'){
      const value=taskForEvent(event);if(value)setPhase(value,labels[event.status]||event.status,true,event.status);
      if(value)notifyTask(event,value);
      if(value&&type==='brain.task_notification')value.progress.textContent='结果已回注模型';
    }
    if(type==='brain.task_interaction'){
      const value=taskForEvent(event);if(!value)return;
      if(value.done||(event.interaction_id&&value.interactionId!==event.interaction_id))return;
      value.presentedInteraction=event.interaction_id||null;
      setPhase(value,event.interaction?.kind==='permission'?'等待权限确认':'等待补充信息',false,
        event.interaction?.kind==='permission'?'waiting_permission':'waiting_user');
      const summary=event.speech_message||event.message||'任务需要确认';
      value.progress.textContent=compact(summary,120);
      const msg=message('interaction:'+(event.interaction_id||event.delivery_id),'system',summary,false,event.console_time_ms);
      if(event.interaction?.kind==='permission'&&event.message&&event.message!==summary&&!msg.permissionDetail){
        const details=document.createElement('details'),label=document.createElement('summary'),pre=document.createElement('pre');
        details.className='permission-detail';label.textContent='查看完整操作与权限说明';pre.textContent=event.message;
        details.append(label,pre);msg.node.append(details);msg.permissionDetail=details;
      }
      $('brainDialogueStatus').textContent='任务等待你的确认';
    }
    if(type==='brain.task_reply_candidate'){
      const value=tasks.get('task:'+event.task_id);
      if(!value||value.done||value.interactionId!==event.interaction_id||value.status!=='waiting_user')return;
      if(event.alternative&&value.candidateTurn&&value.candidateTurn!==event.turn_id)return;
      if(value.candidateTurn!==event.turn_id){value.candidateTurn=event.turn_id;value.alternative=null;}
      if(!value.replyDirty&&!value.controlPending)value.replyInput.value=event.text||'';
      if(event.alternative){value.alternative=event.alternative;value.alternativeButton.textContent='采用备选：'+compact(event.alternative,48);}
      drawTasks();
    }
    if(type==='brain.execution_progress'&&event.task_id){
      const value=taskForEvent(event);
      if(value&&!value.done&&!['waiting_permission','waiting_user'].includes(value.status)&&!value.controlPending)value.progress.textContent=compact(event.message||'',120);
    }
    if(type==='brain.control_result'){
      const id=event.task_id||event.receipt?.task_ids?.[0],value=id?tasks.get('task:'+id):null;
      if(value&&value.controlPending?.action===event.action&&value.controlPending?.interactionId===(event.interaction_id||null))value.controlPending=null;
      const current=event.current_state?applyTaskState(event.current_state):value;
      const ok=event.receipt?.status==='ok';
      const prompt=ok?(event.action==='allow_once'?'已允许本次操作，任务继续执行':event.action==='deny'?'已拒绝本次操作，等待任务处理':event.action==='reply'?'补充信息已提交，原任务继续执行':'操作已受理'):
        ['permission_not_pending','no_pending_interaction'].includes(event.receipt?.reason)?'此确认请求已处理或失效，已同步任务状态':
        event.receipt?.status==='ambiguous'?'请明确任务名称':'操作未受理，请检查当前任务状态';
      if(current&&!current.done&&!['waiting_permission','waiting_user'].includes(current.status))current.progress.textContent=prompt;
      $('brainDialogueStatus').textContent=prompt;drawTasks();
    }
    if(type==='brain.warming')$('brainBackendStatus').textContent='Brain 正在预热';
    if(type==='brain.warmed')$('brainBackendStatus').textContent='Brain 已就绪';
    if(type==='brain.warmup_failed')$('brainBackendStatus').textContent='Brain 预热失败，任务时将重试';
    if(type==='brain.error'){
      if(event.call_id)setPhase(task(event.call_id),'任务失败或未受理',true);
      if(event.source==='live_asr'||/no usable speech|no-speech|segment too short/i.test(event.message||'')){
        if(!event.turn_id||latestSpeech===event.turn_id)$('brainDialogueStatus').textContent='已连接，可以直接说话';return;
      }
      message('error:'+(event.event_id||Date.now()),'system',event.message,false,event.console_time_ms);$('brainDialogueStatus').textContent='需要处理：'+event.message;
    }
    if(type==='session.updated')$('brainDialogueStatus').textContent='已连接，可以直接说话';
    if(type==='brain.speech_discarded'&&latestSpeech===event.turn_id)$('brainDialogueStatus').textContent='已连接，可以直接说话';
    if(type==='brain.closed'){
      for(const [key,msg] of messages){
        if(msg.pending){msg.node.remove();messages.delete(key);}
      }
      hideNotice();clearInterval(timer);$('brainDialogueStatus').textContent='会话已结束';
      for(const value of tasks.values())if(!value.done)setPhase(value,'连接结束，请检查任务账本',true);
    }
  },export(){
    return [...messages.values()].filter(msg=>msg.text.trim()&&!msg.pending)
      .sort((a,b)=>a.timestamp-b.timestamp).map(({role,text,time,ambient})=>({role,text,time,...(ambient?{ambient:true}:{})}));
  }};
})(globalThis);
