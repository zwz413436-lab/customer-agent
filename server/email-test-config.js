const fs = require('fs');

const ALLOWED_KEYS = new Set([
  'EMAIL_TEST_MODE',
  'EMAIL_TEST_RECIPIENT',
  'EMAIL_TEST_SUBJECT_PREFIX',
  'EMAIL_TEST_ALLOW_ATTACHMENTS',
  'AGENT_AUTO_TRIGGER_ENABLED'
  ,'FOLLOW_UP_AUTOMATION_ENABLED'
]);

function envFlag(value) {
  return ['1', 'true', 'yes', 'on'].includes(String(value || '').trim().toLowerCase());
}

function unquote(value) {
  const text = String(value || '').trim();
  if (text.length >= 2 && ((text.startsWith('"') && text.endsWith('"')) || (text.startsWith("'") && text.endsWith("'")))) {
    return text.slice(1, -1);
  }
  return text;
}

function loadEmailTestEnv(filePath, env = process.env) {
  if (!filePath || !fs.existsSync(filePath)) return env;
  const lines = fs.readFileSync(filePath, 'utf8').split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const index = line.indexOf('=');
    if (index <= 0) continue;
    const key = line.slice(0, index).trim();
    if (!ALLOWED_KEYS.has(key) || env[key] !== undefined) continue;
    env[key] = unquote(line.slice(index + 1));
  }
  return env;
}

function maskEmail(value) {
  const [local, domain] = String(value || '').split('@');
  if (!local || !domain) return '';
  const visible = local.slice(0, Math.min(2, local.length));
  return `${visible}***@${domain}`;
}

function getEmailTestConfig(env = process.env) {
  const recipient = String(env.EMAIL_TEST_RECIPIENT || '').trim();
  const recipientValid = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(recipient);
  const requested = envFlag(env.EMAIL_TEST_MODE);
  return {
    enabled: requested && recipientValid,
    requested,
    recipient,
    recipientMasked: recipientValid ? maskEmail(recipient) : '',
    subjectPrefix: String(env.EMAIL_TEST_SUBJECT_PREFIX || '[RAG E2E TEST]').trim(),
    error: requested && !recipientValid ? 'EMAIL_TEST_RECIPIENT 无效' : ''
  };
}

module.exports = { envFlag, loadEmailTestEnv, maskEmail, getEmailTestConfig };
