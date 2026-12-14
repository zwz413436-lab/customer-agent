const { simpleParser } = require('mailparser');
const dayjs = require('dayjs');
const utc = require('dayjs/plugin/utc');
const timezone = require('dayjs/plugin/timezone');

dayjs.extend(utc);
dayjs.extend(timezone);

const { extractOrderIds: extractNormalizedOrderIds } = require('./order-id');

function extractOrderIds(text) {
  if (!text) return '';
  return extractNormalizedOrderIds(text).join(',');
}

function normalizeAddress(addr) {
  if (!addr) return { name: '', address: '' };
  // mailparser v3 返回 AddressObject，value 是数组
  const list = Array.isArray(addr) ? addr : (addr.value || []);
  if (list.length === 0) return { name: '', address: '' };
  const first = list[0];
  return { name: first.name || '', address: first.address || '' };
}

async function parseEmail(source) {
  const parsed = await simpleParser(source);

  const from = normalizeAddress(parsed.from);
  const to = normalizeAddress(parsed.to);

  // 北京时间
  const dateBeijing = parsed.date
    ? dayjs(parsed.date).tz('Asia/Shanghai').format('YYYY-MM-DDTHH:mm:ss+08:00')
    : dayjs().tz('Asia/Shanghai').format('YYYY-MM-DDTHH:mm:ss+08:00');

  // body_text: 优先 text/plain，为空时从 HTML 提取
  var bodyText = parsed.text || '';
  if (!bodyText && parsed.html) {
    bodyText = parsed.html
      .replace(/<style[^>]*>[\s\S]*?<\/style>/gi, '')
      .replace(/<script[^>]*>[\s\S]*?<\/script>/gi, '')
      .replace(/<br\s*\/?>/gi, '\n')
      .replace(/<\/p>/gi, '\n')
      .replace(/<\/div>/gi, '\n')
      .replace(/<[^>]*>/g, '')
      .replace(/&nbsp;/g, ' ')
      .replace(/&amp;/g, '&')
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&quot;/g, '"')
      .replace(/&#(\d+);/g, function(m, d) { return String.fromCharCode(d); })
      .replace(/\n\s*\n/g, '\n')
      .trim();
  }

  // 订单号：从主题 + 正文提取
  const orderIds = extractOrderIds((parsed.subject || '') + ' ' + bodyText);

  // 附件
  const attachments = (parsed.attachments || []).map(att => ({
    filename: att.filename || 'unnamed',
    mime_type: att.contentType || 'application/octet-stream',
    size: att.size || 0,
    content_id: att.contentId || '',
    is_inline: att.contentDisposition === 'inline' || !!att.related,
    content: att.content  // Buffer
  }));

  return {
    messageId: parsed.messageId || '',
    inReplyTo: parsed.inReplyTo || '',
    references: Array.isArray(parsed.references) ? parsed.references.join(' ') : (parsed.references || ''),
    fromAddress: from.address,
    fromName: from.name,
    toAddress: to.address,
    toName: to.name,
    subject: parsed.subject || '',
    bodyText,
    dateBeijing,
    orderIds,
    hasAttachments: attachments.length > 0,
    attachments
  };
}

module.exports = { parseEmail, extractOrderIds };
