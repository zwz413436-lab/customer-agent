"""Draft clarification from the current customer's own observations."""

import re

from .service_flow import current_customer_text, current_manual_review_quote, current_transaction_request

REVIEW_KIND = 'reported_scene_clarification'

_CONDITIONAL_SMOKE = re.compile(
    r'if (?:it|the (?:transformer|unit|equipment)) (?:ever )?(?:starts? smoking|begins? to smoke)'
    r'\s*,?\s*what should (?:i|we) do\s*\?', re.I)
_EQUIPMENT = re.compile(r'\btransformer\b|\bLVT[-_]', re.I)
_SINGLE_DIM_LIGHT = re.compile(
    r'\b(?:one|a single) (?:path )?(?:light|lamp|fixture) (?:that )?'
    r'(?:(?:has gone|has become|became|went) dim\b|is dimmer than (?:the )?others\b)', re.I)

_ALL_LIGHTS_DIM = re.compile(
    r"\b(?:all (?:of )?(?:the |my )?|every )(?:lights?|lamps?|fixtures?) "
    r"(?:(?:have|has) (?:become|gone)|became|went|(?:are|is) now) dim\b", re.I)
_NEGATED_GROUP = re.compile(r"\b(?:not|only some of)\s+all\b", re.I)

_LIGHT_APP = re.compile(
    r'\bapp\b[^.!?]{0,50}\b(?:control|change|operate|connect)\b[^.!?]{0,30}\blights?\b', re.I,
)
_INDIVIDUAL_LIGHT_CONTROL = re.compile(
    r'\b(?:how|steps?)\b[^.!?]{0,55}\bcontrol\b[^.!?]{0,45}\blights?\s+individually\b', re.I,
)
_GIVEN_MODEL = re.compile(
    r'\bmodel(?:\s+(?:number|no\.?))?\s*(?:is\s+|[:#]\s*)?'
    r'(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{2,}\b'
    r'|\b(?:B0[A-Z0-9]{8}|KT[-\s]*[A-Z]+\d+[A-Z]*)\b', re.I,
)


def draft_for_missing_detail(state):
    """After an empty lookup, request only information that changes the next action."""
    from .business_policy import known_orders
    from .human_review import needs_manual_review
    from .service_flow import requires_order

    service = state.get('service_classification') or {}
    if (state.get('intent') not in ('A', 'F') or state.get('error') or state.get('deferred')
            or service.get('status') != 'ok' or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or state.get('service_followup') or (state.get('troubleshooting_progress') or {}).get('current')
            or needs_manual_review(state)):
        return None
    text = ' '.join(current_customer_text(state.get('body_text') or '').split())
    if not text or current_manual_review_quote(text):
        return None

    order = state.get('service_order_context') or {}
    if not known_orders(state) and order.get('status') in (None, 'not_provided'):
        from .order_intake import decide, render

        decision = decide(state, intake_only=True)
        if decision and decision['action'] == 'request_order' and decision['goal'] in (
                'add_order_item', 'remove_order_item', 'resend_part', 'warranty'):
            prepared = _detail_reply(state, 'awaiting_order', 'order_id', '')
            return render(prepared, decision, reason='knowledge_missing_order_id')

    if service.get('request_purpose') != 'product_question' or requires_order(state):
        return None
    item = order.get('selected_item') or {}
    sku = item.get('sku') or ''
    catalog = state.get('service_product_context') or {}
    catalog_sku = catalog.get('sku') if catalog.get('status') == 'found' else ''
    if (_LIGHT_APP.search(text) and order.get('status') == 'found' and (not catalog_sku or catalog_sku == sku)
            and (sku.startswith('LVT-') or re.search(r'\btransformer\b', item.get('name') or '', re.I))):
        return _detail_reply(state, 'clarifying_product', 'light_order_id',
            'The order information you shared identifies the transformer. Could you send the order number for the lights so we can check which app controls them?')

    if (not sku and catalog.get('status') != 'found' and _INDIVIDUAL_LIGHT_CONTROL.search(text)
            and not _GIVEN_MODEL.search(text)):
        return _detail_reply(state, 'clarifying_product', 'product_model',
            'Could you share the model number of the lighting kit so we can check how to control the lights individually?')
    return None


def _detail_reply(state, stage, slot, message):
    reason = 'knowledge_missing_' + slot
    name = state.get('customer_name') or 'Customer'
    return {
        **state, 'intent': 'A', 'service_stage': stage, 'service_review_reason': reason,
        'service_stage_proposal': {'stage': stage, 'reason': reason},
        'service_followup': {'kind': reason, 'missing_slot': slot,
                             'requires_human_review': False, 'customer_reply_required': True},
        'citation_check': {'status': 'not_required', 'reason': reason},
        'refund_plan': None, 'return_plan': None,
        'reply_draft': f'Dear {name},\n\n{message}\n\nBest regards,\nLinda',
    }


def draft_for_reported_scene(state):
    service = state.get('service_classification') or {}
    if (state.get('intent') != 'A' or state.get('error') or state.get('deferred')
            or service.get('status') != 'ok'
            or service.get('request_purpose') not in ('product_question', 'troubleshooting')
            or service.get('customer_feedback') in ('working', 'refused', 'unable')):
        return None

    body = state.get('body_text') or ''
    if current_manual_review_quote(body) or current_transaction_request(body):
        return None
    text = re.sub(r'"[^"\n]*"|“[^”\n]*”', '', current_customer_text(body))
    sentences = re.split(r'(?<=[.!?])\s+|\n+', text)
    assertions = ' '.join(sentence for sentence in sentences
                          if '?' not in sentence and not re.search(
                              r'^\s*(?:if\b|suppose\b)|\b(?:manual says|you wrote)\b', sentence, re.I))
    if re.search(r'\b(?:now|again) working normally\b|\b(?:resolved|fixed) (?:it|the issue)\b', assertions, re.I):
        return None
    elif (_EQUIPMENT.search(assertions) and _ALL_LIGHTS_DIM.search(assertions)
          and not _NEGATED_GROUP.search(assertions)):
        reason = 'all_lights_dim_needs_clarification'
        stage = 'clarifying_issue'
        message = ('You mentioned that all the lights have become dimmer. Did they become dimmer '
                   'at the same time, or did the change happen gradually? Please also let us know '
                   'whether anything in the lighting setup changed before you noticed it. '
                   'That will help us review what could be affecting the group.')
        followup = {'kind': REVIEW_KIND, 'requires_human_review': False, 'customer_reply_required': True}
    elif _SINGLE_DIM_LIGHT.search(assertions):
        reason = 'single_dim_light_needs_clarification'
        stage = 'clarifying_issue'
        message = ('You mentioned that one light has become dimmer. Could you share the fixture model '
                   'if available, and tell us whether it became dim suddenly or gradually? '
                   'That will help us review the affected light separately.')
        followup = {'kind': REVIEW_KIND, 'requires_human_review': False, 'customer_reply_required': True}
    elif (_EQUIPMENT.search(assertions)
          and re.search(r'\b(?:can|works?)\b[^.!?]{0,65}\bmanually\b', assertions, re.I)
          and re.search(r"\bnone of the timer functions work\b|\btimer (?:does not|doesn't) work\b", assertions, re.I)
          and re.search(r"\b(?:do not|don't|does not|doesn't) turn on at dusk\b", assertions, re.I)):
        reason = 'automatic_modes_need_clarification'
        stage = 'clarifying_issue'
        message = ('You mentioned that manual control works, while the timer and automatic dusk operation '
                   'do not. Could you tell us which mode you selected and what the mode indicator showed, '
                   'if anything? We need that information before determining whether any part needs replacement.')
        followup = {'kind': REVIEW_KIND, 'requires_human_review': False, 'customer_reply_required': True}
    else:
        return None

    name = state.get('customer_name') or 'Customer'
    return {
        **state, 'service_stage': stage, 'service_review_reason': reason,
        'service_stage_proposal': {'stage': stage, 'reason': reason},
        'service_followup': followup, 'refund_plan': None, 'return_plan': None,
        'citation_check': {'status': 'not_required', 'reason': reason},
        'reply_draft': f'Dear {name},\n\n{message}\n\nBest regards,\nSUNVIE Support Team',
    }
