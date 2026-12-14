const fs=require('fs'),path=require('path'),crypto=require('crypto');
const {extractOrderIds}=require('./order-id');
const {createOrderItemWriter}=require('./order-item-sync');
const {syncOrderAddresses}=require('./order-addresses');
const {latestInbound}=require('./latest-inbound');
const migration=fs.readFileSync(path.join(__dirname,'migrations/010_create_image_order_ocr.sql'),'utf8');

function createImageOrderStore(db,{now=Date.now,leaseMs=180000,maxAttempts=3}={}){
 const {installMcfNameSchema,saveMcfNames}=require('./mcf-name-store');
 installMcfNameSchema(db);
 db.exec(migration);
 // Preserve durable work if a previous build already created the initial schema.
 for(const [table,column,type] of [['image_order_resume','target_message_id',"TEXT NOT NULL DEFAULT ''"],
  ['image_order_review','context_message_id','TEXT'],['image_order_review','context_revision','INTEGER'],
  ['image_order_batch','fact_revision','INTEGER NOT NULL DEFAULT 0']]){
  if(!db.prepare(`PRAGMA table_info(${table})`).all().some(c=>c.name===column))db.exec(`ALTER TABLE ${table} ADD COLUMN ${column} ${type}`);
 }
 db.exec(`UPDATE image_order_batch SET fact_revision=(SELECT coalesce(sum(b.version),0) FROM image_order_batch b
  WHERE b.conversation_id=image_order_batch.conversation_id) WHERE status IN ('verified','needs_review') AND fact_revision=0`);
 const persist=createOrderItemWriter(db);
 const batch=id=>db.prepare('SELECT * FROM image_order_batch WHERE message_id=?').get(id);
 const orders=value=>extractOrderIds(value||'').sort().join(',');
 const latest=cid=>latestInbound(db,cid)?.message_id;
 const revision=cid=>db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_review'").get()?
  db.prepare("SELECT coalesce(max(id),0) n FROM service_review WHERE conversation_id=? AND action='select_issue'").get(cid).n:0;
 function queueResume(b,targetMessageId=b.message_id){
  db.prepare('INSERT OR IGNORE INTO image_order_resume(message_id,batch_version,conversation_id,target_message_id) VALUES(?,?,?,?)').run(b.message_id,b.version,b.conversation_id,targetMessageId);
 }
 function updateBatch(id,status,reason,targetMessageId){
  db.prepare('UPDATE image_order_batch SET status=?,reason=?,version=version+1,updated_at=? WHERE message_id=?').run(status,reason||null,now(),id);
  markFacts(id,status);queueResume(batch(id),targetMessageId);
 }
 function markFacts(id,status){
  if(['verified','needs_review'].includes(status))db.prepare(`UPDATE image_order_batch SET fact_revision=(SELECT coalesce(sum(b.version),0)
   FROM image_order_batch b WHERE b.conversation_id=image_order_batch.conversation_id) WHERE message_id=?`).run(id);
 }
 function associate(b,candidate,targetMessageId=b.message_id){
  persist(b.conversation_id,candidate.order_id,candidate.records);
  saveMcfNames(db,b.conversation_id,candidate.order_id,candidate.address_result?.mcf_name_fallback);
  if(candidate.address_result)syncOrderAddresses(db,b.conversation_id,candidate.order_id,candidate.address_result,null,
   [...new Set(candidate.records.map(item=>item.shop_id))]);
  for(const [table,key,id] of [...new Set([b.message_id,targetMessageId])].map(id=>['emails','message_id',id]).concat([['conversations','conversation_id',b.conversation_id]])){
   const old=db.prepare(`SELECT order_ids FROM ${table} WHERE ${key}=?`).get(id)?.order_ids;
   db.prepare(`UPDATE ${table} SET order_ids=? WHERE ${key}=?`).run(orders(`${old||''} ${candidate.order_id}`),id);
  }
 }
 function finalize(messageId){
  const b=batch(messageId);if(!b||b.status!=='pending')return;
  const tasks=db.prepare('SELECT * FROM image_order_task WHERE message_id=?').all(messageId);
  if(tasks.some(t=>['pending','processing','retry_wait'].includes(t.status)))return;
  const failed=tasks.find(t=>t.status==='failed');
  const candidates=tasks.flatMap(t=>JSON.parse(t.result_json||'{}').candidates||[]);
  if(!candidates.length){
   const target=latest(b.conversation_id);
   const body=db.prepare('SELECT order_ids FROM emails WHERE message_id=? AND conversation_id=?').get(target,b.conversation_id)?.order_ids;
   const hasBodyOrder=extractOrderIds(body).length>0;
   return updateBatch(messageId,hasBodyOrder?'body_fallback':'context_fallback',
    failed?.error_code||(hasBodyOrder?'body_order_available':'no_order_candidate'),target);
  }
  const invalid=candidates.find(c=>c.verification_status!=='verified');
  if(invalid)return updateBatch(messageId,'needs_review',invalid.reason||invalid.verification_status||'unverified_candidate');
  const ids=[...new Set(candidates.map(c=>c.order_id))];
  if(ids.length!==1)return updateBatch(messageId,'needs_review','multiple_orders');
  const current=db.prepare('SELECT order_ids FROM conversations WHERE conversation_id=?').get(b.conversation_id);
  if(latest(b.conversation_id)!==b.message_id||orders(current?.order_ids)!==b.snapshot_orders||revision(b.conversation_id)!==b.review_revision)
   return updateBatch(messageId,'needs_review','context_changed');
  const text=db.prepare('SELECT order_ids FROM emails WHERE message_id=?').get(messageId)?.order_ids;
  if(extractOrderIds(text).some(id=>id!==ids[0])||extractOrderIds(b.snapshot_orders).some(id=>id!==ids[0]))
   return updateBatch(messageId,'needs_review','text_order_conflict');
  associate(b,candidates.find(c=>c.order_id===ids[0]));
  updateBatch(messageId,'verified',null);
 }
 function validLease(task){return db.prepare("SELECT 1 FROM image_order_task WHERE id=? AND lease_token=? AND status='processing' AND lease_until>?").get(task.id,task.lease_token,now());}
 const store={
  enqueue:db.transaction(({messageId,attachments=[],failure=null})=>{
   if(batch(messageId)||(!attachments.length&&!failure))return false;
   const mail=db.prepare('SELECT conversation_id FROM emails WHERE message_id=?').get(messageId);
   if(!mail)throw new Error('no_email');
   const current=db.prepare('SELECT order_ids FROM conversations WHERE conversation_id=?').get(mail.conversation_id);
   db.prepare('INSERT INTO image_order_batch(message_id,conversation_id,snapshot_orders,review_revision,updated_at) VALUES(?,?,?,?,?)')
    .run(messageId,mail.conversation_id,orders(current?.order_ids),revision(mail.conversation_id),now());
   for(const a of attachments){
    if(!a.storage_path||!a.content_hash)throw new Error('invalid_image_attachment');
    db.prepare('INSERT OR IGNORE INTO image_order_task(message_id,attachment_id,storage_path,content_hash,content_id,is_inline) VALUES(?,?,?,?,?,?)')
     .run(messageId,a.id||null,a.storage_path,a.content_hash,a.content_id||'',a.is_inline?1:0);
   }
   if(failure){
    db.prepare("INSERT OR IGNORE INTO image_order_task(message_id,storage_path,content_hash,status,error_code) VALUES(?,'','attachment-save-failure','failed',?)").run(messageId,failure);
    finalize(messageId);
   }
   return true;
  }),
  claim:db.transaction(()=>{
   const task=db.prepare(`SELECT t.* FROM image_order_task t JOIN image_order_batch b USING(message_id)
    WHERE b.status='pending' AND ((t.status IN ('pending','retry_wait') AND t.next_at<=?) OR (t.status='processing' AND t.lease_until<=?))
    ORDER BY t.id LIMIT 1`).get(now(),now());
   if(!task)return null;
   if(task.attempts>=maxAttempts){
    db.prepare("UPDATE image_order_task SET status='failed',error_code='ocr_lease_expired',lease_until=NULL WHERE id=?").run(task.id);
    finalize(task.message_id);return null;
   }
   const token=crypto.randomUUID();
   db.prepare("UPDATE image_order_task SET status='processing',attempts=attempts+1,lease_until=?,lease_token=? WHERE id=?").run(now()+leaseMs,token,task.id);
   return db.prepare('SELECT * FROM image_order_task WHERE id=?').get(task.id);
  }),
  finish:db.transaction((task,result)=>{
   if(!validLease(task))return false;
   db.prepare("UPDATE image_order_task SET status='done',result_json=?,error_code=NULL,lease_until=NULL WHERE id=?").run(JSON.stringify(result),task.id);
   finalize(task.message_id);return true;
  }),
  renew(task){
   if(!validLease(task))return false;
   db.prepare("UPDATE image_order_task SET lease_until=? WHERE id=? AND lease_token=? AND status='processing'").run(now()+leaseMs,task.id,task.lease_token);return true;
  },
  retry:db.transaction((task,error,partialResult)=>{
   if(!validLease(task))return false;
   const permanent=['image_content_changed','outside_attachment_roots','image_too_large','image_format_unsupported','animated_image_unsupported','image_pixel_limit','image_decode_failed','order_identity_mismatch'];
   const exhausted=task.attempts>=maxAttempts||permanent.includes(error);
   db.prepare('UPDATE image_order_task SET status=?,error_code=?,next_at=?,lease_until=NULL,result_json=coalesce(?,result_json) WHERE id=?')
    .run(exhausted?'failed':'retry_wait',error,now()+Math.min(60000,1000*2**task.attempts),partialResult?JSON.stringify(partialResult):null,task.id);
   finalize(task.message_id);return true;
  }),
  status(cid){return db.prepare('SELECT * FROM image_order_batch WHERE conversation_id=? ORDER BY updated_at DESC').all(cid).map(b=>({...b,context_message_id:latest(cid),context_revision:revision(cid),
   tasks:db.prepare('SELECT id,attachment_id,storage_path,content_hash,content_id,is_inline,status,attempts,error_code,result_json FROM image_order_task WHERE message_id=?').all(b.message_id)
    .map(({result_json,...t})=>({...t,result:result_json?JSON.parse(result_json):null}))}));},
  resolve:db.transaction(({messageId,version,actor,action,candidate,contextMessageId,contextRevision})=>{
   const b=batch(messageId);
   if(!b||b.version!==version)throw new Error('version_changed');
   if(typeof actor!=='string'||!actor.trim()||actor.length>100)throw new Error('actor_required');
   if(!['confirm','correct','ignore'].includes(action))throw new Error('invalid_action');
   const target=contextMessageId||(action==='ignore'?latest(b.conversation_id):messageId);
   if(latest(b.conversation_id)!==target||(contextRevision!==undefined&&revision(b.conversation_id)!==contextRevision))throw new Error('review_context_changed');
   if(action!=='ignore'){
    if(candidate?.verification_status!=='verified'||!candidate.records?.length)throw new Error('verified_candidate_required');
    associate(b,candidate,target);
   }
   db.prepare('INSERT INTO image_order_review(message_id,version,actor,action,order_id,created_at,context_message_id,context_revision) VALUES(?,?,?,?,?,?,?,?)')
    .run(messageId,version,actor.trim(),action,candidate?.order_id||null,now(),target,revision(b.conversation_id));
   db.prepare("UPDATE image_order_task SET status=CASE WHEN status='done' THEN status ELSE 'cancelled' END,lease_token=NULL,lease_until=NULL WHERE message_id=?").run(messageId);
   db.prepare('UPDATE image_order_batch SET actor=? WHERE message_id=?').run(actor.trim(),messageId);
   updateBatch(messageId,action==='ignore'?'ignored':'verified',action==='ignore'?'manually_ignored':null,target);
   return batch(messageId);
  }),
  ready(){return db.prepare(`SELECT r.* FROM image_order_resume r JOIN image_order_batch b ON b.message_id=r.message_id
   WHERE r.status='pending' AND r.next_at<=? AND r.batch_version=b.version ORDER BY r.id LIMIT 10`).all(now());},
  resumeDone(event){db.prepare("UPDATE image_order_resume SET status='delivered',error_code=NULL WHERE id=? AND batch_version=?").run(event.id,event.batch_version);},
  resumeFailed:db.transaction((event,error)=>{
   const current=db.prepare('SELECT * FROM image_order_resume WHERE id=?').get(event.id);
   if(!current||current.status!=='pending')return;
   const exhausted=current.attempts+1>=maxAttempts;
   db.prepare("UPDATE image_order_resume SET attempts=attempts+1,status=?,error_code=?,next_at=? WHERE id=? AND status='pending'").run(exhausted?'failed':'pending',error,now()+30000,event.id);
   if(exhausted)db.prepare("UPDATE image_order_batch SET status='needs_review',reason='agent_resume_failed',version=version+1,updated_at=? WHERE message_id=? AND version=?")
    .run(now(),event.message_id,event.batch_version);
   if(exhausted)markFacts(event.message_id,'needs_review');
  }),
  customer(task){return db.prepare(`SELECT c.email FROM conversations c JOIN emails e ON e.conversation_id=c.conversation_id WHERE e.message_id=?`).get(task.message_id)?.email||'';},
 };
 db.transaction(()=>{
  const old=db.prepare("SELECT * FROM image_order_batch WHERE status='needs_review' AND reason='no_order_candidate' AND coalesce(actor,'')='' ").all();
  for(const b of old){
   if(db.prepare('SELECT 1 FROM image_order_review WHERE message_id=? LIMIT 1').get(b.message_id))continue;
   const tasks=db.prepare('SELECT status,result_json FROM image_order_task WHERE message_id=?').all(b.message_id);
   if(!tasks.length||tasks.some(t=>t.status!=='done'))continue;
   let empty=false;try{empty=tasks.every(t=>Array.isArray(JSON.parse(t.result_json).candidates)&&JSON.parse(t.result_json).candidates.length===0);}catch{continue;}
   if(!empty)continue;
   db.prepare("UPDATE image_order_batch SET status='pending' WHERE message_id=?").run(b.message_id);
   finalize(b.message_id);
  }
 })();
 return store;
}
module.exports={createImageOrderStore};
