const schema = `CREATE TABLE IF NOT EXISTS refund_submission_attempts (
  conversation_id TEXT NOT NULL,request_key TEXT NOT NULL,attempt_key TEXT NOT NULL,
  amount TEXT NOT NULL,currency TEXT NOT NULL,operator TEXT NOT NULL,status TEXT NOT NULL,
  result TEXT,started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,completed_at TEXT,
  PRIMARY KEY(conversation_id,request_key,attempt_key),
  FOREIGN KEY(conversation_id,request_key) REFERENCES refund_requests(conversation_id,request_key) ON DELETE CASCADE
);`;
function createRefundAttemptAudit(db) {
  const insert=db.prepare(`INSERT INTO refund_submission_attempts
    (conversation_id,request_key,attempt_key,amount,currency,operator,status) VALUES(?,?,?,?,?,?,'submitting')`);
  const update=db.prepare(`UPDATE refund_submission_attempts SET status=?,result=?,completed_at=CURRENT_TIMESTAMP
    WHERE conversation_id=? AND request_key=? AND attempt_key=? AND status='submitting'`);
  return {
    begin(row,key,operator){insert.run(row.conversation_id,row.request_key,key,row.amount,row.currency,operator || '客服');},
    complete(row,key,result){update.run(result?.status || 'unknown',JSON.stringify(result || {status:'unknown'}),
      row.conversation_id,row.request_key,key);},
  };
}
module.exports={schema,createRefundAttemptAudit};
