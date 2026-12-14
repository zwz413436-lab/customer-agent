-- migrations/0003_query_log_relevant.sql
-- v0.7 阶段 3: rag_query_logs 加 is_relevant 字段 (拒答机制)
-- 同步更新: agent/rag/pg_store.py log_query() + agent/rag/retriever.py maybe_rag_context()
-- 使用方式: docker exec -i rag-postgres psql -U rag -d rag < migrations/0003_query_log_relevant.sql

ALTER TABLE rag_query_logs ADD COLUMN IF NOT EXISTS is_relevant BOOLEAN DEFAULT TRUE;

-- 部分索引: 只索引拒答的 (用于快速统计拒答率)
CREATE INDEX IF NOT EXISTS idx_rag_query_logs_not_relevant
  ON rag_query_logs(is_relevant) WHERE is_relevant = FALSE;
