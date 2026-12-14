"""Continue a verified sent offer without authorizing or executing a remedy.

Only archived support text supplies codes, percentages and offer conditions.
Plans are revalidated against SQLite before rendering to prevent stale routing.
"""
import re
import sqlite3

from .service_flow import current_customer_text, current_manual_review_quote


_NEW_CASE = re.compile(r'\b(?:another|different|unrelated|new)\s+(?:product|item|order|issue|transformer|light)\b', re.I)
_NEW_ACTION = re.compile(r'\b(?:cancel|chargeback|refund instead|return instead|change (?:the |my )?(?:shipping )?address)\b', re.I)
_PHONE = re.compile(r'(?:\+?1[ .-]?)?(?:\(\d{3}\)|\b\d{3})[ .-]*\d{3}[ .-]*\d{4}')
_SHIP_OFFER = re.compile(r'\b(?:we (?:will|can)|we would like to)\s+(?:send(?: you)?|arrange)\b[^.!?]{0,90}\breplacement\b', re.I)
_CONDITION = re.compile(r'\bif\b[^.!?]{0,180}\b(?:test\w*|work\w*|fault\w*|defect\w*|approv\w*|eligib\w*|confirm\w*)\b', re.I)
_MEDIA_REQUEST = re.compile(r'\b(?:provide|send|record|share)\b[^.!?]{0,65}\b(?:video|photo|picture)\b', re.I)
_CONTACT_REJECT = re.compile(r"\b(?:refund|return|exchange|cancel|instead|do not send|don.t send|wrong address|"
                             r"changed address|new address|old address|have moved|pay|paid|payment|credit card|tracking|when|how long)\b", re.I)


def _rows(db, query, parameters=()):
    cursor = db.execute(query, parameters)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _compact(text):
    return ' '.join(text.split()).casefold()


def _parent(db, current):
    sender = (current.get('from_email') or '').strip().casefold()
    if not sender:
        return None
    prior = _rows(db, '''SELECT rowid AS position,* FROM emails WHERE conversation_id=?
        AND direction='发' AND lower(trim(to_email))=?
        AND (julianday(email_time),rowid)<(julianday(?),?)
        ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 12''',
        (current['conversation_id'], sender, current['email_time'], current['position']))
    reference = current.get('in_reply_to')
    direct = next((row for row in prior if row['message_id'] == reference), None)
    if direct:
        candidates = [direct]
    elif reference and db.execute('SELECT 1 FROM emails WHERE message_id=?', (reference,)).fetchone():
        return None
    else:
        # Missing imported message IDs are common. Require a unique full quotation,
        # not subject similarity or simply the latest customer email.
        quoted = _compact(re.sub(r'(?m)^\s*>+\s?', '', current['body_text'] or ''))
        candidates = [row for row in prior if row.get('send_status') in ('sent', '已发送')
                      and len(text := _compact(current_customer_text(row['body_text'] or ''))) >= 80
                      and text in quoted]
    if len(candidates) != 1:
        return None
    parent = candidates[0]
    if parent.get('send_status') not in ('sent', '已发送') or not prior or parent['position'] != prior[0]['position']:
        return None
    return parent


def _contacts(text):
    from .after_sales_followup import _replacement_contact_fields
    from .order_identifiers import extract_order_ids
    text = re.sub(r'https?://\S+', '', text)
    for order in extract_order_ids(text):
        text = text.replace(order, '')
    normalized = re.sub(r'(?im)^(\s*[-*]?\s*)Recipient\s*:', r'\1Recipient name:', text)
    # Imported phone and address fields may be concatenated, e.g. (865)...42474507
    # Hobble LnKnoxville Tn37938. Split the ten-digit phone before parsing address.
    normalized = _PHONE.sub(lambda match: '\n' + match[0] + '\n', normalized)
    normalized = re.sub(r'(?i)\b([A-Z]{2})(?=\d{5}(?:\D|$))', r'\1 ', normalized)
    address, phone = _replacement_contact_fields(normalized)
    return address, phone or bool(_PHONE.search(text))


def _contact_evidence(db, current, parent):
    updates = _rows(db, '''SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND direction='收'
        AND (julianday(email_time),rowid)>(julianday(?),?)
        AND (julianday(email_time),rowid)<=(julianday(?),?) ORDER BY julianday(email_time),rowid''',
        (current['conversation_id'], parent['email_time'], parent['position'], current['email_time'], current['position']))
    ids = {parent['message_id']}
    texts, sources = [], []
    sender = current['from_email'].strip().casefold()
    for row in updates:
        text = current_customer_text(row['body_text'] or '')
        if ((row.get('from_email') or '').strip().casefold() != sender or row.get('in_reply_to') not in ids
                or _NEW_CASE.search(text) or _NEW_ACTION.search(text) or _CONTACT_REJECT.search(text)
                or current_manual_review_quote(text)):
            return None
        ids.add(row['message_id'])
        texts.append(text)
        sources.append(row['message_id'])
    return '\n'.join(texts), sources


def match(state, db=None):
    from app.config import get_settings
    from .human_review import needs_manual_review
    from .order_identifiers import extract_order_ids

    if (not getattr(get_settings(), 'service_fault_slot_pilot_enabled', False)
            or state.get('service_flow_mode') not in ('shadow', 'enforce')
            or not state.get('conversation_id') or not state.get('message_id')
            or state.get('error') or state.get('deferred') or needs_manual_review(state)
            or (state.get('troubleshooting_progress') or {}).get('current')
            or (state.get('business_decision') or {}).get('current_action') == 'HANDOFF_HUMAN'):
        return None
    if db is None:
        from app.db import get_db
        db = get_db()
    try:
        current_rows = _rows(db, "SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'",
                             (state['conversation_id'], state['message_id']))
        if len(current_rows) != 1:
            return None
        current = current_rows[0]
        # The archived current row is the sole source of routing observations.
        if current_customer_text(current['body_text'] or '') != current_customer_text(state.get('body_text') or ''):
            return None
        parent = _parent(db, current)
        if not parent:
            return None
        body = current_customer_text(current['body_text'] or '')
        previous = current_customer_text(parent['body_text'] or '')
        if (_NEW_CASE.search(body) or _NEW_ACTION.search(body) or current_manual_review_quote(previous)
                or re.search(r'\b(?:do not|never|cannot|can.t|unable to)\b[^.!?]{0,45}\b(?:replacement|refund|discount)\b', previous, re.I)):
            # A warranty rejection can still contain a subsequent explicit discount offer.
            if not (re.search(r'\bdiscount code\b', previous, re.I) and re.search(r'\bcode\b', body, re.I)
                    and not _NEW_CASE.search(body) and not _NEW_ACTION.search(body) and not current_manual_review_quote(previous)):
                return None
        plan = {'source_message_id': current['message_id'], 'parent_message_id': parent['message_id'],
                'parent_quote': previous, 'verification': 'sent_offer_only', 'missing_fields': []}
        code = re.search(r'\b(?:discount|promo) code\s*[:：]\s*([A-Za-z0-9][A-Za-z0-9-]{2,59})\b', previous, re.I)
        discount_change = re.search(r'\b(?:instead|different code|new code|higher|larger|better|refund|return|do not use)\b', body, re.I)
        previous_rates = set(re.findall(r'\b(\d{1,2})\s*%', previous))
        current_rates = set(re.findall(r'\b(\d{1,2})\s*%', body))
        if re.search(r'\bdiscount code\b', previous, re.I) and (
                discount_change or (current_rates and current_rates != previous_rates)):
            return None
        if code and re.search(r'\b(?:code|discount|checkout|redeem)\b', body, re.I):
            plan.update(kind='sent_discount_instructions', code=code[1])
        elif (re.search(r'\b(?:offer|provide|send)\b[^.!?]{0,90}\bdiscount code\b', previous, re.I)
              and re.search(r'\b(?:send|provide)\b[^.!?]{0,30}\bcode\b', body, re.I)):
            rate = re.search(r'\b(\d{1,2})\s*%\s*discount', previous, re.I)
            plan.update(kind='sent_discount_acceptance', discount_percent=rate[1] if rate else None)
        elif (re.search(r'\brefund\s*(\d{1,2})\s*%', previous, re.I)
              and re.search(r'\bkeep\b', previous, re.I)
              and re.search(r'\b(?:accept|agree)\b', body, re.I) and re.search(r'\bkeep\b', body, re.I)
              and current_rates == previous_rates and '?' not in body
              and not re.search(r'\b(?:not|never|don.t|won.t|instead)\b', body, re.I)):
            plan.update(kind='sent_keep_refund_acceptance', refund_percent=next(iter(previous_rates)))
        elif (re.search(r'\brefund\s*(\d{1,2})\s*%', previous, re.I)
              and re.search(r'\bkeep\b', previous, re.I)
              and re.search(r'\b(?:charg\w*|fee|cost)\b', body, re.I)
              and ('?' in body or re.search(r'\b(?:will|would|do|does|am|is|are)\s+(?:i|we|you|it|there)\b', body, re.I))):
            plan.update(kind='sent_keep_refund_explanation', refund_percent=re.search(r'\brefund\s*(\d{1,2})\s*%', previous, re.I)[1],
                        customer_pays_return_shipping=bool(re.search(r'\b(?:pay|cover)\b[^.!?]{0,30}\breturn shipping\b', previous, re.I)),
                        return_requires_unused=bool(re.search(r'\bunused\b', previous, re.I)),
                        return_requires_photos=bool(_MEDIA_REQUEST.search(previous)))
        elif (_SHIP_OFFER.search(previous) and re.search(r'\bshipping address\b', previous, re.I)
              and re.search(r'\bphone number\b', previous, re.I)
              and not _CONDITION.search(previous) and not _MEDIA_REQUEST.search(previous)):
            evidence = _contact_evidence(db, current, parent)
            if evidence is None:
                return None
            text, sources = evidence
            address, phone = _contacts(text)
            if not (address or phone):
                return None
            plan.update(kind='sent_replacement_contact', contact_message_ids=sources,
                        address_received=address, phone_received=phone,
                        missing_fields=([] if address else ['recipient_and_shipping_address']) + ([] if phone else ['delivery_phone']))
        else:
            return None
        # Explicit product changes and order conflicts cannot inherit a remedy.
        from .customer_statements import _product_ids
        if len(_product_ids(previous + '\n' + body)) > 1:
            return None
        parent_orders = set(extract_order_ids((parent.get('order_ids') or '') + '\n' + previous))
        current_orders = set(extract_order_ids((current.get('order_ids') or '') + '\n' + body))
        state_orders = set(state.get('order_ids') or [])
        if len(parent_orders | current_orders | state_orders) > 1:
            plan.update(kind='sent_case_order_conflict', order_ids=sorted(parent_orders | current_orders | state_orders))
        return plan
    except (sqlite3.OperationalError, KeyError, TypeError):
        return None


def render(state, plan, db=None):
    from .human_review import internal_review

    checked = match(state, db)
    if not checked or checked != plan:
        return internal_review({**state, 'service_review_reason': 'sent_case_continuation_context_changed'})
    kind = plan['kind']
    stage, reply_required = 'knowledge_reply', False
    review = False
    if kind == 'sent_discount_instructions':
        message = (f"Enter the code {plan['code']} in the discount or promo code field at checkout for the matching product, "
                   'then select Apply. Please check the order summary before paying. If it does not apply, '
                   'please tell us the message shown at checkout.')
    elif kind == 'sent_discount_acceptance':
        amount = f"{plan['discount_percent']}% " if plan.get('discount_percent') else ''
        message = (f'Thank you for accepting the {amount}discount offer for the same product. '
                   'We’ll confirm the code for the offer we discussed before you place your order.')
        review = True
    elif kind == 'sent_keep_refund_explanation':
        rate = plan['refund_percent']
        message = f'The {rate}% we offered is a refund if you keep the original item, not a {rate}% charge for exchanging it.'
        if plan['customer_pays_return_shipping']:
            message += ' If you return the original item instead, you would cover the return shipping cost.'
        if plan['return_requires_unused'] and plan['return_requires_photos']:
            message += ' As discussed, please provide photos showing the item unused and in its original packaging for return review.'
    elif kind == 'sent_keep_refund_acceptance':
        stage, review = 'verifying_return_policy', True
        message = (f"Thank you for confirming your choice to keep the original item with the {plan['refund_percent']}% refund "
                   'we discussed. We’ll check the original order and any existing refund record before continuing.')
    elif kind == 'sent_replacement_contact':
        stage, review = 'verifying_replacement_fulfillment', True
        missing = plan['missing_fields']
        if not missing:
            message = 'Thank you for sending the shipping details. We’ll use them to continue the replacement arrangement we discussed.'
        elif missing == ['delivery_phone']:
            message = 'Thank you for sending the shipping address. Could you also share the phone number for delivery?'
        elif missing == ['recipient_and_shipping_address']:
            message = 'Thank you for sending the phone number. Could you share the recipient name and complete shipping address?'
        else:
            return internal_review({**state, 'service_review_reason': 'sent_case_contact_requires_review'})
        reply_required = bool(missing)
    elif kind == 'sent_case_order_conflict':
        stage, reply_required, review = 'clarifying_issue', True, True
        message = ('The purchase references in this conversation differ: ' + ', '.join(plan['order_ids'])
                   + '. Could you confirm which original order the arrangement concerns?')
    else:
        return internal_review({**state, 'service_review_reason': 'sent_case_continuation_context_changed'})
    return {**state, 'intent': 'A', 'sub_intent': None, 'service_stage': stage,
            'service_review_reason': kind, 'service_stage_proposal': {'stage': stage, 'reason': kind},
            'service_followup': {**plan, 'kind': kind, 'requires_human_review': review,
                                 'customer_reply_required': reply_required},
            'suggested_actions_zh': ['沿用已核实实发方案及当前补充资料，核对原订单、资格和现有受理记录；不推断已退款或已发货。'],
            'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda',
            'return_plan': None, 'refund_plan': None}
