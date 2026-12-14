const {reshipmentOrderColumn}=require('./reshipment-identifiers');
const {installMcfLogisticsSchema,normalizeMcfLogistics,readMcfLogistics,saveMcfLogistics}=require('./mcf-logistics');
const has=(db,table)=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(table);
function createMcfLogisticsLookup({db,queryMcfLogistics}){
 installMcfLogisticsSchema(db);
 return async function lookup(row){
  const id=String(row.mcf_tracking||'').trim();
  const unavailable=()=>({...normalizeMcfLogistics({seller_fulfillment_order_id:id}),query_status:'unavailable'});
  if(!id||id.length>300)return unavailable();
  const existing=db.prepare('SELECT shop_id FROM mcf_logistics_snapshot WHERE order_id=?').get(id);
  const bound=has(db,'reshipments')?db.prepare(`SELECT DISTINCT shop_id FROM reshipments WHERE ${reshipmentOrderColumn(db)}=?`).all(id):[];
  const known=bound.length===1?Number(bound[0].shop_id):existing?Number(existing.shop_id):null;
  let sids=known?[known]:has(db,'order_item')?db.prepare('SELECT DISTINCT shop_id FROM order_item WHERE active=1 AND shop_id IS NOT NULL ORDER BY shop_id').all().map(r=>Number(r.shop_id)):[];
  sids=[...new Set(sids.filter(sid=>Number.isSafeInteger(sid)&&sid>0))];
  const found=[];let failed=false;
  for(const sid of sids){
   try{
    const response=await queryMcfLogistics(id,sid);
    if(![0,'0',200,'200'].includes(response?.code)||!Array.isArray(response.data)){failed=true;continue;}
    const matches=response.data.filter(order=>order?.seller_fulfillment_order_id===id&&String(order.sid)===String(sid));
    if(matches.length>1){failed=true;continue;}
    if(matches.length===1)found.push({sid,order:matches[0]});
   }catch{failed=true;}
  }
  if(found.length===1&&!failed)return saveMcfLogistics(db,{order_id:id,shop_id:found[0].sid},found[0].order);
  const missing=known?saveMcfLogistics(db,{order_id:id,shop_id:known},null):unavailable();
  // Internal signal distinguishes a completed empty lookup from an upstream
  // failure so unattended jobs can retry without exposing upstream messages.
  return failed?{...missing,lookup_failed:true}:missing;
 };
}
module.exports={createMcfLogisticsLookup};
