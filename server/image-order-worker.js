const fs=require('fs'),crypto=require('crypto');
const {extractCandidates}=require('./image-order-candidates');
const {extractOrderIds}=require('./order-id');
const {normalizeOrderItems}=require('./order-item-sync');
const {shippingAddress}=require('./order-addresses');
const {orderRegion,selectCorrection}=require('./image-order-correction');
const AUTO_VERIFY_MIN_SCORE=.8;

async function verifyCandidate(candidate,customerEmail,queryOrder,{manual=false}={}){
 const ids=extractOrderIds(candidate.order_id);
 if(ids.length!==1||ids[0]!==candidate.order_id)throw new Error('invalid_order_candidate');
 // OCR confidence is evidence; an exact order lookup is the automatic check.
 // Uncalibrated engines still need activation before using their output.
 if(candidate.needs_review&&candidate.reason==='threshold_uncalibrated'&&!manual)return {...candidate,verification_status:'needs_review',reason:candidate.reason};
 if(!manual&&(!Number.isFinite(candidate.score)||candidate.score<AUTO_VERIFY_MIN_SCORE))
  return {...candidate,needs_review:true,verification_status:'needs_review',reason:'low_confidence'};
 const result=await queryOrder(candidate.order_id);
 if(result.code===-1&&Array.isArray(result.data)&&!result.data.length)return {...candidate,verification_status:'not_found'};
 const records=normalizeOrderItems(candidate.order_id,result);
 if(!records.length)throw new Error('empty_order_items');
 const email=String(customerEmail||'').trim().toLowerCase();
 const buyers=[...new Set(result.data.map(r=>String(r.buyer_email||'').trim().toLowerCase()).filter(Boolean))];
 // Masked marketplace relay addresses cannot be reliably compared with sender addresses.
 const comparable=buyers.filter(b=>!b.includes('*')&&!/@(?:marketplace\.)?amazon\./.test(b));
 if(email&&comparable.some(b=>b!==email))return {...candidate,verification_status:'conflict',reason:'buyer_identity_conflict',identity_status:'conflict'};
 // Keep only identity and explicit shipping fields; buyer/billing data does not
 // belong in durable OCR evidence. Preserve every shop for ambiguity checks.
 const address_result={code:0,data:result.data.map(row=>{
  const explicit=row.shipping_address||row.shippingAddress||row._shipping_address;
  const address=explicit&&typeof explicit==='object'?explicit:
   Object.hasOwn(row,'address_line1')||Object.hasOwn(row,'postal_code')?row:null;
  return {_source:row._source,_requested_order_id:row._requested_order_id,
   amazon_order_id:row.amazon_order_id,sid:row.sid,
   ...(address?{shipping_address:shippingAddress(address)}:{})};
 })};
 return {...candidate,needs_review:false,verification_status:'verified',identity_status:email&&comparable.length?'matched':'unavailable',records,address_result};
}

function createImageOrderWorker({store,ocr,queryOrder,resume,enabled=()=>false,active=()=>true,calibrated=false,minScore=.98,queryTimeoutMs=60000,
 verifyFile=task=>crypto.createHash('sha256').update(fs.readFileSync(task.storage_path)).digest('hex')===task.content_hash}={}){
 let running=false,timer=null,stopped=false;
 async function tick(){
  if(running||stopped||!active())return;
  running=true;
  try{
   const task=store.claim();
   if(task){
    let partial=null;
    try{
     if(!verifyFile(task))throw new Error('image_content_changed');
     const result=await ocr.recognize(task.storage_path);
     const candidates=extractCandidates(result.boxes,{minScore});
     let previous;try{previous=JSON.parse(task.result_json||'null');}catch{previous=null;}
     partial={...result,boxes:[...result.boxes],candidates:[],initial_candidates:[],correction_attempts:[...(previous?.correction_attempts||[])]};
     const missing=(previous?.candidates||[]).filter(old=>!candidates.some(c=>c.order_id===old.order_id));
     if(missing.length){
      const offset=partial.boxes.length;partial.boxes.push(...(previous.boxes||[]));
      for(const old of missing){
       const {verification_status,records,address_result,reason,identity_status,...evidence}=old;
       const correction=old.correction?{...old.correction,evidence:old.correction.evidence?.map(p=>({...p,boxes:(p.boxes||[]).map(i=>i+offset)}))}:undefined;
       candidates.push({...evidence,boxes:(old.boxes||[]).map(i=>i+offset),correction,
        needs_review:!Number.isFinite(old.score)||old.score<minScore,retained_from_previous_attempt:true});
      }
     }
     partial.candidates=candidates.map(c=>({...c,verification_status:'pending'}));
     if(candidates.length>20)throw new Error('too_many_order_candidates');
     const boundedQuery=async id=>{
      let timeout;
      try{return await Promise.race([queryOrder(id),new Promise((_,reject)=>{timeout=setTimeout(()=>reject(new Error('order_query_timeout')),queryTimeoutMs);})]);}
      finally{clearTimeout(timeout);}
     };
     for(let index=0;index<candidates.length;index++){
      const c=candidates[index];
      if(store.renew&&!store.renew(task))throw Error('ocr_lease_expired');
      partial.candidates[index]=await verifyCandidate(calibrated?c:{...c,needs_review:true,reason:'threshold_uncalibrated'},store.customer(task),boundedQuery);
     }
     partial.initial_candidates=partial.candidates.map(c=>({...c}));
     const failed=calibrated?partial.candidates.map((candidate,index)=>({candidate,index,region:orderRegion(candidate,partial.boxes,'candidate-'+index)}))
      .filter(r=>r.candidate.verification_status!=='verified'&&r.candidate.reason!=='low_confidence'&&r.region).slice(0,5):[];
     if(failed.length){
      let reread;
      try{
       if(typeof ocr.recheck!=='function')throw Error('recheck_unavailable');
       if(store.renew&&!store.renew(task))throw Error('ocr_lease_expired');
       if(!verifyFile(task))throw Error('image_content_changed');
       reread=await ocr.recheck(task.storage_path,failed.map(r=>r.region));
       if(!verifyFile(task))throw Error('image_content_changed');
      }catch(error){
       if(['image_content_changed','ocr_lease_expired'].includes(error.message))throw error;
       partial.correction_attempts=failed.map(r=>({original_order_id:r.candidate.order_id,outcome:'unavailable',reason:error.message}));
      }
      if(reread)for(const {candidate:original,index,region} of failed){
       const selected=selectCorrection(region,reread.regions?.find(r=>r.id===region.id),{minScore});
       const attempt={original_order_id:original.order_id,outcome:selected.outcome};
       partial.correction_attempts.push(attempt);
       if(selected.outcome!=='agreed')continue;
       const evidence=selected.evidence.map(pass=>{
        const offset=partial.boxes.length;partial.boxes.push(...pass.boxes);
        return {variant:pass.variant,score:pass.candidate.score,raw_text:pass.candidate.raw_text,boxes:pass.candidate.boxes.map(i=>i+offset)};
       });
       const correction={original_order_id:original.order_id,method:'region_reread_consensus',evidence};
       const proposal={...selected.candidate,boxes:evidence[0].boxes,correction};
       attempt.proposed_order_id=proposal.order_id;
       if(proposal.order_id===original.order_id&&original.verification_status!=='needs_review'){
        partial.candidates[index]={...original,correction};attempt.outcome='same_number_confirmed';continue;
       }
       partial.candidates[index]={...proposal,verification_status:'pending'};
       if(store.renew&&!store.renew(task))throw Error('ocr_lease_expired');
       partial.candidates[index]=await verifyCandidate(proposal,store.customer(task),boundedQuery);
       attempt.outcome=partial.candidates[index].verification_status==='verified'?'corrected_and_verified':'still_unverified';
      }
     }
     store.finish(task,partial);
    }catch(error){
     const code=/^[a-z_]+$/.test(error.message)?error.message:'ocr_or_query_failed';
     if(partial){
      partial.candidates=partial.candidates.map(c=>c.verification_status==='pending'?{...c,verification_status:'error',reason:code}:c);
      if(!partial.initial_candidates.length)partial.initial_candidates=partial.candidates.map(c=>({...c}));
     }
     store.retry(task,code,partial);
    }
   }
   if(enabled())for(const event of store.ready()){
    try{await resume(event);store.resumeDone(event);}catch{store.resumeFailed(event,'agent_resume_failed');}
   }
  }finally{running=false;}
 }
 return {tick,start(){if(!timer){stopped=false;timer=setInterval(()=>tick().catch(()=>{}),1500);timer.unref();}},
  stop(){stopped=true;if(timer)clearInterval(timer);timer=null;ocr.close?.();}};
}
module.exports={createImageOrderWorker,verifyCandidate,AUTO_VERIFY_MIN_SCORE};
