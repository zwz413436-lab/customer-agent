const nodemailer = require('nodemailer');
const { getMailboxByEmail } = require('./db-queries');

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

async function sendEmail({ mailboxEmail, to, subject, text, inReplyTo, references, attachments }) {
  const mailbox = getMailboxByEmail(mailboxEmail);
  if (!mailbox) throw new Error('邮箱未找到: ' + mailboxEmail);

  const transporter = createTransporter(mailbox);
  const newMessageId = generateMessageId(mailboxEmail);

  var htmlBody = textToHtml(text);

  const mailOptions = {
    from: '"' + mailbox.name + '" <' + mailbox.email + '>',
    to,
    subject,
    text,
    html: htmlBody,
    messageId: newMessageId,
    inReplyTo: inReplyTo || undefined,
    references: references || undefined
  };

  if (attachments && attachments.length > 0) {
    mailOptions.attachments = attachments.map(function(a) {
      return { filename: a.originalname, content: a.buffer, contentType: a.mimetype };
    });
  }

  const info = await transporter.sendMail(mailOptions);
  transporter.close();

  return {
    messageId: newMessageId,
    rawMessageId: info.messageId || newMessageId,
    success: true
  };
}

module.exports = { sendEmail };
