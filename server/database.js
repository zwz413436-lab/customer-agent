const {afterSalesLabels} = require('./after-sales-labels');
const Database = require('better-sqlite3');
const path = require('path');
const fs = require('fs');

let db = null;

function initDatabase(dbPath) {
  const dir = path.dirname(dbPath);
  if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });

  db = new Database(dbPath);

  db.pragma('journal_mode = WAL');
  db.pragma('foreign_keys = ON');
  db.pragma('busy_timeout = 5000');

  db.exec(`
    CREATE TABLE IF NOT EXISTS mailboxes (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      sort_order INTEGER NOT NULL DEFAULT 0,
      name TEXT NOT NULL,
      email TEXT NOT NULL UNIQUE,
      auth_code TEXT NOT NULL,
      imap_host TEXT NOT NULL,
      imap_port INTEGER NOT NULL DEFAULT 993,
      smtp_host TEXT NOT NULL,
      smtp_port INTEGER NOT NULL DEFAULT 465,
      sent_folder TEXT DEFAULT '',
      enabled INTEGER NOT NULL DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS conversations (
      conversation_id TEXT PRIMARY KEY,
      email TEXT NOT NULL,
      customer_name TEXT DEFAULT '',
      status TEXT NOT NULL DEFAULT '待回复' CHECK(status IN ('待回复','已回复','已关闭')),
      last_update_time TEXT DEFAULT '',
      source TEXT DEFAULT '',
      last_subject TEXT DEFAULT '',
      body_text TEXT DEFAULT '',
      order_ids TEXT DEFAULT '',
      notes TEXT DEFAULT '',
      labels TEXT DEFAULT '',
      incoming_count INTEGER NOT NULL DEFAULT 0,
      outgoing_count INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
      updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS emails (
      message_id TEXT PRIMARY KEY,
      conversation_id TEXT NOT NULL,
      in_reply_to TEXT DEFAULT '',
      references_text TEXT DEFAULT '',
      direction TEXT NOT NULL CHECK(direction IN ('收','发')),
      to_email TEXT DEFAULT '',
      from_email TEXT NOT NULL,
      customer_name TEXT DEFAULT '',
      email_time TEXT NOT NULL,
      subject TEXT DEFAULT '',
      body_text TEXT DEFAULT '',
      order_ids TEXT DEFAULT '',
      source TEXT DEFAULT '',
      has_attachments INTEGER NOT NULL DEFAULT 0,
      send_status TEXT DEFAULT NULL,
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
      updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
      FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id)
    );

    CREATE TABLE IF NOT EXISTS attachments (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      email_id TEXT NOT NULL,
      filename TEXT NOT NULL,
      mime_type TEXT DEFAULT '',
      size INTEGER NOT NULL DEFAULT 0,
      storage_path TEXT NOT NULL,
      FOREIGN KEY (email_id) REFERENCES emails(message_id)
    );

    CREATE TABLE IF NOT EXISTS templates (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      title TEXT NOT NULL,
      subject TEXT NOT NULL,
      body TEXT NOT NULL,
      mailbox_email TEXT DEFAULT '',
      FOREIGN KEY (mailbox_email) REFERENCES mailboxes(email)
    );

    CREATE TABLE IF NOT EXISTS ai_config (
      id INTEGER PRIMARY KEY DEFAULT 1 CHECK(id = 1),
      provider TEXT NOT NULL DEFAULT 'openai',
      label TEXT NOT NULL DEFAULT 'GPT',
      api_key TEXT DEFAULT '',
      base_url TEXT NOT NULL DEFAULT 'https://api.openai.com/v1',
      model TEXT NOT NULL DEFAULT 'gpt-4.1-mini',
      temperature REAL NOT NULL DEFAULT 0.7,
      max_tokens INTEGER NOT NULL DEFAULT 2000,
      system_prompt TEXT DEFAULT '',
      auto_generate INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS ai_drafts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      conversation_id TEXT NOT NULL,
      draft_text TEXT NOT NULL,
      model TEXT DEFAULT '',
      tokens_used INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
      FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id)
    );

    CREATE TABLE IF NOT EXISTS ai_reply_delivery (
      message_id TEXT PRIMARY KEY REFERENCES emails(message_id) ON DELETE CASCADE,
      suggestion_id INTEGER,
      legacy_draft_id INTEGER,
      original_body TEXT NOT NULL,
      reply_body TEXT NOT NULL,
      smtp_body TEXT,
      sent_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_ai_reply_delivery_sent_at ON ai_reply_delivery(sent_at);

    CREATE TABLE IF NOT EXISTS review_feedback (
      id INTEGER PRIMARY KEY,
      conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
      suggestion_id INTEGER,
      rating TEXT NOT NULL CHECK (rating IN ('satisfied','adjust')),
      comment TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS labels (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL UNIQUE,
      color TEXT DEFAULT '#3b82f6',
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    );

    CREATE TABLE IF NOT EXISTS conversation_labels (
      conversation_id TEXT NOT NULL,
      label_id INTEGER NOT NULL,
      PRIMARY KEY (conversation_id, label_id),
      FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE,
      FOREIGN KEY (label_id) REFERENCES labels(id) ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_emails_conversation ON emails(conversation_id);
    CREATE INDEX IF NOT EXISTS idx_emails_email_time ON emails(email_time);
    CREATE INDEX IF NOT EXISTS idx_conversations_status ON conversations(status);
    CREATE INDEX IF NOT EXISTS idx_conversations_last_update ON conversations(last_update_time);
    CREATE INDEX IF NOT EXISTS idx_attachments_email ON attachments(email_id);
    CREATE INDEX IF NOT EXISTS idx_conversation_labels_label ON conversation_labels(label_id);
  `);

  const ensureLabel = db.prepare('INSERT OR IGNORE INTO labels (name) VALUES (?)');
  db.transaction(() => afterSalesLabels.forEach(label => ensureLabel.run(label)))();

  // 迁移旧 append-only 列
  try { db.exec(`ALTER TABLE conversations ADD COLUMN incoming_count INTEGER NOT NULL DEFAULT 0`); } catch (e) { /* 列已存在 */ }
  try { db.exec('ALTER TABLE conversations ADD COLUMN notes_source_message_id TEXT'); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE conversations ADD COLUMN outgoing_count INTEGER NOT NULL DEFAULT 0`); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE conversations ADD COLUMN labels TEXT DEFAULT ''`); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE ai_config ADD COLUMN mode TEXT NOT NULL DEFAULT 'chat'`); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE ai_config ADD COLUMN assistant_id TEXT DEFAULT ''`); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE ai_config ADD COLUMN file_ids TEXT DEFAULT ''`); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE templates ADD COLUMN attachment TEXT DEFAULT ''`); } catch (e) { /* 列已存在 */ }
  try { db.exec(`ALTER TABLE conversations ADD COLUMN cross_channel_tags TEXT DEFAULT ''`); } catch (e) { /* 列已存在 */ }
  if (!db.pragma('table_info(conversations)').some(column => column.name === 'thread_review_reason')) {
    db.exec("ALTER TABLE conversations ADD COLUMN thread_review_reason TEXT NOT NULL DEFAULT ''");
  }
  try { db.exec(`ALTER TABLE shopify_messages ADD COLUMN clean_order_number TEXT DEFAULT ''`); } catch (e) { /* 列已存在 */ }

  // 回填历史数据
  db.exec(`
    UPDATE conversations SET incoming_count = (SELECT COUNT(*) FROM emails WHERE emails.conversation_id = conversations.conversation_id AND direction='收') WHERE incoming_count = 0;
    UPDATE conversations SET outgoing_count = (SELECT COUNT(*) FROM emails WHERE emails.conversation_id = conversations.conversation_id AND direction='发') WHERE outgoing_count = 0;
  `);

  // 迁移旧 labels 文本列 → 新独立表
  const oldLabels = db.prepare("SELECT conversation_id, labels FROM conversations WHERE labels != ''").all();
  for (const row of oldLabels) {
    const names = row.labels.split(',').filter(Boolean).map(s => s.trim());
    for (const name of names) {
      // ensure label exists
      db.prepare('INSERT OR IGNORE INTO labels (name) VALUES (?)').run(name);
      const lbl = db.prepare('SELECT id FROM labels WHERE name = ?').get(name);
      if (lbl) {
        db.prepare('INSERT OR IGNORE INTO conversation_labels (conversation_id, label_id) VALUES (?, ?)').run(row.conversation_id, lbl.id);
      }
    }
  }

  // 确保 ai_config 有默认行
  db.exec(`INSERT OR IGNORE INTO ai_config (id) VALUES (1);`);

    // ==================== Shopify 留言 ====================
  db.exec(`
    CREATE TABLE IF NOT EXISTS shopify_messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      google_row_id TEXT UNIQUE,
      submit_time TEXT DEFAULT '',
      submit_time_clean TEXT DEFAULT '',
      full_name TEXT DEFAULT '',
      email TEXT DEFAULT '',
      order_number TEXT DEFAULT '',
      clean_order_number TEXT DEFAULT '',
      message TEXT DEFAULT '',
      file_upload TEXT DEFAULT '',
      status TEXT DEFAULT '未处理' CHECK(status IN ('未处理','已处理')),
      notes TEXT DEFAULT '',
      conversation_id TEXT,
      synced_at TEXT DEFAULT (datetime('now','localtime')),
      created_at TEXT DEFAULT (datetime('now','localtime')),
      updated_at TEXT DEFAULT (datetime('now','localtime'))
    );

    CREATE INDEX IF NOT EXISTS idx_sm_status ON shopify_messages(status);
    CREATE INDEX IF NOT EXISTS idx_sm_submit_time ON shopify_messages(submit_time_clean);
    CREATE INDEX IF NOT EXISTS idx_sm_email ON shopify_messages(email);
    CREATE INDEX IF NOT EXISTS idx_sm_order ON shopify_messages(order_number);
    CREATE INDEX IF NOT EXISTS idx_sm_google_row ON shopify_messages(google_row_id);
    CREATE INDEX IF NOT EXISTS idx_sm_conv ON shopify_messages(conversation_id);
    CREATE TABLE IF NOT EXISTS shopify_outbound_messages (
      message_id TEXT PRIMARY KEY,
      shopify_message_id INTEGER NOT NULL REFERENCES shopify_messages(id) ON DELETE CASCADE
    );
  `);

  require('./shopify-forms-schema').installShopifyFormsSchema(db);
  if (!db.pragma('table_info(shopify_messages)').some(column => column.name === 'first_message_translation')) {
    db.exec("ALTER TABLE shopify_messages ADD COLUMN first_message_translation TEXT NOT NULL DEFAULT ''");
  }
  if (!db.pragma('table_info(shopify_messages)').some(column => column.name === 'first_translation_noted')) {
    db.exec('ALTER TABLE shopify_messages ADD COLUMN first_translation_noted INTEGER NOT NULL DEFAULT 0');
  }
  require('./first-mail-translation').installFirstMailTranslationSchema(db);
  require('./first-mail-summary').installFirstMailSummarySchema(db);
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '004_create_order_item.sql'), 'utf8'));
  require('./order-item-names').installOrderItemNameSchema(db);
  require('./mcf-name-store').installMcfNameSchema(db);
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '005_create_product.sql'), 'utf8'));
  require('./order-item-warranty').migrateOrderItemWarranty(db);
  require('./address-resolution').installAddressSchema(db);
  require('./customer-mail-audit').installCustomerMailFactsSchema(db);
  require('./mcf-logistics').installMcfLogisticsSchema(db);
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '006_create_troubleshooting.sql'), 'utf8'));
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '007_create_service_review.sql'), 'utf8'));
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '010_create_image_order_ocr.sql'), 'utf8'));
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '011_create_manual_attachment_approval.sql'), 'utf8'));
  db.exec(fs.readFileSync(path.join(__dirname, 'migrations', '013_create_return_pdf_rules.sql'), 'utf8'));
console.log('[DB] 数据库初始化完成:', dbPath);
  return db;
}

function getDB() {
  if (!db) throw new Error('数据库未初始化');
  return db;
}

function beijingTime() {
  const d = new Date();
  const Y = d.getFullYear();
  const M = String(d.getMonth() + 1).padStart(2, '0');
  const D = String(d.getDate()).padStart(2, '0');
  const h = String(d.getHours()).padStart(2, '0');
  const m = String(d.getMinutes()).padStart(2, '0');
  const s = String(d.getSeconds()).padStart(2, '0');
  return `${Y}-${M}-${D}T${h}:${m}:${s}+08:00`;
}

module.exports = { initDatabase, getDB, beijingTime };
