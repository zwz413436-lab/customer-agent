# agent/rag/bm25.py
# v0.7 阶段 3: PostgreSQL 全文检索 (BM25-like via ts_rank_cd)
# 不引入 ElasticSearch / OpenSearch, 复用现有 PG
# 配合 retriever.py 的 use_hybrid=True, RRF 融合 dense + sparse

from typing import List, Dict, Any, Optional
from .pg_store import get_conn, get_pg_store
from .product_ranker import extract_product_fields
from .retrieval_scope import empty_scope, sql_scope
from .telemetry import record_rag_stage_error


def exact_product_identifier_search(query: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """Recall XLSX rows by exact SKU/ASIN before semantic reranking.

    Product identifiers are high-precision keys.  A global semantic Top-K over
    a mail-heavy corpus must not be allowed to drop the authoritative catalog
    row before the field-aware ranker can inspect it.
    """
    fields = extract_product_fields(query)
    identifiers = sorted(fields.get('sku', set()).union(fields.get('asin', set())))
    if not identifiers:
        return []
    patterns = [f'%{identifier.upper()}%' for identifier in identifiers]
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT milvus_id,
                       CASE WHEN upper(COALESCE(metadata->>'row_label', '')) = ANY(%s)
                            THEN 2.0 ELSE 1.0 END AS score
                FROM rag_chunks
                WHERE is_active = TRUE
                  AND source = 'xlsx'
                  AND (
                    upper(COALESCE(metadata->>'row_label', '')) = ANY(%s)
                    OR upper(text) LIKE ANY(%s)
                  )
                ORDER BY score DESC, milvus_id
                LIMIT %s
            """, (identifiers, identifiers, patterns, top_k))
            return [
                {'milvus_id': int(row[0]), 'score': float(row[1]),
                 'match_mode': 'exact_product_identifier'}
                for row in cur.fetchall()
            ]
    except Exception as exc:
        record_rag_stage_error(exc)
        import sys
        print(f'[exact_product_identifier_search] failed: {exc}', file=sys.stderr)
        return []


def bm25_search(query: str, top_k: int = 20, filter_source: Optional[str] = None) -> List[Dict[str, Any]]:
    """PostgreSQL tsvector 全文检索, 返回 [{milvus_id, score}, ...]

    Args:
        query: 用户 query 字符串
        top_k: 召回数量
        filter_source: 'faq' / 'email' / None (不过滤)

    Returns:
        [{milvus_id: int, score: float}, ...] 按 score 降序

    性能: GIN 索引后, ~1349 rows 的 small corpus < 50ms

    v0.7 阶段 3 fix: plainto_tsquery 默认用 AND 太严 (长 query 8 个 token 同时命中几乎不可能),
    改用 OR 语义 (任一 token 命中就召回). 做法: 2 次 query, 第 1 次拿 PG 词干化后的 token 列表,
    第 2 次用 to_tsquery('english', 'warranti | replac | request | ...') 召回.
    实测 'Warranty replacement request for RGBW 24-pack landscape lights' OR 命中 150+ rows.
    """
    if not query or not query.strip():
        return []
    try:
        with get_conn() as conn:
            cur = conn.cursor()
            # 1. 拿词干化后的 token 列表 (AND 形式)
            cur.execute("SELECT plainto_tsquery('english', %s)::text", (query,))
            row = cur.fetchone()
            if not row or not row[0]:
                return []
            tsq_text = row[0]  # e.g. "'warranti' & 'replac' & 'request' & 'rgbw' & '24' & 'pack' & 'landscap' & 'light'"
            # 2. 把 & 替换成 |, 变成 OR
            or_tsq = tsq_text.replace(' & ', ' | ').replace('&', ' | ')
            # 3. 用 OR 召回
            if filter_source:
                cur.execute("""
                    SELECT milvus_id, ts_rank_cd(tsv, to_tsquery('english', %s)) AS score
                    FROM rag_chunks
                    WHERE tsv @@ to_tsquery('english', %s)
                      AND source = %s
                    ORDER BY score DESC
                    LIMIT %s
                """, (or_tsq, or_tsq, filter_source, top_k))
            else:
                cur.execute("""
                    SELECT milvus_id, ts_rank_cd(tsv, to_tsquery('english', %s)) AS score
                    FROM rag_chunks
                    WHERE tsv @@ to_tsquery('english', %s)
                    ORDER BY score DESC
                    LIMIT %s
                """, (or_tsq, or_tsq, top_k))
            return [{'milvus_id': int(r[0]), 'score': float(r[1])} for r in cur.fetchall()]
    except Exception as e:
        import sys
        print(f'[bm25_search] failed: {e}', file=sys.stderr)
        return []


def rrf_fusion(ranked_lists: List[List[Dict[str, Any]]], k: int = 60) -> List[Dict[str, Any]]:
    """Reciprocal Rank Fusion: 多路召回分数融合
    score(d) = sum(1 / (k + rank_i(d))) for each list i

    Args:
        ranked_lists: 每路召回的 list, 元素至少含 milvus_id (其他字段会被合并保留)
        k: RRF 常数, 越大越平滑 (默认 60, ElasticSearch/Vespa 也用这个)

    Returns:
        按 rrf_score 降序的 list, 每个 item 含 'rrf_score' 字段
    """
    if not ranked_lists:
        return []
    scores: Dict[int, float] = {}
    by_mid: Dict[int, Dict[str, Any]] = {}
    for lst in ranked_lists:
        for rank, item in enumerate(lst, 1):
            mid = item.get('milvus_id')
            if mid is None:
                continue
            mid = int(mid)
            scores[mid] = scores.get(mid, 0.0) + 1.0 / (k + rank)
            # 保留第一个出现 list 的完整 item (dense 优先, 因为有 doc_id / text / score 字段)
            if mid not in by_mid:
                by_mid[mid] = item
            # 累加各路分数
            by_mid[mid].setdefault('fusion_scores', []).append({'rank': rank, 'score': item.get('score', 0)})
    sorted_mids = sorted(scores, key=scores.get, reverse=True)
    return [
        {**by_mid[mid], 'rrf_score': scores[mid]}
        for mid in sorted_mids
    ]


# Refined BM25 implementation. Kept below the legacy implementation so old
# imports remain compatible while all callers use the safer behavior below.
def _bm25_search_refined(query: str, top_k: int = 20,
                         filter_source: Optional[str] = None,
                         filter_sources: Optional[List[str]] = None, *, allowed_doc_ids=None,
                         allowed_milvus_ids=None, required_email_sku=None, knowledge_pool=None) -> List[Dict[str, Any]]:
    if empty_scope(allowed_doc_ids, allowed_milvus_ids):
        return []
    if not query or not query.strip():
        return []
    if filter_source and filter_sources:
        raise ValueError('filter_source and filter_sources are mutually exclusive')
    if required_email_sku and filter_source != 'email':
        raise ValueError('required_email_sku requires the email source')
    try:
        # Also applies the generated-column migration to existing databases.
        get_pg_store()
        with get_conn() as conn:
            cur = conn.cursor()

            # First use strict AND matching. This prevents common words such
            # as "transformer" or "working" from independently matching rows.
            sql = """
                SELECT milvus_id,
                       ts_rank_cd(bm25_tsv, plainto_tsquery('english', %s)) AS score
                FROM rag_chunks
                WHERE bm25_tsv @@ plainto_tsquery('english', %s)
            """
            args: List[Any] = [query, query]
            if filter_source:
                sql += " AND source = %s"
                args.append(filter_source)
            elif filter_sources:
                sql += " AND source = ANY(%s)"
                args.append(list(filter_sources))
            if required_email_sku:
                sql += " AND bm25_tsv @@ plainto_tsquery('english', %s)"
                args.append(required_email_sku)
            sql += sql_scope(args, allowed_doc_ids, allowed_milvus_ids, knowledge_pool)
            sql += " ORDER BY score DESC LIMIT %s"
            args.append(top_k)
            cur.execute(sql, args)
            rows = cur.fetchall()
            mode = 'AND'

            # Only fall back to OR if strict matching has no results.
            if not rows:
                cur.execute("SELECT plainto_tsquery('english', %s)::text", (query,))
                row = cur.fetchone()
                if not row or not row[0]:
                    return []
                or_tsq = row[0].replace(' & ', ' | ').replace('&', ' | ')
                sql = """
                    SELECT milvus_id,
                           ts_rank_cd(bm25_tsv, to_tsquery('english', %s)) AS score
                    FROM rag_chunks
                    WHERE bm25_tsv @@ to_tsquery('english', %s)
                """
                args = [or_tsq, or_tsq]
                if filter_source:
                    sql += " AND source = %s"
                    args.append(filter_source)
                elif filter_sources:
                    sql += " AND source = ANY(%s)"
                    args.append(list(filter_sources))
                if required_email_sku:
                    sql += " AND bm25_tsv @@ plainto_tsquery('english', %s)"
                    args.append(required_email_sku)
                sql += sql_scope(args, allowed_doc_ids, allowed_milvus_ids, knowledge_pool)
                sql += " ORDER BY score DESC LIMIT %s"
                args.append(top_k)
                cur.execute(sql, args)
                rows = cur.fetchall()
                mode = 'OR-fallback'

            return [
                {'milvus_id': int(r[0]), 'score': float(r[1]), 'match_mode': mode}
                for r in rows
            ]
    except Exception as e:
        record_rag_stage_error(e)
        import sys
        print(f'[bm25_search] failed: {e}', file=sys.stderr)
        return []


# Keep the public API unchanged for retriever.py and existing scripts.
bm25_search = _bm25_search_refined
