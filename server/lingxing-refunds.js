const accepted = result => result?.code === 0 || result?.code === '0';
const text = value => typeof value === 'string' ? value.trim() : '';
const {refundedPrincipal}=require('./refund-history');

function cents(value) {
  const match = /^(\d{1,9})(?:\.(\d{1,2}))?$/.exec(String(value ?? ''));
  return match ? Number(match[1])*100 + Number((match[2] || '').padEnd(2,'0')) : NaN;
}

function createLingxingRefundActions({queryOrder,request,verifiedAmountUnit,testAmountOnly = false}) {
  if (!testAmountOnly && verifiedAmountUnit !== 'decimal-usd') return {};

  async function prepareRefund(row,approval) {
    if (testAmountOnly && (row.currency !== 'USD' || cents(row.amount) !== 1)) return {error:'refund_test_amount_only'};
    const response = await queryOrder(row.order_id);
    if (!accepted(response) || !Array.isArray(response.data)) throw new Error('refund_order_lookup_failed');
    const matches = response.data.filter(order=>order.amazon_order_id===row.order_id && Number(order.sid)===row.shop_id);
    if (matches.length!==1) return {error:'refund_order_unverified'};
    const [order] = matches;
    const items=order.item_list;
    if(!Array.isArray(items)||!items.length||!items.some(item=>String(item.order_item_id)===row.order_item_id))return {error:'refund_single_item_required'};
    const explicit=row.allocations?.length?require('./refund-allocations').normalizeAllocations(row.allocations,row.amount,items,row.order_item_id):null;
    if(items.length>1&&!explicit)return {error:'refund_single_item_required'};
    if(row.allocations?.length&&!explicit)return {error:'invalid_refund_allocation'};
    const amounts=new Map((explicit||[{order_item_id:row.order_item_id,amount:row.amount}]).map(entry=>[entry.order_item_id,cents(entry.amount)]));
    const purchaseDate=text(order.purchase_date_local),date=new Date(purchaseDate.replace(' ','T')+'Z');
    if(!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(purchaseDate)||!Number.isFinite(date.getTime())||
        order.order_status!=='Shipped'||order.currency!=='USD'||row.currency!==order.currency)return {error:'refund_order_or_amount_unverified'};
    for(const item of items){
      const amount=amounts.get(String(item.order_item_id)),ordered=Number(item.quantity_ordered),shipped=Number(item.quantity_shipped);
      if(!text(item.seller_sku)||!text(item.asin)||!text(item.title)||!Number.isSafeInteger(ordered)||ordered<1||shipped!==ordered||
        !(cents(item.unit_price_amount)>0)||!(amount>0&&amount<=cents(item.item_price_amount)-cents(item.promotion_discount_amount)))return {error:'refund_order_or_amount_unverified'};
    }
    date.setUTCSeconds(date.getUTCSeconds()+1);
    const history=await request('/erp/sc/data/mws/orders',{
      sid:row.shop_id,date_type:1,start_date:purchaseDate,end_date:date.toISOString().slice(0,19).replace('T',' '),offset:0,length:1000,
    });
    if(!accepted(history)||!Array.isArray(history.data))throw new Error('refund_history_lookup_failed');
    const known=history.data.filter(order=>order.amazon_order_id===row.order_id&&Number(order.sid)===row.shop_id);
    if(Number(history.total)>history.data.length||known.length!==1||![0,'0',1,'1'].includes(known[0].is_return)||
       !Number.isFinite(cents(known[0].refund_amount))||![0,'0'].includes(known[0].is_mcf_order))return {error:'refund_history_unverified'};
    const data=[];
    for(const item of items){
      const knownRefunded=cents(row.known_refunded_amounts?.[item.order_item_id]??(String(item.order_item_id)===row.order_item_id?row.known_refunded_amount:'0.00')??'0.00');
      const refunded=cents(known[0].refund_amount)>0?await refundedPrincipal({request,order,shopId:row.shop_id,item,currency:row.currency}):0;
      if(!Number.isFinite(knownRefunded)||!Number.isSafeInteger(refunded)||refunded<knownRefunded||
         ([1,'1'].includes(known[0].is_return)&&refunded===0))return {error:'refund_history_unverified'};
      const amount=amounts.get(String(item.order_item_id));
      if(amount>cents(item.item_price_amount)-cents(item.promotion_discount_amount)-refunded)return {error:'refund_amount_exceeds_remaining'};
      const decimal=(amount/100).toFixed(2);
      data.push({orderItemId:item.order_item_id,asin:item.asin,sellerSku:item.seller_sku,title:item.title,
        quantityOrdered:Number(item.quantity_ordered),quantityShipped:Number(item.quantity_shipped),reason:'GeneralAdjustment',
        unitPriceAmount:cents(item.unit_price_amount)/100,itemRefundTotal:decimal,
        itemList:[{type:'Principal',currencyCode:'USD',amount:cents(item.item_price_amount)/100,refundedPrice:(refunded/100).toFixed(2),returnAmount:decimal}],
      });
    }
    return {payload:{sid:row.shop_id,amazonOrderId:row.order_id,purchaseDateLocal:purchaseDate,data}};
  }

  async function submitRefund(row) {
    if (testAmountOnly && (row.currency !== 'USD' || cents(row.amount) !== 1 ||
        row.preparedPayload?.data?.length !== 1 ||
        row.preparedPayload.data[0].itemRefundTotal !== '0.01' ||
        row.preparedPayload.data[0].itemList?.length !== 1 ||
        row.preparedPayload.data[0].itemList[0].returnAmount !== '0.01')) {
      return {status:'rejected',request_id:null};
    }
    const result = await request('/basicOpen/openapi/salesOrder/refundOrder',row.preparedPayload);
    return {status:accepted(result) && !result.error_details?.length ? 'accepted' : 'unknown',
      request_id:text(result?.request_id) || null,upstream_code:result?.code ?? null,
      upstream_message:text(result?.message || result?.msg),error_details:result?.error_details ?? []};
  }

  return {prepareRefund,submitRefund};
}

module.exports = {createLingxingRefundActions,cents};
