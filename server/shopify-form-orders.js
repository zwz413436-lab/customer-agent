const {extractOrderIds, normalizeOrderText} = require('./order-id');

function comparableNumber(value) {
  return normalizeOrderText(value).trim().replace(/^#\s*/, '').replace(/[\s.-]+/g, '').toUpperCase();
}

function directFormOrders(displayNumber, orderNumber, customerMessage) {
  const display = normalizeOrderText(displayNumber).trim().replace(/^#\s*/, '');
  const excluded = comparableNumber(display);
  let sources = [orderNumber, customerMessage].map(normalizeOrderText);
  // A short numeric display label may also be a legitimate segment of an Amazon order.
  if (display && !/^\d{1,16}$/.test(excluded)) {
    const parts = display.split(/[\s.-]+/).map(part => part.replace(/[.*+?^$()|[\]\\]/g, '\\$&'));
    const pattern = new RegExp('(?<![a-z0-9])' + parts.join('[\\s.-]+') + '(?![a-z0-9])', 'gi');
    sources = sources.map(text => text.replace(pattern, ' '));
  }
  return [...new Set(sources.flatMap(extractOrderIds))].filter(id => comparableNumber(id) !== excluded).join(',');
}

module.exports = {directFormOrders, comparableNumber};
