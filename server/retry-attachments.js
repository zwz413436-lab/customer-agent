const schema = `
  CREATE TABLE IF NOT EXISTS email_retry_attachments (
    message_id TEXT NOT NULL REFERENCES emails(message_id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT,
    bytes BLOB NOT NULL,
    PRIMARY KEY (message_id, position)
  );
`;

function storeRetryAttachments(db, messageId, attachments) {
  if (!attachments.length) return;
  const insert = db.prepare(`
    INSERT INTO email_retry_attachments(message_id, position, filename, mime_type, bytes)
    VALUES (?, ?, ?, ?, ?)
  `);
  attachments.forEach((attachment, position) => {
    insert.run(messageId, position, attachment.originalname, attachment.mimetype ?? null, attachment.buffer);
  });
}

function clearRetryAttachments(db, messageId) {
  db.prepare('DELETE FROM email_retry_attachments WHERE message_id = ?').run(messageId);
}

async function sendRetry(db, email, mailboxEmail, sendEmail) {
  const attachments = db.prepare(`
    SELECT filename AS originalname, mime_type AS mimetype, bytes AS buffer
    FROM email_retry_attachments WHERE message_id = ? ORDER BY position
  `).all(email.message_id);
  if (email.has_attachments && !attachments.length) throw new Error('retry_attachments_unavailable');
  const result = await sendEmail({
    mailboxEmail,
    to: email.to_email,
    subject: email.subject,
    text: email.body_text,
    inReplyTo: email.in_reply_to,
    references: email.references_text,
    attachments,
  });
  if (!result?.success || result.testMode || !(result.rawMessageId || result.messageId) ||
      String(result.deliveredTo || '').trim().toLowerCase() !== email.to_email.trim().toLowerCase()) {
    throw new Error('retry_delivery_unconfirmed');
  }
  return result;
}

module.exports = {schema, storeRetryAttachments, sendRetry, clearRetryAttachments};
