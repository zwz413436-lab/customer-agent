"""Handle explicit after-sales follow-ups using conversation-scoped records."""

import re
from urllib.parse import quote

from .business_policy import known_orders
from .service_flow import (_symptom_quote, current_customer_text, current_manual_review_quote, current_transaction_request,
                           observed_symptom_quote, remote_battery_failure_quote)


_PHONE = r'(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)'
_COMPACT_ADDRESS = re.compile(
    r'(?<!\d)\d{1,6}\s+[a-z0-9 .\x27-]{2,65}\b(?:road|rd|street|st|avenue|ave|lane|ln|court|ct|drive|dr|way|place|pl)\b'
    r'[\s,.a-z]{2,75}\s+\d{5}(?:-\d{4})?(?=[\s,.]|$|' + _PHONE + r')', re.I)
_REPLACEMENT_RECEIVED = re.compile(
    r'\b(?:received|got)\b[^.!?\n]{0,35}\breplacement\b|'
    r'\breplacement\b[^.!?\n]{0,45}\b(?:received|arrived|delivered)\b', re.I)
_WORKING = re.compile(r'\b(?:work(?:s|ed)?|working)\s+(?:well|fine|normally|perfectly|great|okay|ok)\b', re.I)
_REFUND_CONFIRMATION = re.compile(r'^\s*yes[, ]+\s*(?:a |the )?(\d{1,2})\s*%\s*refund\b'
                                 r'|^\s*yes[, ]+\s*(?:a |the )?refund(?: of)?\s+(\d{1,2})\s*%', re.I)
_RETURN_DESTINATION = re.compile(r'\bwhere\b[^.!?\n]{0,60}\b(?:ship(?:ped)?|send|sent|return(?:ed)?)\b'
                                 r'|\b(?:return|shipping) address\b', re.I)
_DELIVERY_AND_USE = re.compile(
    r'\bhave you received your (?:replacement |package\b)[^?]*\?'
    r'[^.?!]{0,90}\b(?:replacement|new product)\s+(?:is\s+)?working properly\b[^?]*\?', re.I)
_SHIPMENT_PROMISE = re.compile(
    r"\b(?:we will|we['’]ll)\s+(?:arrange|send|ship)\b[^.!?]{0,130}\breplacement\b", re.I)
_CHECK_WORKING = re.compile(r'\b(?:confirm|let us know)\b[^.!?]{0,100}\bwork(?:ing|s)? properly\b', re.I)
_COURTESY_REPLY = re.compile(r"\b(?:you['’]re welcome|ok[, ]+thank you)\b", re.I)
_CASE_CHANGE = re.compile(r'\b(?:new issue|(?:different|other|another|unrelated) (?:order|product|item|issue))\b', re.I)
_RECEIVED_UPDATE = re.compile(
    r'^(?:(?:hi|dear) [a-z]+[, .]+)?(?:yes[, .]+)?(?:i |we )?(?:received|got)\s+'
    r'(?:(?:(?:the|my|our|a|those)\s+)?(?:new\s+)?(?:it|them|package|shipment|parcel|replacement|'
    r'lights?|fixtures?|bulbs?|transformer|sensors?|photocell|remotes?|connectors?|brackets?)\b'
    r'|(?:today|yesterday|via ups|via fedex|via usps|via dhl)\b)'
    r'|^(?:yes[, .]+)?it arrived\b', re.I)
_NON_PRODUCT_RECEIPT = re.compile(
    r'\b(?:received|got|arrived)\b[^.!?]{0,55}\b(?:e-?mail|message|reply|letter|instructions?|'
    r'document|invoice|confirmation|refund|payment|coupon|discount code)\b', re.I)
_REPORTED_PRODUCT_RECEIPT = re.compile(
    r"^(?:(?:hello|hi|dear [a-z]+|[a-z]{2,18})[,.:]\s*)?"
    r"(?:i|we) (?:received|got)\s+(?:(?:the|my|our)\s+)?(?:[1-9]\d?\s+)?"
    r"(?:new |(?:warranty )?replacement )(?:lights?|fixtures?|bulbs?|transformers?|sensors?|remotes?|brackets?)\b",
    re.I)
_REPORTED_PACKAGE_WITH_PRODUCT = re.compile(
    r"^(?:[a-z]{2,18},\s*)?(?:i|we) received (?:my|our|the) package\b"
    r"(?=.{0,400}\bthe new (?:transformer|fixture|sensor|remote|light) (?:appears|seems) to be working fine\b)", re.I)
_RECEIPT_TIME = re.compile(
    r'^(?:today|yesterday|this (?:morning|afternoon|evening)|earlier this week|'
    r'on (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b', re.I)
_RECEIPT_CONDITION = re.compile(
    r"(?:and\s+)?(?:it|they|the new (?:transformer|fixture|sensor|remote|light))\s+"
    r"(?:(?:appears?|seems?) to be working|(?:is|are) working|work(?:s|ed)?)\s+"
    r"(?:fine|well|properly|perfectly|normally|great|okay|ok)", re.I)
_RECEIPT_NOT_TESTED = re.compile(
    r"(?:(?:i|we)\s+)?(?:have not|haven['’]t) had a chance to (?:put (?:it|them) together|install|test|hook up)"
    r"(?: (?:it|them))? yet", re.I)
_RECEIPT_COURTESY = re.compile(
    r"(?:thanks|thank you)(?: so much| very much| again| for making this right)?(?:,\s*(?-i:[A-Z][a-z'’-]+))?,?"
    r"|thank you for your kindness and help"
    r"|i wish (?:for )?you good health and happiness(?: now and always)?"
    r"|i appreciate you (?:taking care of this(?:, i['’]m very impressed with the service i received)?|taking action so quickly)"
    r"|i just want to tell you how impressed i am with your prompt customer service", re.I)
_RECEIPT_FROM_SUPPORT = re.compile(r'^that you (?:sent|shipped) (?:to )?(?:me|us)\s+', re.I)
_RECEIPT_SIGNOFF = re.compile(
    r"\n[ \t]*(?i:best regards|kind regards|warm wishes|sincerely|respectfully|peace in christ)[, ]*\s*\n"
    r"[ \t]*[A-Z][a-z’'-]+(?: [A-Z][a-z’'-]+){0,2}[ \t]*$",
)
_WORKING_UPDATE = re.compile(
    r"^(?:it\s+)?works now\b|\b(?:it|all|everything) (?:is |has been )working(?: now| again| well| fine| properly| for \d+ (?:days?|nights?))\b"
    r"|\bit['’]?s working (?:now|well|fine|properly)\b|\bit (?:fixed|resolved) the (?:issue|problem)\b|\bit works (?:well|fine|properly|perfectly)\b", re.I)
_WORKING_UNCERTAIN = re.compile(
    r"\b(?:not sure|unsure|do not (?:think|know)|don['’]t (?:think|know)|cannot confirm|can['’]t confirm|doubt|hope|if|whether)\b"
    r"[^.!?]{0,45}\b(?:works?|working|fixed|resolved)\b", re.I)
_AWAITING_TEST = re.compile(
    r"\b(?:did not get a chance to install|hav(?:e not|en['’]t) (?:had a chance to|hooked|installed|tested)|"
    r"not (?:installed|tested|hooked up) yet)\b", re.I)
_NEW_CONCERN = re.compile(
    r"\b(?:refund|cancel|exchange|return|another order|different order|still (?:does not|doesn['’]t|flickers?|fails?|stops?)|"
    r"(?:does not|doesn['’]t|is not|isn['’]t) work(?:ing)?|never received|(?:haven['’]t|have not) received|missing|broken|suggestion)\b"
    r"|\b(?:lights?|sensors?|remotes?|transformers?|units?|fixtures?|bulbs?|products?)\b[^.!?]{0,30}"
    r"\b(?:stopped|failed|quit|went out|flicker(?:s|ed)?|no longer)\b", re.I)
_ACK_WORDS = r"(?:thanks|(?:i )?thank you)(?: so much| very much| again)?"
_ACK_NEXT = r"(?:will do|(?:yes[,. ]+)?i will let you know(?: once i receive it)?)"
_SHORT_ACK = re.compile(
    rf"(?:{_ACK_NEXT}[,.! ]+{_ACK_WORDS}|{_ACK_WORDS}(?:[,.! ]+have a (?:nice|great) day)?)[.! ]*", re.I)
_SERVICE_THANKS = re.compile(
    rf"{_ACK_WORDS}(?:[,! ]+you too|\s+for\s+(?:your\s+)?(?:great|excellent|wonderful)\s+customer service)?[.! ]*", re.I)
_MAIL_SIGNATURE = re.compile(
    r'(?:^|\s)(?:sent from (?:my (?:iphone|ipad|android)|aol on android|outlook for ios)|get outlook for ios)(?:<[^>]+>)?[. ]*$', re.I)
_REQUESTED_PHOTO = re.compile(
    r'\b(?:please|kindly|could you|can you)\b[^.!?]{0,60}\b(?:send|provide|share|take)\b[^.!?]{0,60}\b(?:pictures?|photos?|images?)\b', re.I)
_PHOTO_SUBMISSION = re.compile(
    r'\b(?:(?:here|attached) (?:is|are)|please see) (?:the |a )?(?:attached )?(?:photos?|pictures?|images?)\b', re.I)


_CONTACT_PROMISE = re.compile(
    r'\bwe (?:will|can) send(?: out)? the replacement'
    r'(?:\s+[“"](?P<count>[1-9]\d?)\s+(?P<part>lights?|bulbs?|spotlights?|remotes?|sensors?|photocells?|transformers?)[”"])?'
    r'\s+as soon as we receive your shipping details\b', re.I)
_GOODWILL_PROMISE = re.compile(
    r"\bwe(?:[’']d like to| would like to) offer you (?P<count>[1-9]\d?) replacement "
    r'(?P<part>lights?|bulbs?|spotlights?|remotes?|sensors?|photocells?|transformers?) '
    r'as a gesture of goodwill\b', re.I)
_SHIPPING_THEN_REPLACEMENT = re.compile(
    r'(?:^|[.!?]\s+)please provide your address and phone number for shipping,? '
    r'and we will send you the replacement[.!]', re.I)
_REPLACEMENT_PHOTO_REQUEST = re.compile(r'\bprovide (?:specific )?photos?(?: or videos?)?\b', re.I)
_CONTACT_OPTIONAL_QUESTIONS = re.compile(
    r'\b(?:kindly let me know|please let us know) if you have any (?:other )?(?:questions?|concerns?)[.!]', re.I)
_POLITE_PHOTO_REQUEST = re.compile(
    r'\bwe would greatly appreciate it if you could describe any unusual incidents[^.!?]{0,90}'
    r'\b(?:and|or) provide specific photos? or videos?(?:, as this will help us analyze and improve upon the problem)?[.!]', re.I)
_CONTACT_LABEL = re.compile(r'(?im)^[ \t]*(?:[-*•][ \t]*)?'
                            r'(recipient name|shipping address|phone(?: number)?)[ \t]*[:=-][ \t]*')
_CONTACT_NAME_WORD = r'[A-Z][a-zA-Z\x27’-]+'
_CONTACT_NAME = rf'{_CONTACT_NAME_WORD}(?:[ \t]+{_CONTACT_NAME_WORD}){{1,3}}'
_CONTACT_PHONE_ONLY = re.compile(
    rf'\s*(?:(?i:phone(?: number)?)[ \t]*[:=-][ \t]*)?{_PHONE}'
    rf'(?:\s+{_CONTACT_NAME_WORD}(?:[ \t]+{_CONTACT_NAME_WORD}){{0,3}})?\s*')
_CONTACT_CHANGE = re.compile(
    r"\b(?:cancel|refund|do not send|don['’]t send|wrong address|changed address|old address|previous address|"
    r"have moved|no longer need|instead|use a different address)\b", re.I)
_CONTACT_APPROVAL_REQUIRED = re.compile(
    r'\b(?:if(?! you have (?:any )?(?:other )?questions\b)|unless|provided that|subject to|contingent on|'
    r'depending on|pending|approval|approv(?:e|ed)|'
    r'(?:after|until) (?:a |our |the )?(?:review|verification)|before we can)\b', re.I)
_PLAIN_THANKS = re.compile(r'(?:thank you|thanks)[.! ]*', re.I)
_RECEIPT_CHECK_REQUEST = re.compile(
    r'\b(?:please|could you|can you)\b[^.!?]{0,55}\b(?:let us know|drop us a message|notify us)\b'
    r'[^.!?]{0,35}\b(?:once|when|after) (?:you receive|it arrives)\b', re.I)
_REMOTE_REPLACEMENT_TEST = re.compile(
    r'\bif it still (?:does not|doesn[’\']t) work,? we (?:can|will) arrange a replacement shipment\b', re.I)
_REMOTE_TEST_REPORT = re.compile(
    r'\b(?:i|we) (?:have )?tested\b[^.!?]{0,40}\bneither remote works\b', re.I)
_MOUNT_RECEIPT = re.compile(r'\b(?:i|we) (?:received|got) (?:a |the )?(?:photo\s*sensor|photocell) and (?:its |(?:the )?sensor )?mount\b', re.I)
_MOUNT_MISSING = re.compile(
    r'\b(?:transformer mount|mount for the transformer)\b[^.!?]{0,35}\b(?:missing|not in the package|not included)\b', re.I)
_MODE_FAILURE = re.compile(
    r"\b(?:lights? )?only (?:turn on|work) (?:when it['’]s on|in manual mode|when (?:i|we) (?:press|use) (?:the )?on)\b"
    r"[^.!?]{0,55}\bnot (?:on|in)\b[^.!?]{0,45}\b(?:hour|timed?)\b[^.!?]{0,35}\bauto\b", re.I)
_SENSOR_REPLACEMENT = re.compile(r'\breplacement\b[^.!?\n]{0,35}\b(?:sensor|photocell)\b', re.I)
_REPLACEMENT_THREAD_COLUMNS = {'subject', 'order_ids', 'in_reply_to', 'from_email', 'to_email'}
_LIGHT_RUN_COMPARISON = (
    r'\b(?:same (?:run|circuit)|other lights? (?:on|in) the (?:run|circuit))\b'
    r"(?:(?!\b(?:not|never|barely|might|could|no longer|isn't|aren't)\b)[^.!?]){0,75}"
    r'\b(?:full brightness|fine|work(?:ing)? (?:well|normally))\b')
_REPLACEMENT_MEDIA_REQUEST = re.compile(
    r'\b(?:please|could you|we would greatly appreciate)\b[^.!?]{0,135}'
    r'\b(?:provide|send|share)\b[^.!?]{0,55}\b(?:photos?|videos?)\b', re.I)
_VIDEO_FILENAME = re.compile(r'\.(?:mp4|mov|m4v|webm)\b', re.I)


def _previous_outbound(db, cid, mid):
    return db.execute("""SELECT previous.body_text, previous.send_status FROM emails previous JOIN emails current
         ON current.conversation_id=previous.conversation_id
        WHERE current.conversation_id=? AND current.message_id=? AND current.direction='收' AND previous.direction='发'
          AND coalesce(previous.send_status,'')<>'发送失败'
          AND (julianday(previous.email_time)<julianday(current.email_time)
               OR (julianday(previous.email_time)=julianday(current.email_time) AND previous.rowid<current.rowid))
        ORDER BY julianday(previous.email_time) DESC, previous.rowid DESC LIMIT 1""", (cid, mid)).fetchone()


def _case_changed_after(db, cid, sender, earlier_id, current_id, earlier_time, current_time):
    intervening = db.execute("""SELECT body_text FROM emails
          WHERE conversation_id=? AND direction='收' AND lower(trim(from_email))=lower(trim(?))
            AND (julianday(email_time), rowid) > (?, ?)
            AND (julianday(email_time), rowid) < (?, ?)""",
        (cid, sender, earlier_time, earlier_id, current_time, current_id)).fetchall()
    return any(_CASE_CHANGE.search(current_customer_text(note or '')) for (note,) in intervening)


def _customer_sent_history(db, cid, mid, *, include_context=False, limit=2):
    rows = db.execute("""SELECT previous.body_text, previous.send_status,
              previous.to_email, current.from_email, previous.rowid, current.rowid,
              julianday(previous.email_time), julianday(current.email_time)
         FROM emails previous JOIN emails current ON current.conversation_id=previous.conversation_id
        WHERE current.conversation_id=? AND current.message_id=? AND current.direction='收'
          AND previous.direction='发'
          AND (julianday(previous.email_time)<julianday(current.email_time)
            OR (julianday(previous.email_time)=julianday(current.email_time) AND previous.rowid<current.rowid))
        ORDER BY julianday(previous.email_time) DESC, previous.rowid DESC LIMIT ?""", (cid, mid, limit)).fetchall()
    for body, status, recipient, sender, earlier_id, current_id, earlier_time, current_time in rows:
        if (status not in ('已发送', 'sent') or not sender or not recipient or
                sender.strip().casefold() != recipient.strip().casefold()):
            return
        if _case_changed_after(db, cid, sender, earlier_id, current_id, earlier_time, current_time):
            return
        text = current_customer_text(body or '')
        if include_context:
            yield text, sender, earlier_id, current_id, earlier_time, current_time
        else:
            yield ' '.join(text.split())


def _pending_replacement_message(db, state):
    history = _customer_sent_history(db, state['conversation_id'], state['message_id'])
    previous = next(history, '')
    courtesy = re.search(r"\byou(?: are|[’']re) welcome\b", previous, re.I)
    business = re.search(r'\b(?:replacement|refund|order|warranty|address|phone|photo|test|cancel|shipped|tracking|delivered|received)\b', previous, re.I)
    if courtesy and not business:
        previous = next(history, '')
    return previous if _SHIPMENT_PROMISE.search(previous) else ''


def _replacement_contact_fields(text):
    from .return_intake import _shipping_address
    from app.config import get_settings

    if get_settings().service_fault_slot_pilot_enabled:
        text = re.sub('[–—−]', '-', text)

    labels = {match[1].lower(): text[match.end():].split('\n', 1)[0].strip()
              for match in _CONTACT_LABEL.finditer(text)}
    # Imported contact details can run together on one line.
    address_text = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', text)
    compact_address = _COMPACT_ADDRESS.search(address_text)
    compact_name = bool(compact_address and re.search(
        rf'(?m)^[ \t]*{_CONTACT_NAME}[ \t]*$', address_text[:compact_address.start()].rstrip()))
    street = labels.get('shipping address', '')
    name = labels.get('recipient name', '')
    named_address = re.search(rf'(?m)^[ \t]*{_CONTACT_NAME}[ \t]*\n[ \t]*(?=\d{{1,6}}\s+)', text)
    has_address = bool((name and _shipping_address(street)) or (named_address and _shipping_address(text))
                       or compact_name)
    phone_values = (labels.get('phone', ''), labels.get('phone number', ''),
                    address_text[compact_address.end():] if compact_address else '')
    has_phone = bool(re.search(rf'(?m)^[ \t]*{_PHONE}', text)
                     or any(re.match(rf'\s*{_PHONE}', value) for value in phone_values))
    return has_address, has_phone


def _case_has_review_hold(state, db, cid):
    from .human_review import needs_manual_review

    current = (state.get('troubleshooting_progress') or {}).get('current') or {}
    followup = state.get('service_followup') or {}
    if (needs_manual_review(state) or state.get('service_stage') == 'manual_review'
            or current.get('status') == 'manual_review' or followup.get('requires_human_review')):
        return True
    issue_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_issue'").fetchone()
    return bool(issue_table and db.execute("""SELECT 1 FROM service_issue WHERE conversation_id=?
                              AND is_current=1 AND status='manual_review' LIMIT 1""", (cid,)).fetchone())


def _mail_orders(subject, stored, body):
    from .order_identifiers import extract_order_ids

    return set(extract_order_ids('\n'.join((subject or '', stored or '', current_customer_text(body)))))


def _known_order_scope(state):
    orders = {order.upper() for order in known_orders(state)}
    selected = ((state.get('service_order_context') or {}).get('selected_item') or {}).get('order_id')
    if selected:
        orders.add(selected.strip().upper())
    return orders


def _has_replacement_thread_columns(db):
    return _REPLACEMENT_THREAD_COLUMNS <= {column[1] for column in db.execute('PRAGMA table_info(emails)')}


def _direct_replacement_parent(state, db):
    """Find the latest sent parent and order scope without treating history as approval."""
    cid, mid = state.get('conversation_id'), state.get('message_id')
    context = next(_customer_sent_history(db, cid, mid, include_context=True), None)
    if context is None:
        return None
    text, sender, parent_id, current_id, parent_time, current_time = context
    rows = db.execute("""SELECT e.rowid, e.message_id, e.in_reply_to, e.subject, e.order_ids, e.body_text
         FROM emails e WHERE e.conversation_id=? AND (e.rowid=? OR
             ((julianday(e.email_time), e.rowid)>(?, ?) AND (julianday(e.email_time), e.rowid)<=(?, ?)))
         ORDER BY julianday(e.email_time), e.rowid""",
        (cid, parent_id, parent_time, parent_id, current_time, current_id)).fetchall()
    if not rows or rows[-1][2] != rows[0][1] or _case_has_review_hold(state, db, cid):
        return None
    if any(_CASE_CHANGE.search(current_customer_text(row[-1])) for row in rows):
        return None
    source = db.execute("""SELECT subject, order_ids, body_text FROM emails WHERE conversation_id=? AND message_id=?
         AND direction='收' AND lower(trim(from_email))=lower(trim(?)) AND (julianday(email_time), rowid)<(?, ?)""",
        (cid, rows[0][2], sender, parent_time, parent_id)).fetchone()
    anchored = _mail_orders(*rows[0][3:]) | (_mail_orders(*source) if source else set())
    orders = anchored | _known_order_scope(state)
    for row in rows[1:]:
        orders.update(_mail_orders(*row[3:]))
    return text, rows[0][1], anchored, orders


def _direct_replacement_context(state, db):
    if not _has_replacement_thread_columns(db):
        return None
    parent = _direct_replacement_parent(state, db)
    return (parent[0], parent[2]) if parent and len(parent[3]) <= 1 else ('', set())


def documented_single_light_replacement(state, body, order_id, db):
    """Continue a sent replacement commitment after the buyer supplies the requested photo."""
    import sqlite3

    mid = state.get('message_id')
    if not mid or not state.get('conversation_id') or _CONTACT_CHANGE.search(body):
        return None
    try:
        if not _has_replacement_thread_columns(db):
            return None
        parent = _direct_replacement_parent(state, db)
        if not parent or parent[2] != {order_id.upper()} or parent[3] != parent[2]:
            return None
        if not db.execute("""SELECT 1 FROM attachments WHERE email_id=? AND size>0
                             AND lower(mime_type) LIKE 'image/%' LIMIT 1""", (mid,)).fetchone():
            return None
    except sqlite3.Error:
        return None
    text, source_id, _, _ = parent
    text = ' '.join(text.split())
    approval_text = _POLITE_PHOTO_REQUEST.sub('', _CONTACT_OPTIONAL_QUESTIONS.sub('', text))
    if (not _SHIPPING_THEN_REPLACEMENT.search(text) or not _REPLACEMENT_PHOTO_REQUEST.search(text)
            or _CONTACT_APPROVAL_REQUIRED.search(approval_text)
            or _CONTACT_CHANGE.search(text)):
        return None
    has_address, has_phone = _replacement_contact_fields(body)
    fields = [] if has_address else ['recipient name', 'shipping address']
    if not has_phone:
        fields.append('phone number')
    return source_id, fields


def _reported_test_replacement(state, body, db=None):
    """Carry a failed check into an existing replacement review."""
    if (not state.get('conversation_id') or not state.get('message_id')
            or _CASE_CHANGE.search(body) or _CONTACT_CHANGE.search(body)
            or re.search(r'\b(?:different|another|unrelated) (?:spotlight|lamp|remote|transformer)\b', body, re.I)):
        return None
    remote_quote = remote_battery_failure_quote(body)
    comparison_quote = _symptom_quote(body, [_LIGHT_RUN_COMPARISON])
    light_quote = observed_symptom_quote(body) if comparison_quote else ''
    light_out = re.search(r'\b(?:spotlights?|lights?)\b[^.!?]{0,45}\bburn(?:ed|t) out\b', light_quote, re.I)
    if not (remote_quote or light_out):
        return None
    if db is None:
        from app.db import get_db
        db = get_db()
    if db is None or not _has_replacement_thread_columns(db) or not (context := _direct_replacement_parent(state, db)):
        return None
    parent, source_id, anchored, orders = context
    replacement = _SHIPMENT_PROMISE.search(parent) or re.search(
        r'\bwe (?:will|can) send (?:you )?the replacement\b', parent, re.I)
    if ((anchored and orders - anchored) or not replacement
            or not _REPLACEMENT_MEDIA_REQUEST.search(parent)
            or not re.search(r'\b(?:shipping address|address and phone)\b', parent, re.I)):
        return None
    media_kind = 'video' if remote_quote else 'photo'
    media_prefix = 'video/%' if remote_quote else 'image/%'
    attachment_columns = {column[1] for column in db.execute('PRAGMA table_info(attachments)')}
    received = ({'email_id','mime_type','size'} <= attachment_columns
                and db.execute("SELECT 1 FROM attachments WHERE email_id=? AND lower(mime_type) LIKE ? AND size>0 LIMIT 1",
                               (state['message_id'], media_prefix)).fetchone())
    link = remote_quote and _VIDEO_FILENAME.search(body) and re.search(r'https?://[^\s<>]+', body, re.I)
    status = 'present_unreviewed' if received else 'link_unverified' if link else 'not_confirmed'
    return {'component': 'remote' if remote_quote else 'spotlight', 'symptom_quote': remote_quote or light_quote,
            'source_message_id': source_id, 'observation_message_id': state['message_id'],
            'attachment_status': status, 'media_kind': media_kind,
            **({'comparison_quote': comparison_quote} if not remote_quote else {}),
            'order_selection_required': len(orders) != 1}


def _scoped_sensor_modes(state, db):
    cid, mid = state['conversation_id'], state['message_id']
    if not _REPLACEMENT_THREAD_COLUMNS <= {column[1] for column in db.execute('PRAGMA table_info(emails)')}:
        return False
    history = list(_customer_sent_history(db, cid, mid, include_context=True, limit=3))
    if len(history) < 2 or _case_has_review_hold(state, db, cid):
        return False
    check, offer, *earlier = history
    offer_text, sender, offer_id, current_id, offer_time, current_time = offer
    if (not _DELIVERY_AND_USE.search(' '.join(check[0].split())) or not _SHIPMENT_PROMISE.search(offer_text)
            or not any(_SENSOR_REPLACEMENT.search(item[0]) for item in (offer, *earlier))):
        return False
    linked_inbound = db.execute("""SELECT previous.subject, previous.order_ids, previous.body_text
         FROM emails inbound JOIN emails previous
         ON previous.conversation_id=inbound.conversation_id AND previous.message_id=inbound.in_reply_to
         WHERE inbound.rowid=? AND previous.direction='收' AND lower(trim(previous.from_email))=lower(trim(?))
           AND (julianday(previous.email_time),previous.rowid)<(?, ?)""", (current_id, sender, offer_time, offer_id)).fetchone()
    if not linked_inbound or _CASE_CHANGE.search(current_customer_text(linked_inbound[-1])):
        return False
    rows = db.execute("""SELECT e.rowid, e.in_reply_to, e.subject, e.order_ids, e.body_text FROM emails e
         WHERE e.conversation_id=? AND (julianday(e.email_time), e.rowid) BETWEEN (?, ?) AND (?, ?)
         ORDER BY julianday(e.email_time), e.rowid""", (cid, offer_time, offer_id, current_time, current_id)).fetchall()
    if not rows or rows[0][0] != offer_id or not rows[0][1]:
        return False
    if not any(row[0] == check[2] and row[1] == rows[0][1] for row in rows):
        return False
    anchored = _mail_orders(*rows[0][2:])
    orders = _known_order_scope(state) | _mail_orders(*linked_inbound)
    for row in rows:
        orders.update(_mail_orders(*row[2:]))
    if len(anchored) != 1 or orders != anchored:
        return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone():
        return False
    return bool(db.execute("SELECT 1 FROM attachments WHERE email_id=? AND lower(mime_type) LIKE 'video/%' LIMIT 1",
                           (mid,)).fetchone())


def _replacement_evidence_followup(state, body, db):
    cid, mid = state.get('conversation_id'), state.get('message_id')
    if not cid or not mid or _CASE_CHANGE.search(body) or _CONTACT_CHANGE.search(body):
        return ''
    compact = ' '.join(body.split())
    thanks = _PLAIN_THANKS.fullmatch(_MAIL_SIGNATURE.sub('', compact).strip())
    remote = (_REMOTE_TEST_REPORT.search(compact) and re.search(r'\bchecked each battery\b', compact, re.I)
              and re.search(r'\bboth remotes be replaced\b', compact, re.I) and all(_replacement_contact_fields(body)))
    mount = _MOUNT_RECEIPT.search(compact) and _MOUNT_MISSING.search(compact)
    modes = _MODE_FAILURE.search(compact)
    if not (thanks or remote or mount or modes):
        return ''
    if db is None:
        from app.db import get_db
        db = get_db()
    if db is None:
        return ''
    if modes and _scoped_sensor_modes(state, db):
        return 'replacement_sensor_modes_followup'
    parent, orders = _direct_replacement_context(state, db) or ('', set())
    if thanks and _SHIPMENT_PROMISE.search(parent) and _RECEIPT_CHECK_REQUEST.search(parent):
        return 'replacement_receipt_check_pending'
    if (remote and len(orders) == 1 and _REMOTE_REPLACEMENT_TEST.search(parent) and _CONTACT_PROMISE.search(parent)
            and re.search(r'\b(?:we have located your order|we found your order)\b', parent, re.I)
            and re.search(r'\bremote controls? in (?:two|2) different colors\b', parent, re.I)
            and all(re.search(r'\b' + field + r'\b', parent, re.I) for field in ('shipping address', 'phone number'))
            and not _CONTACT_APPROVAL_REQUIRED.search(_REMOTE_REPLACEMENT_TEST.sub('', re.sub(
                r'\bif it is the black remote\b[^.!?]*[.!?]', '', parent, flags=re.I)))):
        return 'replacement_remote_test_followup'
    if mount and len(orders) == 1 and _SHIPMENT_PROMISE.search(parent):
        return 'replacement_transformer_mount_missing'
    return ''


def _promised_replacement_contact(state, body, db):
    from .human_review import needs_manual_review
    from .order_identifiers import extract_order_ids
    from app.config import get_settings

    pilot = get_settings().service_fault_slot_pilot_enabled
    if pilot:
        body = re.sub('[–—−]', '-', body)

    cid, mid = state.get('conversation_id'), state.get('message_id')
    order_context = state.get('service_order_context') or {}
    selected_order = ((order_context.get('selected_item') or {}).get('order_id') or '').strip().upper()
    if (not cid or not mid or order_context.get('status') != 'found' or not selected_order
            or _CASE_CHANGE.search(body) or _CONTACT_CHANGE.search(body) or needs_manual_review(state)
            or not (re.search(_PHONE, body) or re.search(r'\b\d{5}(?:-\d{4})?\b', body))):
        return '', ''
    has_address, has_phone = _replacement_contact_fields(body)
    if not (has_address or has_phone):
        return '', ''
    if db is None:
        from app.db import get_db
        db = get_db()
    required_columns = {'to_email', 'from_email', 'subject', 'order_ids', 'in_reply_to'}
    if db is None or not required_columns <= {column[1] for column in db.execute('PRAGMA table_info(emails)')}:
        return '', ''
    context = next(_customer_sent_history(db, cid, mid, include_context=True), None)
    if context is None:
        return '', ''
    sent, sender, earlier_id, current_id, earlier_time, current_time = context
    promise = _CONTACT_PROMISE.search(sent) or (_GOODWILL_PROMISE.search(sent) if pilot else None)
    if (not promise or not re.search(r'\bshipping address\b', sent, re.I)
            or not re.search(r'\bphone number\b', sent, re.I)):
        return '', ''
    candidates = db.execute("""SELECT rowid, message_id, in_reply_to, subject, order_ids, body_text, from_email
         FROM emails WHERE conversation_id=? AND
           (rowid=? OR (direction='收' AND (julianday(email_time), rowid) > (?, ?)
                                     AND (julianday(email_time), rowid) <= (?, ?)))
         ORDER BY julianday(email_time), rowid""",
        (cid, earlier_id, earlier_time, earlier_id, current_time, current_id)).fetchall()
    if len(candidates) < 2:
        return '', ''
    offer, current = candidates[0], candidates[-1]
    if (offer[0] != earlier_id or current[0] != current_id or current[2] != offer[1]
            or any(order.upper() != selected_order for order in known_orders(state))
            or _CONTACT_APPROVAL_REQUIRED.search(sent)):
        return 'replacement_contact_manual_review', ''
    for index, (_, _, _, subject, stored_orders, text, _) in enumerate(candidates):
        orders = set(extract_order_ids('\n'.join((subject or '', stored_orders or '', current_customer_text(text)))))
        if orders - {selected_order} or (index == 0 and orders != {selected_order}):
            return 'replacement_contact_manual_review', ''
    progress = (state.get('troubleshooting_progress') or {}).get('current') or {}
    issue_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_issue'").fetchone()
    if (progress.get('status') == 'manual_review' or state.get('service_stage') == 'manual_review'
            or (issue_table and db.execute("""SELECT 1 FROM service_issue
                      WHERE conversation_id=? AND is_current=1 AND status='manual_review' LIMIT 1""", (cid,)).fetchone())):
        return 'replacement_contact_manual_review', ''
    if has_phone and not has_address and not _CONTACT_PHONE_ONLY.fullmatch(body):
        return '', ''
    if not (has_phone and has_address) and len(candidates) > 2:
        # Pair a phone-only reply with the recipient and address from the
        # immediate inbound update, after the same sent checklist.
        _, _, reply_to, _, _, prior_body, prior_sender = candidates[-2]
        if reply_to != offer[1] or (prior_sender or '').strip().casefold() != sender.strip().casefold():
            return 'replacement_contact_manual_review', ''
        paired = current_customer_text(prior_body)
        if not (_CONTACT_CHANGE.search(paired) or current_transaction_request(paired)):
            if not has_address:
                has_address, _ = _replacement_contact_fields(paired)
            elif _CONTACT_PHONE_ONLY.fullmatch(paired):
                has_phone = True
    if not has_address:
        return '', ''
    item = ' '.join(promise.groups()).lower() if promise['part'] else ''
    reason = 'replacement_promised_contact_complete' if has_phone else 'replacement_promised_phone_needed'
    return reason, item


def _direct_photo_request_context(db, cid, mid):
    """Use a legacy direct reference only to identify what submitted photos concern."""
    row = db.execute("""SELECT previous.body_text, current.from_email, previous.rowid, current.rowid,
                julianday(previous.email_time), julianday(current.email_time)
        FROM emails current JOIN emails previous ON previous.message_id=current.in_reply_to
              AND previous.conversation_id=current.conversation_id
        WHERE current.conversation_id=? AND current.message_id=? AND current.direction='收'
          AND previous.direction='发' AND coalesce(previous.send_status,'')=''
          AND trim(current.from_email)<>'' AND lower(trim(previous.to_email))=lower(trim(current.from_email))
          AND (julianday(previous.email_time),previous.rowid)<(julianday(current.email_time),current.rowid)""",
        (cid, mid)).fetchone()
    if row is None:
        return False
    previous_body, sender, earlier_id, current_id, earlier_time, current_time = row
    request = ' '.join(current_customer_text(previous_body or '').split())
    return bool(_REQUESTED_PHOTO.search(request)
                and not _case_changed_after(db, cid, sender, earlier_id, current_id, earlier_time, current_time))


def _current_image(db, mid, *, non_inline=False):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'attachments' not in tables:
        return False
    if non_inline:
        return bool('image_order_task' in tables and db.execute("""SELECT 1 FROM attachments a
            JOIN image_order_task t ON t.attachment_id=a.id AND t.message_id=a.email_id
            WHERE a.email_id=? AND lower(a.mime_type) LIKE 'image/%' AND t.is_inline=0 LIMIT 1""", (mid,)).fetchone())
    return bool(db.execute("SELECT 1 FROM attachments WHERE email_id=? AND lower(mime_type) LIKE 'image/%' LIMIT 1",
                           (mid,)).fetchone())


def _requested_case_media_kind(state):
    from .human_review import needs_manual_review

    context = state.get('customer_statement_context') or {}
    request = context.get('requested_case_media') or {}
    kind = request.get('media_kind')
    current = (state.get('troubleshooting_progress') or {}).get('current') or {}
    if (kind in ('photo', 'video') and request.get('request_message_id') and state.get('message_id')
            and context.get('attachment_status') == 'present_unreviewed' and context.get('attachment_count')
            and state['message_id'] in (context.get('attachment_message_ids') or [])
            and not needs_manual_review(state) and current.get('status') != 'manual_review'):
        return kind
    return ''


def _pure_receipt_report(text, prefix, *, package_only):
    remainder = _RECEIPT_FROM_SUPPORT.sub('', text[prefix.end():].strip())
    remainder = _RECEIPT_TIME.sub('', remainder.strip()).strip()
    reports_condition = False
    for clause in re.split(r'[.!]+', remainder):
        clause = clause.strip(' ,')
        if not clause:
            continue
        if _RECEIPT_CONDITION.fullmatch(clause):
            reports_condition = True
        elif not (_RECEIPT_NOT_TESTED.fullmatch(clause) or _RECEIPT_COURTESY.fullmatch(clause)):
            return False
    return reports_condition or not package_only


def _customer_update(state, body, db):
    from app.config import get_settings

    current = (state.get('troubleshooting_progress') or {}).get('current') or {}
    if not get_settings().service_fault_slot_pilot_enabled or current.get('status') == 'manual_review':
        return ''
    text = ' '.join(re.sub(r'https?://\S+', '', body).split())
    concerns = re.sub(r'\bthank you for (?:the )?(?:follow[ -]up )?suggestion\b', 'Thank you', text, flags=re.I)
    if ('?' in text or _NEW_CONCERN.search(concerns) or _CASE_CHANGE.search(text)
            or re.search(r'\b(?:please|can you|could you|refund|return|cancel|wiring diagram|instructions)\b', text, re.I)):
        return ''
    if re.fullmatch(r"(?:that[’']s|this is) disappointing[.!…, ]*(?:i guess )?better than nothing[.!…, ]*", text, re.I):
        return 'thread_feedback_acknowledged'
    purchase = (re.match(r'^(?:thanks|thank you)\b', text, re.I)
                and re.search(r'\b(?:just bought|already received)\b', text, re.I)
                and re.search(r'\b(?:wish me luck|looking forward to (?:a )?long association)\b', text, re.I))
    if purchase:
        return 'customer_purchase_acknowledged'
    praise = re.search(r'\b(?:fabulous|excellent|wonderful|great) customer service\b', text, re.I)
    if praise and re.search(r'\border from you again\b', text, re.I) and state.get('conversation_id') and state.get('message_id'):
        if db is None:
            from app.db import get_db
            db = get_db()
        previous = next(_customer_sent_history(db, state['conversation_id'], state['message_id']), '')
        if _SHIPMENT_PROMISE.search(previous) and re.search(r'\bconfirm\b[^.!?]{0,55}\baddress\b', previous, re.I):
            return 'replacement_address_confirmation_needed'
    return ''


def _thread_update(state, body, db, *, reports_receipt=False):
    progress = (state.get('troubleshooting_progress') or {}).get('current') or {}
    if progress.get('status') == 'manual_review':
        return ''
    from app.config import get_settings
    pilot = get_settings().service_fault_slot_pilot_enabled
    text = _MAIL_SIGNATURE.sub('', ' '.join(body.split())).strip()
    gmail_reaction = False
    if pilot:
        text = re.sub(r'\s+Not Generated by AI\.\s*(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:https?://|www\.)\S+)?$', '', text, flags=re.I).strip()
        if re.fullmatch(r'👍\s+[^?]{1,100} reacted via Gmail\s*<https://[^>]+>', text):
            gmail_reaction = True
            text = 'Thank you.'
    received = bool(_RECEIVED_UPDATE.search(text) and not _NON_PRODUCT_RECEIPT.search(text))
    working = bool(_WORKING_UPDATE.search(text)) and not _AWAITING_TEST.search(text)
    acknowledgment = bool(_SHORT_ACK.fullmatch(text) or (pilot and _SERVICE_THANKS.fullmatch(text)))
    photo_submission = not text or bool(_PHOTO_SUBMISSION.search(text))
    cid, mid = state.get('conversation_id'), state.get('message_id')
    if not cid or not mid or not (received or reports_receipt or working or acknowledgment or photo_submission):
        return ''
    from .human_review import needs_manual_review

    mixed_result = working and re.search(r'\b(?:but|except|however|although)\b', text, re.I)
    if (needs_manual_review(state) or _NEW_CONCERN.search(text) or _CASE_CHANGE.search(text) or _WORKING_UNCERTAIN.search(text)
            or mixed_result or '?' in text):
        return ''
    if db is None:
        from app.db import get_db
        db = get_db()
    if db is None:
        return ''

    history = _customer_sent_history(db, cid, mid)
    previous = next(history, '')
    image = _current_image(db, mid, non_inline=not text)
    if pilot and not image and not text and _REQUESTED_PHOTO.search(previous):
        image = _current_image(db, mid)
    if (image and not photo_submission) or (photo_submission and not image):
        return ''
    if image:
        recent_request = _REQUESTED_PHOTO.search(previous)
        plain_submission = _PHOTO_SUBMISSION.fullmatch(text.rstrip('.! '))
        direct_context = (not recent_request and plain_submission and _current_image(db, mid, non_inline=True)
                          and _direct_photo_request_context(db, cid, mid))
        return 'requested_case_photo_received' if recent_request or direct_context else ''
    if not previous:
        return 'customer_reports_product_receipt' if reports_receipt else ''
    if (received and working and _COURTESY_REPLY.search(previous) and not _CASE_CHANGE.search(previous)
            and not re.search(r'\bplease provide\b', previous, re.I)):
        if not (_SHIPMENT_PROMISE.search(previous) or _DELIVERY_AND_USE.search(previous)):
            previous = next(history, '')
    replacement = _SHIPMENT_PROMISE.search(previous) or _DELIVERY_AND_USE.search(previous)
    if received and replacement:
        return 'replacement_received_working' if working else 'replacement_received_awaiting_test'
    if working and (replacement or _CHECK_WORKING.search(previous)):
        return 'thread_customer_confirmed_working'
    if acknowledgment and (_SHIPMENT_PROMISE.search(previous) or (pilot and _pending_replacement_message(db, state))):
        return 'replacement_update_acknowledged'
    if pilot and acknowledgment and (gmail_reaction or not _SHORT_ACK.fullmatch(text)):
        return 'thread_courtesy_acknowledged'
    if reports_receipt:
        return 'customer_reports_product_receipt'
    return ''


def _replacement_followup(state, body, db):
    compact = ' '.join(body.split())
    negative = re.fullmatch(r'(?:(?:hi|hello)[.,! ]+)?(?:unfortunately\s+not|no)[.! ]*'
                            r'(?:sent from my (?:iphone|ipad|android)[.! ]*)?', compact, re.I)
    brackets = (re.search(r'\bI received the (?:replacement |metal )*brackets\b', compact, re.I)
                and re.search(r'\b(?:suggestion|suggest|should)\b[^.!?]{0,70}\bthicker\b', compact, re.I))
    photocell = re.search(r'\bplease send (?:me |us )?(?:a )?(?:new|replacement) photocell\b', compact, re.I)
    cid, mid = state.get('conversation_id'), state.get('message_id')
    if (not (negative or brackets or photocell) or not cid or not mid or _CASE_CHANGE.search(compact)
            or re.search(r'\b(?:refund|return|cancel|instead|warranty)\b', compact, re.I)
            or (not photocell and current_transaction_request(body))):
        return ''
    from .human_review import needs_manual_review

    if needs_manual_review(state):
        return ''
    if db is None:
        from app.db import get_db
        db = get_db()
    if db is None:
        return ''
    previous = _previous_outbound(db, cid, mid)
    if not previous or previous[1] not in ('已发送', 'sent'):
        return ''
    prior = ' '.join(current_customer_text(previous[0]).split())
    if _DELIVERY_AND_USE.search(prior):
        if negative:
            return 'replacement_followup_ambiguous'
        if brackets and not re.search(r'\b(?:arrived|are|were|have already)\s+(?:bent|broken|damaged)\b', compact, re.I):
            return 'replacement_bracket_feedback'
    if photocell and re.search(
            r"\b(?:we will|we['’]ll)\s+(?:send|ship)\s+(?:one|1|a)\s+(?:replacement\s+)?photocell(?: sensor)?\s+to replace it\b",
            prior, re.I):
        context = _direct_replacement_context(state, db)
        if context is None:
            return 'replacement_photocell_already_promised'
        return 'replacement_photocell_receipt_check' if context[0] else ''
    return ''


def replacement_thanks(state, db=None):
    """Close only a bounded acknowledgement of the latest delivered replacement promise."""
    if state.get('error') or state.get('deferred') or state.get('service_flow_mode') not in ('shadow', 'enforce'):
        return False
    body = current_customer_text(state.get('body_text') or '').replace('’', "'")
    parts = [part.strip() for part in re.split(r'[.!。！\n]+', body) if part.strip()]
    signature = ''
    if len(parts) > 1 and re.fullmatch(r'[A-Z][a-z]{1,30}(?: [A-Z][a-z]{1,30})?', parts[-1]):
        signature = parts.pop()
    name = state.get('customer_name') or ''
    parts = [part for part in parts if not (name and part.casefold() in (name.casefold(), name.split()[0].casefold()))]
    acknowledgement = r"(?:thank you(?: so much| very much)?|thanks(?: so much| a lot)?|谢谢(?:您|你)?|非常感谢)"
    if not parts or not all(re.fullmatch(
        acknowledgement + r"(?:\s*,?\s*i didn't know you could replace the bulb)?\s*,?",
        part, re.I) for part in parts):
        return False
    cid, mid = state.get('conversation_id'), state.get('message_id')
    if not cid or not mid:
        return False
    if db is None:
        from app.db import get_db
        db = get_db()
    if db is None or _replacement_evidence_followup(state, body, db) == 'replacement_receipt_check_pending':
        return False
    if signature and signature.casefold() not in (name.casefold(), name.split()[0].casefold() if name else ''):
        prior = db.execute("""SELECT p.body_text FROM emails p JOIN emails c
            ON p.conversation_id=c.conversation_id
            WHERE c.conversation_id=? AND c.message_id=? AND p.direction='收'
              AND julianday(p.email_time)<julianday(c.email_time)""", (cid,mid)).fetchall()
        if not any(signature in [line.strip() for line in current_customer_text(row[0]).splitlines()] for row in prior):
            return False
    previous = db.execute("""SELECT p.body_text FROM emails p JOIN emails c
        ON p.conversation_id=c.conversation_id
        WHERE c.conversation_id=? AND c.message_id=? AND c.direction='收'
          AND p.direction='发' AND p.send_status IN ('已发送','sent')
          AND (julianday(p.email_time)<julianday(c.email_time)
            OR (julianday(p.email_time)=julianday(c.email_time) AND p.rowid<c.rowid))
        ORDER BY julianday(p.email_time) DESC,p.rowid DESC LIMIT 1""", (cid, mid)).fetchone()
    return bool(previous and re.search(
        r"\b(?:we will|we'll|we have|we've)\s+(?:arrange|send|ship|sent|shipped|arranged)\b"
        r"[^.!?\n]{0,160}\breplacement\b|(?:已安排|将安排|会安排).{0,30}补发",
        current_customer_text(previous[0]), re.I))


def match(state, db=None):
    if state.get('deferred') or state.get('error') or state.get('service_flow_mode') not in ('shadow', 'enforce'):
        return ''
    body = current_customer_text(state.get('body_text') or '')
    if safety := current_manual_review_quote(body):
        return ''
    if reason := _replacement_followup(state, body, db):
        return reason
    if current_transaction_request(body):
        return ''
    if update := _customer_update(state, body, db):
        return update
    if reason := _replacement_evidence_followup(state, body, db):
        return reason
    if _reported_test_replacement(state, body, db):
        return 'reported_test_replacement_followup'
    if _requested_case_media_kind(state):
        return 'requested_case_photo_received'
    reason, _ = _promised_replacement_contact(state, body, db)
    if reason:
        return reason
    document = (state.get('customer_statement_context') or {}).get('order_document') or {}
    if document.get('status') == 'present_unverified' and (state.get('service_order_context') or {}).get('status') != 'found':
        return 'order_document_received'
    if replacement_thanks(state, db):
        return 'replacement_thanks_no_reply'
    receipt_body = _MAIL_SIGNATURE.sub('', body.strip()).rstrip()
    receipt_text = ' '.join(_RECEIPT_SIGNOFF.sub('', receipt_body).split())
    product_receipt = _REPORTED_PRODUCT_RECEIPT.match(receipt_text)
    package_receipt = _REPORTED_PACKAGE_WITH_PRODUCT.match(receipt_text)
    reports_receipt = False
    if prefix := product_receipt or package_receipt:
        pending = state.get('service_followup_context') or {}
        followup = state.get('service_followup') or {}
        if (pending.get('pending_next_step') or followup.get('pending_next_step')
                or followup.get('requires_human_review') or state.get('return_plan') or state.get('refund_plan')
                or not _pure_receipt_report(receipt_text, prefix, package_only=not product_receipt)):
            return ''
        reports_receipt = True
    if (_REPLACEMENT_RECEIVED.search(body) and _WORKING.search(body)
            and not re.search(r"\b(?:not|never|still|but|haven.t|hasn.t|isn.t|except)\b", body, re.I)):
        return 'replacement_received_working'
    if reason := _thread_update(state, body, db, reports_receipt=reports_receipt):
        return reason
    if re.search(r'\b(?:update|status|tracking)\b.{0,45}\breplacement\b'
                 r'|\breplacement\b.{0,65}\b(?:update|status|tracking)\b', body, re.I | re.S):
        return 'replacement_progress' if state.get('conversation_id') and state.get('message_id') else ''
    wrong_item_photos = (re.search(r'\b(?:photos?|pictures?|images?)\b', body, re.I)
                         and re.search(r'\bwrong item\b', body, re.I))
    shipping_details = all(re.search(pattern, body, re.I | re.M) for pattern in (
        r'^\s*recipient name:\s*\S+', r'^\s*shipping address:\s*\S+', r'^\s*phone(?: number)?:\s*\S+'))
    if not shipping_details:
        from .light_out import complete_shipping
        shipping_details = complete_shipping(body)
    phone_only = re.match(r'^\s*(?:phone(?: number)?\s*[:=]\s*)?' + _PHONE, body, re.I)
    compact = ' '.join(body.split())
    address_text = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', compact)
    address_and_phone = bool(_COMPACT_ADDRESS.search(address_text) and re.search(_PHONE, body))
    contact_only = (phone_only or address_and_phone) and len(body) <= 360 and not re.search(
        r'\?|\b(?:please|refund|damaged|broken|still|problem)\b', body, re.I)
    refund_confirmation = _REFUND_CONFIRMATION.match(body)
    return_destination = _RETURN_DESTINATION.search(compact) and re.search(
        r'\b(?:pay|paying|cover)\b[^.!?\n]{0,24}\b(?:return shipping|shipping to return)\b', compact, re.I)
    if not (wrong_item_photos or shipping_details or contact_only or refund_confirmation or return_destination):
        return ''
    cid, mid = state.get('conversation_id'), state.get('message_id')
    if not cid or not mid:
        return ''
    if db is None:
        from app.db import get_db
        db = get_db()
    if (wrong_item_photos
            and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone()
            and db.execute("""SELECT 1 FROM attachments a JOIN emails e ON e.message_id=a.email_id
                              WHERE e.conversation_id=? AND e.message_id=? AND e.direction='收'
                                AND a.mime_type LIKE 'image/%'""",
                           (cid, mid)).fetchone()):
        return 'wrong_replacement_photos_received'
    previous = _previous_outbound(db, cid, mid)
    if previous:
        request = current_customer_text(previous[0])
        if previous[1] in ('已发送', 'sent'):
            if refund_confirmation and len(known_orders(state)) == 1:
                percent = next(value for value in refund_confirmation.groups() if value)
                if (not re.search(r'\b(?:not|never|instead|but|cancel)\b', body, re.I)
                        and re.search(r'\b(?:confirm|double.check|is that right)\b', request, re.I)
                        and re.search(r'(?<!\d)' + percent + r'\s*%\s*refund\b', request, re.I)):
                    return 'refund_choice_receipt'
            if return_destination and re.search(r'\b(?:pay|cover)\b[^.!?\n]{0,25}\breturn shipping\b', request, re.I):
                return 'return_destination_requires_review'
        if re.search(r'\breplacement shipment\b', request, re.I):
            asks_address = re.search(r'\bshipping address\b', request, re.I)
            if shipping_details and asks_address:
                return 'replacement_shipping_details_received'
            # Old imported outbound records have no status. A phone-only turn
            # is accepted only after a confirmed sent request for that field.
            if contact_only and address_and_phone and asks_address and previous[1] in (None, '', '已发送', 'sent'):
                return 'replacement_contact_details_received'
            if contact_only and phone_only and previous[1] in ('已发送', 'sent'):
                direct_request = re.search(r'\b(?:still need|provide|confirm|share)\b[^.!?\n]{0,45}\bphone number\b', request, re.I)
                checklist_request = asks_address and re.search(
                    r'\b(?:provide|send|share) the following (?:information|details)\s*[:?]?\s*\n'
                    r'(?:[ \t]*(?:[-*•]|\d+[.)])[^\n]*\n)*'
                    r'[ \t]*(?:[-*•]|\d+[.)])[ \t]*phone(?: number)?\b', request, re.I)
                if direct_request or checklist_request:
                    return 'replacement_contact_details_received'
    return ''


def _lookup_tracking(cid, request_key, order_id):
    import httpx
    from app.config import get_settings
    from .run_budget import remaining_seconds

    base = get_settings().order_item_sync_base_url.rstrip('/')
    path = f'{quote(cid, safe="")}/reshipments/{quote(request_key, safe="")}/tracking'
    timeout = remaining_seconds(10.0)
    try:
        response = httpx.get(f'{base}/{path}', params={'original_order_id': order_id}, timeout=timeout)
        if response.status_code != 200:
            return []
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return []
    if not isinstance(data, dict) or data.get('status') != 'tracking_verified' or not isinstance(data.get('tracking'), list):
        return []
    return list(dict.fromkeys(value for value in data['tracking']
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{4,59}', value)))


def replacement_record(state, db=None):
    known = known_orders(state)
    cid = state.get('conversation_id')
    if not known or not cid:
        return 'unverified', []
    if db is None:
        from app.db import get_db
        db = get_db()
    markers = ','.join('?' for _ in known)
    args = (cid, *known)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reshipments'").fetchone():
        linked = db.execute(f"""SELECT request_key, original_order_id FROM reshipments
          WHERE conversation_id=? AND original_order_id IN ({markers}) AND status='created' LIMIT 2""", args).fetchall()
        if len(linked) > 1:
            return 'unverified', []
        if linked:
            tracking = _lookup_tracking(cid, *linked[0])
            return ('tracking_verified', tracking) if tracking else ('unverified', [])
    records = db.execute(f"""SELECT order_id, tracking_number, mcf_tracking_number FROM returns
        WHERE conversation_id=? AND order_id IN ({markers})
          AND action_type IN ('replace','resend','resend_plus_discount')
          AND status IN ('shipped','received','completed')""", args).fetchall()
    # Multiple fulfillment records are ambiguous, even when one contains tracking.
    if len(records) == 1:
        tracking = list(dict.fromkeys(value.strip() for value in records[0][1:]
            if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{4,59}', value.strip())))
        if tracking:
            return 'tracking_verified', tracking
    return 'unverified', []


def render(state, reason, db=None):
    stage, intent = 'troubleshooting', 'A'
    followup = {'kind': reason, 'requires_human_review': False, 'customer_reply_required': True}
    if reason == 'replacement_thanks_no_reply':
        stage, text = 'no_reply', ''
        followup['customer_reply_required'] = False
        actions = ['客户仅致谢，本轮无需回复；继续按原补发安排跟进履约。']
    elif reason == 'replacement_received_working':
        stage = 'resolved'
        text = 'Thanks for letting us know the replacement arrived and is working properly. I’m glad it’s working for you!'
        actions = ['客户已确认换件收到且正常，可结案。']
    elif reason == 'thread_customer_confirmed_working':
        stage = 'resolved'
        text = 'Thank you for the update. I’m glad to hear it’s working again. Please let us know if you need more help.'
        actions = ['客户确认同案问题已恢复。记录结果，避免重复排查。']
    elif reason == 'replacement_received_awaiting_test':
        stage = 'clarifying_issue'
        text = ('Thank you for letting us know it arrived. When you have a chance to try it, '
                'could you let us know whether it’s working properly?')
        actions = ['客户确认到货。使用状态尚未确认，只询使用结果。']
    elif reason == 'replacement_update_acknowledged':
        stage = 'knowledge_reply'
        text = 'You’re welcome. Thank you for keeping us updated.'
        actions = ['保留原补发流程及待核实状态。本轮只确认已收到客户的回复。']
        from app.config import get_settings
        if get_settings().service_fault_slot_pilot_enabled:
            if db is None:
                from app.db import get_db
                db = get_db()
            previous = _pending_replacement_message(db, state)
            if previous:
                text = 'You’re welcome. Please let us know once you receive the replacement.'
    elif reason == 'thread_courtesy_acknowledged':
        stage = 'knowledge_reply'
        text = 'You’re very welcome. Please let us know if you need any further help.'
        actions = ['本轮为同客户实发邮件后的礼貌回应，保留原事项及待办。']
    elif reason == 'thread_feedback_acknowledged':
        stage = 'knowledge_reply'
        text = 'We understand that this outcome is disappointing. Thank you for sharing your feedback. Please let us know if you need any further help.'
        actions = ['回应客户对前轮结果的感受，保留原事项和既有处理条件。']
        if db is None:
            from app.db import get_db
            db = get_db()
        previous = next(_customer_sent_history(db, state['conversation_id'], state['message_id']), '')
        if re.search(r'\bdiscount code\b', previous, re.I) and re.search(r'\b(?:new|next) order\b', previous, re.I):
            text = ('We understand that this outcome is disappointing. Please contact us before placing your next order '
                    'so we can help with the offer we discussed. Let us know if you need any other assistance.')
            actions = ['回应客户感受，并承接同案实发邮件已提供的下次订单优惠安排，不新增优惠或执行退款。']
    elif reason == 'customer_purchase_acknowledged':
        stage = 'knowledge_reply'
        text = 'Thank you for choosing SUNVIE and for the update. We hope you enjoy your new setup. Please let us know if you need any help.'
        if re.search(r'\bwish me luck installing\b', current_customer_text(state.get('body_text') or ''), re.I):
            text = 'Thank you for choosing SUNVIE. We hope your installation goes smoothly. Please let us know if you have any questions while installing.'
        actions = ['记录客户自述的新购或收货进展，本轮只回应反馈。']
    elif reason == 'replacement_address_confirmation_needed':
        if match(state, db) != reason:
            from .human_review import internal_review
            return internal_review({**state, 'service_review_reason': 'replacement_contact_context_changed'})
        stage = 'clarifying_issue'
        text = 'Thank you for your kind words. Could you confirm that the shipping address we asked about is correct?'
        followup['missing_slot'] = 'shipping_confirmation'
        actions = ['沿用同案已发出的配送地址核对，只补地址确认，不将表扬视为地址确认。']
    elif reason == 'replacement_receipt_check_pending':
        stage = 'clarifying_issue'
        text = ('You’re welcome. Once you receive the replacement, please let us know. '
                'After you’ve tried it, could you tell us whether it resolves the issue?')
        actions = ['沿用实发邮件的到货反馈要求，等待客户确认；发货状态仍需核实。']
    elif reason == 'customer_reports_product_receipt':
        stage = 'knowledge_reply'
        text = 'Thank you for letting us know it arrived. We’re glad to hear it. If anything comes up as you use it, please let us know.'
        actions = ['记录客户自述已收件。没有经核验的履约记录，不确认发货或结案。']
    elif reason == 'requested_case_photo_received':
        stage = 'manual_review'
        kind = _requested_case_media_kind(state)
        context = state.get('customer_statement_context') or {}
        media = ('photos' if kind in ('', 'photo') and context.get('attachment_count', 0) > 1 else kind or 'photo')
        text = (f'Thank you for sending the {media}. We’ll review what you sent alongside the details we discussed '
                'before advising on the next step.') if kind else (
                f'Thank you for sending the {media}. We’ll check it alongside the details we discussed before advising on the next step.')
        followup.update(requires_human_review=True, attachment_status='present_unreviewed')
        actions = [f'沿用已发送的取证要求，核对当前{"视频" if kind == "video" else "图片"}和已有资料后再处理。']
    elif reason == 'replacement_shipping_details_received':
        stage = 'verifying_replacement_fulfillment'
        text = ''
        followup['customer_reply_required'] = False
        actions = ['使用已收到的收件资料推进已有补发安排，关联原订单和已有补发记录，避免重复补发。']
    elif reason == 'replacement_contact_details_received':
        stage = 'verifying_replacement_fulfillment'
        text = 'Thank you for sending the requested contact details. We’ll review them for your replacement.'
        followup.update(kind='replacement_shipping_details_received', requires_human_review=True)
        actions = ['合并已有收件资料，核实原订单及补发记录后再处理，避免重复补发。']
    elif reason == 'replacement_remote_test_followup':
        stage = 'verifying_replacement_fulfillment'
        text = ('Thank you for testing both remotes and checking their batteries. I understand that neither works consistently. '
                'We’ll use the shipping details you provided to follow up on the replacement we discussed '
                'and confirm whether both remotes can be replaced.')
        followup.update(kind='replacement_shipping_details_received', requires_human_review=True)
        actions = ['保留客户报告的两个遥控器测试结果及收件资料，复核原订单、补发数量和现有履约记录。']
    elif reason == 'reported_test_replacement_followup':
        body = current_customer_text(state.get('body_text') or '')
        evidence = _reported_test_replacement(state, body, db)
        if evidence is None:
            from .human_review import internal_review
            return internal_review({**state, 'service_review_reason': 'replacement_test_context_changed'})
        stage = 'verifying_replacement_fulfillment'
        remote = evidence['component'] == 'remote'
        text = ('Thank you for trying new batteries. I understand the remotes still aren’t working properly. '
                if remote else 'I understand the spotlight burned out while the other lights on the same run are working. ')
        status = evidence['attachment_status']
        if status == 'present_unreviewed':
            text += f"Thank you for sending the {evidence['media_kind']}. "
        elif status == 'link_unverified':
            text += 'We’ll check whether we can open the video link you shared. '
        text += 'We’ll review what you shared for the replacement we discussed.'
        has_address, has_phone = _replacement_contact_fields(body)
        if has_address and not has_phone and not evidence['order_selection_required']:
            text += ' Could you also share the phone number for delivery?'
        followup.update(evidence, kind='replacement_shipping_details_received', requires_human_review=True,
                        verification='customer_reported')
        actions = ['沿用客户报告的排障结果和原实发邮件，核对媒体、订单、配送资料和补寄资格。']
    elif reason == 'replacement_transformer_mount_missing':
        stage = 'verifying_replacement_fulfillment'
        text = ('Thank you for clarifying that the sensor and its mount arrived, but the transformer mount was missing. '
                'We’ll check the replacement records for the missing mount and confirm how to handle the extra sensor.')
        followup['requires_human_review'] = True
        actions = ['核对感应器、感应器支架和缺少的变压器支架，复核原补寄记录及多收到配件的处理方式。']
    elif reason == 'replacement_sensor_modes_followup':
        stage = 'clarifying_issue'
        text = ('Thank you for sending the video and describing what happens. I understand the lights come on in manual ON mode '
                'but fail to turn on in AUTO or the timed settings. Have you received the replacement sensor, '
                'and did this happen when you tested with the replacement sensor?')
        actions = ['记录本封视频和手动、自动及定时模式的报告。确认替换感应器到货及测试结果，单独核实补发物流。']
    elif reason == 'replacement_contact_manual_review':
        from .human_review import internal_review
        return internal_review({**state, 'service_review_reason': reason,
            'suggested_actions_zh': ['已有人工审核事项，核对订单、收件资料和原补发安排后再处理。']})
    elif reason in ('replacement_promised_contact_complete', 'replacement_promised_phone_needed'):
        body = current_customer_text(state.get('body_text') or '')
        confirmed_reason, item = _promised_replacement_contact(state, body, db)
        if confirmed_reason != reason:
            from .human_review import internal_review
            return internal_review({**state, 'service_review_reason': 'replacement_contact_context_changed'})
        stage = 'verifying_replacement_fulfillment'
        description = f'the previously discussed replacement ({item})' if item else 'the replacement we discussed'
        followup['requires_human_review'] = True
        if reason == 'replacement_promised_contact_complete':
            text = f'Thank you for sending the shipping details. We’ll use them to move forward with {description}.'
            from app.config import get_settings
            if get_settings().service_fault_slot_pilot_enabled:
                text += ' Please let us know once you receive it.'
            followup['kind'] = 'replacement_shipping_details_received'
            actions = ['收件资料已齐，沿用实发邮件中的补发安排，核对订单和现有补发记录后续办。']
        else:
            text = (f'Thank you for sending the shipping address for {description}. '
                    'Could you also share the phone number for delivery?')
            actions = ['保留已收到的姓名和地址，只补问配送电话。']
    elif reason == 'order_document_received':
        stage = 'manual_review'
        text = 'Thank you for sending the invoice. We’ll use it to verify your order and continue reviewing the issue you reported.'
        followup['requires_human_review'] = True
        actions = ['从已收到的 PDF 核对订单号，并承接原售后问题。只有资料仍无法核实时，才向客户补问。']
    elif reason == 'refund_choice_receipt':
        from .return_intake import KIND

        stage, intent = 'verifying_return_policy', 'C'
        text = 'Thank you for confirming your preference. We’ll verify the refund details for the item we discussed.'
        followup.update(kind=KIND, requires_human_review=True, customer_choice='refund')
        actions = ['已收到客户对历史退款方案的确认。核对订单、审批和退款记录，避免重复退款。']
    elif reason == 'return_destination_requires_review':
        from .human_review import internal_review

        return internal_review({**state, 'intent': 'C', 'service_review_reason': reason,
            'suggested_actions_zh': ['沿用历史退货沟通及现有附件，核实具体退货地址和标签，再回复客户。']})
    elif reason == 'wrong_replacement_photos_received':
        stage, text = 'manual_review', ''
        followup.update(requires_human_review=True, customer_reply_required=False)
        actions = ['先查看本封来信的错货、标签及原灯照片，对照原订单和对应补发记录。只有仍无法确认时才问缺失信息。']
    elif reason == 'replacement_followup_ambiguous':
        stage, intent = 'clarifying_issue', 'B'
        text = ('Thanks for getting back to us. Could you clarify whether the package hasn’t arrived, '
                'or whether it arrived and the replacement isn’t working properly?')
        actions = ['先确认客户否定的是收货还是使用；涉及未收到时核实关联补发的物流。']
    elif reason == 'replacement_bracket_feedback':
        stage = 'knowledge_reply'
        text = ('Thank you for confirming that the metal brackets arrived. We appreciate your suggestion to make them thicker '
                'and understand your concern about them bending. If you notice any problems once installed, please let us know.')
        actions = ['记录金属支架加厚的建议，供产品团队评估。']
    elif reason in ('replacement_photocell_already_promised', 'replacement_photocell_receipt_check'):
        stage, intent = 'verifying_replacement_fulfillment', 'B'
        text = ('Thank you for confirming what happened with the photocell. We’ll check the status of the replacement sensor '
                'we discussed and follow up with you.')
        if reason == 'replacement_photocell_receipt_check':
            text += ' If you’ve already received it, could you let us know whether the replacement is working properly?'
        followup['requires_human_review'] = True
        actions = ['核实已承诺的光感器是否补发及其物流；避免重复补发。']
    else:
        stage, intent = 'order_status', 'B'
        if (state.get('mail_context') or {}).get('mode') == 'enforce':
            from app.config import get_settings
            from .shipment_context import query
            return query({**state, 'intent': intent, 'service_stage': stage,
                          'service_followup': followup}, get_settings(), db)
        status, tracking = replacement_record(state, db)
        followup['replacement_record_status'] = status
        label = 'The tracking number for the replacement is ' if len(tracking) == 1 else 'The tracking numbers for the replacement are '
        text = (label + ', '.join(tracking) + '.'
                if tracking else 'Thanks for checking in about your replacement. I don’t have a confirmed tracking number to share yet.')
        actions = (['向客户提供已核实的补发运单号。'] if tracking else
                   ['补发运单待核实。按当前工单和原订单核对补发记录；核实前不确认已发货。'])
    draft = f'Dear Customer,\n\n{text}\n\nBest regards,\nBob\nSUNVIE Support Team' if text else ''
    return {**state, 'intent':intent, 'service_stage':stage, 'service_review_reason':reason,
            'service_stage_proposal':{'stage':stage, 'reason':reason}, 'service_followup':followup,
            'suggested_actions_zh':actions, 'reply_draft':draft, 'return_plan':None,'refund_plan':None}
