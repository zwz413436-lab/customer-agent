"""Match a reviewed flowchart rule to the reported problem in step three."""

import re
import sqlite3

from .service_flow import current_customer_text


_BUYER_ERROR = re.compile(
    r"\b(?:i|we)\s+(?:(?:accidentally|mistakenly)\s+(?:ordered|bought|purchased)|"
    r"(?:ordered|bought|purchased)\s+the wrong)\b|买错|误购|下错单", re.I,
)
_NEGATION = re.compile(r"\b(?:not|never|didn.t|wasn.t|weren.t|isn.t|aren.t|no)\b[^,;]*$|没有[^，；]*$", re.I)
_REPORTS = {
    'missing_part': re.compile(
        r"\b(?:missing|not included|left out)\b|缺少|缺件|漏发|少发", re.I,
    ),
    'damage': re.compile(
        r"\b(?:arrived|was|were|is|are|came)\s+(?:physically\s+|already\s+)?(?:broken|damaged|cracked|bent)\b|"
        r"\b(?:damage to|crack in|broken housing|broken stake)\b|"
        r"\b(?:base|mount|bracket) (?:has |is )?detached\b[^.!?\n]{0,90}\b(?:screws? (?:appear to be |are |were )?stripped|will not hold)\b|"
        r"损坏|破损|断裂|弯折", re.I,
    ),
    'wrong_item': re.compile(
        r"\b(?:received|got|sent|shipped)\s+(?:(?:me|us)\s+)?(?:the|a)\s+"
        r"(?:wrong|different)\s+(?:item|product|model|sku|size|color|part)\b|"
        r"\bordered\b.{1,100}\bbut (?:i |we )?(?:received|got)\s+"
        r"(?!a refund\b|a replacement\b|an email\b|a confirmation\b)(?:a |an |the )?"
        r"(?:different|another)\b|发错货|发错了|收到.{0,16}(?:不符|型号不对)", re.I,
    ),
}


def hypothetical_fault_text(text):
    return bool(re.search(r'\b(?:if|suppose|hypothetically)\b[^.!?\n]{0,110}'
                          r'\b(?:does not work|do not work|doesn.t work|fail\w*|broken|defective|stops? working)\b',
                          text, re.I))


def _case_kind(state):
    classification = state.get('service_classification') or {}
    if classification.get('status') != 'ok':
        return None
    kind = {'missing_part':'missing_part','fault':'damage','wrong_item':'wrong_item'}.get(classification.get('issue_kind'))
    if not kind:
        return None
    current = current_customer_text(state.get('body_text') or '')
    recovered = (state.get('customer_statement_context') or {}).get('customer_message') or ''
    if _BUYER_ERROR.search(current) or _BUYER_ERROR.search(current_customer_text(recovered)):
        return None
    # In particular, a model label or quoted seller text is insufficient for a wrong shipment.
    for clause in re.split(r'[.!?。！？;；\n]', current + '\n' + current_customer_text(recovered)):
        if re.match(r'\s*(?:if|suppose|hypothetically)\b', clause, re.I) or hypothetical_fault_text(clause):
            continue
        for match in _REPORTS[kind].finditer(clause):
            if not _NEGATION.search(clause[:match.start()]):
                return kind
    return None


def reported_fault_case(state):
    """A scoped customer report can support conditional intake, never diagnosis."""
    service = state.get('service_classification') or {}
    progress = state.get('case_progress') or {}
    issue = (progress.get('slots') or {}).get('issue') or {}
    text = progress.get('current_customer_message') or ''
    quote = issue.get('quote') or ''
    scope = {state.get('message_id'), *(progress.get('history_message_ids') or [])}
    return bool(service.get('status') == 'ok' and service.get('issue_kind') == 'fault'
                and progress.get('current_message_id') == state.get('message_id')
                and progress.get('phase') != 'customer_reported_resolved'
                and issue.get('verification') == 'customer_reported' and issue.get('source_message_id') in scope
                and quote and not re.search(r'^\s*(?:if|suppose|hypothetically|would)\b', quote, re.I)
                and not hypothetical_fault_text(text)
                and not any(re.match(r'\s*(?:if|suppose|hypothetically)\b', clause, re.I)
                            for clause in re.split(r'[.!?\n]+', text))
                and not re.search(r'\b(?:not defective|not broken|no problem|nothing wrong|before (?:I|we) (?:buy|purchase))\b', text, re.I))


def matched_pdf_rule(db, state, *, reported_fault=False):
    from agent.rag.service_knowledge import _evidence

    kind = _case_kind(state)
    if not kind and reported_fault and reported_fault_case(state):
        kind = 'damage'
    if not kind:
        return None
    try:
        row = db.execute('''SELECT rule_id,source_file,source_sha256,source_page,policy_text,next_action
                            FROM return_pdf_policy_rule WHERE issue_kind=?''',(kind,)).fetchone()
    except sqlite3.OperationalError as exc:
        if 'no such table: return_pdf_policy_rule' not in str(exc):
            raise
        return None
    if not row:
        return None
    locator = {'file':row['source_file'],'page':row['source_page'],'branch':kind}
    evidence = _evidence(row['source_file'],row['policy_text'],row['source_sha256'],
                         'return_pdf_policy_rule',locator,'verified','internal_after_sales_policy',row['rule_id'])
    return {'kind':kind,'evidence':evidence,'next_action':row['next_action']}


def replacement_quantity(db, state, plan):
    """Apply the reviewed PDF normal-replacement limit to the selected order item."""
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    ordered = item.get('quantity')
    affected = plan.get('damaged_qty')
    issue = (state.get('service_classification') or {}).get('issue_kind')
    result = {'replacement_quantity': None, 'replacement_quantity_basis': None}
    if (context.get('status') != 'found' or not item.get('sku')
            or item['sku'] != plan.get('product_sku') or plan.get('warranty_status') != 'in_warranty'
            or issue != 'fault' or type(ordered) is not int or type(affected) is not int
            or not 0 < affected <= ordered):
        return result
    try:
        rule = db.execute("""SELECT source_file, source_page, rule_id FROM return_pdf_policy_rule
                             WHERE issue_kind='damage'""").fetchone()
    except sqlite3.OperationalError as exc:
        if 'no such table: return_pdf_policy_rule' not in str(exc):
            raise
        return result
    if not rule:
        return result
    within_limit = affected * 2 <= ordered
    return {'replacement_quantity': affected if within_limit else None,
            'replacement_quantity_basis': {**dict(rule), 'ordered': ordered, 'affected': affected,
                                           'requires_evidence_review': not within_limit}}


def pending_replacement_quantity(db, state, plan):
    """Prefer a uniquely matched, approved product measure over the general PDF."""
    from .return_intake import _product_policy_evidence

    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    sku = plan.get('product_sku')
    if context.get('status') == 'found' and sku and item.get('sku') == sku:
        evidence = _product_policy_evidence(state, sku, db=db)
        if evidence:
            row = evidence[0]
            text = row.get('supported_quote') or ''
            match = re.fullmatch(r'[\s]*(?:正常)?(?:补发|换货)[ \t]*([1-9][0-9]{0,5})[ \t]*(?:件|个|台|盏|套|支)[。.!\s]*', text)
            if match:
                return {
                    'replacement_quantity': int(match[1]),
                    'replacement_quantity_basis': {
                        'source': 'product_issue_summary',
                        'locator': row.get('locator') or {},
                        'record_id': row.get('canonical_id'),
                        'measure': text,
                    },
                }
    return replacement_quantity(db, state, plan)
