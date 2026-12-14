const {translateWithFallback} = require('./translation-fallback');

const pendingByDatabase = new WeakMap();

function appendTranslationToNotes(db, id) {
  return db.transaction(() => {
    const row = db.prepare('SELECT * FROM shopify_messages WHERE id=?').get(id);
    if (!row?.first_message_translation?.trim() || row.first_translation_noted) return;
    const append = notes => !notes?.trim() ? row.first_message_translation
      : notes.includes(row.first_message_translation) ? notes : notes + '\n\n' + row.first_message_translation;
    db.prepare('UPDATE shopify_messages SET notes=?,first_translation_noted=1 WHERE id=?').run(append(row.notes),id);
    if (row.conversation_id) {
      const conv = db.prepare('SELECT notes FROM conversations WHERE conversation_id=?').get(row.conversation_id);
      if (conv) db.prepare('UPDATE conversations SET notes=?,notes_source_message_id=NULL WHERE conversation_id=?')
        .run(append(conv.notes),row.conversation_id);
    }
  }).immediate();
}

async function ensureShopifyFirstTranslation(db, id, translate = translateWithFallback) {
  const message = db.prepare('SELECT message,first_message_translation FROM shopify_messages WHERE id=?').get(id);
  if (!message?.message?.trim()) return false;
  if (message.first_message_translation?.trim()) {appendTranslationToNotes(db,id);return true;}
  let pending = pendingByDatabase.get(db);
  if (!pending) pendingByDatabase.set(db, pending = new Map());
  if (pending.has(id)) return pending.get(id);
  const work = Promise.resolve().then(async () => {
    try {
      const translated = await translate(message.message);
      if (typeof translated !== 'string' || !translated.trim()) return false;
      const saved = db.prepare(`UPDATE shopify_messages SET first_message_translation=?
        WHERE id=? AND message=? AND coalesce(first_message_translation,'')=''`)
        .run(translated.trim(), id, message.message).changes > 0;
      appendTranslationToNotes(db,id);
      return saved;
    } catch {
      return false;
    } finally {
      pending.delete(id);
    }
  });
  pending.set(id, work);
  return work;
}

module.exports = {ensureShopifyFirstTranslation,appendTranslationToNotes};
