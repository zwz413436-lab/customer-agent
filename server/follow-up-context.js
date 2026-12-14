const {reshipmentOrderColumn}=require('./reshipment-identifiers');
const {latestInbound}=require('./latest-inbound');
const parse=value=>{try{return JSON.parse(value||'{}');}catch{return {};}};
const email=value=>String(value||'').trim().toLowerCase().replace(/^.*<([^>]+)>.*$/,'$1');
function instant(value,zone='+08:00') {
 let text=String(value||'').trim().replace(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/,(_,y,m,d)=>`${y}-${m.padStart(2,'0')}-${d.padStart(2,'0')}`)
  .replace(/^(\d{4}-\d{2}-\d{2})[T\s]+(\d{1,2})(?=:)/,(_,date,hour)=>`${date}T${hour.padStart(2,'0')}`);
 if(/^\d{4}-\d{2}-\d{2}$/.test(text))text+='T00:00:00';
 if(!/(?:Z|[+-]\d{2}:\d{2})$/i.test(text))text+=zone;
 return Date.parse(text);
}
function contextForRecord(db,row) {
 const binding=row.extra?.service_sync;
 let cid=binding?.conversation_id,key=binding?.request_key;
 if(!cid||!key) {
  // Imported rows must resolve to exactly one real application, never just a
  // customer email or an arbitrary conversation sharing an order.
  const candidates=row.mcf_tracking?db.prepare(`SELECT conversation_id,request_key FROM reshipments WHERE ${reshipmentOrderColumn(db)}=?`).all(row.mcf_tracking):
   db.prepare("SELECT conversation_id,request_key FROM refund_requests WHERE order_id=? AND status IN ('processing','succeeded')").all(row.order_number);
  if(candidates.length!==1)throw Error('application_binding_ambiguous');
  ({conversation_id:cid,request_key:key}=candidates[0]);
 }
 cid=require('./conversation-identity').canonicalConversationId(db,cid);
 const conversation=db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(cid);
 if(!conversation||!/^\S+@\S+\.\S+$/.test(email(conversation.email)))throw Error('customer_email_unverified');
 const shipment=row.mcf_tracking?db.prepare(`SELECT * FROM reshipments WHERE conversation_id=? AND request_key=? AND ${reshipmentOrderColumn(db)}=? AND status='created'`).get(cid,key,row.mcf_tracking):null;
 const refund=!row.mcf_tracking?db.prepare('SELECT * FROM refund_requests WHERE conversation_id=? AND request_key=? AND order_id=?').get(cid,key,row.order_number):null;
 if(!shipment&&!refund)throw Error('application_binding_unverified');
 if(shipment&&shipment.original_order_id!==row.order_number)throw Error('application_order_mismatch');
 const queue=db.prepare('SELECT * FROM service_record_queue WHERE conversation_id=? AND request_key=?').get(cid,key);
 const details=parse(queue?.details);
 const initiated=shipment?(details.follow_up_initiated_at||queue?.created_at):refund.created_at;
 const initiatedAt=instant(initiated,shipment?'+08:00':'Z');
 if(!Number.isFinite(initiatedAt))throw Error('initiation_time_unavailable');
 const latest=latestInbound(db,cid);
 if(!latest||email(latest.from_email)!==email(conversation.email))throw Error('customer_thread_unverified');
 const mailbox=db.prepare('SELECT email FROM mailboxes WHERE lower(email)=? AND enabled=1').get(email(latest.to_email));
 if(!mailbox)throw Error('sender_mailbox_unavailable');
 let productName='';
 if(shipment) {
  const multi=Array.isArray(details.items)&&details.items.length>0;
  const items=multi?details.items:[{replacement_sku:details.replacement_sku||details.replacement_msku||row.replacement_product}];
  productName=items.map(item=>{
   const sku=item.replacement_sku||item.replacement_msku;
   if(!sku || multi&&(!Number.isSafeInteger(item.quantity)||item.quantity<1))throw Error('replacement_product_unavailable');
   const names=db.prepare("SELECT DISTINCT trim(name_en) AS name FROM product WHERE active=1 AND (sku=? OR seller_sku=?) AND trim(name_en)<>''").all(sku,sku);
   if(names.length!==1)throw Error('replacement_product_unavailable');
   return names[0].name+(multi?' × '+item.quantity:'');
  }).join(', ');
 }
 return {conversationId:cid,requestKey:key,originalOrder:row.order_number,mcf:row.mcf_tracking||'',kind:shipment?'reship':'refund',initiatedAt:new Date(initiatedAt).toISOString(),
  recipient:email(conversation.email),mailbox:mailbox.email,incomingId:latest.message_id,subject:latest.subject||'',references:latest.references_text||'',productName};
}
function hasNewCustomerMail(db,context) {
 const start=Date.parse(context.initiatedAt);
 return db.prepare("SELECT from_email,email_time FROM emails WHERE direction='收' AND (conversation_id=? OR lower(trim(from_email))=?)").all(context.conversationId,email(context.recipient))
  .filter(row=>email(row.from_email)===email(context.recipient))
  .some(row=>!Number.isFinite(instant(row.email_time))||instant(row.email_time)>start);
}
module.exports={contextForRecord,hasNewCustomerMail,instant,email};
