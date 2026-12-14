function isAgentAutoTriggerEnabled(env = process.env) {
  const value = String(env.AGENT_AUTO_TRIGGER_ENABLED ?? 'true').trim().toLowerCase();
  return !['0', 'false', 'no', 'off'].includes(value);
}

module.exports = { isAgentAutoTriggerEnabled };
