"""SKU and symptom scoped policy evidence for internal after-sales review."""

import re

from .candidate_evaluation import specification_check
from .content_processing import separate_content


_OUTLET = re.compile(r'\boutlet\b[^.!?]{0,100}\b(?:full power|has power|power is confirmed)\b|插座.{0,25}(?:供电正常|电量充足)', re.I)
_ISOLATED = re.compile(r'\b(?:I|we)\s+(?:have\s+)?(?:completely\s+)?disconnected\b[^.!?]{0,100}'
                       r'\b(?:low-voltage|lighting|load)\b|(?:已|完全)?断开.{0,24}(?:低压|照明|负载)', re.I)
_BREAKER = re.compile(r'\bbreaker\b[^.!?]{0,190}\b(?:will not|won[’\']t|cannot)\s+(?:latch|reset)\b|断路器.{0,16}(?:无法|不能)复位', re.I)
_FAILURE = re.compile(r'\b(?:completely|still|remains)\s+(?:dead|unresponsive)\b|'
                      r'\b(?:still has no output|still does not work|still won[’\']t work)\b|仍(?:然)?(?:无输出|不工作|没反应)', re.I)
_UNCONFIRMED = re.compile(r'\b(?:if|unless|haven[’\']t|did not|didn[’\']t|will check|will test)\b|'
                          r'\b(?:no|without|not have|doesn[’\']t have)\s+(?:full )?power\b|如果|尚未|未验证|插座没电', re.I)
_RECOVERED = re.compile(r'\b(?:now works?|works? now|working again|back to normal)\b|已恢复正常', re.I)


def isolated_transformer_issue(query):
    from agent.graph.service_flow import current_customer_text

    text = ' '.join(current_customer_text(query).split())
    if not re.search(r'\btransformer\b|变压器', text, re.I) or _RECOVERED.search(text):
        return None
    clauses = [clause for clause in re.split(r'(?<=[.!?。！？])\s+', text) if not _UNCONFIRMED.search(clause)]
    if not all(any(pattern.search(clause) for clause in clauses) for pattern in (_OUTLET, _ISOLATED)):
        return None
    if any(_BREAKER.search(clause) for clause in clauses):
        return '跳闸/短路'
    if any(_FAILURE.search(clause) for clause in clauses):
        return '变压器无输出/不工作'
    return None


def _scoped_rows(sku, issue_type):
    from .pg_store import get_conn

    with get_conn() as connection:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT doc_id, text, metadata FROM public.rag_chunks
                WHERE source='xlsx' AND doc_id LIKE 'issue:%%' AND is_active=TRUE
                  AND quality_flag NOT IN ('bad','suspect')
                  AND metadata->>'review_status'='approved'
                  AND metadata->>'scope_status'='source_verified'
                  AND metadata->'sku_list' ? %s AND metadata->>'issue_type'=%s
                ORDER BY doc_id, chunk_idx LIMIT 6""", (sku, issue_type))
            return cursor.fetchall()


def retrieve_policy_evidence(identity, issue_type):
    from agent.graph.issue_taxonomy import _fields

    sku = identity.get('sku')
    if not sku or identity.get('conflicts') or not issue_type:
        return []
    evidence = []
    for doc_id, text, metadata in _scoped_rows(sku, issue_type):
        if (sku not in (metadata.get('sku_list') or []) or metadata.get('issue_type') != issue_type
                or metadata.get('review_status') != 'approved' or metadata.get('scope_status') != 'source_verified'
                or specification_check({'metadata': metadata}, identity)['status'] != 'MATCHED'):
            continue
        measures = _fields(text).get('处理措施（完整原文）', '').strip()
        separated = separate_content(measures)
        if not (separated['policy_statements'] or separated['transaction_statements']):
            continue
        evidence.append({'doc_id': doc_id, 'record_id': metadata.get('record_id'),
                         'version': metadata.get('content_version'), 'sku': sku, 'issue_type': issue_type,
                         'source': 'approved_product_issue_measures', 'text': measures,
                         'requires_human_review': True, 'execution_eligible': False})
    return evidence
