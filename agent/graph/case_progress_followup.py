"""Carry bounded follow-up facts to the next collection or explanation step.

This owner consumes the shared snapshot, never rescans email history and never
creates fulfillment, refund, return-label or new discount authorization.
"""
import re
import sqlite3

from .case_progress_action import _fingerprint, _safe


_REDIRECT = re.compile(
    r'\b(?:refund|cancel|chargeback|instead|different (?:order|product)|please (?:wait|pause|hold|stop)|'
    r'(?:where|how)\b[^.!?\n]{0,40}(?:buy|purchase|pay)|'
    r'(?:want|like|need) to (?:buy|purchase)|'
    r'(?:do not|don.t) want\b[^.!?\n]{0,35}\b(?:send|ship|proceed)|'
    r'help\b[^.!?\n]{0,30}\b(?:configure|program|install)|'
    r'(?:send|provide|share)\b[^.!?\n]{0,45}(?:manual|instructions?|diagram))\b', re.I)


def _observed(text, pattern):
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        found = re.search(pattern, clause, re.I)
        if found and not re.search(r'\b(?:if|unless|whether|never|no|not|did not|didn.t)\b', clause[:found.start()], re.I):
            return True
    return False


def _sent(progress):
    return [item for item in progress.get('sent_history') or []
            if item.get('verification') == 'delivered_support_message' and item.get('delivery_proof')]


def _base(state, action, missing, refs):
    return {'owner': 'case_progress_followup', 'action': action,
            'source_message_id': state.get('message_id'),
            'progress_sha256': _fingerprint(state['case_progress']), 'missing_fields': missing,
            'source_refs': [{'source_message_id': state.get('message_id'), 'verification': 'customer_reported',
                             'quote': state['case_progress']['current_customer_message']}, *refs],
            'financial_execution_authorized': False,
            'remaining_authorization_gaps': ['next_step_requires_existing_owner_review']}


def _media(text, progress):
    return (any(item.get('kind') == 'current_attachment_present' for item in progress.get('events') or [])
            or _observed(text, r'\b(?:attached|included|sent)\s+(?:(?:a|the|some|clear)\s+)*(?:photos?|pictures?|images?)\b'))


def _corrective_policy(state, text, relevant, *, receipt_asserted):
    from app.db import get_db
    from agent.rag.request_runtime import record_source_execution
    from .case_progress_action import _changed_item_or_quantity
    from .return_pdf_policy import _case_kind, matched_pdf_rule

    result = {'policy_evidence': None, 'conditional_corrective_replacement': False, 'specific_gaps': [],
              'policy_execution': {'source': 'return_pdf_policy_rule', 'executed': False, 'reason': 'receipt_not_asserted'}}
    if not receipt_asserted:
        result['specific_gaps'] = ['wrong_item_receipt_observation_missing']
        return result
    # The exact observed mismatch above is normalized only for the native
    # rule matcher. This type marker is never persisted as a customer quote.
    # Preserve actual text/recovered facts so buyer-error exclusions still run.
    lookup = {**state, 'body_text': text + '\nI received the wrong item.',
              'service_classification': {'status': 'ok', 'issue_kind': 'wrong_item'}}
    if _case_kind(lookup) != 'wrong_item':
        result['policy_execution']['reason'] = 'current_wrong_item_not_applicable'
        result['specific_gaps'] = ['wrong_item_corrective_policy_not_found']
        return result
    record_source_execution('return_pdf_policy_rule', True, 'sql_policy_lookup_started')
    try:
        rule = matched_pdf_rule(get_db(), lookup)
    except (sqlite3.Error, OSError, ValueError):
        rule = None
    entry = (rule or {}).get('evidence')
    result['policy_execution'] = {'source': 'return_pdf_policy_rule', 'executed': True,
                                 'reason': 'verified' if entry else 'not_found_or_inapplicable'}
    record_source_execution('return_pdf_policy_rule', True, result['policy_execution']['reason'])
    if not entry:
        result['specific_gaps'] = ['wrong_item_corrective_policy_not_found']
        return result
    if (entry.get('source_type') != 'return_pdf_policy_rule' or entry.get('scope_status') != 'verified'
            or entry.get('authority') != 'internal_after_sales_policy'
            or (entry.get('locator') or {}).get('file') != '售后处理措施的规定.pdf'
            or not re.fullmatch(r'[a-f0-9]{64}', str(entry.get('version') or ''))):
        result['specific_gaps'] = ['wrong_item_corrective_policy_source_unverified']
        return result
    knowledge = state.get('knowledge_result') or {}
    existing = [*(knowledge.get('evidence') or []), *(knowledge.get('policy_evidence') or []), *(state.get('rag_evidence') or [])]
    same = next((row for row in existing if row.get('evidence_id') == entry['evidence_id']), None)
    number = (same or {}).get('citation_number') or (max((row.get('citation_number') or 0 for row in existing), default=0) + 1)
    result['policy_evidence'] = {**entry, 'citation_number': number}
    quote = entry.get('supported_quote') or ''
    if (not re.search(r'(?:^|[。；;\n])确认实际收到的商品与订单商品不符并核实原因后[，,]', quote)
            or not re.search(r'(?:^|[。；;，,\n])客户要求补发时走线下补发(?:[。；;\n]|$)', quote)
            or '不适用于客户自行买错' not in quote):
        result['specific_gaps'] = ['wrong_item_corrective_replacement_condition_missing']
        return result
    ids = {row['source_message_id'] for row in relevant}
    offer = next((row for row in reversed(state['case_progress'].get('commitments') or [])
                  if row.get('kind') == 'replacement_offer' and row.get('source_message_id') in ids
                  and row.get('verification') == 'delivered_support_message' and row.get('delivery_proof')), None)
    if not offer:
        result['specific_gaps'] = ['original_replacement_commitment_not_verified']
    elif _changed_item_or_quantity(text, offer):
        result['specific_gaps'] = ['corrective_item_or_quantity_changed']
    elif not re.search(r'\b(?:send|ship|resend|replace)\b[^.!?\n]{0,85}\b(?:sensor|photocell|replacement|matching|matches)\b', text, re.I):
        result['specific_gaps'] = ['corrective_replacement_choice_missing']
    else:
        result['conditional_corrective_replacement'] = True
    return result


def _wrong_fulfillment(state, text):
    progress = state['case_progress']
    wrong_part = _observed(text, r'\b(?:received|got|you (?:have )?sent)\b[^.!?\n]{0,120}'
                                r'\bextension cord\s+not the (?:sensor|photocell)\b')
    wrong_style = _observed(text, r'\bwrong style\b') and re.search(r'\breplacement\b', text, re.I)
    if not (wrong_part or wrong_style):
        return None
    target = r'\b(?:photocell|sensor)\b' if wrong_part else r'\b(?:lights?|fixtures?)\b'
    relevant = [item for item in _sent(progress) if re.search(target, item.get('quote') or '', re.I)
                and re.search(r'\b(?:replacement|send|ship)\b', item.get('quote') or '', re.I)]
    if not relevant:
        return None
    media = _media(text, progress)
    label = 'packaging_barcode' if wrong_part else 'shipping_label'
    phrase = r'\b(?:packaging )?barcode\b' if wrong_part else r'\b(?:shipping|package|parcel) label\b'
    documented = (media and _observed(text, phrase)
                  and not re.search(phrase + r'[^.!?\n]{0,25}\bnot\b', text, re.I))
    missing = ([] if documented else [label + '_if_not_in_existing_media']) if media else ['received_item_photo', label + '_photo']
    correction = _corrective_policy(state, text, relevant, receipt_asserted=bool(wrong_part or
        _observed(text, r'\b(?:received|got|opened (?:the )?box)\b')))
    return {**_base(state, 'wrong_part_package_review' if wrong_part else 'wrong_style_package_review', missing, [relevant[-1]]),
            **correction, 'existing_media_reported': media,
            'return_label_requested': bool(re.search(r'\breturn label\b', text, re.I))}


def _purchase_for_part(state, text):
    progress = state['case_progress']
    if (state.get('order_ids') or (progress.get('slots') or {}).get('order_ids')
            or (state.get('service_order_context') or {}).get('status') == 'found'
            or (state.get('service_classification') or {}).get('request_purpose') in ('purchase', 'product_question', 'order_shipping')):
        return None
    if (not _observed(text, r'\bbolts?\s+(?:are\s+)?(?:breaking|broken|broke)\b')
            or not re.search(r'\b(?:send|replace|replacement)\b', text, re.I)):
        return None
    # A short new-subject message may lack a verified link to an earlier gift
    # thread. Ask the original purchaser without asserting who that person is.
    return _base(state, 'original_purchase_for_part_request', ['original_purchase_order_id'], [])


def _discount_scope(state, text):
    if not re.search(r'\b(?:does not|doesn.t|not|no (?:where )?close|nowhere close|wrong)\b'
                     r'[^.!?\n]{0,55}\b(?:style|operation|match)\b', text, re.I):
        return None
    for item in reversed(_sent(state['case_progress'])):
        quote = item.get('quote') or ''
        if not re.search(r'\b(?:discount|offer|coupon|promotion)\b', quote, re.I):
            continue
        # A later offer supersedes old conditions; do not search past it for
        # a convenient older limit or percentage.
        offers = [match for clause in re.split(r'[.!?\n]+', quote)
                  if (match := re.fullmatch(
                      r'\s*(?:If this item meets your needs,\s*)?We\s+'
                      r'(?:can|will|would be happy to)\s+(?:apply|offer|provide)\s+'
                      r'(?:a\s+)?(\d{1,2})\s*%\s*discount(?:\s+for you)?\s*', clause, re.I))]
        if (len(offers) != 1 or not re.search(r'\bnot sold in our store\b', quote, re.I)
                or not re.search(r'\bcannot offer a discount\b', quote, re.I)
                or re.search(r'\b(?:withdrawn|revoked|cancelled|canceled|no longer available)\b', quote, re.I)):
            return None
        rate = offers[0]
        if (current_rates := set(re.findall(r'\b(\d{1,2})\s*%', text))) and current_rates != {rate[1]}:
            return None
        return {**_base(state, 'existing_store_discount_scope', ['eligible_store_product_selection'], [item]),
                'communicated_discount_percent': int(rate[1])}
    return None


def plan(state):
    progress = state.get('case_progress') or {}
    if not _safe(state, progress) or progress.get('phase') == 'customer_reported_resolved':
        return None
    text = progress['current_customer_message']
    if _REDIRECT.search(text):
        return None
    return _wrong_fulfillment(state, text) or _purchase_for_part(state, text) or _discount_scope(state, text)


def render(state, decision):
    from .human_review import internal_review

    progress = state.get('case_progress') or {}
    if (not decision or not _safe(state, progress)
            or decision.get('source_message_id') != state.get('message_id')
            or decision.get('progress_sha256') != _fingerprint(progress) or plan(state) != decision):
        return internal_review({**state, 'service_review_reason': 'case_progress_action_context_changed'})
    action, missing = decision['action'], decision['missing_fields']
    extra = {}
    if action in ('wrong_part_package_review', 'wrong_style_package_review'):
        field = 'packaging barcode' if action == 'wrong_part_package_review' else 'package shipping label'
        text = 'I’m sorry the replacement you received does not match the item expected. '
        if decision['existing_media_reported']:
            text += 'Our support team needs to review the material already provided. '
            if missing:
                text += f'If a clear {field} is not visible there, please share a photo of that {field} so we can identify the package. '
        else:
            text += f'Please share photos of the item received and its {field} so our support team can identify the package. '
        entry = decision.get('policy_evidence')
        corrective = decision.get('conditional_corrective_replacement') is True
        if corrective:
            text += ('Once we verify the received item against your original order and confirm a seller shipping error '
                     'and its cause, including any batch discrepancy, we can arrange the matching replacement you requested '
                     f'under the same case [{entry["citation_number"]}].')
        else:
            text += 'The shipping discrepancy needs to be checked before deciding the next step.'
        knowledge = state.get('knowledge_result') or {}
        diagnostics = knowledge.get('diagnostics') or {}
        extra['knowledge_result'] = {**knowledge, 'status': 'found' if entry else knowledge.get('status') or 'not_found',
            'policy_evidence': [*(knowledge.get('policy_evidence') or []), *([entry] if entry else [])],
            'diagnostics': {**diagnostics, 'source_executions': [*(diagnostics.get('source_executions') or []), decision['policy_execution']]}}
        if corrective:
            extra['rag_evidence'] = [*(state.get('rag_evidence') or []), {**entry, 'used_in_context': True}]
        if decision['return_label_requested']:
            text += ' Your request for a return label will be reviewed with the same case.'
        stage, purpose = 'evaluating_measures', 'return_refund'
    elif action == 'original_purchase_for_part_request':
        text = ('I’m sorry about the broken bolts. To verify the original purchase and review the part request, '
                'could you ask the person who placed the original order for the order number, or share it directly if you already have it?')
        stage, purpose = 'awaiting_order', 'warranty'
    else:
        rate = decision['communicated_discount_percent']
        text = (f'The previously discussed {rate}% discount was tied to the eligible item offered by our store. '
                'A SUNVIE brand name or an Amazon listing alone does not establish that the seller is our store. '
                'I understand the suggested light does not meet your style and operating needs. '
                'Please select a suitable product from our store and share its listing so we can check whether the existing offer applies.')
        stage, purpose = 'knowledge_reply', 'purchase'
    reason = 'case_progress_' + action
    return {**state, **extra, 'case_progress_action': decision, 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': 'case_progress_followup', 'source_message_id': state.get('message_id'),
                'requested_fields': missing, 'source_refs': decision['source_refs'], 'request_purpose': purpose,
                'specific_gaps': decision.get('specific_gaps') or [],
                'requires_human_review': True, 'customer_reply_required': bool(missing),
                'financial_execution_authorized': False},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear Customer,\n\n{text}\n\nBest regards,\nLinda\nSUNVIE Support Team'}
