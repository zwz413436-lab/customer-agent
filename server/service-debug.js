// Isolated database only: never imported by the production server.
const crypto=require('crypto');
const privateKey=/api.?key|token|secret|password|authorization|webhook|customer_email|customer_name|prompt|raw_response/i;
function safe(value){
 if(Array.isArray(value))return value.map(safe);
 if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).filter(([key])=>!privateKey.test(key)).map(([key,v])=>[key,safe(v)]));
 return value;
}
function createDebugStore(db){
 db.exec(`CREATE TABLE IF NOT EXISTS sandbox_debug_run (
  run_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, status TEXT NOT NULL, duration_ms REAL, payload TEXT NOT NULL DEFAULT '{}')`);
 // A process restart cannot continue an in-flight request. Keep the fact visible.
 db.prepare("UPDATE sandbox_debug_run SET status='interrupted',finished_at=? WHERE status='running'").run(new Date().toISOString());
 return {
  start(id){const run=crypto.randomUUID();db.prepare("INSERT INTO sandbox_debug_run(run_id,conversation_id,started_at,status) VALUES(?,?,?,'running')").run(run,id,new Date().toISOString());return run;},
  finish(id,status,duration,result={}){const payload=safe({nodes:result.debug_trace||[],result:Object.fromEntries(Object.entries(result).filter(([k])=>k!=='debug_trace'))});db.prepare('UPDATE sandbox_debug_run SET status=?,finished_at=?,duration_ms=?,payload=? WHERE run_id=?').run(status,new Date().toISOString(),duration,JSON.stringify(payload),id);},
  list(id){return db.prepare('SELECT * FROM sandbox_debug_run WHERE conversation_id=? ORDER BY rowid DESC LIMIT 50').all(id).map(({payload,...row})=>({...row,...JSON.parse(payload)}));}
 };
}
module.exports={createDebugStore};
