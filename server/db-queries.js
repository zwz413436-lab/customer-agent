const { getDB, beijingTime } = require('./database');
const {afterSalesLabels} = require('./after-sales-labels');
const { extractOrderIds } = require('./mail-parser');
const { recordCaseDelivery } = require('./service-step-delivery');
const { customerDisplayName, normalizeCustomerIdentity } = require('./customer-name');
const { latestInbound, conversationEmails } = require('./latest-inbound');

// ==================== 邮箱 CRUD ====================

function getMailboxes() {
  return getDB().prepare('SELECT * FROM mailboxes ORDER BY sort_order ASC').all();
}

function getMailboxById(id) {
  return getDB().prepare('SELECT * FROM mailboxes WHERE id = ?').get(id);
}

function getMailboxByEmail(email) {
  return getDB().prepare('SELECT * FROM mailboxes WHERE email = ?').get(email);
}

function createMailbox(data) {
  const stmt = getDB().prepare(`INSERT INTO mailboxes (sort_order, name, email, auth_code, imap_host, imap_port, smtp_host, smtp_port, sent_folder, enabled)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`);
  const result = stmt.run(
    data.sort_order || 0, data.name, data.email, data.auth_code,
    data.imap_host, data.imap_port || 993, data.smtp_host, data.smtp_port || 465,
    data.sent_folder || '', data.enabled != null ? data.enabled : 1
  );
  return result.lastInsertRowid;
}

function updateMailbox(id, data) {
  const fields = [];
  const params = [];
  for (const [k, v] of Object.entries(data)) {
    if (['sort_order', 'name', 'email', 'auth_code', 'imap_host', 'imap_port', 'smtp_host', 'smtp_port', 'sent_folder', 'enabled'].includes(k)) {
      fields.push(`${k} = ?`);
      params.push(v);
    }
  }
  if (fields.length === 0) return;
  params.push(id);
  getDB().prepare(`UPDATE mailboxes SET ${fields.join(', ')} WHERE id = ?`).run(...params);
}

function deleteMailbox(id) {
  getDB().prepare('DELETE FROM mailboxes WHERE id = ?').run(id);
}

// ==================== 对话查询 ====================

function getConversations({ status, source, search, label, afterSales, scope, page = 1, pageSize = 50 } = {}) {
  const where = [];
  const params = [];
  let join = '';
  // 仅显示近2年数据
  where.push("c.last_update_time >= datetime('now', '-2 years')");

  if (scope === 'mail-review') {
    where.push(`(NOT EXISTS (SELECT 1 FROM shopify_messages sm WHERE sm.conversation_id=c.conversation_id)
      OR EXISTS (SELECT 1 FROM emails real WHERE real.conversation_id=c.conversation_id AND real.direction='收'
        AND COALESCE(real.source,'')!='Shopify留言'
        AND NOT EXISTS (SELECT 1 FROM shopify_messages sm WHERE sm.conversation_id=c.conversation_id
          AND real.message_id='<shopify-' || sm.id || 'contact-05@example.invalid>'))) `);
  }
  if (source && source !== 'all') {
    where.push('c.source LIKE ?');
    params.push('%' + source + '%');
  }
  if (label && label !== 'all') {
    join = ' JOIN conversation_labels cl ON c.conversation_id = cl.conversation_id';
    where.push('cl.label_id = ?');
    params.push(parseInt(label));
  }
  if (afterSales) {
    const labels = afterSales === 'all' ? afterSalesLabels : afterSalesLabels.filter(name => name === afterSales);
    if (!labels.length) return {data:[],total:0,pending_count:0,page,pageSize};
    where.push(`EXISTS (SELECT 1 FROM conversation_labels ail JOIN labels al ON al.id = ail.label_id
      WHERE ail.conversation_id = c.conversation_id AND al.name IN (${labels.map(() => '?').join(',')}))`);
    params.push(...labels);
  }
  if (search) {
    where.push('(c.customer_name LIKE ? OR c.email LIKE ? OR c.order_ids LIKE ? OR c.last_subject LIKE ?)');
    const s = `%${search}%`;
    params.push(s, s, s, s);
  }

  const pendingCount = scope === 'mail-review' ? getDB().prepare(`SELECT COUNT(DISTINCT c.conversation_id) AS total
    FROM conversations c ${join} WHERE ${[...where,"c.status='待回复'"].join(' AND ')}`).get(...params).total : undefined;
  if (status && status !== 'all') {
    where.push('c.status = ?');
    params.push(status);
  }
  const whereClause = where.length > 0 ? 'WHERE ' + where.join(' AND ') : '';
  const offset = (page - 1) * pageSize;

  const total = getDB().prepare(`SELECT COUNT(DISTINCT c.conversation_id) as total FROM conversations c ${join} ${whereClause}`).get(...params)?.total || 0;
  const data = getDB().prepare(`SELECT DISTINCT c.*, (SELECT COUNT(*) FROM emails e WHERE e.conversation_id = c.conversation_id AND e.has_attachments = 1) > 0 as has_attachments, (SELECT GROUP_CONCAT(l.name) FROM conversation_labels cl JOIN labels l ON l.id = cl.label_id WHERE cl.conversation_id = c.conversation_id) as label_names FROM conversations c ${join} ${whereClause} ORDER BY c.last_update_time DESC LIMIT ? OFFSET ?`).all(...params, pageSize, offset);

  return { data, total, page, pageSize, ...(pendingCount === undefined ? {} : {pending_count:pendingCount}) };
}

function getConversationById(conversationId) {
  const audit = require('./customer-mail-audit');
  audit.auditCustomerMail(getDB(), {apply:true,conversationId});
  const conv = getDB().prepare('SELECT * FROM conversations WHERE conversation_id = ?').get(conversationId);
  if (!conv) return null;
  const form = getDB().prepare('SELECT id,first_message_translation,first_translation_noted FROM shopify_messages WHERE conversation_id=? ORDER BY id LIMIT 1').get(conversationId);
  if (form) {
    conv.first_message_translation = form.first_message_translation;
    conv.first_translation_noted = form.first_translation_noted;
    conv.shopify_message_id = form.id;
  }
  conv.emails = conversationEmails(getDB(), conversationId);
  if (!form) {
    const translation=getDB().prepare('SELECT translated_text,state FROM first_mail_translations WHERE conversation_id=?').get(conversationId);
    if (translation) {
      conv.first_message_translation=translation.translated_text;
      conv.first_translation_noted=translation.state==='done'?1:0;
    }
  }
  const summary=getDB().prepare('SELECT summary_text,previous_summary,state FROM first_mail_summaries WHERE conversation_id=?').get(conversationId);
  if(summary){
    conv.first_message_summary=summary.summary_text;
    conv.first_message_summary_state=summary.state;
    conv.first_message_previous_summary=summary.previous_summary;
    // Summary replaces automatic full translation in the editable note field.
    conv.first_translation_noted=1;
  }
  for (const email of conv.emails) {
    email.attachments = getDB().prepare('SELECT * FROM attachments WHERE email_id = ?').all(email.message_id);
  }
  conv.labels = getDB().prepare(`
    SELECT l.id, l.name, l.color FROM labels l
    JOIN conversation_labels cl ON l.id = cl.label_id
    WHERE cl.conversation_id = ?
  `).all(conversationId);
  conv.mail_facts = audit.readCustomerMailFacts(getDB(),conversationId);
  return conv;
}

function updateConversation(conversationId, data) {
  const fields = [];
  const params = [];
  if (data.status !== undefined) { fields.push('status = ?'); params.push(data.status); }
  const notes=data.notes===undefined?undefined:preserveConcurrentTranslation(conversationId,data.notes,data.notes_base);
  if (notes !== undefined) { fields.push('notes = ?', 'notes_source_message_id = NULL'); params.push(notes); }
  if (fields.length === 0) return;
  fields.push("updated_at = ?");
  params.push(beijingTime());
  params.push(conversationId);
  getDB().prepare(`UPDATE conversations SET ${fields.join(', ')} WHERE conversation_id = ?`).run(...params);
  if (notes !== undefined) getDB().prepare('UPDATE shopify_messages SET notes=? WHERE conversation_id=?').run(notes,conversationId);
}

function preserveConcurrentTranslation(cid,notes,base){
  if(!cid||typeof base!=='string'||typeof notes!=='string')return notes;
  const summaryJob=getDB().prepare("SELECT summary_text,previous_summary FROM first_mail_summaries WHERE conversation_id=? AND state='done'").get(cid);
  const summary=summaryJob?.summary_text;
  const current=getDB().prepare('SELECT notes FROM conversations WHERE conversation_id=?').get(cid)?.notes;
  if(summary&&current?.includes(summary)&&!base.includes(summary)&&!notes.includes(summary)){
    const full=getDB().prepare('SELECT translated_text FROM first_mail_translations WHERE conversation_id=?').get(cid)?.translated_text;
    const previous=summaryJob.previous_summary&&base.includes(summaryJob.previous_summary)?summaryJob.previous_summary:null;
    return require('../frontend/first-mail-notes').summaryNotes(notes,summary,[full,previous].filter(Boolean));
  }
  if(summary)return notes;
  const job=getDB().prepare("SELECT translated_text FROM first_mail_translations WHERE conversation_id=? AND state='done'").get(cid);
  const translation=job?.translated_text;
  if(translation&&current?.includes(translation)&&!base.includes(translation)&&!notes.includes(translation))
    return notes.trim()?notes+'\n\n'+translation:translation;
  return notes;
}

function deleteConversation(conversationId) {
  const transaction = getDB().transaction(() => {
    getDB().prepare('DELETE FROM conversation_labels WHERE conversation_id = ?').run(conversationId);
    getDB().prepare(`DELETE FROM attachments WHERE email_id IN (SELECT message_id FROM emails WHERE conversation_id = ?)`).run(conversationId);
    getDB().prepare('DELETE FROM ai_drafts WHERE conversation_id = ?').run(conversationId);
    getDB().prepare('DELETE FROM emails WHERE conversation_id = ?').run(conversationId);
    getDB().prepare('DELETE FROM conversations WHERE conversation_id = ?').run(conversationId);
  });
  transaction();
}

// ==================== 邮件 CRUD ====================

function insertEmail(data) {
  const stmt = getDB().prepare(`INSERT INTO emails (message_id, conversation_id, in_reply_to, references_text, direction, to_email, from_email, customer_name, email_time, subject, body_text, order_ids, source, has_attachments, send_status)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`);
  stmt.run(
    data.message_id, data.conversation_id, data.in_reply_to || '', data.references || '',
    data.direction, data.to_email || '', data.from_email, data.customer_name || '',
    data.email_time, data.subject || '', data.body_text || '', data.order_ids || '',
    data.source || '', data.has_attachments || 0, data.send_status || null
  );
  if (data.direction === '发' && ['已发送', 'sent'].includes(data.send_status)) {
    recordCaseDelivery(getDB(), data.conversation_id, data.message_id);
  }
  if(data.direction === '收' && getDB().prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(data.conversation_id)) {
    require('./customer-mail-audit').auditCustomerMail(getDB(),{apply:true,conversationId:data.conversation_id});
  }
}

function getEmailByMessageId(messageId) {
  return getDB().prepare('SELECT * FROM emails WHERE message_id = ?').get(messageId);
}

function getLatestReceivedEmail(conversationId) {
  return latestInbound(getDB(), conversationId);
}

function updateEmailSendStatus(messageId, status) {
  getDB().prepare("UPDATE emails SET send_status = ?, updated_at = ? WHERE message_id = ?").run(status, beijingTime(), messageId);
  if (['已发送', 'sent'].includes(status)) {
    const email = getEmailByMessageId(messageId);
    if (email) recordCaseDelivery(getDB(), email.conversation_id, messageId);
  }
}

// ==================== 核心：邮件入库 + 对话更新 ====================

function upsertConversationFromEmail(emailData) {
  const db = getDB();
  const existing = db.prepare('SELECT * FROM conversations WHERE conversation_id = ?').get(emailData.conversation_id);
  const sender = normalizeCustomerIdentity(emailData.from_email);
  const contactEmail = existing?.email || emailData.customer_email || emailData.conversation_id;
  const customerEmail = normalizeCustomerIdentity(contactEmail);
  const notesSource = emailData.direction === '收' && sender && sender === customerEmail
    && !existing?.incoming_count ? emailData.message_id || null : null;
  let customerName = '';
  if (emailData.direction === '收' && sender && sender === customerEmail && emailData.customer_name) {
    const mailboxes = db.prepare('SELECT name,email FROM mailboxes').all();
    if (!mailboxes.some(mailbox => normalizeCustomerIdentity(mailbox.email) === sender)) {
      customerName = customerDisplayName(emailData.customer_name, mailboxes, emailData.source);
    }
  }

  if (!existing) {
    // 新建对话
    db.prepare(`INSERT INTO conversations (conversation_id, email, customer_name, status, last_update_time, source, last_subject, body_text, order_ids, incoming_count, outgoing_count, notes_source_message_id)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`).run(
      emailData.conversation_id, contactEmail, customerName,
      emailData.direction === '收' ? '待回复' : '已回复',
      emailData.email_time,
      emailData.direction === '收' ? emailData.source : '',
      emailData.subject || '',
      emailData.direction === '收' ? emailData.body_text : '',
      emailData.order_ids || '',
      emailData.direction === '收' ? 1 : 0,
      emailData.direction === '发' ? 1 : 0,
      notesSource
    );
  } else {
    // 确定新状态
    let newStatus = existing.status;
    if (emailData.direction === '收') {
      newStatus = existing.status === '已关闭' ? '待回复' : '待回复';
    } else if (emailData.direction === '发') {
      newStatus = '已回复';
    }

    // 合并订单号（去重）
    const existingOrders = (existing.order_ids || '').split(',').filter(Boolean);
    const newOrders = (emailData.order_ids || '').split(',').filter(Boolean);
    const mergedOrders = [...new Set([...existingOrders, ...newOrders])].join(',');

    // 合并来源（去重）
    const existingSources = (existing.source || '').split(',').filter(Boolean);
    const newSource = emailData.direction === '收' ? emailData.source : '';
    const mergedSources = newSource && !existingSources.includes(newSource)
      ? [...existingSources, newSource].join(',')
      : existingSources.join(',');

    db.prepare(`UPDATE conversations SET
      status = ?,
      last_update_time = ?,
      source = ?,
      last_subject = ?,
      body_text = CASE WHEN ? THEN ? ELSE body_text END,
      order_ids = ?,
      customer_name = CASE WHEN ? != '' THEN ? ELSE customer_name END,
      notes_source_message_id = CASE WHEN incoming_count = 0 AND coalesce(notes, '') = '' AND notes_source_message_id IS NULL THEN ? ELSE notes_source_message_id END,
      incoming_count = incoming_count + CASE WHEN ? = '收' THEN 1 ELSE 0 END,
      outgoing_count = outgoing_count + CASE WHEN ? = '发' THEN 1 ELSE 0 END,
      updated_at = ?
      WHERE conversation_id = ?`).run(
      newStatus,
      emailData.email_time,
      mergedSources,
      emailData.subject || '',
      emailData.direction === '收' ? 1 : 0, emailData.body_text,
      mergedOrders,
      customerName, customerName,
      notesSource,
      emailData.direction, emailData.direction,
      beijingTime(),
      emailData.conversation_id
    );
  }

  if (emailData.thread_review_required) {
    db.prepare('UPDATE conversations SET thread_review_reason=? WHERE conversation_id=?')
      .run(emailData.thread_review_reason || 'unverified_thread', emailData.conversation_id);
  }
  // 更新跨渠道标记
  if (!emailData.thread_review_required) updateCrossChannelTags(contactEmail);
}

// ==================== 附件 ====================

function insertAttachment(data) {
  const stmt = getDB().prepare('INSERT INTO attachments (email_id, filename, mime_type, size, storage_path) VALUES (?, ?, ?, ?, ?)');
  return stmt.run(data.email_id, data.filename, data.mime_type || '', data.size || 0, data.storage_path);
}

// ==================== 模板 CRUD ====================

function getTemplates(mailboxEmail) {
  if (mailboxEmail) {
    return getDB().prepare("SELECT * FROM templates WHERE mailbox_email = ? OR mailbox_email = '' ORDER BY id ASC").all(mailboxEmail);
  }
  return getDB().prepare('SELECT * FROM templates ORDER BY id ASC').all();
}

function createTemplate(data) {
  return getDB().prepare('INSERT INTO templates (title, subject, body, mailbox_email, attachment) VALUES (?, ?, ?, ?, ?)').run(
    data.title, data.subject, data.body, data.mailbox_email || null, data.attachment || ''
  ).lastInsertRowid;
}

function updateTemplate(id, data) {
  const fields = [];
  const params = [];
  for (const [k, v] of Object.entries(data)) {
    if (['title', 'subject', 'body', 'mailbox_email', 'attachment'].includes(k)) {
      fields.push(`${k} = ?`);
      params.push(k === 'mailbox_email' ? (v || null) : v);
    }
  }
  if (fields.length === 0) return;
  params.push(id);
  getDB().prepare(`UPDATE templates SET ${fields.join(', ')} WHERE id = ?`).run(...params);
}

function deleteTemplate(id) {
  getDB().prepare('DELETE FROM templates WHERE id = ?').run(id);
}

// ==================== AI ====================

function getAIConfig() {
  return getDB().prepare('SELECT * FROM ai_config WHERE id = 1').get();
}

function updateAIConfig(data) {
  const fields = [];
  const params = [];
  for (const [k, v] of Object.entries(data)) {
    if (['provider', 'label', 'api_key', 'base_url', 'model', 'temperature', 'max_tokens', 'system_prompt', 'auto_generate', 'mode', 'assistant_id', 'file_ids'].includes(k)) {
      fields.push(`${k} = ?`);
      params.push(v);
    }
  }
  if (fields.length === 0) return;
  params.push(1);
  getDB().prepare(`UPDATE ai_config SET ${fields.join(', ')} WHERE id = ?`).run(...params);
}

function createDraft(conversationId, draftText, model, tokensUsed) {
  return getDB().prepare('INSERT INTO ai_drafts (conversation_id, draft_text, model, tokens_used) VALUES (?, ?, ?, ?)').run(
    conversationId, draftText, model, tokensUsed || 0
  ).lastInsertRowid;
}

function getLatestDraft(conversationId) {
  return getDB().prepare('SELECT * FROM ai_drafts WHERE conversation_id = ? ORDER BY created_at DESC LIMIT 1').get(conversationId);
}

// ==================== 标签 ====================

function getAllLabels() {
  return getDB().prepare(`
    SELECT l.id, l.name, l.color, COUNT(cl.conversation_id) as count
    FROM labels l
    LEFT JOIN conversation_labels cl ON l.id = cl.label_id
    GROUP BY l.id
    ORDER BY l.name ASC
  `).all();
}

function createLabel(name, color) {
  return getDB().prepare('INSERT INTO labels (name, color) VALUES (?, ?)').run(name, color || '#3b82f6').lastInsertRowid;
}

function updateLabel(id, data) {
  const fields = [];
  const params = [];
  if (data.name !== undefined) { fields.push('name = ?'); params.push(data.name); }
  if (data.color !== undefined) { fields.push('color = ?'); params.push(data.color); }
  if (fields.length === 0) return;
  params.push(id);
  getDB().prepare(`UPDATE labels SET ${fields.join(', ')} WHERE id = ?`).run(...params);
}

function deleteLabel(id) {
  getDB().prepare('DELETE FROM labels WHERE id = ?').run(id);
}

function getConversationLabels(conversationId) {
  return getDB().prepare(`
    SELECT l.id, l.name, l.color FROM labels l
    JOIN conversation_labels cl ON l.id = cl.label_id
    WHERE cl.conversation_id = ?
  `).all(conversationId);
}

function setConversationLabels(conversationId, labelIds) {
  const db = getDB();
  db.transaction(() => {
    db.prepare('DELETE FROM conversation_labels WHERE conversation_id = ?').run(conversationId);
    const stmt = db.prepare('INSERT OR IGNORE INTO conversation_labels (conversation_id, label_id) VALUES (?, ?)');
    for (const lid of labelIds) {
      stmt.run(conversationId, lid);
    }
  })();
}

function setConversationAfterSales(conversationId, status) {
  const db = getDB();
  return db.transaction(() => {
    if (!db.prepare('SELECT 1 FROM conversations WHERE conversation_id=?').get(conversationId)) return null;
    const ids = db.prepare('SELECT id FROM labels WHERE name IN (' + afterSalesLabels.map(() => '?').join(',') + ')').pluck().all(...afterSalesLabels);
    if (ids.length) {
      const placeholders = ids.map(() => '?').join(',');
      db.prepare('DELETE FROM conversation_labels WHERE conversation_id=? AND label_id IN (' + placeholders + ')')
        .run(conversationId,...ids);
    }
    if (status) {
      db.prepare('INSERT OR IGNORE INTO labels (name) VALUES (?)').run(status);
      db.prepare('INSERT INTO conversation_labels (conversation_id,label_id) SELECT ?,id FROM labels WHERE name=?')
        .run(conversationId,status);
    }
    return getConversationLabels(conversationId);
  })();
}

// ==================== 统计 ====================

function getStats() {
  const total = getDB().prepare('SELECT COUNT(*) as c FROM conversations').get()?.c || 0;
  const pending = getDB().prepare("SELECT COUNT(*) as c FROM conversations WHERE status = '待回复'").get()?.c || 0;
  const replied = getDB().prepare("SELECT COUNT(*) as c FROM conversations WHERE status = '已回复'").get()?.c || 0;
  const closed = getDB().prepare("SELECT COUNT(*) as c FROM conversations WHERE status = '已关闭'").get()?.c || 0;
  const mailboxStats = getDB().prepare("SELECT source, COUNT(*) as count FROM conversations WHERE source != '' GROUP BY source ORDER BY count DESC").all();
  return { total, pending, replied, closed, mailboxStats };
}

function getCustomers({ search, page = 1, pageSize = 100 } = {}) {
  const db = getDB();
  const where = [];
  const params = [];
  // 仅近2年数据
  where.push("c.last_update_time >= datetime('now', '-2 years')");
  if (search) {
    where.push(`(c.customer_name LIKE ? OR c.email LIKE ? OR c.order_ids LIKE ? OR EXISTS (
      SELECT 1 FROM order_item oi WHERE oi.conversation_id = c.conversation_id AND oi.active = 1 AND oi.order_id LIKE ?
    ))`);
    const s = '%' + search + '%';
    params.push(s, s, s, s);
  }
  const whereClause = 'WHERE ' + where.join(' AND ');
  const offset = (page - 1) * pageSize;

  const total = db.prepare('SELECT COUNT(DISTINCT c.conversation_id) as total FROM conversations c ' + whereClause).get(...params)?.total || 0;

  const data = db.prepare(`
    WITH customer_page AS (
      SELECT c.conversation_id, c.email, c.customer_name, c.notes, c.created_at, c.last_update_time
      FROM conversations c ${whereClause}
      ORDER BY c.last_update_time DESC LIMIT ? OFFSET ?
    ), active_items AS (
      SELECT oi.conversation_id, oi.order_id, NULLIF(TRIM(oi.product_name), '') AS product_name,
        NULLIF(TRIM(oi.purchase_at), '') AS purchase_date
      FROM order_item oi JOIN customer_page c ON c.conversation_id = oi.conversation_id
      WHERE oi.active = 1
    ), active_order_fields AS (
      SELECT conversation_id, order_id,
        MAX(product_name IS NOT NULL) AS has_product, MAX(purchase_date IS NOT NULL) AS has_purchase_date
      FROM active_items GROUP BY conversation_id, order_id
    ), customer_orders AS (
      SELECT conversation_id, product_name, purchase_date FROM active_items
      UNION ALL
      SELECT o.conversation_id,
        CASE WHEN NOT COALESCE(a.has_product, 0) THEN NULLIF(TRIM(o.product_name), '') END,
        CASE WHEN NOT COALESCE(a.has_purchase_date, 0) THEN NULLIF(TRIM(o.purchase_date), '') END
      FROM orders o
      JOIN customer_page c ON c.conversation_id = o.conversation_id
      LEFT JOIN active_order_fields a ON a.conversation_id = o.conversation_id AND a.order_id = o.order_id
    ), customer_purchases AS (
      SELECT conversation_id, GROUP_CONCAT(product_name, char(10)) AS products, MIN(purchase_date) AS first_purchase
      FROM customer_orders GROUP BY conversation_id
    )
    SELECT c.*, p.products, p.first_purchase FROM customer_page c
    LEFT JOIN customer_purchases p ON p.conversation_id = c.conversation_id
    ORDER BY c.last_update_time DESC
  `).all(...params, pageSize, offset);

  return { data, total, page, pageSize };
}

function updateCustomerNotes(email, notes) {
  const sql = "UPDATE conversations SET notes = ?, notes_source_message_id = NULL, updated_at = datetime('now','localtime') WHERE conversation_id = ?";
  getDB().prepare(sql).run(notes, email);
  return { success: true };
}


// ==================== Shopify 留言 ====================

function getShopifyMessages({ status, dateFrom, dateTo, search, page = 1, pageSize = 100, afterId } = {}) {
  const where = [];
  const params = [];

  if (status && status !== 'all') {
    where.push('status = ?');
    params.push(status);
  }
  if (dateFrom) {
    where.push("date(submit_time_clean) >= ?");
    params.push(dateFrom);
  }
  if (dateTo) {
    where.push("date(submit_time_clean) <= ?");
    params.push(dateTo);
  }
  if (search) {
    where.push('(order_number LIKE ? OR email LIKE ? OR full_name LIKE ? OR display_number LIKE ?)');
    const s = '%' + search + '%';
    params.push(s, s, s, s);
  }

  const whereClause = where.length > 0 ? 'WHERE ' + where.join(' AND ') : '';
  const offset = (page - 1) * pageSize;

  const order = '(google_row_id IS NULL) DESC, CAST(google_row_id AS INTEGER) DESC, id DESC';
  if (afterId) {
    const db = getDB();
    const filter = where.join(' AND ') || '1';
    // Include the anchor even when sending the reply just removed it from the pending filter.
    const ordered = db.prepare(`SELECT id, (${filter}) AS eligible FROM shopify_messages
      WHERE id = ? OR (${filter}) ORDER BY ${order}`).all(...params, afterId, ...params);
    const anchor = ordered.findIndex(row => row.id === afterId);
    if (anchor < 0) return {next: null};
    const next = ordered.slice(anchor + 1).find(row => row.eligible) || ordered.find(row => row.eligible);
    if (!next) return {next: null};
    const index = ordered.filter(row => row.eligible).indexOf(next);
    return {next: {id: next.id, page: Math.floor(index / pageSize) + 1}};
  }
  const total = getDB().prepare('SELECT COUNT(*) as total FROM shopify_messages ' + whereClause).get(...params)?.total || 0;
  const data = getDB().prepare(`SELECT * FROM shopify_messages ${whereClause} ORDER BY ${order} LIMIT ? OFFSET ?`).all(...params, pageSize, offset);

  return { data, total, page, pageSize };
}

function getShopifyMessageById(id) {
  const db = getDB();
  const message = db.prepare('SELECT * FROM shopify_messages WHERE id = ?').get(id);
  if (message) {
    const summary=message.conversation_id?db.prepare('SELECT summary_text,state FROM first_mail_summaries WHERE conversation_id=?').get(message.conversation_id):null;
    if(summary){message.first_message_summary=summary.summary_text;message.first_message_summary_state=summary.state;}
    message.attachments = db.prepare(`SELECT file_id, url, filename, mime_type FROM shopify_form_attachments
      WHERE shopify_message_id = ? ORDER BY ordinal`).all(id);
    const orderText = message.submission_id ? message.clean_order_number : [message.clean_order_number, message.order_number].join(' ');
    message.query_order_number = extractOrderIds(orderText).split(',')[0];
  }
  return message;
}

function getDirectFormForConversation(cid) {
  return getDB().prepare(`SELECT email,display_number FROM shopify_messages
    WHERE submission_id IS NOT NULL AND conversation_id=?`).get(cid);
}

function updateShopifyMessage(id, data) {
  const fields = [];
  const params = [];
  const cid=getDB().prepare('SELECT conversation_id FROM shopify_messages WHERE id=?').get(id)?.conversation_id;
  const notes=data.notes===undefined?undefined:preserveConcurrentTranslation(cid,data.notes,data.notes_base);
  if (data.status !== undefined) { fields.push('status = ?'); params.push(data.status); }
  if (notes !== undefined) { fields.push('notes = ?'); params.push(notes); }
  if (data.conversation_id !== undefined) { fields.push('conversation_id = ?'); params.push(data.conversation_id); }
  if (fields.length === 0) return;
  fields.push("updated_at = datetime('now','localtime')");
  params.push(id);
  getDB().prepare('UPDATE shopify_messages SET ' + fields.join(', ') + ' WHERE id = ?').run(...params);
  if (notes !== undefined) getDB().prepare(`UPDATE conversations SET notes=?,notes_source_message_id=NULL
    WHERE conversation_id=(SELECT conversation_id FROM shopify_messages WHERE id=?)`).run(notes,id);
}

function batchUpdateShopifyMessageStatus(ids, status) {
  const db = getDB();
  const stmt = db.prepare("UPDATE shopify_messages SET status = ?, updated_at = datetime('now','localtime') WHERE id = ?");
  const transaction = db.transaction(() => {
    let count = 0;
    for (const id of ids) {
      stmt.run(status, id);
      count++;
    }
    return count;
  });
  return transaction();
}

function insertShopifyMessage(data) {
  const cleanOrder = extractOrderIds((data.order_number || '') + ' ' + (data.message || ''));
  const stmt = getDB().prepare(`INSERT OR IGNORE INTO shopify_messages (google_row_id, submit_time, submit_time_clean, full_name, email, order_number, message, file_upload, clean_order_number)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`);
  return stmt.run(
    data.google_row_id, data.submit_time || '', data.submit_time_clean || '',
    data.full_name || '', data.email || '', data.order_number || '',
    data.message || '', data.file_upload || '', cleanOrder
  );
}

function getMaxShopifyRowId() {
  const row = getDB().prepare('SELECT MAX(CAST(google_row_id AS INTEGER)) as max_row FROM shopify_messages').get();
  return row?.max_row || 0;
}

function getShopifyMessageStats() {
  const total = getDB().prepare('SELECT COUNT(*) as c FROM shopify_messages').get()?.c || 0;
  const pending = getDB().prepare("SELECT COUNT(*) as c FROM shopify_messages WHERE status = '未处理'").get()?.c || 0;
  const done = getDB().prepare("SELECT COUNT(*) as c FROM shopify_messages WHERE status = '已处理'").get()?.c || 0;
  return { total, pending, done };
}

// ==================== 跨渠道标记 ====================

function updateCrossChannelTags(email) {
  if (!email) return;
  const db = getDB();

  // 1. 收集该邮箱在全渠道的来源
  const allSources = new Set();

  // 来自所有 conversations
  const convs = db.prepare(
    `SELECT DISTINCT source FROM conversations WHERE email = ?`
  ).all(email);
  for (const c of convs) {
    (c.source || '').split(',').filter(Boolean).map(s => s.trim()).forEach(s => allSources.add(s));
  }

  // 来自 shopify_messages 原始留言
  const smCount = db.prepare(
    `SELECT COUNT(*) as cnt FROM shopify_messages WHERE email = ?`
  ).get(email)?.cnt || 0;

  // 来自 shopify_messages 转化成的 conversation
  const shopifyConvCount = db.prepare(
    `SELECT COUNT(*) as cnt FROM conversations WHERE email = ?
      AND conversation_id LIKE 'shopify_%' AND conversation_id NOT GLOB 'shopify_review_*'`
  ).get(email)?.cnt || 0;

  if (smCount > 0 || shopifyConvCount > 0) {
    allSources.add('Shopify留言');
  }

  // 只有1个来源 → 所有 conversation 的 cross_channel_tags 都为空 → 清空返回
  if (allSources.size <= 1) {
    db.prepare(`UPDATE conversations SET cross_channel_tags = '' WHERE email = ?`).run(email);
    return;
  }

  // 2. 为每个 conversation 计算差值（所有来源 - 自身来源）
  const allConvs = db.prepare(
    `SELECT conversation_id, source FROM conversations WHERE email = ?`
  ).all(email);

  const updateStmt = db.prepare(
    `UPDATE conversations SET cross_channel_tags = ? WHERE conversation_id = ?`
  );

  for (const conv of allConvs) {
    const ownSources = new Set(
      (conv.source || '').split(',').filter(Boolean).map(s => s.trim())
    );
    const crossTags = [...allSources].filter(s => !ownSources.has(s)).join(',');
    updateStmt.run(crossTags, conv.conversation_id);
  }
}

function saveReviewFeedback(db, conversationId, {suggestion_id, rating, comment}) {
  const suggestionCheck = suggestion_id === null ? '' : `
    AND EXISTS (SELECT 1 FROM agent_suggestions
      WHERE id = @suggestion_id AND conversation_id = @conversation_id
        AND suggestion_type IN ('reply','status_answer'))`;
  const result = db.prepare(`
    INSERT INTO review_feedback (conversation_id, suggestion_id, rating, comment)
    SELECT conversation_id, @suggestion_id, @rating, @comment FROM conversations
    WHERE conversation_id = @conversation_id ${suggestionCheck}
  `).run({conversation_id: conversationId, suggestion_id, rating, comment});
  return result.changes ? result.lastInsertRowid : null;
}

module.exports = {
  getMailboxes, getMailboxById, getMailboxByEmail, createMailbox, updateMailbox, deleteMailbox,
  getConversations, getConversationById, updateConversation, deleteConversation,
  insertEmail, getEmailByMessageId, getLatestReceivedEmail, updateEmailSendStatus,
  upsertConversationFromEmail,
  insertAttachment,
  getTemplates, createTemplate, updateTemplate, deleteTemplate,
  getCustomers, updateCustomerNotes,
  getAIConfig, updateAIConfig,
  createDraft, getLatestDraft, saveReviewFeedback,
  getAllLabels, createLabel, updateLabel, deleteLabel, getConversationLabels, setConversationLabels, setConversationAfterSales,
  getStats,
  getShopifyMessages, getShopifyMessageById, getDirectFormForConversation, updateShopifyMessage,
  batchUpdateShopifyMessageStatus, insertShopifyMessage, getMaxShopifyRowId, getShopifyMessageStats,
  updateCrossChannelTags
};
