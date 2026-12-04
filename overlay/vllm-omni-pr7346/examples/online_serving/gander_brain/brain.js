/* Live session transport and concise operational events. */
(function(root){
  'use strict';
  const $=id=>document.getElementById(id),events=[];
  const interrupted = new Set();
  let socket,heartbeat,last='';
  const phases={running:'执行中',completed:'已完成',partial:'部分完成',failed:'执行失败',cancelled:'已取消',queued:'排队中',waiting_permission:'等待权限',waiting_user:'等待补充信息'};
  function log(event){
    let text='';
    switch(event.type){
      case 'session.created':text='会话 '+(event.session?.id||'已建立');break;
      case 'playback-held':text='检测到人声，短暂暂停等待模型判断';break;
      case 'playback-resumed':text='继续当前回复';break;
      case 'brain.reply_interrupted':case 'output_audio_buffer.cleared':text='已停止旧回复 '+(event.response_id||'');break;
      case 'response.done':
        text=(event.response?.status==='cancelled'?'回复已取消 ':'回复结束 ')+(event.response?.id||'');break;
      case 'brain.ready':text='Brain 已连接';break;
      case 'brain.live_enabled':text='实时语音任务已启用';break;
      case 'brain.warmed':text='Brain 预热完成';break;
      case 'brain.warmup_failed':text='Brain 预热未完成，提交任务时重试';break;
      case 'brain.task_ignored':text='未确认后台任务意图，继续对话';break;
      case 'brain.task_detected':text='收到任务：'+(event.name||'后台任务');break;
      case 'brain.planning':text='语音已确认，正在规划任务';break;
      case 'brain.coordinator_plan':text='协调方案已显示在对话中';break;
      case 'brain.accepted':text='任务已受理：'+(event.receipt?.status||'accepted');break;
      case 'brain.task_state':text='任务'+(phases[event.status]||event.status);break;
      case 'brain.delivery_deferred':text='结果已就绪，等待当前对话结束后补报';break;
      case 'brain.delivery_retry':text='正在重试任务结果播报';break;
      case 'brain.response_stalled':text=event.message;break;
      case 'brain.task_interaction':text=event.interaction?.kind==='permission'?'任务等待权限确认':'任务等待补充信息';break;
      case 'brain.control_result':text=event.receipt?.status==='ok'?(event.action==='allow_once'?'本次权限已允许':event.action==='deny'?'本次权限已拒绝':'任务操作已受理'):'操作未受理，任务状态已同步';break;
      case 'brain.applied':text='任务结果已送达模型';break;
      case 'brain.closed':text='会话已结束';break;
      case 'brain.error':case 'error':
        if(/no usable speech|no-speech|segment too short/i.test(event.message||''))return;
        text='异常：'+(event.message||'服务暂不可用');break;
      default:return;
    }
    const key=event.type+':'+(event.task_id||event.call_id||'')+':'+text;
    if(key===last)return;last=key;
    events.push(new Date().toLocaleTimeString()+' · '+text.replace(/\s+/g,' ').slice(0,160));
    if(events.length>100)events.shift();
    $('brainEvents').textContent=events.join('\n');
    $('brainEvents').scrollTop=$('brainEvents').scrollHeight;
  }
  root.BrainUI={control(event){
    if(socket?.readyState!==WebSocket.OPEN)return false;
    try{socket.send(JSON.stringify({type:'brain.control',...event}));return true;}catch{return false;}
  },attach(current){
    socket=current;clearInterval(heartbeat);events.length=0;last='';$('brainEvents').textContent='';
    interrupted.clear();
    root.GanderConsole?.attach(current);root.BrainChat.reset();
    current.addEventListener('close',()=>{clearInterval(heartbeat);root.BrainChat.receive({type:'brain.closed'});log({type:'brain.closed'});});
  },receive(event){
    const responseId=event.response_id||event.response?.id;
    if(responseId&&(event.type==='brain.reply_interrupted'||event.type==='output_audio_buffer.cleared'||
      (event.type==='response.done'&&event.response?.status==='cancelled')))interrupted.add(responseId);
    if(interrupted.has(responseId)&&/^response\./.test(event.type)
      && !(event.type==='response.done'&&event.response?.status==='cancelled'))return;
    root.BrainChat.receive(event);root.GanderConsole?.receive(event);log(event);
    if(event.type==='session.created'){
      clearInterval(heartbeat);heartbeat=setInterval(()=>{
        if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify({type:'session.heartbeat'}));
      },15000);
    }
  }};
  // The delivery console is audio-only; keep the shared realtime shell and
  // protocol intact without exposing or activating camera/screen capture.
  const nativeFactory = root.OmniRealtimeProfiles['gander-native'];
  const audioOnly = () => ({...nativeFactory(), camera:false, screenShare:false});
  root.OmniRealtimeProfiles['gander-native']=audioOnly;
  if (root.OMNI_REALTIME_CONFIG?.profile === 'gander-native') return;
  const native = audioOnly();
  root.OmniRealtimeProfiles['minicpm-native']=()=>({
    ...native, title:'Gander · Lean Agent', instructions:false,
    initialMessages(config){return [{type:'brain.live'},...native.initialMessages(config,'')];},
  });
})(globalThis);
