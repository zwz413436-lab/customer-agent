"""Verify the final customer draft against current case facts before saving it."""

import re

from .human_review import internal_review
from .order_identifiers import extract_order_ids, subject_order_ids
from .service_flow import current_customer_text


_ORDER_REQUEST = re.compile(
    r"\b(?:(?:could|can|would) you (?:please )?|please )"
    r"(?:share|provide|send|give)(?: (?:us|me))? (?:your|the) "
    r"(?:amazon |walmart |shopify )?order (?:number|id)\b"
    r"|(?:请|能否|麻烦)(?:您)?(?:再|重新)?(?:提供|发送|告知)(?:一下)?(?:您的)?订单号", re.I,
)
_NEW_CASE = re.compile(
    r'\b(?:another|different|new|second)\s+(?:(?:amazon|walmart|shopify)\s+)?'
    r'(?:order|issue|product|item|transformer|unit|controller|remote|sensor|fixture|lights?)\b'
    r'|(?:另一个|另一笔|另一台|新的)(?:订单|问题|商品|变压器|灯具)', re.I,
)
_QUANTITY_REQUEST = re.compile(
    r'\bhow many (?:lights?|items?|fixtures?|bulbs?|units?) (?:are|were) (?:currently )?(?:affected|faulty|defective|not working)\b'
    r'|(?:请问|请告知|能否确认)(?:目前|现在)?有多少(?:盏|个|只)(?:灯)?(?:受影响|不亮|坏了)', re.I,
)
_GENERIC_ISSUE_REQUEST = re.compile(
    r'\b(?:could|can|would) you (?:please )?tell us (?:a little )?more about what you need help with\b'
    r'|请(?:您)?告诉我们(?:具体|遇到了什么)问题', re.I,
)
_RESET_REQUEST = re.compile(
    r'\b(?:please |could you (?:please )?|we recommend (?:that )?you )'
    r'(?:restore\b[^.!?\n]{0,55}\bfactory settings|(?:perform|try) (?:a )?factory reset|factory[- ]reset)\b', re.I,
)
_CITATION = re.compile(r'\[(\d+)\]')
_FIRM_REMEDY = re.compile(
    r"\bwe(?: will|['’]ll)\s+(?:refund\s+(?:you|the|your|\$)"
    r"|(?:issue|process|send|arrange)\s+[^.!?\n]{0,35}\b(?:refund|replacement)\b"
    r"(?!\s+(?:request|claim|instructions?|options?|status|review|case|policy|details?|inquiry|information|link)\b)"
    r"|approve\s+[^.!?\n]{0,35}\b(?:refund|replacement)\b"
    r"|ship\s+[^.!?\n]{0,35}\b(?:replacement|new (?:item|unit|light))\b)"
    r"|\byour (?:replacement|refund) will be (?:shipped|sent|issued|processed|approved)\b"
    r"|(?:我们|我)(?:会|将|一定)(?:为您|给您)?(?:退款|补发|发出换新件)", re.I,
)
_REMEDY_CONDITION = re.compile(r'\b(?:if|once|after|provided that|subject to)\b|(?:如果|若|核实后|审核通过后)', re.I)

_REVIEW = {
    'draft_operation_unverified': '使用同案履约记录核对是否已实际办理。',
    'draft_tracking_unverified': '核对运单对应的原始订单或补发记录，再向客户说明物流进度。',
    'replacement_fulfillment_unverified': '缺少独立的补发履约记录，请人工核对补发状态及其运单。',
    'draft_return_path_unverified': '核对该订单允许的退货入口、标签或地址。',
    'draft_reasks_known_order': '沿用当前可关联的订单号，核对查询结果或具体商品。',
    'draft_requests_order_for_technical_question': '核对当前规格或使用问题所需的型号和适用资料。',
    'draft_reasks_affected_quantity': '沿用已记录的故障数量，核对受影响的商品和后续处理。',
    'draft_reasks_described_issue': '承接当前来信或已关联的同案故障描述，只核对影响下一步的信息。',
    'draft_repeats_reported_reset': '承接客户已报告的复位结果，核对下一步。',
    'draft_citation_unverified': '核对草稿事实与对应来源、型号及适用条件。',
    'draft_remedy_promise_unverified': '核对同案订单、适用政策和履约授权。',
}


def _slot_fact(state, group, name):
    from .case_fact_projection import canonical_present,bound,valid_view
    if canonical_present(state):
        if not bound(state) or state.get('fault_slot_pilot') and not valid_view(state):
            return None
        facts=state['case_progress']['facts']
        if group=='quantity':
            return (facts.get({'affected':'affected_quantity','purchased':'purchased_quantity','requested':'requested_quantity'}.get(name)) or {}).get('value')
        if group=='object' and name=='order':
            if facts.get('verified_order'):
                return facts['verified_order']['value']
            orders=(facts.get('order_ids') or {}).get('value') or []
            return orders[0] if len(orders)==1 else None
        return None
    slots = state.get('fault_slot_pilot') or {}
    fact = (slots.get(group) or {}).get(name) or {}
    mid = state.get('message_id')
    if (slots.get('version') == 1 and mid and fact.get('state') in ('reported', 'verified')
            and mid in (fact.get('source_message_id'), (slots.get('progress') or {}).get('source_message_id'))):
        return fact.get('value')
    return None


def _known_order(state, body):
    from .case_fact_projection import canonical_present
    if canonical_present(state):
        from .business_policy import known_orders
        return len(known_orders(state))==1
    visible = re.sub(r'https?://\S+', '', body, flags=re.I)
    body_ids = set(extract_order_ids(visible))
    if _NEW_CASE.search(visible):
        return len(body_ids) == 1
    subject_ids = set(subject_order_ids(state.get('subject')))
    reported = _slot_fact(state, 'object', 'order')
    context = state.get('service_order_context') or {}
    items = [context.get('selected_item') or {}, *(context.get('items') or [])]
    looked_up = {item['order_id'] for item in items if item.get('order_id')} if context.get('status') in ('found', 'ambiguous') else set()
    references = body_ids | subject_ids | looked_up
    if reported:
        references.add(reported)
    return len(references) == 1


def _citation_problem(state, draft):
    cited = {int(number) for number in _CITATION.findall(draft)}
    if not cited:
        return False
    status = (state.get('citation_check') or {}).get('status')
    if status in ('invalid', 'unsupported'):
        return True
    evidence = (state.get('knowledge_result') or {}).get('evidence') or []
    if not evidence:
        return status == 'ok'
    quoted = {row.get('citation_number', index): row for index, row in enumerate(evidence, 1)}
    if any(ref not in quoted or quoted[ref].get('authority') == 'historical_case'
           or quoted[ref].get('scope_status') in ('unconfirmed', 'mismatch', 'rejected') for ref in cited):
        return True
    classification = state.get('service_classification') or {}
    if classification.get('issue_kind') == 'fault' or classification.get('request_purpose') == 'installation_usage':
        order = state.get('service_order_context') or {}
        product = state.get('service_product_context') or {}
        active_skus = {sku.casefold() for sku in (
            (order.get('selected_item') or {}).get('sku') if order.get('status') == 'found' else None,
            product.get('sku') if product.get('status') == 'found' else None,
        ) if sku}
        if len(active_skus) == 1:
            for ref in cited:
                row = quoted[ref]
                manual_sku = (row.get('locator') or {}).get('sku')
                if row.get('authority') == 'verified_product_manual' and manual_sku and manual_sku.casefold() not in active_skus:
                    return True
    from agent.rag.service_knowledge import validate_citations

    return validate_citations(draft, evidence)['status'] in ('invalid', 'unsupported')


def _firm_remedy(draft):
    for clause in re.split(r'(?<=[.!?。！？])\s+|\n', draft):
        if _FIRM_REMEDY.search(clause) and not _REMEDY_CONDITION.search(clause):
            return True
    return False


def _known_issue(state, body):
    from .service_flow import observed_symptom_quote, remote_control_failure_quote

    if observed_symptom_quote(body) or remote_control_failure_quote(body):
        return True
    linked = state.get('customer_statement_context') or {}
    source = linked.get('source_message_id')
    if (not _NEW_CASE.search(body) and linked.get('verification') == 'customer_reported'
            and source and source != state.get('message_id')
            and linked.get('current_message_id') == state.get('message_id')):
        text = current_customer_text(linked.get('customer_message') or '')
        return bool(observed_symptom_quote(text) or remote_control_failure_quote(text))
    return False


def _specific_order_request(state, draft):
    from .knowledge_gap_reply import draft_for_missing_detail

    followup = state.get('service_followup') or {}
    slot = followup.get('missing_slot')
    if (slot not in ('order_id', 'light_order_id')
            or state.get('service_review_reason') != followup.get('kind')
            or followup.get('kind') != 'knowledge_missing_' + slot):
        return False
    rebuilt = draft_for_missing_detail({**state, 'service_followup': {}})
    return bool(rebuilt and rebuilt['reply_draft'] == draft)


def _manual_requires_product_identity(state):
    manual = state.get('manual_reply') or {}
    return (manual.get('status') == 'confirm_model' and manual.get('catalog_status') == 'available'
            and state.get('service_stage') == 'clarifying_product'
            and (state.get('service_stage_proposal') or {}).get('reason') == 'manual_confirm_model'
            and 'product' in ((state.get('service_classification') or {}).get('missing_slots') or []))


def _draft_checks(state, draft):
    from .diagnostic_followup import _reported_actions
    from .order_request_reply import current_technical_question
    from .service_flow import requires_order

    body = current_customer_text(state.get('body_text') or '')
    rules = []
    if _ORDER_REQUEST.search(draft) and not _specific_order_request(state, draft):
        if _known_order(state, body):
            rules.append('draft_reasks_known_order')
        elif not _manual_requires_product_identity(state) and (current_technical_question(state) or (
            (state.get('service_classification') or {}).get('request_purpose') in ('product_question', 'installation_usage')
            and state.get('intent') == 'A' and not requires_order(state)
        )):
            rules.append('draft_requests_order_for_technical_question')
    if _QUANTITY_REQUEST.search(draft):
        from agent.rag.fault_intake_fields import reported_affected_light_count

        quantity = _slot_fact(state, 'quantity', 'affected')
        if (type(quantity) is int and quantity > 0) or reported_affected_light_count(body) is not None:
            rules.append('draft_reasks_affected_quantity')
    if _GENERIC_ISSUE_REQUEST.search(draft) and _known_issue(state, body):
        rules.append('draft_reasks_described_issue')
    if (_RESET_REQUEST.search(draft) and not _NEW_CASE.search(body)
            and any(action['kind'] == 'factory_reset' for action in _reported_actions(body))):
        rules.append('draft_repeats_reported_reset')
    if _citation_problem(state, draft):
        rules.append('draft_citation_unverified')
    if _firm_remedy(draft):
        rules.append('draft_remedy_promise_unverified')
    return rules


def check_before_save(state, *, claim_error=None):
    draft = state.get('reply_draft')
    if not isinstance(draft, str) or not draft.strip():
        return state
    rules = [claim_error] if claim_error else []
    if not state.get('error') and not state.get('deferred'):
        rules.extend(_draft_checks(state, draft))
    elif not rules:
        return state
    result = {**state, 'reply_checks': {'version': 1, 'status': 'held' if rules else 'passed', 'rules': rules}}
    if not rules:
        return result
    result = internal_review({**result, 'service_review_reason': rules[0],
        'service_followup': {'kind': 'draft_checks_review'},
        'suggested_actions_zh': [_REVIEW[rule] for rule in rules]})
    if claim_error:
        result['error'] = claim_error
    decision = result.get('business_decision') or {}
    if decision.get('status') != 'active':
        return result
    from .business_action_plan import align_presentation

    return align_presentation({**result, 'business_decision': {**decision, 'current_action': 'HANDOFF_HUMAN',
        'reason': rules[0], 'stage': 'manual_review', 'allowed_next_node': 'service_response',
        'allow_advisors': False, 'order_need_now': False}})
