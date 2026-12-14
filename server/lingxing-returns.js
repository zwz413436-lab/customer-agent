const base = '/basicOpen/customerService';
const success = result => result?.code === 0 || result?.code === '0';
const text = value => typeof value === 'string' ? value.trim() : '';
const digits = value => typeof value === 'number' && !Number.isSafeInteger(value) ? '' : String(value ?? '');
function numericId(value) {
  const id = digits(value);
  if (!/^[1-9]\d*$/.test(id)) throw new Error('lingxing_return_order_fields_missing');
  return JSON.rawJSON(id);
}

function createLingxingReturnActions(request,{warehouseId,flowId,warehouseType}) {
  if (!/^[1-9]\d*$/.test(warehouseId || '') || !flowId || !['1','3'].includes(warehouseType)) return {};

  async function prepareWorkOrder(row,approval,details) {
    const reasonUuid = text(details?.reason_uuid);
    if (!/^[1-9]\d{0,29}$/.test(reasonUuid)) return {error:'lingxing_return_reason_required'};
    const lineId = approval?.product?.platform_item_id;
    if (!lineId || !approval?.product?.seller_sku) return {error:'lingxing_return_order_fields_missing'};
    const result = await request('/pb/mp/order/v2/list',{
      offset:0,length:20,platform_order_nos:[row.order_id],platform_code:['10001'],order_status:6,
    });
    if (!success(result) || !Array.isArray(result.data?.list)) throw new Error('lingxing_return_order_lookup_failed');
    const matches = result.data.list.flatMap(order => (order.item_info || [])
      .filter(item => item.platform_order_no === row.order_id && String(item.order_item_no) === String(lineId)
        && item.msku === approval.product.seller_sku)
      .map(item => ({order,item})));
    if (matches.length !== 1) return {error:'lingxing_return_order_not_resolved'};
    const [{order,item}] = matches;
    const tracking = (Array.isArray(order.logistics_info) ? order.logistics_info : [order.logistics_info])
      .map(info => text(info?.tracking_no)).filter(Boolean);
    const ordered = Number(item.quantity);
    if (Number(order.status) !== 6 || tracking.length !== 1 || !text(order.site_code) ||
        order.amount_currency !== approval.product.currency ||
        !text(item.title) || !text(item.product_no) || !text(item.unit_price_amount) ||
        !text(item.local_product_name) || !text(item.local_sku) || !Number.isSafeInteger(ordered)) {
      return {error:'lingxing_return_order_fields_missing'};
    }
    const quantities = await request(base+'/returnOrder/getReturnQty',{orderItemNo:[String(lineId)]});
    if (!success(quantities) || !Array.isArray(quantities.data?.returnQty)) throw new Error('lingxing_return_quantity_lookup_failed');
    const matchingQty = quantities.data.returnQty.filter(entry => String(entry.orderItemNo) === String(lineId));
    const alreadyReturned = matchingQty.length === 1 ? Number(matchingQty[0].num) : NaN;
    if (!Number.isSafeInteger(alreadyReturned) || alreadyReturned < 0 || alreadyReturned + row.quantity > ordered) {
      return {error:'lingxing_return_quantity_unverified'};
    }
    const purchaseSeconds = Number(order.global_purchase_time);
    if (!Number.isSafeInteger(purchaseSeconds) || purchaseSeconds <= 0 || purchaseSeconds >= 1e11) {
      return {error:'lingxing_return_order_fields_missing'};
    }
    const purchaseTime = new Date((purchaseSeconds + 8*3600)*1000).toISOString().slice(0,19).replace('T',' ');
    return {payload:{
      platformOrderNos:[row.order_id],type:2,platform:1,source:1,salesType:1,
      wpType:Number(warehouseType),returnWid:numericId(warehouseId),storeId:numericId(order.store_id),
      globalOrderNo:numericId(order.global_order_no),globalPurchaseTime:purchaseTime,
      siteCode:order.site_code,trackingNo:tracking[0],reasonUuid,
      cutOff:0,hasPrediction:0,logisticsType:1,createManualWork:0,
      remark:'Local after-sales request '+row.request_key,
      afterInfoList:[{
        title:item.title,pid:numericId(matchingQty[0].pid),asin:item.product_no,handlerType:2,
        afterSaleQuantity:row.quantity,afterRemark:row.reason,unitPriceAmount:item.unit_price_amount,
        quantity:ordered,returnQuantity:alreadyReturned,sellerSku:item.msku,productName:item.local_product_name,
        orderItemNo:String(lineId),platformOrderNo:row.order_id,sku:item.local_sku,itemId:numericId(item.id),
        amountCurrency:order.amount_currency,
      }],
    }};
  }

  async function createWorkOrder(row) {
    const created = await request(base+'/workOrder/add',row.preparedPayload);
    const id = success(created) ? text(created.data) : '';
    if (!id) return {status:'unknown',request_id:text(created?.request_id)};
    try {
      const submitted = await request(base+'/workOrder/auditFlow/summit',{businessIdList:[id],flowId});
      if (success(submitted) && submitted.data?.successList?.includes(id)) {
        return {status:'accepted',work_order_id:id,request_id:text(submitted.request_id)};
      }
    } catch {
      // Preserve the known work order ID for manual reconciliation.
    }
    return {status:'unknown',request_id:id};
  }

  return {prepareWorkOrder,createWorkOrder};
}

module.exports = {createLingxingReturnActions};
