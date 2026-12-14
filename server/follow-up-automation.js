const {randomUUID,createHash}=require('node:crypto');
const {contextForRecord,hasNewCustomerMail,email}=require('./follow-up-context');
const {installFollowUpTemplates,renderFollowUp}=require('./follow-up-templates');
const {clearSentReplyDraft}=require('./reply-draft');
const {recordReplyDelivery}=require('./ai-reply-delivery');
const maxAttempts=4; // Generation and status sync: first attempt plus three retries.
const beijingTimestamp=value=>new Date(Date.parse(value)+8*3600000).toISOString().slice(0,19)+'+08:00';
function installFollowUpSchema(db) {
 db.exec(`CREATE TABLE IF NOT EXISTS follow_up_jobs(
  record_id TEXT PRIMARY KEY,conversation_id TEXT,request_key TEXT,kind TEXT,context TEXT,
  state TEXT NOT NULL DEFAULT 'new',incoming_id TEXT,template_id INTEGER,
  draft_version INTEGER,draft_updated_at TEXT,draft_owned INTEGER NOT NULL DEFAULT 1,body TEXT,subject TEXT,
  generation_attempts INTEGER NOT NULL DEFAULT 0,send_attempts INTEGER NOT NULL DEFAULT 0,sync_attempts INTEGER NOT NULL DEFAULT 0,
  outbound_id TEXT,sent_message_id TEXT,sent_at TEXT,delivery_hash TEXT,last_error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
  CREATE INDEX IF NOT EXISTS idx_follow_up_conversation ON follow_up_jobs(conversation_id,incoming_id);
  CREATE TABLE IF NOT EXISTS follow_up_manual_holds(conversation_id TEXT PRIMARY KEY,held_at TEXT NOT NULL);
 `);
 if(!db.prepare('PRAGMA table_info(follow_up_jobs)').all().some(field=>field.name==='local_status_synced'))db.exec('ALTER TABLE follow_up_jobs ADD COLUMN local_status_synced INTEGER NOT NULL DEFAULT 0');
 if(!db.prepare('PRAGMA table_info(follow_up_jobs)').all().some(field=>field.name==='draft_owned'))db.exec('ALTER TABLE follow_up_jobs ADD COLUMN draft_owned INTEGER NOT NULL DEFAULT 1');
 if(!db.prepare('PRAGMA table_info(follow_up_jobs)').all().some(field=>field.name==='delivery_hash'))db.exec('ALTER TABLE follow_up_jobs ADD COLUMN delivery_hash TEXT');
 if(!db.prepare('PRAGMA table_info(follow_up_jobs)').all().some(field=>field.name==='send_mode'))db.exec('ALTER TABLE follow_up_jobs ADD COLUMN send_mode TEXT');
 installFollowUpTemplates(db);
}
function createFollowUpService({db,pool,sendEmail,setAfterSales,broadcast=()=>{},autoSend=false,now=()=>new Date(),sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms))}) {
 const automaticEnabled=()=>typeof autoSend==='function'?autoSend():autoSend;
 const job=id=>db.prepare('SELECT * FROM follow_up_jobs WHERE record_id=?').get(id);
 const stamp=()=>now().toISOString();
 const update=(id,patch)=>db.prepare('UPDATE follow_up_jobs SET '+Object.keys(patch).map(key=>key+'=?').join(',')+',updated_at=? WHERE record_id=?').run(...Object.values(patch),stamp(),id);
 const pause=(id,reason)=>{update(id,{state:'paused',last_error:reason});throw Error(reason);};
 const rowQuery="SELECT record_id,version,order_number,mcf_tracking,replacement_product,resolution_channel,extra,follow_up_plan FROM after_sales.records WHERE deleted_at IS NULL";
 const readRecord=async id=>(await pool.query(rowQuery+' AND record_id=$1',[id])).rows[0];
 let ticking=null;
 async function generate(row) {
  db.prepare('INSERT OR IGNORE INTO follow_up_jobs(record_id,created_at,updated_at) VALUES(?,?,?)').run(row.record_id,stamp(),stamp());
  let current=job(row.record_id);
  if(!['new','generation_failed'].includes(current.state)||current.generation_attempts>=maxAttempts)return;
  update(row.record_id,{generation_attempts:current.generation_attempts+1});
  try {
   const context=contextForRecord(db,row);
   update(row.record_id,{conversation_id:context.conversationId,request_key:context.requestKey,kind:context.kind,context:JSON.stringify(context),incoming_id:context.incomingId});
   if(hasNewCustomerMail(db,context))return pause(row.record_id,'new_customer_mail');
   if(manualHold(context)){update(row.record_id,{generation_attempts:current.generation_attempts});return;} // Deferral does not consume a generation attempt.
   const rendered=renderFollowUp(db,context);
   db.transaction(()=>{
    if(db.prepare('SELECT 1 FROM reply_drafts WHERE message_id=?').get(context.incomingId))pause(row.record_id,'existing_manual_draft');
    const other=db.prepare("SELECT 1 FROM follow_up_jobs WHERE conversation_id=? AND record_id<>? AND state IN ('ready','manual_review','sending','sent','sync_failed','delivery_unknown')").get(context.conversationId,row.record_id);
    if(other)pause(row.record_id,'another_follow_up_active');
    if(db.prepare('SELECT 1 FROM follow_up_jobs WHERE conversation_id=? AND request_key=? AND record_id<>? AND (sent_message_id IS NOT NULL OR send_attempts>0)').get(context.conversationId,context.requestKey,row.record_id))pause(row.record_id,'application_follow_up_already_attempted');
    const version=1,updatedAt=stamp();
    db.prepare('INSERT INTO reply_drafts(message_id,version,suggestion_id,subject,body_zh,body_en,updated_at) VALUES(?,?,NULL,?,?,?,?)')
     .run(context.incomingId,version,rendered.subject,'',rendered.body,updatedAt);
    update(row.record_id,{state:'ready',template_id:rendered.templateId,draft_version:version,draft_updated_at:updatedAt,body:rendered.body,subject:rendered.subject,last_error:null});
    const localTime=beijingTimestamp(stamp());
    db.prepare("UPDATE conversations SET status='待回复',last_update_time=?,updated_at=? WHERE conversation_id=?").run(localTime,localTime,context.conversationId);
   }).immediate();
   broadcast('conversation_updated',{conversation_id:context.conversationId});
  }catch(error){
   if(job(row.record_id).state==='paused')return;
   const blocked=/binding|unavailable|unverified|mismatch|new_customer|manual_draft|another_follow_up|ambiguous/.test(error.message);
   update(row.record_id,{state:blocked?'paused':'generation_failed',last_error:error.message});
  }
 }
 async function synchronize(id) {
  let current=job(id);
  if(!current.sent_message_id||current.state==='completed')return current.state==='completed';
  // Confirmed delivery determines the local after-sales state even when the
  // separate table database is temporarily unavailable.
  try {
   if(!current.local_status_synced){
    const labels=db.transaction(()=>{
     const result=setAfterSales(current.conversation_id,'已回访');
     update(id,{local_status_synced:1});return result;
    }).immediate();
    broadcast('after_sales_status_updated',{conversation_id:current.conversation_id,labels});
   }
  }catch(error){update(id,{state:'sync_failed',last_error:error.message});return false;}
  while(current.sync_attempts<maxAttempts) {
   update(id,{sync_attempts:current.sync_attempts+1});
   try {
    const context=JSON.parse(current.context);
    const result=await pool.query("UPDATE after_sales.records SET follow_up_plan='已回访',followed_up_on=$2::date,version=version+1,updated_at=now() WHERE record_id=$1 AND deleted_at IS NULL AND follow_up_plan IN ('待回访','已回访') AND order_number=$3 AND coalesce(extra->'service_sync'->>'conversation_id',$4)=$4 AND coalesce(extra->'service_sync'->>'request_key',$5)=$5 AND coalesce(mcf_tracking,'')=$6 RETURNING record_id",
     [id,require('../table-manager/follow-up').beijingDay(new Date(current.sent_at)),context.originalOrder,current.conversation_id,current.request_key,context.mcf]);
    if(!result.rowCount)throw Error('follow_up_record_changed');
    db.transaction(()=>{
     update(id,{state:'completed',last_error:null});
    }).immediate();
    broadcast('conversation_updated',{conversation_id:current.conversation_id});
    broadcast('follow_up_status_updated',{conversation_id:current.conversation_id,record_id:id,follow_up_plan:'已回访'});
    return true;
   }catch(error){update(id,{state:'sync_failed',last_error:error.message});}
   current=job(id);
   if(current.sync_attempts<maxAttempts)await sleep(1000);
  }
  return false;
 }
 async function tickOnce() {
  // An interrupted send is uncertain; never resend automatically on restart.
  const rows=(await pool.query(rowQuery+" AND follow_up_plan='待回访' ORDER BY record_id")).rows;
  for(const row of rows)await generate(row);
  for(const current of db.prepare("SELECT * FROM follow_up_jobs WHERE state IN ('ready','failed','manual_review')").all()) {
   const context=JSON.parse(current.context);
   if(hasNewCustomerMail(db,context))update(current.record_id,{state:'paused',last_error:'new_customer_mail'});
  }
  if(automaticEnabled())for(const current of db.prepare("SELECT * FROM follow_up_jobs WHERE state='ready' AND send_attempts=0 AND sent_message_id IS NULL AND draft_owned=1").all()) {
   if(!automaticEnabled())break;
   const context=JSON.parse(current.context);
   try {
    assertAutomaticDraft(current);
    await send(current.record_id,{conversation_id:current.conversation_id,to_email:context.recipient,mailbox_email:context.mailbox,
     subject:current.subject,body_text:current.body,in_reply_to:current.incoming_id,
     reply_draft_version:current.draft_version,reply_draft_updated_at:current.draft_updated_at},{automatic:true});
   }catch(error){
    if(error.message==='manual_reply_in_progress')continue;
    if(job(current.record_id).state==='ready')update(current.record_id,{state:'manual_review',last_error:error.message});
   }
  }
  for(const current of db.prepare("SELECT record_id FROM follow_up_jobs WHERE state IN ('sent','sync_failed') AND sync_attempts<4").all())await synchronize(current.record_id);
 }
 function assertAutomaticDraft(current) {
  if(!automaticEnabled())throw Error('automatic_sending_disabled');
  const draft=db.prepare('SELECT * FROM reply_drafts WHERE message_id=?').get(current.incoming_id);
  if(!current.draft_owned||!draft||draft.version!==current.draft_version||draft.updated_at!==current.draft_updated_at||
   draft.body_en!==current.body||draft.subject!==current.subject||draft.body_zh||draft.suggestion_id||
   db.prepare('SELECT 1 FROM reply_draft_attachments WHERE message_id=?').get(current.incoming_id))throw Error('manual_draft_review_required');
  const rendered=renderFollowUp(db,JSON.parse(current.context));
  if(rendered.templateId!==current.template_id||rendered.body!==current.body||rendered.subject!==current.subject)throw Error('follow_up_template_changed');
 }
 function tick(){if(!ticking)ticking=tickOnce().finally(()=>{ticking=null;});return ticking;}
 function manualHold(context){
  const hold=db.prepare('SELECT held_at FROM follow_up_manual_holds WHERE conversation_id=?').get(context.conversationId);
  return hold&&now().getTime()-Date.parse(hold.held_at)<10*60*1000;
 }
 async function validate(current,input) {
  const context=JSON.parse(current.context);
  if(input.conversation_id!==current.conversation_id||email(input.to_email)!==context.recipient||email(input.mailbox_email)!==email(context.mailbox))throw Error('follow_up_recipient_mismatch');
  if(hasNewCustomerMail(db,context))pause(current.record_id,'new_customer_mail');
  if(manualHold(context))throw Error('manual_reply_in_progress');
  const row=await readRecord(current.record_id);
  if(!row||row.follow_up_plan!=='待回访')pause(current.record_id,'follow_up_record_changed');
  if(hasNewCustomerMail(db,context))pause(current.record_id,'new_customer_mail');
  if(manualHold(context))throw Error('manual_reply_in_progress');
  const fresh=contextForRecord(db,row);
  if(['conversationId','requestKey','kind','incomingId','productName','originalOrder','mcf','recipient','mailbox','initiatedAt'].some(key=>fresh[key]!==context[key]))pause(current.record_id,'follow_up_context_changed');
  const draft=db.prepare('SELECT * FROM reply_drafts WHERE message_id=?').get(current.incoming_id);
  if(!draft||Number(input.reply_draft_version)!==draft.version||input.reply_draft_updated_at!==draft.updated_at||input.in_reply_to!==current.incoming_id)throw Error('draft_version_conflict');
  if(typeof input.body_text!=='string'||!input.body_text.trim())throw Error('empty_customer_reply');
  if(typeof input.subject!=='string')throw Error('invalid_follow_up_subject');
  if(hasNewCustomerMail(db,context))pause(current.record_id,'new_customer_mail');
  return context;
 }
 async function send(id,input,{attachments=[],automatic=false}={}) {
  let current=job(id);
  if(!current)throw Error('follow_up_not_found');
  const deliveryHash=createHash('sha256').update(JSON.stringify([input.conversation_id,email(input.to_email),email(input.mailbox_email),input.subject,input.body_text,input.in_reply_to,
   attachments.map(file=>[file.originalname,createHash('sha256').update(file.buffer).digest('hex')])])).digest('hex');
  if(current.sent_message_id) {
   if(current.delivery_hash!==deliveryHash)throw Error('follow_up_already_delivered');
   return {send_status:'已发送',message_id:current.sent_message_id,follow_up_synced:await synchronize(id),draft_cleared:false};
  }
  if(!(automatic?['ready']:['ready','failed','manual_review']).includes(current.state))throw Error(current.state==='sending'?'follow_up_sending':current.last_error||'follow_up_paused');
  if(automatic)assertAutomaticDraft(current);
  await validate(current,input);
  if(automatic)assertAutomaticDraft(current);
  // SQLite CAS makes concurrent browser clicks/processes claim one delivery.
  const claimed=db.prepare("UPDATE follow_up_jobs SET state='sending',send_mode=?,outbound_id=coalesce(outbound_id,?) WHERE record_id=? AND "+(automatic?"state='ready' AND send_attempts=0 AND draft_owned=1":"state IN ('ready','failed','manual_review')")+
   " AND NOT EXISTS(SELECT 1 FROM follow_up_manual_holds h WHERE h.conversation_id=follow_up_jobs.conversation_id AND h.held_at>?)")
   .run(automatic?'automatic':'manual','<follow-up-'+randomUUID()+'@'+email(input.mailbox_email).split('@')[1]+'>',id,new Date(now().getTime()-10*60*1000).toISOString());
  if(!claimed.changes){if(manualHold(JSON.parse(current.context)))throw Error('manual_reply_in_progress');throw Error('follow_up_sending');}
  update(id,{delivery_hash:deliveryHash});
  let result,context;
  current=job(id);
  // One automatic SMTP attempt; failed sends require an explicit human retry.
   try {
    update(id,{send_attempts:current.send_attempts+1});
    context=await validate(current,input);
    if(automatic)assertAutomaticDraft(current);
    result=await sendEmail({mailboxEmail:context.mailbox,to:context.recipient,subject:input.subject,text:input.body_text,
     inReplyTo:current.incoming_id,references:[context.references,current.incoming_id].filter(Boolean).join(' '),attachments,messageId:current.outbound_id});
    if(!result?.success||result.testMode||email(result.deliveredTo)!==context.recipient||!(result.rawMessageId||result.messageId)) {
     const error=Error('delivery_unconfirmed');error.deliveryUnknown=true;throw error;
    }
   }catch(error){
    current=job(id);
    if(current.state==='paused')throw error;
    if(error.deliveryUnknown||(['ETIMEDOUT','ECONNRESET','ESOCKET'].includes(error.code)&&!['CONN','EHLO','STARTTLS','AUTH','MAIL FROM','RCPT TO'].includes(error.command))) {
     update(id,{state:'delivery_unknown',last_error:'delivery_unconfirmed'});throw Error('delivery_unconfirmed');
    }
    update(id,{state:/draft_version|empty_customer|recipient_mismatch|invalid_follow_up/.test(error.message)?'ready':'failed',last_error:error.message});
    throw error;
   }
  // Persist delivery before cross-database updates: sync retries cannot send again.
  const sentAt=stamp(),mailTime=beijingTimestamp(sentAt),messageId=result.rawMessageId||result.messageId;
  try {
   db.transaction(()=>{
    db.prepare("INSERT INTO emails(message_id,conversation_id,in_reply_to,references_text,direction,to_email,from_email,email_time,subject,body_text,has_attachments,send_status) VALUES(?,?,?,?,'发',?,?,?,?,?,?,'已发送')")
     .run(messageId,current.conversation_id,current.incoming_id,context.references,context.recipient,context.mailbox,mailTime,input.subject,result.deliveredText||input.body_text,attachments.length?1:0);
    for(const file of attachments)db.prepare('INSERT INTO attachments(email_id,filename,mime_type,size,storage_path) VALUES(?,?,?,?,?)').run(messageId,file.originalname,file.mimetype||'application/octet-stream',file.buffer.length,'');
    recordReplyDelivery(db,messageId,{original:current.body},input.body_text,mailTime,result.deliveredText||input.body_text);
    update(id,{state:'sent',sent_message_id:messageId,sent_at:sentAt,last_error:null});
    const newerMail=hasNewCustomerMail(db,context)?1:0;
    db.prepare("UPDATE conversations SET outgoing_count=outgoing_count+1,status=CASE WHEN ? THEN status ELSE '已回复' END,last_update_time=CASE WHEN ? THEN last_update_time ELSE ? END,updated_at=? WHERE conversation_id=?")
     .run(newerMail,newerMail,mailTime,mailTime,current.conversation_id);
   }).immediate();
  }catch {update(id,{state:'delivery_unknown',last_error:'delivery_persistence_unconfirmed'});throw Error('delivery_persistence_unconfirmed');}
  const cleared=clearSentReplyDraft(db,current.conversation_id,current.incoming_id,Number(input.reply_draft_version),input.reply_draft_updated_at);
  const synced=await synchronize(id);
  broadcast('email_sent',{message_id:messageId,conversation_id:current.conversation_id});
  return {send_status:'已发送',message_id:messageId,follow_up_synced:synced,draft_cleared:cleared};
 }
 const holdForManualReply=db.transaction(conversationId=>{
  const active=db.prepare("SELECT state FROM follow_up_jobs WHERE conversation_id=? AND state IN ('sending','delivery_unknown') LIMIT 1").get(conversationId);
  if(active)throw Error(active.state==='sending'?'follow_up_sending':'delivery_unconfirmed');
  if(manualHold({conversationId}))throw Error('manual_reply_sending');
  const heldAt=stamp();
  db.prepare('INSERT INTO follow_up_manual_holds(conversation_id,held_at) VALUES(?,?) ON CONFLICT(conversation_id) DO UPDATE SET held_at=excluded.held_at').run(conversationId,heldAt);
  return heldAt;
 });
 const releaseManualReply=(conversationId,heldAt)=>db.prepare('DELETE FROM follow_up_manual_holds WHERE conversation_id=? AND held_at=?').run(conversationId,heldAt);
 return {tick,send,job,holdForManualReply:conversationId=>holdForManualReply.immediate(conversationId),releaseManualReply};
}
module.exports={installFollowUpSchema,createFollowUpService};
