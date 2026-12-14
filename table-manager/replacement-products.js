const fs=require('node:fs');
const path=require('node:path');
const types=['灯','变压器','连接器','遥控器','插针','伞灯灯头','光感器'];
const text=v=>String(v??'').trim();
const join=values=>[...new Set(values.map(text).filter(Boolean))].join('|')||null;
function classify(value) {
 const found=new Set();
 let rest=text(value);
 for(const [kind,pattern] of [
  ['伞灯灯头',/伞灯灯头|伞灯头|umbrella\s*(?:lamp\s*)?head/gi],
  ['光感器',/光感器|光敏传感器|光感定时器|photocell/gi],
  ['遥控器',/遥控器|remote\s*control/gi],
  ['插针',/插针|地插|ground\s*stake/gi],
  ['连接器',/连接器|接线器|connector/gi],
  ['变压器',/变压器|电源|transformer/gi],
 ])rest=rest.replace(pattern,()=>{found.add(kind);return '';});
 if(/灯|\blights?\b|\blamps?\b/i.test(rest))found.add('灯');
 return [...found];
}
function replacementFields(row,catalog) {
 const sync=row.extra?.service_sync||{};
 const items=Array.isArray(sync.items)?sync.items:[];
 const structured=items.map(i=>i.replacement_sku||i.replacement_msku).filter(Boolean);
 const summary=text(row.replacement_product)||text(row.resolution).match(/补发商品[：:]([^\n]*?)(?=；(?:审批|补发|退换货|退款|关联补发单|退货工单)[：:]|$)/)?.[1]||'';
 const inputs=structured.length?structured:[sync.replacement_sku||sync.replacement_msku||summary].filter(Boolean);
 const matches=catalog.filter(p=>inputs.some(input=>[p.sku,p.msku].filter(Boolean).some(sku=>{
  const escaped=sku.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
  return new RegExp('(?<![A-Za-z0-9_-])'+escaped+'(?![A-Za-z0-9_-])','i').test(input);
 })));
 const kinds=new Set(matches.flatMap(p=>classify(p.name)||[]));
 // Catalog names describe the replacement itself; avoid classifying its category
 // as a whole lamp when the name identifies a lamp part.
 for(const p of matches)if(!classify(p.name).length)classify(p.primary).forEach(k=>kinds.add(k));
 if(!matches.length)inputs.flatMap(classify).forEach(k=>kinds.add(k));
 return {kind:join(types.filter(k=>kinds.has(k))),primary:join(matches.map(p=>p.primary)),
  secondary:join(matches.map(p=>p.secondary)),inventory:join(matches.map(p=>p.inventory))};
}
let workbookCache;
function loadCatalog(db,workbookPath=process.env.PRODUCT_INFO_WORKBOOK||path.resolve(__dirname,'../../../售后Agent项目梳理/RAG材料/产品/产品信息_2.0.xlsx')) {
 let catalog=[];
 if(fs.existsSync(workbookPath)) {
  const stamp=fs.statSync(workbookPath).mtimeMs;
  if(workbookCache?.path!==workbookPath||workbookCache.stamp!==stamp) {
   const X=require('xlsx'),book=X.readFile(workbookPath);
   const rows=X.utils.sheet_to_json(book.Sheets['源数据']||book.Sheets[book.SheetNames[0]]);
   workbookCache={path:workbookPath,stamp,rows:rows.filter(r=>text(r['内部SKU'])).map(r=>({
    sku:text(r['内部SKU']),msku:text(r.SKU),name:text(r['产品名称']),primary:text(r['一级分类']),
    secondary:text(r['二级分类']),inventory:text(r['库存分类'])}))};
  }
  catalog=workbookCache.rows;
 }
 if(db) {
  const map=new Map(catalog.map(p=>[p.sku,p]));
  for(const row of db.prepare('SELECT sku,seller_sku,name_zh,category_zh,attributes_zh FROM product WHERE active=1').all()) {
   let attrs={};try{attrs=JSON.parse(row.attributes_zh||'{}');}catch{}
   const old=map.get(row.sku)||{};
   map.set(row.sku,{sku:row.sku,msku:row.seller_sku||old.msku,name:row.name_zh||old.name,
    primary:row.category_zh||old.primary,secondary:attrs['二级分类']||old.secondary,
    inventory:attrs['库存分类']||old.inventory});
  }
  catalog=[...map.values()];
 }
 return catalog;
}
async function refreshReplacementFields(pool,db,catalog=loadCatalog(db)) {
 const {rows}=await pool.query('SELECT record_id,version,replacement_product,resolution,secondary_category,extra FROM after_sales.records WHERE deleted_at IS NULL');
 let changed=0;
 for(const row of rows) {
  const result=replacementFields(row,catalog);
  const additions={replacement_kind:result.kind,primary_category:result.primary,inventory_category:result.inventory};
  const secondary=result.secondary||row.secondary_category||null;
  if(Object.entries(additions).every(([k,v])=>(row.extra?.[k]??null)===v)&&secondary===(row.secondary_category||null))continue;
  const update=await pool.query(`UPDATE after_sales.records SET extra=extra || $1::jsonb,secondary_category=$2,version=version+1,updated_at=now()
    WHERE record_id=$3 AND version=$4 AND deleted_at IS NULL`,[JSON.stringify(additions),secondary,row.record_id,row.version]);
  changed+=update.rowCount;
 }
 return {checked:rows.length,changed};
}
module.exports={replacementFields,loadCatalog,refreshReplacementFields};
