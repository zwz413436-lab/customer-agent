const fs = require('fs');
const path = require('path');
const { initDatabase, getDB } = require('./database');
const dbq = require('./db-queries');

function migrateFromConfig() {
  const configPath = path.resolve(__dirname, '..', 'config.json');
  if (!fs.existsSync(configPath)) {
    console.log('[Seed] config.json 不存在，跳过邮箱迁移');
    return;
  }

  const config = JSON.parse(fs.readFileSync(configPath, 'utf-8'));
  const accounts = config.email_accounts || [];

  if (accounts.length === 0) {
    console.log('[Seed] config.json 中无邮箱账号');
    return;
  }

  let order = 10;
  for (const acc of accounts) {
    const existing = dbq.getMailboxByEmail(acc.email);
    if (existing) {
      console.log(`[Seed] 邮箱已存在，跳过: ${acc.email}`);
      continue;
    }

    dbq.createMailbox({
      sort_order: order,
      name: acc.label || acc.id || acc.email,
      email: acc.email,
      auth_code: acc.password,
      imap_host: acc.imap_host,
      imap_port: acc.imap_port || 993,
      smtp_host: acc.smtp_host,
      smtp_port: acc.smtp_port || 465,
      sent_folder: '',
      enabled: acc.enabled ? 1 : 0
    });
    console.log(`[Seed] 邮箱已导入: ${acc.email}`);
    order += 10;
  }

  // 导入 AI 配置
  const ai = config.ai;
  if (ai) {
    const existingAI = dbq.getAIConfig();
    if (!existingAI || !existingAI.api_key) {
      dbq.updateAIConfig({
        provider: ai.provider || 'openai',
        label: ai.label || 'GPT',
        api_key: ai.api_key || '',
        base_url: ai.base_url || 'https://api.openai.com/v1',
        model: ai.model || 'gpt-4.1-mini',
        temperature: ai.temperature ?? 0.7,
        max_tokens: ai.max_tokens || 2000,
        system_prompt: ai.system_prompt || '',
        auto_generate: ai.auto_generate ? 1 : 0
      });
      console.log('[Seed] AI 配置已导入');
    }
  }

  console.log('[Seed] 数据迁移完成');
}

// ======== 独立运行 ========
if (require.main === module) {
  const dbPath = path.resolve(__dirname, '..', 'data', 'after-service.db');
  initDatabase(dbPath);
  migrateFromConfig();
  console.log('[Seed] 完成');
}

module.exports = { migrateFromConfig };
