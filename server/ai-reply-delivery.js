const {draftText} = require('../frontend/service-workcard');
const {splitReply} = require('../frontend/reply-format');

function customerReplyBody(text) {
  const marker = 'Final Customer Reply Draft:';
  const start = text.indexOf(marker);
  return start < 0 ? text : text.slice(start + marker.length).trimStart().replace(/^Subject:[^\n]*\n+/, '');
}

function findReplySource(db, conversationId, {agent_suggestion_id, ai_draft_id}) {
  if (agent_suggestion_id && ai_draft_id) return null;
  const id = Number(agent_suggestion_id || ai_draft_id);
  if (!Number.isSafeInteger(id) || id < 1) return null;
  if (agent_suggestion_id) {
    const suggestion = db.prepare(`
      SELECT payload FROM agent_suggestions
      WHERE id=? AND conversation_id=? AND suggestion_type IN ('reply','status_answer')
    `).get(id, conversationId);
    const original = suggestion && splitReply(customerReplyBody(draftText(suggestion))).text;
    return original ? {suggestionId: id, legacyDraftId: null, original} : null;
  }
  const draft = db.prepare('SELECT draft_text FROM ai_drafts WHERE id=? AND conversation_id=?').get(id, conversationId);
  const original = draft && splitReply(customerReplyBody(draft.draft_text.trim())).text;
  return original ? {suggestionId: null, legacyDraftId: id, original} : null;
}

function findLatestAgentReplySource(db, conversationId) {
  const hasSuggestions = db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_suggestions'").get();
  if (!hasSuggestions) return null;
  const latest = db.prepare(`
    SELECT id, payload FROM agent_suggestions
    WHERE conversation_id=? AND suggestion_type IN ('reply','status_answer')
    ORDER BY created_at DESC, id DESC
  `).iterate(conversationId);
  for (const suggestion of latest) {
    const original = splitReply(customerReplyBody(draftText(suggestion))).text;
    if (original) return {suggestionId: suggestion.id, legacyDraftId: null, original};
  }
  return null;
}

function localTimestamp(value) {
  return value ? value.slice(0, 19).replace('T', ' ') : null;
}

function recordReplyDelivery(db, messageId, source, reply, sentAt, smtpBody = null) {
  db.prepare(`
    INSERT INTO ai_reply_delivery(message_id,suggestion_id,legacy_draft_id,original_body,reply_body,sent_at,smtp_body)
    VALUES (?,?,?,?,?,?,?)
  `).run(messageId, source?.suggestionId ?? null, source?.legacyDraftId ?? null, source?.original ?? '',
    splitReply(reply).text, localTimestamp(sentAt), smtpBody);
}

function markReplyDelivered(db, messageId, sentAt, smtpBody, latest = null) {
  db.prepare(`
    UPDATE ai_reply_delivery SET sent_at=?, smtp_body=?,
      suggestion_id=COALESCE(?,suggestion_id),
      legacy_draft_id=CASE WHEN ? IS NULL THEN legacy_draft_id ELSE NULL END,
      original_body=COALESCE(?,original_body)
    WHERE message_id=? AND sent_at IS NULL
  `).run(localTimestamp(sentAt), smtpBody, latest?.suggestionId ?? null,
    latest?.suggestionId ?? null, latest?.original ?? null, messageId);
}

function readReplyDeliveries(db, from, to) {
  if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_reply_delivery'").get()) return [];
  return db.prepare(`
    SELECT delivery.*, email.conversation_id, email.subject
    FROM ai_reply_delivery delivery JOIN emails email USING(message_id)
    WHERE delivery.sent_at >= ? AND delivery.sent_at < ? AND email.send_status='已发送'
    ORDER BY delivery.sent_at, delivery.message_id
  `).all(from, to);
}

module.exports = {customerReplyBody, findReplySource, findLatestAgentReplySource, recordReplyDelivery, markReplyDelivered, readReplyDeliveries};
