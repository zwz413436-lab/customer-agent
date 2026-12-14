function createNoReviewSync({db,pool,broadcast=()=>{}}){
 const has=table=>!!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(table);
 const selected=cid=>!!db.prepare(`SELECT 1 FROM conversation_labels cl JOIN labels l ON l.id=cl.label_id
   WHERE cl.conversation_id=? AND l.name='无需索评'`).get(cid);
 const active=new Map();
 async function sync(cid){
  if(active.has(cid))return active.get(cid);
  if(!selected(cid))return {updated:0};
  const operation=(async()=>{
   const orders=new Set();
   const add=text=>String(text||'').split(/[,，\s]+/).filter(Boolean).forEach(id=>orders.add(id.toUpperCase()));
   add(db.prepare('SELECT order_ids FROM conversations WHERE conversation_id=?').get(cid)?.order_ids);
   if(has('emails'))for(const row of db.prepare('SELECT order_ids FROM emails WHERE conversation_id=?').all(cid))add(row.order_ids);
   if(has('order_item'))for(const row of db.prepare('SELECT order_id FROM order_item WHERE conversation_id=?').all(cid))add(row.order_id);
   const ids=has('follow_up_jobs')?db.prepare('SELECT record_id FROM follow_up_jobs WHERE conversation_id=?').all(cid).map(r=>r.record_id):[];
   const result=await pool.query(`UPDATE after_sales.records SET review_requested_flag=false,follow_up_plan='已回访',version=version+1,updated_at=now()
     WHERE deleted_at IS NULL AND (review_requested_flag IS DISTINCT FROM false OR follow_up_plan IS DISTINCT FROM '已回访') AND
       (extra->'service_sync'->>'conversation_id'=$1 OR
        (NULLIF(extra->'service_sync'->>'conversation_id','') IS NULL AND
         (upper(order_number)=ANY($2::text[]) OR record_id::text=ANY($3::text[]))))`,[cid,[...orders],ids]);
   if(result.rowCount){
    broadcast('review_requirement_updated',{conversation_id:cid,updated:result.rowCount});
    broadcast('follow_up_status_updated',{conversation_id:cid,updated:result.rowCount,follow_up_plan:'已回访'});
   }
   return {updated:result.rowCount};
  })();
  active.set(cid,operation);
  try{return await operation;}finally{active.delete(cid);}
 }
 async function flush(){
  const rows=db.prepare(`SELECT DISTINCT cl.conversation_id FROM conversation_labels cl JOIN labels l ON l.id=cl.label_id WHERE l.name='无需索评'`).all();
  for(const row of rows)try{await sync(row.conversation_id);}catch{/* The persistent label is retried on the next scan. */}
 }
 return {sync,flush};
}
function startNoReviewSync({db,broadcast}){
 let actualPool;
 const pool={query(...args){
  if(!actualPool){const {Pool}=require('../table-manager/node_modules/pg');actualPool=new Pool({...require('../table-manager/postgres').readPostgresConfig(),max:1,connectionTimeoutMillis:3000,statement_timeout:5000});actualPool.on('error',()=>{});}
  return actualPool.query(...args);
 }};
 const service=createNoReviewSync({db,pool,broadcast});let running;
 const flush=()=>{if(!running)running=service.flush().finally(()=>{running=null;});return running;};
 const startup=setImmediate(()=>void flush()),timer=setInterval(()=>void flush(),30000);timer.unref();
 return {...service,flush,async close(){clearImmediate(startup);clearInterval(timer);await running;await actualPool?.end();}};
}
module.exports={createNoReviewSync,startNoReviewSync};
