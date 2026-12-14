const path=require('path'),fs=require('fs'),crypto=require('crypto');
const {createImageOrderStore}=require('./image-order-store');
const {createImageOrderWorker,verifyCandidate,AUTO_VERIFY_MIN_SCORE}=require('./image-order-worker');
const {createOcrClient}=require('./image-ocr-client');
const {createImageOrderIntake}=require('./image-order-intake');
const {isAgentAutoTriggerEnabled}=require('./agent-auto-trigger');

function createImageOrderService({db,queryOrder,env=process.env,ocr,resume,verifyFile,queryTimeoutMs=60000}={}){
 const root=path.resolve(__dirname,'..');
 if(env===process.env)require('./image-order-config').loadImageOrderEnv(path.join(root,'.env'),env);
 const flag=value=>['true','1','yes','on'].includes(String(value||'').toLowerCase());
 const integer=(name,fallback,min,max)=>{
  const n=env[name]===undefined?fallback:Number(env[name]);
  if(!Number.isInteger(n)||n<min||n>max)throw Error('invalid_ocr_config_'+name.toLowerCase());return n;
 };
 const active=()=>flag(env.IMAGE_ORDER_OCR_ENABLED);
 const minScore=Number(env.IMAGE_ORDER_OCR_MIN_SCORE||.98);
 if(!Number.isFinite(minScore)||minScore<.8||minScore>1)throw Error('invalid_ocr_confidence');
 const maxBytes=integer('IMAGE_ORDER_OCR_MAX_BYTES',12*1024*1024,1024,25*1024*1024);
 const maxPixels=integer('IMAGE_ORDER_OCR_MAX_PIXELS',16000000,1000,40000000);
 const timeoutMs=integer('IMAGE_ORDER_OCR_TIMEOUT_MS',90000,1000,180000);
 const leaseMs=timeoutMs+180000;
 const roots=env.IMAGE_ORDER_OCR_ROOTS?JSON.parse(env.IMAGE_ORDER_OCR_ROOTS):[path.join(root,'data/attachments'),path.join(root,'data/local-storage/attachments')];
 if(!Array.isArray(roots)||roots.some(r=>typeof r!=='string'||!r))throw Error('invalid_ocr_roots');
 const store=createImageOrderStore(db,{leaseMs,maxAttempts:integer('IMAGE_ORDER_OCR_MAX_ATTEMPTS',3,1,5)});
 const client=ocr||createOcrClient({python:env.IMAGE_ORDER_OCR_PYTHON||path.join(root,process.platform==='win32'?'tmp/ocr-runtime/env/Scripts/python.exe':'tmp/ocr-runtime/env/bin/python'),
  script:path.join(root,'tools/mail_image_ocr_worker.py'),modelDir:env.IMAGE_ORDER_OCR_MODEL_DIR||path.join(root,'tmp/ocr-runtime/models'),roots,timeoutMs,maxBytes,maxPixels});
 const dispatch=resume||async function(event){
  const response=await fetch((env.AGENT_URL||'http://127.0.0.1:8000')+'/run',{
   method:'POST',headers:{'Content-Type':'application/json'},signal:AbortSignal.timeout(180000),
   body:JSON.stringify({conversation_id:event.conversation_id,image_order_event:event})});
  if(!response.ok)throw Error('agent_resume_failed');
  const result=await response.json();
  if(result.error==='image_order_event_stale')return;
  if(result.ok===false||result.error==='image_order_resume_in_progress')throw Error('agent_resume_failed');
 };
 const worker=createImageOrderWorker({store,ocr:client,queryOrder,resume:dispatch,
  active,enabled:()=>active()&&isAgentAutoTriggerEnabled(env),calibrated:flag(env.IMAGE_ORDER_OCR_CALIBRATED),minScore,
  verifyFile:verifyFile||((task)=>{
   if(fs.statSync(task.storage_path).size>maxBytes)throw Error('image_too_large');
   return crypto.createHash('sha256').update(fs.readFileSync(task.storage_path)).digest('hex')===task.content_hash;
  })});
 return {store,worker,intake:createImageOrderIntake({store,enabled:active}),status:cid=>store.status(cid),
  runtimeStatus:()=>({enabled:active(),calibrated:flag(env.IMAGE_ORDER_OCR_CALIBRATED),min_score:minScore,auto_verify_min_score:AUTO_VERIFY_MIN_SCORE,agent_auto_trigger:isAgentAutoTriggerEnabled(env)}),
  start:()=>worker.start(),stop:()=>worker.stop(),
  async resolve(cid,input){
   const b=store.status(cid).find(b=>b.message_id===input.message_id);
   if(!b)throw Error('not_found');
   if(b.version!==input.version)throw Error('version_changed');
   const target=input.context_message_id||(input.action==='ignore'?b.context_message_id:b.message_id);
   const contextRevision=input.context_revision??b.context_revision;
   if(target!==b.context_message_id||contextRevision!==b.context_revision)throw Error('review_context_changed');
   if(!['confirm','correct','ignore'].includes(input.action))throw Error('invalid_action');
   if(typeof input.actor!=='string'||!input.actor.trim()||input.actor.length>100)throw Error('actor_required');
   let candidate;
   if(input.action!=='ignore'){
    const original=b.tasks.flatMap(t=>t.result?.candidates||[]).find(c=>c.order_id===input.order_id);
    if(input.action==='confirm'&&!original)throw Error('candidate_not_found');
    const customer=db.prepare('SELECT email FROM conversations WHERE conversation_id=?').get(cid)?.email;
    let deadline;
    try{
     candidate=await Promise.race([
      verifyCandidate({...original,order_id:input.order_id,needs_review:false},customer,queryOrder,{manual:true}),
      new Promise((_,reject)=>{deadline=setTimeout(()=>reject(Error('order_query_timeout')),queryTimeoutMs);})
     ]);
    }finally{clearTimeout(deadline);}
    if(candidate.verification_status!=='verified')throw Error('order_not_verified');
   }
   const resolved=store.resolve({messageId:input.message_id,version:input.version,actor:input.actor,action:input.action,candidate,
    contextMessageId:target,contextRevision});
   return {...resolved,agent_auto_trigger:isAgentAutoTriggerEnabled(env)};
  }};
}
module.exports={createImageOrderService};
