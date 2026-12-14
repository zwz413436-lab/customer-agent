"""Create an internal approval from the current customer's explicit return choice."""

import logging
import re
from urllib.parse import quote

from .return_intake import KIND, _ADDRESS, _customer_choice, _previous_order_mail
from .service_flow import current_customer_text

logger = logging.getLogger(__name__)
_CONDITIONAL = re.compile(r"\b(?:if|unless|otherwise|whether)\b|如果|倘若|否则|能否|是否", re.I)
_QUESTION = re.compile(r"^(?:can|could|may|would|is|are|do|does|will)\b", re.I)
_POLICY_SOURCES = {'product_issue_reference', 'return_pdf_policy_rule', 'reviewed_business_rule'}


def confirmed_choice(current):
    # Do not reuse a choice inferred from older turns or address-only replies.
    choices = set()
    for sentence in re.split(r'(?<=[.!?。！？])\s+|\n+', current):
        sentence = sentence.strip()
        if not sentence or sentence.endswith(('?', '？')) or _QUESTION.match(sentence):
            continue
        if _CONDITIONAL.search(sentence):
            return None
        remedy_terms = re.findall(r'\b(?:replacement|return|refund)\b|退货|换货|退款', sentence, re.I)
        if len(set(term.lower() for term in remedy_terms)) > 1 and re.search(r'\bor\b|或', sentence, re.I):
            return None
        if remedy_terms and re.search(r"\b(?:do not|don['’]t|no longer)\s+(?:want|wish|intend)\b|不(?:想|要|同意)", sentence, re.I):
            return None
        choice = _customer_choice(sentence)
        if choice == 'declined':
            return None
        if choice:
            choices.add(choice)
    return next(iter(choices)) if choices in ({'return'}, {'replacement'}) else None


def requested_return(current):
    if confirmed_choice(current) == 'return':
        return True
    if (_CONDITIONAL.search(current) or re.search(
            r"\b(?:refund|replacement|exchange|no longer|never mind|do not|don['’]t|cancel|withdraw)\b", current, re.I)):
        return False
    return bool(re.search(
        r'(?im)^\s*(?:(?:can|could|would) you\s+|please\s+)(?:please\s+)?(?:send|give|provide)\b'
        r'[^.!?\n]{0,60}\b(?:return (?:code|label)|code to return)\b', current))


def build_request(state):
    followup = state.get('service_followup') or {}
    if (followup.get('kind') != KIND or state.get('error') or state.get('deferred')
            or state.get('service_review_reason') == 'deadline_exceeded'
            or state.get('service_stage') == 'return_not_continued'
            or not state.get('conversation_id') or not state.get('message_id')):
        return None
    current = current_customer_text(state.get('body_text') or '').strip()
    choice = confirmed_choice(current)
    confirmation = state['message_id']
    context = state.get('service_order_context') or {}
    item = (context.get('selected_item') or {}) if context.get('status') == 'found' else {}
    if followup.get('return_fallback_accepted') is True and not choice:
        if requested_return(current):
            choice = 'return'
        else:
            service = state.get('service_classification') or {}
            statements = state.get('customer_statement_context') or {}
            proof = statements.get('return_purchase_evidence') or {}
            if (service.get('return_basis') == 'verified_purchase_followup'
                    and service.get('issue_kind') == 'non_fault_return' and item.get('order_id')
                    and item['order_id'] == proof.get('order_id') and statements.get('source_message_id')):
                choice, confirmation = 'return', statements['source_message_id']
    if not choice:
        return None
    payload = {
        'customer_confirmation_message_id': confirmation,
        'kind': 'exchange' if choice == 'replacement' else 'return',
    }
    item_id = item.get('item_id')
    if isinstance(item_id, str) and re.fullmatch(r'[1-9][0-9]{0,15}', item_id):
        item_id = int(item_id)
    # service_context stores IDs as strings; the Node bridge requires a safe integer.
    if type(item_id) is int and 0 < item_id <= 2**53 - 1:
        payload['order_item_id'] = item_id
        evidence = (state.get('knowledge_result') or {}).get('evidence') or []
        policy = next((row for row in evidence if row.get('source_type') in _POLICY_SOURCES
                       and row.get('evidence_id')), None)
        if policy:
            payload['policy_evidence_id'] = policy['evidence_id']
        quantity = (followup.get('lv018') or {}).get('confirmed_quantity')
        if type(quantity) is int and 0 < quantity <= (item.get('quantity') or 0):
            payload['quantity'] = quantity
        elif (followup.get('return_fallback_accepted') is True and choice == 'return'
              and not followup.get('return_quantity_pending')):
            quantity = followup.get('return_quantity', 1 if item.get('quantity') == 1 else None)
            if type(quantity) is int and 0 < quantity <= (item.get('quantity') or 0):
                payload['quantity'] = quantity
    address = _ADDRESS.search(current)
    if address and len(address[0].strip()) <= 500:
        payload['address_candidate_message_id'] = state['message_id']
        payload['address_candidate_quote'] = address[0].strip()
    return payload


def _post(conversation_id, payload):
    import httpx
    from app.config import get_settings
    base = get_settings().order_item_sync_base_url.rstrip('/')
    url = f"{base}/{quote(conversation_id, safe='')}/return-approvals/from-agent"
    with httpx.Client(timeout=3.0) as client:
        response = client.post(url, json=payload)
        response.raise_for_status()
        return response.json()


def _add_prior_address(state, payload):
    context = state.get('service_order_context') or {}
    order_id = (context.get('selected_item') or {}).get('order_id')
    if context.get('status') != 'found' or not order_id or 'address_candidate_quote' in payload:
        return
    import sqlite3
    from app.db import get_db
    try:
        rows = _previous_order_mail(get_db(), state, order_id)
    except sqlite3.Error:
        return
    for row in rows:
        if row['direction'] != '收':
            continue
        address = _ADDRESS.search(current_customer_text(row['body_text'] or ''))
        if address and len(address[0].strip()) <= 500:
            payload['address_candidate_message_id'] = row['message_id']
            payload['address_candidate_quote'] = address[0].strip()
            return

def create_approval(state, post=None):
    payload = build_request(state)
    if payload is None:
        return state
    try:
        if post is None:
            _add_prior_address(state, payload)
        result = (post or _post)(state['conversation_id'], payload)
        if not result.get('request_key'):
            raise ValueError('missing approval identity')
    except Exception as error:
        logger.warning('Automatic return approval unavailable: %s', type(error).__name__)
        return {**state, 'return_approval': {'status': 'unavailable'}}
    return {**state, 'return_approval': {
        key: result.get(key) for key in ('request_key', 'status', 'version')
    }}

