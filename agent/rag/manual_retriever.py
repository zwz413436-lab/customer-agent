"""Exact manual lookup followed by product-scoped recall and complete sections."""

from .manual_store import ManualStore
from .manual_parser import has_corrupt_text


def retrieve_manual(query: str, product_sku: str, language: str, section_types=None, *,
                    registry=None, retrieve_fn=None, context_budget=16000, record_usage=False,
                    min_score=.5) -> dict:
    registry = registry or ManualStore()
    try:
        resolved = registry.resolve_manual(product_sku, language)
    except ValueError as exc:
        return dict(status='not_found', reason=str(exc), evidence=[], context='', complete=False)
    if resolved['status'] != 'found':
        return {**resolved, 'evidence': [], 'context': '', 'complete': False}
    assets = resolved.get('manuals') or [resolved['manual']]
    sku = resolved['product_sku']
    by_doc = {asset['active_doc_id']: asset for asset in assets}
    scope = {doc: set(registry.eligible_ids(doc, sku)) for doc in by_doc}
    ids = sorted(set().union(*scope.values()))
    if not ids:
        return dict(status='not_found', reason='no_applicable_sections', evidence=[], context='', complete=False)
    if retrieve_fn is None:
        from .retriever import retrieve
        retrieve_fn = retrieve
    chunks = retrieve_fn(query, filter_source='pdf', allowed_doc_ids=list(by_doc), allowed_milvus_ids=ids,
                         use_hybrid=True, expand_to_parents=False, record_usage=record_usage)
    evidence, seen = [], set()
    for chunk in chunks:
        doc_id = chunk.get('doc_id')
        if chunk.get('milvus_id') not in scope.get(doc_id, ()) or chunk.get('score', 0) < min_score:
            continue
        sid = (chunk.get('metadata') or {}).get('section_id')
        key = (doc_id, sid)
        if not sid or key in seen:
            continue
        section = registry.load_manual_section(doc_id, sid)
        if not section or section['quality_status'] != 'ok' or has_corrupt_text(section['full_text']):
            continue
        if section['applicability_kind'] != 'common' and not (
                section['applicability_kind'] == 'specific' and sku in section['applicable_skus']):
            continue
        seen.add(key)
        asset = by_doc[doc_id]
        evidence.append(dict(section_id=sid, doc_id=doc_id, manual_id=str(asset['manual_id']),
                             filename=asset.get('file_name'),
                             section_type=section['section_type'], section_title=section['section_title'],
                             text=section['full_text'], page_start=section['page_start'], page_end=section['page_end'],
                             score=chunk.get('score')))
    if section_types:
        evidence.sort(key=lambda c: c['section_type'] not in section_types)
    blocks, used = [], 0
    complete = True
    for item in evidence:
        block = f"[{item['section_title']}; pages {item['page_start']}-{item['page_end']}]\n{item['text']}"
        if used + len(block) + 2 > context_budget:
            complete = False
            continue
        blocks.append(block)
        used += len(block) + 2
    single = assets[0] if len(assets) == 1 else None
    return dict(status='found' if evidence else 'not_found', manual_id=str(single['manual_id']) if single else None,
                product_sku=sku, doc_id=single['active_doc_id'] if single else None, context='\n\n'.join(blocks), evidence=evidence,
                complete=bool(evidence) and complete,
                reason='context_budget_exceeded' if not complete else None)
