-- migrations/0002_rag_enhance.sql
-- v0.6: pg_store 加 3 列顶层字段 (is_active / quality_flag / problem_category_code) + 新表 rag_query_logs
-- Milvus 不动 (扩展字段放 metadata JSON)
-- 同步更新: agent/rag/pg_store.py SCHEMA_SQL
-- 使用方式: docker exec -i rag-postgres psql -U rag -d rag < migrations/0002_rag_enhance.sql

-- ============ rag_chunks 加列 (idempotent) ============
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE;
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS quality_flag VARCHAR(16) DEFAULT 'ok';
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS problem_category_code VARCHAR(64);

-- ============ 索引 (部分索引, 只索引常用路径) ============
CREATE INDEX IF NOT EXISTS idx_rag_chunks_active ON rag_chunks(is_active) WHERE is_active = TRUE;
CREATE INDEX IF NOT EXISTS idx_rag_chunks_category ON rag_chunks(problem_category_code) WHERE problem_category_code IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rag_chunks_quality ON rag_chunks(quality_flag) WHERE quality_flag <> 'ok';

-- ============ rag_query_logs 新表 ============
-- 记录每次 retrieve 的输入/输出/延迟, 用于评测
CREATE TABLE IF NOT EXISTS rag_query_logs (
    id BIGSERIAL PRIMARY KEY,
    conversation_id VARCHAR(64),
    store_id VARCHAR(32),
    problem_category_code VARCHAR(64),
    query_text TEXT,
    top_k INT,
    retrieved_chunks JSONB,                  -- [{chunk_id, score, source, doc_id}, ...]
    agent_used BOOLEAN,                      -- reply_drafter 是否真用了 rag_context
    latency_ms INT,
    error TEXT,
    created_at TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_rag_query_logs_conversation ON rag_query_logs(conversation_id);
CREATE INDEX IF NOT EXISTS idx_rag_query_logs_created ON rag_query_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_rag_query_logs_category ON rag_query_logs(problem_category_code) WHERE problem_category_code IS NOT NULL;
