const {extractOrderIds,normalizeOrderText}=require('./order-id');
const split=value=>[...new Set(String(value||'').split(/[,，\s]+/).filter(Boolean).map(id=>id.toUpperCase()))];
const escape=value=>value.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');

// body_text is the already-cleaned current body, never quoted history.
function addressOrderScope(email,order,relatedOrders){
  order=String(order||'').toUpperCase();
  const text=normalizeOrderText(`${email.subject||''}\n${email.body_text||''}`).toUpperCase();
  const orderContext=id=>new RegExp(`(?:\\bORDER(?:[ \\t]+(?:NUMBER|ID|NO\\.?))?|订单(?:号|编号)?)[ \\t:：#=-]*(?:IS[ \\t]+)?${escape(id)}(?![A-Z0-9])`).test(text);
  const nonOrderNumber=id=>/^\d{15}$/.test(id)&&!orderContext(id)&&
    new RegExp(`\\b(?:TRACKING|PHONE|TELEPHONE|TEL|MOBILE|FAX)(?:[ \\t]+(?:NUMBER|ID|NO\\.?))?[ \\t:：#=-]*(?:IS[ \\t]+)?${escape(id)}(?![A-Z0-9])`).test(text);
  const negated=id=>new RegExp(`(?:\\b(?:NOT|NEVER)[ \\t]+(?:FOR|ABOUT|REGARDING)(?:[ \\t]+ORDER)?|\\b(?:NOT|EXCLUDE|EXCLUDING|EXCEPT)(?:[ \\t]+(?:FOR|ORDER))?|\\b(?:DO[ \\t]+NOT|DON['’]T)[ \\t]+USE(?:[ \\t]+ORDER)?)[ \\t:：#=-]*${escape(id)}(?![A-Z0-9])`).test(text);
  const mentioned=extractOrderIds(text);
  const excluded=new Set([...split(email.order_ids),...relatedOrders,...mentioned].map(id=>String(id).toUpperCase()).filter(negated));
  if(excluded.has(order))return {included:false,pending:true,possible_order_ids:[]};
  const metadata=split(email.order_ids).filter(id=>!nonOrderNumber(id)&&!excluded.has(id));
  const related=[...relatedOrders].map(id=>String(id).toUpperCase()).filter(id=>!nonOrderNumber(id)&&!excluded.has(id));
  const isOrder=id=>!nonOrderNumber(id)&&(!/^\d{15}$/.test(id)||metadata.includes(id)||related.includes(id)||orderContext(id));
  const current=[...new Set([...mentioned.filter(id=>!excluded.has(id)&&isOrder(id)),...related.filter(id=>isOrder(id)&&
    new RegExp(`(?<![A-Z0-9])${escape(id)}(?![A-Z0-9])`).test(text))])];
  if(current.length)return {included:current.includes(order),pending:current.length>1,possible_order_ids:current.sort()};
  if(metadata.length===1)return {included:metadata[0]===order,pending:excluded.size>0,possible_order_ids:metadata};
  const possible=metadata.length?metadata:related;
  return {included:possible.includes(order),pending:possible.length>1||excluded.size>0,possible_order_ids:[...possible].sort()};
}
module.exports={addressOrderScope};
