# agent/rag/pg_store.py
# PostgreSQL metadata 客户端 (psycopg2/psycopg3)
# 存: chunk_id (Milvus 主键) + text + source + doc_id + chunk_idx + metadata + created_at
# 提供: 按 id 批量查, 写, 按 doc_id 查全部
# Milvus 主库 + PostgreSQL 副库, 业务关联 (feedback / hit_count) 在这边

import os
import json
from collections import defaultdict
from typing import List, Dict, Any, Optional
from contextlib import contextmanager
from ..app.config import get_settings


# ============ Schema ============
# 单表 rag_chunks, 跟 Milvus 一一对应 (用 milvus_id 当主键)
# v0.6: 加 3 列顶层字段 (is_active / quality_flag / problem_category_code)
#       与 Milvus metadata JSON 双写; JSON 字段用于 ANN filter, 顶层列用于 SQL 查询/JOIN
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS rag_chunks (
    milvus_id    BIGINT PRIMARY KEY,
    doc_id       VARCHAR(128) NOT NULL,
    chunk_idx    INTEGER NOT NULL,
    source       VARCHAR(64) NOT NULL,
    text         TEXT NOT NULL,
    metadata     JSONB,
    created_at   VARCHAR(32),
    hit_count    INTEGER DEFAULT 0,
    feedback     VARCHAR(16),  -- 'good' / 'bad' / NULL
    is_active    BOOLEAN DEFAULT TRUE,        -- v0.6 新增
    quality_flag VARCHAR(16) DEFAULT 'ok',    -- v0.6 新增
    problem_category_code VARCHAR(64)         -- v0.6 新增
);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_doc_id ON rag_chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_source ON rag_chunks(source);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_feedback ON rag_chunks(feedback) WHERE feedback IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rag_chunks_active ON rag_chunks(is_active) WHERE is_active = TRUE;
CREATE INDEX IF NOT EXISTS idx_rag_chunks_category ON rag_chunks(problem_category_code) WHERE problem_category_code IS NOT NULL;

ALTER TABLE rag_chunks
    ADD COLUMN IF NOT EXISTS bm25_tsv tsvector GENERATED ALWAYS AS (
        to_tsvector('english'::regconfig, split_part(text, '本轮客服处理：', 1))
    ) STORED;
CREATE INDEX IF NOT EXISTS idx_rag_chunks_bm25_tsv ON rag_chunks USING GIN (bm25_tsv);
"""


def _conn_str() -> str:
    s = get_settings()
    return f"host={s.postgres_host} port={s.postgres_port} dbname={s.postgres_db} user={s.postgres_user} password={s.postgres_password}"


@contextmanager
def get_conn():
    """psycopg3 优先, psycopg2 兜底. 用 connection pool 之前先简单点"""
    try:
        import psycopg
        conn = psycopg.connect(_conn_str(), autocommit=True)
        try:
            yield conn
        finally:
            conn.close()
    except ImportError:
        import psycopg2
        conn = psycopg2.connect(_conn_str())
        conn.autocommit = True
        try:
            yield conn
        finally:
            conn.close()


def init_schema():
    """建表 + 索引"""
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute(SCHEMA_SQL)


class PgStore:
    """PostgreSQL metadata 客户端"""

    def __init__(self, connection_factory=None):
        self.connection_factory = connection_factory
        with self.connection() as conn:
            conn.cursor().execute(SCHEMA_SQL)

    def connection(self):
        return (getattr(self, 'connection_factory', None) or get_conn)()

    def upsert(self, rows: List[Dict[str, Any]]):
        """rows: [{milvus_id, doc_id, chunk_idx, source, text, metadata, created_at,
                  is_active?, quality_flag?, problem_category_code?}]"""
        if not rows:
            return
        with self.connection() as conn:
            cur = conn.cursor()
            for r in rows:
                cur.execute(
                    """
                    INSERT INTO rag_chunks
                      (milvus_id, doc_id, chunk_idx, source, text, metadata, created_at,
                       is_active, quality_flag, problem_category_code)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (milvus_id) DO UPDATE SET
                      doc_id = EXCLUDED.doc_id,
                      chunk_idx = EXCLUDED.chunk_idx,
                      source = EXCLUDED.source,
                      text = EXCLUDED.text,
                      metadata = EXCLUDED.metadata,
                      created_at = EXCLUDED.created_at,
                      is_active = EXCLUDED.is_active,
                      quality_flag = EXCLUDED.quality_flag,
                      problem_category_code = EXCLUDED.problem_category_code
                    """,
                    (
                        r['milvus_id'],
                        r['doc_id'][:128],
                        r['chunk_idx'],
                        r['source'][:64],
                        r['text'],
                        json.dumps(r.get('metadata', {}), ensure_ascii=False),
                        r.get('created_at', ''),
                        r.get('is_active', True),
                        r.get('quality_flag', 'ok'),
                        r.get('problem_category_code') or None,
                    )
                )

    def get_by_ids(self, milvus_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        """批量查 → {milvus_id: row_dict}"""
        if not milvus_ids:
            return {}
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT milvus_id, doc_id, chunk_idx, source, text, metadata, hit_count, feedback,
                       is_active, quality_flag, problem_category_code
                FROM rag_chunks WHERE milvus_id = ANY(%s)
                """,
                (milvus_ids,)
            )
            out = {}
            for row in cur.fetchall():
                out[row[0]] = {
                    'milvus_id': row[0],
                    'doc_id': row[1],
                    'chunk_idx': row[2],
                    'source': row[3],
                    'text': row[4],
                    'metadata': row[5] if isinstance(row[5], dict) else (json.loads(row[5]) if row[5] else {}),
                    'hit_count': row[6],
                    'feedback': row[7],
                    'is_active': row[8],
                    'quality_flag': row[9],
                    'problem_category_code': row[10],
                }
            return out

    def get_by_doc(self, doc_id: str) -> List[Dict[str, Any]]:
        """查一个 doc 下的所有 chunks"""
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT milvus_id, chunk_idx, source, text FROM rag_chunks WHERE doc_id = %s ORDER BY chunk_idx",
                (doc_id,)
            )
            return [
                {'milvus_id': r[0], 'chunk_idx': r[1], 'source': r[2], 'text': r[3]}
                for r in cur.fetchall()
            ]

    def delete_source(self, source: str) -> int:
        """Delete metadata rows for one source after its Milvus rows are removed."""
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM rag_chunks WHERE source = %s", (source,))
            return cur.rowcount or 0

    def increment_hit(self, milvus_ids: List[int]):
        """召回命中 +1"""
        if not milvus_ids:
            return
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE rag_chunks SET hit_count = hit_count + 1 WHERE milvus_id = ANY(%s)",
                (milvus_ids,)
            )

    def set_feedback(self, milvus_id: int, feedback: str):
        """feedback: 'good' / 'bad' / '' (清空)"""
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE rag_chunks SET feedback = %s WHERE milvus_id = %s",
                (feedback or None, milvus_id)
            )

    def count(self) -> int:
        with self.connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM rag_chunks")
            return cur.fetchone()[0]

    def find_existing_ids(self, keys: List[tuple]) -> set:
        """v0.9 阶段 4.5: 按 (doc_id, chunk_idx) 查已存在的 milvus_id

        用于 ingest 幂等: 重复 ingest 同一批数据时, 跳过已存在的 chunk,
        避免 Milvus auto_id 每次给新 id 导致重复向量.

        keys: [(doc_id, chunk_idx), ...]
        返回: {milvus_id, ...} (对应已存在的 rows)
        """
        if not keys:
            return set()
        try:
            with self.connection() as conn:
                cur = conn.cursor()
                doc_ids = list({k[0] for k in keys})
                idx_map = defaultdict(set)
                for d, ci in keys:
                    idx_map[d].add(int(ci))
                out = set()
                for d in doc_ids:
                    ci_list = sorted(idx_map[d])
                    cur.execute("""
                        SELECT milvus_id, chunk_idx FROM rag_chunks
                        WHERE doc_id = %s AND chunk_idx = ANY(%s)
                    """, (d, ci_list))
                    for milvus_id, ci in cur.fetchall():
                        out.add((d, int(ci)))
                return out
        except Exception as e:
            import sys
            print(f'[pg_store.find_existing_ids] failed: {e}', file=sys.stderr)
            return set()

    def get_chunking_strategies(self, doc_ids: List[str]) -> Dict[str, set[str]]:
        """Return stored chunking strategies for documents without changing data."""
        if not doc_ids:
            return {}
        try:
            with self.connection() as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT doc_id, COALESCE(metadata->>'strategy', 'legacy')
                    FROM rag_chunks
                    WHERE doc_id = ANY(%s)
                    GROUP BY doc_id, COALESCE(metadata->>'strategy', 'legacy')
                """, (list(dict.fromkeys(doc_ids)),))
                out: Dict[str, set[str]] = defaultdict(set)
                for doc_id, strategy in cur.fetchall():
                    out[str(doc_id)].add(str(strategy))
                return dict(out)
        except Exception as e:
            import sys
            print(f'[pg_store.get_chunking_strategies] failed: {e}', file=sys.stderr)
            raise

    def get_parents_by_child_ids(self, parent_chunk_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """按稳定的 metadata.chunk_id 找父块。

        新父块直接存 ``chunk_id``。旧版 Excel 父块没有该字段，因此对尚未
        重建的历史数据保留 ``file::sheet::row::hash`` 解析兜底。

        Returns: {parent_chunk_id: {milvus_id, text, doc_id, metadata, ...}}
        """
        if not parent_chunk_ids:
            return {}
        try:
            with self.connection() as conn:
                cur = conn.cursor()
                out = {}
                unique_ids = list(dict.fromkeys(parent_chunk_ids))
                cur.execute("""
                    SELECT milvus_id, doc_id, text, metadata, chunk_idx, source,
                           metadata->>'chunk_id'
                    FROM rag_chunks
                    WHERE metadata->>'chunk_type' = 'parent'
                      AND metadata->>'chunk_id' = ANY(%s)
                """, (unique_ids,))
                for row in cur.fetchall():
                    pid = row[6]
                    out[pid] = {
                        'milvus_id': int(row[0]),
                        'doc_id': row[1],
                        'text': row[2],
                        'metadata': row[3] if isinstance(row[3], dict) else (json.loads(row[3]) if row[3] else {}),
                        'chunk_idx': row[4],
                        'source': row[5],
                    }

                for pid in unique_ids:
                    if pid in out:
                        continue
                    # parent_chunk_id 格式: {doc_id}::{sheet}::row{N}::{hash}
                    parts = pid.split('::')
                    if len(parts) < 3:
                        continue
                    doc_id = parts[0]
                    sheet = parts[1]
                    row_part = parts[2]  # rowN
                    if not row_part.startswith('row'):
                        continue
                    row_num = row_part[3:]
                    cur.execute("""
                        SELECT milvus_id, doc_id, text, metadata, chunk_idx, source
                        FROM rag_chunks
                        WHERE doc_id = %s
                          AND metadata->>'sheet' = %s
                          AND (metadata->>'row')::int = %s
                          AND metadata->>'chunk_type' = 'parent'
                        LIMIT 1
                    """, (doc_id, sheet, int(row_num)))
                    row = cur.fetchone()
                    if row:
                        out[pid] = {
                            'milvus_id': int(row[0]),
                            'doc_id': row[1],
                            'text': row[2],
                            'metadata': row[3] if isinstance(row[3], dict) else (json.loads(row[3]) if row[3] else {}),
                            'chunk_idx': row[4],
                            'source': row[5],
                        }
                return out
        except Exception as e:
            import sys
            print(f'[pg_store.get_parents_by_child_ids] failed: {e}', file=sys.stderr)
            return {}

    def log_query(self, conversation_id: str = None, problem_category_code: str = None,
                  query_text: str = '', top_k: int = 0, retrieved_chunks: List[Dict] = None,
                  agent_used: bool = False, latency_ms: int = 0, error: str = None,
                  is_relevant: bool = True) -> int:
        """记录一次 retrieve 调用到 rag_query_logs. 失败不抛 (最多 console.log)
        返回新插入的 id, 失败返 0.

        v0.7 阶段 3: is_relevant=False 表示"拒答" (top-1 score < 阈值, 没召回相关 chunk)
        """
        try:
            import json
            chunks_json = json.dumps(retrieved_chunks or [], ensure_ascii=False)
            with self.connection() as conn:
                cur = conn.cursor()
                cur.execute("""
                    INSERT INTO rag_query_logs
                      (conversation_id, problem_category_code, query_text, top_k,
                       retrieved_chunks, agent_used, latency_ms, error, is_relevant)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                """, (conversation_id, problem_category_code, query_text, top_k,
                      chunks_json, agent_used, latency_ms, error, is_relevant))
                return cur.fetchone()[0] or 0
        except Exception as e:
            import sys
            print(f'[pg_store.log_query] failed: {e}', file=sys.stderr)
            return 0


_store: Optional[PgStore] = None


def get_pg_store() -> PgStore:
    global _store
    if _store is None:
        _store = PgStore()
    return _store
