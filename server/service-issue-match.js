// Read-only audit of persisted issue binding. Never approves a plan or infers a match.
const has=(db,name)=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);
const digest=values=>require('crypto').createHash('sha256').update(values.map(v=>v==null?'':String(v)).join('\0')).digest('hex');
const keys=['记录ID','产品域','一级分类','二级分类','所属系列','适用SKU列表','SKU范围原文','问题类型','问题详情','处理措施（完整原文）','处理渠道','待确认事项','原sheet','原行号'];
function fields(text){
 const value={};let key='';
 for(const line of (text||'').split(/\r?\n/)){
  const found=keys.find(k=>line.startsWith(k+': ')||line===k+':');
  if(found){key=found;value[key]=line.slice(found.length+1).trim();}
  else if(key)value[key]+='\n'+line;
 }
 return value;
}
function readIssueMatches(db,conversationId,issues,classification){
 if(!has(db,'product_issue_reference')||!has(db,'product_issue_sku'))return [];
 const hasBody=db.prepare('PRAGMA table_info(emails)').all().some(c=>c.name==='body_text');
 return issues.map(issue=>{
  const ref=db.prepare('SELECT * FROM product_issue_reference WHERE record_id=? AND version=?').get(issue.record_id,issue.record_version);
  const bound=ref&&db.prepare('SELECT 1 FROM product_issue_sku WHERE record_id=? AND version=? AND sku=?').get(ref.record_id,ref.version,issue.sku);
  const status=!ref?'missing_reference':!ref.active?'inactive':!bound?'scope_mismatch':ref.scope_status!=='source_verified'?'scope_unverified':'matched';
  const request=has(db,'service_issue_request')?db.prepare('SELECT message_id,description FROM service_issue_request WHERE conversation_id=? AND issue_id=? ORDER BY id LIMIT 1').get(conversationId,issue.id):null;
  const mail=request&&hasBody?db.prepare('SELECT body_text FROM emails WHERE conversation_id=? AND message_id=?').get(conversationId,request.message_id):null;
  const f=fields(ref?.full_text),sheet=f['原sheet']||'',rawRow=f['原行号']||'';
  const row=/^[1-9]\d*$/.test(rawRow)?Number(rawRow):null;
  let taxonomy={status:'unmapped',consistency:'unknown'};
  if(status==='matched'&&has(db,'product_issue_taxonomy')&&has(db,'problem_taxonomy')){
   const m=db.prepare('SELECT * FROM product_issue_taxonomy WHERE record_id=? AND record_version=?').get(ref.record_id,ref.version);
   if(m&&m.reference_hash===digest([ref.issue_type,ref.full_text,ref.source_file])){
    const parent=db.prepare('SELECT * FROM problem_taxonomy WHERE code=? AND active=1 AND level=1').get(m.category_code);
    const child=db.prepare('SELECT * FROM problem_taxonomy WHERE code=? AND active=1 AND level=2').get(m.subcategory_code);
    if(parent&&child&&child.parent_code===parent.code&&m.taxonomy_hash===digest([parent.code,parent.label_zh,parent.source_sheet,parent.source_row,child.code,child.parent_code,child.label_zh,child.source_sheet,child.source_row]))
     taxonomy={status:'mapped',parent:{code:parent.code,label:parent.label_zh},child:{code:child.code,label:child.label_zh},consistency:!classification?.child?.code?'unknown':classification.child.code===child.code?'same':'different'};
   }
  }else if(status==='matched'&&sheet&&row&&has(db,'problem_taxonomy')){
   const label=sheet+'-'+ref.issue_type+'-'+(f['问题详情']||'');
   const rows=db.prepare('SELECT code,parent_code,label_zh FROM problem_taxonomy WHERE level=2 AND active=1 AND source_sheet=? AND source_row=? AND label_zh=?').all(sheet,row,label);
   if(rows.length===1){
    const child=rows[0],parent=db.prepare('SELECT code,label_zh FROM problem_taxonomy WHERE level=1 AND active=1 AND code=? AND label_zh=?').get(child.parent_code,sheet+'-'+ref.issue_type);
    if(parent)taxonomy={status:'mapped',parent:{code:parent.code,label:parent.label_zh},child:{code:child.code,label:child.label_zh},
     consistency:!classification?.child?.code?'unknown':classification.child.code===child.code?'same':'different'};
   }
  }
  const plan=issue.plan_id&&has(db,'troubleshooting_plan')?db.prepare('SELECT plan_id,version,source_file,source_quote,steps_json,coverage,review_status,active FROM troubleshooting_plan WHERE plan_id=? AND version=? AND record_id=? AND record_version=?').get(issue.plan_id,issue.plan_version,issue.record_id,issue.record_version):null;
  let planSteps=[];try{planSteps=JSON.parse(plan?.steps_json||'[]');}catch(_){}
  return {issue_id:issue.id,is_current:!!issue.is_current,record_id:issue.record_id,record_version:issue.record_version,sku:issue.sku,
   status,issue_type:ref?.issue_type||'',original_question:f['问题详情']||'',customer_text:mail?.body_text||'',customer_summary:request?.description||'',
   original_answer:f['处理措施（完整原文）']||'',source_text:ref?.full_text||'',
   plan:plan?{plan_id:plan.plan_id,version:plan.version,source_file:plan.source_file,source_quote:plan.source_quote,coverage:plan.coverage,review_status:plan.review_status,active:!!plan.active,steps:planSteps}:null,
   source:{file:ref?.source_file||'',sheet,row},taxonomy,review_status:ref?.review_status||'unknown',
   basis:status==='matched'?'已保存的问题记录选择；该版本存在，SKU适用范围已核对。语义是否正确仍需对照客户原文审核。':'记录版本或SKU适用性未通过核对，不能视为有效匹配。'};
 });
}
module.exports={readIssueMatches};
