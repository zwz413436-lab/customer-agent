const { getDB, beijingTime } = require('./database');
const { extractOrderIds } = require('./mail-parser');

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

function getConversations({ status, source, search, label, page = 1, pageSize = 50 } = {}) {
  const where = [];
  const params = [];
  let join = '';
  // 仅显示近2年数据
  where.push("c.last_update_time >= datetime('now', '-2 years')");

  if (status && status !== 'all') {
    where.push('c.status = ?');
    params.push(status);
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
  if (search) {
    where.push('(c.customer_name LIKE ? OR c.email LIKE ? OR c.order_ids LIKE ? OR c.last_subject LIKE ?)');
    const s = `%${search}%`;
    params.push(s, s, s, s);
  }

  const whereClause = where.length > 0 ? 'WHERE ' + where.join(' AND ') : '';
  const offset = (page - 1) * pageSize;

  const total = getDB().prepare(`SELECT COUNT(DISTINCT c.conversation_id) as total FROM conversations c ${join} ${whereClause}`).get(...params)?.total || 0;
  const data = getDB().prepare(`SELECT DISTINCT c.*, (SELECT COUNT(*) FROM emails e WHERE e.conversation_id = c.conversation_id AND e.has_attachments = 1) > 0 as has_attachments, (SELECT GROUP_CONCAT(l.name) FROM conversation_labels cl JOIN labels l ON l.id = cl.label_id WHERE cl.conversation_id = c.conversation_id) as label_names FROM conversations c ${join} ${whereClause} ORDER BY c.last_update_time DESC LIMIT ? OFFSET ?`).all(...params, pageSize, offset);

  return { data, total, page, pageSize };
}

function getConversationById(conversationId) {
  const conv = getDB().prepare('SELECT * FROM conversations WHERE conversation_id = ?').get(conversationId);
  if (!conv) return null;
  conv.emails = getDB().prepare('SELECT * FROM emails WHERE conversation_id = ? ORDER BY email_time ASC').all(conversationId);
  for (const email of conv.emails) {
    email.attachments = getDB().prepare('SELECT * FROM attachments WHERE email_id = ?').all(email.message_id);
  }
  conv.labels = getDB().prepare(`
    SELECT l.id, l.name, l.color FROM labels l
    JOIN conversation_labels cl ON l.id = cl.label_id
    WHERE cl.conversation_id = ?
  `).all(conversationId);
  return conv;
}

function updateConversation(conversationId, data) {
  const fields = [];
  const params = [];
  if (data.status !== undefined) { fields.push('status = ?'); params.push(data.status); }
  if (data.notes !== undefined) { fields.push('notes = ?'); params.push(data.notes); }
  if (fields.length === 0) return;
  fields.push("updated_at = ?");
  params.push(beijingTime());
  params.push(conversationId);
  getDB().prepare(`UPDATE conversations SET ${fields.join(', ')} WHERE conversation_id = ?`).run(...params);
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
}

function getEmailByMessageId(messageId) {
  return getDB().prepare('SELECT * FROM emails WHERE message_id = ?').get(messageId);
}

function updateEmailSendStatus(messageId, status) {
  getDB().prepare("UPDATE emails SET send_status = ?, updated_at = ? WHERE message_id = ?").run(status, beijingTime(), messageId);
}

// ==================== 核心：邮件入库 + 对话更新 ====================

function upsertConversationFromEmail(emailData) {
  const db = getDB();
  const existing = db.prepare('SELECT * FROM conversations WHERE conversation_id = ?').get(emailData.conversation_id);

  if (!existing) {
    // 新建对话
    db.prepare(`INSERT INTO conversations (conversation_id, email, customer_name, status, last_update_time, source, last_subject, body_text, order_ids, incoming_count, outgoing_count)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`).run(
      emailData.conversation_id, emailData.conversation_id, emailData.customer_name || '',
      emailData.direction === '收' ? '待回复' : '已回复',
      emailData.email_time,
      emailData.direction === '收' ? emailData.source : '',
      emailData.subject || '',
      emailData.direction === '收' ? emailData.body_text : '',
      emailData.order_ids || '',
      emailData.direction === '收' ? 1 : 0,
      emailData.direction === '发' ? 1 : 0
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
      emailData.customer_name, emailData.customer_name,
      emailData.direction, emailData.direction,
      beijingTime(),
      emailData.conversation_id
    );
  }

  // 更新跨渠道标记
  updateCrossChannelTags(emailData.conversation_id);
}

// ==================== 附件 ====================

function insertAttachment(data) {
  const stmt = getDB().prepare('INSERT INTO attachments (email_id, filename, mime_type, size, storage_path) VALUES (?, ?, ?, ?, ?)');
  stmt.run(data.email_id, data.filename, data.mime_type || '', data.size || 0, data.storage_path);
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
  const where = [];
  const params = [];
  // 仅近2年数据
  where.push("c.last_update_time >= datetime('now', '-2 years')");
  if (search) {
    where.push('(c.customer_name LIKE ? OR c.email LIKE ? OR c.order_ids LIKE ?)');
    const s = '%' + search + '%';
    params.push(s, s, s);
  }
  const whereClause = 'WHERE ' + where.join(' AND ');
  const offset = (page - 1) * pageSize;

  const total = getDB().prepare('SELECT COUNT(DISTINCT c.conversation_id) as total FROM conversations c ' + whereClause).get(...params)?.total || 0;

  const data = getDB().prepare('SELECT c.conversation_id, c.email, c.customer_name, c.notes, c.created_at, c.last_update_time, (SELECT GROUP_CONCAT(o.product_name, char(10)) FROM orders o WHERE o.conversation_id = c.conversation_id) as products, (SELECT MIN(o.purchase_date) FROM orders o WHERE o.conversation_id = c.conversation_id) as first_purchase FROM conversations c ' + whereClause + ' ORDER BY c.last_update_time DESC LIMIT ? OFFSET ?').all(...params, pageSize, offset);

  return { data, total, page, pageSize };
}

function updateCustomerNotes(email, notes) {
  const sql = "UPDATE conversations SET notes = ?, updated_at = datetime('now','localtime') WHERE conversation_id = ?";
  getDB().prepare(sql).run(notes, email);
  return { success: true };
}


// ==================== Shopify 留言 ====================

function getShopifyMessages({ status, dateFrom, dateTo, search, page = 1, pageSize = 100 } = {}) {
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
    where.push('(order_number LIKE ? OR email LIKE ? OR full_name LIKE ?)');
    const s = '%' + search + '%';
    params.push(s, s, s);
  }

  const whereClause = where.length > 0 ? 'WHERE ' + where.join(' AND ') : '';
  const offset = (page - 1) * pageSize;

  const total = getDB().prepare('SELECT COUNT(*) as total FROM shopify_messages ' + whereClause).get(...params)?.total || 0;
  const data = getDB().prepare('SELECT * FROM shopify_messages ' + whereClause + ' ORDER BY CAST(google_row_id AS INTEGER) DESC LIMIT ? OFFSET ?').all(...params, pageSize, offset);

  return { data, total, page, pageSize };
}

function getShopifyMessageById(id) {
  return getDB().prepare('SELECT * FROM shopify_messages WHERE id = ?').get(id);
}

function updateShopifyMessage(id, data) {
  const fields = [];
  const params = [];
  if (data.status !== undefined) { fields.push('status = ?'); params.push(data.status); }
  if (data.notes !== undefined) { fields.push('notes = ?'); params.push(data.notes); }
  if (data.conversation_id !== undefined) { fields.push('conversation_id = ?'); params.push(data.conversation_id); }
  if (fields.length === 0) return;
  fields.push("updated_at = datetime('now','localtime')");
  params.push(id);
  getDB().prepare('UPDATE shopify_messages SET ' + fields.join(', ') + ' WHERE id = ?').run(...params);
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
    `SELECT COUNT(*) as cnt FROM conversations WHERE email = ? AND conversation_id LIKE 'shopify_%'`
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

module.exports = {
  getMailboxes, getMailboxById, getMailboxByEmail, createMailbox, updateMailbox, deleteMailbox,
  getConversations, getConversationById, updateConversation, deleteConversation,
  insertEmail, getEmailByMessageId, updateEmailSendStatus,
  upsertConversationFromEmail,
  insertAttachment,
  getTemplates, createTemplate, updateTemplate, deleteTemplate,
  getCustomers, updateCustomerNotes,
  getAIConfig, updateAIConfig,
  createDraft, getLatestDraft,
  getAllLabels, createLabel, updateLabel, deleteLabel, getConversationLabels, setConversationLabels,
  getStats,
  getShopifyMessages, getShopifyMessageById, updateShopifyMessage,
  batchUpdateShopifyMessageStatus, insertShopifyMessage, getMaxShopifyRowId, getShopifyMessageStats,
  updateCrossChannelTags
};
