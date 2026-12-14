"""Decide and render the purchase evidence needed by the current service request."""

import json
import re
import sqlite3

from .business_policy import known_orders
from .service_flow import current_customer_text
from .after_sales_request import _SEND_PART, purchase_request


_PART = r'(?:parts?|brackets?|mount(?:ing)? plates?|covers?|roofs?|tops?|lenses|remotes?|sensors?|photocells?|bolts?|connectors?)'
_MISSING = re.compile(r'\b(?:missing|lost|did not (?:come with|include)|only came with|not in the (?:box|package))\b', re.I)
_REPLACEMENT = re.compile(r'\breplac(?:e(?:d|ment|ments)?|ing)\b', re.I)
_OWNED = re.compile(r'\b(?:my|our|i have|we have|have the|purchased|bought|ordered|installed|stopped working|no longer works)\b', re.I)
_ELIGIBILITY = re.compile(r'\b(?:warranty|eligible|eligibility|covered|coverage)\b', re.I)
_DECLINED = re.compile(r"\b(?:do not|don['’]t|no longer|never)\s+(?:want|need|request)\b", re.I)
_ORDER_CHANGE = re.compile(
    r'^(?:(?:how (?:do|can) (?:i|we)|(?:can|could|would) you|(?:i|we) (?:want|need|would like) to)\s+)?'
    r'(?:please\s+)?(?P<verb>add|remove)\s+(?P<item>[^.!?]{1,65}?)\s+(?P<direction>to|from)\s+'
    r'(?:my|our|this|the)\s+(?:existing\s+)?order\b', re.I)
_CHANGE_WITHDRAWAL = re.compile(
    r"^(?:actually[,\s]+)?(?:please\s+)?(?:(?:i|we)\s+)?(?:do not|don['’]t|no longer)\s+"
    r"(?:(?:want|need)\s+to\s+)?(?=(?:add|remove)\b)", re.I)
_REPLACEMENT_ELIGIBILITY = re.compile(
    r'\b(?:eligible|eligibility|qualif(?:y|ies)|covered)\b[^.!?]{0,35}\b(?:a\s+)?replacement\b', re.I)
_PAYMENT_ORDER = re.compile(r'\b(?:payment|paying|paid)\b[^.!?]{0,110}\border number\b|'
                            r'\border number\b[^.!?]{0,55}\b(?:SV\*+|SV\d{4,})', re.I)
_PURCHASE_CHANNEL = re.compile(
    r'\b(?:bought|purchased|ordered|got|received|placed (?:my|our|this|the) order)\b'
    r'(?P<item>[^.!?;]{0,140}?)\b(?:from|through|on|at|via|off)\s+'
    r'(?P<seller>Amazon|Walmart)\b|\b(?:my|our)\s+(?P<order>Amazon|Walmart)\s+(?:order|purchase)\b', re.I)


def _review_product_heads(words):
    """Find the heads of a product phrase, including its coordinated products."""
    from .case_fact_extractors import _PRODUCT

    items = list(_PRODUCT.finditer(words))
    if not items:
        return []
    heads = [items[0]]
    for previous, item in zip(items, items[1:]):
        gap = words[previous.end():item.start()]
        if gap and gap.isspace():
            # In "light transformer", the first product name modifies the head.
            heads[-1] = item
        elif re.fullmatch(r'\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+)'
                          r'(?:(?:my|our|the|this|these|those|a|an)\s+)?', gap, re.I):
            heads.append(item)
        else:
            break
    return heads


def _purchase_clauses(source):
    boundary = r'\s+but\s+|(?:,\s*|\s+(?:and|while|whereas)\s+)(?=(?:my|our|the|this)\s+)'
    for sentence in re.split(r'(?<=[.!?;])\s+', source):
        start = 0
        heads = _review_product_heads(sentence)
        for separator in re.finditer(boundary, sentence, re.I):
            if heads and start + heads[0].start() < separator.start() < start + heads[-1].end():
                # A shared predicate may have several products under review.
                continue
            yield sentence[start:separator.start()]
            start = separator.end()
            heads = _review_product_heads(sentence[start:])
        yield sentence[start:]


def _purchase_platform(source):
    from .case_fact_extractors import _same_product_type, customer_words, is_current_clause
    from .service_flow import observed_symptom_quote

    if not _PURCHASE_CHANNEL.search(source):
        return ''
    platforms = set()
    clauses = [customer_words(clause) for clause in _purchase_clauses(source)]
    clauses = [words for words in clauses if is_current_clause(words)]
    # A named request selects the item under review even when another product
    # also has a fault. Observations are context for an unnamed request only.
    requested, described, observed = [], [], []
    for words in clauses:
        if _PURCHASE_CHANNEL.search(words):
            continue
        items = [head[0] for head in _review_product_heads(words)]
        if _ELIGIBILITY.search(words) or _REPLACEMENT.search(words):
            # Resolve an unnamed question at its position in the conversation;
            # later incidental product descriptions cannot change its subject.
            requested.extend(items or observed or described)
        elif items:
            if observation := observed_symptom_quote(words):
                observed.extend(head[0] for head in _review_product_heads(observation))
            if re.match(r'^(?:my|our|the|this)\s+', words, re.I) and not re.search(
                    r'\b(?:works?|working|functions?|functioning)\s+(?:fine|well|normally|properly)\b'
                    r'|\b(?:no (?:problem|issue)s?|in (?:good|working) (?:order|condition))\b', words, re.I):
                described = items
    affected = requested or observed or described
    if affected and not all(_same_product_type(affected[0], name) for name in affected):
        return ''
    for words in clauses:
        for match in _PURCHASE_CHANNEL.finditer(words):
            before = words[:match.start()]
            if (re.search(r"\b(?:not|never|didn['’]t|haven['’]t|wasn['’]t)\s+(?:actually\s+)?$", before, re.I)
                    or re.search(r"\b(?:not|never|different|another|instead|saw|browsed|listed)\b",
                                 match[0], re.I)):
                continue
            item = (match['item'] or '').strip()
            if item and affected:
                purchased = _review_product_heads(item)
                if purchased and not any(_same_product_type(head[0], affected[0]) for head in purchased):
                    continue
                if not purchased and not re.match(r'^(?:it|them|mine|ours|this|these|those)\b', item, re.I):
                    continue
            platforms.add((match['seller'] or match['order']).title())
    return platforms.pop() if len(platforms) == 1 else ''


def _current_order_change(clauses):
    """Resolve additions and removals in this turn including subsequent withdrawals."""
    from .case_fact_extractors import is_current_clause
    changes = {}
    withdrawn = False
    independent = []
    for clause in clauses:
        words = re.sub(r'^(?:hi|hello|hey)(?: there| team)?\s*[,!]\s*', '', clause.strip(), flags=re.I)
        words = re.sub(r'^if possible[,\s]+|,?\s+if possible(?=[.!?]?$)', '', words, flags=re.I)
        withdrawal = _CHANGE_WITHDRAWAL.match(words)
        if withdrawal:
            words = words[withdrawal.end():]
        change = _ORDER_CHANGE.match(words)
        if change and is_current_clause(words):
            verb, item, direction = (value.lower() for value in change.groups())
            if (verb, direction) in (('add', 'to'), ('remove', 'from')):
                key = (verb, re.sub(r'^(?:the|my|our|these|those)\s+', '', item))
                if withdrawal:
                    withdrawn = True
                    changes.pop(key, None)
                else:
                    changes[key] = verb + '_order_item'
                continue
        elif withdrawal and (reference := re.fullmatch(
                r'(add|remove)\s+(?:it|them)(?:\s+after all)?[.!]?', words, re.I)):
            target = next((key for key in reversed(changes) if key[0] == reference[1].lower()), None)
            changes.pop(target, None)
            withdrawn = True
            continue
        independent.append(clause)
    return next(iter(changes.values()), ''), independent if withdrawn else None


def _request(state):
    purchase, request = purchase_request(state)
    if purchase:
        return (request['goal'], request['delivery_requested']) if request else None
    text = ' '.join(current_customer_text(state.get('body_text') or '').split())
    clauses = [clause for clause in re.split(r'(?<=[.!?])\s+', text)
               if not re.match(r'\s*(?:if(?! possible\b)|unless|suppose|hypothetically)\b', clause, re.I)]
    text = ' '.join(clauses)
    if not text:
        return '', False
    change, independent = _current_order_change(clauses)
    if change:
        return change, False
    if independent is not None:
        text = ' '.join(independent)
        if not text:
            return None
    if _DECLINED.search(text):
        return None
    if re.search(r"\b(?:considering|planning|thinking about) (?:buying|purchasing|ordering)\b|"
                 r"\bbefore (?:i|we) (?:buy|purchase)\b|\b(?:haven['’]t|have not) (?:bought|purchased|ordered)\b", text, re.I):
        return None
    arrived_replacement = re.search(r'\b(?:received|got|opened)\b[^.!?]{0,65}\breplacement\b|'
                                    r'\breplacement\b[^.!?]{0,55}\b(?:arrived|delivered|were sent)\b', text, re.I)
    if arrived_replacement and re.search(r'\b(?:wrong|incorrect|different) (?:style|item|fixture)|\b(?:do not|don[’\x27]t) match\b', text, re.I):
        return None
    receipt = re.search(r'\breplacement (?:lights?|items?|parts?|sensor|remote)(?: have| has)? (?:been )?received\b|'
                        r'\b(?:received|got)\b[^.!?]{0,45}\breplacement\b', text, re.I)
    if receipt and not re.search(r'\b(?:faulty|failed|broken|wrong|missing|not working|does not work)\b', text, re.I):
        return None
    if re.search(r'\b(?:light(?:ing)? source|bulbs?|LED (?:chip|module))\b', text, re.I) and re.search(
            r'\b(?:change out|replaceable|brighter|whiter|color temperature|bright white|warm light)\b', text, re.I):
        from .service_flow import current_transaction_request, observed_symptom_quote

        if not observed_symptom_quote(text) and not current_transaction_request(text):
            return None
    service = state.get('service_classification') or {}
    from .after_sales_request import AFTER_SALES_GOALS, extract
    reported = service.get('after_sales_request') or {}
    if (state.get('message_id') and reported.get('source_message_id') == state['message_id']
            and reported.get('request_text') == current_customer_text(state.get('body_text') or '')
            and reported.get('goal') in AFTER_SALES_GOALS):
        return reported['goal'], bool(reported.get('delivery_requested'))
    if reported := extract(state):
        return reported['goal'], reported['delivery_requested'] or bool(_SEND_PART.search(text))
    part = re.search(r'\b' + _PART + r'\b', text, re.I)
    if part and _MISSING.search(text) and (_OWNED.search(text) or _SEND_PART.search(text)):
        return 'resend_part', bool(_SEND_PART.search(text))
    if re.search(r'\b(?:affect(?:ing)?|impact(?:ing)?|void(?:ing)?)\b[^.!?]{0,40}\b(?:warranty|coverage)\b', text, re.I):
        from .service_flow import observed_symptom_quote

        if not observed_symptom_quote(text):
            return None
    if _ELIGIBILITY.search(text) and (_OWNED.search(text) or re.search(r'\b(?:checks paid|serial|purchase|landscaper|contractor|help)\b', text, re.I)):
        return 'warranty', False
    if (_REPLACEMENT.search(text) and _OWNED.search(text)
            and not re.search(r'\b(?:do|would) (?:i|we) (?:have|need) to replace\b|\bmust (?:i|we) replace\b', text, re.I)):
        explicit = bool(re.search(r'\b(?:please (?:send|replace)|(?:i|we) (?:want|need|request)|send me)\b', text, re.I))
        return 'replace', explicit
    if independent is not None:
        return None
    if service.get('request_purpose') in ('warranty', 'return_refund', 'order_shipping') or state.get('intent') in ('B', 'C'):
        return state.get('sub_intent') or service.get('request_purpose'), state.get('sub_intent') in ('replace', 'resend_part')
    return '', False


def _order_gap_reason(state):
    proposal = state.get('service_stage_proposal') or {}
    reason = proposal.get('reason') or state.get('service_review_reason')
    service = state.get('service_classification') or {}
    request = _request(state)
    explicit_identity = re.search(r'\bidentify\b[^.!?]{0,40}\bpurchased (?:item|product)\b',
                                  current_customer_text(state.get('body_text') or ''), re.I)
    if (service.get('request_purpose') in ('purchase', 'product_question', 'installation_usage', 'troubleshooting')
            and not explicit_identity
            and (request is None or not request[0])):
        # A stale gate reason or a request to explain public policy is not a
        # request to look up a purchase. Preserve explicit after-sales requests.
        return None
    return reason if reason in ('product_identity_order_needed', 'order_not_provided') and (
        state.get('service_stage') == 'awaiting_order' or proposal.get('stage') == 'awaiting_order') else None


def decide(state, *, required=False, intake_only=False):
    """Describe the missing purchase fact without treating it as eligibility or approval."""
    legacy = state.get('service_flow_mode') == 'legacy'
    if state.get('error') or state.get('deferred') or (legacy and not intake_only):
        return None
    prior = {} if legacy else (state.get('order_intake') or {})
    payment = bool(prior.get('order_type') == 'shipping_payment' and prior.get('current_message_id') == state.get('message_id')
                   and prior.get('sent_payment_request_message_id'))
    request = ('shipping_payment', False) if payment else _request(state)
    if request is None:
        return None
    goal, shipping = request
    if legacy and goal not in ('add_order_item', 'remove_order_item'):
        from .order_request_reply import current_purchase_intake
        if state.get('intent') != 'F' or not current_purchase_intake(state.get('body_text') or '', customer_report=True):
            return None
        shipping = False
    resumed = bool(prior and state.get('message_id') and prior.get('resumed_in_message_id') == state['message_id'])
    if resumed:
        goal, shipping = prior['goal'], prior.get('collect_shipping', False)
    if payment:
        goal, shipping = 'shipping_payment', False
    required = required or bool(_order_gap_reason(state))
    if not goal and not required:
        return None
    context = state.get('service_order_context') or {}
    orders = known_orders(state)
    status = context.get('status')
    source = ' '.join(current_customer_text(state.get('body_text') or '').split())
    recovery = state.get('current_request_recovery') or {}
    reported_reference = recovery.get('reported_order_reference') or ''
    if not (state.get('message_id') and recovery.get('source_message_id') == state['message_id']
            and recovery.get('kind') == 'current_missing_installation_parts'
            and reported_reference
            and re.search(r'\border\s*(?:number\s*)?[:#]\s*' + re.escape(reported_reference)
                          + r'(?![A-Za-z0-9-])', source, re.I)):
        reported_reference = ''
    platform = _purchase_platform(source) or (prior.get('platform') or '' if resumed else '')
    action = 'request_order'
    if orders:
        action = {'found': 'continue', 'ambiguous': 'select_item', 'error': 'lookup_review',
                  'not_found': 'lookup_review'}.get(status, 'lookup_order')
    elif status in ('found', 'ambiguous', 'error', 'not_found'):
        action = 'select_item' if status == 'ambiguous' else 'lookup_review'
    if payment:
        from .order_identifiers import extract_order_ids

        action = 'continue' if any(value.startswith('SV') for value in extract_order_ids(source)) else 'request_order'
    statement = state.get('customer_statement_context') or {}
    document = statement.get('order_document') or {}
    service = state.get('service_classification') or {}
    from .after_sales_request import AFTER_SALES_GOALS, build, extract
    classified = service.get('after_sales_request') or {}
    if classified.get('source_message_id') != state.get('message_id') or classified.get('goal') != goal:
        classified = {}
    request_snapshot = ((prior.get('after_sales_request') if resumed else None) or classified or
                        extract(state) or build(state, goal)) if goal in AFTER_SALES_GOALS else None
    if request_snapshot:
        request_snapshot = {**request_snapshot, 'order_status': status or 'not_provided',
                            'order_status_message_id': state.get('message_id')}
    if not orders and document.get('status') in ('present_unverified', 'verified'):
        action = 'review_document'
    fields = ['order number'] if action == 'request_order' else []
    if shipping and action == 'request_order':
        from .after_sales_followup import _replacement_contact_fields

        contact_text = request_snapshot.get('request_text') if request_snapshot else current_customer_text(state.get('body_text') or '')
        address, phone = _replacement_contact_fields(contact_text)
        contact = (request_snapshot or {}).get('shipping') or {}
        if not address:
            if not (contact.get('recipient_name') or {}).get('value'):
                fields.append('recipient name')
            from .return_intake import _shipping_address
            if not _shipping_address((contact.get('address') or {}).get('value') or ''):
                fields.append('shipping address')
        if not phone:
            fields.append('phone number')
    return {**prior, 'after_sales_request': request_snapshot, 'reported_order_reference': reported_reference,
            'version': 1, 'source_message_id': prior.get('source_message_id') if resumed or payment else state.get('message_id'),
            'current_message_id': state.get('message_id'), 'order_type': prior.get('order_type', 'purchase') if resumed or payment else 'purchase',
            'goal': goal or 'identify_purchase', 'collect_shipping': shipping, 'platform': platform,
            'action': action, 'order_status': status or 'not_provided', 'known_order_ids': orders,
            'missing_fields': fields, 'resume_target': prior['resume_target'] if resumed else (
                'after_sales_followup' if payment else 'return_intake' if goal in AFTER_SALES_GOALS else 'classify'),
            'request_text': prior.get('request_text') if resumed else current_customer_text(state.get('body_text') or ''),
            'reported_checks': service.get('reported_checks') or (prior.get('reported_checks', []) if resumed else []),
            'fault_slots': state.get('fault_slot_pilot') or (prior.get('fault_slots', {}) if resumed else {}),
            'attachment_message_ids': list(dict.fromkeys([*statement.get('attachment_message_ids', []),
                *([state['message_id']] if state.get('message_id') and statement.get('attachment_count') else []),
                *(prior.get('attachment_message_ids', []) if resumed else [])])),
            'attachment_status': document.get('status') or ('received' if statement.get('attachment_count') or
                ((state.get('fault_slot_pilot') or {}).get('media') or {}).get('state') == 'received'
                else prior.get('attachment_status', 'not_reported') if resumed else 'not_reported')}


def order_question(decision):
    """Keep purchase and payment order wording in one place, with its actual purpose."""
    if decision['order_type'] == 'shipping_payment':
        return 'Once you have completed the shipping payment we discussed, please share the new order number starting with SV so we can match it to your replacement.'
    if decision.get('reported_order_reference'):
        return ('We have the order reference you provided. Could you share the purchase confirmation '
                'showing that reference and the purchased kit so we can verify the record and check the missing parts?')
    label = (decision['platform'] + ' ' if decision['platform'] else '') + 'order number'
    purpose = {'identify_product': 'confirm the model and find the right instructions',
               'add_order_item': 'check whether we can add the requested items to that order',
               'remove_order_item': 'check whether we can remove the requested items from that order',
               'cancel_order': 'check whether the order can be cancelled',
               'refund_status': 'check the status of your refund',
               'order_shipping': 'check the delivery status',
               'refund_money': 'verify the purchase for your refund request',
               'resend_part': 'identify the purchased kit and check the missing or replacement parts',
               'replace': 'verify the purchase and check replacement options',
               'warranty': 'verify the purchase and check the warranty coverage'}.get(decision['goal'],
                   'verify the purchase and help with the next step')
    if decision['goal'] == 'warranty' and _REPLACEMENT_ELIGIBILITY.search(decision.get('request_text') or ''):
        purpose = 'verify the purchase and check replacement eligibility'
    return f'Could you please share your {label} so we can {purpose}?'


def render(state, decision, *, reason='unified_order_required', extra_fields=()):
    """Use one wording owner for all callers that need the order identifier."""
    if decision is None or decision['action'] != 'request_order':
        return state
    if decision['goal'] in ('replace', 'resend_part', 'warranty'):
        service = state.get('service_classification') or {}
        state = {**state, 'intent': 'C', 'sub_intent': decision['goal'] if decision['goal'] != 'warranty' else None,
                 'service_classification': {**service, 'request_purpose': 'warranty' if decision['goal'] == 'warranty' else 'return_refund'}}
    fields = list(dict.fromkeys([*decision['missing_fields'], *extra_fields]))
    message = order_question(decision)
    if decision['goal'] == 'warranty' and re.search(r'\b(?:landscaper|contractor)\b', decision.get('request_text') or '', re.I):
        message = 'Could you obtain the original purchase order number from the person who purchased the item? We’ll use that purchase record to check the warranty.'
    if (state.get('service_followup') or {}).get('requires_human_review') and decision.get('attachment_status') != 'not_reported':
        message = 'Thank you for sending the attachment. If it doesn’t show your order number, could you please provide it so we can verify your purchase?'
    elif decision.get('attachment_status') == 'received':
        message = 'Thank you for the photo or video. We received it. ' + message
    media_fields = [value for value in fields if re.search(r'photo|video', value)]
    remaining = [value for value in fields if value != 'order number' and value not in media_fields]
    if remaining:
        details = ', '.join(remaining[:-1]) + ' and ' + remaining[-1] if len(remaining) > 1 else remaining[0]
        message += f' Could you also confirm your {details}?'
    if media_fields:
        message += ' Could you share a photo or short video showing the issue?'
    if decision['goal'] == 'resend_part':
        missing = _MISSING.search(decision.get('request_text') or '')
        opening = "I'm sorry some parts were missing. " if missing and missing[0].lower() != 'lost' else 'Thank you for explaining which part you need. '
        message = opening + message
    elif decision['goal'] != 'warranty':
        message = "I'm sorry for the trouble. " + message
    saved = {**decision, 'missing_fields': fields, 'question': message}
    followup = state.get('service_followup') or {}
    if decision['goal'] in ('add_order_item', 'remove_order_item'):
        reason = 'knowledge_missing_order_id'
        followup = {**followup, 'kind': reason}
    result = {**state, 'order_intake': saved, 'service_stage': 'awaiting_order', 'service_review_reason': reason,
            'service_stage_proposal': {'stage': 'awaiting_order', 'reason': reason},
            'service_followup': {**followup, 'kind': followup.get('kind') or 'order_intake',
                                 'customer_reply_required': True, 'missing_slot': 'order_id', 'requested_fields': fields},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda'}
    # An approved intake template is a complete reply, not just a field list.
    # Retain the original paragraph structure, conditions, greeting and closing.
    template_id = followup.get('intake_template_id')
    entries = (state.get('knowledge_result') or {}).get('intake_evidence') or []
    originals = [entry for entry in entries if entry.get('record_id') == template_id
                 and entry.get('preserve_source_text') is True and entry.get('source_reply')
                 and 'order number' in entry.get('requested_fields', [])]
    if template_id and len(originals) == 1 and decision['order_type'] != 'shipping_payment' and not decision.get('reported_order_reference'):
        entry = originals[0]
        additions = list(entry.get('additional_requests') or [])
        extra = [field for field in fields if field not in entry.get('requested_fields', [])
                 and field.lower() not in entry['source_reply'].lower()]
        if extra:
            additions.append('Could you also provide ' + ', '.join(extra) + '?')
        attachment_condition = ('Thank you for sending the attachment. If it doesn’t show your order number, '
                                'please provide the details requested below.\n\n'
                                if followup.get('requires_human_review')
                                and decision.get('attachment_status') != 'not_reported' else '')
        result['reply_draft'] = attachment_condition + entry['source_reply'] + ('\n\n' + ' '.join(additions) if additions else '')
        result['order_intake'] = {**saved, 'question': result['reply_draft'], 'template_id': template_id,
                                  'template_text_mode': ('source_verbatim_with_attachment_condition' if attachment_condition
                                                         else 'source_verbatim')}
        result['rag_evidence'] = [*state.get('rag_evidence', []), {**entry, 'used_in_context': True}]
    from .business_action_plan import align_presentation

    return align_presentation(result)


def route(state):
    if state.get('service_flow_mode') not in ('shadow', 'enforce'):
        return None
    action = (state.get('business_decision') or {}).get('current_action')
    if state.get('fault_slot_pilot') or action == 'HANDOFF_HUMAN' or (action == 'REQUEST_SYMPTOMS' and not _order_gap_reason(state)):
        return None
    decision = decide(state)
    if decision and (decision['action'] == 'request_order' or
                     state.get('message_id') and decision.get('resumed_in_message_id') == state['message_id']
                     or _order_gap_reason(state) and decision['action'] != 'continue'
                     or decision['goal'] == 'warranty'):
        return decision
    return None


def run(state):
    decision = decide(state)
    if (decision and _order_gap_reason(state) and decision['action'] in ('lookup_review', 'lookup_order')
            and decision['known_order_ids']):
        from .human_review import internal_review
        return internal_review({**state, 'order_intake': decision,
            'service_review_reason': 'provided_order_lookup_requires_review',
            'suggested_actions_zh': ['沿用已有订单标识核查查单结果，不重复索单。']})
    if decision and decision['resume_target'] == 'return_intake':
        from .return_intake import render_return_intake
        from .after_sales_request import bind

        return render_return_intake(bind({**state, 'order_intake': decision}))
    if decision and decision['action'] == 'request_order':
        from .order_request_reply import intake_media_fields

        return render(state, decision, extra_fields=intake_media_fields(state))
    if decision and state.get('message_id') and decision.get('resumed_in_message_id') == state['message_id']:
        if decision['resume_target'] == 'return_intake':
            from .return_intake import render_return_intake

            return render_return_intake({**state, 'order_intake': decision})
        if decision['resume_target'] == 'manual_reply':
            from .manual_reply import run as manual_reply

            return manual_reply({**state, 'order_intake': decision})
        if decision['goal'] in ('cancel_order', 'refund_status'):
            from .human_review import internal_review

            reason = 'cancellation_requires_review' if decision['goal'] == 'cancel_order' else 'refund_status_lookup_required'
            return internal_review({**state, 'order_intake': decision, 'service_review_reason': reason,
                'suggested_actions_zh': ['核对该订单能否取消并审核取消请求。' if decision['goal'] == 'cancel_order'
                                        else '核对该订单退款执行记录和支付渠道状态。']})
        from .nodes.reply_drafter import run as knowledge_reply

        return knowledge_reply({**state, 'order_intake': decision})
    return state


def prepare(db, state):
    """Continue a delivered order request from its direct, same-buyer reply."""
    cid, mid = state.get('conversation_id'), state.get('message_id')
    if not cid or not mid:
        return state
    try:
        row = db.execute("""SELECT p.message_id,p.in_reply_to,p.body_text,p.send_status,p.to_email,c.from_email,
                 i.intent_detail FROM emails c JOIN emails p ON p.message_id=c.in_reply_to
                 AND p.conversation_id=c.conversation_id LEFT JOIN agent_intents i ON i.message_id=p.in_reply_to
                 AND i.conversation_id=p.conversation_id WHERE c.message_id=? AND c.conversation_id=?
                 AND c.direction='收' AND p.direction='发' AND julianday(p.email_time)<=julianday(c.email_time)
                 AND NOT EXISTS (SELECT 1 FROM emails newer WHERE newer.conversation_id=c.conversation_id
                    AND newer.direction='发' AND (julianday(newer.email_time),newer.rowid)>(julianday(p.email_time),p.rowid)
                    AND (julianday(newer.email_time),newer.rowid)<(julianday(c.email_time),c.rowid))
                 ORDER BY i.rowid DESC LIMIT 1""", (mid, cid)).fetchone()
        if not row or row[3] not in ('已发送', 'sent') or not row[4] or row[4].strip().casefold() != (row[5] or '').strip().casefold():
            return state
        enforced = (state.get('mail_context') or {}).get('mode') == 'enforce'
        if enforced:
            from .mail_classification_input import scoped_input
            view = scoped_input(state, state.get('body_text') or '')
            active = {r['message_id']: r for r in view['history']}
            if (not active.get(row[0], {}).get('delivery_proof')
                    or active.get(row[1], {}).get('verification') != 'customer_reported'):
                return state
        parent_text = current_customer_text(row[2] or '')
        text = view['current']['text'] if enforced else current_customer_text(state.get('body_text') or '')
        if (re.search(r'\bshipping\b', parent_text, re.I) and _PAYMENT_ORDER.search(parent_text)
                and re.search(r'\bSV\b', parent_text, re.I)
                and re.fullmatch(r'\s*(?:I|We) (?:have )?(?:paid|completed)(?: the)? (?:shipping (?:cost|payment)|payment)[.!\s]*', text, re.I)):
            return {**state, 'order_intake': {'version': 1, 'order_type': 'shipping_payment',
                'source_message_id': row[1], 'current_message_id': mid, 'sent_payment_request_message_id': row[0],
                'purchase_order_ids': known_orders(state), 'goal': 'shipping_payment', 'collect_shipping': False}}
        prior = json.loads(row[6] or '{}').get('order_intake') or {}
        if enforced and prior and (prior.get('source_message_id') not in active
                or any(mid not in active for mid in prior.get('attachment_message_ids') or [])):
            return state
        if not prior or prior.get('question') not in current_customer_text(row[2] or ''):
            return state
        from .order_identifiers import extract_order_ids

        text = view['current']['text'] if enforced else current_customer_text(state.get('body_text') or '')
        orders = extract_order_ids(text)
        remaining = text
        for number in orders:
            remaining = remaining.replace(number, '')
        remaining = re.sub(r'\b(?:order|number|is|my|the|thanks|thank you|here)\b|[\s:#.!-]', '', remaining, flags=re.I)
        if remaining or len(orders) != 1 or prior.get('order_type') == 'shipping_payment':
            return state
        snapshot = prior.get('after_sales_request') or {}
        purpose = 'warranty' if prior['goal'] == 'warranty' else 'return_refund' if prior['resume_target'] == 'return_intake' else 'product_question'
        service = {'status': 'ok', 'request_purpose': purpose,
                   'issue_kind': snapshot.get('issue_kind') or ('missing_part' if prior['goal'] == 'resend_part' else 'fault'),
                   'after_sales_request': snapshot, 'missing_slots': [],
                   'reported_checks': prior.get('reported_checks', []),
                   'knowledge_needs': ['return_refund_policy'] if prior['resume_target'] == 'return_intake' else ['product_specification']}
        statement = state.get('customer_statement_context') or {}
        return {**state, 'order_ids': orders, 'order_intake': {**prior, 'resumed_in_message_id': mid,
                  'request_source_message_id': row[1]}, 'intent': 'C' if prior['resume_target'] == 'return_intake' else 'A',
                'sub_intent': prior['goal'] if prior['goal'] in ('replace', 'resend_part', 'return_item', 'refund_money') else None,
                'service_classification': service, 'customer_statement_context': {**statement,
                    'customer_message': prior.get('request_text'), 'source_message_id': prior['source_message_id'],
                    'attachment_message_ids': list(dict.fromkeys([*statement.get('attachment_message_ids', []),
                        *prior.get('attachment_message_ids', [])])),
                    **({'manual_request_inherited': True} if prior['resume_target'] == 'manual_reply' else {})}}
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return state
