const {recordShopifyDelivery} = require('./shopify-agent');
const {latestInbound} = require('./latest-inbound');
const {normalizeCustomerIdentity, isSingleMailbox} = require('./customer-name');

function isFormRecipient(form, to) {
  if (typeof to !== 'string' || typeof form.email !== 'string' || /[\r\n]/.test(to)) return false;
  const actual = normalizeCustomerIdentity(to);
  return isSingleMailbox(actual) && isSingleMailbox(form.email) && actual === normalizeCustomerIdentity(form.email);
}

// The caller commits the email's sent state, real SMTP IDs and queue update together.
function completeShopifyRetry(db, email, result, sentAt) {
  const rows = db.prepare('SELECT id FROM shopify_messages WHERE conversation_id=? LIMIT 2').all(email.conversation_id);
  if (rows.length !== 1) return null;
  const id = rows[0].id;
  recordShopifyDelivery(db, email.conversation_id, result.rawMessageId, result.messageId);
  // General mail failures already incremented the outgoing count. Template failures only stored the email.
  if (email.message_id.startsWith('<shopify-' + id + '-fail-')) {
    db.prepare('UPDATE conversations SET outgoing_count=outgoing_count+1 WHERE conversation_id=?').run(email.conversation_id);
  }
  const latest = latestInbound(db, email.conversation_id);
  const newer = db.prepare(`SELECT 1 FROM emails WHERE conversation_id=? AND direction='收' AND
    rowid > (SELECT rowid FROM emails WHERE message_id=?) LIMIT 1`).get(email.conversation_id,email.message_id);
  if (!latest || newer || latest.message_id !== email.in_reply_to) return null;
  db.prepare(`UPDATE conversations SET status='已回复',last_update_time=?,updated_at=?,last_subject=?
    WHERE conversation_id=?`).run(sentAt,sentAt,email.subject,email.conversation_id);
  db.prepare("UPDATE shopify_messages SET status='已处理',updated_at=? WHERE id=?").run(sentAt,id);
  return id;
}

module.exports = {completeShopifyRetry, isFormRecipient};
