"""Select one current owner from shared case evidence, never execution authority."""
from hashlib import sha256
import json
import re
from app.config import get_settings

from .service_flow import current_customer_text


def _fingerprint(progress):
    return sha256(json.dumps(progress, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _value(slot):
    return slot.get('value') if isinstance(slot, dict) else slot


def _requested_fields(quote):
    if re.search(r'\b(?:shipping|delivery|contact) (?:details|information)\b', quote, re.I):
        return ['recipient', 'shipping_address', 'delivery_phone']
    return [key for key, pattern in (
        ('recipient', r'\b(?:name|recipient)\b'), ('shipping_address', r'\baddress\b'),
        ('delivery_phone', r'\b(?:phone|telephone)\b')) if re.search(pattern, quote, re.I)]


def _contact_condition(clause):
    """Only a complete collection-only condition can be satisfied by contacts."""
    tail = re.split(r'\b(?:if|once|as soon as|subject to|after)\b', clause, maxsplit=1, flags=re.I)[-1]
    if not _requested_fields(tail):
        return False
    remainder = re.sub(r'\b(?:shipping|delivery|contact) (?:details|information)|'
                       r'\b(?:recipient(?:[’\']s)?(?: full)? name|full name|shipping address|phone number|address|phone|recipient)\b',
                       ' ', tail, flags=re.I)
    remainder = re.sub(r'\b(?:we|you|your|the|have|has|receive|received|provide|provided|send|sent|share|confirm|confirmed|'
                       r'us|with|and|a|are|is|complete|our|please|can|will)\b', ' ', remainder, flags=re.I)
    return not re.search(r'[a-z0-9]', remainder, re.I)


def _changed_item_or_quantity(text, offer):
    request = re.search(r'\b(?:please\s+)?(?:send|ship|resend|replace)\b([^.!?\n]*)', text, re.I)
    if not request:
        return False
    clause = request[1]
    groups = {'sensor': r'photocell|sensors?', 'transformer': r'transformers?', 'bulb': r'bulbs?',
              'light': r'lights?|lamps?|fixtures?', 'connector': r'connectors?', 'bolt': r'bolts?|screws?'}
    promised = str(_value(offer.get('promised_item')) or '')
    current_items = {kind for kind, pattern in groups.items() if re.search(r'\b(?:' + pattern + r')\b', clause, re.I)}
    old_items = {kind for kind, pattern in groups.items() if re.search(r'\b(?:' + pattern + r')\b', promised, re.I)}
    if current_items and old_items and current_items != old_items:
        return True
    quantity = re.search(r'\b(\d{1,3}|one|two|three|four|five)\s+(?:replacement\s+)?'
                         r'(?:transformers?|sensors?|photocells?|bulbs?|lights?|lamps?|connectors?|bolts?|units?)\b', clause, re.I)
    if quantity:
        amount = int(quantity[1]) if quantity[1].isdecimal() else {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5}[quantity[1].lower()]
        if amount != _value(offer.get('quantity')):
            return True
    return False


def _diagnostic_sources(progress):
    """A reset or a mode comparison alone does not complete fault isolation."""
    completed = []
    for check in progress.get('checks') or []:
        if check.get('status') != 'reported_completed':
            continue
        if check.get('kind') == 'isolated_light_test':
            completed.append(check)
        elif (check.get('kind') == 'electrical_checks'
              and re.search(r'\b(?:all (?:work|working|good)[^.!?]{0,25}(?:but|except) one|only one[^.!?]{0,30}(?:fail|not work))\b',
                            check.get('quote') or '', re.I)):
            completed.append(check)
    return completed


def _remote_offer_condition(progress, offer, clause):
    """Recognize the literal alternative operation, without changing its meaning."""
    text = progress.get('current_customer_message') or ''
    quote = offer.get('quote') or ''
    from .case_progress import _remote_failure_quote
    issue = (progress.get('slots') or {}).get('issue') or {}
    if (not re.fullmatch(r'If it still does not work,? we can arrange a replacement shipment for you\.', clause, re.I)
            or not re.search(r'\bremote\b[^.!?]{0,110}\bclose\b[^.!?]{0,70}\bor replacing its battery first for a test\b', quote, re.I)
            or not _remote_failure_quote(text)
            or issue.get('source_message_id') != progress.get('current_message_id')
            or issue.get('verification') != 'customer_reported'
            or issue.get('quote') != _remote_failure_quote(text)
            or re.search(r'\b(?:work(?:s|ing)? (?:normally|now)|different|instead)\b', text, re.I)):
        return False
    return True


def _remote_condition_source(progress, offer, clause):
    """Measuring a battery is not evidence that it has been replaced."""
    if not _remote_offer_condition(progress, offer, clause):
        return None
    text = progress.get('current_customer_message') or ''
    for check in progress.get('checks') or []:
        if (check.get('kind') == 'remote_battery_replacement' and check.get('status') == 'reported_completed'
                and check.get('source_message_id') == progress.get('current_message_id')
                and check.get('verification') == 'customer_reported'
                and check.get('quote') in text):
            return {**check, 'condition_quote': clause,
                    'commitment_source_message_id': offer['source_message_id']}
    return None


def _courtesy(clause):
    return bool(re.fullmatch(
        r'(?:hi|hello|dear)(?:[ ,]+(?:linda|sunvie(?: support)?))?|'
        r'(?:thank you|thanks)(?: so much| very much)?(?: for (?:(?:the|your) )?'
        r'(?:(?:quick|prompt|fast) response(?: and (?:the )?follow[ -]up (?:on )?(?:the )*missing parts)?|'
        r'help|support|assistance))?|(?:best|kind)(?: regards| wishes)?', clause, re.I))


def _receipt_only(text, name=''):
    """Consume the entire message: each clause must be receipt or courtesy."""
    from .after_sales_followup import _MAIL_SIGNATURE
    from .current_request_recovery import clean_current_text, _receipt_only as archived_receipt_only, _RECEIPT
    text = clean_current_text(text)
    text = re.sub(r'\A\s*(?:(?:hi|hello|dear)\s+)?Linda[ ,!:.]*\r?\n', '', text, count=1, flags=re.I)
    known_names = {name.strip(), name.strip().split(' ', 1)[0]} - {''}
    receipt_start = re.search(r'\b(?:I|we)\s+(?:have\s+)?received\b|' + _RECEIPT.pattern, text, re.I)
    for line in re.finditer(r'(?m)^.*$', text):
        value = line[0].strip(' ,.!')
        if value in known_names and (receipt_start is None or line.start() < receipt_start.start()):
            return False
        if value.casefold() == 'linda' and value not in known_names:
            return False
    # The archived contact recognizer accepts compact structured signatures.
    # Standalone unknown headings are not evidence of a customer's name.
    for line in _RECEIPT.sub('', text).splitlines():
        line = re.sub(r'\b(?:thank you|thanks|linda|hi|hello)\b', '', line, flags=re.I).strip(' ,.!')
        if (line and re.fullmatch(r"[A-Z][a-z’'-]+(?:\s+[A-Z][a-z’'-]+){0,2}", line)
                and line not in known_names):
            return False
    if archived_receipt_only(text, name):
        return True
    text = _MAIL_SIGNATURE.sub('', text)
    receipt = False
    for part in re.split(r'[.!?\n]+', text):
        clause = part.strip(' ,')
        if not clause or _courtesy(clause) or name and clause == name:
            continue
        if clause in known_names:
            continue
        if re.fullmatch(r'(?:I|we) (?:have )?received (?:(?:the|my|our|a|\d+) )?(?:replacement |new )?'
                        r'(?:connectors?|transformers?|lights?|bulbs?|photocells?|sensors?|parts?|brackets?|package)'
                        r'(?: package)?(?: today| yesterday| this morning)?', clause, re.I):
            receipt = True
            continue
        return False
    return receipt


def _acceptance_only(text):
    from .after_sales_followup import _MAIL_SIGNATURE
    clauses = [part.strip(' ,') for part in re.split(r'[.!?\n]+', _MAIL_SIGNATURE.sub('', text))]
    accepted = False
    for clause in clauses:
        if not clause or _courtesy(clause):
            continue
        if re.fullmatch(r'(?:yes[, ]*)?(?:please proceed|go ahead|I (?:accept|agree)|yes)', clause, re.I):
            accepted = True
            continue
        return False
    return accepted


def _new_request(text, offer):
    """Unknown requested objects belong to the current request's existing owner."""
    if _technical_request(text):
        return True
    for request in re.finditer(r'\b(?:I|we)\s+(?:also\s+)?(?:need|want|would like|request|require)\b([^.!?\n]*)', text, re.I):
        if not re.fullmatch(r'\s+(?:a |the )?(?:replacement|photocell|sensor)(?: please)?\s*', request[1], re.I):
            return True
    send = re.search(r'\bplease\s+(?:send|ship|resend)\b([^.!?\n]*)', text, re.I)
    if send and not re.search(r'\b(?:replacement|photocell|sensor|transformer|bulb|light|connector|part|it|them)\b', send[1], re.I):
        return True
    return _changed_item_or_quantity(text, offer)


def _technical_request(text):
    return bool(re.search(r'\b(?:instructions?|manual|diagram|help (?:with|programming|configuring|installing)|'
                          r'programming|configuration)\b', text, re.I))


def _safe(state, progress, *, allow_prior_choice=False, allow_current_choice=False, allow_quantity_conflict=False):
    from .human_review import needs_manual_review
    from .return_intake import current_case_choice
    from .case_fact_projection import bound, canonical_present
    if canonical_present(state):
        if not bound(state):
            return False
    current = current_customer_text(state.get('body_text') or '')
    hold = current_case_choice(current) in ('declined', 'on_hold')
    return bool(getattr(get_settings(), 'service_fault_slot_pilot_enabled', False)
                and state.get('service_flow_mode') in ('shadow', 'enforce')
                and not state.get('error') and not state.get('deferred')
                and state.get('service_review_reason') != 'deadline_exceeded'
                and not state.get('return_plan') and not state.get('refund_plan')
                and not state.get('business_policy_enabled')
                and (state.get('business_decision') or {}).get('current_action') != 'HANDOFF_HUMAN'
                and state.get('intent') not in ('D', 'E') and not needs_manual_review(state)
                and (not hold or allow_current_choice)
                and progress.get('current_message_id') == state.get('message_id')
                and progress.get('conversation_id') == state.get('conversation_id')
                and progress.get('current_customer_message') == current_customer_text(state.get('body_text') or '')
                and not any(not conflict.get('resolved_by_scope') and not
                            (allow_quantity_conflict and conflict.get('slot') == 'fulfillment_quantity') and not
                            (allow_prior_choice and conflict.get('slot') == 'customer_choice')
                            for conflict in progress.get('conflicts') or []))


def _plan_case(state, db=None):
    """A bounded adapter: unsupported evidence retains its existing graph owner."""
    progress = state.get('case_progress') or {}
    if not _safe(state, progress):
        return None
    slots, text = progress.get('slots') or {}, progress['current_customer_message']
    purpose = (state.get('service_classification') or {}).get('request_purpose')
    technical_goal = re.search(r'\b(?:please\s+(?:send|provide|share)|(?:I|we)\s+(?:need|want|would like)|'
                               r'(?:can|could|would) you\s+(?:send|provide|share))\b[^.!?\n]{0,80}'
                               r'\b(?:instructions?|manual|diagram)\b|\bhelp\s+(?:programming|configuring|installing)\b', text, re.I)
    if _technical_request(text) and (purpose in ('product_question', 'troubleshooting') or technical_goal):
        return None
    base = {'owner': 'return_intake', 'source_message_id': state.get('message_id'),
            'progress_sha256': _fingerprint(progress), 'financial_execution_authorized': False}
    if progress.get('phase') == 'customer_reported_resolved':
        return None
    # New transaction questions are not a response accepting the old remedy.
    redirected = bool(re.search(r'\b(?:cancel|instead|rather than|(?:do not|don.t|not to) (?:send|proceed|continue|ship)|'
                                r'(?:stop|pause|hold|wait|delay)(?:\s+(?:it|this|the|shipment|replacement))?|'
                                r'different (?:item|order|product|solution|option)|(?:will not|won.t|cannot|can.t) (?:fix|help|solve)|'
                                r'(?:how|where|when|what)[^.!?\n]{0,50}(?:pay|payment|return|refund)|'
                                r'charged|chargeback|refund|return label|send back)\b', text, re.I))
    relevant_checks = _diagnostic_sources(progress)
    from .business_policy import known_orders
    has_order = bool(known_orders(state) or slots.get('order_ids'))
    diagnostics = ({**base, 'action': 'diagnostics_to_return_intake',
                    'diagnostic_sources': relevant_checks,
                    'missing_fields': [] if has_order else ['order_ids'],
                    'remaining_data_gaps': [] if has_order else ['order_identifier_missing'],
                    'remaining_authorization_gaps': ['applicable_remedy_policy_and_conditions_require_owner_review']}
                   if progress.get('phase') == 'diagnostics_reported_fault_persists' and relevant_checks
                   and (not has_order or (state.get('service_classification') or {}).get('status') == 'ok') else None)
    if redirected:
        return None
    # A fresh fault (including a faulty replacement) cannot acknowledge old contact data.
    if re.search(r'\breplacement\b[^.!?\n]{0,85}\b(?:stopped working|not working|does not work|doesn.t work|won.t work|failed|broken)\b', text, re.I):
        return None
    offers = [item for item in progress.get('commitments') or []
              if item.get('kind') == 'replacement_offer' and item.get('status') == 'active'
              and item.get('verification') == 'delivered_support_message'
              and item.get('delivery_proof')]
    if not offers:
        return diagnostics
    offer = offers[-1]
    if _new_request(text, offer):
        return None
    events = {item.get('kind') for item in progress.get('events') or []
              if item.get('source_message_id') == state.get('message_id')}
    receipt_reported = ('customer_receipt_report' in events or bool(re.search(
        r'\b(?:replacement\s+)?(?:lights?|bulbs?|fixtures?|parts?|sensors?|transformers?|connectors?)\s+'
        r'(?:(?:have|has)\s+)?(?:been\s+)?(?:received|arrived)\b', text, re.I)))
    if ('customer_receipt_report' in events and 'replacement' in text.lower()
            and re.search(r'\b(?:does not|doesn.t|not working|broken|failed|defective|wrong)\b', text, re.I)):
        return None
    if receipt_reported and not _receipt_only(text, state.get('customer_name') or ''):
        return None
    if (receipt_reported and 'wrong_item_report' not in events
            and _receipt_only(text, state.get('customer_name') or '')):
        return {**base, 'owner': 'after_sales_followup', 'action': 'acknowledge_receipt',
                'owner_action': 'customer_reports_product_receipt', 'missing_fields': [],
                'receipt_sources': [item for item in progress.get('events') or []
                                    if item.get('kind') == 'customer_receipt_report'] or [{
                                        'source_message_id': state.get('message_id'), 'quote': text,
                                        'verification': 'customer_reported'}],
                'remaining_data_gaps': ['product_operation_not_reported'], 'remaining_authorization_gaps': []}
    # Collection conditions can be satisfied by reported shipping slots. Review,
    # photos, technical tests or approval remain the original owner's decision.
    unmet_conditions, satisfied_conditions = [], []
    for clause in offer.get('conditions') or []:
        if ('requested_product_identity_answer' in events and re.search(r'\bstyle\b', clause, re.I)
                and not re.search(r'\b(?:review|approval|verification|video|photo|test|return|pay|serial|fee|old|fault)\b', clause, re.I)):
            continue
        if not _contact_condition(clause):
            if source := _remote_condition_source(progress, offer, clause):
                satisfied_conditions.append(source)
            else:
                unmet_conditions.append(clause)
    if unmet_conditions:
        measurements = [check for check in progress.get('checks') or []
                        if check.get('kind') == 'remote_battery_check'
                        and check.get('status') == 'reported_completed'
                        and check.get('verification') == 'customer_reported'
                        and check.get('source_message_id') == state.get('message_id')
                        and check.get('quote') in text]
        if len(unmet_conditions) == 1 and measurements and _remote_offer_condition(progress, offer, unmet_conditions[0]):
            return {**base, 'action': 'confirm_communicated_diagnostic',
                    'missing_fields': ['remote_near_or_battery_replacement_result'],
                    'pending_condition': {'source_message_id': offer['source_message_id'],
                                          'quote': unmet_conditions[0], 'verification': 'delivered_support_message'},
                    'reported_checks': measurements, 'commitment_source_message_id': offer['source_message_id'],
                    'remaining_data_gaps': ['remote_near_or_battery_replacement_result'],
                    'remaining_authorization_gaps': ['conditional_offer_not_yet_satisfied']}
        return diagnostics
    contacts = ('recipient', 'shipping_address', 'delivery_phone')
    has_reply = any(slots.get(key, {}).get('source_message_id') == state.get('message_id') for key in contacts)
    accepted = _acceptance_only(text)
    explicit_same_item = bool(re.search(r'\bplease (?:send|ship)\b', text, re.I) and not _new_request(text, offer))
    requested = _requested_fields(offer['quote'])
    missing = [key for key in requested if not slots.get(key, {}).get('value')]
    current_checks = any(item.get('source_message_id') == state.get('message_id') for item in progress.get('checks') or [])
    detail_answer = 'requested_product_identity_answer' in events
    if (not (has_reply or accepted or explicit_same_item or detail_answer or current_checks) or '?' in text):
        return diagnostics
    return {**base, 'action': 'continue_replacement', 'missing_fields': missing,
            **({'satisfied_conditions': satisfied_conditions} if satisfied_conditions else {}),
            'remaining_data_gaps': missing + ['fulfillment_record_not_verified'],
            'remaining_authorization_gaps': ['execution_not_authorized_by_this_adapter'],
            'commitment_source_message_id': offer['source_message_id'],
            'commitment_quote': offer['quote'], 'promised_item': offer.get('promised_item'),
            'promised_quantity': offer.get('quantity')}


def _plan_policy_intake(state):
    progress = state.get('case_progress') or {}
    service = state.get('service_classification') or {}
    context = state.get('service_order_context') or {}
    from .business_policy import known_orders
    item = context.get('selected_item') or {}
    text = progress.get('current_customer_message') or ''
    if progress.get('phase') == 'customer_reported_resolved':
        return None
    if _technical_request(text) or re.search(r'\b(?:discount|coupon|credit|tracking)\b', text, re.I):
        return None
    if (not _safe(state, progress) or state.get('intent') != 'C' or service.get('status') != 'ok'
            or service.get('request_purpose') != 'return_refund'
            or service.get('issue_kind') not in ('fault', 'missing_part', 'wrong_item')
            or context.get('status') not in ('found', 'ambiguous')
            or context.get('status') == 'found' and (not item.get('sku') or not item.get('item_id')
                or item.get('order_id') not in known_orders(state))):
        return None
    from .return_pdf_policy import _case_kind, hypothetical_fault_text
    if hypothetical_fault_text(text):
        return None
    # Physical damage/missing/wrong shipments do not require an unrelated
    # electrical test. Other faults retain their established diagnostic owner.
    if not _case_kind(state) and context.get('status') == 'found':
        from .return_pdf_policy import reported_fault_case
        from .return_intake import _product_policy_evidence
        if not reported_fault_case(state) and not _product_policy_evidence(state, item['sku']):
            return None
    return {'owner': 'return_intake', 'action': 'policy_to_return_intake',
            'source_message_id': state.get('message_id'), 'progress_sha256': _fingerprint(progress),
            'financial_execution_authorized': False,
            'missing_fields': ['product_selection'] if context.get('status') == 'ambiguous' else [],
            'diagnostic_sources': _diagnostic_sources(progress),
            'remaining_data_gaps': [], 'remaining_authorization_gaps': []}


def plan(state, db=None):
    progress = state.get('case_progress') or {}
    from .case_fact_projection import canonical_present,bound
    if canonical_present(state):
        if not bound(state):
            return None
        from .case_fact_actions import plan as plan_facts
        if (decision := plan_facts(state)) and _safe(state, progress, allow_quantity_conflict=True):
            return decision
    current_choice = (progress.get('slots') or {}).get('customer_choice') or {}
    pilot_goal = ((state.get('fault_slot_pilot') or {}).get('goal') or {})
    if (current_choice.get('source_message_id') == state.get('message_id')
            and current_choice.get('verification') == 'customer_reported'
            and current_choice.get('value') in ('declined', 'on_hold')
            and pilot_goal.get('value') == current_choice['value']
            and pilot_goal.get('source_message_id') == state.get('message_id')
            and _safe(state, progress, allow_current_choice=True)):
        return {'owner': 'human_review', 'action': 'preserve_customer_choice',
                'source_message_id': state.get('message_id'), 'progress_sha256': _fingerprint(progress),
                'choice_source': current_choice, 'financial_execution_authorized': False}
    pending = [item for item in progress.get('conflicts') or []
               if item.get('slot') == 'customer_choice' and not item.get('resolved_by_scope')]
    if pending and _safe(state, progress, allow_prior_choice=True):
        return {'owner': 'human_review', 'action': 'preserve_customer_choice',
                'source_message_id': state.get('message_id'), 'progress_sha256': _fingerprint(progress),
                'choice_source': pending[-1], 'financial_execution_authorized': False}
    decision = _plan_case(state, db)
    if decision is not None:
        return decision
    from .case_progress_knowledge import plan as knowledge_plan
    if decision := knowledge_plan(state):
        return decision
    from .case_progress_followup import plan as followup_plan
    if decision := followup_plan(state):
        return decision
    from .case_progress_technical import plan as technical_plan
    if decision := technical_plan(state):
        return decision
    return _plan_policy_intake(state)


def render(state, decision):
    """Revalidate binding and dispatch the selected owner without selecting again."""
    from .human_review import internal_review
    progress = state.get('case_progress') or {}
    preserving = bool(decision and decision.get('action') == 'preserve_customer_choice')
    if (not decision or not _safe(state, progress, allow_prior_choice=preserving, allow_current_choice=preserving,
                                      allow_quantity_conflict=decision.get('owner') == 'case_fact_actions')
            or decision.get('source_message_id') != state.get('message_id')
            or decision.get('progress_sha256') != _fingerprint(progress)
            or plan(state) != decision):
        return internal_review({**state, 'service_review_reason': 'case_progress_action_context_changed'})
    state = {**state, 'case_progress_action': decision}
    if decision.get('owner') == 'case_fact_actions':
        from .case_fact_actions import render as render_facts
        return render_facts(state, decision)
    if decision.get('action') == 'preserve_customer_choice':
        current_choice = (decision.get('choice_source') or {}).get('source_message_id') == state.get('message_id')
        return internal_review({**state,
            'service_review_reason': 'current_customer_choice_recorded' if current_choice else 'prior_customer_choice_requires_resolution',
            'service_followup': {'kind': 'prior_customer_choice_requires_resolution'},
            **({'suggested_actions_zh': ['记录客户当轮拒绝或暂停当前受理；不继续索图或安排补发，不声称已取消任何实际交易。']}
               if current_choice else {})})
    if decision.get('owner') == 'case_progress_knowledge':
        from .case_progress_knowledge import render as render_knowledge
        return render_knowledge(state, decision)
    if decision.get('owner') == 'case_progress_followup':
        from .case_progress_followup import render as render_followup
        return render_followup(state, decision)
    if decision.get('owner') == 'case_progress_technical':
        from .case_progress_technical import render as render_technical
        return render_technical(state, decision)
    if decision.get('owner') == 'after_sales_followup':
        from .after_sales_followup import render as render_followup
        return render_followup(state, decision['owner_action'])
    from .return_intake import render_case_progress
    return render_case_progress(state, decision)
