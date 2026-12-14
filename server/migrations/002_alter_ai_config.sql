-- 002_alter_ai_config.sql
-- ai_config 加 7 字段 (实查 F-5: 已有 12 字段, 加 4 prompt + feishu_webhook_url + agent_confidence_threshold + agent_enabled)
-- 注意: 已有的 system_prompt 保留不替换 (KD-1 决策)

ALTER TABLE ai_config ADD COLUMN intent_prompt TEXT DEFAULT '';
ALTER TABLE ai_config ADD COLUMN refund_prompt TEXT DEFAULT '';
ALTER TABLE ai_config ADD COLUMN return_prompt TEXT DEFAULT '';
ALTER TABLE ai_config ADD COLUMN reply_prompt TEXT DEFAULT '';
ALTER TABLE ai_config ADD COLUMN feishu_webhook_url TEXT DEFAULT '';
ALTER TABLE ai_config ADD COLUMN agent_confidence_threshold REAL DEFAULT 0.5;
ALTER TABLE ai_config ADD COLUMN agent_enabled INTEGER DEFAULT 1;
