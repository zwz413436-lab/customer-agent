const {createHash,randomUUID}=require('node:crypto');

function createOperationAttempts(db){
 db.exec(`CREATE TABLE IF NOT EXISTS after_sales_operation_attempts(
  id INTEGER PRIMARY KEY,kind TEXT NOT NULL,scope TEXT NOT NULL,request_key TEXT NOT NULL,
  attempt_key TEXT NOT NULL UNIQUE,status TEXT NOT NULL,payload_hash TEXT NOT NULL,payload_json TEXT NOT NULL,
  result_json TEXT,started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,completed_at TEXT);
  CREATE INDEX IF NOT EXISTS after_sales_attempt_scope ON after_sales_operation_attempts(kind,scope,request_key,id);
  CREATE TABLE IF NOT EXISTS after_sales_recovery_evidence(
  id INTEGER PRIMARY KEY,kind TEXT NOT NULL,scope TEXT NOT NULL,request_key TEXT NOT NULL,
  outcome TEXT NOT NULL,operator TEXT NOT NULL,reference TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);`);
 const latest=db.prepare('SELECT * FROM after_sales_operation_attempts WHERE kind=? AND scope=? AND request_key=? ORDER BY id DESC LIMIT 1');
 const insert=db.prepare(`INSERT INTO after_sales_operation_attempts(kind,scope,request_key,attempt_key,status,payload_hash,payload_json)
  SELECT ?,?,?,?,'submitting',?,? WHERE
  (SELECT attempt_key FROM after_sales_operation_attempts WHERE kind=? AND scope=? AND request_key=? ORDER BY id DESC LIMIT 1) IS ?`);
 const complete=db.prepare('UPDATE after_sales_operation_attempts SET status=?,result_json=?,completed_at=CURRENT_TIMESTAMP WHERE attempt_key=? AND status=\'submitting\'');
 const evidence=db.prepare('INSERT INTO after_sales_recovery_evidence(kind,scope,request_key,outcome,operator,reference) VALUES(?,?,?,?,?,?)');
 return {
  latest:(kind,scope,key)=>latest.get(kind,scope,key),
  begin(kind,scope,key,payload,expected=null){
   const old=latest.get(kind,scope,key);
   if(old && (old.attempt_key!==expected || old.status!=='rejected'))return null;
   const token=randomUUID(),json=JSON.stringify(payload);
   return Number(insert.run(kind,scope,key,token,createHash('sha256').update(json).digest('hex'),json,kind,scope,key,expected).changes)?token:null;
  },
  complete(token,status,result){complete.run(status,JSON.stringify(result??null),token);},
  import(kind,scope,key,status,payload,result){
   if(latest.get(kind,scope,key))return;
   const token=this.begin(kind,scope,key,payload);if(token)this.complete(token,status,result);
  },
  recovery(kind,scope,key){const row=latest.get(kind,scope,key);return {can_retry:row?.status==='rejected',retry_token:row?.status==='rejected'?row.attempt_key:null};},
  evidence:(kind,scope,key,outcome,operator,reference)=>evidence.run(kind,scope,key,outcome,operator,reference),
 };
}

// Only explicit pre-execution validation failures are proof of rejection.
function definiteRejection(result){
 const details=JSON.stringify(result?.error_details??[]);
 const raw=details+' '+String(result?.message??result?.msg??'');
 if(/already exists|duplicate|已存在|已经存在|重复|timeout|timed.?out|超时/i.test(raw))return false;
 return /InvalidInput|no inventory available|库存不足|无可用库存|当前缺失物品|需要输入不需要退款的物品信息|参数.{0,12}(错误|缺失|不合法)|invalid parameter|missing required/i.test(raw);
}
function hasUnresolvedFulfillment(db,orderId,exclude={}){
 const exists=name=>db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name);
 if(exists('after_sales_fulfillment_locks')){
  const lock=db.prepare('SELECT * FROM after_sales_fulfillment_locks WHERE original_order_id=?').get(orderId);
  if(lock&&(lock.kind!==exclude.kind||lock.request_key!==exclude.key||lock.kind==='reship'&&lock.scope!==exclude.scope))return true;
 }
 if(exists('reshipments')){
  const rows=db.prepare("SELECT conversation_id,request_key FROM reshipments WHERE original_order_id=? AND status IN ('submitting','unknown')").all(orderId);
  if(rows.some(row=>exclude.kind!=='reship'||row.conversation_id!==exclude.scope||row.request_key!==exclude.key))return true;
 }
 if(exists('small_parcel_after_sales_attempts')&&exists('small_parcel_shipments')){
  const rows=db.prepare(`SELECT s.reference,s.reason FROM small_parcel_after_sales_attempts a JOIN small_parcel_shipments s ON s.reference=a.reference
   WHERE a.original_order_id=? AND s.carrier_order_id IS NULL AND s.status<>'completed'`).all(orderId);
  for(const row of rows){
   if(exclude.kind==='parcel'&&row.reference===exclude.key)continue;
   if(row.reason==='carrier_rejected'&&exists('after_sales_operation_attempts')){
    const attempt=db.prepare("SELECT status FROM after_sales_operation_attempts WHERE kind='parcel' AND scope='parcel' AND request_key=? ORDER BY id DESC LIMIT 1").get(row.reference);
    if(attempt?.status==='rejected')continue;
   }
   return true;
  }
 }
 return false;
}
function createFulfillmentLock(db){
 db.exec('CREATE TABLE IF NOT EXISTS after_sales_fulfillment_locks(original_order_id TEXT PRIMARY KEY,kind TEXT NOT NULL,scope TEXT NOT NULL,request_key TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)');
 return {
  claim(orderId,kind,scope,key){
   db.prepare('INSERT OR IGNORE INTO after_sales_fulfillment_locks(original_order_id,kind,scope,request_key) VALUES(?,?,?,?)').run(orderId,kind,scope,key);
   const row=db.prepare('SELECT * FROM after_sales_fulfillment_locks WHERE original_order_id=?').get(orderId);
   return row.kind===kind&&row.scope===scope&&row.request_key===key;
  },
  release:(orderId,kind,scope,key)=>db.prepare('DELETE FROM after_sales_fulfillment_locks WHERE original_order_id=? AND kind=? AND scope=? AND request_key=?').run(orderId,kind,scope,key),
 };
}
module.exports={createOperationAttempts,definiteRejection,hasUnresolvedFulfillment,createFulfillmentLock};
