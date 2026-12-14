const {readOrderItems} = require('../server/order-items-view');
const {normalized,addressKey,complete} = require('../server/address-resolution');
const {orderNumber} = require('./duplicate-order-workbook');
const has = (db,table) => Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(table));
const parse = value => {try {return JSON.parse(value || '{}') || {};} catch {return {};}};
const text = value => typeof value === 'string' ? value.trim() : '';
const smallParcelOrderApplications = `SELECT conversation_id,request_key,
  CASE WHEN json_valid(details) THEN
    CASE WHEN nullif(json_extract(details,'$.small_parcel.carrierOrderId'),'') IS NOT NULL
      THEN json_extract(details,'$.small_parcel.originalOrderId') END
  END AS order_id FROM service_record_queue`;
const orderApplications = `
  SELECT conversation_id,request_key FROM return_requests WHERE order_id=@order
  UNION SELECT conversation_id,request_key FROM refund_requests WHERE order_id=@order
  UNION SELECT conversation_id,request_key FROM reshipments WHERE original_order_id=@order
  UNION SELECT conversation_id,request_key FROM return_approvals
    WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.product.order_id') END=@order
  UNION SELECT conversation_id,request_key FROM (${smallParcelOrderApplications}) WHERE order_id=@order`;

function date(value) {
  const input=text(value).slice(0,10).replaceAll('/','-');
  const parsed=new Date(input+'T00:00:00Z');
  return /^\d{4}-\d{2}-\d{2}$/.test(input)&&Number.isFinite(parsed.getTime())&&parsed.toISOString().slice(0,10)===input ? input : null;
}

function linkedContext(db,{conversationId,order,selection,originalItem,platformItemId,originalMsku,address,addressSourceLabel,allowOriginalAddress=true,caseDate,asOf,workbookOrders}) {
  let matches=order ? db.prepare('SELECT * FROM order_item WHERE conversation_id=? AND order_id=? AND active=1').all(conversationId,order) : [];
  if(originalItem)matches=matches.filter(item=>item.id===originalItem.id&&item.order_id===originalItem.order_id&&
    text(item.product_name)===text(originalItem.product_name)&&text(item.sku)===text(originalItem.sku));
  if (selection?.id != null) matches=matches.filter(item=>item.id===selection.id);
  else if (platformItemId) matches=matches.filter(item=>item.platform_item_id===platformItemId);
  else if (originalMsku) matches=matches.filter(item=>item.seller_sku===originalMsku);
  else if (selection?.sku) matches=matches.filter(item=>item.sku===selection.sku);
  const item=matches.length===1 ? matches[0] : null;
  const product=item?.sku&&has(db,'product') ? db.prepare('SELECT * FROM product WHERE sku=? AND active=1').get(item.sku) : null;
  const attrs=parse(product?.attributes_zh);
  const warranty=item?.id!=null ? readOrderItems(db,conversationId,caseDate).find(row=>row.id===item.id) : null;
  const applications=order ? db.prepare(`SELECT count(*) AS n FROM (${orderApplications})`).get({order}).n : null;
  const workbookCount=workbookOrders && orderNumber(order) ? workbookOrders.get(orderNumber(order)) ?? 0 : null;
  // Submitted destinations are immutable execution facts. An original order
  // snapshot is a fallback only; customer mail and UI selection are proposals.
  let addressSource=address ? addressSourceLabel || '补发已提交收货地址' : null;
  if (!address && allowOriginalAddress && order && has(db,'order_address_snapshot')) {
    const snapshots=db.prepare("SELECT * FROM order_address_snapshot WHERE conversation_id=? AND order_id=? AND source='platform'").all(conversationId,order);
    const unique=new Map();
    let valid=snapshots.length>0;
    for (const snapshot of snapshots) {
      const values=parse(snapshot.payload);
      if(snapshot.status!=='complete'||!Array.isArray(values)||!values.length) {valid=false;continue;}
      for(const value of values) {
        const candidate=normalized(value);
        if(!complete(candidate))valid=false;
        unique.set(addressKey(candidate),candidate);
      }
    }
    if(valid&&unique.size===1) {address=[...unique.values()][0];addressSource='原订单收货地址';}
  }
  address=address ? normalized(address) : null;
  const addressStatus=address ? '已记录' : '未提供';
  const fields={
    ...(workbookCount===null ? {} : {duplicate_order:workbookCount>1}),
    purchase_date:date(item?.purchase_at),
    under_warranty:warranty?.warranty_status==='in_warranty' ? true : warranty?.warranty_status==='out_of_warranty' ? false : null,
    assignee_label:text(attrs.负责人)||null,store_label:text(attrs.店铺)||null,
    buyer_name:text(address?.receiver)||null,buyer_phone:text(address?.phone)||null,
    buyer_address:[text(address?.address1),text(address?.address2)].filter(Boolean).join('\n')||null,
    buyer_city:text(address?.city)||null,buyer_state:text(address?.region)||null,buyer_postal_code:text(address?.postcode)||null,
  };
  return {item,fields,extraFields:{warranty_expires_on:date(item?.warranty_expires_on),customer_country:text(address?.country_code)||null,
      buyer_info_raw:address ? [fields.buyer_name,fields.buyer_address,
        [fields.buyer_city,fields.buyer_state,fields.buyer_postal_code].filter(Boolean).join(' '),
        text(address.country_code),fields.buyer_phone].filter(Boolean).join('\n') : null,
      address_status:addressStatus,address_reason:address ? '' : '未取得完整唯一的实际收货地址',
      address_source_message_id:null,address_candidates:null,address_source:addressSource},
    evidence:{order_item_id:item?.id ?? null,warranty_as_of:caseDate,application_count:applications,workbook_order_count:workbookCount,
      address_source:addressSource}};
}

module.exports={linkedContext,orderApplications,smallParcelOrderApplications};
