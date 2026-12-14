"""Answer evidenced parts of narrow requests whose other claims need verification."""

from email.utils import parseaddr
import re
import sqlite3

from .business_policy import known_orders
from .human_review import needs_manual_review
from .service_flow import current_customer_text, current_manual_review_quote, current_transaction_request
from .verified_evidence_gap import _manual_quote, _reply


_PLAIN_CAN_LIGHT = 'FCL-01B-02'
_SMART_CAN_LIGHTS = {'FCL-01B-02S', 'FCL-01B-02SN'}
_MAINS_QUESTION = re.compile(r'\b(?:50\s*(?:/\s*60\s*)?Hz|mains frequency|frequency converter)\b', re.I)
_RETURN_REQUEST = re.compile(r'\b(?:return|refund|exchange|cancel)\b', re.I)
_DISCARDED_BULB = re.compile(r"\b(?:threw|throw|discarded|disposed of)\b[^.!?]{0,55}\bbulb\b", re.I)
_KEPT_FIXTURE = re.compile(r'\b(?:kept|still have) (?:the |my )?(?:lamp|light|fixture)\b', re.I)
_BULB_REPLACEMENT = re.compile(r'\b(?:replace|replacement)\b[^.!?]{0,25}\b(?:my |the )?(?:GU10 )?bulb\b', re.I)
_NO_RESPONSE = re.compile(r"\b(?:have not|haven['’]t|did not|didn['’]t) received (?:a |any )?(?:response|reply)\b", re.I)
_FORWARD_HEADER = re.compile(r'^\s*From:[^\n]*$', re.I | re.M)
_FAILED_SENSOR = re.compile(
    r'\b(?:photo\s*cell|light sensor)\b[^.!?\n]{0,85}\b(?:stopped (?:working|functioning)|failed|no longer works)\b', re.I,
)
_ALREADY_TESTED_MODE = re.compile(r'\b(?:tried|tested|switched to|checked)\b[^.!?\n]{0,48}\b(?:manual|ON)\b', re.I)


def _same_customer_forward(state, failure):
    """The forwarded observation must also exist in an earlier inbound from this customer."""
    from app.db import get_db

    cid, mid = state.get('conversation_id'), state.get('message_id')
    if not cid or not mid:
        return False
    try:
        history = get_db().execute('''
            SELECT previous.from_email, current.from_email, previous.body_text
            FROM emails AS current JOIN emails AS previous ON previous.conversation_id = current.conversation_id
            WHERE current.conversation_id = ? AND current.message_id = ?
              AND previous.direction = '收' AND current.direction = '收'
              AND julianday(previous.email_time) < julianday(current.email_time)
            ORDER BY julianday(previous.email_time) DESC, previous.rowid DESC LIMIT 15
        ''', (cid, mid)).fetchall()
    except (sqlite3.Error, OSError):
        return False
    observation = ' '.join(failure.split()).casefold()
    for earlier_sender, current_sender, previous in history:
        sender = parseaddr(current_sender or '')[1].casefold()
        if not sender or sender != parseaddr(earlier_sender or '')[1].casefold():
            continue
        previous_text = current_customer_text(previous or '')
        found = _FAILED_SENSOR.search(previous_text)
        return bool(found and ' '.join(found[0].split()).casefold() == observation
                    and not current_manual_review_quote(previous_text)
                    and not _ALREADY_TESTED_MODE.search(previous_text))
    return False


def draft(state):
    """Prefer a verified fact or one scoped question over an unsupported composite reply."""
    from .product_catalog import mentions_product_identity

    service = state.get('service_classification') or {}
    if (state.get('intent') != 'A' or service.get('status') != 'ok'
            or state.get('error') or state.get('deferred') or state.get('service_followup')
            or state.get('return_plan') or state.get('refund_plan') or needs_manual_review(state)
            or (state.get('troubleshooting_progress') or {}).get('current')):
        return None
    body = state.get('body_text') or ''
    current = current_customer_text(body)
    if not current or current_manual_review_quote(current) or current_transaction_request(current):
        return None

    if (service.get('request_purpose') in ('product_question', 'purchase') and not known_orders(state)
            and mentions_product_identity(current, _PLAIN_CAN_LIGHT) and _MAINS_QUESTION.search(current)
            and not _RETURN_REQUEST.search(current)):
        evidence = _manual_quote(_PLAIN_CAN_LIGHT, 3, r'the light supports the installation of any other GU10 bulbs\.')
        if evidence:
            return _reply(state, 'clarifying_product', 'gu10_mains_rating_unverified',
                'The manual for the FCL-01B-02 confirms that the fixture accepts replaceable GU10 bulbs. '
                'It doesn’t confirm that the fixture is compatible with your local supply. '
                'Could you send a photo of the fixture rating label so we can verify it before use? '
                'We haven’t verified an alternative that meets all the requirements you listed.', evidence=[evidence])

    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    sku = item.get('sku') or ''
    if order.get('status') != 'found' or item.get('order_id') not in known_orders(state):
        return None

    if (sku in _SMART_CAN_LIGHTS and item.get('item_id') and _DISCARDED_BULB.search(current)
            and _KEPT_FIXTURE.search(current) and _BULB_REPLACEMENT.search(current)):
        evidence = _manual_quote(sku, 1, r'SUNVIE GU10 Smart RGBW LED Bulb')
        if evidence:
            return _reply(state, 'knowledge_reply', 'ordered_gu10_bulb_only',
                'Thank you for providing your order number and explaining that only the GU10 bulb stopped working '
                'and you kept the lamp. The manual associated with the ordered product identifies a GU10 bulb. '
                'We’ll check the correct bulb and available replacement options using the order you provided.', evidence=[evidence])

    if (sku == 'LVT-MH-60W' and _NO_RESPONSE.search(current)
            and not (state.get('service_followup_context') or {}).get('pending_next_step')):
        sections = _FORWARD_HEADER.split(body, maxsplit=2)
        forwarded = sections[1] if len(sections) > 1 else ''
        failure = _FAILED_SENSOR.search(forwarded)
        if failure and not current_manual_review_quote(forwarded) and _same_customer_forward(state, failure[0]):
            evidence = _manual_quote(sku, 6, r'When the .ON. indicator lights up, the transformer will continue to output\.')
            if evidence:
                return _reply(state, 'clarifying_issue', 'forwarded_photocell_manual_mode_confirmation',
                    'Thank you for following up. I see from your earlier message that the photocell stopped working. '
                    'Could you confirm whether your lights still come on when the transformer is set to manual ON? '
                    'That will help us check the next step for the sensor.', evidence=[evidence])
    return None
