const {installAddressSchema,saveOrderAddressSnapshot,complete}=require('./address-resolution');
const text=value=>typeof value==='string'?value.trim():'';
// Accept an explicitly named shipping object only. Never infer a destination
// from a shop's country, buyer phone, billing address or tracking event location.
function shippingAddress(raw) {
  return {
    receiver:text(raw.receiver||raw.name||raw.Name),phone:text(raw.phone||raw.phone_number||raw.Phone),
    address1:text(raw.address1||raw.address_line1||raw.AddressLine1),
    address2:text(raw.address2||raw.address_line2||raw.AddressLine2),city:text(raw.city||raw.City),
    region:text(raw.region||raw.state_or_region||raw.StateOrRegion),
    postcode:text(raw.postcode||raw.postal_code||raw.PostalCode),country_code:text(raw.country_code||raw.CountryCode).toUpperCase(),
  };
}
function syncOrderAddresses(db,cid,orderId,result,errorCode=null,expectedShops=null) {
  installAddressSchema(db);
  if(errorCode){saveOrderAddressSnapshot(db,cid,orderId,{source:'platform',status:'error',addresses:[],error_code:errorCode});return 'error';}
  if(![0,'0',200,'200'].includes(result?.code)||!Array.isArray(result.data))throw Error('invalid_order_response');
  if(result.data.some(row=>(['mcf','multi_platform'].includes(row._source)?row._requested_order_id:row.amazon_order_id)!==orderId))throw Error('order_address_identity_mismatch');
  if(!expectedShops&&db.prepare("SELECT 1 FROM sqlite_master WHERE name='order_item'").get())expectedShops=db.prepare('SELECT DISTINCT shop_id FROM order_item WHERE conversation_id=? AND order_id=? AND active=1').all(cid,orderId).map(r=>String(r.shop_id));
  // Historical MCF rows may contain only the first matching shop. They do
  // not establish which shipping address owns a cross-shop fulfillment.
  const scoped=expectedShops?.length ? result.data.filter(row=>row._source==='mcf'||expectedShops.includes(String(row.sid))) : result.data;
  const ambiguous=new Set(scoped.map(row=>String(row.sid))).size>1;
  const addresses=ambiguous?[]:scoped.map(row=>{
    const explicit=row.shipping_address||row.shippingAddress||row._shipping_address;
    if(explicit&&typeof explicit==='object')return shippingAddress(explicit);
    // Real platform response observed on 2026-11-18: explicit flat shipping
    // fields exist even when shipping_address is an empty string.
    if(Object.hasOwn(row,'address_line1')||Object.hasOwn(row,'postal_code'))return shippingAddress(row);
    return null;
  }).filter(Boolean);
  const status=addresses.length ? addresses.some(a=>Object.values(a).some(v=>/\*|暂停显示|脱敏|masked|redacted/i.test(v))) ? 'redacted'
    : addresses.every(complete) ? 'complete' : 'partial' : ambiguous?'ambiguous_shop':'not_provided';
  saveOrderAddressSnapshot(db,cid,orderId,{source:'platform',status,addresses});
  return status;
}
module.exports={syncOrderAddresses,shippingAddress};
