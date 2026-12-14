const fs = require('node:fs');
const path = require('node:path');
const sseServer = require('./sse-server');

const schema = fs.readFileSync(path.join(__dirname, 'sql', 'agent_mail_runs.sql'), 'utf8');

async function enqueueMailRun(db, message, { fetchAgent = fetch, env = process.env } = {}) {
  db.exec(schema);
  const inserted = db.prepare(`INSERT INTO agent_mail_runs
    (message_id, conversation_id, attempt, status, stage, updated_at)
    VALUES (?, ?, 0, 'queued', 'dispatch', unixepoch())
    ON CONFLICT(message_id) DO NOTHING`).run(message.message_id, message.conversation_id);
  if (!inserted.changes) return false;

  function recordDispatch(status, error) {
    db.prepare(`UPDATE agent_mail_runs SET status=?, error_code=?, updated_at=unixepoch()
      WHERE message_id=? AND status='queued'`).run(status, error, message.message_id);
  }

  try {
    const url = (env.AGENT_URL || 'http://127.0.0.1:8000') + '/run';
    const response = await fetchAgent(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: message.conversation_id, message_id: message.message_id }),
      signal: AbortSignal.timeout(180000)
    });
    if (!response.ok) throw new Error('agent_unavailable');
    const result = await response.json();
    if (result.error === 'inbound_changed') recordDispatch('skipped', 'inbound_changed');
    else if (!result.ok) recordDispatch('failed', 'agent_dispatch_failed');
    else if (result.service_stage === 'marketing_closed') {
      sseServer.broadcast('conversation_updated', { conversation_id: message.conversation_id });
    }
  } catch {
    recordDispatch('failed', 'agent_unavailable');
  }
  return true;
}

module.exports = { enqueueMailRun };
