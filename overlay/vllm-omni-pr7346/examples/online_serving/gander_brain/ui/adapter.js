/* Optimized native console presentation over the existing vLLM audio/Brain protocol. */
(function(root){
  'use strict';
  const $=id=>document.getElementById(id), key='gander-vllm-console-history-v1';
  const interruptReply=$('interruptReplyBtn');
  let socket,started=0,samples=0,chunks=0,turns=0,relativePath='',saved='';
  let languageChosen=false, replyId=null, speechId=null, gateHoldSamples=0;
  let filesBusy=0,filesVersion=0,filesSignature='',refreshTimer,uploadEnabled=false,uploading=false,uploadDestination='';
  let archiveKey=Date.now()+'-'+Math.random();
  let history=[];try{history=JSON.parse(localStorage.getItem(key)||'[]');if(!Array.isArray(history))history=[];}catch{}
  function showBackend(info){
    const mode=info.mode||info.brain_mode;
    if(!mode)return;
    const label=$('brainModeLabel');
    const cli=info.backend_cli==='opencode'?'OpenCode':info.backend_cli==='codex'?'Codex':'';
    const model=info.backend_model||'';
    const displayMode=mode==='coordinator'?'Coordinator':mode==='lean'?'Lean':'Conversation';
    const identity=[displayMode,cli,model].filter(Boolean).join(' · ');
    label.textContent=identity;
    label.title=identity+(info.coordinator_model&&info.coordinator_model!==model?' · Planner: '+info.coordinator_model:'');
  }
  function logError(error){$('status').textContent=error.message;root.BrainUI?.receive({type:'brain.error',source:'console_ui',message:error.message});}
  function archive(){
    const messages=root.BrainChat.export();if(!messages.length)return;
    const fingerprint=JSON.stringify(messages);if(fingerprint===saved)return;saved=fingerprint;
    const record={id:archiveKey,time:new Date().toISOString(),messages};
    const index=history.findIndex(item=>item.id===archiveKey);if(index>=0)history[index]=record;else history.unshift(record);
    history=history.slice(0,30);
    try{localStorage.setItem(key,JSON.stringify(history));}catch{ $('status').textContent='History storage unavailable'; }
    $('historyCount').textContent=history.length;
  }
  function clearView(){archive();archiveKey=Date.now()+'-'+Math.random();saved='';root.BrainChat.clearConversation();}
  function send(event){if(socket?.readyState!==WebSocket.OPEN)throw new Error('Start a session first');socket.send(JSON.stringify(event));}
  async function json(url,options){const response=await fetch(url,options),value=await response.json();if(!response.ok)throw new Error(value.detail||'Request failed');return value;}
  async function files(path=relativePath){
    const version=++filesVersion;filesBusy++;
    try{await loadFiles(path,version);}finally{filesBusy--;}
  }
  function refreshFilesSoon(){
    if(refreshTimer)return;
    refreshTimer=setTimeout(()=>{refreshTimer=null;if(filesBusy){refreshFilesSoon();return;}
      files().catch(()=>{});},500);
  }
  async function loadFiles(path,version){
    const value=await json('/brain/workspace?'+new URLSearchParams({path}),{cache:'no-store'});
    if(version!==filesVersion)return;
    const signature=JSON.stringify(value);
    if(signature===filesSignature)return;
    filesSignature=signature;relativePath=value.path;
    const scroll=$('workspaceFiles').scrollTop;
    $('workspacePath').textContent='/'+relativePath;$('workspacePath').title=value.workspace+(relativePath?'/'+relativePath:'');$('workspaceFiles').textContent='';
    $('refreshFilesBtn').disabled=false;uploadEnabled=Boolean(value.upload_enabled);syncUpload();
    function row(name,type,target){
      const line=document.createElement('div');line.className='workspace-entry';
      const button=document.createElement('button');button.className='entry-name';button.textContent=(type==='directory'?'▸ ':'')+name;
      button.title=name;button.disabled=!['directory','file'].includes(type);button.onclick=()=>{(type==='directory'?files(target):preview(target,name)).catch(logError);};line.append(button);
      if(type==='file'){const download=document.createElement('a');download.textContent='↓';download.title='Download';download.href='/brain/workspace/file?'+new URLSearchParams({path:target});download.download=name;line.append(download);}
      $('workspaceFiles').append(line);
    }
    if(relativePath)row('..','directory',relativePath.split('/').slice(0,-1).join('/'));
    for(const entry of value.entries)row(entry.name,entry.type,[relativePath,entry.name].filter(Boolean).join('/'));
    if(!value.entries.length&&!relativePath)$('workspaceFiles').textContent='Empty directory';
    $('workspaceFiles').scrollTop=scroll;
  }
  async function preview(path,name){
    const response=await fetch('/brain/workspace/file?'+new URLSearchParams({path}));if(!response.ok)throw new Error('Preview failed');
    const size=Number(response.headers.get('content-length')||0);
    const dialog=document.createElement('dialog');dialog.className='preview-dialog';
    const title=document.createElement('h3'),close=document.createElement('button');title.textContent=name;close.textContent='Close';
    let url;close.onclick=()=>dialog.close();dialog.addEventListener('close',()=>{if(url)URL.revokeObjectURL(url);dialog.remove();});dialog.append(title,close);
    if(size>1024*1024){const note=document.createElement('p');note.textContent='File is larger than 1 MiB. Use Download.';dialog.append(note);if(response.body)await response.body.cancel();}
    else if(/\.(png|jpe?g|webp|gif)$/i.test(name)){url=URL.createObjectURL(await response.blob());const img=document.createElement('img');img.src=url;img.alt=name;dialog.append(img);}
    else{
      // Browser upload supports binary attachments too; don't display their
      // bytes as corrupted text. The original attachment remains downloadable.
      const bytes=await response.arrayBuffer();
      let text;
      try{text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}catch{}
      if(text===undefined||text.includes('\0')||/\.(pdf|docx?|xlsx?|pptx?|zip|gz|rar|7z|mp[34]|wav|bin)$/i.test(name)){
        const note=document.createElement('p');note.textContent='此附件不支持文本预览，请下载后查看。';
        const download=document.createElement('a');download.textContent='Download';download.href='/brain/workspace/file?'+new URLSearchParams({path});download.download=name;dialog.append(note,download);
      }else{const pre=document.createElement('pre');pre.textContent=text;dialog.append(pre);}
    }
    document.body.append(dialog);dialog.showModal();
  }
  function showSessionControls(active){$('startBtn').hidden=active;$('stopBtn').hidden=!active;if(interruptReply)interruptReply.hidden=!active;}
  $('startBtn').onclick=()=>{if(!socket||socket.readyState===WebSocket.CLOSED){$('startBtn').disabled=true;$('callButton').click();}};
  $('stopBtn').onclick=()=>{if(socket&&socket.readyState!==WebSocket.CLOSED&&!$('callButton').disabled)$('callButton').click();};
  $('clearBtn').onclick=clearView;$('resetBtn').onclick=clearView;
  $('languageSelect').value='';$('languageSelect').onchange=()=>{languageChosen=true;if(socket?.readyState!==WebSocket.OPEN)return;try{send({type:'brain.asr_language',language:$('languageSelect').value});}catch(error){logError(error);}};
  $('gateSlider').oninput=()=>{$('gateValue').textContent=$('gateSlider').value+' dB';};
  $('refreshFilesBtn').onclick=()=>files().catch(logError);
  function syncUpload(){
    $('uploadFilesBtn').disabled=!uploadEnabled;
    $('chooseFilesBtn').disabled=!uploadEnabled||uploading;
    $('uploadFilesBtn').title=uploadEnabled?'上传到当前工作区目录，不覆盖已有文件':'上传未启用';
    $('workspaceDropZone').dataset.disabled=String(!uploadEnabled||uploading);
  }
  async function uploadFiles(selection){
    const selected=Array.from(selection||[]);
    if(!uploadEnabled||uploading||!selected.length)return;
    // All selected files belong to the directory visible at selection time.
    const destination=uploadDestination,limit=20*1024*1024,status=$('uploadStatus');
    const failures=[];let completed=0;
    uploading=true;syncUpload();status.dataset.state='working';
    try{
      for(const [index,file] of selected.entries()){
        status.textContent='上传 '+(index+1)+'/'+selected.length+'：'+file.name;
        if(file.size>limit){failures.push(file.name+'：超过 20 MiB');continue;}
        try{
          await json('/brain/workspace/upload?'+new URLSearchParams({path:destination,name:file.name}),{method:'POST',body:file});
          completed++;
        }catch(error){failures.push(file.name+'：'+error.message);}
      }
      // Refresh whichever directory the user is currently viewing, even on partial failure.
      try{await files();}catch(error){failures.push('刷新文件列表失败：'+error.message);}
      status.dataset.state=failures.length?'error':'success';
      status.textContent='已上传 '+completed+'/'+selected.length+' 个附件'+(destination?'至 /'+destination:'')+'。'+
        (failures.length?'\n'+failures.join('\n'):' 可在语音中直接指定附件名称。');
    }finally{uploading=false;syncUpload();$('uploadFilesInput').value='';}
  }
  $('uploadFilesBtn').onclick=()=>{
    if(!uploadEnabled)return;
    if(!uploading){uploadDestination=relativePath;$('uploadStatus').textContent='';$('uploadStatus').dataset.state='';}
    $('uploadDestination').textContent='Workspace /'+uploadDestination;
    $('uploadDialog').showModal();
  };
  $('chooseFilesBtn').onclick=()=>$('uploadFilesInput').click();
  $('closeUploadBtn').onclick=()=>$('uploadDialog').close();
  $('openSettingsBtn').onclick=()=>$('settingsDialog').showModal();
  $('closeSettingsBtn').onclick=()=>$('settingsDialog').close();
  $('uploadFilesInput').onchange=()=>uploadFiles($('uploadFilesInput').files);
  const drop=$('workspaceDropZone');
  drop.addEventListener('dragover',event=>{event.preventDefault();if(uploadEnabled&&!uploading)drop.dataset.drag='true';});
  drop.addEventListener('dragleave',()=>{drop.dataset.drag='false';});
  drop.addEventListener('drop',event=>{event.preventDefault();drop.dataset.drag='false';return uploadFiles(event.dataTransfer?.files);});
  $('historyBtn').disabled=false;$('historyCount').textContent=history.length;
  $('historyBtn').onclick=()=>{
    archive();$('historyList').textContent='';
    if(!history.length)$('historyList').textContent='No archived conversations yet.';
    for(const session of history){const item=document.createElement('details');item.className='history-session';const title=document.createElement('summary');title.textContent=new Date(session.time).toLocaleString();item.append(title);
      const body=document.createElement('div');body.className='history-messages';for(const message of session.messages){const p=document.createElement('p');p.textContent=(message.role==='user'?(message.ambient?'现场语音':'你'):message.role==='assistant'?'Gander':'系统')+'：'+message.text;body.append(p);}item.append(body);$('historyList').append(item);}
    $('historyDialog').showModal();
  };
  $('closeHistoryBtn').onclick=()=>$('historyDialog').close();
  $('clearHistoryBtn').onclick=()=>{history=[];localStorage.removeItem(key);$('historyList').textContent='';$('historyCount').textContent='0';};
  for(const element of document.querySelectorAll('[data-help]'))element.title=element.dataset.help;
  new MutationObserver(()=>{const detail=$('brainDialogueStatus').textContent;$('status').title=detail;$('status').textContent=detail.split(' · ')[0];}).observe($('brainDialogueStatus'),{childList:true,characterData:true,subtree:true});
  new MutationObserver(()=>{
    const busy=$('callButton').disabled,active=$('callButton').textContent==='End session';
    $('startBtn').disabled=busy||active;$('stopBtn').disabled=busy||!active;$('resetBtn').disabled=!active;showSessionControls(active);
    if(!busy&&!active&&$('legacy-connectionState').classList.contains('status-error')){
      $('status').textContent=$('legacy-runtimeDetail').textContent;$('connectionState').dataset.state='error';
    }
  }).observe($('callButton'),{attributes:true,childList:true,characterData:true,subtree:true});
  setInterval(()=>{if(started){const seconds=Math.floor((Date.now()-started)/1000);$('sessionTimer').textContent=String(Math.floor(seconds/60)).padStart(2,'0')+':'+String(seconds%60).padStart(2,'0');}
    },1000);
  // Also detect shell writes, changes made by other sessions, and external updates.
  setInterval(()=>{if(!document.hidden&&!filesBusy)refreshFilesSoon();},5000);
  root.GanderConsole={attach(current){
    archive();archiveKey=Date.now()+'-'+Math.random();saved='';socket=current;started=Date.now();samples=chunks=turns=0;replyId=speechId=null;gateHoldSamples=0;
    $('modelLagState').textContent='Not provided';$('contextState').textContent='Not provided';
    const original=current.send.bind(current);
    current.send=function(raw){
      let event;try{event=JSON.parse(raw);}catch{return original(raw);}
      if(event.type==='input_audio_buffer.append'&&event.audio){
        const binary=atob(event.audio),data=new Uint8Array(binary.length);for(let i=0;i<data.length;i++)data[i]=binary.charCodeAt(i);
        const view=new DataView(data.buffer);let sum=0;for(let i=0;i+1<data.length;i+=2){const value=view.getInt16(i,true)/32768;sum+=value*value;}
        const rms=Math.sqrt(sum/Math.max(1,data.length/2)),db=20*Math.log10(Math.max(rms,.000001));samples+=data.length/2;
        $('inputLevel').textContent=db.toFixed(0)+' dB';$('meter').style.width=Math.min(100,(db+60)/60*100)+'%';$('micTimelineState').textContent=(samples/16000).toFixed(1)+' s';
        const canvas=$('waveform'),ctx=canvas.getContext('2d');ctx.clearRect(0,0,canvas.width,canvas.height);ctx.strokeStyle='#55c2a4';ctx.beginPath();
        for(let x=0;x<canvas.width;x++){const offset=Math.min(data.length-2,Math.floor(x/canvas.width*(data.length/2))*2),y=canvas.height/2-(data.length?view.getInt16(offset,true)/32768:0)*canvas.height/2;if(x===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);}ctx.stroke();
        if($('gateEnabled').checked){
          if(db>=Number($('gateSlider').value))gateHoldSamples=8000;
          else if(gateHoldSamples>0)gateHoldSamples=Math.max(0,gateHoldSamples-data.length/2);
          else{event.audio=btoa('\0'.repeat(data.length));raw=JSON.stringify(event);}
        }else gateHoldSamples=0;
      }
      return original(raw);
    };
    current.addEventListener('close',()=>{archive();started=0;$('startBtn').disabled=false;$('stopBtn').disabled=true;$('resetBtn').disabled=true;showSessionControls(false);if(interruptReply)interruptReply.disabled=true;$('connectionState').dataset.state='idle';$('transportValue').textContent='Closed';});
  },receive(event){
    if(['brain.task_snapshot','brain.task_result','brain.task_notification','brain.task_state','brain.execution_progress'].includes(event.type))refreshFilesSoon();
    if(event.type==='session.updated'){$('startBtn').disabled=true;$('stopBtn').disabled=false;$('resetBtn').disabled=false;showSessionControls(true);$('connectionState').dataset.state='active';$('transportValue').textContent='WebSocket';}
    const id=event.response_id||event.response?.id||event.responseId;
    if(event.type==='response.created'){
      replyId=id;if(interruptReply)interruptReply.disabled=false;
      $('modelState').textContent='Thinking';$('outputAudioState').textContent='Buffering';
    }
    if(event.type==='brain.reply_interrupted'||event.type==='output_audio_buffer.cleared'||(event.type==='response.done'&&event.response?.status==='cancelled')){
      if(!id||id===replyId){
        $('outputAudioState').textContent='Interrupted';
        $('modelState').textContent='Listening';
        if(interruptReply)interruptReply.disabled=true;
      }
    }
    if(event.type==='brain.live_enabled'){$('languageSelect').disabled=false;if(languageChosen)send({type:'brain.asr_language',language:$('languageSelect').value});}
    if(event.type==='brain.bound')$('languageSelect').disabled=true;
    if(event.type==='brain.speech_started'){speechId=event.turn_id;$('asrStatus').textContent='Listening';}
    if(event.type==='brain.turn_final'){$('asrTurnCount').textContent=++turns;if(!speechId||speechId===event.turn_id)$('asrStatus').textContent='Ready';}
    if(event.type==='brain.asr_started'&&(!speechId||speechId===event.turn_id))$('asrStatus').textContent='Transcribing';
    if(event.type==='brain.speech_discarded'&&speechId===event.turn_id)$('asrStatus').textContent='Ready';
    if(event.type==='response.output_audio.delta'){$('chunkCount').textContent=++chunks;if(!['Playing','Checking speech'].includes($('outputAudioState').textContent))$('outputAudioState').textContent='Buffering';}
    if(event.type==='playback-held'&&id===replyId)$('outputAudioState').textContent='Checking speech';
    if(event.type==='playback-resumed'&&id===replyId)$('outputAudioState').textContent='Playing';
    if(event.type==='playback-started'){$('modelState').textContent='Speaking';$('outputAudioState').textContent='Playing';}
    if(event.type==='playback-drained'){$('modelState').textContent='Listening';$('outputAudioState').textContent='Idle';if(interruptReply)interruptReply.disabled=true;}
    if(event.type==='response.done'&&id===replyId&&$('outputAudioState').textContent!=='Playing')$('modelState').textContent='Listening';
    
    if(event.type==='brain.ready'){
      showBackend(event);
      $('deploymentOS').textContent=event.deployment_os==='windows'?'Windows':event.deployment_os==='linux'?'Linux':'Auto';
      if(!languageChosen)$('languageSelect').value=event.asr_language||'';files().catch(logError);
    }
    if(event.type==='brain.error'&&event.source==='live_asr'&&(!event.turn_id||!speechId||speechId===event.turn_id)){
      $('asrStatus').textContent='未生成字幕';
      $('asrStatus').title=event.asr_details?.discarded_reason||event.message||'';
    }
    if(event.type==='brain.speech_discarded'&&event.confirmed&&(!speechId||speechId===event.turn_id)){
      $('asrStatus').textContent='未生成字幕';
      $('asrStatus').title=event.message||'';
    }
    if(event.type==='brain.subtitle_unavailable')$('asrStatus').title='补写未识别到可靠语音，未生成虚假字幕';
    if(event.type==='duplex.input.context.applied')$('contextState').textContent='Context applied';
  }};
  files().catch(logError);
  if(document.body?.hasAttribute('data-conversation-only')||document.body?.hasAttribute('data-brain-enabled')){
    $('languageSelect').disabled=true;
    json('/brain/config').then(config=>{
      $('asrStatus').textContent=config.voice_enabled?'Ready':'Off';
      showBackend(config);
      if(!languageChosen)$('languageSelect').value=config.asr_language||'';
    }).catch(logError);

  }
})(globalThis);
