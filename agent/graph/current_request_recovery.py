"""Recover narrowly evidenced current actions before a generic clarification.

This module classifies omissions for the existing intake owner. A sent decision
may be continued for its own customer and thread; it is never a general policy.
"""
from email.utils import parseaddr
import re
import sqlite3

from .human_review import needs_manual_review
from .order_identifiers import extract_order_ids
from .service_flow import current_customer_text


_NOTICE = re.compile(
    r'(?im)^\s*CONFIDENTIALITY NOTICE:\s*'
    r'This e-mail message is intended only for the person or entity to which it is addressed '
    r'and may contain confidential and/or privileged material\.\s*'
    r'Any unauthorized review, use, disclosure or distribution is prohibited\.\s*'
    r'If you are not the intended recipient, please contact the sender by reply e-mail '
    r'and destroy all copies of the original message\.\s*'
    r'(?:If you are the intended recipient but do not wish to receive communications through '
    r'this medium, please so advise the sender immediately\.)?'
)
_MOBILE = re.compile(r'(?im)^\s*Sent from my (?:iPhone|iPad|Android)\s*$')
_NEW_CASE = re.compile(
    r'\b(?:another|different|second|new)\s+(?:(?:amazon|walmart|shopify)\s+)?'
    r'(?:issue|order|product|item|transformer|remote|sensor|unit)\b', re.I)
_PART = r'(?:mounting\s+)?(?:brackets?|plates?|templates?)'
_ABSENT = re.compile(
    rf'\b(?:no\s+{_PART}\b[^.!?]{{0,70}}\b(?:was|were)\s+included'
    rf'|(?:is|was|are|were)\s+missing\s+(?:the\s+|a\s+)?{_PART}'
    rf'|{_PART}\s+(?:was|were)\s+not\s+included)\b', re.I)
_OTHER_GOAL = re.compile(
    r"\b(?:lost|misplaced|found (?:it|them)|not missing|refund|return (?:it|the|my)|"
    r"(?:do not|don['’]t|no longer) (?:send|need|want)|where can i buy|before i buy)\b", re.I)
_RECEIPT = re.compile(r'\breplacement\s+(?:lights?|bulbs?|fixtures?|parts?)\s+(?:have\s+)?(?:been\s+)?'
                      r'(?:received|arrived)\b|\b(?:i|we)\s+(?:have\s+)?received\s+(?:the\s+)?replacement\b', re.I)
_SHIPPED = re.compile(r"\b(?:we will|we['’]ll|we have|we['’]ve)\s+(?:send|ship|arrange|sent|shipped)\b"
                      r'[^.!?]{0,100}\breplacement\b', re.I)
_PENDING_TEST = re.compile(
    r'\b(?:please|kindly|could you)\b[^.!?]{0,30}\b(?:test|try|check)\b[^.!?]{0,75}'
    r'\b(?:replacement|lights?|it|them)\b|\blet us know (?:if|whether)\b[^.!?]{0,65}'
    r'\b(?:work\w*|resolv\w*|fix\w*)\b', re.I)
_RECEIPT_CONFLICT = re.compile(
    r"\b(?:not received|never received|when|if|will|but|broken|faulty|failed|refund|return|"
    r"stopped working|does not work|doesn['’]t work|not working|still|smoke|smoking)\b|[?？]", re.I)
_OBJECTION = re.compile(r'\b(?:match|matching)\b[^.!?]{0,45}\btone\b|\btone\b[^.!?]{0,45}\bmatch\b', re.I)
_FREE = re.compile(r'\bsend\s+(?:me|us)\s+(?:one|a replacement)\s+(?:at\s+)?no cost\b'
                   r'|\bfree replacement\b', re.I)
_EXPIRY = re.compile(r'\b(?:your (?:order|product|item) (?:has )?(?:passed|exceeded) (?:the |its )?warranty '
                     r'(?:window|period)|(?:your |the )?(?:order|product|item) is (?:out of warranty|outside '
                     r'(?:the |its )?warranty)|out[- ]of[- ]warranty)\b', re.I)
_REFUSAL = re.compile(r"\b(?:cannot|can['’]t|unable to)\s+(?:offer|provide|arrange|send)\s+(?:a\s+)?free replacement\b", re.I)


def clean_current_text(text):
    """Remove only a complete recognized notice and standalone mobile signoff.

    The notice pattern ends at its known sentences. Any subsequent question or
    equipment observation stays visible, even when it follows a footer marker.
    """
    body = current_customer_text(text or '')
    # Some clients wrap the sender onto a second header line. Require both
    # the dated On header and the next line's sender/wrote marker.
    body = re.split(r'(?im)^\s*On (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[^\n]*\n'
                    r'\s*<[^<>\s]+@[^<>\s]+>\s+wrote:\s*$', body, maxsplit=1)[0]
    return _MOBILE.sub('', _NOTICE.sub('', body)).strip()


def _history(db, state):
    from .return_intake import _mail_time
    from .sent_diagnostic_followup import _sent_parent, _subject_key

    if db is None:
        from app.db import get_db
        db = get_db()
    current = db.execute('SELECT rowid AS seq,* FROM emails WHERE conversation_id=? AND message_id=?',
                         (state.get('conversation_id'), state.get('message_id'))).fetchone()
    if (not current or current['direction'] != '收'
            or clean_current_text(current['body_text']) != clean_current_text(state.get('body_text') or '')):
        return []
    sent = _sent_parent(db, state)
    if sent is not None and current['in_reply_to'] != sent['message_id']:
        # The diagnostic helper permits a recent same-subject fallback. A
        # transaction decision or receipt requires actual archived ancestry.
        sent = None
    if not sent and current['in_reply_to']:
        # A receipt sometimes replies to the customer's own earlier ACK. Follow
        # explicit parents only; never replace that ancestry with a thread search.
        child = current
        customer = parseaddr(current['from_email'] or '')[1].casefold()
        for _ in range(5):
            parent = db.execute('SELECT rowid AS seq,* FROM emails WHERE conversation_id=? AND message_id=?',
                                (current['conversation_id'], child['in_reply_to'])).fetchone()
            if not parent:
                break
            before, after = _mail_time(parent['email_time']), _mail_time(child['email_time'])
            address = parent['to_email'] if parent['direction'] == '发' else parent['from_email']
            if (not before or not after or (before, parent['seq']) >= (after, child['seq'])
                    or parseaddr(address or '')[1].casefold() != customer
                    or _subject_key(parent['subject']) != _subject_key(current['subject'])
                    or _NEW_CASE.search(clean_current_text(parent['body_text']))):
                break
            if parent['direction'] == '发':
                latest = db.execute('''SELECT message_id FROM emails WHERE conversation_id=? AND direction='发'
                    AND lower(trim(to_email))=lower(trim(?))
                    AND (julianday(email_time),rowid)<(julianday(?),?)
                    ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 1''',
                    (current['conversation_id'], current['from_email'], current['email_time'], current['seq'])).fetchone()
                if latest and latest[0] == parent['message_id'] and parent['send_status'] in ('sent', '已发送'):
                    sent = parent
                break
            if parent['direction'] != '收':
                break
            child = parent
    if not sent:
        return []
    customer = parseaddr(current['from_email'] or '')[1].casefold()
    limit = (_mail_time(current['email_time']), current['seq'])
    rows, seen = [], set()
    row = sent
    for _ in range(15):
        if not row or row['message_id'] in seen:
            break
        stamp = _mail_time(row['email_time'])
        if (not stamp or not limit[0] or (stamp, row['seq']) >= limit
                or _subject_key(row['subject']) != _subject_key(current['subject'])):
            break
        direction = row['direction']
        address = row['to_email'] if direction == '发' else row['from_email']
        if (direction not in ('发', '收') or parseaddr(address or '')[1].casefold() != customer
                or (direction == '发' and row['send_status'] not in ('sent', '已发送'))):
            break
        rows.append(row)
        seen.add(row['message_id'])
        limit = (stamp, row['seq'])
        parent = row['in_reply_to']
        row = db.execute('SELECT rowid AS seq,* FROM emails WHERE conversation_id=? AND message_id=?',
                         (state.get('conversation_id'), parent)).fetchone() if parent else None
    return rows


def _metadata(state, kind, action, rows=()):
    return {'action': action, 'kind': kind, 'source_message_id': state.get('message_id'),
            'history_source_message_ids': [row['message_id'] for row in rows],
            'verification': 'current_customer_report_and_sent_case_history' if rows else 'current_customer_report',
            'authorization_scope': 'case_continuation_only'}


def _reply(state, kind, message, rows, *, resolved=False):
    stage = 'resolved' if resolved else 'knowledge_reply'
    return {**state, 'intent': 'A', 'sub_intent': None,
            'current_request_recovery': _metadata(state, kind, 'reply', rows),
            'service_stage': stage, 'service_review_reason': kind,
            'service_stage_proposal': {'stage': stage, 'reason': kind},
            'service_classification': {'status': 'ok', 'request_purpose': 'order_shipping' if resolved else 'warranty',
                                       'issue_kind': 'other', 'customer_feedback': 'none',
                                       'missing_slots': [], 'knowledge_needs': []},
            'service_followup': {'kind': kind, 'customer_reply_required': False,
                                 'requires_human_review': False,
                                 'source_message_id': rows[0]['message_id']},
            'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda',
            'return_plan': None, 'refund_plan': None}


def _receipt_only(text, customer_name=''):
    if not _RECEIPT.search(text) or _RECEIPT_CONFLICT.search(text):
        return False
    # Require every remaining line to be a greeting, name, or contact signature.
    remainder = _RECEIPT.sub('', text)
    for line in remainder.splitlines():
        line = re.sub(r'\b(?:thank you|thanks|linda|hi|hello)\b', '', line, flags=re.I).strip(' ,.!')
        if not line or re.fullmatch(r"[A-Z][a-z’'-]+(?:\s+[A-Z][a-z’'-]+){0,2}", line):
            continue
        if re.fullmatch(r'[+\d(). -]+\s*(?:Office|Fax|Cell|Mobile)?', line, re.I):
            continue
        if re.fullmatch(r'\d{1,6}\s+[A-Za-z .0-9-]+\b(?:Avenue|Ave|Street|St|Road|Rd|Lane|Ln|Drive|Dr)\.?', line, re.I):
            continue
        if re.fullmatch(r'[A-Za-z .]+,\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?', line):
            continue
        if customer_name and re.fullmatch(
                re.escape(customer_name) + r'\s+\d{1,6}\s+[A-Za-z .-]+,\s*[A-Z]{2}\s+\d{5}'
                r'(?:-\d{4})?\s+(?:[+\d(). -]+\s+(?:Office|Fax|Cell|Mobile)\s*)+'
                r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+', line):
            continue
        return False
    return True


def recover(state, db=None):
    """Return a source-bound update or leave the established route untouched."""
    from app.config import get_settings
    if (not getattr(get_settings(), 'service_fault_slot_pilot_enabled', False)
            or state.get('service_flow_mode') not in ('shadow', 'enforce')
            or state.get('business_policy_enabled') or state.get('error') or state.get('deferred')
            or state.get('service_stage') == 'manual_review'
            or state.get('return_plan') or state.get('refund_plan') or state.get('handoff_id')
            or (state.get('troubleshooting_progress') or {}).get('current')
            or needs_manual_review(state)):
        return None
    text = clean_current_text(state.get('body_text') or '')
    if not text or _NEW_CASE.search(text):
        return None
    words = ' '.join(text.split())
    absent = next((part for part in re.split(r'[.!?;]+', words)
                   if _ABSENT.search(part) and not re.search(r'\b(?:if|unless|might|may)\b', part, re.I)), None)
    if absent and not _OTHER_GOAL.search(text) and re.search(r'\b(?:i|we|my|our|installed|installation)\b', text, re.I):
        service = {**(state.get('service_classification') or {}), 'status': 'ok',
                   'request_purpose': 'return_refund', 'issue_kind': 'missing_part',
                   'customer_goal': 'MISSING_ITEMS', 'resend_basis': 'packaging_omission',
                   'missing_slots': [], 'knowledge_needs': ['return_refund_policy'], 'customer_feedback': 'none'}
        result = {**state, 'intent': 'C', 'sub_intent': 'resend_part',
                  'service_classification': service,
                  'current_request_recovery': {**_metadata(state, 'current_missing_installation_parts', 'classify'),
                                               'owner': 'standard_return_intake', 'observation_quote': absent.strip()},
                  'return_plan': None, 'refund_plan': None}
        # A labelled but unrecognized order is retained as a reported reference;
        # it is not promoted into a verified/lookup identifier by this recovery.
        reference = re.search(r'\border\s*(?:number\s*)?[:#]\s*([A-Za-z0-9-]+)', text, re.I)
        if reference:
            result['current_request_recovery']['reported_order_reference'] = reference[1]
        return result
    receipt = not state.get('attachments') and _receipt_only(text, state.get('customer_name') or '')
    objection = _OBJECTION.search(text) and _FREE.search(text)
    if objection and _OTHER_GOAL.search(text):
        return None
    if not (receipt or objection):
        return None
    try:
        rows = _history(db, state)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return None
    if not rows:
        return None
    sources = [clean_current_text(row['body_text']) for row in rows]
    if any(_NEW_CASE.search(value) for value in sources):
        return None
    orders = set(state.get('order_ids') or []) | set(extract_order_ids(text))
    for value in sources:
        orders.update(extract_order_ids(value))
    if len(orders) > 1:
        return None
    if receipt and _SHIPPED.search(sources[0]) and not re.search(r'\b(?:if|unless)\b', sources[0], re.I):
        if _PENDING_TEST.search(sources[0]):
            return None
        return _reply(state, 'replacement_receipt_confirmed',
                      'Thank you for confirming that you received the replacement. '
                      'Please let us know if you need any further help.', rows[:1], resolved=True)
    if objection:
        # Never revive an old denial behind a newer support decision.
        for row, prior in zip(rows[:1], sources[:1]):
            if (row['direction'] == '发' and _EXPIRY.search(prior) and _REFUSAL.search(prior)
                    and not re.search(r'\b(?:if|unless|might|may)\b', prior, re.I)):
                return _reply(state, 'sent_expired_warranty_purchase_objection',
                    'As we explained earlier, this order is outside its warranty period, so we cannot '
                    'offer a free replacement under that warranty. We have noted your concern about '
                    'matching the tone of the other lights; we would need to verify that before '
                    'making a color-match assurance.', rows[:rows.index(row) + 1])
    return None
