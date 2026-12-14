const nonCustomerNames = new Set([
  '阿里邮箱', '腾讯邮箱', 'urtom', 'shopify留言', '未知', '未提供', 'unknown', 'n/a', '-', '--',
]);

function normalizeCustomerIdentity(value) {
  return String(value || '').trim().normalize('NFKC').toLowerCase();
}

function customerDisplayName(value, mailboxes, source = '') {
  const name = String(value || '').trim();
  const normalized = normalizeCustomerIdentity(name);
  if (!normalized || /[@<>]/.test(normalized) || nonCustomerNames.has(normalized)) return '';
  if (mailboxes.some(mailbox => normalizeCustomerIdentity(mailbox.name) === normalized)) return '';
  if (String(source || '').split(',').some(channel => normalizeCustomerIdentity(channel) === normalized)) return '';
  return name;
}

function isSingleMailbox(value) {
  const address = /^[^\s@<>,;:"()\\\x00-\x1f\x7f]+@[^\s@<>,;:"()\\\x00-\x1f\x7f]+\.[^\s@<>,;:"()\\\x00-\x1f\x7f]+$/u;
  return typeof value === 'string' && address.test(value) && address.test(value.normalize('NFKC')) && !/[\r\n]/.test(value);
}

module.exports = { customerDisplayName, normalizeCustomerIdentity, isSingleMailbox };
