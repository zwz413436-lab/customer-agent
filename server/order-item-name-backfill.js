const {normalizeOrderItems} = require('./order-item-sync');
const {installOrderItemNameSchema} = require('./order-item-names');

const identity = ['id','conversation_id','order_id','source','shop_id','source_item_id','identity_kind',
  'platform_item_id','sku','seller_sku','asin','active'];
const upstreamIdentity = ['source','shop_id','source_item_id','identity_kind','platform_item_id','sku','seller_sku','asin'];
const equal = (left,right,keys) => keys.every(key => (left[key] ?? null) === (right[key] ?? null));

function backfillOrderItemNames(db,orderId,result,{dryRun=false,source,shopId}={}) {
  if(!dryRun)installOrderItemNameSchema(db);
  if (!Array.isArray(result?.data) || !result.data.length) throw Error('order_names_not_found');
  const incoming=normalizeOrderItems(orderId,result);
  const rows=db.prepare('SELECT * FROM order_item WHERE order_id=? ORDER BY id').all(orderId)
    .filter(row=>(!source || row.source===source) && (shopId==null || row.shop_id===String(shopId)));
  const read=db.prepare('SELECT * FROM order_item WHERE id=?');
  const update=dryRun?null:db.prepare(`UPDATE order_item SET product_title=COALESCE(?,product_title),
    local_product_name=COALESCE(?,local_product_name) WHERE id=?`);
  const transaction=db.transaction(()=>{
    const report={updated:0,unchanged:0,unmatched:0,missing_title:0,missing_local_name:0};
    for(const row of rows){
      // The existing thread repair archives duplicate rows with this exact suffix.
      // Resolve only their lookup identity; never rewrite the archived identifier.
      const suffix=':thread-repair:'+row.id;
      const lookup=row.active===0 && row.identity_kind==='lingxing_item_id' && row.source_item_id.endsWith(suffix)
        ? {...row,source_item_id:row.source_item_id.slice(0,-suffix.length)} : row;
      const matches=incoming.filter(item=>equal(lookup,item,upstreamIdentity));
      const current=read.get(row.id);
      if(matches.length!==1 || !current || !equal(row,current,identity)){report.unmatched++;continue;}
      const item=matches[0];
      if(!item.product_title)report.missing_title++;
      if(!item.local_product_name)report.missing_local_name++;
      if((!item.product_title || item.product_title===current.product_title) &&
        (!item.local_product_name || item.local_product_name===current.local_product_name)){report.unchanged++;continue;}
      if(!dryRun)update.run(item.product_title,item.local_product_name,row.id);
      report.updated++;
    }
    return report;
  });
  return dryRun?transaction():transaction.immediate();
}

module.exports={backfillOrderItemNames};
