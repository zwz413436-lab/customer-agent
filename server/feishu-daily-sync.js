const {createProductSync} = require('./feishu-product-sync');
const {createManualSync} = require('./feishu-manual-sync');

async function syncSnapshot({db,root,appToken,tableId,records,readRecord,download,validatePdf}) {
  const byId = new Map();
  const skus = new Set();
  if (!records.length) throw Error('empty_feishu_product_snapshot');
  for (const {record_id:id,fields} of records) {
    if (!id || !fields || typeof fields !== 'object') throw Error('invalid_feishu_record');
    const value = fields['内部SKU'];
    if (value == null || value === '') continue;
    if (typeof value !== 'string') throw Error('invalid_feishu_internal_sku');
    const sku = value.trim();
    if (!sku) continue;
    if (skus.has(sku) || byId.has(id)) throw Error('duplicate_feishu_sku_or_record');
    skus.add(sku);
    byId.set(id,{fields,sku,url:fields['说明书']});
  }
  if (!byId.size) throw Error('empty_feishu_product_catalog');
  const products = createProductSync({db,tableId,readRecord:async id=>byId.get(id)});
  const manuals = createManualSync({db,root,appToken,tableId,download,validatePdf,
    readRecord:async id=>readRecord(id)});
  const summary = {products:{},manuals:{},failed:[]};
  const sourceFor = db.prepare('SELECT source_url FROM product_manual_source WHERE product_sku=?').pluck();
  const {parseSource} = require('./feishu-manual-sync');
  const count = (group,status)=>{ group[status]=(group[status]||0)+1; };
  for (const [id,{sku,url}] of byId) {
    const event = {file_token:appToken,table_id:tableId,
      action_list:[{record_id:id,action:'record_edited'}]};
    try {
      const [status] = await products.handleEvent(event);
      count(summary.products,status);
      if (status==='skipped') continue;
    } catch (error) {
      summary.failed.push({sku,step:'product',error:error.message});
      continue;
    }
    try {
      const source = parseSource(url);
      const previous = parseSource(sourceFor.get(sku));
      if (!source || (source.token===previous?.token && source.folder===previous?.folder)) continue;
      const [status] = await manuals.handleEvent(event);
      count(summary.manuals,status);
    } catch (error) {
      summary.failed.push({sku,step:'manual',error:error.message});
    }
  }
  return summary;
}

module.exports = {syncSnapshot};
