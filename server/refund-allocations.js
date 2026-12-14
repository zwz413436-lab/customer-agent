const schema=`CREATE TABLE IF NOT EXISTS refund_allocations (
  conversation_id TEXT NOT NULL, request_key TEXT NOT NULL, order_item_id TEXT NOT NULL, amount TEXT NOT NULL,
  PRIMARY KEY(conversation_id,request_key,order_item_id),
  FOREIGN KEY(conversation_id,request_key) REFERENCES refund_requests(conversation_id,request_key) ON DELETE CASCADE
);`;
function normalizeAllocations(input,total,items,selected){
  if(!Array.isArray(input)||!input.length||input.length>50||!Array.isArray(items)||input.length!==items.length)return null;
  const ids=new Set(items.map(item=>String(item.order_item_id))),seen=new Set();let sum=0;
  const result=[];
  for(const value of input){
    if(typeof value?.order_item_id!=='string'||!ids.has(value.order_item_id)||seen.has(value.order_item_id)||
      typeof value.amount!=='string'||!/^\d{1,9}(?:\.\d{1,2})?$/.test(value.amount)||!(Number(value.amount)>0))return null;
    seen.add(value.order_item_id);const cents=Math.round(Number(value.amount)*100);sum+=cents;
    result.push({order_item_id:value.order_item_id,amount:(cents/100).toFixed(2)});
  }
  if(ids.size!==items.length||!seen.has(String(selected))||!Number.isFinite(Number(total))||Math.abs(Number(total)*100-sum)>0.000001)return null;
  return result.sort((a,b)=>a.order_item_id.localeCompare(b.order_item_id));
}
module.exports={schema,normalizeAllocations};
