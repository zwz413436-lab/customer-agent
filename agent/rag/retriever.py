# agent/rag/retriever.py
# retrieve(query) → 双库: Milvus 召回 top_k=20, PG 拿 metadata, rerank top_k=5
# 注入: reply_drafter / FAQ 节点 prompt 加 [Retrieved Context] section
#
# v0.7 阶段 3: 加 use_hybrid 参数, dense + BM25 (sparse) RRF 融合

import json
import os
import re
from collections import Counter
from time import perf_counter
from typing import List, Dict, Any, Optional, Tuple
from ..app.config import get_settings
from .embeddings import get_embedder
from .reranker import get_reranker
from .vector_store import get_store
from .pg_store import get_pg_store
from .bm25 import bm25_search, exact_product_identifier_search, rrf_fusion
from .product_ranker import extract_product_fields, product_field_adjustment
from .retrieval_scope import empty_scope, milvus_scope
from .telemetry import rag_step, record_rag_stage_error


def _milvus_recall(
    query: str,
    candidate_k: int,
    milvus_filter: Optional[str],
    record_usage: bool = True,
    *, consistency_level=None,
) -> List[Dict[str, Any]]:
    """dense 召回: embed + Milvus search (未 rerank, 含 distance)"""
    embedder = get_embedder()
    store = get_store()
    settings = get_settings()
    with rag_step('embedding', {'embedding_model': getattr(settings, 'bge_model_name', None),
                  'device': str(getattr(embedder, 'device', getattr(settings, 'bge_device', 'unknown'))),
                  'batch_size': 1, 'configured_batch_size': 12, 'text_count': 1}, timing_field='inference_duration_ms') as metrics:
        vec = embedder.embed(query)[0]
        metrics['embedding_dimension'] = len(vec)
    hits = store.search(vec, top_k=candidate_k, filter=milvus_filter,
                        **({'consistency_level': consistency_level} if consistency_level else {}))
    if not hits:
        return []
    # 取 metadata
    milvus_ids = [int(h['id']) for h in hits]
    pg = get_pg_store()
    with rag_step('dense_metadata', {'candidate_count': len(milvus_ids)}) as metrics:
        pg_meta = pg.get_by_ids(milvus_ids)
        metrics['metadata_count'] = len(pg_meta)
    # Production records retrieval usage. Offline evaluation can disable this
    # write so benchmark runs do not change hit_count.
    if record_usage:
        try:
            with rag_step('hit_count_write', {'candidate_count': len(milvus_ids)}):
                pg.increment_hit(milvus_ids)
        except Exception:
            pass
    out = []
    for h in hits:
        mid = int(h['id'])
        meta = pg_meta.get(mid, {})
        out.append({
            'milvus_id': mid,
            'text': h['text'],
            'source': h.get('source', ''),
            'doc_id': h.get('doc_id', ''),
            'chunk_idx': h.get('chunk_idx', 0),
            'metadata': meta.get('metadata', {}),
            'hit_count': meta.get('hit_count', 0),
            'feedback': meta.get('feedback'),
            'distance': h.get('distance', 0),
        })
    return out


# v0.8 阶段 4: per-source RRF k 值
# 不同 source 特性不同, 用不同 k 让 BM25 排位权重适配
_RRF_K_PER_SOURCE = {
    'xlsx': 30,    # xlsx 短 cell, BM25 字面命中价值高
    'faq':  20,    # 短 Markdown, BM25 主导
    'pdf':  40,    # 政策文档, 折中
    'email': 60,   # 长 thread 拼接, dense + rerank 主导
}
_RRF_K_DEFAULT = 60


def _get_rrf_k(filter_source: Optional[str]) -> int:
    """按 source 选 RRF k: 小 k = BM25 排位更前, 大 k = dense 主导"""
    if filter_source and filter_source in _RRF_K_PER_SOURCE:
        return _RRF_K_PER_SOURCE[filter_source]
    return _RRF_K_DEFAULT


def retrieve(
    query: str,
    top_k: int = None,
    candidate_k: int = None,
    filter_source: Optional[str] = None,  # 'faq' / 'email' / None
    filter_sources: Optional[List[str]] = None,  # 可选权威来源池，如 ['faq', 'xlsx']
    problem_category_code: Optional[str] = None,  # v0.6 新增: 按 problem_category_code 过滤 (走 Milvus metadata JSON)
    relevance_threshold: Optional[float] = None,  # v0.7 阶段 3: top-1 score < 阈值 视为不召回
    return_relevance: bool = False,  # v0.7 阶段 3: True 时返 (chunks, is_relevant) 二元组
    use_hybrid: bool = False,  # v0.7 阶段 3: dense + BM25 RRF 融合
    expand_to_parents: bool = True,  # v0.9 阶段 4.5: 子块命中 → 用父块文本替换 (上下文完整)
    knowledge_types: Optional[List[str]] = None,  # 仅记录标签匹配，不过滤或改变排序
    record_usage: bool = True,  # 离线评测可关闭 hit_count 写入；生产默认行为不变
    *, allowed_doc_ids=None, allowed_milvus_ids=None, required_email_sku=None,
    knowledge_pool=None, required_sku=None,
) -> Any:
    """
    返回:
      - 默认: List[Dict] chunks (按 rerank score 降序)
      - return_relevance=True: (List[Dict], bool) 二元组, is_relevant = top-1.score >= relevance_threshold
    """
    if knowledge_pool in ('issues','general') and not get_settings().rag_enabled:
        return ([],False) if return_relevance else []
    if knowledge_pool == 'general':
        from .retrieval_scope import general_ids
        approved_ids=general_ids()
        allowed_milvus_ids=(approved_ids if allowed_milvus_ids is None else
            sorted(set(approved_ids).intersection(allowed_milvus_ids)))
    if knowledge_pool == 'issues':
        from .retrieval_scope import issue_ids_for_sku
        approved_ids = issue_ids_for_sku(required_sku)
        allowed_milvus_ids = (approved_ids if allowed_milvus_ids is None else
                             sorted(set(approved_ids).intersection(allowed_milvus_ids)))
    if empty_scope(allowed_doc_ids, allowed_milvus_ids):
        return ([], False) if return_relevance else []
    scoped = allowed_doc_ids is not None or allowed_milvus_ids is not None
    s = get_settings()
    top_k = top_k or s.rag_rerank_top_k
    candidate_k = candidate_k or s.milvus_top_k
    threshold = relevance_threshold if relevance_threshold is not None else 0.5  # v0.7 阶段 3 默认 0.5

    if not s.rag_enabled:
        return ([], False) if return_relevance else []
    if not query or not query.strip():
        return ([], False) if return_relevance else []
    if filter_source and filter_sources:
        raise ValueError('filter_source and filter_sources are mutually exclusive')
    if required_email_sku and filter_source != 'email':
        raise ValueError('required_email_sku requires the email source')

    # 1. 拼 Milvus filter 表达式 (v0.6.1: 字段已拆到顶层)
    expr_parts: List[str] = milvus_scope(allowed_doc_ids, allowed_milvus_ids, knowledge_pool)
    excluded_archive_docs = set()
    if not s.rag_product_archive_enabled:
        from .retrieval_scope import product_archive_doc_ids

        excluded_archive_docs = set(product_archive_doc_ids())
        if excluded_archive_docs:
            expr_parts.append('doc_id not in ' + json.dumps(sorted(excluded_archive_docs), ensure_ascii=False))
    if problem_category_code:
        safe_cat = problem_category_code.replace('"', '\\"')
        expr_parts.append(f'problem_category_code == "{safe_cat}"')
    if filter_source:
        safe_src = filter_source.replace('"', '\\"')
        expr_parts.append(f'source == "{safe_src}"')
    elif filter_sources:
        safe_sources = [str(source).replace('"', '\\"') for source in filter_sources]
        quoted = ', '.join(f'"{source}"' for source in safe_sources)
        expr_parts.append(f'source in [{quoted}]')
    milvus_filter = ' and '.join(expr_parts) if expr_parts else None

    # 2. dense 召回 (Milvus)
    dense = _milvus_recall(query, candidate_k, milvus_filter, record_usage,
                           **({'consistency_level': 'Strong'} if scoped else {}))
    if not dense and not use_hybrid:
        return ([], False) if return_relevance else []

    # 3. v0.7 阶段 3: 可选 sparse 召回 (BM25) + per-source RRF 融合
    if use_hybrid:
        scope_args = dict(allowed_doc_ids=allowed_doc_ids, allowed_milvus_ids=allowed_milvus_ids) if scoped else {}
        if knowledge_pool:
            scope_args['knowledge_pool'] = knowledge_pool
        if required_email_sku:
            scope_args['required_email_sku'] = required_email_sku
        with rag_step('keyword_search', {'top_k': candidate_k}) as metrics:
            sparse = bm25_search(
                query, top_k=candidate_k, filter_source=filter_source,
                filter_sources=filter_sources, **scope_args,
            )
            metrics.update(actual_candidate_count=len(sparse),
                           match_mode=sparse[0].get('match_mode') if sparse else None)
        # v0.8 阶段 4: 按 source 选 RRF k (小 k = BM25 主导, 大 k = dense 主导)
        k_rrf = _get_rrf_k(filter_source)
        with rag_step('hybrid_fusion', {'dense_count': len(dense), 'keyword_count': len(sparse),
                      'rrf_k': k_rrf}) as metrics:
            candidates = rrf_fusion([dense, sparse], k=k_rrf)
            metrics['actual_candidate_count'] = len(candidates)
    else:
        candidates = dense

    # High-precision catalog identifiers get a dedicated recall path.  This is
    # candidate injection only; the semantic and field-aware rankers still
    # decide final order and the semantic relevance threshold remains intact.
    allow_xlsx_exact = (
        s.rag_product_archive_enabled and knowledge_pool != 'issues' and not scoped and filter_source in (None, 'xlsx')
        and (not filter_sources or 'xlsx' in filter_sources)
    )
    if allow_xlsx_exact:
        with rag_step('exact_identifier_search', {'top_k': 5}) as metrics:
            exact_candidates = exact_product_identifier_search(query, top_k=5)
            metrics['actual_candidate_count'] = len(exact_candidates)
        seen_ids = {int(c['milvus_id']) for c in candidates if c.get('milvus_id') is not None}
        for exact in exact_candidates:
            mid = int(exact['milvus_id'])
            if mid not in seen_ids:
                candidates.append(exact)
                seen_ids.add(mid)

    if not candidates:
        return ([], False) if return_relevance else []

    with rag_step('candidate_hydration', {'candidate_count': len(candidates)}) as metrics:
        candidates = _hydrate_candidates(candidates)
        metrics['candidate_count'] = len(candidates)
    if excluded_archive_docs:
        candidates = [candidate for candidate in candidates if candidate.get('doc_id') not in excluded_archive_docs]
    if scoped:
        candidates = [c for c in candidates
                      if (allowed_doc_ids is None or c.get('doc_id') in allowed_doc_ids)
                      and (allowed_milvus_ids is None or c.get('milvus_id') in allowed_milvus_ids)]
    else:
        candidates = [c for c in candidates if not str(c.get('doc_id', '')).startswith('manual:')]
    if knowledge_pool == 'products':
        candidates = [c for c in candidates if c.get('source') in ('faq', 'xlsx')
                      and not str(c.get('doc_id', '')).startswith('issue:')]
    elif knowledge_pool == 'issues':
        candidates = [c for c in candidates if c.get('source') == 'xlsx'
                      and str(c.get('doc_id', '')).startswith('issue:')
                      and required_sku in ((c.get('metadata') or {}).get('sku_list') or [])]
    elif knowledge_pool == 'general':
        candidates=[c for c in candidates if c.get('source') in ('faq','xlsx')
            and (c.get('metadata') or {}).get('scope')=='general'
            and not (c.get('metadata') or {}).get('sku_list')
            and (c.get('metadata') or {}).get('review_status') in ('approved','user_approved')]
    if required_email_sku:
        sku_pattern = re.compile(rf'(?<![A-Z0-9_-]){re.escape(required_email_sku)}(?![A-Z0-9_-])', re.I)
        candidates = [c for c in candidates if sku_pattern.search(c.get('text') or '')]
    if not candidates:
        return ([], False) if return_relevance else []

    # 4. rerank (注意: 融合后的 candidates 已经有完整 text/metadata, 不用再走 PG)
    reranker = get_reranker()
    with rag_step('reranker', {'reranker_model': getattr(s, 'bge_reranker_name', None),
                  'device': str(getattr(reranker, 'device', getattr(s, 'bge_device', 'unknown'))),
                  'candidate_count': len(candidates), 'batch_size': min(8, len(candidates)),
                  'configured_batch_size': 8, 'max_length': 512, 'top_k': top_k}) as metrics:
        docs = [c.get('text', '') for c in candidates]
        if scoped and filter_source == 'pdf' and hasattr(reranker, 'tokenizer'):
            for document in docs:
                if len(reranker.tokenizer.encode(query, document, add_special_tokens=True)) > 512:
                    raise ValueError('manual rerank query/document exceeds 512 tokens')
        # Score all recalled candidates before Top-K truncation so an exact SKU or
        # product variant outside the semantic Top-K can still be promoted.
        inference_started = perf_counter()
        ranked = reranker.rerank(query, docs, top_k=None)
        metrics['inference_duration_ms'] = round((perf_counter() - inference_started) * 1000, 3)
        semantic_top_score = float(ranked[0][1]) if ranked else 0.0
        field_ranked = []
        for idx, reranker_score in ranked:
            signals = product_field_adjustment(query, candidates[idx])
            field_ranked.append((
                idx,
                float(reranker_score),
                float(reranker_score) + signals["adjustment"],
                signals,
            ))
        field_ranked.sort(key=lambda item: (-item[2], -item[1], item[0]))
        field_ranked = field_ranked[:top_k]
        out = []
        for idx, reranker_score, rank_score, signals in field_ranked:
            c = candidates[idx]
            out.append({
                'milvus_id': c.get('milvus_id'),
                'text': c.get('text', ''),
                'source': c.get('source', ''),
                'doc_id': c.get('doc_id', ''),
                'chunk_idx': c.get('chunk_idx', 0),
                'metadata': c.get('metadata', {}),
                'hit_count': c.get('hit_count', 0),
                'feedback': c.get('feedback'),
                # Keep the semantic score stable for relevance-threshold decisions.
                'score': reranker_score,
                'reranker_score': reranker_score,
                'rank_score': rank_score,
                'product_field_adjustment': signals['adjustment'],
                'product_field_matches': signals['matches'],
                'product_field_conflicts': signals['conflicts'],
                'query_product_fields': signals['query_fields'],
                'distance': c.get('distance', 0),
                'rrf_score': c.get('rrf_score'),  # v0.7 阶段 3
                'candidate_match_mode': c.get('match_mode'),
            })

        # v0.9 阶段 4.5: 父子切块 — 子块匹配到后, 把父块也带上 (上下文完整)
        out = _dedupe_results(out, max_per_doc=2)
        metrics['final_selected_chunks'] = len(out)

    if expand_to_parents:
        with rag_step('parent_expansion', {'selected_chunks': len(out)}) as metrics:
            out = _expand_to_parents(out)
            metrics['selected_chunks'] = len(out)

    # PostgreSQL metadata is authoritative. Untyped/nonmatching chunks remain in place.
    query_labels = set(knowledge_types or [])
    for chunk in out:
        metadata = chunk.get('metadata') or {}
        labels = list(metadata.get('knowledge_types') or []) if isinstance(metadata, dict) else []
        chunk['knowledge_types'] = labels
        chunk['matched_knowledge_types'] = sorted(query_labels.intersection(labels))

    # v0.7 阶段 3: 拒答判定 — top-1 rerank score < 阈值 视为不召回
    # Preserve the pre-existing relevance gate: exact-field ordering must not
    # turn a semantically weak candidate into a relevant result (or vice versa).
    is_relevant = bool(out and semantic_top_score >= threshold)
    if return_relevance:
        return out, is_relevant
    return out


def _expand_to_parents(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """v0.9 阶段 4.5: 子块 → 父块扩展

    对每个 chunk_type='child' 的命中, 按 parent_chunk_id 找对应父块, 用父块文本替换.
    父块不在 top-k 里但确实存在时, 追加到结果末尾 (标记 expanded=True).

    效果: 检索匹配子块 (精准), 送 LLM 的是父块 (完整上下文).
    """
    if not chunks:
        return chunks
    pg = get_pg_store()
    # 收集需要的 parent_chunk_id
    parent_ids = []
    for c in chunks:
        md = c.get('metadata', {}) or {}
        if md.get('chunk_type') == 'child' and md.get('parent_chunk_id'):
            parent_ids.append(md['parent_chunk_id'])
    if not parent_ids:
        return chunks  # 没有子块命中, 原样返回

    # 查父块 (PG metadata 里有 parent_chunk_id → 找 metadata->>'chunk_type'='parent' 且 row 匹配)
    parent_map: Dict[str, Dict[str, Any]] = {}
    try:
        rows = pg.get_parents_by_child_ids(parent_ids)
        parent_map = rows
    except Exception as exc:
        record_rag_stage_error(exc)
        return chunks  # 查失败就原样返回, 不影响主流程

    if not parent_map:
        return chunks

    out = []
    seen_parents = set()
    for c in chunks:
        md = c.get('metadata', {}) or {}
        pid = md.get('parent_chunk_id')
        if md.get('chunk_type') == 'child' and pid and pid in parent_map:
            p = parent_map[pid]
            if pid not in seen_parents:
                seen_parents.add(pid)
                # 用父块文本替换子块文本, 保留子块作为证据
                new_c = dict(c)
                new_c['text'] = p.get('text', c.get('text', ''))
                new_c['matched_text'] = c.get('text', '')       # 原始子块 (精准命中证据)
                new_c['parent_milvus_id'] = p.get('milvus_id')
                new_c['expanded'] = True
                out.append(new_c)
        else:
            out.append(c)
    return out


def _hydrate_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """补齐 BM25 独有候选的 PG 文本和 metadata。"""
    missing_ids = [
        int(c['milvus_id'])
        for c in candidates
        if c.get('milvus_id') is not None and not (c.get('text') or '').strip()
    ]
    if not missing_ids:
        return candidates

    try:
        metadata = get_pg_store().get_by_ids(missing_ids)
    except Exception as exc:
        record_rag_stage_error(exc)
        return candidates

    out = []
    for candidate in candidates:
        c = dict(candidate)
        mid = c.get('milvus_id')
        row = metadata.get(int(mid)) if mid is not None else None
        if row:
            for key in ('text', 'source', 'doc_id', 'chunk_idx', 'metadata', 'hit_count', 'feedback'):
                if key in row:
                    c[key] = row[key]
        out.append(c)
    return out


def _dedupe_group_key(chunk: Dict[str, Any]) -> str:
    """Group repeated evidence without treating an entire XLSX as one product."""
    metadata = chunk.get('metadata') or {}
    if not isinstance(metadata, dict):
        metadata = {}
    doc_id = chunk.get('doc_id') or f"__milvus__:{chunk.get('milvus_id')}"
    if metadata.get('doc_type') == 'manual':
        return f"{doc_id}::section::{metadata.get('section_id', '')}"
    if chunk.get('source') == 'xlsx':
        product_key = (
            metadata.get('parent_chunk_id')
            or metadata.get('chunk_id')
            or metadata.get('row')
            or metadata.get('row_label')
            or chunk.get('chunk_idx')
        )
        return f"{doc_id}::product::{product_key}"
    return str(doc_id)


def _dedupe_results(chunks: List[Dict[str, Any]], max_per_doc: int = 2) -> List[Dict[str, Any]]:
    """去重最终返回结果，不删除数据库中的 chunk。

    结果已按 reranker 分数排序，所以完全重复文本和同一会话的低分 chunk
    会被过滤，避免一个长邮件占满 top-k。
    """
    if not chunks:
        return chunks

    per_doc = Counter()
    seen_text = set()
    out = []
    for chunk in chunks:
        text = (chunk.get('text') or '').strip()
        if text and text in seen_text:
            continue

        group_key = _dedupe_group_key(chunk)
        if per_doc[group_key] >= max_per_doc:
            continue

        if text:
            seen_text.add(text)
        per_doc[group_key] += 1
        out.append(chunk)
    return out


def _evidence_kind(chunk: dict) -> str:
    metadata = chunk.get('metadata') or {}
    if not isinstance(metadata, dict):
        metadata = {}
    if chunk.get('source') == 'customer_template':
        return 'approved_customer_template'
    if chunk.get('source') == 'email' or metadata.get('type') == 'customer_service_case':
        return 'historical_case'
    kind = metadata.get('evidence_type')
    if kind == 'official_policy' and metadata.get('policy_review_status') == 'approved':
        # Human review identifies the source, not applicability to this customer's order.
        return 'official_policy_scope_unconfirmed'
    if kind == 'product_documentation':
        return 'product_documentation'
    return 'reference_material_unverified'


def _format_context(chunks: List[Dict[str, Any]], max_chars: int = 3000) -> tuple[str, set[int]]:
    """Return bounded context and the exact reference numbers included for auditing."""
    if not chunks:
        return '', set()
    lines = ['[Retrieved Context]']
    budget = max_chars - len(lines[0]) - 1
    included = set()
    for i, c in enumerate(chunks, 1):
        prefix = (f'[{i}] (kind={_evidence_kind(c)}, source={c.get("source","?")}, '
                  f'doc={c.get("doc_id","?")}, chunk={c.get("milvus_id","?")}, '
                  f'score={c.get("score",0):.3f})')
        available = budget - len(prefix) - 2
        if available <= 0:
            break
        text = (c.get('text') or '')[:available]
        if not text:
            continue
        block = f'{prefix}\n{text}\n'
        lines.append(block)
        budget -= len(block)
        included.add(i)
        budget -= 1  # separator added by join
    return ('\n'.join(lines) if included else ''), included


def _product_scope(query, chunk):
    """Confirm the matching product variant without inferring stock or compatibility."""
    metadata = chunk.get('metadata') or {}
    if chunk.get('source') not in ('faq', 'xlsx') or metadata.get('quality_flag') != 'ok':
        return 'unconfirmed'
    # The product identity comes from the listing document or catalog row title,
    # since compatibility prose can mention other products and variants.
    if chunk['source'] == 'xlsx':
        if metadata.get('strategy') != 'product_table' or not metadata.get('row_label'):
            return 'unconfirmed'
        identity = metadata['row_label'] + '\n' + '\n'.join(
            line for line in (chunk.get('text') or '').splitlines()
            if line.startswith(('| 产品名称 |', '| ASIN |')))
    else:
        identity = chunk.get('doc_id') or ''
    query = re.sub(r'\bfastlock[ -]?2\b','second-generation wire connector',query,flags=re.I)
    query = re.sub(r'(?<!wire )\bconnectors?\b','wire connector',query,flags=re.I)
    requested, available = extract_product_fields(query), extract_product_fields(identity)
    identifiers = requested.keys() & {'sku','asin'}
    if identifiers:
        matches = all(requested[field] == available.get(field) for field in identifiers)
    else:
        matches = (requested.get('product_type') == available.get('product_type') == {'connector'}
                   and all(requested.get(field) and requested[field] == available.get(field)
                           for field in ('generation','pack')))
    return 'verified' if matches else 'unconfirmed'


def format_context(chunks: List[Dict[str, Any]], max_chars: int = 3000) -> str:
    return _format_context(chunks, max_chars)[0]


# ============ LangGraph 节点 hook ============
def maybe_rag_context(state: dict, query_field: str = 'subject', out_field: str = 'rag_context') -> dict:
    """Route before recall; unrelated source pools never compete for Top-K."""
    import time
    from .router import retrieve_routed, route_query
    state = {**state, out_field: '', 'rag_error': None, 'rag_evidence': [],
             'rag_route': {}, 'rag_latency_ms': 0, '_rag_not_found': False}
    settings = get_settings()
    if not settings.rag_enabled:
        return {**state, 'rag_status': 'disabled'}
    query = ((state.get(query_field) or '') + '\n' + (state.get('body_text') or '')[:4000]).strip()
    hints = (state.get('memory_rag_hints') or '').strip()
    if hints:
        query += '\n' + hints
    t0 = time.perf_counter()
    try:
        state['rag_route'] = route_query(query, state)
        compact = getattr(settings, 'intent_local_compact_model', '')
        model = (state.get('model_diagnostics') or {}).get('classify', {}).get('model')
        options = {'rewrite_enabled': False} if compact and model == compact else {}
        result = retrieve_routed(query, state, route=state['rag_route'], retrieve_fn=retrieve, **options)
        route = result['route']
        chunks, relevant = result['chunks'], result['is_relevant']
        ctx, included = _format_context(chunks) if relevant else ('', set())
        evidence = [{
            'chunk_id': c.get('milvus_id'), 'score': c.get('score', 0),
            'source': c.get('source'), 'doc_id': c.get('doc_id'), 'kind': _evidence_kind(c),
            'retrieval_scope': route['primary'], 'context_ref': i if i in included else None,
            'used_in_context': i in included,
            'scope_status': ('verified' if ((c.get('metadata') or {}).get('sku_list') or
                             (c.get('metadata') or {}).get('scope_kind') in ('general_technical','general_qa') or
                             ((c.get('metadata') or {}).get('selection_scope')=='scene' and
                              (c.get('metadata') or {}).get('scene_applicability',{}).get('status')=='eligible'))
                             and route['primary'] in ('troubleshooting', 'after_sales_policy', 'manual_usage')
                             else _product_scope(query, c)) if i in included else 'unconfirmed',
        } for i, c in enumerate(chunks, 1)]
        latency = int((time.perf_counter() - t0) * 1000)
        try:
            get_pg_store().log_query(conversation_id=state.get('conversation_id'),
                problem_category_code=state.get('problem_category_code'), query_text=query[:1000],
                top_k=len(chunks), retrieved_chunks=evidence,
                agent_used=bool(ctx) and state.get('_rag_agent_used', True),
                latency_ms=latency, is_relevant=relevant)
        except Exception:
            pass
        if result.get('template_result'):
            state['knowledge_result'] = {**(state.get('knowledge_result') or {}),
                'template_result': result['template_result'],
                'diagnostics': {'template_fallback_used': bool(ctx and not result['template_result'].get('selected'))}}
        return {**state, out_field: ctx, '_rag_not_found': not bool(ctx),
                'rag_route': route, 'rag_route_diagnostics': result['diagnostics'],
                'rag_requires_product_identity': result['requires_product_identity'],
                'rag_status': 'failed' if route['status'] == 'failed' else 'found' if ctx else 'not_found',
                'rag_error': route.get('error'), 'rag_evidence': evidence, 'rag_latency_ms': latency}
    except Exception as exc:
        return {**state, 'rag_status': 'failed', 'rag_error': f'retrieval_error:{type(exc).__name__}',
                '_rag_not_found': True, 'rag_latency_ms': int((time.perf_counter() - t0) * 1000)}
