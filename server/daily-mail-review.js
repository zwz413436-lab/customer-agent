const DAY_MS = 86_400_000;
const beijingDate = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
});

const schema = `
  CREATE TABLE IF NOT EXISTS daily_mail_badcases (
    message_id TEXT PRIMARY KEY REFERENCES emails(message_id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    marked_at TEXT NOT NULL DEFAULT (datetime('now'))
  );
  CREATE INDEX IF NOT EXISTS idx_review_feedback_draft
    ON review_feedback(conversation_id, suggestion_id, created_at);
  CREATE TABLE IF NOT EXISTS daily_mail_assessments (
    message_id TEXT PRIMARY KEY REFERENCES emails(message_id) ON DELETE CASCADE,
    verdict TEXT CHECK (verdict IN ('pass', 'fail')),
    opinion TEXT NOT NULL DEFAULT ''
  );
`;

function reviewDate(value, now = new Date()) {
  if (value === undefined) return beijingDate.format(new Date(now.getTime() - DAY_MS));
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const date = new Date(value + 'T00:00:00Z');
  return Number.isFinite(date.getTime()) && value < '9999-12-31' && date.toISOString().slice(0, 10) === value ? value : null;
}

function classify(row) {
  if (!row.original_body) return 'unlinked';
  const normalize = body => body.replace(/\r\n/g, '\n').trim();
  return normalize(row.original_body) === normalize(row.reply_body) ? 'unchanged' : 'edited';
}

// Legacy timestamps without an offset are stored in Beijing time.
function emailTimestamp(expression) {
  return `unixepoch(CASE
    WHEN substr(${expression}, -1) = 'Z' OR substr(${expression}, -6, 1) IN ('+', '-')
      THEN ${expression}
    ELSE ${expression} || '+08:00' END)`;
}

function parseObject(value) {
  try { return JSON.parse(value || '{}') || {}; } catch { return {}; }
}

// Use the delivered suggestion, never the conversation's newest draft.
function associationReader(db) {
  const has = name => Boolean(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?").get(name));
  const catalog = has('product') ? db.prepare('SELECT * FROM product').all() : [];
  const suggestion = has('agent_suggestions')
    ? db.prepare(has('agent_intents')
      ? `SELECT s.payload,i.intent_detail,i.intent,i.message_id AS source_message_id FROM agent_suggestions s LEFT JOIN agent_intents i ON i.id=s.agent_intent_id
          WHERE s.id=? AND s.conversation_id=?`
      : 'SELECT payload FROM agent_suggestions WHERE id=? AND conversation_id=?') : null;
  const items = has('order_item')
    ? db.prepare('SELECT * FROM order_item WHERE conversation_id=? AND active=1') : null;
  const legacy = has('orders') ? db.prepare('SELECT * FROM orders WHERE conversation_id=?') : null;
  const email = db.prepare('SELECT * FROM emails WHERE message_id=?');
  const conversation = db.prepare('SELECT * FROM conversations WHERE conversation_id=?');
  const split = value => String(value || '').split(/[,，\s]+/).filter(Boolean);
  const resolve = item => {
    let matches = item.sku ? catalog.filter(p => p.sku === item.sku) : [];
    if (!item.sku && item.seller_sku) matches = catalog.filter(p => p.seller_sku === item.seller_sku);
    if (!item.sku && !item.seller_sku && item.asin) matches = catalog.filter(p => p.asin === item.asin);
    const product = matches.length === 1 ? matches[0] : null;
    const owner = parseObject(product?.attributes_zh).负责人;
    return {
      order_id: item.order_id || '', sku: product?.sku || item.sku || '',
      product_name: product?.name_zh || product?.name_en || item.product_name || '',
      owners: typeof owner === 'string' ? [...new Set(owner.split(/[、,，;；\n]+/).map(s => s.trim()).filter(Boolean))] : [],
    };
  };
  return row => {
    const saved = suggestion?.get(row.suggestion_id ?? null, row.conversation_id);
    const payload = parseObject(saved?.payload);
    const detail = payload.service_snapshot || parseObject(saved?.intent_detail);
    const selected = detail.service_order_context?.selected_item;
    const product = detail.service_product_context;
    const publicPurchase = detail.service_classification?.request_purpose === 'purchase' &&
      (!saved?.intent || saved.intent === 'A') && !detail.service_classification?.order_request_guard &&
      detail.service_stage !== 'awaiting_order';
    let linked;
    if (publicPurchase) linked = product?.status === 'found' && product.sku ? [product] : [];
    else if (selected?.sku || selected?.order_id) linked = [selected];
    else if (product?.status === 'found' && product.sku) linked = [product];
    else {
      const snapshotOrders = Array.isArray(detail.order_ids) ? detail.order_ids.flatMap(split) : [];
      const sourceMail = email.get(saved?.source_message_id || '');
      const explicit = Array.isArray(detail.order_ids) ? snapshotOrders
        : saved ? (sourceMail?.conversation_id === row.conversation_id ? split(sourceMail.order_ids) : [])
        : [email.get(row.message_id)?.order_ids, email.get(row.incoming_message_id || '')?.order_ids].flatMap(split);
      const ids = new Set(explicit.length ? explicit : saved ? [] : split(conversation.get(row.conversation_id)?.order_ids));
      const active = items?.all(row.conversation_id) || [];
      const old = legacy?.all(row.conversation_id) || [];
      if (!ids.size && !saved) [...active, ...old].forEach(item => ids.add(item.order_id));
      linked = [];
      for (const orderId of ids) {
        const current = active.filter(item => item.order_id === orderId);
        const fallback = old.filter(item => item.order_id === orderId);
        linked.push(...(current.length ? current : fallback.length ? fallback : [{order_id: orderId}]));
      }
    }
    const unique = new Map();
    for (const item of linked) {
      const value = resolve(item);
      unique.set(JSON.stringify(value), value);
    }
    return [...unique.values()];
  };
}

function readDailyReview(db, date) {
  const associations = associationReader(db);
  const next = new Date(Date.parse(date + 'T00:00:00Z') + DAY_MS).toISOString().slice(0, 10);
  const feedback = db.prepare(`
    SELECT rating, comment, created_at FROM review_feedback
    WHERE conversation_id = ? AND suggestion_id = ?
    ORDER BY created_at, id
  `);
  const rows = db.prepare(`
    WITH daily AS (
    SELECT email.message_id, email.subject, email.conversation_id,
      COALESCE(delivery.sent_at, replace(substr(email.email_time, 1, 19), 'T', ' ')) AS sent_at,
      COALESCE(delivery.sent_at, email.email_time) AS sent_timestamp,
      COALESCE(NULLIF(TRIM(email.to_email), ''), NULLIF(TRIM(conversation.email), ''), '') AS customer_email,
      COALESCE(NULLIF(TRIM(email.customer_name), ''), NULLIF(TRIM(conversation.customer_name), ''), '') AS fallback_customer_name,
      delivery.suggestion_id, NULLIF(delivery.original_body, '') AS original_body, delivery.reply_body,
      COALESCE(delivery.smtp_body, delivery.reply_body, email.body_text, '') AS final_body,
      badcase.reason AS badcase_reason, assessment.verdict AS review_verdict,
      COALESCE(assessment.opinion, '') AS review_opinion
    FROM emails email
    LEFT JOIN conversations conversation ON conversation.conversation_id = email.conversation_id
    LEFT JOIN ai_reply_delivery delivery USING (message_id)
    LEFT JOIN daily_mail_badcases badcase USING (message_id)
    LEFT JOIN daily_mail_assessments assessment USING (message_id)
    WHERE email.direction = '发' AND (email.send_status IN ('已发送', 'sent') OR email.send_status IS NULL)
      AND ((delivery.sent_at >= @from AND delivery.sent_at < @to)
        OR (delivery.sent_at IS NULL AND email.email_time >= @from AND email.email_time < @to))
    )
    SELECT daily.*, incoming.message_id AS incoming_message_id, incoming.body_text AS incoming_body, incoming.email_time AS incoming_time,
      COALESCE(NULLIF(TRIM(incoming.customer_name), ''), daily.fallback_customer_name) AS customer_name,
      incoming.message_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM emails prior
        LEFT JOIN ai_reply_delivery prior_delivery USING (message_id)
        WHERE prior.conversation_id = daily.conversation_id AND prior.direction = '发'
          AND (prior.send_status IN ('已发送', 'sent') OR prior.send_status IS NULL)
          AND (
            ${emailTimestamp('COALESCE(prior_delivery.sent_at, prior.email_time)')} < ${emailTimestamp('daily.sent_timestamp')}
            OR (${emailTimestamp('COALESCE(prior_delivery.sent_at, prior.email_time)')} = ${emailTimestamp('daily.sent_timestamp')}
                AND prior.message_id < daily.message_id)
          )
      ) AS first_exchange
    FROM daily
    LEFT JOIN emails incoming ON incoming.message_id = (
      SELECT candidate.message_id FROM emails candidate
      WHERE candidate.conversation_id = daily.conversation_id AND candidate.direction = '收'
        AND ${emailTimestamp('candidate.email_time')} <= ${emailTimestamp('daily.sent_timestamp')}
      ORDER BY ${emailTimestamp('candidate.email_time')} DESC, candidate.message_id DESC
      LIMIT 1
    )
    ORDER BY daily.sent_at DESC, daily.message_id
  `).all({from: date + ' 00:00:00', to: next + ' 00:00:00'});

  const order = {edited: 0, unlinked: 1, unchanged: 2};
  return rows.map(({sent_timestamp, fallback_customer_name, ...row}) => ({
    ...row,
    associations: associations(row),
    first_exchange: Boolean(row.first_exchange),
    kind: classify(row),
    feedback: row.suggestion_id == null ? [] : feedback.all(row.conversation_id, row.suggestion_id),
  })).sort((a, b) => order[a.kind] - order[b.kind]);
}

function saveBadcase(db, messageId, reason) {
  return db.transaction(() => {
    const row = db.prepare(`
      SELECT delivery.original_body, delivery.reply_body
      FROM ai_reply_delivery delivery JOIN emails email USING (message_id)
      WHERE message_id = ? AND delivery.sent_at IS NOT NULL AND email.send_status = '已发送'
    `).get(messageId);
    if (!row || classify(row) !== 'edited') return false;
    if (reason === null) {
      db.prepare('DELETE FROM daily_mail_badcases WHERE message_id = ?').run(messageId);
    } else {
      db.prepare(`
        INSERT INTO daily_mail_badcases(message_id, reason) VALUES (?, ?)
        ON CONFLICT(message_id) DO UPDATE SET reason = excluded.reason, marked_at = datetime('now')
      `).run(messageId, reason);
    }
    return true;
  })();
}

function saveAssessment(db, messageId, field, value) {
  const column = field === 'verdict' ? 'verdict' : 'opinion';
  return db.prepare(`
    INSERT INTO daily_mail_assessments(message_id, ${column})
    SELECT message_id, ? FROM emails
    WHERE message_id = ? AND direction = '发'
      AND (send_status IN ('已发送', 'sent') OR send_status IS NULL)
    ON CONFLICT(message_id) DO UPDATE SET ${column} = excluded.${column}
  `).run(value, messageId).changes > 0;
}

function createDailyReviewRouter(db) {
  const router = require('express').Router();
  router.get('/', (req, res) => {
    const date = reviewDate(req.query.date);
    if (!date) return res.status(400).json({error: '日期格式无效'});
    res.set('Cache-Control', 'no-store').json({date, rows: readDailyReview(db, date)});
  });
  router.post('/badcase', (req, res) => {
    const {message_id: messageId, reason} = req.body || {};
    if (typeof messageId !== 'string' || !messageId ||
        (reason !== null && (typeof reason !== 'string' || !reason.trim() || reason.length > 2000))) {
      return res.status(400).json({error: '请填写 badcase 原因，最多 2000 字'});
    }
    if (!saveBadcase(db, messageId, reason === null ? null : reason.trim())) {
      return res.status(404).json({error: '未找到修改后发送的邮件'});
    }
    res.json({ok: true});
  });
  router.post('/assessment', (req, res) => {
    const {message_id: messageId, field, value} = req.body || {};
    const valid = field === 'verdict' ? ['pass', 'fail'].includes(value)
      : field === 'opinion' && typeof value === 'string' && value.length <= 2000;
    if (typeof messageId !== 'string' || !messageId || !valid) {
      return res.status(400).json({error: '评测无效，或审阅意见超过 2000 字'});
    }
    if (!saveAssessment(db, messageId, field, value)) {
      return res.status(404).json({error: '未找到已发送邮件'});
    }
    res.json({ok: true});
  });
  return router;
}

module.exports = {schema, reviewDate, readDailyReview, saveBadcase, saveAssessment, createDailyReviewRouter};
