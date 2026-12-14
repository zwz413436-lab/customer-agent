const {randomUUID} = require('node:crypto');
const {Router} = require('express');
const multer = require('multer');

const maxBytes = 25 * 1024 * 1024;
const maxAttachments = 10;
const upload = multer({limits: {fileSize: maxBytes, files: 1, fields: 0}}).single('file');

const schema = `
  CREATE TABLE IF NOT EXISTS reply_drafts (
    message_id TEXT PRIMARY KEY REFERENCES emails(message_id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    suggestion_id INTEGER,
    subject TEXT NOT NULL,
    body_zh TEXT NOT NULL,
    body_en TEXT NOT NULL,
    updated_at TEXT NOT NULL
  );
  CREATE TABLE IF NOT EXISTS reply_draft_attachments (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES emails(message_id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    bytes BLOB NOT NULL,
    size INTEGER NOT NULL,
    position INTEGER
  );
  CREATE TABLE IF NOT EXISTS failed_reply_draft_versions (
    failed_message_id TEXT PRIMARY KEY REFERENCES emails(message_id) ON DELETE CASCADE,
    incoming_message_id TEXT NOT NULL REFERENCES emails(message_id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_reply_draft_attachments_message
    ON reply_draft_attachments(message_id, position);
`;

function createReplyDraftRouter(db) {
  const router = Router({mergeParams: true});
  const draftByMessage = db.prepare(`
    SELECT version, suggestion_id, subject, body_zh, body_en, updated_at
    FROM reply_drafts WHERE message_id = ?
  `);
  const attachmentList = db.prepare(`
    SELECT id, filename, size FROM reply_draft_attachments
    WHERE message_id = ? AND position IS NOT NULL ORDER BY position
  `);
  const incomingMail = db.prepare("SELECT 1 FROM emails WHERE message_id = ? AND conversation_id = ? AND direction = '收'");
  const readDraft = db.transaction(messageId => {
    const draft = draftByMessage.get(messageId);
    if(draft && db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_jobs'").get()) {
      draft.follow_up=db.prepare("SELECT record_id,state,last_error,send_attempts FROM follow_up_jobs WHERE incoming_id=? AND draft_version IS NOT NULL AND draft_owned=1 AND sent_message_id IS NULL AND state NOT IN ('completed','sent','sync_failed') ORDER BY created_at DESC LIMIT 1").get(messageId)||null;
    }
    return draft ? {...draft, attachments: attachmentList.all(messageId)} : null;
  });
  const save = db.transaction((messageId, input) => {
    const current = draftByMessage.get(messageId);
    if (input.version !== (current?.version ?? 0)) return {error: 'draft_version_conflict', status: 409};
    const attachments = db.prepare('SELECT id FROM reply_draft_attachments WHERE message_id = ?').all(messageId);
    const available = new Set(attachments.map(item => item.id));
    if (input.attachment_ids.some(id => !available.has(id))) return {error: 'invalid_draft_attachment', status: 400};

    db.prepare(`
      INSERT INTO reply_drafts VALUES (?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(message_id) DO UPDATE SET version = excluded.version, suggestion_id = excluded.suggestion_id,
        subject = excluded.subject, body_zh = excluded.body_zh, body_en = excluded.body_en,
        updated_at = excluded.updated_at
    `).run(messageId, input.version + 1, input.suggestion_id, input.subject, input.body_zh, input.body_en, new Date().toISOString());
    // Keep uploads that were staged by another editor until they are explicitly selected.
    const selected = new Set(input.attachment_ids);
    const remove = db.prepare('DELETE FROM reply_draft_attachments WHERE message_id = ? AND id = ? AND position IS NOT NULL');
    for (const item of attachments) {
      if (!selected.has(item.id)) remove.run(messageId, item.id);
    }
    const place = db.prepare('UPDATE reply_draft_attachments SET position = ? WHERE message_id = ? AND id = ?');
    input.attachment_ids.forEach((id, index) => place.run(index, messageId, id));
    return {draft: readDraft(messageId)};
  });
  const addAttachment = db.transaction((messageId, file) => {
    const stored = db.prepare('SELECT count(*) AS count, coalesce(sum(size), 0) AS bytes FROM reply_draft_attachments WHERE message_id = ?').get(messageId);
    if (stored.count >= maxAttachments || stored.bytes + file.size > maxBytes) return null;
    const result = {id: randomUUID(), filename: file.originalname, size: file.size};
    db.prepare('INSERT INTO reply_draft_attachments(id, message_id, filename, bytes, size) VALUES (?, ?, ?, ?, ?)')
      .run(result.id, messageId, result.filename, file.buffer, result.size);
    return result;
  });

  router.use((req, res, next) => {
    res.set('Cache-Control', 'no-store');
    if (!incomingMail.get(req.params.messageId, req.params.conversationId)) {
      return res.status(404).json({error: 'incoming_message_not_found'});
    }
    next();
  });
  router.get('/', (req, res) => {
    const result={draft:readDraft(req.params.messageId)};
    if(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_jobs'").get()) {
      result.follow_up_status=db.prepare('SELECT record_id,state,last_error,kind FROM follow_up_jobs WHERE conversation_id=? ORDER BY created_at DESC').all(req.params.conversationId);
    }
    res.json(result);
  });
  router.put('/', (req, res) => {
    const input = req.body || {};
    const suggestionId = input.suggestion_id ?? null;
    const ids = input.attachment_ids;
    if (!Number.isSafeInteger(input.version) || input.version < 0 || input.version >= Number.MAX_SAFE_INTEGER ||
        (suggestionId !== null && (!Number.isSafeInteger(suggestionId) || suggestionId < 1)) ||
        typeof input.subject !== 'string' || typeof input.body_zh !== 'string' || typeof input.body_en !== 'string' ||
        !Array.isArray(ids) || ids.length > maxAttachments || ids.some(id => typeof id !== 'string') ||
        new Set(ids).size !== ids.length) {
      return res.status(400).json({error: 'invalid_reply_draft'});
    }
    const result = save.immediate(req.params.messageId, {...input, suggestion_id: suggestionId});
    if (result.error) return res.status(result.status).json({error: result.error});
    res.json(result);
  });
  router.post('/attachments', (req, res, next) => {
    upload(req, res, error => {
      if (error) return res.status(error.code === 'LIMIT_FILE_SIZE' ? 413 : 400).json({error: 'invalid_attachment_upload'});
      if (!req.file) return res.status(400).json({error: 'attachment_required'});
      try {
        const result = addAttachment.immediate(req.params.messageId, req.file);
        if (!result) return res.status(413).json({error: 'draft_attachment_limit'});
        res.status(201).json(result);
      } catch (error) {
        next(error);
      }
    });
  });
  router.get('/attachments/:id', (req, res) => {
    const file = db.prepare('SELECT filename, bytes FROM reply_draft_attachments WHERE id = ? AND message_id = ?')
      .get(req.params.id, req.params.messageId);
    if (!file) return res.status(404).json({error: 'draft_attachment_not_found'});
    res.attachment(file.filename).type('application/octet-stream').set('X-Content-Type-Options', 'nosniff').send(file.bytes);
  });
  router.delete('/attachments/:id', (req, res) => {
    const result = db.prepare('DELETE FROM reply_draft_attachments WHERE id = ? AND message_id = ? AND position IS NULL')
      .run(req.params.id, req.params.messageId);
    if (!result.changes) return res.status(404).json({error: 'staged_attachment_not_found'});
    res.sendStatus(204);
  });
  return router;
}

function clearSentReplyDraft(db, conversationId, messageId, version, updatedAt,{preserveFollowUp=false}={}) {
  if (!messageId || !Number.isSafeInteger(version) || version < 1 || !updatedAt) return false;
  return db.transaction(() => {
    if(preserveFollowUp&&db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_jobs'").get()&&
      db.prepare("SELECT 1 FROM follow_up_jobs WHERE conversation_id=? AND incoming_id=? AND draft_owned=1 AND sent_message_id IS NULL AND send_attempts=0 AND state IN ('ready','manual_review')").get(conversationId,messageId))return false;
    const removed = db.prepare(`
      DELETE FROM reply_drafts
      WHERE message_id = ? AND version = ? AND updated_at = ? AND EXISTS (
        SELECT 1 FROM emails WHERE message_id = reply_drafts.message_id
          AND conversation_id = ? AND direction = '收'
      )
    `).run(messageId, version, updatedAt, conversationId);
    if (!removed.changes) return false;
    if(db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_jobs'").get()) {
      db.prepare("UPDATE follow_up_jobs SET draft_owned=0,state=CASE WHEN state IN ('ready','failed') THEN 'paused' ELSE state END,last_error=CASE WHEN state IN ('ready','failed') THEN 'draft_sent_by_other_flow' ELSE last_error END WHERE incoming_id=? AND draft_owned=1").run(messageId);
    }
    db.prepare('DELETE FROM reply_draft_attachments WHERE message_id = ? AND position IS NOT NULL').run(messageId);
    return true;
  }).immediate();
}

function rememberFailedReplyDraft(db, failedId, conversationId, incomingId, version, updatedAt) {
  if (!incomingId || !Number.isSafeInteger(version) || version < 1 || typeof updatedAt !== 'string') return;
  db.prepare(`
    INSERT INTO failed_reply_draft_versions
    SELECT ?, draft.message_id, draft.version, draft.updated_at
    FROM reply_drafts draft JOIN emails incoming USING (message_id)
    WHERE draft.message_id = ? AND draft.version = ? AND draft.updated_at = ?
      AND incoming.conversation_id = ? AND incoming.direction = '收'
  `).run(failedId, incomingId, version, updatedAt, conversationId);
}

function clearRetriedReplyDraft(db, failedId, conversationId) {
  return db.transaction(() => {
    const original = db.prepare('SELECT * FROM failed_reply_draft_versions WHERE failed_message_id = ?').get(failedId);
    if (!original) return false;
    const cleared = clearSentReplyDraft(db, conversationId, original.incoming_message_id, original.version, original.updated_at);
    db.prepare('DELETE FROM failed_reply_draft_versions WHERE failed_message_id = ?').run(failedId);
    return cleared;
  }).immediate();
}

module.exports = {schema, createReplyDraftRouter, clearSentReplyDraft, rememberFailedReplyDraft, clearRetriedReplyDraft};
