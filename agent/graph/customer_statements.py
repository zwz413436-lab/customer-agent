"""Conversation-local customer assertions, separate from verified service progress."""
import json
import re


_MEDIA_KIND = r'(?:photos?|pictures?|images?|videos?)'
_MEDIA_QUANTITY = r'(?:(?:the|a|an|some|\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+)?'
_MEDIA_SUBMISSION = re.compile(
    rf'(?:{_MEDIA_QUANTITY}{_MEDIA_KIND} attached|'
    rf'(?:(?:please )?see (?:the )?attached|(?:here|attached) (?:is|are)) {_MEDIA_QUANTITY}{_MEDIA_KIND}'
    r'(?: (?:which |that )?i did not include in my (?:prior|previous) email)?)'
    r'(?:[.!]\s+i hope (?:this helps|these help))?'
    r'(?:[.!]\s+as the (?:lights?|units?) (?:is|are) (?:clearly )?defective)?', re.I,
)
_MEDIA_REQUEST = re.compile(
    r"\b(?:please|kindly|could you|can you|would you|if you could)\b"
    r"(?:(?!\b(?:do not|don['’]t|never|no need)\b)[^.!?\n]){0,155}?"
    rf'\b(?:send|provide|share|take|record|attach)\s+'
    rf'(?:(?:us|me|a|an|the|some|specific|clear|short|few|more|recent)\s+){{0,6}}'
    rf'({_MEDIA_KIND})(?:\s+(?:or|and)\s+{_MEDIA_QUANTITY}({_MEDIA_KIND}))?\b', re.I,
)
_DIFFERENT_CASE = re.compile(
    r'\b(?:new issue|other (?:order|item|product|issue)s?'
    r'|(?:(?:my|our) other|another|different|unrelated) (?:order|item|product|issue|light|transformer|unit)s?)\b', re.I,
)
_MEDIA_COURTESY = re.compile(r'(?:thanks|thank you|best regards|kind regards)[,.!]?', re.I)


def _identity_parts(text, sender_name='', sender_email=''):
    from .service_flow import current_customer_text
    text=current_customer_text(text)
    sender_lines={value.strip().casefold() for value in (sender_name, sender_email) if value and value.strip()}
    paragraphs=re.split(r'\n(?:[ \t]*\n)+',text)
    if len(paragraphs)>1 and all(line.strip().casefold() in sender_lines for line in paragraphs[-1].splitlines()):
        text='\n\n'.join(paragraphs[:-1])
    if len(text)>500:return None
    bare=text.strip().strip('.').strip()
    if re.fullmatch(r'(?:\d{3}-\d{7}-\d{7}|SV\d{4,})',bare,re.I):
        return [('order number',bare)]
    if re.fullmatch(r'[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+',bare) and re.search('[A-Za-z]',bare) and re.search('[0-9]',bare):
        return [('sku',bare)]
    captures=[]
    def remove_link(match):
        asin=re.search(r'/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?#]|$)',match.group(),re.I)
        if not asin:return match.group()
        captures.append(('asin',asin.group(1).upper()));return ' '
    text=re.sub(r'https?://(?:www\.)?amazon\.[A-Za-z.]+/[^\s]+',remove_link,text,flags=re.I)
    pattern=r'\b(sku|asin|model(?:\s+number)?|order(?:\s+(?:number|id))?)\s*(?:is\b|[:#])?\s*([A-Za-z0-9][A-Za-z0-9_-]{1,119})'
    def remove(match):captures.append((match.group(1).lower(),match.group(2)));return ' '
    remainder=re.sub(pattern,remove,text,flags=re.I)
    words=re.findall(r'[A-Za-z]+|[\u4e00-\u9fff]+',remainder.lower())
    allowed={'my','the','yes','here','it','is','this','hello','hi','thanks','thank','you','please','amazon','number','link','product'}
    if not captures or any(word not in allowed for word in words):return None
    return captures


def _source_snapshot(db,conversation_id,message_id,tables):
    if not {'agent_intents','agent_suggestions'}.issubset(tables):return {}
    row=db.execute('''SELECT s.payload FROM agent_suggestions s JOIN agent_intents i ON i.id=s.agent_intent_id
        AND i.conversation_id=s.conversation_id WHERE s.conversation_id=? AND i.message_id=? ORDER BY s.id DESC LIMIT 1''',
        (conversation_id,message_id)).fetchone()
    try:return json.loads(row['payload']).get('service_snapshot') or {} if row else {}
    except (ValueError,TypeError,AttributeError):return {}


def _product_ids(text):
    return {v.upper() for v in re.findall(r'\b[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+\b',text)
            if re.search('[A-Za-z]',v) and re.search('[0-9]',v) and not v.upper().startswith('TEST-')}


def _canonical_products(db,values):
    from .product_catalog import explicit_catalog_product
    result=set()
    for value in values:
        product=explicit_catalog_product(db,value)
        result.add(product['sku'].upper() if product.get('status')=='found' else value.upper())
    return result


def _reports_resolved(text):
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',text):
        assertion=re.sub(r'"[^"\n]*"|“[^”]*”','',clause)
        if '?' in clause or '？' in clause or re.search(r'\bif\b|如果|假如',assertion,re.I):continue
        for match in re.finditer(r'\bworks?(?: normally)? now\b|\b(?:problem|issue) (?:is |has been )?(?:solved|resolved|fixed)\b|\bfixed now\b|已经恢复正常|问题已解决',assertion,re.I):
            if not re.search(r"\b(?:not|never|isn.t|wasn.t|doesn.t|don.t|cannot)\b",assertion[max(0,match.start()-35):match.start()],re.I):return True
    return False


def _attachment_followup(db, current, previous, body):
    from .service_flow import current_customer_text

    def sender(mail):
        return (mail.get('from_email') or '').strip().casefold()

    def supplement(mail, text):
        signature = {sender(mail), (mail.get('customer_name') or '').strip().casefold()}
        lines = [line.strip().casefold() for line in text.splitlines() if line.strip()]
        remaining = ' '.join(line for line in lines if line not in signature)
        return not remaining or bool(re.fullmatch(
            r'(?:please )?see attached(?: (?:photos?|pictures?|images?))?[.!]?|'
            r'(?:photos?|pictures?|images?) attached[.!]?|(?:照片|图片)见附件[。！]?', remaining))

    if not sender(current) or not supplement(current, current_customer_text(body)):
        return {}
    order_ids = set(re.findall(r'\d{3}-\d{7}-\d{7}|SV\d{4,}', current.get('order_ids') or '', re.I))
    attachment_messages = []
    attachment_count = 0
    for mail in [current, *map(dict, previous)]:
        if sender(mail) != sender(current):
            return {}
        mail_orders = set(re.findall(r'\d{3}-\d{7}-\d{7}|SV\d{4,}', mail.get('order_ids') or '', re.I))
        if order_ids and mail_orders and order_ids != mail_orders:
            return {}
        order_ids.update(mail_orders)
        text = current_customer_text(body if mail is current else mail['body_text'] or '')
        if not supplement(mail, text):
            if not attachment_count or _reports_resolved(text):
                return {}
            result = {'source_message_id':mail['message_id'], 'current_message_id':current['message_id'],
                    'customer_message':text[:2500], 'attachment_message_ids':list(reversed(attachment_messages)),
                    'attachment_count':attachment_count, 'attachment_status':'present_unreviewed',
                    'verification':'customer_reported'}
            from app.config import get_settings
            from .service_flow import _symptom_quote, current_manual_review_quote
            if get_settings().service_fault_slot_pilot_enabled and not current_manual_review_quote(text):
                damage = _symptom_quote(text, [
                    r'\b(?:lens|lenses|len|housing|connector|bracket|light|bulb)s?\b[^.!?]{0,55}\b(?:cracked|broken|bent)\b'])
                requested = re.search(r'\b(?:need|want|would like)(?: to)? replace\b', text, re.I)
                if damage and requested:
                    result.update(issue_kind='fault', request_purpose='return_refund',
                                  issue_summary=damage, symptom_quote=damage, symptom_specific=True,
                                  reported_checks=[], plan_completion_verified=False, delivery_verified=False)
            return result
        count = db.execute("SELECT count(*) FROM attachments WHERE email_id=? AND mime_type LIKE 'image/%'",
                           (mail['message_id'],)).fetchone()[0]
        if count:
            attachment_messages.append(mail['message_id'])
            attachment_count += count
    return {}


def _media_customer_text(mail, text):
    text = re.split(r'(?im)^[ \t]*sent from (?:my |outlook )', text, maxsplit=1)[0].strip()
    name = (mail.get('customer_name') or '').split()
    return re.sub(r'(?<=[.!])\s*' + re.escape(name[0]) + r'$', '', text, flags=re.I) if name else text


def _media_note(mail, text):
    name = (mail.get('customer_name') or '').strip().casefold()
    signature = {name, (mail.get('from_email') or '').strip().casefold()}
    lines = [line.strip() for line in text.casefold().splitlines() if line.strip()]
    return ' '.join(line for line in lines if line not in signature and not _MEDIA_COURTESY.fullmatch(line)).strip(' .!,')


def _requested_media_followup(db, current, text):
    """Link a real attachment to the support request it answers, for review only."""
    from .order_identifiers import extract_order_ids, subject_order_ids
    from .service_flow import current_customer_text, current_manual_review_quote, observed_symptom_quote

    sender = (current.get('from_email') or '').strip().casefold()
    reply_to = current.get('in_reply_to')
    note = _media_note(current, text)
    if not (sender and reply_to and _MEDIA_SUBMISSION.fullmatch(note)):
        return {}
    media_kind = 'video' if re.search(r'\bvideos?\b', note) else 'photo'
    mime_prefix = 'video/%' if media_kind == 'video' else 'image/%'
    if 'size' not in {column[1] for column in db.execute('PRAGMA table_info(attachments)')}:
        return {}
    count = db.execute('SELECT count(*) FROM attachments WHERE email_id=? AND lower(mime_type) LIKE ? AND size>0',
                       (current['message_id'], mime_prefix)).fetchone()[0]
    if not count:
        return {}
    recent = db.execute('''SELECT * FROM emails WHERE conversation_id=?
        AND (julianday(email_time),rowid)<(julianday(?),?)
        ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 6''',
        (current['conversation_id'], current['email_time'], current['position'])).fetchall()
    replies = []
    for row in map(dict, recent):
        if row['direction'] == '发':
            request = row
            break
        if row['direction'] != '收' or (row.get('from_email') or '').strip().casefold() != sender:
            return {}
        replies.append((row, _media_customer_text(row, current_customer_text(row['body_text'] or ''))))
    else:
        return {}
    if (request.get('send_status') not in ('已发送', 'sent')
            or (request.get('to_email') or '').strip().casefold() != sender):
        return {}
    request_text = current_customer_text(request['body_text'] or '')
    requested = {'video' if value.casefold().startswith('video') else 'photo'
                 for match in _MEDIA_REQUEST.finditer(request_text) for value in match.groups() if value}
    if media_kind not in requested:
        return {}

    request_id = request['message_id']
    source, source_text = current, text
    symptom = ''
    if reply_to != request_id:
        direct = next(((mail, body) for mail, body in replies if mail['message_id'] == reply_to), None)
        if direct is None:
            return {}
        source, source_text = direct
        symptom = observed_symptom_quote(source_text)
        if (source.get('in_reply_to') != request_id or not symptom or _reports_resolved(source_text)
                or current_manual_review_quote(source_text)):
            return {}
    for mail, body in replies:
        if mail is not source and (mail.get('in_reply_to') not in (request_id, source['message_id'])
                                   or _media_note(mail, body)):
            return {}

    case_mails = [(request, request_text), (current, text), *replies]
    order_ids = {order for mail, body in case_mails
                 for order in (*extract_order_ids((mail.get('order_ids') or '') + '\n' + body),
                               *subject_order_ids(mail.get('subject') or ''))}
    if (len(order_ids) > 1 or any(_DIFFERENT_CASE.search(body) for _, body in case_mails)
            or len(_product_ids('\n'.join(body for _, body in case_mails))) > 1):
        return {}
    return {'source_message_id': source['message_id'], 'current_message_id': current['message_id'],
            'customer_message': source_text[:2500], 'symptom_quote': symptom,
            'requested_case_media': {'media_kind': media_kind, 'request_message_id': request_id},
            'attachment_message_ids': [current['message_id']], 'attachment_count': count,
            'attachment_status': 'present_unreviewed', 'verification': 'customer_reported',
            'delivery_verified': False, 'plan_completion_verified': False}


def _sent_order_request(db, current):
    from .service_flow import current_customer_text

    sent = db.execute("""SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND direction='发'
        AND (julianday(email_time)<julianday(?) OR (julianday(email_time)=julianday(?) AND rowid<?))
        ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 1""",
        (current['conversation_id'], current['email_time'], current['email_time'], current['position'])).fetchone()
    if not sent or dict(sent).get('send_status') not in ('已发送', 'sent'):
        return {}
    request = current_customer_text(sent['body_text'] or '')
    if not re.search(r'\b(?:provide|send|share|confirm)\b[^.!?\n]{0,55}\border (?:number|id)\b', request, re.I):
        return {}
    return dict(sent)


def _order_document_followup(db, current, text, tables):
    from .service_flow import current_transaction_request, observed_symptom_quote

    if ('attachments' not in tables or re.search(r'[?？]|\b(?:another|different|new) order\b', text, re.I)
            or current_transaction_request(text) or observed_symptom_quote(text) or _reports_resolved(text)
            or not re.match(r'\s*(?:please\s+)?(?:see|find)\s+(?:the\s+)?(?:attached\s+)?'
                            r'(?:invoice|order confirmation|order receipt)\b', text, re.I)
            or not re.search(r'\b(?:attached|below|order (?:number|id))\b', text, re.I)):
        return {}
    if not db.execute("SELECT 1 FROM attachments WHERE email_id=? AND lower(mime_type)='application/pdf' LIMIT 1",
                      (current['message_id'],)).fetchone():
        return {}
    if not (sent := _sent_order_request(db, current)):
        return {}
    return {'status': 'present_unverified', 'requested_field': 'order_number',
            'request_message_id': sent['message_id']}


def _return_purchase_followup(db, current, text, tables):
    from .order_identifiers import extract_order_ids
    from .service_flow import current_customer_text, current_manual_review_quote, observed_symptom_quote

    note = ' '.join(text.casefold().split()).strip(' .,!¡')
    if (not {'attachments', 'image_order_batch'}.issubset(tables)
            or not re.fullmatch(
                r"(?:this is (?:what|the item) i (?:bought|ordered)(?:[,. ]+i (?:have not|haven['’]t) opened it)?"
                r"|(?:este|esto) es lo que compr[eé](?:[,. ]+no lo (?:he|eh) abierto)?"
                r"|(?:i (?:have not|haven['’]t) opened it|no lo (?:he|eh) abierto))", note)):
        return {}
    orders = extract_order_ids(current.get('order_ids') or '')
    sender = (current.get('from_email') or '').strip().casefold()
    if len(orders) != 1 or not sender or not _verified_order_photo(db, current):
        return {}
    sent = _sent_order_request(db, current)
    if not sent:
        return {}
    intervening = db.execute("""SELECT * FROM emails WHERE conversation_id=? AND direction='收'
        AND (julianday(email_time)>julianday(?) OR (julianday(email_time)=julianday(?) AND rowid>?))
        AND (julianday(email_time)<julianday(?) OR (julianday(email_time)=julianday(?) AND rowid<?))""",
        (current['conversation_id'], sent['email_time'], sent['email_time'], sent['position'],
         current['email_time'], current['email_time'], current['position'])).fetchall()
    for row in map(dict, intervening):
        if ((row.get('from_email') or '').strip().casefold() != sender
                or current_customer_text(row['body_text'] or '')
                or extract_order_ids(row.get('order_ids') or '') != orders
                or not _verified_order_photo(db, row)):
            return {}
    history = db.execute("""SELECT * FROM emails WHERE conversation_id=? AND direction='收'
        AND (julianday(email_time)<julianday(?) OR (julianday(email_time)=julianday(?) AND rowid<?))
        ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 6""",
        (current['conversation_id'], sent['email_time'], sent['email_time'], sent['position'])).fetchall()
    if not history:
        return {}
    prior = history[0]
    request = current_customer_text(prior['body_text'] or '')
    if (not re.search(r'\b(?:want|would like|need) to return\b'
                      r'|\b(?:can|could|would) you\b[^.!?\n]{0,55}\b(?:return (?:code|label)|code to return)\b'
                      r'|\b(?:quiero|necesito) devolver\b|\bpuede\b[^.!?\n]{0,55}\bc[oó]digo de devoluci[oó]n\b',
                      request, re.I)
            or re.search(r"\b(?:if|unless|no longer|not want|don['’]t want|refund|exchange|replacement)\b", request, re.I)):
        return {}
    for row in map(dict, history):
        source = current_customer_text(row['body_text'] or '')
        previous_orders = extract_order_ids((row.get('order_ids') or '') + '\n' + source)
        if ((row.get('from_email') or '').strip().casefold() != sender
                or previous_orders and previous_orders != orders
                or observed_symptom_quote(source) or current_manual_review_quote(source)
                or re.search(r'\b(?:damaged|defective|broken|wrong item|missing part)\b', source, re.I)):
            return {}
        snapshot = _source_snapshot(db, current['conversation_id'], row['message_id'], tables)
        service = snapshot.get('service_classification') or {}
        if (service.get('status') == 'ok' and service.get('request_purpose') == 'return_refund'
                and service.get('issue_kind') == 'non_fault_return' and snapshot.get('service_stage') == 'awaiting_order'):
            return {'source_message_id': prior['message_id'], 'current_message_id': current['message_id'],
                    'customer_message': request[:2500], 'verification': 'customer_reported',
                    'return_purchase_evidence': {'order_id': orders[0], 'request_message_id': sent['message_id']}}
    return {}


def _verified_order_photo(db, mail):
    return db.execute("""SELECT 1 FROM image_order_batch b JOIN attachments a ON a.email_id=b.message_id
        WHERE b.message_id=? AND b.conversation_id=? AND b.status='verified' AND a.mime_type LIKE 'image/%' LIMIT 1""",
        (mail['message_id'], mail['conversation_id'])).fetchone()


def _identity_request_parent(db, current, raw_body):
    """Resolve a sent parent by reference, or an unambiguous archived quotation."""
    from .service_flow import current_customer_text

    columns = {row[1] for row in db.execute('PRAGMA table_info(emails)')}
    if not {'in_reply_to', 'to_email', 'send_status'} <= columns:
        return None
    parameters = [current['conversation_id'], current['from_email'], current['email_time'], current['position']]
    reference = current.get('in_reply_to')
    reference_filter = ''
    if reference:
        reference_filter = ' AND message_id=?'
        parameters.append(reference)
    query = '''SELECT rowid AS position,* FROM emails WHERE conversation_id=?
        AND direction='发' AND send_status IN ('已发送','sent') AND lower(trim(to_email))=lower(trim(?))
        AND (julianday(email_time),rowid)<(julianday(?),?)
        '''
    ordering = ' ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 12'
    parents = db.execute(query + reference_filter + ordering, parameters).fetchall()
    if reference:
        if parents:
            return dict(parents[0])
        if db.execute('SELECT 1 FROM emails WHERE message_id=? LIMIT 1', (reference,)).fetchone():
            return None
        parents = db.execute(query + ordering, parameters[:-1]).fetchall()
    quoted = ' '.join(re.sub(r'(?m)^\s*>+\s?', '', raw_body).split()).casefold()
    matches = []
    for row in parents:
        request = ' '.join(current_customer_text(row['body_text'] or '').split()).casefold()
        sentences = re.split(r'(?<=[.!?])\s+', request)
        quoted_request = any(len(sentence) >= 80 and sentence in quoted and re.search(
            r'\b(?:provide|share|send|confirm)\b[^.!?]{0,65}\border (?:number|id)\b', sentence)
            for sentence in sentences)
        if (len(request) >= 80 and request in quoted) or quoted_request:
            matches.append(dict(row))
    if not matches or len({row.get('in_reply_to') for row in matches}) != 1:
        return None
    return matches[0]


def _requested_identity_followup(db, current, text, raw_body):
    """Bind a short identity answer to the sent question and its inbound source."""
    from app.config import get_settings
    from .order_identifiers import extract_order_ids
    from .service_flow import current_customer_text, current_transaction_request, observed_symptom_quote

    if (not get_settings().service_fault_slot_pilot_enabled
            or not current.get('from_email') or _DIFFERENT_CASE.search(text)):
        return {}
    bare = re.sub(r'(?im)^\s*sent from my (?:iphone|ipad|android)\.?\s*', '', text).strip()
    bare = re.sub(r'^\s*thank you for your quick response[.!]\s*', '', bare, flags=re.I)
    product = re.fullmatch(r'(?:they are|these are|it is|the lights are)\s+(?:the\s+)?'
                          r'(umbrella|spotlight|path(?:way) light)(?:s| style)?[.!]?', bare, re.I)
    orders = extract_order_ids(bare)
    # An order-only answer may contain courtesy text and the purchase platform.
    remainder = bare
    for order in orders:
        remainder = remainder.replace(order, ' ')
    remainder = re.sub(r'\b(?:hi|hello|dear)\s+[a-z]+[,!]?|^[a-z]+,\s*|'
                       r'\b(?:thanks?(?: for the quick reply)?|thank you(?: for your quick response)?)\b|'
                       r'\b(?:the order was through (?:amazon|walmart)|(?:my |the )?order\s*[#:]?)\b',
                       '', remainder, flags=re.I).strip(' \n\t,.!#')
    order_answer = len(orders) == 1 and not remainder
    if not product and not order_answer:
        return {}
    sent = _identity_request_parent(db, current, raw_body)
    if not sent:
        return {}
    sent = dict(sent)
    request = current_customer_text(sent['body_text'] or '')
    requested_product = product and re.search(r'\b(?:confirm|which|whether)\b', request, re.I) and re.search(
        r'\b' + re.escape(product[1]) + r'(?:s| style)?\b', request, re.I)
    requested_order = order_answer and re.search(
        r'\b(?:provide|share|send|confirm)\b[^.!?]{0,65}\border (?:number|id)\b', request, re.I)
    if not requested_product and not requested_order:
        return {}
    prior = db.execute('''SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=?
        AND direction='收' AND lower(trim(from_email))=lower(trim(?))
        AND (julianday(email_time),rowid)<(julianday(?),?)''',
        (current['conversation_id'], sent.get('in_reply_to'), current['from_email'],
         sent['email_time'], sent['position'])).fetchone()
    if not prior:
        return {}
    source = current_customer_text(prior['body_text'] or '')
    from .human_review import needs_manual_review
    if (_reports_resolved(source) or _DIFFERENT_CASE.search(source)
            or needs_manual_review({'body_text': source})):
        return {}
    original_orders = set(extract_order_ids(source))
    if orders and original_orders and set(orders) != original_orders:
        return {}
    symptom = observed_symptom_quote(source)
    purpose = current_transaction_request(source)
    if symptom and not purpose:
        from .case_fact_extractors import _clauses, _goal
        if _goal(_clauses(source)) in ('replace', 'return', 'refund'):
            purpose = 'return_refund'
    replacement_identity = bool(product and re.search(r'\breplacement\b', source, re.I))
    if replacement_identity and not purpose:
        purpose = 'return_refund'
    if not symptom and not purpose:
        return {}
    value = product[1].lower() if product else orders[0]
    supplement = {'kind': 'product_description' if product else 'order number', 'value': value,
                  'source_message_id': current['message_id'], 'request_message_id': sent['message_id'],
                  'verification': 'customer_reported'}
    from .diagnostic_followup import _reported_actions
    checks = [{**action, 'source_message_id': prior['message_id']} for action in _reported_actions(source)]
    return {'source_message_id': prior['message_id'], 'current_message_id': current['message_id'],
            'customer_message': source[:2500], 'identity_supplements': [supplement],
            'claimed_order_ids': orders, 'issue_summary': symptom or source[:500],
            'symptom_quote': symptom, 'symptom_specific': bool(symptom),
            'issue_kind': 'fault' if symptom else 'other',
            'request_purpose': purpose or 'troubleshooting', 'verification': 'customer_reported',
            'delivery_verified': False, 'plan_completion_verified': False, 'reported_checks': checks}


def statement_context(db,state):
    """Recover the nearest substantive request for a supported follow-up."""
    from .service_flow import INSTALLATION_USAGE,connector_cap_purchase,current_customer_text,observed_symptom_quote,current_manual_review_quote
    from .diagnostic_followup import _reported_actions
    from .manual_reply import manual_intent,should_route
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'emails' not in tables:return {}
    current=db.execute('SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=? AND direction=?',
        (state['conversation_id'],state['message_id'],'收')).fetchone()
    if not current:return {}
    current=dict(current)
    body=state.get('body_text') or ''
    text = current_customer_text(body)
    if context := _requested_identity_followup(db, current, text, body):
        return context
    if context := _return_purchase_followup(db, current, text, tables):
        return context
    if 'attachments' in tables and (context := _requested_media_followup(db, current, _media_customer_text(current, text))):
        return context
    parts=_identity_parts(body,current.get('customer_name'),current.get('from_email'))
    document = _order_document_followup(db, current, text, tables)
    if parts is None and document:
        parts = []
    if parts is None and 'attachments' not in tables:return {}
    previous=db.execute('''SELECT * FROM emails WHERE conversation_id=? AND direction='收'
        AND (julianday(email_time)<julianday(?) OR (julianday(email_time)=julianday(?) AND rowid<?))
        ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 6''',
        (state['conversation_id'],current['email_time'],current['email_time'],current['position'])).fetchall()
    if parts is None:return _attachment_followup(db,current,previous,body)
    current_products=_canonical_products(db,{v.upper() for k,v in parts if not k.startswith('order')})
    if len(current_products)>1:return {}
    skipped=[];supplements=[{'source_message_id':state['message_id'],'kind':k,'value':v} for k,v in parts]
    for row in previous:
        row=dict(row)
        if document and (not current.get('from_email') or
                         (current['from_email'].strip().casefold() != (row.get('from_email') or '').strip().casefold())):
            return {}
        text=current_customer_text(row['body_text'] or '')
        older_parts=_identity_parts(text,row.get('customer_name'),row.get('from_email'))
        if older_parts is not None:
            older_products=_canonical_products(db,{v.upper() for k,v in older_parts if not k.startswith('order')})
            if len(older_products)>1 or current_products and older_products and current_products!=older_products:return {}
            current_products.update(older_products)
            supplements.extend({'source_message_id':row['message_id'],'kind':k,'value':v} for k,v in older_parts)
            skipped.append(row['message_id']);continue
        snapshot=_source_snapshot(db,state['conversation_id'],row['message_id'],tables)
        prior=snapshot.get('service_classification') or {}
        prior_items=[v for v in prior.get('issue_items',[]) if isinstance(v,dict)]
        if len(prior_items)>1:return {}
        if (snapshot.get('service_stage')=='resolved' or prior.get('customer_feedback')=='working'
                or _reports_resolved(text) or re.search(r'\bworking normally now\b',text,re.I) and not re.search(r'\bnot working normally now\b',text,re.I)):
            return {}
        if current_manual_review_quote(text):return {}
        old_products=_canonical_products(db,_product_ids(text)|{str(v.get('sku')).upper() for v in prior_items if v.get('sku')})
        if len(old_products)>1:return {}
        if current_products and old_products and not current_products.intersection(old_products):return {}
        supplied_orders={v['value'] for v in supplements if v['kind'].startswith('order')}
        old_orders=set(re.findall(r'\b\d{3}-\d{7}-\d{7}\b',text))
        if supplied_orders and old_orders and not supplied_orders.intersection(old_orders):return {}
        symptom=observed_symptom_quote(text)
        quoted=prior.get('feedback_quote') or ''
        prior_supported=(prior.get('status')=='ok' and prior.get('issue_kind')=='fault' and quoted and quoted in text)
        same_sender = bool(current.get('from_email')) and current.get('from_email').strip().casefold() == (row.get('from_email') or '').strip().casefold()
        from .return_pdf_policy import _case_kind
        prior_policy_report = (same_sender and prior.get('status') == 'ok'
                               and prior.get('request_purpose') == 'return_refund'
                               and bool(_case_kind({'body_text':text,'service_classification':prior})))
        prior_request=(prior.get('status')=='ok' and prior.get('request_purpose') in ('product_question','warranty','return_refund')
                       and prior.get('issue_kind')!='fault')
        resend_continuation = (same_sender and prior_request and prior.get('issue_kind') == 'missing_part'
                               and prior.get('resend_basis') == 'packaging_omission'
                               and any(kind.startswith('order') for kind, _ in parts))
        prior_request = prior_request or (same_sender and connector_cap_purchase(text))
        prior_manual=(snapshot.get('manual_reply') or {}).get('status')=='confirm_model'
        senders={(message.get('from_email') or '').strip().casefold() for message in (current,row)}-{''}
        manual_request=manual_intent(text) if len(senders)<=1 else None
        inherited_manual=bool(manual_request and manual_request[1] and should_route({'body_text':text}))
        if not symptom and not prior_supported and not prior_policy_report and not prior_request and not prior_manual and not inherited_manual:
            return {}  # Never jump past a new substantive topic.
        text=re.split(r'(?im)^\s*(?:sent from|best regards|thank you|thanks)\b',text)[0].strip()[:2500]
        source_quote=symptom or quoted or (text if prior_policy_report else '')
        checks=[{**a,'source_message_id':row['message_id']} for a in _reported_actions(text)]
        return {'source_message_id':row['message_id'],'current_message_id':state['message_id'],
            **({'order_document': document} if document else {}),
            **({'resend_basis': 'packaging_omission'} if resend_continuation else {}),
            'intermediate_message_ids':list(reversed(skipped)),'customer_message':text,
            'identity_supplements':supplements,
            'manual_model_confirmation':prior_manual,
            'manual_request_inherited':inherited_manual,
            'claimed_order_ids':[v for v in supplied_orders if re.fullmatch(r'(?:\d{3}-\d{7}-\d{7}|SV\d{4,}|TEST-[A-Za-z0-9_-]+)',v)],
            'symptom_quote':source_quote,'verification':'customer_reported',
            'symptom_specific':bool(symptom or prior_policy_report),
            'delivery_verified':False,'plan_completion_verified':False,'reported_checks':checks,
            'issue_summary':(prior_items or [{}])[0].get('issue') or source_quote,
            'issue_kind':'other' if inherited_manual else prior.get('issue_kind','fault') if prior_request else 'fault',
            'request_purpose':INSTALLATION_USAGE if inherited_manual else prior.get('request_purpose','unclear')}
    return {}


def merge_statement_context(service,context,sku=''):
    if not context or service.get('model_customer_feedback')=='working':return service
    from .service_flow import current_transaction_request
    result={**service}
    descriptions = [part for part in context.get('identity_supplements', []) if part.get('kind') == 'product_description']
    if descriptions:
        result['reported_product_description'] = descriptions[0]
    if context.get('issue_kind','fault')!='fault':
        result['issue_kind']=context['issue_kind']
        if service.get('request_purpose') in ('unclear','product_question'):
            result['request_purpose']=current_transaction_request(context['customer_message']) or context.get('request_purpose','product_question')
        result['inherited_customer_facts']={'source_message_id':context['source_message_id'],'verification':'customer_reported'}
        return result
    if service.get('issue_kind') in ('unclear','other') or not service.get('issue_items'):
        result.update(issue_kind='fault',issue_items=[{'sku':sku,'issue':context['issue_summary'][:500],'order_id':'','record_id':''}])
    if service.get('request_purpose') in ('product_question','unclear'):
        result['request_purpose']=current_transaction_request(context['customer_message']) or (context.get('request_purpose') if context.get('request_purpose') in ('return_refund','warranty') else 'troubleshooting')
        result['knowledge_needs']=['product_troubleshooting']
        result['knowledge_query']=context['symptom_quote'][:500]
    result['missing_slots']=([s for s in service.get('missing_slots',[]) if s!='issue_description']
        if context.get('symptom_specific',True) else list(dict.fromkeys([*service.get('missing_slots',[]),'issue_description'])))
    result['feedback_quote']=service.get('feedback_quote') or ''
    result['reported_checks']=[*context.get('reported_checks',[]),*service.get('reported_checks',[])]
    errors=list(service.get('errors',[]))
    if 'feedback_without_source_quote' in errors:
        errors.remove('feedback_without_source_quote')
        result['warnings']=[*service.get('warnings',[]),'feedback_without_source_quote']
        result['customer_feedback']='none'
    result.update(errors=errors,status='invalid' if errors else 'ok',
        inherited_customer_facts={'source_message_id':context['source_message_id'],'verification':'customer_reported'})
    return result
