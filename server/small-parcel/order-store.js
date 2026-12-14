function channelUsageCategory({ hasBattery, urgent }) {
  return (hasBattery ? 'battery' : 'normal') + (urgent ? '_urgent' : '_standard');
}

function initializeOrderStore(db) {
  const attempts=require('../operation-attempts').createOperationAttempts(db);
  const atomic=fn=>{if(typeof db.transaction==='function')return db.transaction(fn)();db.exec('BEGIN IMMEDIATE');try{const result=fn();db.exec('COMMIT');return result;}catch(error){db.exec('ROLLBACK');throw error;}};
  db.exec(`
    CREATE TABLE IF NOT EXISTS small_parcel_order_submissions (
      reference TEXT PRIMARY KEY,
      status TEXT NOT NULL CHECK (status IN ('pending', 'submitted', 'unconfirmed')),
      quote_json TEXT NOT NULL,
      carrier_order_id TEXT,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) STRICT;
  `);
  const find = db.prepare(`
    SELECT status, quote_json, carrier_order_id AS carrierOrderId
    FROM small_parcel_order_submissions WHERE reference = ?
  `);
  const claim = db.prepare(`
    INSERT INTO small_parcel_order_submissions (reference, status, quote_json)
    VALUES (?, 'pending', ?)
    ON CONFLICT(reference) DO NOTHING
  `);
  const complete = db.prepare(`
    UPDATE small_parcel_order_submissions
    SET status = ?, carrier_order_id = ?, updated_at = CURRENT_TIMESTAMP
    WHERE reference = ? AND (status = 'pending' OR (status = 'unconfirmed' AND ? IS NOT NULL))
  `);
  const beijingDate = db.prepare(
    "SELECT date(created_at, '+8 hours') AS order_date FROM small_parcel_order_submissions WHERE reference = ?"
  );
  const submittedChannels = db.prepare(
    "SELECT json_extract(quote_json, '$.channelCode') AS channelCode, count(*) AS uses " +
    "FROM small_parcel_order_submissions WHERE status='submitted' AND carrier_order_id IS NOT NULL " +
    "AND json_extract(quote_json, '$.usageCategory')=? GROUP BY 1"
  );
  return {
    beijingOrderDate(reference) {
      return beijingDate.get(reference)?.order_date ?? undefined;
    },
    channelUses(category) {
      return new Map(submittedChannels.all(category).filter(row => row.channelCode).map(row => [row.channelCode, row.uses]));
    },
    find(reference) {
      const row = find.get(reference);
      if (!row) return undefined;
      const { usageCategory, ...quote } = JSON.parse(row.quote_json);
      return { status: row.status, carrierOrderId: row.carrierOrderId, quote,recovery:attempts.recovery('parcel','parcel',reference) };
    },
    claim(reference, quote, usageCategory, retryToken,payload) {
      return atomic(()=>{
        if(retryToken){
          const old=find.get(reference),recovery=attempts.recovery('parcel','parcel',reference);
          if(old?.status!=='unconfirmed'||old.carrierOrderId||!recovery.can_retry||recovery.retry_token!==retryToken)return false;
          if(!attempts.begin('parcel','parcel',reference,{quote,usageCategory,payload},retryToken))return false;
          return Number(db.prepare("UPDATE small_parcel_order_submissions SET status='pending',quote_json=?,updated_at=CURRENT_TIMESTAMP WHERE reference=? AND status='unconfirmed' AND carrier_order_id IS NULL").run(JSON.stringify({...quote,usageCategory}),reference).changes)===1;
        }
        if(Number(claim.run(reference, JSON.stringify({ ...quote, usageCategory })).changes)!==1)return false;
        if(!attempts.begin('parcel','parcel',reference,{quote,usageCategory,payload}))throw Error('parcel_attempt_claim_failed');
        return true;
      });
    },
    complete(reference, carrierOrderId, outcome) {
      complete.run(carrierOrderId === null ? 'unconfirmed' : 'submitted', carrierOrderId, reference, carrierOrderId);
      const attempt=attempts.latest('parcel','parcel',reference);
      if(attempt)attempts.complete(attempt.attempt_key,carrierOrderId?'succeeded':outcome?.rejected?'rejected':'unknown',outcome||{carrierOrderId});
    },
  };
}

module.exports = { initializeOrderStore, channelUsageCategory };
