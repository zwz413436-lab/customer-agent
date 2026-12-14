// SQLite requires rebuilding the parent table to relax the old Sheets-only NOT NULL.
function allowDirectSubmissions(db) {
  const source = db.prepare("SELECT sql FROM sqlite_schema WHERE type='table' AND name='shopify_messages'").get().sql;
  const sheetColumn = /\bgoogle_row_id\s+TEXT\s+UNIQUE\s+NOT\s+NULL\b/i;
  if (!sheetColumn.test(source)) throw Error('unrecognized_shopify_sheet_schema');
  const retained = db.prepare("SELECT sql FROM sqlite_schema WHERE tbl_name='shopify_messages' AND type IN ('index','trigger') AND sql IS NOT NULL").all();
  const previous = db.prepare("SELECT seq FROM sqlite_sequence WHERE name='shopify_messages'").get();
  const create = source.replace(/^CREATE TABLE\s+["`\[]?shopify_messages["`\]]?/i, 'CREATE TABLE shopify_messages_upgrade');
  if (create === source) throw Error('unrecognized_shopify_table_schema');
  db.exec(create.replace(sheetColumn, 'google_row_id TEXT UNIQUE'));
  db.exec(`INSERT INTO shopify_messages_upgrade SELECT * FROM shopify_messages;
    DROP TABLE shopify_messages;
    ALTER TABLE shopify_messages_upgrade RENAME TO shopify_messages;`);
  for (const item of retained) db.exec(item.sql);
  if (previous) {
    db.prepare("DELETE FROM sqlite_sequence WHERE name='shopify_messages'").run();
    db.prepare("INSERT INTO sqlite_sequence(name,seq) VALUES('shopify_messages',?)").run(previous.seq);
  }
}

function installShopifyFormsSchema(db) {
  const foreignKeys = db.pragma('foreign_keys', {simple:true});
  const legacyAlter = db.pragma('legacy_alter_table', {simple:true});
  try {
    db.pragma('foreign_keys = OFF');
    db.pragma('legacy_alter_table = ON');
    db.transaction(() => {
      const columns = db.pragma('table_info(shopify_messages)');
      if (columns.find(c => c.name === 'google_row_id')?.notnull) allowDirectSubmissions(db);
      for (const name of ['shop_id','form_id','submission_id','display_number','payload_hash','email_thread_id']) {
        if (!columns.some(c => c.name === name)) db.exec('ALTER TABLE shopify_messages ADD COLUMN ' + name + ' TEXT');
      }
      db.exec(`CREATE UNIQUE INDEX IF NOT EXISTS idx_shopify_forms_submission ON shopify_messages(shop_id,submission_id);
        CREATE TABLE IF NOT EXISTS shopify_form_attachments (
          shopify_message_id INTEGER NOT NULL REFERENCES shopify_messages(id) ON DELETE CASCADE,
          ordinal INTEGER NOT NULL, file_id TEXT, url TEXT, filename TEXT, mime_type TEXT,
          PRIMARY KEY(shopify_message_id,ordinal)
        );`);
      if (db.pragma('foreign_key_check(shopify_outbound_messages)').length ||
          db.pragma('foreign_key_check(shopify_form_attachments)').length) throw Error('invalid_shopify_message_reference');
    }).immediate();
  } finally {
    db.pragma('legacy_alter_table = ' + legacyAlter);
    db.pragma('foreign_keys = ' + foreignKeys);
  }
}

module.exports = { installShopifyFormsSchema };
