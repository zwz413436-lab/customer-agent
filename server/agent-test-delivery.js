const { getEmailTestConfig } = require('./email-test-config');
const { splitReply } = require('../frontend/reply-format');

class AgentTestDeliveryError extends Error {
  constructor(message, statusCode = 400) {
    super(message);
    this.statusCode = statusCode;
  }
}

function parseDraft(payload) {
  return splitReply(payload).text;
}

async function sendAgentTestDelivery({ db, smtpClient, input, env = process.env }) {
  const config = getEmailTestConfig(env);
  if (!config.enabled) {
    throw new AgentTestDeliveryError(config.error || '测试发信模式未启用', 403);
  }

  const conversationId = String(input.conversation_id || '').trim();
  const suggestionId = Number.parseInt(input.suggestion_id, 10);
  const editedText = String(input.body_text || '').trim();
  if (!conversationId || !Number.isInteger(suggestionId) || suggestionId <= 0) {
    throw new AgentTestDeliveryError('缺少 conversation_id 或 suggestion_id');
  }

  const suggestion = db.prepare(
    `SELECT id, conversation_id, suggestion_type, payload, status
       FROM agent_suggestions WHERE id=? AND conversation_id=?`
  ).get(suggestionId, conversationId);
  if (!suggestion) throw new AgentTestDeliveryError('Agent 草稿不存在或不属于当前会话', 404);
  if (!['reply', 'status_answer'].includes(suggestion.suggestion_type)) {
    throw new AgentTestDeliveryError(`草稿类型 ${suggestion.suggestion_type} 不允许邮件测试发送`);
  }

  const conversation = db.prepare(
    'SELECT conversation_id, email, last_subject FROM conversations WHERE conversation_id=?'
  ).get(conversationId);
  if (!conversation) throw new AgentTestDeliveryError('会话不存在', 404);

  const mailboxEmail = String(input.mailbox_email || '').trim();
  const mailbox = mailboxEmail
    ? db.prepare('SELECT email, name FROM mailboxes WHERE enabled=1 AND email=?').get(mailboxEmail)
    : db.prepare("SELECT email, name FROM mailboxes WHERE enabled=1 ORDER BY CASE WHEN lower(email) LIKE 'support%' THEN 0 ELSE 1 END, sort_order, id LIMIT 1").get();
  if (!mailbox) throw new AgentTestDeliveryError('没有可用的发件邮箱');

  const bodyText = splitReply(editedText || suggestion.payload).text;
  if (!bodyText) throw new AgentTestDeliveryError('Agent 草稿为空');
  if (bodyText.length > 20000) throw new AgentTestDeliveryError('Agent 草稿过长');
  const subject = String(input.subject || '').trim() || `Re: ${String(conversation.last_subject || '').replace(/^(Re:\s*)+/i, '')}`;

  const result = await smtpClient.sendEmail({
    mailboxEmail: mailbox.email,
    to: conversation.email,
    subject,
    text: bodyText
  });
  if (!result.testMode || result.deliveredTo !== config.recipient) {
    throw new AgentTestDeliveryError('SMTP 测试收件人保护未生效', 500);
  }
  return {
    success: true,
    suggestion_id: suggestion.id,
    delivered_to: config.recipientMasked,
    message_id: result.rawMessageId || result.messageId,
    test_mode: true
  };
}

module.exports = { AgentTestDeliveryError, parseDraft, sendAgentTestDelivery };
