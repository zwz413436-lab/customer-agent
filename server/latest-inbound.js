const fs = require('node:fs');
const path = require('node:path');

const query = fs.readFileSync(path.join(__dirname, 'sql', 'latest_inbound_email.sql'), 'utf8');
const timelineQuery = fs.readFileSync(path.join(__dirname, 'sql', 'conversation_emails.sql'), 'utf8');

function conversationEmails(db, conversationId) {
  // Legacy Shopify dates are Beijing time; ISO dates may carry another zone.
  return db.prepare(timelineQuery).all(conversationId).map(({sort_rowid, stamp, month_day, clock_time, ...email}) => email);
}

function latestInbound(db, conversationId) {
  return db.prepare(query).get(conversationId);
}

module.exports = { latestInbound, conversationEmails };
