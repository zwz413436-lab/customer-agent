// Read settled product Principal only; settlement net amounts also contain fees.
async function refundedPrincipal({request,order,shopId,item,currency}) {
  const start=String(order.purchase_date_local).slice(0,10);
  const end=new Date(start+'T00:00:00Z');end.setUTCDate(end.getUTCDate()+1);
  const events=new Map();let offset=0,expected;
  do {
    const page=await request('/erp/sc/routing/amzod/order/afterSaleList',{
      sid:String(shopId),amazon_order_id_list:[order.amazon_order_id],date_type:2,
      start_date:start,end_date:end.toISOString().slice(0,10),after_type:'1',offset,length:100,
    });
    const total=Number(page?.total);
    if(![0,'0',200,'200'].includes(page?.code)||!Array.isArray(page.data)||
        !Number.isSafeInteger(total)||total<0||total>10000||
        (expected!==undefined&&total!==expected)||(!page.data.length&&offset<total))return NaN;
    expected=total;
    for(const entry of page.data){
      if(entry.amazon_order_id!==order.amazon_order_id||Number(entry.sid)!==shopId)continue;
      if(entry.total_refund_amount_currency_code!==currency&&entry.total_refund_amount_currency_code!=='$')return NaN;
      if(!Array.isArray(entry.item_list))return NaN;
      for(const event of entry.item_list){
        if(event.after_type!=='退款')continue;
        if(event.msku!==item.seller_sku||(event.order_item_id&&String(event.order_item_id)!==String(item.order_item_id)))return NaN;
        const key=event.md5_v3||event.md5_new||event.md5||event.fid;
        const amounts=event.refund_amount_details?.filter(detail=>detail.type==='Principal');
        if(!key||!amounts?.length)return NaN;
        let principal=0;
        for(const fee of amounts){
          const value=String(fee.amount??'').replace('$','').trim();
          if(!/^-\d+(?:\.\d+)?$/.test(value))return NaN;
          const amount=Math.abs(Number(value))*100;
          if(!Number.isSafeInteger(Math.round(amount))||Math.abs(amount-Math.round(amount))>0.000001)return NaN;
          principal+=Math.round(amount);
        }
        if(events.has(String(key))&&events.get(String(key))!==principal)return NaN;
        events.set(String(key),principal);
      }
    }
    offset+=page.data.length;
    if(offset>expected)return NaN;
  }while(offset<expected);
  const sum=[...events.values()].reduce((total,amount)=>total+amount,0);
  return Number.isSafeInteger(sum)&&events.size?sum:NaN;
}
module.exports={refundedPrincipal};
