function createShipmentNotifications({ db, webhook, request = globalThis.fetch }) {
  const url = URL.parse(webhook);
  if (url?.origin !== 'https://open.feishu.cn'
      || url.username || url.password || url.search || url.hash
      || !/^\/open-apis\/bot\/v2\/hook\/[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(url.pathname)) {
    throw new Error('Invalid Feishu shipment webhook');
  }

  db.exec(`
    CREATE TABLE IF NOT EXISTS small_parcel_shipment_notifications (
      reference TEXT PRIMARY KEY,
      original_order_id TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'waiting',
      message TEXT,
      next_attempt INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0,
      remote_code INTEGER
    ) STRICT;
  `);
  const register = db.prepare(`
    INSERT OR IGNORE INTO small_parcel_shipment_notifications (reference, original_order_id) VALUES (?, ?)
  `);
  const waiting = db.prepare(`
    SELECT original_order_id FROM small_parcel_shipment_notifications WHERE reference = ? AND status = 'waiting'
  `);
  const enqueue = db.prepare(`
    UPDATE small_parcel_shipment_notifications SET status = 'queued', message = ?
    WHERE reference = ? AND status = 'waiting'
  `);
  const due = db.prepare(`
    SELECT reference, message, attempts FROM small_parcel_shipment_notifications
    WHERE status = 'queued' AND next_attempt <= ? ORDER BY next_attempt, reference LIMIT 8
  `);
  const claim = db.prepare(`
    UPDATE small_parcel_shipment_notifications SET status = 'sending', attempts = attempts + 1
    WHERE reference = ? AND status = 'queued' AND next_attempt <= ?
  `);
  const finish = db.prepare(`
    UPDATE small_parcel_shipment_notifications SET status = ?, remote_code = ?, next_attempt = ?
    WHERE reference = ? AND status = 'sending'
  `);

  function confirm(record) {
    if (!record?.carrierOrderId) return;
    const row = waiting.get(record.reference);
    if (!row) return;
    const message = [
      '小件发货 · 递四方建单成功',
      '原订单号 ' + row.original_order_id,
      '补发编号 ' + record.reference,
      record.selectedChannelCode && '渠道 ' + record.selectedChannelCode,
      '运单号 ' + (record.trackingNumber || '待递四方返回'),
    ].filter(Boolean).join('\n');
    enqueue.run(message, record.reference);
  }

  async function send(row) {
    if (!claim.run(row.reference, Date.now()).changes) return;
    let status = 'unknown';
    let code = null;
    let nextAttempt = 0;
    try {
      const response = await request(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ msg_type: 'text', content: { text: row.message } }),
        redirect: 'error',
        signal: AbortSignal.timeout(10000),
      });
      const result = await response.json().catch(() => null);
      code = Number.isInteger(result?.code) ? result.code
        : Number.isInteger(result?.StatusCode) ? result.StatusCode : null;
      if (response.ok && code === 0) status = 'sent';
      else if (response.status === 429 && row.attempts < 4) {
        status = 'queued';
        nextAttempt = Date.now() + 60000 * (row.attempts + 1);
      } else if (code !== null || (response.status >= 400 && response.status < 500)) {
        status = 'failed';
      }
    } catch {
      // An interrupted response does not show whether Feishu already delivered the message.
    }
    finish.run(status, code, nextAttempt, row.reference);
  }

  let running;
  function flush() {
    if (!running) {
      running = (async () => {
        for (const row of due.all(Date.now())) await send(row);
      })().finally(() => { running = null; });
    }
    return running;
  }

  return { register: (reference, orderId) => register.run(reference, orderId), confirm, flush };
}

module.exports = { createShipmentNotifications };
