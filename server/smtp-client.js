const nodemailer = require('nodemailer');
const { getMailboxByEmail } = require('./db-queries');
const { splitReply } = require('../frontend/reply-format');

function createTransporter(mailbox) {
  return nodemailer.createTransport({
    host: mailbox.smtp_host,
    port: mailbox.smtp_port,
    secure: mailbox.smtp_port === 465,
    auth: {
      user: mailbox.email,
      pass: mailbox.auth_code
    }
  });
}

function generateMessageId(mailboxEmail) {
  const domain = mailboxEmail.split('@')[1] || 'local';
  return `<${Date.now()}-${Math.random().toString(36).slice(2, 10)}@${domain}>`;
}

function envFlag(value) {
  return ['1', 'true', 'yes', 'on'].includes(String(value || '').trim().toLowerCase());
}

function resolveDelivery(options, env = process.env) {
  const delivery = {
    to: options.to,
    subject: options.subject || '',
    text: splitReply(options.text || '').text,
    inReplyTo: options.inReplyTo,
    references: options.references,
    attachments: options.attachments,
    testMode: false
  };

  if (!envFlag(env.EMAIL_TEST_MODE)) return delivery;

  const testRecipient = String(env.EMAIL_TEST_RECIPIENT || '').trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(testRecipient)) {
    throw new Error('EMAIL_TEST_MODE 已启用，但 EMAIL_TEST_RECIPIENT 无效');
  }
  if (delivery.attachments && delivery.attachments.length > 0 && !envFlag(env.EMAIL_TEST_ALLOW_ATTACHMENTS)) {
    throw new Error('测试发信默认禁止附件；如确有需要请显式设置 EMAIL_TEST_ALLOW_ATTACHMENTS=true');
  }

  const prefix = String(env.EMAIL_TEST_SUBJECT_PREFIX || '[RAG E2E TEST]').trim();
  delivery.to = testRecipient;
  delivery.subject = prefix && !delivery.subject.startsWith(prefix)
    ? `${prefix} ${delivery.subject}`.trim()
    : delivery.subject;
  delivery.text = [
    '【测试邮件】本邮件由售后 Agent 端到端测试生成，请勿作为真实客服回复。',
    '',
    delivery.text
  ].join('\n');
  // Never attach a canary delivery to a real customer thread.
  delivery.inReplyTo = undefined;
  delivery.references = undefined;
  delivery.testMode = true;
  return delivery;
}

// 将纯文本转为简易 HTML：**text** → <strong>text</strong>，换行 → <br>
function textToHtml(text) {
  if (!text) return '';
  var html = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
  // **加粗** 转换
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  // 换行转 <br>
  html = html.replace(/\n/g, '<br>\n');
  return html;
}

async function sendEmail({ mailboxEmail, to, subject, text, inReplyTo, references, attachments, messageId }, env = process.env) {
  const delivery = resolveDelivery({ to, subject, text, inReplyTo, references, attachments }, env);
  if (!delivery.text.trim()) throw new Error('empty_customer_reply');
  const mailbox = getMailboxByEmail(mailboxEmail);
  if (!mailbox) throw new Error('邮箱未找到: ' + mailboxEmail);

  const transporter = createTransporter(mailbox);
  const newMessageId = messageId || generateMessageId(mailboxEmail);

  var htmlBody = textToHtml(delivery.text);

  const mailOptions = {
    from: '"' + mailbox.name + '" <' + mailbox.email + '>',
    to: delivery.to,
    subject: delivery.subject,
    text: delivery.text,
    html: htmlBody,
    messageId: newMessageId,
    inReplyTo: delivery.inReplyTo || undefined,
    references: delivery.references || undefined
  };

  if (delivery.attachments && delivery.attachments.length > 0) {
    mailOptions.attachments = delivery.attachments.map(function(a) {
      return { filename: a.originalname, content: a.buffer, contentType: a.mimetype };
    });
  }

  let info;
  try {info = await transporter.sendMail(mailOptions);} finally {transporter.close();}

  return {
    messageId: newMessageId,
    rawMessageId: info.messageId || newMessageId,
    success: true,
    deliveredText: delivery.text,
    deliveredTo: delivery.to,
    testMode: delivery.testMode
  };
}

module.exports = { sendEmail, resolveDelivery };
