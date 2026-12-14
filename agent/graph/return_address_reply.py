"""Render the address fields for a verified return or replacement step."""

import logging
from pathlib import Path
import re

from .business_policy import known_orders


TEMPLATE_ID = 'm2-000103'
_FIELD = re.compile(r'^\s*[-•]\s*(recipient name|shipping address|phone number)\b', re.I | re.M)
_FIELDS = ('Recipient name', 'Shipping address', 'Phone number')
logger = logging.getLogger(__name__)


def _unverified_intake_shipment(source):
    """Address collection is not authorization to dispatch physical goods."""
    from .reply_guard import _firm_remedy
    if _firm_remedy(source):
        return True
    replacement = r'(?:(?:a|the|your|our)\s+)?(?:warranty\s+)?replacement(?:\s+(?:request|claim|shipment))?'
    reviewed = r'(?:\s+(?:after|following)\s+(?:(?:a|the)\s+)?review)?'
    positive_condition = (
        rf'(?:{replacement}\s+(?:is|has been|gets)\s+approved{reviewed}'
        rf'|approval\s+of\s+{replacement}'
        rf'|eligibility\s+for\s+{replacement}\s+(?:is|has been)\s+(?:verified|confirmed){reviewed}'
        rf'|(?:your|the|our)\s+(?:product|item|case)\s+qualifies\s+for\s+{replacement}'
        rf'|(?:you\s+are|(?:your|the|our)\s+(?:product|item|case)\s+is)\s+eligible\s+for\s+{replacement}'
        rf'|we\s+(?:approve|authorize)\s+{replacement}{reviewed})'
    )
    branches = re.split(r'(?<=[.!?])\s+|[\n;]+|(?:,\s*|\s+)(?:but|however|otherwise)\b[:,\s]*', source, flags=re.I)
    for branch in branches:
        shipments = list(re.finditer(r"\bwe(?: will|['’]ll)\s+(?:ship|dispatch|send out)\b"
            r"|\bwe(?: will|['’]ll)\s+send\b(?:(?!\bwe(?: will|['’]ll)\b)[^;.!?]){0,40}?"
            r"\b(?:bulbs?|lights?|lamps?|units?|replacements?)\b"
            r"|\byour replacement will be (?:shipped|sent|issued|processed|approved)\b", branch, re.I))
        if not shipments:
            continue
        prefixes, suffixes = {}, {}
        for condition in re.finditer(r'\b(?:if|once|after|subject to|provided that)\s+([^,;.!?]+)', branch, re.I):
            following = next((i for i, shipment in enumerate(shipments) if shipment.start() > condition.start()), len(shipments))
            # A leading condition can govern coordinated predicates. A later
            # independent "and if ..." starts a fresh conditional branch.
            before = branch[shipments[following - 1].end():condition.start()] if following else ''
            prefix = following == 0 or bool(re.search(r'(?:,\s*(?:and\s+)?|\band\s+)$', before, re.I))
            end = min(condition.end(1), shipments[following].start()) if following < len(shipments) else condition.end(1)
            wording = branch[condition.start(1):end].strip()
            if end < condition.end(1):
                wording = re.sub(r'\s+and\s*$', '', wording, flags=re.I).strip()
            approved = bool(re.fullmatch(positive_condition, wording, re.I))
            if prefix and following < len(shipments):
                prefixes[following] = approved
            elif following:
                # A postcondition belongs only to the preceding dispatch;
                # it never approves a later, independent shipping predicate.
                suffixes[following - 1] = approved
        parent_approval = False
        for index, shipment in enumerate(shipments):
            if index in prefixes:
                parent_approval = prefixes[index]
            if not suffixes.get(index, parent_approval):
                return True
    return False


def return_acceptance(state, quantity=None):
    statement = state.get('customer_statement_context') or {}
    thanks = 'Thanks for sending the photos. ' if statement.get('return_purchase_evidence') else ''
    acceptance = 'We can help you return both items.' if quantity == 2 else 'We can proceed with the return.'
    return thanks + "I'm sorry for the hassle. " + acceptance


def _lookup(template_id):
    from app.config import get_settings
    from agent.rag.customer_templates import IndexBackend

    settings = get_settings()
    path = (settings.service_template_manifest_path or settings.single_zone_template_manifest_path
            or Path(__file__).resolve().parents[2] / 'outputs/customer-template-index/current.json')
    backend = IndexBackend(path)
    try:
        row = backend.parents([template_id]).get(template_id) or {}
        if row.get('enabled') is True and row.get('review_status') in ('approved', 'user_approved'):
            return row
        return {}
    finally:
        if backend.client is not None:
            backend.client.close()


def apply_return_address_reply(state, lookup=None):
    from .policy_decision import valid as valid_policy_decision
    if (state.get('service_followup') or {}).get('policy_decision') and valid_policy_decision(state):
        return state
    if ((state.get('workflow_action') or {}).get('handler') == 'case_progress'
            and (state.get('case_progress_action') or {}).get('source_message_id') == state.get('message_id')):
        return state
    if (state.get('service_stage') != 'awaiting_return_address' or not state.get('reply_draft')
            or state.get('error') or state.get('deferred')
            or state.get('service_review_reason') == 'verified_light_replacement_shipping_needed'):
        return state
    if (state.get('service_followup') or {}).get('intake_template_id'):
        return state
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    if context.get('status') != 'found' or not item.get('sku') or item.get('order_id') not in known_orders(state):
        return state

    followup = dict(state.get('service_followup') or {})
    followup.pop('address_template_id', None)
    is_return = followup.get('customer_choice') == 'return'
    if not is_return:
        from .light_out import complete_shipping, _history
        if any(complete_shipping(body) for body in [state.get('body_text') or '',
                                                   *(body for direction, body in _history(state) if direction == '收')]):
            from .human_review import internal_review
            return internal_review({**state, 'service_review_reason': 'replacement_shipping_details_require_review',
                'service_followup': {**followup, 'address_status': 'received_unverified', 'specific_gaps': [
                    'Applicable replacement policy and fulfillment authorization require review; shipping details are already received.']}})
    if is_return and followup.get('return_fallback_accepted'):
        quantity = '\n\nCould you also let me know how many units you’d like to return?' if followup.get('return_quantity_pending') else ''
        reply = (
            f"Hi there,\n\n{return_acceptance(state, followup.get('return_quantity'))}\n\n"
            "Could you send your name, the address where the package can be picked up, "
            f"and a phone number for the carrier?{quantity}\n\nBest regards,\nLinda"
        )
        return {**state, 'reply_draft': reply, 'service_followup': followup}

    recipient, shipping, phone = _FIELDS
    old = state.get('knowledge_result') or {}
    execution = {'source': 'intake_templates', 'executed': True,
                 'method': 'approved_customer_template_lookup', 'action': 'request_address', 'reason': None}
    diagnostics = {**(old.get('diagnostics') or {}), 'intake_lookup_error': None,
        'source_executions': [*((old.get('diagnostics') or {}).get('source_executions') or []), execution]}
    knowledge = {**old, 'intake_evidence': [], 'diagnostics': diagnostics}
    state = {**state, 'knowledge_result': knowledge}
    try:
        row = (lookup or _lookup)(TEMPLATE_ID) or {}
        source = row.get('source_reply') or row.get('original_text') or row.get('reply') or ''
        headings = {field.lower(): field for field in _FIELD.findall(source)}
        if all(field.lower() in headings for field in _FIELDS):
            recipient, shipping, phone = (headings[field.lower()] for field in _FIELDS)
            followup['address_template_id'] = TEMPLATE_ID
        if not is_return:
            from .human_review import internal_review
            if row.get('record_id') == TEMPLATE_ID and source and all(field.lower() in source.lower() for field in _FIELDS):
                entry = {'source': 'customer_template', 'record_id': TEMPLATE_ID,
                         'version': row.get('version') or row.get('content_version') or row.get('index_payload_sha256'),
                         'source_reply': source, 'text': source, 'preserve_source_text': True,
                         'execution_eligible': False, 'requested_fields': [field.lower() for field in _FIELDS]}
                knowledge.update(status='found', intake_evidence=[entry])
            else:
                knowledge['status'] = 'not_found'
            if (row.get('record_id') != TEMPLATE_ID or not source
                    or not all(field.lower() in source.lower() for field in _FIELDS) or _unverified_intake_shipment(source)):
                return internal_review({**state, 'service_review_reason': 'replacement_address_source_unavailable',
                    'service_followup': {**followup, 'specific_gaps': [
                        'An applicable approved replacement intake template without an unverified shipping promise is required.']}})
            followup.update(intake_template_id=TEMPLATE_ID, requires_human_review=True)
            return {**state, 'reply_draft': source, 'service_followup': followup,
                    'rag_evidence': [*(state.get('rag_evidence') or []), {**entry, 'used_in_context': True}],
                    'return_plan': None, 'refund_plan': None}
    except Exception as exc:
        execution['reason'] = diagnostics['intake_lookup_error'] = type(exc).__name__
        knowledge.update(status='failed', intake_evidence=[])
        logger.warning('Return address template unavailable: %s', type(exc).__name__)
        if not is_return:
            from .human_review import internal_review
            return internal_review({**state, 'service_review_reason': 'replacement_address_source_unavailable',
                'service_followup': {**followup, 'specific_gaps': ['Approved replacement intake template lookup failed.']}})

    purpose = 'return request' if is_return else 'replacement shipment'
    address = 'Pickup address' if is_return else shipping
    shipment = ''
    quantity = '\n\nCould you please also confirm how many units you’d like to return?' if is_return and followup.get('return_quantity_pending') else ''
    reply = (f'Dear Customer,\n\nCould you please provide the following details for your {purpose}?\n\n'
             f'- {recipient}\n'
             f'- {address} (street, city, state or region, postal code, country)\n'
             f'- {phone}{shipment}{quantity}\n\nBest regards,\nLinda')
    return {**state, 'reply_draft': reply, 'service_followup': followup}
