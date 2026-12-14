const crypto=require('crypto');
const {readReviewSnapshot}=require('./legacy-review');
const {manualReviewQuote}=require('./manual-review');
const hash=value=>crypto.createHash('sha256').update(JSON.stringify(value)).digest('hex');
const parse=value=>{try{return readReviewSnapshot(JSON.parse(value||'{}'));}catch(_){return {};}};
const has=(db,name)=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);
const {readIssueMatches}=require('./service-issue-match');
const {readOrderItems}=require('./order-items-view');
const {splitReply,labelsZh}=require('../frontend/reply-format');
const {caseStepBinding,validReviewAuthorization}=require('./service-step-delivery');
const {latestInbound}=require('./latest-inbound');

function savedIntent(row,detail,summary=detail.problem_label_zh){
 const confidence=row.confidence;
 return {intent:row.intent,intent_summary:typeof summary==='string'?summary:'',
  intent_confidence:Number.isFinite(confidence)&&confidence>0&&confidence<=1?confidence:null};
}

function readBaseCard(db,conversationId,latest,latestIntent){
 if(!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(conversationId))throw Error('not_found');
 const suggestion=db.prepare(`SELECT s.*,i.intent,i.message_id,i.intent_detail,i.problem_category_code AS intent_problem_category_code,i.problem_subcategory_code AS intent_problem_subcategory_code FROM agent_suggestions s
  JOIN agent_intents i ON i.id=s.agent_intent_id WHERE s.conversation_id=? ORDER BY s.id DESC LIMIT 1`).get(conversationId);

 const latestDetail=parse(latestIntent?.intent_detail)||{};
 if(['marketing_closed','marketing_review','marketing_no_action'].includes(latestDetail.service_stage)){
  return {conversation_id:conversationId,status:'no_draft',...savedIntent(latestIntent,latestDetail),
   stage:latestDetail.service_stage,route_reason:latestDetail.service_stage,order_required:false,
   draft:'',evidence:[],issues:[],steps:[]};
 }
 const followup=latestDetail.service_followup||{};
 if(latestDetail.service_stage==='manual_review'&&followup.requires_human_review===true&&followup.customer_reply_required===false){
  const selected=latestDetail.service_order_context?.selected_item;
  const catalogProduct=latestDetail.service_product_context?.status==='found'?latestDetail.service_product_context:null;
  const sku=selected?.sku||catalogProduct?.sku||'';
  const supplied=Array.isArray(latestDetail.order_ids)?latestDetail.order_ids:[];
  const orderValues=[...new Set([selected?.order_id,...supplied].filter(v=>typeof v==='string'&&v.trim()).map(v=>v.trim()))];
  const actual=selected?.item_id&&has(db,'order_item')?db.prepare('SELECT * FROM order_item WHERE id=? AND conversation_id=? AND active=1').get(selected.item_id,conversationId):null;
  const verified=!!actual&&latestDetail.service_order_context?.status==='found'&&actual.order_id===selected?.order_id&&(!selected?.sku||actual.sku===selected.sku);
  const orderProduct=verified?actual:(selected||null);
  return {conversation_id:conversationId,status:'internal_review',...savedIntent(latestIntent,latestDetail),
   stage:'manual_review',route_reason:latestDetail.service_review_reason||latestDetail.service_stage_proposal?.reason||'',
   identity:{sku:{present:!!sku,value:sku},order:{present:!!orderValues.length,values:orderValues,verified,applies_to_current_product:verified}},
   product:orderProduct||catalogProduct||null,order_product:orderProduct,
   suggested_actions_zh:latestDetail.suggested_actions_zh||[],classification:latestDetail.service_classification||{},
   diagnostic_followup:followup,manual_reply:latestDetail.manual_reply||{},draft:'',evidence:[],issues:[],steps:[]};
 }
 if(!suggestion){
  const empty={conversation_id:conversationId,status:'no_draft',evidence:[],issues:[],steps:[]};
  const intent=db.prepare('SELECT * FROM agent_intents WHERE conversation_id=? ORDER BY id DESC LIMIT 1').get(conversationId);
  if(!intent)return empty;
  const detail=parse(intent.intent_detail)||{};
  return {...empty,...savedIntent(intent,detail),stale:!!latest&&latest.message_id!==intent.message_id,
   classification:detail.service_classification||{},stage:detail.service_stage||detail.service_stage_proposal?.stage||'',
   measures_context:detail.service_measures_context||{}};
 }
 const intent=db.prepare('SELECT * FROM agent_intents WHERE id=?').get(suggestion.agent_intent_id);
 const payload=parse(suggestion.payload),intentDetail=parse(suggestion.intent_detail)||{},detail=payload.service_snapshot||intentDetail;
 const latestMeasure=latestDetail.service_measures_context;
 const issues=has(db,'service_issue')?db.prepare(`SELECT i.*,o.sku,o.order_id FROM service_issue i JOIN order_item o ON o.id=i.order_item_id WHERE i.conversation_id=? ORDER BY i.is_current DESC,i.id`).all(conversationId):[];
 const steps=has(db,'service_step')?db.prepare('SELECT s.* FROM service_step s JOIN service_issue i ON i.id=s.issue_id WHERE i.conversation_id=? ORDER BY s.issue_id,s.ordinal').all(conversationId):[];
 const selected=detail.service_order_context?.selected_item;
 const category=code=>{const row=code&&has(db,'problem_taxonomy')?db.prepare('SELECT code,parent_code,label_zh FROM problem_taxonomy WHERE code=? AND active=1').get(code):null;return {code:code||'',label:row?.label_zh||'',parent_code:row?.parent_code||'',matched:!!row};};
 const child=category(detail.problem_subcategory_code||suggestion.problem_subcategory_code||suggestion.intent_problem_subcategory_code);
 const parent=category(child.parent_code||detail.problem_category_code||suggestion.problem_category_code||suggestion.intent_problem_category_code);
 const issueMatches=readIssueMatches(db,conversationId,issues,{parent,child});
 const unmatchedRequests=has(db,'service_issue_request')?db.prepare('SELECT message_id,sku,description,record_id FROM service_issue_request WHERE conversation_id=? AND issue_id IS NULL ORDER BY id').all(conversationId):[];
 const catalogProduct=detail.service_product_context?.status==='found'?detail.service_product_context:null;
 const publicPurchase=detail.service_classification?.request_purpose==='purchase'&&suggestion.intent==='A'&&!detail.service_classification?.order_request_guard&&detail.service_stage!=='awaiting_order';
 const currentProduct=publicPurchase?catalogProduct:(selected||catalogProduct);
 const sku=currentProduct?.sku||'';
 const effectiveMissing=(detail.service_classification?.missing_slots||[]).filter(slot=>!(slot==='product'&&publicPurchase&&catalogProduct&&['ready','unavailable'].includes(detail.knowledge_result?.purchase_result?.status)));
 // Older snapshots omitted supplied IDs. Recover only from this suggestion's
 // source mail, never the conversation's latest mail or another order item.
 const sourceEmail=db.prepare('PRAGMA table_info(emails)').all().some(c=>c.name==='order_ids')?
  db.prepare("SELECT order_ids FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'").get(conversationId,suggestion.message_id):null;
 const supplied=Array.isArray(detail.order_ids)?detail.order_ids:(sourceEmail?.order_ids||'').split(/[,，\s]+/);
 const orderValues=[...new Set([selected?.order_id,...supplied].filter(v=>typeof v==='string'&&v.trim()).map(v=>v.trim()))];
 const actual=selected?.item_id&&has(db,'order_item')?db.prepare('SELECT * FROM order_item WHERE id=? AND conversation_id=?').get(selected.item_id,conversationId):null;
 const orderVerified=!!actual&&detail.service_order_context?.status==='found'&&actual.order_id===selected?.order_id;
 const product=actual?.sku&&has(db,'product')?db.prepare('SELECT source_version FROM product WHERE sku=?').get(actual.sku):null;
 const evidence=(detail.knowledge_result?.evidence||detail.rag_evidence||[]).map(e=>({...e}));
 const knowledge=[];
 for(const e of evidence){
  if(e.source_type==='structured_plan'&&has(db,'troubleshooting_plan')){
   const rows=db.prepare(`SELECT p.active AS plan_active,p.review_status,p.coverage,
    r.active AS reference_active,r.scope_status,s.sku FROM troubleshooting_plan p
    JOIN product_issue_reference r ON r.record_id=p.record_id AND r.version=p.record_version
    LEFT JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version
    WHERE p.plan_id=? AND p.version=? ORDER BY s.sku`).all(e.canonical_id,e.version);
   const confirmed=publicPurchase?catalogProduct?.sku:(actual?.sku||selected?.sku||catalogProduct?.sku);
   e.current_version_valid=rows.some(p=>p.plan_active&&p.reference_active&&p.scope_status==='source_verified'
    &&p.sku===confirmed&&(p.review_status==='approved'||(p.review_status==='source_verified'&&p.coverage==='initial_check')));
   knowledge.push(rows);
  }else if(e.source_type==='product_issue_reference'&&has(db,'product_issue_reference')&&has(db,'product_issue_sku')){
   const rows=db.prepare(`SELECT r.active,r.scope_status,r.review_status,s.sku FROM product_issue_reference r
    JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version
    WHERE r.record_id=? AND r.version=? ORDER BY s.sku`).all(e.canonical_id,e.version);
   e.current_version_valid=rows.some(r=>r.active&&r.scope_status==='source_verified'&&r.sku===(publicPurchase?catalogProduct?.sku:(actual?.sku||selected?.sku||catalogProduct?.sku)));
   knowledge.push(rows);
  }else if(e.source_type==='product_table'&&has(db,'product')){
   const p=db.prepare('SELECT active,source_version FROM product WHERE sku=?').get(e.canonical_id);
   e.current_version_valid=!!p?.active&&p.source_version===e.version;knowledge.push(p||null);
  }else if(e.source_type==='return_pdf_policy_rule'&&has(db,'return_pdf_policy_rule')){
   const rule=db.prepare('SELECT source_sha256,source_page FROM return_pdf_policy_rule WHERE rule_id=?').get(e.canonical_id);
   e.current_version_valid=!!rule&&rule.source_sha256===e.version&&rule.source_page===e.locator?.page;knowledge.push(rule||null);
  }else if(e.source_type==='reviewed_business_rule'){
   const rule=require('./reviewed-breaker-rule').loadRule();
   e.current_version_valid=!!rule.enabled&&e.canonical_id===rule.id&&e.version===rule.version&&rule.sku_ids.includes(actual?.sku||selected?.sku||'');
   knowledge.push({id:rule.id,version:rule.version,enabled:rule.enabled});
  }else if(e.source_type==='catalog_index'){
   e.current_version_valid=null;e.freshness_status='retrieved_snapshot_unverified';
  }else e.current_version_valid=null; // Snapshot only; do not invent a live PG version check.
 }
 const review=has(db,'service_review')?db.prepare('SELECT id,action,reviewed_by,reason,created_at FROM service_review WHERE conversation_id=? AND suggestion_id=? ORDER BY id DESC LIMIT 1').get(conversationId,suggestion.id):null;
 const selection=has(db,'service_review')?db.prepare("SELECT coalesce(max(id),0) AS revision FROM service_review WHERE conversation_id=? AND action='select_issue'").get(conversationId).revision:0;
 const reviewHistory=has(db,'service_review')?db.prepare('SELECT id,suggestion_id,action,reviewed_by,reason,created_at FROM service_review WHERE conversation_id=? ORDER BY id DESC LIMIT 30').all(conversationId):[];
 const version=hash({suggestion,latest,issues,steps,actual,product,knowledge,review,selection,issueMatches,unmatchedRequests});
 let stage=detail.service_stage||detail.service_stage_proposal?.stage||'unknown';
 let routeReason=detail.service_review_reason||detail.service_stage_proposal?.reason||'';
 const bound=caseStepBinding(db,conversationId,suggestion,detail,{allowSent:true});
 const authorization=bound&&validReviewAuthorization(db,conversationId,suggestion,detail,bound);
 if(authorization&&bound.issue.status==='awaiting_delivery'&&bound.step.status==='drafted'){
  stage='awaiting_delivery';routeReason='approved_step_awaiting_delivery';
 }else if(authorization&&bound.issue.status==='open'&&bound.step.status==='sent'){
  stage='troubleshooting';routeReason='awaiting_step_feedback';
 }
 const stored=splitReply(suggestion.payload),formatted=splitReply(suggestion.editor_text||stored.text);
 const internalLabels=[...(Array.isArray(detail.internal_reply_labels)?detail.internal_reply_labels:[]),...stored.labels,...formatted.labels];
 return {conversation_id:conversationId,suggestion_id:suggestion.id,version,status:suggestion.status,
  stale:!!latest&&latest.message_id!==suggestion.message_id,...savedIntent(intent,detail,detail.problem_label_zh||intentDetail.problem_label_zh),
  sub_intent:detail.sub_intent||null,
  image_order_revision:detail.image_order_revision||0,
  stage,
  route_reason:routeReason,
  classification:detail.service_classification||{},missing_slots:effectiveMissing,
  taxonomy:{parent,child,source:detail.taxonomy_source||''},
  issue_matches:issueMatches,unmatched_requests:unmatchedRequests,
  identity:{sku:{present:!!sku,value:sku},order:{present:!!orderValues.length,values:orderValues,verified:orderVerified,
   applies_to_current_product:orderVerified&&(!publicPurchase||!!catalogProduct&&selected?.sku===catalogProduct.sku)}},
  product:publicPurchase?catalogProduct:(actual||selected||catalogProduct||null),order_product:actual||selected||null,
  order_required:publicPurchase||detail.manual_reply?.status?false:undefined,warranty:detail.product_warranty||{},issues,steps,evidence,
  citation_check:detail.citation_check||{},draft:formatted.text,draft_metadata:labelsZh(internalLabels),
  internal_analysis:Object.keys(detail.internal_analysis||{}).length?detail.internal_analysis:stored.analysis,
  suggested_actions_zh:detail.suggested_actions_zh?.length?detail.suggested_actions_zh:stored.actions,
  ...(detail.business_decision?.action_plan ? {action_plan:detail.business_decision.action_plan} : {}),
  retrieval:{mode:evidence.length?'saved_evidence':issueMatches.length?'bound_knowledge':'none',fresh_search:false,
   status:detail.knowledge_result?.status||detail.rag_status||'not_run',query:detail.knowledge_request||{},diagnostics:detail.knowledge_result?.diagnostics||{},template_result:detail.knowledge_result?.template_result||null,
   explanation:evidence.length?'展示已保存的知识证据；不代表本次刷新重新检索。':issueMatches.length?'本轮未保存新召回片段；展示当前事项已绑定的汇总表和方案，等待反馈不等于没有知识。':'未保存知识证据或有效问题绑定。'},
  measures_context:latestMeasure?.mode==='shadow'?latestMeasure:detail.service_measures_context||{},
  diagnostic_followup:detail.service_followup||{},
  manual_reply:detail.manual_reply||{},
  customer_statement_context:detail.customer_statement_context||{},
  timings:detail.stage_timings||{},
  review:review?{...review,status:review.action}:null,
  review_history:reviewHistory,
  requires_regeneration:selection>(detail.service_review_revision||0),
  identity_assurance:'operator_supplied',production_financial_approval:false};
}

function readCard(db,conversationId){
 const latest=latestInbound(db,conversationId);
 const latestIntent=latest&&db.prepare('SELECT * FROM agent_intents WHERE conversation_id=? AND message_id=?').get(conversationId,latest.message_id);
 const card=readBaseCard(db,conversationId,latest,latestIntent);
 // A missed Python handoff must not leave an inherited powered-step draft adoptable.
 // An explicitly rewritten manual reply can still use the existing approval/send flow.
 if(card.suggestion_id&&card.steps?.some(step=>!['completed','not_needed','skipped'].includes(step.status))&&manualReviewQuote(latest?.body_text)){
  const reviewEvent=card.review&&has(db,'service_issue_event')?db.prepare("SELECT payload FROM service_issue_event WHERE event_key='human_review' AND message_id=? ORDER BY id DESC LIMIT 1").get('human-review:'+card.review.id):null;
  const approval=reviewEvent?parse(reviewEvent.payload):{};
  const manualReply=card.review?.action==='approve'&&approval.resume_case_step===false&&approval.approved_text===card.draft;
  card.stage='manual_review';card.route_reason='review_required';
  card.diagnostic_followup={kind:'internal_review',requires_human_review:true,customer_reply_required:false};
  if(!manualReply)card.draft='';
 }
 if (card.diagnostic_followup?.kind==='replacement_acknowledgement' &&
     latestIntent && (card.status==='internal_review' || (card.status==='pending' && card.suggestion_id)) &&
     !card.stale && !card.requires_regeneration) {
  const plan=db.prepare(`SELECT id,payload FROM agent_suggestions
    WHERE agent_intent_id=? AND conversation_id=? AND suggestion_type='return_plan' AND status='pending'
    ORDER BY id DESC LIMIT 1`).get(latestIntent.id,conversationId);
  if(plan){
   const data=parse(plan.payload)||{};
   if(data.action_type==='replace')card.pending_replacement_plan={id:plan.id,sku:data.product_sku||'',
    product_name:data.product_name||'',warranty_status:data.warranty_status||'',
    quantity:Number.isSafeInteger(data.replacement_quantity)&&data.replacement_quantity>0?data.replacement_quantity:null,
    quantity_basis:data.replacement_quantity_basis||null};
  }
 }
 const connectorPlan=card.diagnostic_followup?.pending_replacement_plan;
 if(card.diagnostic_followup?.kind==='verified_connector_resend' && connectorPlan && !card.stale && !card.requires_regeneration)
  card.pending_replacement_plan={...connectorPlan,id:null};
 const spotlightPlan=card.diagnostic_followup?.pending_replacement_plan;
 if(card.status==='internal_review' && card.diagnostic_followup?.kind==='spotlight_checks_completed_return_review' && spotlightPlan)
  card.pending_replacement_plan={...spotlightPlan,id:null,plan_only:true};
 const orders=parse(latestIntent?.intent_detail)?.order_ids;
 card.intent_order_ids=Array.isArray(orders)?[...new Set(orders.filter(id=>typeof id==='string'&&id.trim()).map(id=>id.trim()))]:[];
 card.customer_images=has(db,'attachments')?db.prepare(`SELECT a.id,a.filename,e.message_id,e.email_time
  FROM attachments a JOIN emails e ON e.message_id=a.email_id
  WHERE e.conversation_id=? AND e.direction='收' AND a.mime_type LIKE 'image/%'
  ORDER BY e.email_time DESC,a.id DESC LIMIT 50`).all(conversationId):[];
 card.order_items=readOrderItems(db,conversationId);
 card.order_item_sync=has(db,'order_item_sync')?db.prepare(`SELECT order_id,status,item_count,error_code,synced_at
  FROM order_item_sync WHERE conversation_id=? ORDER BY order_id`).all(conversationId):[];
 const imageOrders=require('./image-order-view').readImageOrders(db,conversationId);
 if(!imageOrders.length)return card;
 const independent=card.order_required===false||(card.stage==='knowledge_reply'&&card.classification?.request_purpose==='product_question'&&!card.classification?.order_request_guard);
 const hold=!independent&&imageOrders.some(b=>b.status==='needs_review'||b.status==='pending'&&!card.identity?.order?.present);
 const rawRevision=imageOrders.reduce((n,b)=>n+b.version,0);
 const factRevision=Math.max(0,...imageOrders.filter(b=>['verified','needs_review'].includes(b.status)).map(b=>b.fact_revision||rawRevision));
 const changed=!independent&&factRevision>(card.image_order_revision||0);
 return {...card,image_orders:imageOrders,image_order_hold:hold,
  version:hash({base:card.version,images:imageOrders.map(({message_id,status,version})=>({message_id,status,version}))}),
  requires_regeneration:!!card.requires_regeneration||hold||changed};
}

function readEvidence(db,conversationId,evidenceId){
 const card=readCard(db,conversationId);
 const evidence=card.evidence.find(e=>e.evidence_id===evidenceId);
 if(!evidence)throw Error('not_found');
 return {evidence_id:evidence.evidence_id,document_title:evidence.document_title,version:evidence.version,
  locator:evidence.locator||{},supported_quote:evidence.supported_quote||evidence.text||'',
  language:evidence.language,scope_status:evidence.scope_status,current_version_valid:evidence.current_version_valid,
  freshness_status:evidence.freshness_status||''};
}

function reviewCard(db,conversationId,input,manualAttachment=null){
 const actor=String(input.reviewed_by||'').trim(),reason=String(input.reason||'').trim();
 if(!actor)throw Error('reviewer_required');
 if(actor.length>100||!reason||reason.length>4000)throw Error('reason_required_or_too_long');
 const actions=['approve','reject','takeover','close_issue','confirm_step','select_issue'];
 if(!actions.includes(input.action))throw Error('invalid_action');
 const requestHash=hash(input),key=String(input.request_id||requestHash);
 if(key.length>150)throw Error('invalid_request_key');
 return db.transaction(()=>{
  const old=db.prepare('SELECT request_hash FROM service_review WHERE conversation_id=? AND request_key=?').get(conversationId,key);
  if(old){if(old.request_hash!==requestHash)throw Error('idempotency_conflict');return readCard(db,conversationId);}
  const card=readCard(db,conversationId);
  if(card.suggestion_id!==Number(input.suggestion_id)||card.version!==input.expected_version)throw Error('version_conflict');
  if(card.stale)throw Error('draft_stale');
  const current=card.issues.find(i=>i.is_current);let eventIssue=current,approvalBinding=null,approvedText=null;
  if(input.action==='approve'){
   if(manualAttachment&&manualAttachment.sku!==card.manual_reply?.attachment_sku)throw Error('manual_attachment_sku_mismatch');
   if(card.requires_regeneration)throw Error('draft_stale');
   if(card.evidence.some(e=>e.current_version_valid===false))throw Error('knowledge_version_changed');
   const text=splitReply(String(input.editor_text??card.draft)).text;
   if(!text||text.length>20000)throw Error('invalid_draft');
   const cited=[...text.matchAll(/\[(\d+)\]/g)].map(m=>Number(m[1]));
   if(cited.some(n=>n<1||n>card.evidence.length))throw Error('invalid_citation');
   const suggestion=db.prepare(`SELECT s.*,i.message_id,i.intent_detail FROM agent_suggestions s JOIN agent_intents i ON i.id=s.agent_intent_id WHERE s.id=?`).get(card.suggestion_id);
   const detail=parse(suggestion.payload).service_snapshot||parse(suggestion.intent_detail);
   const eligible=caseStepBinding(db,conversationId,suggestion,detail);
   approvedText=text;
   if(eligible&&text.includes(eligible.step.instruction)){
    approvalBinding=eligible;
    db.prepare("UPDATE service_issue SET status='awaiting_delivery' WHERE id=?").run(eligible.issue.id);
   }else if(current?.status==='awaiting_delivery')db.prepare("UPDATE service_issue SET status='manual_review' WHERE id=?").run(current.id);
   db.prepare("UPDATE agent_suggestions SET status='accepted',editor_text=?,reviewed_by=?,reviewed_at=datetime('now') WHERE id=?").run(text,actor,card.suggestion_id);
  }else if(input.action==='reject'){
   db.prepare("UPDATE agent_suggestions SET status='rejected',reviewed_by=?,reject_reason=?,reviewed_at=datetime('now') WHERE id=?").run(actor,reason,card.suggestion_id);
  }else if(input.action==='takeover'){
   if(current)db.prepare("UPDATE service_issue SET status='manual_review' WHERE id=?").run(current.id);
  }else if(input.action==='close_issue'){
   if(!current)throw Error('no_current_issue');
   db.prepare("UPDATE service_issue SET status='closed',is_current=0 WHERE id=?").run(current.id);
  }else if(input.action==='confirm_step'){
   if(!current)throw Error('no_current_issue');
   const step=card.steps.find(s=>s.issue_id===current.id&&s.step_id===input.step_id);
   if(!step)throw Error('step_not_found');
   db.prepare("UPDATE service_step SET status='completed',result_quote=?,completed_message_id=? WHERE issue_id=? AND step_id=?").run(reason,'human-review:'+key,current.id,step.step_id);
  }else if(input.action==='select_issue'){
   const target=db.prepare(`SELECT i.* FROM service_issue i JOIN order_item o ON o.id=i.order_item_id
    WHERE i.id=? AND i.conversation_id=? AND o.active=1 AND i.status NOT IN ('closed','resolved')`).get(Number(input.issue_id),conversationId);
   if(!target)throw Error('issue_not_found');
   db.prepare('UPDATE service_issue SET is_current=0 WHERE conversation_id=?').run(conversationId);
   db.prepare('UPDATE service_issue SET is_current=1 WHERE id=?').run(target.id);eventIssue=target;
   db.prepare("UPDATE agent_suggestions SET status='pending' WHERE id=?").run(card.suggestion_id);
  }
  const review=db.prepare(`INSERT INTO service_review(conversation_id,suggestion_id,request_key,request_hash,action,reviewed_by,reason,previous_version)
    VALUES(?,?,?,?,?,?,?,?)`).run(conversationId,card.suggestion_id,key,requestHash,input.action,actor,reason,card.version);
  if(input.action==='approve'&&manualAttachment){
   const bound=db.prepare(`INSERT INTO manual_attachment_approval(suggestion_id,review_id,preview_id,sku,sha256,approved_text)
    VALUES(?,?,?,?,?,?) ON CONFLICT(suggestion_id) DO UPDATE SET
    review_id=excluded.review_id,preview_id=excluded.preview_id,sku=excluded.sku,
    sha256=excluded.sha256,approved_text=excluded.approved_text
    WHERE manual_attachment_approval.state='ready'`).run(card.suggestion_id,review.lastInsertRowid,
     manualAttachment.id,manualAttachment.sku,manualAttachment.sha256,approvedText);
   if(!bound.changes)throw Error('manual_attachment_already_reserved');
  }
  if(eventIssue)db.prepare('INSERT INTO service_issue_event(issue_id,message_id,event_key,payload) VALUES(?,?,?,?)').run(eventIssue.id,'human-review:'+review.lastInsertRowid,'human_review',JSON.stringify({action:input.action,actor,reason,step_id:input.step_id,previous_issue_id:current?.id,
   ...(input.action==='approve'?{resume_case_step:!!approvalBinding,approved_text:approvedText,approved_at:new Date().toISOString(),...(approvalBinding?{case_step_id:approvalBinding.step.step_id,source_digest:approvalBinding.binding.source_digest}:{})}:{})}));
  return readCard(db,conversationId);
 })();
}
module.exports={readCard,readEvidence,reviewCard};
