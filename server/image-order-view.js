const {latestInbound}=require('./latest-inbound');
function readImageOrders(db,cid){
 if(!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_order_batch'").get())return [];
 const latest=latestInbound(db,cid)?.message_id;
 const reviewTable=db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_review'").get();
 const revision=reviewTable?db.prepare("SELECT coalesce(max(id),0) n FROM service_review WHERE conversation_id=? AND action='select_issue'").get(cid).n:0;
 return db.prepare('SELECT message_id,status,reason,version,fact_revision,actor,updated_at FROM image_order_batch WHERE conversation_id=? ORDER BY updated_at DESC').all(cid).map(b=>({...b,context_message_id:latest,context_revision:revision,
  tasks:db.prepare('SELECT id,attachment_id,status,error_code,result_json FROM image_order_task WHERE message_id=?').all(b.message_id).map(({result_json,...t})=>{
   let result;try{result=JSON.parse(result_json||'null');}catch{result=null;}
   return {...t,result:result?{...result,candidates:(result.candidates||[]).map(({records,...c})=>c),
    initial_candidates:(result.initial_candidates||[]).map(({records,...c})=>c)}:null};
  })}));
}
module.exports={readImageOrders};
