const {createHash}=require('node:crypto');
const {parseWarranty}=require('./product-import');

const direct={'\u4ea7\u54c1\u540d\u79f0':'name_zh',SKU:'seller_sku',ASIN:'asin','\u4e00\u7ea7\u5206\u7c7b':'category_zh','\u4fdd\u4fee\u65f6\u95f4':'warranty_raw_zh'};
const attributes=['FNSKU','\u72b6\u6001','\u4e9a\u9a6c\u900a\u94fe\u63a5','\u4e8c\u7ea7\u5206\u7c7b','\u5305\u88c5\u6570\u91cf(\u652f/\u5957)','\u957f','\u5bbd','\u9ad8','\u91cd\u91cf'];
const skuKey='\u5185\u90e8SKU';
attributes.push('店铺');
attributes.push('负责人');
const warrantyReasons=new Set(['missing_warranty','limited_lifetime_requires_policy','zero_warranty_requires_review','warranty_unit_unconfirmed','unrecognized_warranty','warranty_conflict']);
function clean(v){
  if(Array.isArray(v))return v.map(clean).join('').trim();
  if(v&&typeof v==='object')return clean(v.link??v.text??v.value);
  return String(v??'').trim();
}

function ownerText(value) {
  if (Array.isArray(value)) return [...new Set(value.map(ownerText).filter(Boolean))].join('、');
  if (value && typeof value === 'object') return ownerText(value.name ?? value.text ?? value.value);
  return String(value ?? '').trim();
}

function createProductSync({db,tableId,readRecord}){
  db.exec(`CREATE TABLE IF NOT EXISTS feishu_product_record (
    table_id TEXT NOT NULL, record_id TEXT NOT NULL, sku TEXT NOT NULL REFERENCES product(sku),
    PRIMARY KEY(table_id,record_id), UNIQUE(table_id,sku)
  )`);
  const lookup=db.prepare('SELECT * FROM product WHERE sku=?');
  const binding=db.prepare('SELECT sku FROM feishu_product_record WHERE table_id=? AND record_id=?').pluck();
  const bind=db.prepare('INSERT INTO feishu_product_record VALUES (?,?,?) ON CONFLICT(table_id,record_id) DO NOTHING');
  const priorRecord=db.prepare(`SELECT sku FROM product WHERE json_valid(source_zh)
    AND json_extract(source_zh,'$.table_id')=? AND json_extract(source_zh,'$.record_id')=?`).pluck();
  const fieldsToWrite=[...Object.values(direct),'warranty_kind','warranty_months','review_reasons','source_version','source_zh','attributes_zh'];
  const insertKeys=['sku',...fieldsToWrite,'name_en','source_en','attributes_en'];
  const insert=db.prepare('INSERT INTO product ('+insertKeys.join(',')+') VALUES ('+insertKeys.map(k=>'@'+k).join(',')+')');
  const update=db.prepare('UPDATE product SET '+fieldsToWrite.map(k=>k+'=@'+k).join(',')+", imported_at=datetime('now') WHERE sku=@sku");
  const revision=db.prepare('INSERT OR IGNORE INTO product_revision(sku,source_version,payload) VALUES (?,?,?)');

  const apply=db.transaction((recordId,fields)=>{
    const sku=clean(fields[skuKey]);
    const known=binding.get(tableId,recordId)||priorRecord.get(tableId,recordId);
    if(known&&sku&&sku!==known)throw Error('feishu_product_sku_changed');
    const name=clean(fields[Object.keys(direct)[0]]);
    if(!sku)return 'skipped';
    const old=lookup.get(sku);
    if(!name&&!old)return 'skipped';
    if(old){
      const source=JSON.parse(old.source_zh);
      if(source?.table_id===tableId&&source.record_id&&source.record_id!==recordId)throw Error('feishu_product_duplicate_sku');
      bind.run(tableId,recordId,sku);
    }
    const next=old?{...old}:{sku,name_en:'',source_en:'{}',attributes_en:'{}',review_reasons:'[]'};
    const attrs=old?JSON.parse(old.attributes_zh):{};
    for(const [key,col] of Object.entries(direct)){
      const value=clean(fields[key]);
      if(col==='name_zh'&&!value)continue;
      next[col]=value||null;
      if(!old||clean(attrs[key])!==value)attrs[key]=value||null;
    }
    for(const key of attributes){
      const value=key==='负责人'?ownerText(fields[key]):clean(fields[key]);
      if(!old||clean(attrs[key])!==value){
        attrs[key]=value?(typeof attrs[key]==='number'&&Number.isFinite(Number(value))?Number(value):value):null;
      }
    }
    attrs[skuKey]=sku;
    next.attributes_zh=JSON.stringify(attrs);
    if(!old||clean(next.warranty_raw_zh)!==clean(old.warranty_raw_zh)){
      const warranty=parseWarranty(next.warranty_raw_zh,'months');
      next.warranty_kind=warranty.kind;
      next.warranty_months=warranty.months;
      const reasons=JSON.parse(next.review_reasons).filter(r=>!warrantyReasons.has(r));
      if(warranty.reason)reasons.push(warranty.reason);
      if(!next.name_en?.trim()&&!reasons.includes('missing_product_name'))reasons.push('missing_product_name');
      next.review_reasons=JSON.stringify(reasons);
    }
    if(old&&fieldsToWrite.every(k=>next[k]===old[k]))return 'unchanged';
    next.source_zh=JSON.stringify({type:'feishu_bitable',table_id:tableId,record_id:recordId});
    const versionKeys=insertKeys.filter(k=>k!=='source_version');
    next.source_version=createHash('sha256').update(JSON.stringify(versionKeys.map(k=>next[k]))).digest('hex');
    (old?update:insert).run(next);
    if(!old)bind.run(tableId,recordId,sku);
    revision.run(sku,next.source_version,JSON.stringify(lookup.get(sku)));
    return old?'updated':'inserted';
  });
  async function handleEvent(event){
    const ids=new Set((event.action_list||[]).filter(x=>x.record_id&&
      ['record_added','record_edited'].includes(x.action)).map(x=>x.record_id));
    const results=[];
    for(const id of ids){
      const record=await readRecord(id);
      results.push(apply.immediate(id,record.fields||{}));
    }
    return results;
  }
  return {handleEvent};
}
// Backfill this newly supported field without replaying older catalog values.
function backfillProductOwners({db,tableId,records}) {
  const lookup=db.prepare('SELECT * FROM product WHERE sku=?');
  const binding=db.prepare('SELECT 1 FROM feishu_product_record WHERE table_id=? AND record_id=? AND sku=?');
  const update=db.prepare('UPDATE product SET attributes_zh=?,source_version=?,imported_at=datetime(\'now\') WHERE sku=?');
  const revision=db.prepare('INSERT OR IGNORE INTO product_revision(sku,source_version,payload) VALUES (?,?,?)');
  return db.transaction(()=>{
    let count=0;
    for(const record of records){
      if(!Object.hasOwn(record.fields||{},'负责人'))continue;
      const sku=clean(record.fields[skuKey]);
      const old=lookup.get(sku);
      if(!old)continue;
      const source=JSON.parse(old.source_zh);
      if(!(source.table_id===tableId&&source.record_id===record.record_id)&&
        !binding.get(tableId,record.record_id,sku))throw Error('feishu_product_owner_binding_mismatch');
      const attrs=JSON.parse(old.attributes_zh);
      const owner=ownerText(record.fields.负责人)||null;
      if(attrs.负责人===owner)continue;
      attrs.负责人=owner;
      const attributes=JSON.stringify(attrs);
      const version=createHash('sha256').update(old.source_version+'\n'+attributes).digest('hex');
      update.run(attributes,version,sku);
      revision.run(sku,version,JSON.stringify(lookup.get(sku)));
      count++;
    }
    return count;
  })();
}
module.exports={createProductSync,backfillProductOwners};
