const {Router} = require('express');
const {createHash} = require('node:crypto');
const {unquotedBody,emailTimestamp} = require('./service-step-delivery');
const {extractOrderIds} = require('./order-id');
const {readCaseNotes}=require('./after-sales-notes');
const replacementShippingRequest = require('node:fs').readFileSync(
  require('node:path').join(__dirname, '../agent/knowledge/replacement_shipping_request.txt'), 'utf8'
).trim();

const schema = `
  CREATE TABLE IF NOT EXISTS return_approvals (
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    request_key TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    PRIMARY KEY(conversation_id,request_key)
  );
`;
const text = value => typeof value === 'string' ? value.trim() : '';
const bounded = (value,max) => value.length > 0 && value.length <= max;
const normalize = value => text(value).toLowerCase().replace(/[^\p{L}\p{N}]+/gu,'');
const missingReturnBuyerDetails = approval => approval.kind === 'return' &&
  ['receiver','address1','city','phone'].some(field=>!bounded(text(approval.address?.[field]),250));
const decision = (row,includeNotes=true) => {
  if (!row) return null;
  const {payload,...metadata} = row;
  const {case_notes:notes,...plan}=JSON.parse(payload);
  return {...metadata,...plan,...(includeNotes && plan.refund ? notes : {})};
};

const approvalSubmission = payload => {
  const {case_notes,...submission}=JSON.parse(payload);
  return JSON.stringify(submission);
};

function customerChoiceClauses(body) {
  return unquotedBody(body).replace(/"[^"\n]*"|“[^”\n]*”|`[^`\n]*`/g,'')
    .replace(/(^|[\s([{])'[^'\n]+'(?=$|[\s)\]},.!?])/g,'$1')
    .split(/(?<=[.!?。！？])\s*|\n+/);
}

function customerChoiceChanged(body, approval) {
  const allowed = new Set([approval.kind === 'exchange' ? 'replacement' : 'return']);
  if (approval.kind === 'return' && approval.refund) allowed.add('refund');
  const negated = prefix => /\b(?:not|never|don['’]t|didn['’]t|won['’]t|no need to|no longer want to)\b[^,;]*$|(?:不要|别|不必)[^，；]*$/i.test(prefix);
  const classify = word => /refund|退款/i.test(word) ? 'refund' : /replac|exchang|换货|更换|补发/i.test(word) ? 'replacement' : 'return';
  // Match the same explicit choices used by the Python intake, with quoted,
  // conditional and negated statements excluded before interpreting a change.
  for (const clause of customerChoiceClauses(body)) {
    if (!clause.trim() || /[?？]|\b(?:if|unless|whether|otherwise|in case)\b|如果|假如|是否|能否/i.test(clause)) continue;
    if (/^\s*(?:no thanks|no thank you)[.!\s]*$/i.test(clause) || /\b(?:decided|prefer) to keep (?:it|the item)\b|不继续|决定保留/i.test(clause)) return true;
    const declined = clause.match(/\b(?:i|we)\s+(?:no longer (?:want|need)|do not (?:want|need|wish)|don['’]t (?:want|need|wish))\s+(?:to\s+)?(?:(?:a|the|my)\s+)?(proceed|return|exchange|replacement|refund)\b|(?:我|我们)?(?:不想|不再需要|不需要)(退货|换货|退款|更换|补发)/i);
    if (declined && ((declined[1] || '').toLowerCase() === 'proceed' || allowed.has(classify(declined[1] || declined[2])))) return true;
    const refusedExecution=clause.match(/\b(?:do not|don['’]t)\s+(?:send|provide|issue|process)\s+(?:(?:me|us)\s+)?(?:(?:a|the|my)\s+)?(replacement|exchange|refund|return)\b/i);
    if (refusedExecution && allowed.has(classify(refusedExecution[1]))) return true;
    for (const match of clause.matchAll(/\b(?:cancel(?:l?ed)?|withdraw|stop)\s+(?:(?:my|our|the|this|that|a)\s+)?(return|refund|exchange|replacement|request)\b|(?:取消|撤回|停止)(?:这次|本次|我的|该)?(退货|换货|退款|补发|更换|请求|申请)/gi)) {
      const target=match[1] || match[2];
      if (!negated(clause.slice(0,match.index)) && (/request|请求|申请/i.test(target) || allowed.has(classify(target)))) return true;
    }
    const choices = [
      ['refund',/\b(?:prefer|want|choose|accept|would like|please (?:issue|process))\s+(?:a |the )?(?:full |partial )?refund\b|\bplease refund\b|选择退款|我想退款/gi],
      ['return',/\b(?:i am returning|i will return|i['’]ll return|i (?:want|would like|prefer) to return)\b|我(?:要|选择|决定)退货/gi],
      ['replacement',/\b(?:accept|choose|prefer|would like|want|please (?:send|provide))\s+(?:me\s+)?(?:a |an |the )?(?:replacement|exchange)\b|\bplease (?:replace|exchange)\b|我(?:想|要|选择|确认)(?:换货|更换)|同意换货|请补发/gi],
    ];
    for (const [choice,pattern] of choices) {
      if (!allowed.has(choice) && [...clause.matchAll(pattern)].some(match=>!negated(clause.slice(0,match.index)))) return true;
    }
  }
  return false;
}

function customerConfirmationChanged(db, conversationId, approval) {
  const messages=db.prepare("SELECT rowid AS source_rowid,* FROM emails WHERE conversation_id=? AND direction='收'").all(conversationId);
  const confirmation=messages.find(row=>row.message_id===approval.customer_confirmation_message_id);
  if (!confirmation) return true;
  const confirmedAt=emailTimestamp(confirmation.email_time);
  const knownItems=db.prepare('SELECT id,sku,seller_sku FROM order_item WHERE conversation_id=? AND active=1').all(conversationId);
  for (const message of messages) {
    const receivedAt=emailTimestamp(message.email_time);
    const later=Number.isFinite(receivedAt) && Number.isFinite(confirmedAt)
      ? receivedAt>confirmedAt || (receivedAt===confirmedAt && message.source_rowid>confirmation.source_rowid)
      : message.source_rowid>confirmation.source_rowid;
    if (!later) continue;
    for (const clause of customerChoiceClauses(message.body_text)) {
      const explicitOrders=extractOrderIds(clause);
      const orders=explicitOrders.length ? explicitOrders : String(message.order_ids || '').split(/[,，\s]+/).filter(Boolean);
      if (orders.length && !orders.includes(approval.product.order_id)) continue;
      const items=knownItems.filter(item=>[item.sku,item.seller_sku].filter(Boolean).some(sku=>
        new RegExp('(^|[^A-Za-z0-9_-])'+sku.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'(?=$|[^A-Za-z0-9_-])','i').test(clause)));
      if (items.length && !items.some(item=>item.id===approval.product.id)) continue;
      if (customerChoiceChanged(clause,approval)) return true;
    }
  }
  return false;
}

function addressDraft(db, kind, templateId) {
  let template = null;
  if (Number.isSafeInteger(templateId)) {
    template = db.prepare('SELECT id,body FROM templates WHERE id=?').get(templateId);
  }
  if (!template) {
    template = db.prepare("SELECT id,body FROM templates WHERE title='10确认补发要地址' ORDER BY id LIMIT 1").get();
  }
  const fields = (template?.body || '').split(/\r?\n/).filter(line =>
    /^\s*[-•]\s*(?:recipient name|shipping address|phone number)\b/i.test(line))
    .map(line => line.replace(/^\s*[-•]\s*/,'').split('(')[0].trim());
  const headings = [
    fields.find(line => /^recipient/i.test(line)) || 'Recipient name',
    (kind === 'exchange' ? 'Shipping address' : 'Pickup address') + ' (street, city, state or region, postal code, country)',
    fields.find(line => /^phone/i.test(line)) || 'Phone number',
  ];
  return {
    kind:'request_address', template_id: fields.length ? template.id : null,
    subject:'Please confirm your address',
    body:kind === 'exchange' ? replacementShippingRequest : 'Could you please provide the following details for your return' +
      ' request?\n\n' + headings.map(line => '- ' + line).join('\n') +
      '\n\nWe will review the details and confirm the next steps.',
  };
}

function readSelectedProduct(db, id, itemId) {
  return db.prepare(`
    SELECT id,order_id,platform_item_id,product_name,sku,seller_sku,quantity,currency
    FROM order_item WHERE conversation_id=? AND id=? AND active=1
  `).get(id,itemId);
}

function prepare(db, readPolicy, id, input, previous) {
  const kind = input.kind;
  if (!['return','exchange'].includes(kind)) return {error:'invalid_return_kind'};
  const incoming = messageId => db.prepare(`
    SELECT body_text FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'
  `).get(id,text(messageId));
  const confirmation = text(input.customer_confirmation_message_id);
  if (!text(incoming(confirmation)?.body_text)) return {error:'customer_confirmation_required'};
  const itemId = input.order_item_id ?? null;
  const quantity = input.quantity ?? null;
  const product = itemId === null ? null : readSelectedProduct(db,id,itemId);
  if (itemId !== null && (!Number.isSafeInteger(itemId) || !product)) return {error:'invalid_return_product'};
  if (quantity !== null && (!Number.isSafeInteger(quantity) || quantity < 1 ||
      (product?.quantity != null && quantity > product.quantity))) return {error:'invalid_return_quantity'};
  const policyId = text(input.policy_evidence_id);
  const evidence = policyId && product ? readPolicy(id,policyId,product) : null;
  const quote = text(evidence?.supported_quote);
  if (policyId && product && (!quote || evidence.current_version_valid !== true)) {
    return {error:'return_policy_evidence_invalid'};
  }
  const policy = quote ? {id:policyId,title:evidence.document_title,version:evidence.version,quote} : null;
  let address = null;
  if (input.address != null) {
    address = Object.fromEntries(['source_message_id','receiver','address1','address2','city','region','postcode','country_code','phone']
      .map(key => [key,text(input.address[key])]));
    address.country_code = address.country_code.toUpperCase();
    const message = normalize(incoming(address.source_message_id)?.body_text);
    const chosen=product&&require('./address-resolution').selectedAddressMatches(db,id,product.order_id,address,input.address_candidate_id);
    if(product&&db.prepare("SELECT 1 FROM sqlite_master WHERE name='address_selection'").get()){
      const resolved=require('./address-resolution').resolveAddresses(db,id,product.order_id);
      if((resolved.blocked||resolved.candidates.filter(c=>c.source!=='order').length>=2||input.address_candidate_id)&&!chosen)
        return {error:'address_selection_required'};
    }
    if (![address.receiver,address.address1,address.city,address.region,address.postcode].every(value => bounded(value,250)) ||
        !/^[A-Z]{2}$/.test(address.country_code) || !normalize(address.address1) || !normalize(address.postcode) ||
        (!chosen&&(!message.includes(normalize(address.address1)) || !message.includes(normalize(address.postcode)))) ||
        Object.values(address).some(value => value.length > 250)) return {error:'customer_address_evidence_required'};
    if(chosen){address.source_kind=chosen.source;address.candidate_id=chosen.id;}
  }
  let refund = null;
  let caseNotes={};
  if (input.refund != null) {
    const amount = text(input.refund.amount);
    const currency = text(input.refund.currency).toUpperCase();
    if (!/^(?:0|[1-9]\d{0,8})(?:\.\d{1,3})?$/.test(amount) || !/[1-9]/.test(amount) ||
        !/^[A-Z]{3}$/.test(currency) || (product && (product.currency !== currency || !product.platform_item_id))) {
      return {error:'invalid_proposed_refund'};
    }
    const basis = text(input.refund.basis);
    if (basis.length > 1000) return {error:'invalid_proposed_refund'};
    refund = {amount,currency,basis,after_receipt:input.refund.after_receipt !== false};
    const {notes,error}=readCaseNotes(input);
    if (error) return {error};
    for (const field of ['issue_type','issue_detail','resolution']) {
      const value=Object.hasOwn(notes,field) ? notes[field] : previous?.refund && previous[field];
      if (value) caseNotes[field]=value;
    }
  }
  let addressCandidate = null;
  if (!address && input.address_candidate_quote != null) {
    const candidateId = text(input.address_candidate_message_id);
    const quote = text(input.address_candidate_quote);
    const stored = normalize(incoming(candidateId)?.body_text);
    const normalized = normalize(quote);
    if (!bounded(quote,500) || !normalized || !stored.includes(normalized)) {
      return {error:'customer_address_evidence_required'};
    }
    addressCandidate = {source_message_id:candidateId,quote};
  }
  const wording = text(input.customer_reply);
  if (wording.length > 5000) return {error:'return_draft_too_long'};
  const draft = !address && !addressCandidate ? addressDraft(db,kind,input.template_id) : {
    kind:'customer_update', subject:'Update on your ' + kind + ' request',
    body:wording || 'Thank you for confirming your details. We will review your request and let you know the next steps.',
  };
  const status = missingReturnBuyerDetails({kind,address}) || !address && !addressCandidate ? 'awaiting_address' : address && product && quantity && (!refund || refund.basis) ? 'pending_approval' : 'awaiting_details';
  return {
    status, payload:{kind, customer_confirmation_message_id:confirmation, product:product || null,
      quantity, policy, address, address_candidate:addressCandidate, refund, draft, edited_by:text(input.operator) || null,
      ...(Object.keys(caseNotes).length ? {case_notes:caseNotes} : {})},
  };
}

function createReturnApprovalRouter(db,{readPolicy}) {
  const router=Router({mergeParams:true});
  const get=db.prepare('SELECT * FROM return_approvals WHERE conversation_id=? AND request_key=?');
  const insert=db.prepare(`
    INSERT INTO return_approvals(conversation_id,request_key,version,status,payload) VALUES(?,?,1,?,?)
    ON CONFLICT(conversation_id,request_key) DO NOTHING
  `);
  const edit=db.prepare(`
    UPDATE return_approvals SET version=version+1,status=?,payload=?,approved_by=NULL,approved_at=NULL
    WHERE conversation_id=? AND request_key=? AND version=?
  `);
  const approve=db.prepare(`
    UPDATE return_approvals SET status='approved',approved_by=?,approved_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND version=? AND status='pending_approval'
  `);
  const started=db.prepare(`
    SELECT 1 FROM return_requests WHERE conversation_id=@id AND request_key=@key
      AND status NOT IN ('pending_confirmation','ready')
    UNION ALL
    SELECT 1 FROM refund_requests WHERE conversation_id=@id AND request_key=@key
      AND status NOT IN ('pending_confirmation','ready')
  `);
  const respond=(res,approval,status=200)=>res.status(status).json({
    ...approval,execution_started:Boolean(started.get({id:approval.conversation_id,key:approval.request_key})),
  });
  router.use((_req,res,next)=>{res.set('Cache-Control','no-store');next();});
  router.post('/',(req,res)=>{
    const input=req.body || {};
    const key=input.request_key;
    const {id}=req.params;
    if (typeof key !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(key)) return res.status(400).json({error:'invalid_request_key'});
    const values=prepare(db,readPolicy,id,input);
    if (values.error) return res.status(400).json({error:values.error});
    const payload=JSON.stringify(values.payload);
    const existing=get.get(id,key);
    if (existing) return approvalSubmission(existing.payload) === approvalSubmission(payload)
      ? respond(res,decision(existing)) : res.status(409).json({error:'idempotency_conflict'});
    const inserted = insert.run(id,key,values.status,payload);
    const stored = get.get(id,key);
    if (!inserted.changes && approvalSubmission(stored.payload) !== approvalSubmission(payload)) {
      return res.status(409).json({error:'idempotency_conflict'});
    }
    respond(res,decision(stored),inserted.changes ? 201 : 200);
  });
  router.post('/from-agent',(req,res)=>{
    const {id} = req.params;
    const input = req.body || {};
    const confirmation = text(input.customer_confirmation_message_id);
    if (!bounded(confirmation,1000) || !['return','exchange'].includes(input.kind)) {
      return res.status(400).json({error:'invalid_agent_return_confirmation'});
    }
    const key = 'agent-' + createHash('sha256').update(confirmation).digest('hex');
    const existing = get.get(id,key);
    if (existing) return respond(res,decision(existing));
    const values = {
      kind:input.kind, customer_confirmation_message_id:confirmation,
      order_item_id:input.order_item_id, quantity:input.quantity, policy_evidence_id:input.policy_evidence_id,
      address_candidate_message_id:input.address_candidate_message_id, address_candidate_quote:input.address_candidate_quote,
    };
    let prepared = prepare(db,readPolicy,id,values);
    // Evidence from the Agent may have changed while this message was being saved.
    if (['invalid_return_product','invalid_return_quantity','return_policy_evidence_invalid'].includes(prepared.error)) {
      if (prepared.error === 'invalid_return_product') delete values.order_item_id;
      delete values.quantity;
      delete values.policy_evidence_id;
      prepared = prepare(db,readPolicy,id,values);
    }
    if (prepared.error) return res.status(400).json({error:prepared.error});
    const inserted = insert.run(id,key,prepared.status,JSON.stringify(prepared.payload));
    respond(res,decision(get.get(id,key)),inserted.changes ? 201 : 200);
  });
  router.param('key',(req,res,next,key)=>{
    req.approval=decision(get.get(req.params.id,key));
    if (!req.approval) return res.status(404).json({error:'return_approval_not_found'});
    next();
  });
  router.get('/:key',(req,res)=>respond(res,req.approval));
  router.put('/:key',(req,res)=>{
    const {id,key}=req.params;
    const input=req.body || {};
    if (!bounded(text(input.operator),100)) return res.status(400).json({error:'return_operator_required'});
    if (started.get({id,key}) || input.version !== req.approval.version) {
      return res.status(409).json({error:'return_approval_version_or_execution_conflict'});
    }
    const values=prepare(db,readPolicy,id,{...input,kind:req.approval.kind,
      customer_confirmation_message_id:req.approval.customer_confirmation_message_id},req.approval);
    if (values.error) return res.status(400).json({error:values.error});
    edit.run(values.status,JSON.stringify(values.payload),id,key,input.version);
    respond(res,decision(get.get(id,key)));
  });
  router.post('/:key/approve',(req,res)=>{
    const {id,key}=req.params;
    const {version}=req.body || {};
    const operator=text(req.body?.operator);
    if (!bounded(operator,100)) return res.status(400).json({error:'return_operator_required'});
    if (missingReturnBuyerDetails(req.approval)) return res.status(409).json({error:'return_buyer_details_required'});
    if (req.approval.status!=='pending_approval' || version!==req.approval.version) {
      return res.status(409).json({error:'return_approval_not_ready'});
    }
    if (customerConfirmationChanged(db,id,req.approval)) return res.status(409).json({error:'customer_confirmation_changed'});
    const savedPolicy = req.approval.policy;
    if(db.prepare("SELECT 1 FROM sqlite_master WHERE name='address_selection'").get()&&
      !require('./address-resolution').selectedAddressMatches(db,id,req.approval.product.order_id,req.approval.address,req.approval.address?.candidate_id))
      return res.status(409).json({error:'address_selection_required'});
    const policy = savedPolicy && readPolicy(id,savedPolicy.id,req.approval.product);
    const product = readSelectedProduct(db,id,req.approval.product.id);
    if ((savedPolicy && (policy?.current_version_valid !== true || policy.version !== savedPolicy.version ||
          text(policy.supported_quote) !== savedPolicy.quote)) ||
        !product || JSON.stringify(product)!==JSON.stringify(req.approval.product)) {
      return res.status(409).json({error:'return_approval_evidence_changed'});
    }
    approve.run(operator,id,key,version);
    respond(res,decision(get.get(id,key)));
  });
  return router;
}

function createApprovalGate(db,{readPolicy}={}) {
  const get=db.prepare('SELECT * FROM return_approvals WHERE conversation_id=? AND request_key=?');
  const linked=db.prepare('SELECT status,order_id FROM return_requests WHERE conversation_id=? AND request_key=?');
  const orderReturn=db.prepare('SELECT 1 FROM return_requests WHERE conversation_id=? AND order_id=? LIMIT 1');
  return (operation,row)=>{
    const approval=decision(get.get(row.conversation_id,row.request_key),false);
    if (operation==='refund' && !approval && !orderReturn.get(row.conversation_id,row.order_id)) return {};
    if (approval?.status!=='approved' || approval.product?.order_id!==row.order_id) return {error:'approved_return_plan_required'};
    if (missingReturnBuyerDetails(approval)) return {error:'return_buyer_details_required'};
    if (customerConfirmationChanged(db,row.conversation_id,approval)) return {error:'customer_confirmation_changed'};
    const product=readSelectedProduct(db,row.conversation_id,approval.product.id);
    const policy=approval.policy && readPolicy?.(row.conversation_id,approval.policy.id,approval.product);
    if (!product || JSON.stringify(product)!==JSON.stringify(approval.product) ||
      (approval.policy && readPolicy && (policy?.current_version_valid !== true || policy.version!==approval.policy.version ||
        text(policy.supported_quote)!==approval.policy.quote))) {
      return {error:'return_approval_evidence_changed'};
    }
    if (operation==='return') {
      if(db.prepare("SELECT 1 FROM sqlite_master WHERE name='address_selection'").get()&&
        !require('./address-resolution').selectedAddressMatches(db,row.conversation_id,row.order_id,approval.address,approval.address?.candidate_id))
        return {error:'address_selection_required'};
      if (row.kind!==approval.kind || row.quantity!==approval.quantity) return {error:'return_plan_mismatch'};
    } else {
      const returns=linked.get(row.conversation_id,row.request_key);
      if (!returns || returns.order_id!==row.order_id || row.order_item_id!==approval.product.platform_item_id ||
          row.amount!==approval.refund?.amount || row.currency!==approval.refund?.currency) {
        return {error:'refund_plan_mismatch'};
      }
      if (approval.refund.after_receipt && !['completed','received','replacement_linked'].includes(returns.status)) {
        return {error:'refund_requires_return_receipt'};
      }
    }
    return {approval};
  };
}

module.exports={schema,createReturnApprovalRouter,createApprovalGate};

