const {customerAddresses,currentMailBody}=require('../server/customer-addresses');
const {customerContact,phoneKey}=require('../server/customer-contact');
const {canonicalAddressKey}=require('../server/address-equivalence');
const {streetSuffix}=require('../server/customer-address-layout');
const {addressOrderScope}=require('../server/customer-address-order-scope');
const incompleteStreetHint=new RegExp(String.raw`\b\d{1,6}[A-Z]?[ \t]+[^\n]{1,80}?[ \t]+${streetSuffix}(?:[ \t.,;]|$)`,'i');
const regionPostalHint=/\b(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|PR|AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT)[ \t,;\n]*(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z][ \t]?\d[A-Z]\d)\b/i;
const split=value=>String(value || '').split(/[,，\s]+/).filter(Boolean).map(id=>id.toUpperCase());
const pending=(reason,source=null)=>({status:'待确认',reason,address:null,source_message_id:source});
function timestamp(value) {
  const raw=String(value || '').trim();
  if (/Z$|[+-]\d{2}:\d{2}$/.test(raw)) return Date.parse(raw);
  const match=/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T]+(\d{1,2}):(\d{2}):(\d{2})$/.exec(raw);
  if (!match) return NaN;
  const [,year,month,day,hour,minute,second]=match;
  return Date.parse(`${year}-${month.padStart(2,'0')}-${day.padStart(2,'0')}T${hour.padStart(2,'0')}:${minute}:${second}+08:00`);
}
function readMailAddress(db,{conversationId,order,asOf}) {
  order=String(order||'').toUpperCase();
  if (!order) return pending('缺少原订单，无法确定地址归属');
  if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='emails'").get()) return pending('未找到可关联邮件');
  const limit=timestamp(asOf);
  if (!Number.isFinite(limit)) return pending('申请时间无效，需核对地址时点');
  const all=db.prepare('SELECT * FROM emails WHERE conversation_id=?').all(conversationId)
    .sort((a,b)=>timestamp(a.email_time)-timestamp(b.email_time));
  const relatedOrders=new Set(split(db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(conversationId)?.order_ids));
  all.forEach(email=>split(email.order_ids).forEach(id=>relatedOrders.add(id)));
  const candidates=new Map();
  const learnedRules=require('../server/customer-address-learning').readActiveRules(db);
  let questionable=false;
  let questionableAt=0;
  const questionableSources=[];
  let incompleteAt=0;
  function result(value) {
    const current=[...candidates.values()];
    const list=current.map(item=>{
      const usable=!item.address.incomplete&&(!questionable||timestamp(item.updated_at)>questionableAt)&&(!incompleteAt||timestamp(item.updated_at)>incompleteAt);
      return {...item.address,source:'customer_mail',confirmed:item.strong,
        eligible:usable&&!item.address.order_confirmation_required,
        selectable:usable&&!item.address.contact_conflicts?.length,
        updated_at:item.updated_at,source_label:'客户来信'};
    });
    return {...value,candidates:list,blocked:questionable&&!list.some(c=>c.eligible||c.selectable),blocked_after:questionableAt,incomplete_after:incompleteAt,
      needs_details:Boolean(incompleteAt&&!list.some(c=>c.eligible||c.selectable))};
  }
  for (const email of all) {
    if (email.direction!=='收' || !email.message_id || !(timestamp(email.email_time)<=limit)) continue;
    const body=currentMailBody(email.body_text);
    const scope=addressOrderScope({...email,body_text:body},order,relatedOrders);
    if(!scope.included)continue;
    const matched=customerAddresses([{...email,body_text:body}],{learnedRules});
    const cached=matched.length?[]:require('../server/customer-address-fallback').readCachedAddresses(db,email);
    const found=[...(matched.length?matched:cached),...require('../server/customer-address-form').partialShippingAddresses(body)
      .map(address=>({...address,source_message_id:email.message_id}))];
    if(found.some(address=>address.incomplete))incompleteAt=Math.max(incompleteAt,timestamp(email.email_time)||0);
    if(!found.length&&(/(?:^|\n)\s*(?:(?:my|shipping|delivery|street)\s+)*address\s*(?::|is\b)\s*\S/i.test(body)||incompleteStreetHint.test(body)||regionPostalHint.test(body)&&/\d{1,6}\s+\p{L}/u.test(body)))incompleteAt=Math.max(incompleteAt,timestamp(email.email_time)||0);
    const parent=all.find(item=>item.message_id===email.in_reply_to && item.direction==='发' && timestamp(item.email_time)<=timestamp(email.email_time));
    const requested=parent && /\b(?:provide|confirm|send|share)\b[\s\S]{0,120}\b(?:shipping\s+|delivery\s+|pickup\s+)?address\b/i.test(currentMailBody(parent.body_text)) && !/\b(?:invoice|billing|receipt)\s+address\b/i.test(currentMailBody(parent.body_text));
    const explicit=/\b(?:my|our)\s+(?:(?:current|new|shipping|delivery|mailing|pickup)\s+)*address\b|(?:^|[.!?\n])\s*(?:(?:please|kindly)\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?(?:ship|send|deliver)\b[^\n.!?]{0,70}\bto\b|(?:^|\n)\s*(?:(?:shipping|delivery|pickup)\s+)?address\s*:/i.test(body);
    const nonShipping=/\b(?:invoice|receipt|billing)\b/i.test(body)&&!explicit&&!requested;
    const comparable=value=>value.toLowerCase().replace(/[.,]/g,'').replace(/\s+/g,' ');
    const negativeCommands=[...body.matchAll(/\b(?:do\s+not|don['’]t|no\s+longer)\s+(?:use|ship|send|deliver|live|reside)\b[^\n.!?]{0,140}/gi)];
    const negatedDestination=negativeCommands.some(([clause])=>
      /\baddress\b|\b(?:ship|send|deliver)\s+(?:to|here|there)\b|\b(?:live|reside)\b|\buse\s+(?:this|that|the\s+(?:previous|old))\s+(?:one|place)\b/i.test(clause)||
      found.some(address=>comparable(clause).includes(comparable(address.address1))));
    const thirdParty=/\b(?:manufacturer|seller|vendor|supplier)(?:['’]s)?\s+(?:(?:shipping|delivery|mailing|return)\s+)*address\b/i.test(body);
    const excludedForm=/^(?:manufacturer|seller|vendor|supplier|warehouse|old|previous|former|wrong|incorrect)(?:['’]s)?\s+(?:(?:shipping|delivery|mailing|contact|address)\s+)*(?:details|information)\s*[:：]\s*\n(?:[^\n]*\n){0,3}\s*(?:street(?:\s+address)?|address\s*(?:line\s*)?1?)\s*[:：]/im.test(body);
    // Never treat an old, negated or company/warehouse destination as the buyer's address.
    if (thirdParty || excludedForm || nonShipping || negatedDestination || /\b(?:old|previous|former|wrong|incorrect)\s+(?:(?:shipping|delivery|mailing|pickup)\s+)?address\b|\b(?:not|isn['’]t|no\s+longer)\s+(?:(?:my|our|the)\s+)?(?:(?:current|shipping|delivery|mailing|pickup)\s+)*address\b|\b(?:warehouse|supplier|return[- ]to|billing)\s+(?:shipping\s+)?address\b|\b(?:return|repair|distribution|fulfillment)\s+(?:center|centre|warehouse)\b.{0,40}\baddress\b/i.test(body)) {
      questionable=true;questionableAt=Math.max(questionableAt,timestamp(email.email_time)||0);questionableSources.push(email.message_id);continue;
    }
    if(!found.length&&parent&&/\b(?:that|this|it|these)\s+(?:is|are)\s+(?:the\s+)?(?:correct|right)\s+(?:shipping|delivery|address|information|details)|\b(?:address|delivery information)\s+(?:is|looks)\s+(?:correct|right)\b/i.test(body)){
      const echo=customerAddresses([{...parent,direction:'收'}],{learnedRules});
      for(const address of echo){
        const key=canonicalAddressKey(address);
        const previous=candidates.get(key);
        if(previous)candidates.set(key,{...previous,strong:true,updated_at:email.email_time});
      }
    }
    if (!found.length) continue;
    for (const address of found) {
      let namedReplacementRequest=false;
      // A contact block belongs to a destination only when that mail has one destination.
      if(found.length===1){
        // Only the context-aware contact parser may populate these fields.
        delete address.receiver;
        delete address.phone;
        const contact=customerContact(email,{address});
        const replacementRequests=body.match(/\b(?:(?:can|could|would)\s+you\s+(?:please\s+)?replace|please\s+replace)\b[^.!?\n]*/gi)||[];
        namedReplacementRequest=contact.evidence.name==='address_block' && replacementRequests.some(request=>
          !/\b(?:invoice|receipt|name|address|billing|contact|phone|number|information|details|document|label|text)\b/i.test(request) &&
          /\breplace\s+(?:it|them|this|that|(?:(?:the|my|a|an|these|those)\s+)?(?:(?:faulty|broken|defective|damaged|failed|path|pathway|led)\s+)*(?:bulbs?|lights?|heads?|units?|parts?|products?|fixtures?|leds?))\b/i.test(request));
        if(contact.receiver)address.receiver=contact.receiver;
        if(contact.phone)address.phone=contact.phone;
        else if(contact.conflicts.includes('phone'))delete address.phone;
        if(contact.conflicts.length){address.contact_conflicts=contact.conflicts;address.contact_options={names:contact.names,phones:contact.phones};}
      }
      const key=canonicalAddressKey(address);
      // A completed destination can replace only its own earlier partial form.
      // Carry contact evidence across that change of geographic comparison key.
      const completedPartials=address.incomplete?[]:[...candidates.entries()].filter(([,item])=>
        item.address.incomplete&&timestamp(item.updated_at)<timestamp(email.email_time)&&
        canonicalAddressKey({...item.address,city:address.city,region:address.region,country_code:address.country_code})===key);
      const previous=[...completedPartials.map(([,item])=>item),candidates.get(key)].filter(Boolean);
      address.order_confirmation_required=scope.pending&&!previous.some(item=>!item.address.order_confirmation_required&&!item.address.incomplete&&
        timestamp(item.updated_at)>questionableAt&&timestamp(item.updated_at)>incompleteAt);
      address.possible_order_ids=address.order_confirmation_required
        ? [...new Set([...scope.possible_order_ids,...previous.flatMap(item=>item.address.possible_order_ids||[])])].sort() : [];
      address.source_message_ids=[...new Set([...previous.flatMap(item=>item.address.source_message_ids||[]),address.source_message_id])];
      const contactOptions={names:[],phones:[]};
      for(const [plural,field] of [['names','receiver'],['phones','phone']]){
        const values=[...previous.flatMap(item=>[...(item.address.contact_options?.[plural]||[]),item.address[field]]),...(address.contact_options?.[plural]||[]),address[field]].filter(Boolean);
        const unique=new Map();
        for(const value of values){
          const normalized=plural==='phones'?phoneKey(value):value.toLowerCase().replace(/\s+/g,' ');
          if(!unique.has(normalized))unique.set(normalized,value);
        }
        contactOptions[plural]=[...unique.values()];
        if(unique.size>1)delete address[field];
        else if(unique.size===1)address[field]=[...unique.values()][0];
      }
      address.contact_options=contactOptions;
      address.contact_conflicts=[...(contactOptions.names.length>1?['name']:[]),...(contactOptions.phones.length>1?['phone']:[])];
      const strong=Boolean(explicit || requested || namedReplacementRequest);
      for(const [partialKey] of completedPartials)candidates.delete(partialKey);
      candidates.set(key,{address,strong:strong || previous.some(item=>item.strong),updated_at:email.email_time});
    }
  }
  if (questionable) return result(pending('邮件涉及旧地址、否定地址、非收货用途或第三方地址，需人工核对',questionableSources.join('\n')));
  const current=result({}).candidates;
  if (current.length>1) return result(pending('对应邮件中存在多个不同地址',current.map(item=>item.source_message_id).join('\n')));
  const candidate=current.length?candidates.get(canonicalAddressKey(current[0])):null;
  if (!candidate) return result({status:incompleteAt?'资料不完整':'未提供',reason:incompleteAt?'地址字段或分段不完整，需补全收货资料':'客户来信尚未提供完整收货地址',address:null,source_message_id:null});
  if(incompleteAt&&timestamp(candidate.updated_at)<=incompleteAt)return result({status:'资料不完整',reason:'客户后续提供的收货资料尚不完整，需补全后填入',address:null,source_message_id:null});
  if (candidate.address.contact_conflicts?.length) return result(pending('同一地址存在不同姓名或电话，需客服核对',candidate.address.source_message_id));
  if(candidate.address.order_confirmation_required)return result(pending('已识别客户收货地址，订单归属待确认，请确认用于当前订单',candidate.address.source_message_id));
  return result({status:'已关联邮件',reason:'',address:candidate.address,source_message_id:candidate.address.source_message_id});
}
module.exports={readMailAddress,timestamp};
