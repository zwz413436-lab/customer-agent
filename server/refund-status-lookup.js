const {cents}=require('./lingxing-refunds');
const accepted=response=>[0,'0',200,'200'].includes(response?.code);
const labels={pending_confirmation:'待确认退款',ready:'待提交退款',submitting:'退款处理中',
  processing:'退款处理中',unknown:'待核实',failed:'退款失败',succeeded:'退款成功'};
function refundPrincipal(item,currency) {
  const details=Array.isArray(item.refund_amount_details)?item.refund_amount_details:null;
  const amounts=details?details.filter(detail=>detail.type==='Principal').map(detail=>detail.amount):[item.refund_amount];
  if(!amounts.length)return NaN;
  const symbol={USD:'$',EUR:'€',GBP:'£'}[currency]||currency;
  let total=0;
  for(const amount of amounts) {
    const text=String(amount??'').trim().replace(symbol,'').trim();
    if(!/^-\d+(?:\.\d+)?$/.test(text))return NaN;
    total+=Math.abs(Number(text))*100;
  }
  return total;
}
function eventInstant(item) {
  const iso=String(item.after_time_iso||'');
  return /(?:Z|[+-]\d{2}:\d{2})$/i.test(iso)?Date.parse(iso):NaN;
}
function references(value){
  try{const refs=JSON.parse(value);if(Array.isArray(refs)&&refs.length&&refs.every(ref=>typeof ref==='string'&&ref))return refs;}catch{}
  return value?[String(value)]:[];
}

function createRefundStatusLookup({db,queryOrder,request}) {
  return async row=>{
    const binding=row.extra?.service_sync;
    let requests=db.prepare('SELECT * FROM refund_requests WHERE order_id=?').all(row.order_number);
    let boundKey=binding?.request_key;
    if(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='refund_replacements'").get()){
      const links=db.prepare('SELECT conversation_id,old_request_key FROM refund_replacements').all();
      requests=requests.filter(request=>!links.some(link=>link.conversation_id===request.conversation_id&&link.old_request_key===request.request_key));
      if(binding?.conversation_id&&boundKey){
        const seen=new Set();
        while(!seen.has(boundKey)){
          seen.add(boundKey);const next=db.prepare('SELECT new_request_key FROM refund_replacements WHERE conversation_id=? AND old_request_key=?').get(binding.conversation_id,boundKey);
          if(!next)break;boundKey=next.new_request_key;
        }
      }
    }
    const acceptedRequests=requests.filter(r=>r.upstream_request_id && ['processing','succeeded'].includes(r.status));
    const candidates=binding?.conversation_id && binding?.request_key
      ? requests.filter(r=>r.conversation_id===binding.conversation_id && r.request_key===boundKey)
      : acceptedRequests.length===1?acceptedRequests:requests;
    if(!candidates.length)return null;
    if(candidates.length!==1)return {status:'待核实'};
    const refund=candidates[0];
    if(refund.status==='failed')return {status:labels.failed};
    if(['pending_confirmation','ready'].includes(refund.status))return {status:labels[refund.status]};
    const response=await queryOrder(refund.order_id);
    if(!accepted(response)||!Array.isArray(response.data))throw Error('refund_order_unavailable');
    const matches=response.data.filter(o=>o.amazon_order_id===refund.order_id && Number(o.sid)===refund.shop_id);
    if(matches.length!==1)return {status:'待核实'};
    const order=matches[0];
    const allocationRows=db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='refund_allocations'").get()
      ?db.prepare('SELECT order_item_id,amount FROM refund_allocations WHERE conversation_id=? AND request_key=?').all(refund.conversation_id,refund.request_key):[];
    const lines=order.item_list?.filter(i=>String(i.order_item_id)===refund.order_item_id)||[];
    if(lines.length!==1||!lines[0].seller_sku||order.currency!==refund.currency)return {status:'待核实'};
    const uniqueSku=order.item_list.filter(item=>item.seller_sku===lines[0].seller_sku).length===1;
    const start=String(order.purchase_date_local||'').slice(0,10);
    const date=new Date(start+'T00:00:00Z');
    if(!Number.isFinite(date.getTime())||date.toISOString().slice(0,10)!==start)return {status:'待核实'};
    date.setUTCDate(date.getUTCDate()+1);
    const end=date.toISOString().slice(0,10);
    const items=[];
    let offset=0,total;
    do {
      const page=await request('/erp/sc/routing/amzod/order/afterSaleList',{
        sid:String(refund.shop_id),amazon_order_id_list:[refund.order_id],date_type:2,
        start_date:start,end_date:end,after_type:'1',offset,length:100,
      });
      if(!accepted(page)||!Array.isArray(page.data))throw Error('refund_history_unavailable');
      total=Number(page.total);
      if(!Number.isSafeInteger(total)||total<0||(!page.data.length&&offset<total))throw Error('refund_history_incomplete');
      for(const o of page.data) {
        if(o.amazon_order_id!==refund.order_id||Number(o.sid)!==refund.shop_id)continue;
        if(o.total_refund_amount_currency_code!==({'USD':'$','EUR':'€','GBP':'£'}[refund.currency]||refund.currency))continue;
        for(const item of o.item_list||[]) {
          const expected=allocationRows.length>1?order.item_list.filter(line=>allocationRows.some(a=>a.order_item_id===String(line.order_item_id))):lines;
          if(item.after_type==='退款' && expected.some(line=>line.seller_sku===item.msku))items.push(item);
        }
      }
      offset+=page.data.length;
      if(offset>10000)throw Error('refund_history_incomplete');
    }while(offset<total);
    const since=Date.parse(String(refund.confirmed_at||refund.created_at||'').slice(0,19).replace(' ','T')+'Z');
    const settled=items.filter(item=>Number.isFinite(refundPrincipal(item,refund.currency)) &&
      Boolean(item.md5_v3||item.md5_new||item.md5||item.fid));
    const others=requests.filter(r=>!(r.conversation_id===refund.conversation_id&&r.request_key===refund.request_key)&&
      !['pending_confirmation','ready','failed'].includes(r.status));
    const used=others.filter(r=>r.status==='succeeded'&&r.result_reference).flatMap(r=>references(r.result_reference));
    const usedReferences=new Set(used);
    const compatible=items.filter(item=>{
      return Math.abs(refundPrincipal(item,refund.currency)-cents(refund.amount))<0.001 &&
        (uniqueSku || String(item.order_item_id||'')===String(refund.order_item_id)) &&
        eventInstant(item)>=since &&
        Boolean(item.md5_v3||item.md5_new||item.md5||item.fid) &&
        !usedReferences.has(String(item.md5_v3||item.md5_new||item.md5||item.fid));
    });
    // A single settled refund must match a single submitted local request.
    const sameOrder=acceptedRequests.length?acceptedRequests:requests.filter(r=>!['pending_confirmation','ready','failed'].includes(r.status));
    const previousSettled=others.every(r=>r.status==='succeeded'&&r.result_reference)&&usedReferences.size===used.length;
    const soleRequest=sameOrder.length===1&&sameOrder[0].conversation_id===refund.conversation_id&&sameOrder[0].request_key===refund.request_key;
    if(allocationRows.length>1&&(soleRequest||previousSettled)){
      const matches=allocationRows.map(allocation=>{
        const line=order.item_list.find(line=>String(line.order_item_id)===allocation.order_item_id);
        return items.filter(item=>line&&item.msku===line.seller_sku&&String(item.order_item_id||'')===allocation.order_item_id&&
          Math.abs(refundPrincipal(item,refund.currency)-cents(allocation.amount))<0.001&&eventInstant(item)>=since&&
          Boolean(item.md5_v3||item.md5_new||item.md5||item.fid)&&!usedReferences.has(String(item.md5_v3||item.md5_new||item.md5||item.fid)));
      });
      const refs=matches.filter(events=>events.length===1).map(([item])=>String(item.md5_v3||item.md5_new||item.md5||item.fid));
      if(matches.every(events=>events.length===1)&&new Set(refs).size===allocationRows.length&&
         allocationRows.reduce((sum,a)=>sum+cents(a.amount),0)===cents(refund.amount)){
        return {status:'退款成功',reference:JSON.stringify(refs.sort()),amount:refund.amount,currency:refund.currency,scope:'request'};
      }
    }
    if(allocationRows.length<=1&&compatible.length===1 && (soleRequest||previousSettled)) {
      return {status:'退款成功',reference:String(compatible[0].md5_v3||compatible[0].md5_new||compatible[0].md5||compatible[0].fid),
        amount:refund.amount,currency:refund.currency,refunded_at:compatible[0].after_time,
        refunded_at_iso:compatible[0].after_time_iso,scope:'request'};
    }
    if(settled.length) {
      const matched=settled.filter(item=>Math.abs(refundPrincipal(item,refund.currency)-cents(refund.amount))<0.001);
      return {status:matched.length===1?'退款成功（订单已核实）':'订单已退款，本次待核实',
        scope:'order',amount:matched.length===1?(refundPrincipal(matched[0],refund.currency)/100).toFixed(2):null,
        currency:refund.currency,refunded_at:matched.length===1?matched[0].after_time:null,
        refunded_at_iso:matched.length===1?matched[0].after_time_iso:null};
    }
    return {status:refund.status==='succeeded'?'退款成功（本次待核实）':items.length?'待核实':labels[refund.status]||'待核实'};
  };
}
module.exports={createRefundStatusLookup};
