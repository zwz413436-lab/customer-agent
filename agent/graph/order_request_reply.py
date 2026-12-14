import hashlib
import re
import sqlite3

from .business_policy import known_orders
from .service_flow import current_customer_text, observed_symptom_quote, requires_order

ORDER_ONLY = """Hi there,

I'm sorry for the trouble. Could you share your Amazon order number so I can look up your purchase and help with the next step?

Best wishes,
Linda"""

ORDER_WITH_DAMAGE_MEDIA = """Hi there,

I'm sorry about the trouble with your item. Could you send your Amazon order number and a photo or short video showing what's wrong? That'll help me look up your purchase and see what we can do next.

Best wishes,
Linda"""

_OPERATION_QUESTION = re.compile(
    r"\bhow\s+(?:(?:do|can|should|could)\s+(?:i|we)\s+|to\s+)"
    r"(?:use|set|change|program|pair|install|adjust|operate|configure)\b"
    r"|(?:如何|怎么)(?:使用|设置|切换|调色|配对|安装)", re.I,
)
_REPORTED_MODEL = re.compile(r'\bLVT[-_][A-Z0-9-]+\b|\bB0[A-Z0-9]{8}\b', re.I)
_ARRIVAL_DAMAGE = re.compile(
    r"\b(?:arrived damaged|came damaged|physically damaged|cracked|shattered|dented|broken off)\b", re.I,
)
_CUSTOMER_DAMAGE = re.compile(
    r"\b(?:(?:my|our|the|this|both|one of (?:my|our|the))\s+"
    r"(?:[\w-]+\s+){1,6}(?:has|have|had|is|are|was|were|looks?|seems?|arrived|came)\s+"
    r"|(?:it|they)\s+(?:has|have|is|was|were|are|arrived|came)\s+"
    r"|(?:i|we)\s+(?:got|received|found)\s+(?:(?:a|an|the|my|our)\s+)?)$", re.I)
_DAMAGE_SOURCE = re.compile(
    r'\b(?:guide|manual|instructions?|FAQ|listing|product page|training|tutorial|'
    r'example|scenario|demonstration|simulation|video|photo|picture|image|clip)\b', re.I)
_DAMAGE_SOURCE_ADJUNCT = re.compile(r'\b(?:in|from|according to)\s+[^,;.!?]{1,100}', re.I)
_DAMAGE_REPORTED_SPEECH = re.compile(r'\b(?:says?|said|lists?|mentions?|describes?|suggests?)\b', re.I)
_ORDER_ACTION = re.compile(
    r"\b(?:please|could you|can you|would you|(?:i|we) (?:need|want|would like) to)\s+"
    r"(?:please\s+)?cancel\s+(?:(?:my|our|the|this)\s+)?order\b"
    r"|^\s*need to (?:return|exchange)\b(?=\s*[.!?]|\s+(?:the|this|my|these)\b)"
    r"|\b(?:sent|shipped|received|delivered)\s+(?:me\s+)?(?:the\s+)?(?:wrong|incorrect)\s+"
    r"(?:item|product|model|part)\b"
    r"|\b(?:i|we) ordered\b[^.!?]{1,75}\bbut\s+(?:you|they)\s+(?:sent|shipped|delivered)\b"
    r"|\bordered\b[^.!?]{0,165}\b(?:i|we)\s+(?:have not|haven.t|did not|didn.t|never)\s+received\b"
    r"|\b(?:i|we)\s+(?:have not|haven.t|did not|didn.t|never)\s+received\s+(?:my|our|the)\s+(?:order|shipment|package)\b"
    r"|(?:请|能否|我想)(?:取消订单|退换货)", re.I,
)
_REPORTED_MISSING_PART = re.compile(
    r"\b(?:it|the (?:package|kit|box)) (?:is missing|did not include|didn.t include)\b[^.!?]{0,45}"
    r"\b(?:bracket|remote|sensor|photocell|connector|stake|cable|part)\b", re.I,
)
_ASK_TO_SEND_PART = re.compile(
    r"\b(?:(?:could|can|would) you (?:please )?|please )send\s+(?:me |us )?"
    r"(?:one|it|the (?:bracket|remote|sensor|photocell|connector|stake|cable|part))\b", re.I,
)
_CONFIRMED_TRANSFORMER_TEST = re.compile(
    r'\b(?:electrician|technician)\b[^.!?\n]{0,80}\b(?:verify|verified|checked|tested)\b', re.I)
_REPORTED_TRANSFORMER_FAILURE = (
    r'\b(?:he|she|they|the electrician|the technician)\s+confirmed\b[^.!?\n]{0,55}'
    r'\btransformer\b[^.!?\n]{0,40}\b(?:failed|is faulty|does not work)\b')
_REPORTED_GROUP_FAILURE = (
    r'\b(?:\d{1,2}|several|many)\s+(?:of\s+(?:the|my|our)\s+)?(?:\w+\s+){0,2}lights\b'
    r'\s+(?:(?:have|all|just)\s+){0,3}(?:stopped working|went out|do not turn on)\b'
    r'|\b(?:\d{1,2}|several|many)\s+of (?:them|the lights)\s+(?:(?:have|all|just)\s+){0,3}(?:stopped working|went out)\b')
_WORKING_ON_SAME_LINE = (
    r'\b(?:others?|some|remaining lights?)\b[^.!?\n]{0,35}\b(?:on|in) the same (?:line|run|circuit)\b'
    r'\s+(?:are |still )?(?:fine|work(?:ing)? (?:normally|fine))\b')


def _customer_damage_media(source):
    """Bind the media head to its owner, depicted item or attachment action."""
    head = _DAMAGE_SOURCE.search(source)
    if not head or not re.fullmatch(r'video|photo|picture|image|clip', head[0], re.I):
        return False
    before, after = source[:head.start()], source[head.end():]
    # Uploading material does not change who supplied it or what it depicts.
    if re.search(r'\b(?:catalog(?:ue)?|stock|listing|training|example)\b'
                 r'|\b(?:seller|manufacturer|retailer)[- ](?:provided|supplied)\b'
                 r'|\b(?:provided|supplied|published) by (?:the )?(?:seller|manufacturer|retailer)\b', source, re.I):
        return False
    owned = re.search(r'\b(?:my|our)\b', before, re.I)
    if not owned and re.search(r"\b[\w-]+['’]s\b", before, re.I):
        return False
    depicted = re.search(r'\bof\s+(.*?)(?=\b(?:that|which)\b|$)', after, re.I)
    if depicted and re.search(r"\b[\w-]+['’]s\b", depicted[1], re.I):
        return False
    # Attaching a page/training excerpt does not make its depicted damage a
    # customer fact. Its nested source still belongs to that other material.
    if any(_DAMAGE_SOURCE.search(adjunct[0]) for adjunct in _DAMAGE_SOURCE_ADJUNCT.finditer(after)):
        return False
    return bool(owned or re.search(r'\battached\b', before, re.I)
                or re.search(r'\bof\s+(?:my|our)\s+', after, re.I)
                or re.search(r'\b(?:i|we)\s+(?:attached|sent)\b', after, re.I))


def _external_damage_source(clause):
    return any(_DAMAGE_SOURCE.search(adjunct[0]) and not _customer_damage_media(adjunct[0])
               for adjunct in _DAMAGE_SOURCE_ADJUNCT.finditer(clause))


def _damage_clauses(text, customer_report):
    from .case_fact_extractors import customer_words, is_current_clause, _ATTRIBUTED, _CONDITIONAL, _source_sentences

    boundary = r'(?<=[.!?])\s+|[\n;]+' if customer_report else r'(?<=[.!?])\s+|[\n,;]+'
    parents = list(_source_sentences(text)) if customer_report else re.split(boundary, text, flags=re.I)
    for parent in parents:
        if not customer_report:
            yield parent
            continue
        # Conjoined predicates keep the parent's qualification. A new sentence
        # starts an independent assertion; a conjunction does not turn a
        # hypothetical or attributed parent into a customer fact.
        # The shared speaker boundary already handles independent I/we clauses.
        # A damage report also has a possessive subject ("but my light ...").
        # Keep hypothetical and external-example parents governing that subject.
        parts = [parent]
        if ((_ATTRIBUTED.search(customer_words(parent)) or _DAMAGE_REPORTED_SPEECH.search(customer_words(parent)))
                and not _CONDITIONAL.search(customer_words(parent))
                and not _external_damage_source(parent)):
            parts = re.split(r'(?:,\s*|\s+)(?:but|however)[,\s]+(?=(?:i|we|my|our)\b)', parent, flags=re.I)
        for part in parts:
            qualified = True
            for clause in re.split(r'(?:,\s*|\s+)(?:and|but)\s+(?=(?:i|we|my|our|the|this)\b)',
                                   customer_words(part), flags=re.I):
                qualified = qualified and is_current_clause(clause)
                if qualified:
                    yield clause
                qualified = (qualified and not _DAMAGE_REPORTED_SPEECH.search(clause)
                             and not _external_damage_source(clause))


def reported_arrival_damage(text, *, customer_report=False):
    for clause in _damage_clauses(text, customer_report):
        if clause.rstrip().endswith('?'):
            continue
        for damage in _ARRIVAL_DAMAGE.finditer(clause):
            before = clause[:damage.start()]
            if customer_report:
                if re.search(r'\b(?:might|may|could|would|will)\b', before, re.I):
                    continue
                # Bind the damage to its reporting subject and predicate.
                # A preceding aside or trailing time adjunct does not replace either.
                predicate = re.match(r'(arrived|came)\s+', damage[0], re.I)
                observed = before + (predicate[0] if predicate else '')
                direct_verb = (damage[0].lower() in ('cracked', 'shattered') and
                               re.search(r'\b(?:my|our|the|this)\s+[\w-]+(?:\s+[\w-]+){0,3}$', before.strip(), re.I))
                if not (direct_verb or _CUSTOMER_DAMAGE.search(observed)):
                    continue
                # A source must govern this assertion, either as reported
                # speech before the predicate or as its source adjunct.
                if _DAMAGE_REPORTED_SPEECH.search(before):
                    continue
                if _external_damage_source(clause):
                    continue
            if not re.search(r"\b(?:no|not|never|isn.t|wasn.t|didn.t|if|might|may)\b[^,.!?]{0,35}$", before, re.I):
                return True
    return False


def current_purchase_intake(text, *, customer_report=False):
    # A single line break can be mail wrapping. Keep paragraph and quote
    # boundaries so an earlier order description cannot bind to a later report.
    text = current_customer_text(re.sub(r'(?m)^[ \t]*>[^\n]*', '', text))
    paragraphs = re.split(r'\n[^\S\n]*\n', text)
    text = '\n\n'.join(' '.join(paragraph.split()) for paragraph in paragraphs)
    if reported_arrival_damage(text, customer_report=customer_report):
        return True
    if _REPORTED_MISSING_PART.search(text) and _ASK_TO_SEND_PART.search(text):
        return True
    return any(_ORDER_ACTION.search(clause) and not re.search(
        r"^\s*(?:if|unless)\b|\b(?:don.t|do not|not asking to|never)\s+(?:please\s+)?cancel\b", clause, re.I,
    ) for clause in re.split(r'(?<=[.!?])\s+|\n+', text))


def current_technical_question(state):
    from agent.rag.symptom_normalization import normalize_symptoms
    from .human_review import needs_manual_review
    from .service_flow import current_transaction_request

    service = state.get('service_classification') or {}
    needs = set(service.get('knowledge_needs') or ())
    text = current_customer_text(state.get('body_text') or '')
    return bool(
        state.get('intent') == 'A' and service.get('status') == 'ok'
        and service.get('request_purpose') == 'troubleshooting'
        and service.get('customer_feedback') in (None, 'none') and not service.get('step_feedback')
        and needs and needs <= {'product_specification', 'usage_guide'}
        and ('?' in text or '？' in text or _OPERATION_QUESTION.search(text)
             or re.search(r'\b(?:would you have|could you tell me)\b', text, re.I))
        and not state.get('error') and not state.get('deferred')
        and not (state.get('troubleshooting_progress') or {}).get('current')
        and not state.get('service_followup_context')
        and not observed_symptom_quote(text) and not current_purchase_intake(text)
        and not current_transaction_request(text) and not requires_order(state) and not needs_manual_review(state)
        and not normalize_symptoms(text)['observations']
    )


def _has_customer_media(state) -> bool:
    from app.db import get_db

    context = state.get('customer_statement_context') or {}
    message_ids = list(dict.fromkeys(
        value for value in [state.get('message_id'), *context.get('attachment_message_ids', [])] if value
    ))
    if not message_ids:
        return False
    db = get_db()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone():
        return False
    placeholders = ','.join('?' for _ in message_ids)
    return bool(db.execute(f'''
        SELECT 1 FROM attachments WHERE email_id IN ({placeholders})
          AND (mime_type LIKE 'image/%' OR mime_type LIKE 'video/%') LIMIT 1
    ''', message_ids).fetchone())


def _missing_fault_media_for_order_intake(state, text):
    from .diagnostic_followup import _claimed_media
    from .service_flow import _symptom_quote

    qualified = (_CONFIRMED_TRANSFORMER_TEST.search(text) and _symptom_quote(text, [_REPORTED_TRANSFORMER_FAILURE])
                 or _symptom_quote(text, [_REPORTED_GROUP_FAILURE]) and _symptom_quote(text, [_WORKING_ON_SAME_LINE]))
    return bool(qualified and not (state.get('attachments') or _claimed_media(text) or _has_customer_media(state)))


def draft_missing_fault_order(state, reason):
    """Use approved intake evidence for the information the current fault review needs."""
    from agent.rag.intake_evidence import retrieve_intake_evidence
    from .human_review import needs_manual_review
    from .service_flow import current_transaction_request

    service = state.get('service_classification') or {}
    order = state.get('service_order_context') or {}
    current = (state.get('troubleshooting_progress') or {}).get('current') or {}
    text = current_customer_text(state.get('body_text') or '')
    if (state.get('service_flow_mode') not in ('shadow', 'enforce') or state.get('error') or state.get('deferred')
            or not text or service.get('status') != 'ok' or service.get('issue_kind') != 'fault'
            or service.get('request_purpose') not in ('troubleshooting', 'warranty')
            or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or order.get('status') not in (None, 'not_provided') or known_orders(state)
            or current or needs_manual_review(state) or current_transaction_request(text)):
        return None
    if (state.get('business_decision') or {}).get('current_action') in (
            'HANDOFF_HUMAN', 'APPROVE_REFUND', 'APPROVE_REPLACEMENT'):
        return None
    if reason in ('fault_knowledge_unavailable_request_order', 'fault_no_applicable_draft_request_order',
                  'fault_media_intake_product_identity_needed') and not requires_order(state):
        catalog = state.get('service_product_context') or {}
        known_model = catalog.get('status') == 'found' and catalog.get('sku')
        model_text = text + '\n' + (state.get('subject') or '')
        if (known_model or _REPORTED_MODEL.search(model_text) or _OPERATION_QUESTION.search(text)
                or current_technical_question(state)):
            return None
    form = re.fullmatch(r'<shopify-\d+-in@sunvie\.com>', state.get('message_id') or '')
    attached = False
    if form:
        from app.db import get_db
        from .rag_remedy_intake import _shopify_order_attachment

        try:
            attached = _shopify_order_attachment(get_db(), state) or _has_customer_media(state)
        except sqlite3.Error:
            return None
    action = 'request_fault_form_order' if form else 'request_fault_order'
    evidence_state = {**state, 'classified_query_sha256': hashlib.sha256(text.encode()).hexdigest()}
    matches = []
    from .diagnostic_followup import _claimed_media
    missing_media = (reason == 'fault_media_intake_product_identity_needed'
                     and not (state.get('attachments') or _claimed_media(text) or _has_customer_media(state)))
    if not form and (missing_media or reason == 'fault_knowledge_unavailable_request_order'
                     and _missing_fault_media_for_order_intake(state, text)):
        matches = retrieve_intake_evidence(text, {**evidence_state, 'service_intake_action': 'request_fault_order_and_media'})
        if matches and reason == 'fault_knowledge_unavailable_request_order':
            reason = 'fault_knowledge_unavailable_request_order_and_media'
    if not matches:
        matches = retrieve_intake_evidence(text, {**evidence_state, 'service_intake_action': action})
    if not matches:
        return None
    entry = matches[0]
    result = {**(state.get('knowledge_result') or {}), 'intake_evidence': matches}
    fields = [value for value in entry.get('requested_fields', []) if value != 'order number']
    if (not attached and reason == 'fault_policy_requires_order' and service.get('request_purpose') == 'warranty'
          and service.get('marketplace_relay') == 'walmart'):
        from .diagnostic_followup import _claimed_media
        try:
            if not _claimed_media(text) and not _has_customer_media(state):
                fields.append('fault photo or video')
        except sqlite3.Error:
            pass
    prepared = {**state, 'service_stage': 'awaiting_order', 'service_review_reason': reason,
            'service_stage_proposal': {'stage': 'awaiting_order', 'reason': reason},
            'service_followup': {'kind': 'fault_order_intake', 'requires_human_review': attached,
                                 'customer_reply_required': True, 'intake_template_id': entry['record_id'],
                                 'requested_fields': entry.get('requested_fields', ['order number'])},
            'citation_check': {'status': 'not_required', 'reason': reason},
            'knowledge_result': result, 'return_plan': None, 'refund_plan': None,
            'reply_draft': ''}
    from .order_intake import decide, render

    decision = decide(prepared, required=True)
    if decision and attached:
        decision = {**decision, 'attachment_status': 'present_unverified'}
    return render(prepared, decision, reason=reason, extra_fields=fields)



def intake_media_fields(state, *, media_received=None):
    """Retain the existing fault intake fields at the unified entry and save boundary."""
    from .diagnostic_followup import _claimed_media

    body = ' '.join(current_customer_text(state.get('body_text') or '').split())
    classification = state.get('service_classification') or {}
    from .service_flow import _symptom_quote

    described_defect = _symptom_quote(body, [r'\b(?:faulty|defective)\s+(?:LED\s+)?(?:lights?|lamps?|transformer|sensor|connector)\b'])
    reported = reported_arrival_damage(body) or (
        classification.get('issue_kind') == 'fault' and (observed_symptom_quote(body) or described_defect))
    if not reported:
        return []
    if media_received is None:
        media_received = bool(state.get('attachments') or _claimed_media(body) or _has_customer_media(state))
    return [] if media_received else ['photo or short video showing the issue']


def draft_f_order_request(state):
    from .human_review import internal_review, needs_manual_review
    from .order_intake import decide, render

    if state.get('error') or state.get('deferred'):
        return state
    if needs_manual_review(state):
        return internal_review(state)
    decision = decide(state, required=True, intake_only=True)
    if not decision or not current_purchase_intake(state.get('body_text') or '', customer_report=True):
        return internal_review({**state, 'service_review_reason': 'current_order_request_unconfirmed'})
    if decision['action'] != 'request_order':
        reason = ('provided_order_lookup_requires_review' if decision['known_order_ids']
                  else 'provided_order_evidence_requires_review')
        return internal_review({**state, 'order_intake': decision, 'service_review_reason': reason})

    # The attachment list belongs to this input. Database evidence must have the same source.
    mid = state.get('message_id')
    media_received = any(isinstance(item, dict) and item.get('email_id', mid) == mid
                         and str(item.get('mime_type') or '').lower().startswith(('image/', 'video/'))
                         for item in state.get('attachments') or [])
    if not media_received:
        media_received = _has_customer_media({'message_id': mid})
    decision = {**decision, 'attachment_status': 'received' if media_received else 'not_reported',
                'attachment_message_ids': [mid] if mid and media_received else []}
    return render({**state, 'internal_reply_labels': [{'problem': 'needs_order_id', 'action': 'ask_for_order_id'}]},
                  decision, extra_fields=intake_media_fields(state, media_received=media_received))


def _current_original_purchaser_request(state):
    """Preserve only the current selected owner's independently rendered draft."""
    action = state.get('case_progress_action') or {}
    workflow = state.get('workflow_action') or {}
    followup = state.get('service_followup') or {}
    draft = state.get('reply_draft')
    mid = state.get('message_id')
    if (not mid or state.get('service_stage') != 'awaiting_order' or not isinstance(draft, str) or not draft.strip()
            or action.get('owner') != 'case_progress_followup'
            or action.get('action') != 'original_purchase_for_part_request'
            or action.get('source_message_id') != mid or workflow.get('source_message_id') != mid
            or workflow.get('node') != 'service_response' or workflow.get('handler') != 'case_progress'
            or workflow.get('argument') != action or followup.get('kind') != 'case_progress_followup'
            or followup.get('source_message_id') != mid
            or followup.get('requested_fields') != ['original_purchase_order_id']):
        return False
    from .case_progress_action import _fingerprint, _safe
    from .case_progress_followup import plan, render

    progress = state.get('case_progress') or {}
    return bool(_safe(state, progress) and action.get('progress_sha256') == _fingerprint(progress)
                and plan(state) == action and render(state, action).get('reply_draft') == draft)


def apply_order_request_reply(state):
    from .order_intake import decide, render

    if _current_original_purchaser_request(state):
        return state
    if state.get('order_intake') and state.get('service_stage') == 'awaiting_order':
        return state
    followup = state.get('service_followup') or {}
    from .customer_intake_actions import _current_transaction_action

    current_action = _current_transaction_action(state)
    if (current_action and state.get('service_stage') == 'awaiting_order' and state.get('reply_draft')
            and state.get('service_review_reason') == current_action + '_request'
            and followup.get('missing_slot') == 'order'):
        return state
    if followup.get('intake_template_id'):
        return state
    if (state.get('service_stage') == 'awaiting_order' and state.get('reply_draft')
            and state.get('service_review_reason') == followup.get('kind') == 'knowledge_missing_order_id'
            and followup.get('missing_slot') == 'order_id'):
        return state
    if ((state.get('knowledge_result') or {}).get('diagnostics') or {}).get('selected_source') == 'approved_customer_template':
        return state
    if known_orders(state) or state.get('service_review_reason') == 'detached_light_lead_replacement':
        return state

    return render(state, decide(state, required=True),
                  reason=state.get('service_review_reason') or 'unified_order_required',
                  extra_fields=intake_media_fields(state))
