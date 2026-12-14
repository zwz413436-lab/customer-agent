-- migrations/0004_hybrid_search.sql
-- v0.7 阶段 3: rag_chunks 加 tsvector 列 + GIN 索引 (混合检索 BM25 用)
-- 同步更新: agent/rag/bm25.py (新文件) + agent/rag/retriever.py (use_hybrid 参数)
-- 使用方式: docker exec -i rag-postgres psql -U rag -d rag < migrations/0004_hybrid_search.sql

-- tsvector 列: GENERATED 自动从 text 计算 (写入时不需要额外写)
-- 注意: 'english' 配置对英文 chunk 友好; 中文 chunk 整段当 token (BM25 中文支持有限, 阶段 3 接受)
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS tsv tsvector
  GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;

-- GIN 索引加速全文检索
CREATE INDEX IF NOT EXISTS idx_rag_chunks_tsv ON rag_chunks USING GIN(tsv);
