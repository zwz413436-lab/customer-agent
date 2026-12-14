const {latestInbound}=require('./latest-inbound');
const normalizeEmail=email=>String(email||'').trim().toLowerCase();

function createManualAttachmentDelivery({db, readCard, attachments, transport, getRecipient}) {
 const findApproval=db.prepare('SELECT * FROM manual_attachment_approval WHERE suggestion_id=?');
 const reserve=db.prepare("UPDATE manual_attachment_approval SET state='reserved' WHERE suggestion_id=? AND review_id=? AND state='ready'");
 const complete=db.prepare("UPDATE manual_attachment_approval SET state='sent',message_id=? WHERE suggestion_id=? AND state='reserved'");
 db.exec(`CREATE TABLE IF NOT EXISTS manual_attachment_send(
  conversation_id TEXT NOT NULL,
  preview_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('reserved','sent')),
  message_id TEXT,
  PRIMARY KEY(conversation_id,preview_id)
 )`);

 async function reserveApproved(input) {
  const id=String(input.conversation_id||'');
  const suggestion=Number(input.suggestion_id);
  const preview=String(input.manual_attachment_preview_id||'');

  function approved(){
   const card=readCard(db,id),binding=findApproval.get(suggestion);
   if(card.suggestion_id!==suggestion||card.status!=='accepted'||card.stale||card.requires_regeneration||
      card.review?.action!=='approve'||!binding||binding.review_id!==card.review.id||
      binding.preview_id!==preview||binding.sku!==card.manual_reply?.attachment_sku||binding.approved_text!==card.draft)
    throw Error('approval_required');
   if(binding.state!=='ready')throw Error('manual_attachment_already_reserved');
   return binding;
  }
  const binding=approved();
  const attachment=await attachments.asMailAttachment(preview);
  if(attachment.sku!==binding.sku||attachment.sha256!==binding.sha256)throw Error('approved_attachment_changed');
  db.transaction(()=>{
   const current=approved();
   if(current.review_id!==binding.review_id)throw Error('approval_required');
   if(!reserve.run(suggestion,binding.review_id).changes)throw Error('manual_attachment_already_reserved');
  })();
  return {attachment,binding,markSent:messageId=>complete.run(messageId,suggestion)};
 }

 async function reserveProduction(input) {
  const value=input.manual_attachment_preview_id;
  const previews=[...new Set(Array.isArray(value)?value:[value])];
  if(!previews.length||previews.some(preview=>typeof preview!=='string'||!preview))throw Error('manual_preview_required');
  const cid=input.conversation_id;
  function validateRecipient(){
   const recipient=normalizeEmail(input.to_email);
   const conversation=db.prepare('SELECT email FROM conversations WHERE conversation_id=?').get(cid);
   const latest=latestInbound(db,cid);
   if(!/^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$/.test(recipient)||
      recipient!==normalizeEmail(conversation?.email)||recipient!==normalizeEmail(latest?.from_email))
    throw Error('manual_recipient_mismatch');
   if(!db.prepare('SELECT 1 FROM mailboxes WHERE enabled=1 AND lower(email)=lower(?)').get(input.mailbox_email))
    throw Error('manual_sender_unavailable');
  }
  validateRecipient();
  const files=[];
  const hashes=new Set();
  let bytes=input.other_attachment_bytes||0;
  for(const preview of previews){
   const attachment=await attachments.asMailAttachment(preview);
   if(hashes.has(attachment.sha256))continue;
   hashes.add(attachment.sha256);
   bytes+=attachment.buffer.length;
   if(bytes>30*1024*1024)throw Error('manual_total_size_exceeded');
   files.push(attachment);
  }
  db.transaction(()=>{
   validateRecipient();
   const reservePreview=db.prepare(`INSERT INTO manual_attachment_send(conversation_id,preview_id,state)
      VALUES (?,?,'reserved') ON CONFLICT(conversation_id,preview_id) DO NOTHING`);
   for(const preview of previews){
    if(!reservePreview.run(cid,preview).changes)throw Error('manual_attachment_already_reserved');
   }
  })();
  return {attachment:files[0],attachments:files,markSent:messageId=>{
   db.transaction(()=>{
    const completePreview=db.prepare(`UPDATE manual_attachment_send SET state='sent',message_id=?
       WHERE conversation_id=? AND preview_id=? AND state='reserved'`);
    for(const preview of previews)completePreview.run(messageId,cid,preview);
   })();
  }};
 }

 async function send(input) {
  const recipient=String(getRecipient()||'').trim();
  if(!/^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$/.test(recipient))throw Error('manual_test_send_disabled');
  const id=String(input.conversation_id||'');
  const suggestion=Number(input.suggestion_id);
  const conversation=db.prepare('SELECT email,last_subject FROM conversations WHERE conversation_id=?').get(id);
  const latest=latestInbound(db,id);
  if(normalizeEmail(conversation?.email)!==normalizeEmail(recipient)||normalizeEmail(latest?.from_email)!==normalizeEmail(recipient))
   throw Error('test_recipient_mismatch');
  const mailbox=db.prepare('SELECT email FROM mailboxes WHERE enabled=1 AND lower(email)=lower(?)').get(latest.to_email);
  if(!mailbox)throw Error('test_sender_unavailable');
  const {attachment,binding,markSent}=await reserveApproved(input);
  // An uncertain SMTP outcome stays reserved to prevent a duplicate delivery.
  const result=await transport({
   mailboxEmail:mailbox.email,to:recipient,subject:conversation.last_subject||'说明书附件验收',
   text:binding.approved_text,attachments:[attachment],
  },{EMAIL_TEST_MODE:'true',EMAIL_TEST_RECIPIENT:recipient,EMAIL_TEST_ALLOW_ATTACHMENTS:'true',
      EMAIL_TEST_SUBJECT_PREFIX:'[说明书附件验收]'});
  if(!result.success||!result.testMode||result.deliveredTo!==recipient)throw Error('test_delivery_unconfirmed');
  const messageId=result.rawMessageId||result.messageId;
  markSent(messageId);
  return {success:true,test_mode:true,suggestion_id:suggestion,message_id:messageId,
          filename:attachment.originalname,sha256:attachment.sha256};
 }
 return {send,reserveProduction};
}

module.exports={createManualAttachmentDelivery};
