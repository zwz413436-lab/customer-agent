"""Build a draft for RAG-backed after-sales intake without approving a remedy."""

import re
import sqlite3

from .business_policy import known_orders
from .order_identifiers import extract_order_ids
from .service_flow import current_customer_text, current_manual_review_quote
from agent.rag.fault_intake_fields import (
    direct_light_failure, replacement_requested, reviewed_replacement_kind, transformer_replacement_requested,
)
from agent.rag.policy_evidence import isolated_transformer_issue


_PACKAGE_COMPONENT = r'(?:brackets?|remotes?|photocells?|sensors?|cords?|connectors?)'
_PACKAGE_COMPONENTS = re.compile(rf'\b{_PACKAGE_COMPONENT}\b', re.I)


def _remote_replacement_needs_order(state, text):
    if ((state.get('service_order_context') or {}).get('status') not in (None, 'not_provided')
            or known_orders(state) or current_manual_review_quote(text)):
        return False
    broken_remote = re.search(
        r"\bremote(?: control)?\b[^.!?]{0,25}\b(?:not working|doesn['’]t work|stopped working)\b", text, re.I)
    request = re.search(r'\b(?:(?:can|could|would)\s+(?:you|u)|if (?:you|u) can)\s+(?:please\s+)?(?:send|provide)\s+(?:me |us )?'
                        r'(?:a new|a replacement|another) remote\b', text, re.I)
    return bool(broken_remote and request and not re.search(
        r"\b(?:refund|works? now|working again|buy|pay for|no longer need)\b", text, re.I))


def _packaging_omission_resend(text):
    verified_wording = _verified_wording_package_shortage(text)
    if verified_wording is not None:
        return verified_wording
    if re.search(r"\b(?:refund|return (?:it|the|my)|buy|purchase (?:a|an|one)|pay for|"
                 r"i (?:later |already )?found (?:it|them)|no longer need)\b", text, re.I):
        return False
    package = r'(?:box|package|packaging|shipment|kit)'
    for clause in re.split(r'[.!?;\n]+', text):
        if re.search(r'\b(?:if|unless|might|may|not missing|never missing)\b', clause, re.I):
            continue
        if re.search(rf'\b(?:was|were|is|are) not (?:included\s+)?(?:in|with) (?:the|my|our) {package}\b'
                     rf'|\bmissing from (?:the|my|our) {package}\b'
                     rf'|\b(?:the|my|our) {package}\s+(?:was|is) missing\b', clause, re.I):
            return bool(re.search(
                r'\b(?:can|could|would) (?:i|we) (?:get|receive)\b'
                r'|\b(?:(?:can|could|would) you|please)\s+(?:please\s+)?(?:send|ship|provide)\b'
                r'|\b(?:please\s+)?(?:resend|send (?:me |us )?a replacement)\b', text, re.I))
    return False


def _verified_wording_package_shortage(text):
    """Check an identified purchase and named omission, or defer to general wording."""
    if not extract_order_ids(text):
        return None
    words = ' '.join(text.split())
    components = rf'(?:the |a )?(?:mounting )?{_PACKAGE_COMPONENT}(?: and (?:the )?{_PACKAGE_COMPONENT})?'
    omission = re.compile(
        rf'\bmy (?:model|unit|kit|set) (?:is|was) missing (?P<item>{components})\b'
        rf'|\b(?:i am|i[’\']m|we are) missing (?P<kit>{components})\s+for\b[^.!?]{{0,100}}\b(?:kit|set)\b'
        rf'|\bi (?:just )?opened (?:the|my) (?:box|set|package|kit)\s+and neither (?P<box>{_PACKAGE_COMPONENT}) was included\b',
        re.I)
    if not omission.search(words):
        return None
    if re.search(r"\b(?:lost|misplaced|threw away|(?:i|we) (?:have |later |already |since |now )?found|"
                 r"no longer (?:need|missing)|refund|(?:do not|don['’]t|never) (?:send|ship|provide)|"
                 r"(?:want|would like|rather|prefer|going) to return|rather return|return label)\b", words, re.I):
        return False
    clauses = re.split(r'(?<=[.!?;])\s+', words)
    factual = [part for part in clauses if not re.search(r'\b(?:if|unless|might|may|not missing|never missing)\b', part, re.I)]
    if any(re.search(r'\b(?:buy|purchase (?:a|an|one)|pay for)\b', part, re.I) for part in factual):
        return False
    missing = set()
    for part in factual:
        if match := omission.search(part):
            named_parts = next(value for value in match.groups() if value)
            missing.update(name.lower().removesuffix('s') for name in _PACKAGE_COMPONENTS.findall(named_parts))
    if not missing:
        return False
    for part in factual:
        send = re.search(r'\b(?:(?:can|could|would) you (?:please )?|please )(?:send|ship|provide)\b([^.!?]{0,90})', part, re.I)
        separate = re.search(rf'\bpossible to have ({components}) shipped separately\b', part, re.I)
        request = send or separate
        if request:
            named = {name.lower().removesuffix('s') for name in _PACKAGE_COMPONENTS.findall(request[1])}
            if named and named <= missing:
                return True
            if (send and len(missing) == 1
                    and re.fullmatch(r'\s*(?:(?:me|us) )?(?:it|one)(?: separately)?\s*', send[1], re.I)):
                return True
        if re.search(r'\b(?:provide|reply with) (?:any |the )?instructions (?:necessary )?to get these (?:items|parts)\b',
                     part, re.I):
            return True
    return False


def classify_explicit_intake(state):
    """Classify a replacement request or an isolated fault covered by intake rules."""
    if state.get('service_flow_mode') not in ('shadow', 'enforce'):
        return None
    text = current_customer_text(state.get('body_text') or '')
    statements = state.get('customer_statement_context') or {}
    purchase_evidence = statements.get('return_purchase_evidence') or {}
    context = state.get('service_order_context') or {}
    selected = context.get('selected_item') or {}
    if (purchase_evidence.get('order_id') and context.get('status') == 'found'
            and selected.get('order_id') == purchase_evidence['order_id'] and selected.get('sku')):
        service = {'status': 'ok', 'issue_kind': 'non_fault_return', 'request_purpose': 'return_refund',
                   'knowledge_needs': ['return_refund_policy'], 'missing_slots': [],
                   'customer_goal': 'RETURN', 'return_basis': 'verified_purchase_followup'}
        classified = {**state, 'intent': 'C', 'sub_intent': 'return_item', 'service_classification': service}
        return classified if action(classified) else None
    continues_resend = statements.get('resend_basis') == 'packaging_omission' and statements.get('claimed_order_ids')
    if continues_resend or _packaging_omission_resend(text):
        service = {'status': 'ok', 'issue_kind': 'missing_part', 'request_purpose': 'return_refund',
                   'knowledge_needs': ['return_refund_policy'], 'missing_slots': [],
                   'resend_basis': 'packaging_omission', 'customer_goal': 'MISSING_ITEMS'}
        classified = {**state, 'intent': 'C', 'sub_intent': 'resend_part', 'service_classification': service}
        return classified if action(classified) else None
    reviewed = reviewed_replacement_kind(text)
    remote_order = _remote_replacement_needs_order(state, text)
    transformer = transformer_replacement_requested(text)
    if not (reviewed or remote_order or transformer or replacement_requested(text)):
        return None
    light_fault = (re.search(r'\b(?:lights?|spotlights?|lamps?|fixtures?)\b', text, re.I)
                   and re.search(r'\b(?:stop(?:ped)? working|gone bad|go bad|not working|will not turn on)\b', text, re.I))
    if not (reviewed or remote_order or transformer or isolated_transformer_issue(text) == '跳闸/短路' or direct_light_failure(text) or light_fault):
        return None
    service = {'status': 'ok', 'issue_kind': 'fault', 'request_purpose': 'return_refund',
               'knowledge_needs': ['return_refund_policy'], 'missing_slots': []}
    if reviewed:
        service['reviewed_replacement_basis'] = reviewed
    classified = {**state, 'intent': 'C', 'sub_intent': 'replace', 'service_classification': service}
    return classified if action(classified) else None


def run_explicit_intake(state):
    classified = classify_explicit_intake(state)
    if classified is None:
        from .human_review import internal_review

        return internal_review({**state, 'service_review_reason': 'rag_intake_context_changed'})
    return render(classified, action(classified))


def action(state):
    service = state.get('service_classification') or {}
    context = state.get('service_order_context') or {}
    if (state.get('error') or state.get('deferred') or service.get('status') != 'ok'
            or service.get('customer_feedback') in ('working', 'refused', 'unable')):
        return None
    orders = known_orders(state)
    text = current_customer_text(state.get('body_text') or '')
    from .human_review import needs_manual_review

    if (state.get('sub_intent') == 'return_item' and service.get('issue_kind') == 'non_fault_return'
            and service.get('return_basis') == 'verified_purchase_followup' and not needs_manual_review(state)):
        return 'purchase_evidence_return'
    if service.get('issue_kind') == 'missing_part' and state.get('sub_intent') == 'resend_part':
        if service.get('resend_basis') == 'packaging_omission' and not needs_manual_review(state):
            return 'missing_part_return'
    if service.get('issue_kind') != 'fault':
        return None

    selected = context.get('selected_item') or {}
    verified = (context.get('status') == 'found' and selected.get('order_id') in orders
                and bool(selected.get('sku')) and bool(selected.get('item_id')))
    if verified and state.get('intent') == 'C' and state.get('sub_intent') == 'replace' and not needs_manual_review(state):
        from .fault_intake import needs_symptom_clarification
        if needs_symptom_clarification(state):
            return 'request_symptoms'
    if verified and transformer_replacement_requested(text) and not needs_manual_review(state):
        from .transformer_resolution import transformer_order_item

        if transformer_order_item(selected):
            return 'transformer_replacement_intake'

    if not needs_manual_review(state) and _remote_replacement_needs_order(state, text):
        return 'request_order_before_policy_review'
    if reviewed_replacement_kind(text):
        if needs_manual_review(state):
            return None
        if orders:
            return 'reviewed_return'
        if context.get('status') in (None, 'not_provided'):
            return 'request_reviewed_order'
        return None
    missing_order = context.get('status') in (None, 'not_provided') and not orders
    if not (verified or missing_order):
        return None
    if missing_order and isolated_transformer_issue(text) == '跳闸/短路':
        return 'request_order_then_safety_review'
    if not replacement_requested(text):
        return None
    if needs_manual_review(state):
        return None
    if direct_light_failure(text):
        return 'request_address' if verified else 'request_order_and_address'
    if not (service.get('request_purpose') in ('return_refund', 'warranty') or state.get('sub_intent') == 'replace'
            or 'replace' in text.lower()):
        return None
    return 'request_evidence' if verified else 'request_order_before_evidence_review'


def _shopify_order_attachment(db, state):
    message = re.fullmatch(r'<shopify-(\d+)-in@sunvie\.com>', state.get('message_id') or '')
    if message is None:
        return False
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND "
                                          "name IN ('shopify_messages','shopify_form_attachments','image_order_batch')")}
    if 'shopify_messages' not in tables:
        return False
    if 'image_order_batch' in tables:
        batch = db.execute('SELECT status FROM image_order_batch WHERE message_id=? AND conversation_id=?',
                           (state['message_id'], state.get('conversation_id'))).fetchone()
        if batch and batch[0] in ('body_fallback', 'ignored'):
            return False
    attachments = (" OR EXISTS (SELECT 1 FROM shopify_form_attachments a WHERE a.shopify_message_id=m.id)"
                   if 'shopify_form_attachments' in tables else '')
    return bool(db.execute("SELECT 1 FROM shopify_messages m WHERE id=? AND conversation_id=? "
                           "AND (trim(coalesce(file_upload, ''))<>''" + attachments + ")",
                           (int(message[1]), state.get('conversation_id'))).fetchone())


def render(state, next_action):
    from app.db import get_db
    from agent.rag.service_knowledge import build_request, search_knowledge
    from .run_budget import remaining_seconds
    from .human_review import internal_review

    if next_action == 'transformer_replacement_intake':
        from .nodes.compute_fields import run as compute_fields
        from .transformer_resolution import render_replacement_intake

        return render_replacement_intake(compute_fields(state))

    if next_action in ('reviewed_return', 'missing_part_return', 'purchase_evidence_return'):
        from .nodes.compute_fields import run as compute_fields
        from .return_intake import render_return_intake

        sub_intent = {'reviewed_return': 'replace', 'missing_part_return': 'resend_part',
                      'purchase_evidence_return': 'return_item'}[next_action]
        reviewing = {**state, 'intent': 'C', 'sub_intent': sub_intent,
                     'service_classification': {**state['service_classification'], 'request_purpose': 'return_refund'}}
        return render_return_intake(compute_fields(reviewing))

    db = get_db()
    if next_action == 'request_reviewed_order':
        from .order_request_reply import _has_customer_media

        try:
            attached = _shopify_order_attachment(db, state) or _has_customer_media(state)
        except sqlite3.Error:
            attached = True
        if attached:
            return internal_review({**state, 'service_review_reason': 'replacement_order_attachment_requires_review',
                                    'service_followup': {'kind': 'standard_return_intake', 'step': 1},
                                    'suggested_actions_zh': ['优先核对本封上传材料能否验证订单号。仍无法核实时，再用原索单模板联系客户。']})
    media = False
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone():
        media_ids = [state.get('message_id'), *((state.get('customer_statement_context') or {}).get('attachment_message_ids') or [])]
        ids = [value for value in media_ids if value]
        if ids:
            marks = ','.join('?' for _ in ids)
            media = bool(db.execute(f"""SELECT 1 FROM attachments WHERE email_id IN ({marks})
                AND (mime_type LIKE 'image/%' OR mime_type LIKE 'video/%') LIMIT 1""", ids).fetchone())
    service = {**state['service_classification'], 'request_purpose': 'return_refund'}
    symptom_request = next_action == 'request_symptoms'
    stage = 'clarifying_issue' if symptom_request else 'evaluating_measures'
    reason = 'current_symptom_missing' if symptom_request else 'rag_remedy_intake'
    proposal = {'stage': stage, 'reason': reason}
    working = {**state, 'intent': 'C', 'service_classification': service,
               'service_stage': stage, 'service_stage_proposal': proposal,
               'troubleshooting_decision': {}, 'service_order_context': state.get('service_order_context') or {}}
    request = build_request(working, deadline_ms=min(12000, int(remaining_seconds(60) * 1000)))
    request['routing_context'].update(service_intake_action=next_action, intake_media_present=media)
    knowledge = search_knowledge(request, db=db)
    entries = knowledge.get('intake_evidence') or []
    working.update(knowledge_request=request, knowledge_result=knowledge, return_plan=None, refund_plan=None)
    if symptom_request:
        entries = [entry for entry in entries if entry.get('intake_action') == 'request_symptoms'
                   and entry.get('response_trigger') == 'fault_symptom_unclear'
                   and entry.get('requested_fields') == ['issue description']
                   and entry.get('execution_eligible') is False and entry.get('version')]
        if not entries:
            return internal_review({**working, 'service_review_reason': 'symptom_clarification_source_unavailable',
                'service_followup': {'kind': 'standard_return_intake', 'requested_fields': ['issue description'],
                    'specific_gaps': ['An approved, enabled and applicable versioned symptom clarification template is required.']}})
    if not entries:
        return internal_review({**working, 'service_review_reason': 'rag_intake_template_unavailable'})
    entry = entries[0]
    stage = 'clarifying_issue' if symptom_request else 'awaiting_order' if 'order number' in entry['requested_fields'] else 'evaluating_measures'
    result = {**working, 'service_stage': stage, 'service_review_reason': reason,
            'rag_evidence': [*(state.get('rag_evidence') or []), {**entry, 'used_in_context': True}],
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': 'standard_return_intake', 'requires_human_review': True,
                                 'customer_reply_required': True, 'intake_template_id': entry['record_id'],
                                 'requested_fields': list(entry['requested_fields'])},
            'reply_draft': (entry['text'] if entry.get('preserve_source_text') is True else
                            f"Dear {state.get('customer_name') or 'Customer'},\n\n{entry['text']}\n\nBest regards,\nLinda")}
    if stage == 'awaiting_order':
        from .order_intake import decide, render as order_reply

        extra = [field for field in entry['requested_fields'] if field != 'order number']
        return order_reply(result, decide(result, required=True), reason=reason, extra_fields=extra)
    return result
