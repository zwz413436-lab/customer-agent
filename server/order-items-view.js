const has=(db,name)=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);

function readOrderItems(db,conversationId,today=new Date(Date.now()+8*3600000).toISOString().slice(0,10)){
 if(!has(db,'order_item'))return [];
 const rows=db.prepare('SELECT * FROM order_item WHERE conversation_id=? AND active=1 ORDER BY id').all(conversationId);
 const lookup=rows.length&&has(db,'product')?db.prepare(`SELECT sku,warranty_kind,warranty_months,source_version
  FROM product WHERE sku=? AND active=1`):null;
 const result=rows.map(row=>{
  const product=row.sku&&lookup?lookup.get(row.sku):null;
  const expiry=row.warranty_expires_on||null;
  const purchase=row.purchase_at?.trim().slice(0,10).replaceAll('/','-');
  const status=expiry&&purchase&&purchase<=today&&expiry!==today
   ? (today<expiry?'in_warranty':'out_of_warranty') : 'unknown';
  return {...row,warranty_expires_on:expiry,warranty_status:status,warranty_policy:product?{sku:product.sku,kind:product.warranty_kind,
   months:product.warranty_months,source_version:product.source_version}:null};
 });
 return require('./mcf-name-store').addMcfDisplayNames(db,conversationId,result);
}

module.exports={readOrderItems};
