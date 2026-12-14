const clean=value=>typeof value==='string'?value.trim():'';

function installMcfNameSchema(db){
 db.exec(`CREATE TABLE IF NOT EXISTS order_item_name_fallback (
  conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
  order_id TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(conversation_id,order_id))`);
}

function saveMcfNames(db,cid,orderId,data){
 if(!data||data.order_id!==orderId||!['ok','empty','unavailable'].includes(data.status)){
  db.prepare('DELETE FROM order_item_name_fallback WHERE conversation_id=? AND order_id=?').run(cid,orderId);return;
 }
 db.prepare(`INSERT INTO order_item_name_fallback VALUES(?,?,?) ON CONFLICT(conversation_id,order_id)
  DO UPDATE SET payload=excluded.payload`).run(cid,orderId,JSON.stringify(data));
}

function addMcfDisplayNames(db,cid,rows){
 if(!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_item_name_fallback'").get())return rows;
 const read=db.prepare('SELECT payload FROM order_item_name_fallback WHERE conversation_id=? AND order_id=?');
 const enriched=new Map();
 for(const orderId of new Set(rows.map(row=>row.order_id))){
  const orderRows=rows.filter(row=>row.order_id===orderId);
  const eligible=orderRows.filter(row=>row.source!=='lingxing_mcf'&&!clean(row.local_product_name)&&!clean(row.sku));
  if(!eligible.length)continue;
  let data;try{data=JSON.parse(read.get(cid,orderId)?.payload||'null');}catch{continue;}
  if(!data||data.order_id!==orderId||data.status!=='ok'||!Array.isArray(data.candidates)||
    !Number.isFinite(data.checked_at)||Date.now()-data.checked_at>15*60*1000||data.checked_at>Date.now()+60000)continue;
  const candidates=data.candidates.filter(item=>item&&clean(item.name));const used=new Set();
  // Keep components of already identified standalone products out of the kit name.
  candidates.forEach((item,index)=>{
   if(orderRows.some(row=>(clean(row.local_product_name)||clean(row.sku))&&
    (row.source!=='lingxing_amazon'||item.shop_id===row.shop_id)&&
    ((clean(row.sku)&&item.sku===row.sku)||(clean(row.seller_sku)&&item.msku===row.seller_sku&&
     orderRows.filter(other=>other.seller_sku===row.seller_sku).length===1))))used.add(index);
  });
  for(const row of eligible){
   const matches=candidates.map((item,index)=>({item,index})).filter(({item})=>clean(row.seller_sku)&&item.msku===row.seller_sku&&
    (row.source!=='lingxing_amazon'||item.shop_id===row.shop_id));
   if(matches.length===1&&rows.filter(item=>item.order_id===orderId&&item.seller_sku===row.seller_sku).length===1){
    enriched.set(row.id,{mcf_display_name:matches[0].item.name});used.add(matches[0].index);
   }
  }
  const unresolved=eligible.filter(row=>!enriched.has(row.id));
  if(unresolved.length===1){
   const row=unresolved[0];
   const components=candidates.map((item,index)=>({item,index})).filter(({item,index})=>!used.has(index)&&
    (row.source!=='lingxing_amazon'||item.shop_id===row.shop_id));
   const names=[...new Set(components.map(({item})=>clean(item.name)))];
   if(names.length&&(!clean(row.seller_sku)||orderRows.filter(other=>other.seller_sku===row.seller_sku).length===1)){
    // Display projection only: the persisted sales identity and SKU stay intact.
    enriched.set(row.id,{mcf_display_name:names.join(' / '),mcf_component_names:names});
    for(const {index} of components)used.add(index);
   }
  }
  const names=[...new Set(candidates.filter((_item,index)=>!used.has(index)).map(item=>item.name))];
  if(names.length)enriched.set(eligible[0].id,{...enriched.get(eligible[0].id),mcf_order_names:names});
 }
 return rows.map(row=>enriched.has(row.id)?{...row,...enriched.get(row.id)}:row);
}

module.exports={installMcfNameSchema,saveMcfNames,addMcfDisplayNames};
