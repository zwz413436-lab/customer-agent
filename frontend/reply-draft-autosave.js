(function(root){
  const prefix='sunvie:reply-editor:';
  const timers=new Map(),inflight=new Map();
  const key=context=>prefix+context.path;
  const current=context=>typeof replyDraftContext!=='undefined'&&replyDraftContext===context;
  const mode=()=>state.replyTab==='template'?'template':'ai';
  function status(context,text){if(!current(context))return;const node=document.getElementById('replyDraftAutosaveStatus');if(node)node.textContent=text;}
  function read(context){try{const saved=JSON.parse(localStorage.getItem(key(context))||'null');
    return saved&&['en','zh','synced'].includes(saved.direction)&&['ai','template'].includes(saved.mode)&&
      ['en','zh','subject'].every(field=>typeof saved[field]==='string')?saved:null;}catch{return null;}}
  function remember(context,snapshot){try{localStorage.setItem(key(context),JSON.stringify(snapshot));localStorage.setItem(key(context)+':mode',snapshot.mode);return true;}
    catch{status(context,'本地暂存失败，请勿关闭页面，等待草稿保存完成。');return false;}}
  function remove(context){try{localStorage.removeItem(key(context));}catch{}}
  function schedule(context){
    clearTimeout(timers.get(context.path));
    const timer=setTimeout(()=>{if(timers.get(context.path)===timer)timers.delete(context.path);void flush(context);},250);
    timers.set(context.path,timer);
  }
  function edited(direction='en',user=true){
    const context=typeof replyDraftContext==='undefined'?null:replyDraftContext;
    if(!context||context.applyingDraft)return;
    const selected=mode(),template=selected==='template';
    const en=document.getElementById(template?'replyTextTemplate':'replyText');
    const zh=document.getElementById(template?'replyTemplateTranslationText':'replyTranslationText');
    if(user)context.manualEdited=true;
    if(!context.manualEdited)return;
    if(direction!=='synced'&&!(direction==='zh'?zh:en).value.trim()){
      (direction==='zh'?en:zh).value='';direction='synced';updateAgentSendButton();
    }
    const snapshot={id:Date.now()+':'+Math.random(),version:context.version,mode:selected,direction,
      en:en.value,zh:zh.value,subject:document.getElementById(template?'templateSubject':'replySubject').value,
      suggestion_id:template?null:state.agentSuggestionId||null};
    const remembered=remember(context,snapshot);
    context.pendingEditorSnapshot=snapshot;
    if(remembered)status(context,context.autosaveConflict?'草稿版本冲突，编辑已暂存，请重新打开核对后保存。':
      direction==='synced'?'正在自动保存…':'编辑已暂存，等待中英文同步…');
    if(direction==='synced')schedule(context);
  }
  function synced(selected='ai'){if(selected===mode())edited('synced',false);}
  function ack(context,input){
    const snapshot=read(context)||context.pendingEditorSnapshot;
    if(!snapshot)return;
    if(snapshot.direction==='synced'&&snapshot.en===input.body_en&&snapshot.zh===input.body_zh&&snapshot.subject===input.subject){
      remove(context);context.pendingEditorSnapshot=null;context.autosaveConflict=false;status(context,'已自动保存');
    }else{snapshot.version=context.version;remember(context,snapshot);context.pendingEditorSnapshot=snapshot;}
  }
  async function flush(context=typeof replyDraftContext==='undefined'?null:replyDraftContext){
    if(!context)return true;
    if(context.sendPending)return false;
    if(inflight.has(context.path)){await inflight.get(context.path);if(!current(context))return true;}
    const snapshot=read(context)||context.pendingEditorSnapshot;
    if(!snapshot)return true;
    if(!current(context)||snapshot.mode!==mode())return false;
    if(snapshot.direction!=='synced'||root.ReviewTranslationSync?.isBlocking())return false;
    if(context.autosaveConflict){status(context,'草稿版本冲突，编辑已暂存，请核对后手动保存。');return false;}
    if(context.restoreFailed)return false;
    if(context.busy){schedule(context);return false;}
    const work=(async()=>{
      status(context,'正在自动保存…');
      const saved=await saveReplyDraft({automatic:true});
      if(!saved)status(context,context.autosaveConflict?'草稿版本冲突，编辑已暂存，请核对后手动保存。':'自动保存失败，编辑已暂存，请重试保存。');
      else if(read(context)&&current(context))schedule(context);
      return saved;
    })();
    inflight.set(context.path,work);
    try{return await work;}finally{if(inflight.get(context.path)===work)inflight.delete(context.path);}
  }
  function recover(context,draft){
    const snapshot=read(context);
    let selected='ai';try{selected=localStorage.getItem(key(context)+':mode')||'ai';}catch{}
    if(!snapshot){if(draft)status(context,'已恢复已保存草稿');return draft?{...draft,editor_mode:selected}:draft;}
    context.manualEdited=true;context.pendingEditorSnapshot=snapshot;
    if(draft&&draft.version!==snapshot.version&&
        (draft.body_en!==snapshot.en||draft.body_zh!==snapshot.zh||draft.subject!==snapshot.subject)){
      context.autosaveConflict=true;
      status(context,'本机暂存与服务器草稿不同，已保留本机编辑，请核对后手动保存。');
    }
    return {...(draft||{version:0,attachments:[]}),body_en:snapshot.en,body_zh:snapshot.zh,
      subject:snapshot.subject,suggestion_id:snapshot.suggestion_id,editor_mode:snapshot.mode,
      local_direction:snapshot.direction};
  }
  function restored(context,draft){
    if(!current(context)||!draft?.local_direction)return;
    const template=draft.editor_mode==='template';
    if(draft.local_direction==='zh'){
      const applying=context.applyingDraft;context.applyingDraft=true;
      if(template)resetTemplateTranslation();else resetReviewTranslation();
      document.getElementById(template?'replyTextTemplate':'replyText').value='';
      document.getElementById(template?'replyTemplateTranslationText':'replyTranslationText').value=draft.body_zh;
      context.applyingDraft=applying;
      root.ReviewTranslationSync?.input();
    }else if(draft.local_direction==='synced'){
      document.getElementById(template?'replyTemplateTranslationText':'replyTranslationText').value=draft.body_zh;
      schedule(context);
    }
    if(context.autosaveConflict)status(context,'本机暂存与服务器草稿不同，请核对后手动保存。');
  }
  function clear(context){
    if(!context)return;clearTimeout(timers.get(context.path));
    const pending=read(context)||context.pendingEditorSnapshot;
    if(pending){pending.version=0;remember(context,pending);context.pendingEditorSnapshot=pending;
      if(pending.direction==='synced'&&current(context))schedule(context);
      return;
    }
    remove(context);context.manualEdited=false;context.pendingEditorSnapshot=null;
  }
  function resumeMode(){
    const context=typeof replyDraftContext==='undefined'?null:replyDraftContext;
    if(!context||context.applyingDraft)return;
    const snapshot=read(context);if(!snapshot||snapshot.mode!==mode())return;
    const template=snapshot.mode==='template';
    root.ReviewTranslationSync?.invalidate();state.reviewDraftRevision++;
    context.applyingDraft=true;
    if(template)resetTemplateTranslation();else resetReviewTranslation();
    document.getElementById(template?'replyTextTemplate':'replyText').value=snapshot.en;
    context.applyingDraft=false;
    if(snapshot.direction==='en')scheduleReviewTranslation(snapshot.mode);
    else restored(context,{editor_mode:snapshot.mode,local_direction:snapshot.direction,body_zh:snapshot.zh});
  }
  async function settle(context){if(context&&inflight.has(context.path))await inflight.get(context.path);}
  async function prepareSend(){
    const context=typeof replyDraftContext==='undefined'?null:replyDraftContext;
    if(root.ReviewTranslationSync?.isBlocking())return false;
    if(!context)return true;
    context.sendPending=true;clearTimeout(timers.get(context.path));
    await settle(context);
    const pending=read(context)||context.pendingEditorSnapshot;
    if(!current(context)||context.busy||context.restoreFailed||context.autosaveConflict||
        pending?.mode===mode()&&pending.direction==='zh')return false;
    const template=mode()==='template';
    const value=id=>document.getElementById(id).value.trim();
    context.sendSnapshot={mode:mode(),en:value(template?'replyTextTemplate':'replyText'),subject:value(template?'templateSubject':'replySubject')};
    // Persist the reviewed English now. Its optional Chinese reference need not be ready.
    if(pending?.mode===mode()&&!await saveReplyDraft({automatic:true}))return false;
    return current(context)&&!root.ReviewTranslationSync?.isBlocking()&&
      value(template?'replyTextTemplate':'replyText')===context.sendSnapshot.en&&
      value(template?'templateSubject':'replySubject')===context.sendSnapshot.subject;
  }
  function finishSend(context,success=false){
    if(!context?.sendPending)return true;
    const sent=context.sendSnapshot,pending=read(context)||context.pendingEditorSnapshot;
    context.sendPending=false;context.sendSnapshot=null;
    if(success&&sent){
      const currentEdits=pending&&pending.mode===sent.mode&&
        (pending.direction==='zh'||pending.en.trim()!==sent.en||pending.subject.trim()!==sent.subject);
      if(!pending||pending.mode===sent.mode&&!currentEdits){
        remove(context);context.pendingEditorSnapshot=null;context.manualEdited=false;status(context,'邮件已发送');
      }else if(pending.direction==='synced'&&current(context)&&pending.mode===mode())schedule(context);
      return !currentEdits;
    }
    if(pending?.direction==='synced'&&current(context))schedule(context);
    return true;
  }
  root.ReplyDraftAutosave={edited,synced,ack,flush,recover,restored,clear,resumeMode,settle,prepareSend,finishSend};
  document.addEventListener('input',event=>{
    if(!['replySubject','templateSubject'].includes(event.target.id))return;
    const snapshot=typeof replyDraftContext==='undefined'||!replyDraftContext?null:read(replyDraftContext);
    edited(snapshot?.direction||'synced');
  });
})(window);
