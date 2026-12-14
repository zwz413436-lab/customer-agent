const { extractOrderIds } = require('./order-id');

function prepareShopifyConversation(db, id, now, mailbox = 'contact-02@example.invalid') {
  return db.transaction(() => {
    const message = db.prepare('SELECT * FROM shopify_messages WHERE id=?').get(id);
    if (!message) throw new Error('shopify_message_not_found');
    if (!message.message?.trim()) throw new Error('shopify_message_empty');

    const cid = message.conversation_id || 'shopify_' + message.id;
    const time = message.submit_time_clean || now;
    const orders = message.submission_id ? message.clean_order_number || ''
      : extractOrderIds([message.clean_order_number, message.order_number, message.message].join(' ')).join(',');
    const subject = 'Shopify 留言';
    db.prepare(`INSERT OR IGNORE INTO conversations
      (conversation_id, email, customer_name, status, last_update_time, source, last_subject, body_text, order_ids, incoming_count, outgoing_count)
      VALUES (?, ?, ?, ?, ?, 'Shopify留言', ?, ?, ?, 1, 0)`)
      // An already processed historical form may have no local proof of sending.
      .run(cid, message.email, message.full_name, message.status === '已处理' ? '已关闭' : '待回复',
        time, subject, message.message, orders);

    const originalId = '<shopify-' + message.id + 'contact-05@example.invalid>';
    if (message.notes) {
      db.prepare("UPDATE conversations SET notes=?,notes_source_message_id=NULL WHERE conversation_id=? AND coalesce(notes,'')=''")
        .run(message.notes,cid);
    }
    const inbound = message.submission_id
      ? db.prepare("SELECT 1 FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'").get(cid, originalId)
      : db.prepare("SELECT 1 FROM emails WHERE conversation_id=? AND direction='收' LIMIT 1").get(cid);
    if (!inbound) {
      db.prepare(`INSERT INTO emails
        (message_id, conversation_id, direction, to_email, from_email, customer_name, email_time, subject, body_text, order_ids, source)
        VALUES (?, ?, '收', ?, ?, ?, ?, ?, ?, ?, 'Shopify留言')`)
        .run(originalId, cid, mailbox, message.email, message.full_name,
          time, subject, message.message, orders);
    }
    if (message.conversation_id !== cid) {
      db.prepare('UPDATE shopify_messages SET conversation_id=? WHERE id=?').run(cid, id);
    }
    return cid;
  }).immediate();
}

function recordShopifyDelivery(db, cid, rawId, generatedId) {
  const ids = [...new Set([generatedId, rawId].filter(Boolean))];
  if (!ids.length) return;
  db.transaction(() => {
    const rows = db.prepare('SELECT id FROM shopify_messages WHERE conversation_id=? LIMIT 2').all(cid);
    if (rows.length !== 1) return;
    const id = rows[0].id;
    const owner = db.prepare('SELECT shopify_message_id FROM shopify_outbound_messages WHERE message_id=?');
    if (ids.some(key => {
      const row = owner.get(key);
      return row && row.shopify_message_id !== id;
    })) return;
    const insert = db.prepare('INSERT OR IGNORE INTO shopify_outbound_messages(message_id,shopify_message_id) VALUES(?,?)');
    for (const key of ids) insert.run(key, id);
    db.prepare('UPDATE shopify_messages SET email_thread_id=? WHERE id=? AND email_thread_id IS NULL')
      .run(ids[0], id);
  }).immediate();
}

function threadTokens(parsed) {
  const headers = [parsed.inReplyTo, parsed.references].flat().filter(Boolean).join(' ');
  return [...new Set(headers.match(/<[^<>\s]+>|[^\s<>]+/g) || [])];
}

function resolveInboundThread(db, parsed) {
  const sender = parsed.fromAddress.trim().toLowerCase();
  const headers = [parsed.inReplyTo, parsed.references].flat().filter(Boolean).join(' ');
  const tokens = [...new Set(headers.match(/<[^<>\s]+>|[^\s<>]+/g) || [])];
  let ordinary;
  if (tokens.length) {
    const evidence = db.prepare(`
      WITH refs AS (SELECT value FROM json_each(?)), hits(cid, usable, sent_time, synthetic) AS (
        SELECT e.conversation_id,
          CASE WHEN s.id IS NOT NULL AND e.direction='收' THEN
            e.message_id != '<shopify-' || s.id || 'contact-05@example.invalid>'
            AND COALESCE(e.source,'') != 'Shopify留言'
            AND lower(trim(e.from_email))=lower(trim(s.email))
            AND (s.submission_id IS NULL OR s.email_thread_id IS NOT NULL)
          WHEN s.submission_id IS NOT NULL THEN 0
          ELSE e.direction='发' AND COALESCE(e.send_status,'') IN ('','已发送','sent') END,
          CASE WHEN e.direction='发' THEN e.email_time END,
          CASE WHEN s.id IS NOT NULL AND (e.message_id='<shopify-' || s.id || 'contact-05@example.invalid>'
            OR e.source='Shopify留言') THEN 1 ELSE 0 END
          FROM emails e LEFT JOIN shopify_messages s USING(conversation_id)
          WHERE lower(trim(e.message_id,'<> ')) IN (SELECT lower(trim(value,'<> ')) FROM refs)
        UNION ALL
        SELECT s.conversation_id,1,NULL,0 FROM shopify_outbound_messages o JOIN shopify_messages s ON s.id=o.shopify_message_id
          WHERE lower(trim(o.message_id,'<> ')) IN (SELECT lower(trim(value,'<> ')) FROM refs)
      )
      SELECT hits.cid, max(hits.usable) AS usable, max(hits.sent_time) AS last_sent, min(hits.synthetic) AS synthetic_only,
          c.email AS customer, s.email AS form_email, s.id AS form_id
        FROM hits LEFT JOIN conversations c ON c.conversation_id=hits.cid
        LEFT JOIN shopify_messages s ON s.conversation_id=hits.cid GROUP BY hits.cid,s.id ORDER BY last_sent DESC
    `).all(JSON.stringify(tokens));
    if (evidence.some(row => row.form_id || row.cid?.startsWith('shopify_review_'))) {
      const row = evidence[0];
      if (evidence.length === 1 && row.usable && row.customer?.trim().toLowerCase() === sender &&
          (!row.form_id || row.form_email?.trim().toLowerCase() === sender)) {
        return row.cid.startsWith('shopify_review_')
          ? {cid:row.cid,review:true,reason:db.prepare('SELECT * FROM conversations WHERE conversation_id=?').get(row.cid)?.thread_review_reason || 'unverified_thread'}
          : {cid:row.cid,review:false};
      }
      const reason = evidence.length > 1 ? 'conflicting_threads'
        : row.customer?.trim().toLowerCase() !== sender || (row.form_id && row.form_email?.trim().toLowerCase() !== sender)
          ? 'sender_mismatch' : row.synthetic_only ? 'synthetic_only' : 'unverified_thread';
      return {review:true,reason};
    }
    ordinary = evidence.find(row => row.last_sent != null);
    if (ordinary?.customer?.trim().toLowerCase() === sender) return { cid: ordinary.cid };
  }
  return ordinary?.cid ? {cid:ordinary.cid} : {};
}

function resolveShopifySentThread(db, parsed) {
  const tokens = threadTokens(parsed);
  if (!tokens.length || tokens.length > 100 || !parsed.toAddress) return null;
  const ids = db.prepare(`
    SELECT DISTINCT conversation_id FROM emails WHERE lower(trim(message_id,'<> ')) IN
      (SELECT lower(trim(value,'<> ')) FROM json_each(?))
    UNION
    SELECT s.conversation_id FROM shopify_outbound_messages o
      JOIN shopify_messages s ON s.id=o.shopify_message_id WHERE lower(trim(o.message_id,'<> ')) IN
      (SELECT lower(trim(value,'<> ')) FROM json_each(?))
  `).all(JSON.stringify(tokens),JSON.stringify(tokens));
  if (ids.length !== 1 || !ids[0].conversation_id) return null;
  const cid = ids[0].conversation_id;
  const matches = db.prepare(`
    SELECT s.id,s.email,s.order_number,s.clean_order_number,s.submission_id,c.email AS customer_email,c.order_ids
    FROM shopify_messages s JOIN conversations c USING(conversation_id)
    WHERE s.conversation_id=? LIMIT 2
  `).all(cid);
  if (matches.length !== 1) return null;
  const row = matches[0];
  const normalize = value => String(value || '').trim().toLowerCase();
  const recipient = normalize(parsed.toAddress);
  if (recipient !== normalize(row.email) || recipient !== normalize(row.customer_email)) return null;
  const formOrders = row.submission_id ? (row.clean_order_number || '').split(',').filter(Boolean)
    : extractOrderIds([row.clean_order_number,row.order_number].join(' '));
  const expected = row.submission_id || formOrders.length ? formOrders : extractOrderIds(row.order_ids);
  const found = extractOrderIds([parsed.orderIds,parsed.subject].join(' '));
  if (expected.length && found.some(order => !expected.includes(order))) return null;
  return {id: row.id,cid};
}

module.exports = { prepareShopifyConversation, recordShopifyDelivery, resolveShopifySentThread, resolveInboundThread };
