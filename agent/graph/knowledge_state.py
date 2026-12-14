"""Pure cross-node knowledge projection; availability never implies adoption.

``rag_status`` remains the compatibility knowledge-result status. Exact retrieval
execution (including vector vs SQL/template lookups) lives in knowledge_trace.
"""
import hashlib
import json


FIELDS = ('knowledge_request', 'knowledge_result', 'rag_status', 'rag_route',
          'rag_route_diagnostics', 'rag_requires_product_identity', 'rag_error',
          'rag_latency_ms', 'rag_evidence', 'rag_context', '_rag_not_found', 'citation_check')
_FAILED = {'failed', 'deadline_exceeded', 'retrieval_failed'}
# These names are passed to router.recall(), which invokes hybrid retrieval.
_VECTOR_POOLS = {'products', 'issues', 'general', 'faq', 'pdf', 'xlsx'}


def _rows(value):
    return [row for row in value or [] if isinstance(row, dict)] if isinstance(value, (list, tuple)) else []


def _identity(row):
    identity = row.get('evidence_id')
    if identity:
        return str(identity)
    content = {key: row[key] for key in ('canonical_id', 'record_id', 'version', 'supported_quote',
        'text', 'filename', 'section_title', 'page_start', 'page_end') if key in row}
    return hashlib.sha256(json.dumps(content or row, sort_keys=True, default=str).encode()).hexdigest()


def _unique(rows):
    return list({_identity(row): row for row in rows}.values())


def _category(row):
    source = str(row.get('source_type') or row.get('source') or '')
    authority = str(row.get('authority') or '')
    if source == 'customer_template' or authority == 'approved_reference':
        return 'template'
    if source in ('product_issue_reference', 'approved_product_issue_measures', 'return_pdf_policy_rule') or authority in (
            'approved_product_handling_policy', 'internal_after_sales_policy'):
        return 'policy'
    if source in ('product_manual', 'manual'):
        return 'manual'
    return 'general'


def _diagnostics(state):
    knowledge = state.get('knowledge_result') or {}
    routed = state.get('rag_route_diagnostics') or {}
    structured = knowledge.get('diagnostics') or {}
    result = {**routed, **structured}
    attempts = _rows(routed.get('source_executions')) + _rows(structured.get('source_executions'))
    if attempts:
        result['source_executions'] = list({
            json.dumps(row, sort_keys=True, default=str): row for row in attempts}.values())
    return result


def project(state):
    """Return counts and execution facts without modifying or exposing content."""
    knowledge = state.get('knowledge_result') or {}
    diagnostics = _diagnostics(state)
    executions = _rows(diagnostics.get('source_executions'))
    executed = [row for row in executions if row.get('executed') is True]
    groups = {key: [] for key in ('general', 'policy', 'template', 'manual')}
    for row in _rows(knowledge.get('evidence')) + _rows(state.get('rag_evidence')):
        groups[_category(row)].append(row)
    groups['policy'].extend(_rows(knowledge.get('policy_evidence')))
    groups['template'].extend(_rows(knowledge.get('intake_evidence')))
    template = (knowledge.get('template_result') or {}).get('selected')
    if isinstance(template, dict) and not groups['template']:
        groups['template'].append(template)
    manual_sources = _rows((state.get('manual_reply') or {}).get('sources'))
    groups['manual'].extend(manual_sources)
    counts = {key: len(_unique(rows)) for key, rows in groups.items()}
    available = sum(counts.values())
    raw_status = knowledge.get('status') or state.get('rag_status') or 'not_run'
    # Legacy retrieval exceptions clear rag_context but may leave a previous
    # knowledge_result behind. An explicit retrieval failure wins over it.
    if state.get('rag_status') in _FAILED and state.get('rag_error'):
        raw_status = state['rag_status']
    status = ('failed' if raw_status in _FAILED else 'found' if available else raw_status)
    if status not in ('found', 'not_found', 'failed', 'disabled', 'not_run'):
        status = 'not_found' if executed else 'not_run'
    if executed and status == 'not_run':
        status = 'not_found'
    adopted = [row for row in _rows(state.get('rag_evidence')) if row.get('used_in_context') is not False]
    # A generated context is an explicit use site; retrieval results alone aren't.
    if state.get('rag_context'):
        adopted.extend(_rows(knowledge.get('evidence')))
    adopted.extend(manual_sources)
    return {'version': 1, 'status': status,
            'result_status': raw_status if raw_status in _FAILED else knowledge.get('status'),
            'retrieval_executed': bool(executed),
            'vector_search_executed': any(row.get('source') in _VECTOR_POOLS for row in executed),
            'executed_sources': sorted({str(row['source']) for row in executed if row.get('source')}),
            'available_counts': counts, 'available_count': available,
            'usable_count': 0 if raw_status in _FAILED else available,
            'adopted_count': len(_unique(adopted))}


def synchronize(state):
    """One compatibility projection for prepare/save; never populate used evidence."""
    summary = project(state)
    knowledge = state.get('knowledge_result') or {}
    diagnostics = _diagnostics(state)
    return {**state, 'rag_status': summary['status'], 'knowledge_trace': summary,
            'rag_route_diagnostics': diagnostics,
            'rag_route': diagnostics.get('rag_route') or state.get('rag_route') or {}}


def violations(state):
    summary = project(state)
    errors = []
    if summary['retrieval_executed'] and state.get('rag_status', 'not_run') == 'not_run':
        errors.append('executed_lookup_saved_not_run')
    if summary['available_count'] and state.get('rag_status') == 'not_found':
        errors.append('available_evidence_saved_not_found')
    if summary['result_status'] in _FAILED and summary['available_count']:
        errors.append('failed_lookup_retains_evidence')
    if summary['status'] == 'found' and not summary['available_count']:
        errors.append('found_without_evidence')
    saved = state.get('knowledge_trace')
    if saved is not None and saved != summary:
        errors.append('knowledge_trace_out_of_sync')
    return errors
