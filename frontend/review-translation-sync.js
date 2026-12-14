(function(root){
  function createTranslationSync({read,write,translate,onState=()=>{},delay=650,setTimer=setTimeout,clearTimer=clearTimeout}){
    let epoch=0,timer=null,controller=null,phase='idle',paused=null;
    const emit=value=>{phase=value;onState(value);};
    function invalidate(){epoch++;paused=null;if(timer!==null)clearTimer(timer);timer=null;controller?.abort();controller=null;emit('idle');}
    const matches=snapshot=>{
      const now=read();
      return now.enabled&&now.context===snapshot.context&&now.source===snapshot.source&&
        now.target===snapshot.target&&now.revision===snapshot.revision;
    };
    async function run(snapshot,version){
      timer=null;
      if(version!==epoch)return;
      if(!matches(snapshot)){emit('idle');return;}
      controller=new AbortController();emit('running');
      try{
        const text=await translate(snapshot.source,{signal:controller.signal});
        if(version!==epoch||!matches(snapshot))return;
        if(typeof text!=='string'||!text.trim())throw Error('empty_translation');
        await write(text,()=>version===epoch&&matches(snapshot));
        if(version===epoch)emit('done');
      }catch(error){
        if(version===epoch&&matches(snapshot))emit('failed');
      }finally{
        if(version===epoch){controller=null;if(['waiting','running'].includes(phase))emit('idle');}
      }
    }
    function input(){
      invalidate();const snapshot=read();
      if(!snapshot.enabled||!snapshot.source.trim())return;
      emit('waiting');const version=epoch;timer=setTimer(()=>run(snapshot,version),delay);
    }
    return {invalidate,input,
      pause(){
        if(!['waiting','running','failed'].includes(phase))return;
        const snapshot=read();invalidate();paused=snapshot;
      },
      resume(){
        if(!paused||!read().enabled)return;
        const snapshot=paused;paused=null;
        if(matches(snapshot))input();
      },
      isBlocking:()=>['waiting','running','failed'].includes(phase)};
  }
  if(typeof module==='object'&&module.exports){module.exports={createTranslationSync};return;}
  const nodes=()=>{
    const template=state.replyTab==='template';
    return {mode:template?'template':'ai',source:document.getElementById(template?'replyTemplateTranslationText':'replyTranslationText'),
      target:document.getElementById(template?'replyTextTemplate':'replyText'),
      button:document.getElementById(template?'btnTranslateTemplate':'btnTranslateAI'),
      status:document.getElementById(template?'replyTemplateTranslationStatus':'reviewEnglishSyncStatus')||document.getElementById('reviewEnglishSyncStatus')};
  };
  const retry=document.getElementById('reviewEnglishSyncRetry');
  let composing=false;
  const sync=createTranslationSync({
    read:()=>({source:nodes().source.value,target:nodes().target.value,revision:state.reviewDraftRevision,
      enabled:['review','shopify'].includes(state.currentPage)&&Boolean(state.currentConvId&&state.agentTargetMessageId),
      context:JSON.stringify([state.currentPage,state.currentConvId,state.agentTargetMessageId,state.replyTab,
        state.currentPage==='shopify'?state.smSelectedId:null])}),
    translate:async(text,{signal})=>{
      const response=await fetch('/api/translate',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({text,source:'zh-CN',target:'en'}),signal});
      if(!response.ok)throw Error('translation_failed');return (await response.json()).translated;
    },
    write:async(text,isCurrent)=>{
      const {source,target,button,mode}=nodes();
      if(typeof saveReviewTranslationPair==='function')await saveReviewTranslationPair(text,source.value,mode);
      if(!isCurrent())return;
      target.value=text;state.reviewDraftRevision++;
      button.translationRequest=null;button.disabled=false;button.textContent='更新译文';
      updateAgentSendButton();
      root.ReplyDraftAutosave?.synced(mode);
    },
    onState:phase=>{
      const {status,target,button:forward}=nodes();
      status.textContent={idle:'',waiting:'等待同步英文…',running:'正在同步英文…',done:'英文稿已同步，请核对后发送',
        failed:'英文同步失败，原英文稿已保留，请重试或手动修改英文稿。'}[phase];
      status.dataset.state=phase;retry.hidden=phase!=='failed'||state.replyTab==='template';
      const templateRetry=document.getElementById('replyTemplateSyncRetry');
      if(templateRetry)templateRetry.hidden=phase!=='failed'||state.replyTab!=='template';
      if(['waiting','running','failed'].includes(phase))forward.disabled=true;
      else if(!forward.translationRequest)forward.disabled=!target.value.trim();
    },
  });
  root.ReviewTranslationSync=sync;
  function invalidateForward(){
    if(state.replyTab!=='template'){resetReviewTranslation(false);return;}
    const {button}=nodes();sync.invalidate();state.reviewDraftRevision++;
    clearTimeout(button.translationTimer);button.translationRequest=null;button.disabled=false;button.textContent='更新译文';
  }
  function edited(){if(composing)return;invalidateForward();sync.input();root.ReplyDraftAutosave?.edited('zh');}
  for(const id of ['replyTranslationText','replyTemplateTranslationText']){
    const source=document.getElementById(id);if(!source)continue;
    source.addEventListener('input',event=>{if(!event.isComposing)edited();else root.ReplyDraftAutosave?.edited('zh');});
    source.addEventListener('compositionstart',()=>{composing=true;invalidateForward();});
    source.addEventListener('compositionend',()=>{composing=false;edited();});
  }
  retry.addEventListener('click',edited);
  document.getElementById('replyTemplateSyncRetry')?.addEventListener('click',edited);
})(typeof window==='undefined'?globalThis:window);
