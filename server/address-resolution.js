const {createHash}=require('node:crypto');
const {readMailAddress,timestamp}=require('../table-manager/mail-address');
const {canonicalAddressKey}=require('./address-equivalence');
const has=(db,name)=>Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name));
const parse=value=>{try{return JSON.parse(value||'{}')||{};}catch{return {};}};
const clean=value=>typeof value==='string'?value.trim():'';
const fields=['receiver','phone','address1','address2','city','region','postcode','country_code'];
const hash=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex');
const now=()=>new Date(Date.now()+8*3600000).toISOString().slice(0,19).replace('T',' ');
function normalized(value={}) {
  return Object.fromEntries(fields.map(key=>[key,clean(key==='phone' ? value.phone||value.phone_number : value[key])])) ;
}
function addressKey(value) {
  return ['address1','address2','city','region','postcode','country_code'].map(k=>clean(value[k]).toLowerCase().replace(/[.,\s]+/g,'')).join('|');
}
function complete(address) {
  return ['address1','city','region','postcode','country_code'].every(key=>clean(address[key])&&!/\*|暂停显示|脱敏|redacted|masked/i.test(address[key]))&&/^[A-Z]{2}$/i.test(address.country_code);
}
function installAddressSchema(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS manual_shipping_address (
    conversation_id TEXT NOT NULL,order_id TEXT NOT NULL,payload TEXT NOT NULL,
    confirmed_at TEXT NOT NULL,PRIMARY KEY(conversation_id,order_id));`);
  db.exec(`CREATE TABLE IF NOT EXISTS order_address_snapshot (
    conversation_id TEXT NOT NULL,order_id TEXT NOT NULL,source TEXT NOT NULL,
    status TEXT NOT NULL,payload TEXT NOT NULL DEFAULT '[]',error_code TEXT,
    synced_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours')),
    PRIMARY KEY(conversation_id,order_id,source));
    CREATE TABLE IF NOT EXISTS address_selection (
    conversation_id TEXT NOT NULL,order_id TEXT NOT NULL,candidate_id TEXT NOT NULL,
    candidates_version TEXT NOT NULL,selected_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours')),
    PRIMARY KEY(conversation_id,order_id));`);
}
function saveOrderAddressSnapshot(db,cid,order,{source='platform',status,addresses=[],error_code=null}) {
  installAddressSchema(db);
  db.prepare(`INSERT INTO order_address_snapshot(conversation_id,order_id,source,status,payload,error_code)
    VALUES(?,?,?,?,?,?) ON CONFLICT(conversation_id,order_id,source) DO UPDATE SET
    status=excluded.status,payload=CASE WHEN excluded.status='error' THEN order_address_snapshot.payload ELSE excluded.payload END,
    error_code=excluded.error_code,synced_at=datetime('now','+8 hours')`)
    .run(cid,order,source,status,JSON.stringify(addresses.map(normalized)),error_code);
}
function belongs(db,cid,order) {
  const conv=db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(cid);
  if(!conv)return false;
  const ids=new Set(String(conv.order_ids||'').split(/[,，\s]+/).filter(Boolean));
  if(has(db,'emails'))db.prepare('SELECT * FROM emails WHERE conversation_id=?').all(cid).forEach(e=>String(e.order_ids||'').split(/[,，\s]+/).filter(Boolean).forEach(id=>ids.add(id)));
  for(const [table,key] of [['orders','order_id'],['order_item','order_id'],['reshipments','original_order_id'],['refund_requests','order_id'],['return_requests','order_id']]){
    if(has(db,table))db.prepare(`SELECT ${key} AS order_id FROM ${table} WHERE conversation_id=?`).all(cid).forEach(row=>ids.add(row.order_id));
  }
  if(has(db,'return_approvals'))db.prepare('SELECT payload FROM return_approvals WHERE conversation_id=?').all(cid)
    .forEach(row=>ids.add(parse(row.payload).product?.order_id));
  return [...ids].some(id=>String(id||'').toUpperCase()===String(order||'').toUpperCase());
}
function resolveAddresses(db,cid,order,{asOf=now(),extraAddress=null}={}) {
  if(!belongs(db,cid,order))throw Error('address_order_not_associated');
  const mail=readMailAddress(db,{conversationId:cid,order,asOf});
  const collected=(mail.candidates||[]).map(value=>({...normalized(value),...value}));
  const manual=has(db,'manual_shipping_address')?db.prepare('SELECT * FROM manual_shipping_address WHERE conversation_id=? AND order_id=?').get(cid,order):null;
  if(manual){const a=normalized(parse(manual.payload));collected.push({...a,source:'manual',source_label:'手动确认地址',confirmed:true,eligible:complete(a)&&!!a.receiver,updated_at:manual.confirmed_at});}
  if(has(db,'return_approvals')){
    for(const row of db.prepare('SELECT * FROM return_approvals WHERE conversation_id=?').all(cid)){
      const p=parse(row.payload);
      if(p.product?.order_id===order&&p.address?.address1)collected.push({...normalized(p.address),source:'service_form',source_label:'售后确认地址',
        source_message_id:p.address.source_message_id||null,confirmed:true,eligible:complete(p.address),updated_at:row.approved_at||''});
    }
  }
  if(has(db,'service_record_queue')&&has(db,'reshipments')){
    const details=db.prepare(`SELECT q.details,q.created_at FROM service_record_queue q JOIN reshipments r
      ON r.conversation_id=q.conversation_id AND r.request_key=q.request_key
      WHERE r.conversation_id=? AND r.original_order_id=?`).all(cid,order);
    for(const row of details){const a=parse(row.details).address;if(a?.address1)collected.push({...normalized(a),
      source:'service_form',source_label:'正式售后提交地址',source_message_id:a.source_message_id||null,
      confirmed:true,eligible:complete(a),updated_at:row.created_at});}
  }
  if(extraAddress?.address1)collected.push({...normalized(extraAddress),source:'service_form',source_label:'本次售后地址',
    source_message_id:extraAddress.source_message_id||null,confirmed:true,eligible:complete(extraAddress),updated_at:extraAddress.confirmed_at||''});
  const afterSales=new Map();
  for(const value of collected){
    if(mail.blocked_after&&(timestamp(value.updated_at)||0)<=mail.blocked_after)value.eligible=false;
    const key=canonicalAddressKey(value),prior=afterSales.get(key);
    if(!prior||(timestamp(value.updated_at)||0)>=(timestamp(prior.updated_at)||0))afterSales.set(key,{...value,confirmed:Boolean(value.confirmed||prior?.confirmed)});
  }
  const orderRows=has(db,'order_address_snapshot')?db.prepare('SELECT * FROM order_address_snapshot WHERE conversation_id=? AND order_id=?').all(cid,order):[];
  const originals=new Map();
  const blockedKeys=new Set([...afterSales.values()].filter(c=>!c.eligible).map(canonicalAddressKey));
  for(const row of orderRows){
    const addresses=parse(row.payload);
    for(const value of Array.isArray(addresses)?addresses:[]){
      const address=normalized(value),key=canonicalAddressKey(address);
      originals.set(key,{...address,source:'order',source_label:'原订单收货地址',source_message_id:null,
        confirmed:false,eligible:complete(address)&&row.status==='complete'&&!blockedKeys.has(key),updated_at:row.synced_at});
    }
  }
  const candidates=[...afterSales.values(),...originals.values()].map(value=>({...value,
    id:hash([cid,order,value.source==='order'?'order':'after_sales',addressKey(value)])})).sort((a,b)=>
      (a.source==='order')-(b.source==='order')||(timestamp(b.updated_at)||0)-(timestamp(a.updated_at)||0)||a.id.localeCompare(b.id));
  const identityGroups=new Map();
  for(const candidate of candidates){
    if(!identityGroups.has(candidate.id))identityGroups.set(candidate.id,new Set());
    identityGroups.get(candidate.id).add(canonicalAddressKey(candidate));
  }
  for(const candidate of candidates)if(identityGroups.get(candidate.id).size>1){
    candidate.id=hash(['distinct_address',candidate.id,canonicalAddressKey(candidate)]);
  }
  // Reconfirming the same destination or adding its form provenance must not
  // invalidate a choice. Different addresses or revoked eligibility must.
  const pendingOrder=candidates.some(c=>c.order_confirmation_required);
  const version=hash([Boolean(mail.blocked),candidates.map(c=>[c.id,c.eligible,c.confirmed,c.receiver||'',c.phone||'',c.contact_options||null,
    ...(c.order_confirmation_required?[true,c.selectable,c.possible_order_ids]:[])]).sort((a,b)=>a[0].localeCompare(b[0])),...(mail.needs_details?['incomplete_customer_address']:[]),
    ...(mail.blocked_after?['revocation_boundary',mail.blocked_after]:[]),...(mail.incomplete_after?['incomplete_boundary',mail.incomplete_after]:[])]);
  let status='待确认',reason=mail.reason||'未取得完整可用的地址',selected=null;
  const selection=has(db,'address_selection')?db.prepare('SELECT * FROM address_selection WHERE conversation_id=? AND order_id=?').get(cid,order):null;
  if(selection?.candidates_version===version)selected=candidates.find(c=>c.id===selection.candidate_id&&(c.eligible||c.order_confirmation_required&&c.selectable));
  if(selected?.order_confirmation_required){selected.eligible=true;selected.order_confirmation_required=false;selected.order_assignment='confirmed';selected.confirmed=true;}
  if(selected){status='已确认';reason='';}
  else if(!mail.blocked&&mail.needs_details&&(mail.candidates||[]).some(c=>c.incomplete)){status='资料不完整';reason='客户已提供部分收货资料，城市、州／省及国家等缺失字段需补全后选用';}
  else if(afterSales.size>=2){reason='存在多个（两个及以上）售后地址，请客服人工选择';}
  else if(mail.blocked){reason=mail.reason;}
  else if(pendingOrder){reason='已识别客户收货地址，订单归属待确认，请确认用于当前订单';}
  else if(mail.needs_details){status='资料不完整';reason=mail.reason||'客户后续收货资料不完整，需补全';}
  else if(afterSales.size===1){
    const only=candidates.find(c=>c.source!=='order');
    if(only.contact_conflicts?.length)reason='地址对应的姓名或电话存在冲突，请客服核对';
    else if(only.eligible){selected=only;status=only.source==='customer_mail'?'已关联邮件':'已确认';reason='';}
    else {status='资料不完整';reason='售后收货地址字段不完整，需补全资料';}
  } else if(originals.size===1&&candidates[0]?.eligible){selected=candidates[0];status='已关联订单';reason='使用原订单收货地址，提交前请核对';}
  else if(originals.size>1)reason='原订单存在不同收货地址，请客服人工选择';
  else if(orderRows.some(r=>r.status==='error')){status='暂未获取';reason='订单地址同步失败，且暂无可用客户地址';}
  else if(orderRows.some(r=>r.status==='redacted'||r.status==='partial')){status='资料不完整';reason='原订单地址已脱敏或仅有部分字段，需补全收货资料';}
  else if(orderRows.some(r=>r.status==='not_provided')){status='未提供';reason='上游未提供收货地址';}
  else if(orderRows.some(r=>r.status==='ambiguous_shop'))reason='同订单号对应多个店铺，地址归属待确认';
  else if(!candidates.length){status=mail.status==='资料不完整'?'资料不完整':'未提供';reason=mail.reason||'尚未提供完整收货地址';}
  return {order_id:order,status,reason,candidates,selected_id:selected?.id||null,candidates_version:version,
    blocked:Boolean(mail.blocked||pendingOrder&&!selected),order_confirmation_required:pendingOrder&&!selected,
    selection:selected&&selection?.candidates_version===version?{id:selection.candidate_id,version:selection.candidates_version,selected_at:selection.selected_at}:null,
    order_sync:orderRows.map(r=>({source:r.source,status:r.status,error_code:r.error_code,synced_at:r.synced_at}))};
}
function selectAddress(db,cid,order,id,version,{confirmOrder=false}={}) {
  installAddressSchema(db);
  return db.transaction(()=>{
    const result=resolveAddresses(db,cid,order);
    if(version!==result.candidates_version)throw Error('address_candidates_changed');
    const candidate=result.candidates.find(c=>c.id===id);
    if(!candidate||!candidate.eligible&&!candidate.selectable)throw Error('address_candidate_invalid');
    if(candidate.order_confirmation_required&&confirmOrder!==true)throw Error('address_order_confirmation_required');
    db.prepare(`INSERT INTO address_selection(conversation_id,order_id,candidate_id,candidates_version,selected_at) VALUES(?,?,?,?,?)
      ON CONFLICT(conversation_id,order_id) DO UPDATE SET candidate_id=excluded.candidate_id,candidates_version=excluded.candidates_version,selected_at=excluded.selected_at`)
      .run(cid,order,id,version,new Date().toISOString());
    return resolveAddresses(db,cid,order);
  })();
}
function confirmManualAddress(db,cid,order,input,version) {
  installAddressSchema(db);
  return db.transaction(()=>{
    const before=resolveAddresses(db,cid,order);
    if(version!==before.candidates_version)throw Error('address_candidates_changed');
    const address=normalized(input);address.country_code=address.country_code.toUpperCase();
    if(!complete(address)||!address.receiver||Object.values(address).some(v=>v.length>300))throw Error('manual_address_incomplete');
    db.prepare(`INSERT INTO manual_shipping_address VALUES(?,?,?,?) ON CONFLICT(conversation_id,order_id)
      DO UPDATE SET payload=excluded.payload,confirmed_at=excluded.confirmed_at`).run(cid,order,JSON.stringify(address),now());
    const result=resolveAddresses(db,cid,order);
    const candidate=result.candidates.find(c=>c.source==='manual'&&canonicalAddressKey(c)===canonicalAddressKey(address));
    if(!candidate?.eligible)throw Error('address_candidate_invalid');
    return selectAddress(db,cid,order,candidate.id,result.candidates_version);
  })();
}
function createAddressRouter(db,{extractAddresses}={}){
  const router=require('express').Router({mergeParams:true});
  router.use((_req,res,next)=>{res.set('Cache-Control','no-store');next();});
  router.get('/',async(req,res)=>{try{
    // Check order ownership before any model access or extraction cache write.
    resolveAddresses(db,req.params.id,req.query.order_id);
    await require('./customer-address-fallback').ensureCustomerAddressFallback(db,req.params.id,req.query.order_id,{extract:extractAddresses});
    res.json(resolveAddresses(db,req.params.id,req.query.order_id));
  }catch(e){res.status(400).json({error:e.message});}});
  router.post('/select',(req,res)=>{try{
    const input=req.body||{};
    if(![input.order_id,input.candidate_id,input.candidates_version].every(v=>typeof v==='string'&&v.length<=200))return res.status(400).json({error:'address_selection_invalid'});
    res.json(selectAddress(db,req.params.id,input.order_id,input.candidate_id,input.candidates_version,{confirmOrder:input.confirm_order_assignment===true}));
  }catch(e){res.status(409).json({error:e.message});}});
  router.post('/manual',(req,res)=>{try{
    const input=req.body||{};
    if(typeof input.order_id!=='string'||typeof input.candidates_version!=='string'||!input.address||typeof input.address!=='object')return res.status(400).json({error:'manual_address_incomplete'});
    res.json(confirmManualAddress(db,req.params.id,input.order_id,input.address,input.candidates_version));
  }catch(e){res.status(409).json({error:e.message});}});
  router.post('/recheck',async(req,res)=>{try{
    const order=req.body?.order_id;
    resolveAddresses(db,req.params.id,order);
    await require('./customer-address-fallback').ensureCustomerAddressFallback(db,req.params.id,order,{extract:extractAddresses,force:true});
    res.json(resolveAddresses(db,req.params.id,order));
  }catch(e){res.status(400).json({error:e.message});}});
  return router;
}
function selectedAddressMatches(db,cid,order,address,candidateId) {
  if(!has(db,'address_selection'))return null;
  const row=db.prepare('SELECT * FROM address_selection WHERE conversation_id=? AND order_id=?').get(cid,order);
  const result=resolveAddresses(db,cid,order);
  if(!row){
    const automatic=result.candidates.find(c=>c.id===result.selected_id&&c.eligible);
    return automatic&&(!candidateId||candidateId===automatic.id)&&canonicalAddressKey(address)===canonicalAddressKey(automatic)?automatic:null;
  }
  const selected=result.candidates.find(c=>c.id===result.selected_id&&c.id===row.candidate_id);
  if(!selected||row.candidates_version!==result.candidates_version||candidateId&&candidateId!==selected.id||canonicalAddressKey(address)!==canonicalAddressKey(selected))return null;
  if(selected.source==='manual'&&(!candidateId||['receiver','phone'].some(key=>normalized(address)[key]!==normalized(selected)[key])))return null;
  return selected;
}
module.exports={installAddressSchema,saveOrderAddressSnapshot,resolveAddresses,selectAddress,confirmManualAddress,createAddressRouter,normalized,addressKey,complete,selectedAddressMatches};
