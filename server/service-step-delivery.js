const crypto=require('crypto');
const {latestInbound}=require('./latest-inbound');
const {readReviewSnapshot}=require('./legacy-review');
const {manualReviewQuote}=require('./manual-review');
const parse=value=>{try{return JSON.parse(value||'{}');}catch(_){return {};}};
const has=(db,name)=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);
const normalize=text=>String(text||'').replace(/\r\n/g,'\n').trim();
const emailTimestamp=value=>{
 const text=String(value||'').trim();
 // Legacy email_time values are persisted in Beijing time without an offset.
 return Date.parse(/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?$/.test(text)?text.replace(' ','T')+'+08:00':text);
};
function sourceMeasures(text){
 const keys=['记录ID','产品域','一级分类','二级分类','所属系列','适用SKU列表','SKU范围原文','问题类型','问题详情','处理措施（完整原文）','处理渠道','待确认事项','原sheet','原行号'];
 let key='',fields={};
 for(const line of String(text||'').split(/\r?\n/)){
  const found=keys.find(k=>line.startsWith(k+': ')||line===k+':');
  if(found){key=found;fields[key]=line.slice(key.length+1).trim();}
  else if(key)fields[key]+='\n'+line;
 }
 return (fields['处理措施（完整原文）']||'').trim();
}
// Bind a review to one persisted case step. This is also used for read-only card
// projection; it never marks a step as delivered.
function caseStepBinding(db,conversationId,suggestion,detail,{allowSent=false}={}){
 detail=readReviewSnapshot(detail);
 if(!['service_issue','service_step','product_issue_reference','product_issue_sku','service_review'].every(t=>has(db,t)))return null;
 const decision=detail.troubleshooting_decision||{};
 if(decision.case_source!==true||!decision.step?.step_id||!decision.source_digest)return null;
 const issue=db.prepare(`SELECT i.*,o.sku,o.order_id,o.active AS item_active FROM service_issue i JOIN order_item o ON o.id=i.order_item_id AND o.conversation_id=i.conversation_id WHERE i.conversation_id=? AND i.is_current=1`).get(conversationId);
 if(!issue||!issue.item_active||Number(decision.issue_id)!==issue.id||!['manual_review','open','awaiting_delivery'].includes(issue.status))return null;
 const selected=detail.service_order_context?.selected_item;
 if(!selected||Number(selected.item_id)!==issue.order_item_id||selected.sku!==issue.sku||selected.order_id!==issue.order_id)return null;
 const reason=detail.service_review_reason||detail.service_stage_proposal?.reason||'';
 const sourceEmail=db.prepare('SELECT body_text FROM emails WHERE conversation_id=? AND message_id=?').get(conversationId,suggestion.message_id);
 if(!sourceEmail||manualReviewQuote(sourceEmail.body_text))return null;
 if(/review_required|electrical_fault|media|video|refused|unable|takeover/.test(detail.service_followup_context?.source_review_reason||''))return null;
 if(/review_required|electrical_fault|media|video|refused|unable|takeover/.test(reason)||['refused','unable','working'].includes(detail.service_classification?.customer_feedback))return null;
 if(db.prepare("SELECT 1 FROM service_review WHERE conversation_id=? AND suggestion_id=? AND action IN ('takeover','reject','close_issue','select_issue') LIMIT 1").get(conversationId,suggestion.id))return null;
 const holds=db.prepare("SELECT payload FROM service_issue_event WHERE issue_id=? AND event_key IN ('manual_review','manual_review_response','human_review','decision')").all(issue.id);
 const step=db.prepare('SELECT * FROM service_step WHERE issue_id=? AND step_id=?').get(issue.id,decision.step.step_id);
 if(!step||!(allowSent?['drafted','sent']:['drafted']).includes(step.status)||step.draft_source_message_id!==suggestion.message_id)return null;
 const current=db.prepare("SELECT step_id FROM service_step WHERE issue_id=? AND status NOT IN ('completed','skipped','not_needed') ORDER BY ordinal LIMIT 1").get(issue.id);
 if(current?.step_id!==step.step_id)return null;
 const binding=parse(step.completion_json).source_binding;
 if(!binding||binding.record_id!==issue.record_id||binding.record_version!==issue.record_version||binding.source_digest!==decision.source_digest||!['general','in_warranty','out_of_warranty'].includes(binding.scope))return null;
 if(step.step_id!==`source-${binding.source_digest}-${step.ordinal}`||/(?:^|[-_])0*19$/.test(issue.record_id))return null;
 let reviewedRule=null;
 if(issue.record_id==='product-issue-power-018'){
  reviewedRule=require('./reviewed-breaker-rule').boundRule(issue,binding,step);
  if(!reviewedRule||decision.breaker_kind!=='builtin'||!sourceEmail||require('./reviewed-breaker-rule').unsafeBody(sourceEmail.body_text))return null;
 }
 const historySafe=reviewedRule&&!db.prepare("SELECT body_text FROM emails WHERE conversation_id=? AND direction='收'").all(conversationId).some(e=>require('./reviewed-breaker-rule').unsafeBody(e.body_text));
 if(holds.some(event=>{const p=readReviewSnapshot(parse(event.payload));if(p.reason==='electrical_fault_requires_review'&&historySafe)return false;return p.action==='takeover'||/review_required|electrical_fault|media|video|refused|unable|takeover/.test(p.reason||'');}))return null;
 const ref=db.prepare(`SELECT r.* FROM product_issue_reference r JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version WHERE r.record_id=? AND r.version=? AND r.active=1 AND r.scope_status='source_verified' AND s.sku=?`).get(issue.record_id,issue.record_version,issue.sku);
 if(!ref)return null;
 const measures=reviewedRule?.measures||sourceMeasures(ref.full_text),digest=crypto.createHash('sha256').update(issue.record_id+'\0'+issue.record_version+'\0'+measures).digest('hex').slice(0,24);
 if(!measures||digest!==binding.source_digest||!binding.source_quote||!measures.includes(binding.source_quote))return null;
 if(/refund|replacement|discount|resend|退款|补发|换货|更换|折扣/i.test(binding.source_quote+' '+step.instruction))return null;
 const warranty=detail.product_warranty?.status;
 if((warranty==='out_of_warranty'&&binding.scope==='in_warranty')||(warranty==='in_warranty'&&binding.scope==='out_of_warranty'))return null;
 return {issue,step,binding};
}
function unquotedBody(text){
 const lines=normalize(text).split('\n'),kept=[];
 for(const line of lines){
  if(/^\s*(?:On .+wrote:|[-_]{2,}\s*(?:Original Message|Forwarded message)|From:\s|发件人[：:])/i.test(line))break;
  if(!/^\s*>/.test(line))kept.push(line);
 }
 return kept.join('\n');
}
function validReviewAuthorization(db,conversationId,suggestion,detail,bound){
 const reviews=db.prepare("SELECT * FROM service_review WHERE conversation_id=? AND suggestion_id=? ORDER BY id DESC LIMIT 1").get(conversationId,suggestion.id);
 if(!reviews||reviews.action!=='approve'||suggestion.status!=='accepted')return null;
 const event=db.prepare("SELECT * FROM service_issue_event WHERE issue_id=? AND message_id=? AND event_key='human_review'").get(bound.issue.id,'human-review:'+reviews.id);
 const payload=parse(event?.payload);
 if(payload.action!=='approve'||payload.resume_case_step!==true||payload.case_step_id!==bound.step.step_id||payload.source_digest!==bound.binding.source_digest||normalize(payload.approved_text)!==normalize(suggestion.editor_text)||!normalize(payload.approved_text).includes(normalize(bound.step.instruction))||!Number.isFinite(Date.parse(payload.approved_at)))return null;
 return {review:reviews,event,payload};
}
function recordCaseDelivery(db,conversationId,messageId){
 if(!['service_issue','service_step','service_review','service_issue_event','agent_suggestions','agent_intents'].every(t=>has(db,t)))return false;
 return db.transaction(()=>{
  const email=db.prepare('SELECT * FROM emails WHERE conversation_id=? AND message_id=?').get(conversationId,messageId);
  const customer=db.prepare('SELECT email FROM conversations WHERE conversation_id=?').get(conversationId);
  if(!email||email.direction!=='发'||!['已发送','sent'].includes(email.send_status)||!customer?.email||email.to_email?.trim().toLowerCase()!==customer.email.trim().toLowerCase())return false;
  const suggestion=db.prepare(`SELECT s.*,i.message_id,i.intent_detail FROM agent_suggestions s JOIN agent_intents i ON i.id=s.agent_intent_id WHERE s.conversation_id=? ORDER BY s.id DESC LIMIT 1`).get(conversationId);
  if(!suggestion)return false;
  const detail=parse(suggestion.payload).service_snapshot||parse(suggestion.intent_detail);
  const bound=caseStepBinding(db,conversationId,suggestion,detail);
  if(!bound||bound.issue.status!=='awaiting_delivery')return false;
  const approval=validReviewAuthorization(db,conversationId,suggestion,detail,bound);
  if(!approval)return false;
  const source=db.prepare('SELECT email_time FROM emails WHERE conversation_id=? AND message_id=?').get(conversationId,suggestion.message_id);
  const sentAt=emailTimestamp(email.email_time),approvedAt=Date.parse(approval.payload.approved_at),draftAt=emailTimestamp(source?.email_time);
  const atPrecision=value=>/\d\d:\d\d:\d\d\.\d+/.test(email.email_time)?value:Math.floor(value/1000)*1000;
  if(!Number.isFinite(sentAt)||!Number.isFinite(draftAt)||sentAt<atPrecision(approvedAt)||sentAt<atPrecision(draftAt)||!unquotedBody(email.body_text).includes(normalize(approval.payload.approved_text)))return false;
  const latest=latestInbound(db,conversationId);
  if(latest&&latest.message_id!==suggestion.message_id)return false;
  db.prepare("UPDATE service_step SET status='sent',sent_message_id=? WHERE issue_id=? AND step_id=? AND status='drafted'").run(messageId,bound.issue.id,bound.step.step_id);
  db.prepare("UPDATE service_issue SET status='open' WHERE id=?").run(bound.issue.id);
  db.prepare("INSERT OR IGNORE INTO service_issue_event(issue_id,message_id,event_key,payload) VALUES(?,?,'case_step_delivery',?)").run(bound.issue.id,messageId,JSON.stringify({case_step_id:bound.step.step_id,source_digest:bound.binding.source_digest,review_id:approval.review.id}));
  return true;
 })();
}
module.exports={caseStepBinding,validReviewAuthorization,recordCaseDelivery,unquotedBody,emailTimestamp};
