"""A bounded, provenance-bearing case snapshot, never remedy authorization.

Only archived customer messages and demonstrably delivered support messages at
the current inbound cut can supply history. This module performs read queries
only; it neither invokes a model nor duplicates the service stage engine.
"""
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3

from .customer_statements import _DIFFERENT_CASE, _reports_resolved
from .diagnostic_followup import _reported_actions
from .order_identifiers import extract_order_ids, subject_order_ids
from .service_flow import current_customer_text, current_transaction_request, observed_symptom_quote


_SENT = {'sent', '已发送'}
_DRAFT = {'draft', '草稿', 'failed', '发送失败', 'pending', '待发送', 'unsent', '未发送'}
_SKU = re.compile(r'\b(?:sku|model(?: number)?)\s*[:#]\s*([A-Za-z0-9][A-Za-z0-9_-]*\d[A-Za-z0-9_-]*)', re.I)
_PHONE = re.compile(r'(?:\+?1[ .-]?)?(?:\(\d{3}\)|\b\d{3})[ .-]*\d{3}[ .-]*\d{4}')
_AFFIRMATIVE = re.compile(
    r'\bwe(?:(?:\s+(?:will|can))|[’\']ll|\s+would like to|[’\']d like to|'
    r'\s+(?:are willing|would be (?:happy|glad)) to)?\s+'
    r'(?:(?:kindly|gladly|happily|certainly|also)\s+){0,2}'
    r'(?:send|ship|offer|provide|arrange)\b', re.I)


def _rows(db, sql, args=()):
    cursor = db.execute(sql, args)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


@contextmanager
def _database(db):
    if db is not None:
        yield db
        return
    from app.config import get_settings
    connection = sqlite3.connect(Path(get_settings().db_path).resolve().as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()


def _subject(value):
    return re.sub(r'^(?:(?:re|fw|fwd)\s*:\s*)+', '', value or '', flags=re.I).strip().casefold()


def _compact(value):
    return ' '.join(re.sub(r'(?m)^\s*>+\s?', '', value or '').split()).casefold()


def _party(value):
    return (value or '').strip().casefold()


def _position(row):
    return (row.get('time_position') or 0, row.get('position') or 0)


def _quotation(body):
    quoted, header = [], False
    for line in (body or '').splitlines():
        if re.match(r'(?i)^\s*(On .+ wrote:|From:|发件人[：:]|[- ]*Original Message[- ]*|[- ]*Forwarded message[- ]*)', line):
            header = True
            continue
        if header or line.lstrip().startswith('>'):
            quoted.append(re.sub(r'^\s*>+\s?', '', line))
    return '\n'.join(quoted)


def _slot(value, row, quote=None, verification='customer_reported'):
    result = {'value': value, 'source_message_id': row.get('message_id'),
            'quote': quote if quote is not None else current_customer_text(row.get('body_text') or ''),
            'verification': verification}
    if row.get('_contact_scope_proof'):
        result['scope_proof'] = row['_contact_scope_proof']
    return result


def _case_products(db, values, gaps):
    """Canonicalize exact catalog identities, retaining unresolved evidence."""
    from .product_catalog import explicit_catalog_product
    result = set()
    for value in values:
        product = explicit_catalog_product(db, value)
        if product.get('status') == 'found':
            result.add(product['sku'].upper())
        else:
            result.add(value.upper())
            gaps.append('product_catalog_identity_ambiguous' if product.get('status') == 'ambiguous'
                        else 'product_catalog_identity_unknown')
    return result


def _identity_text(text):
    """Remove transport and media references before interpreting product identity."""
    text = re.sub(r'https?://\S+|www\.\S+|cid:\S+', ' ', text, flags=re.I)
    text = re.sub(r'\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', ' ', text, flags=re.I)
    text = re.sub(r'\[(?:image|attachment|inline|cid)\s*:[^\]]*\]|<[^>]*>', ' ', text, flags=re.I)
    return re.sub(r'\b[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpe?g|png|webp|gif|bmp|heic|tiff?|mov|mp4|avi|pdf|docx?|xlsx?|zip|txt|svg)\b',
                  ' ', text, flags=re.I)


def _identity_values(row, db=None, gaps=None):
    """Memoize identity reads only within this build's private archived row."""
    gaps = gaps if gaps is not None else []
    key = (id(db), row.get('body_text') or '')
    cached = row.get('_case_identity_cache')
    if cached and cached[0] == key:
        for gap in cached[2]:
            if gap not in gaps:
                gaps.append(gap)
        return set(cached[1])
    local_gaps = []
    values = _extract_identity_values(row, db, local_gaps)
    row['_case_identity_cache'] = (key, tuple(values), tuple(local_gaps))
    gaps.extend(gap for gap in local_gaps if gap not in gaps)
    return values


def _extract_identity_values(row, db=None, gaps=None):
    """Use customer product assertions or exact catalog matches, never bare tokens."""
    gaps = gaps if gaps is not None else []
    text = _identity_text(current_customer_text(row.get('body_text') or ''))
    values = {match[1].upper() for match in _SKU.finditer(text)}
    code = r'([A-Za-z][A-Za-z0-9_-]{1,119})'
    asserted = re.compile(
        r'\b(?:my|our|the|this|that)\s+' + code + r'\s+(?:'
        r'(?:lights?|lamps?|transformers?|sensors?|products?|units?)\b|'
        r'(?:still\s+)?(?:does not|doesn[’\']t|will not|won[’\']t|stopped|is not)\s+(?:work|working|light|turn))', re.I)
    values.update(match[1].upper() for match in asserted.finditer(text) if re.search(r'\d', match[1]))
    if db is None:
        return values
    if values:
        return _case_products(db, values, gaps)
    from .product_catalog import explicit_catalog_product
    product = explicit_catalog_product(db, text)
    if product.get('status') == 'found':
        return {product['sku'].upper()}
    if product.get('status') == 'ambiguous':
        gaps.append('product_catalog_identity_ambiguous')
    return set()


def _remote_failure_quote(text):
    """A literal current assertion, excluding embedded quotes and hypotheses."""
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        if re.fullmatch(r'(?:(?:I|we) (?:have )?tested,? and )?neither remote works consistently[.!]?|'
                        r'(?:both )?remotes? (?:still )?(?:does not|do not|doesn.t|don.t) work[.!]?', clause.strip(), re.I):
            return clause.strip()
    return ''


def _issue_quote(text):
    if remote := _remote_failure_quote(text):
        return remote
    if quote := observed_symptom_quote(text):
        return quote
    # Normalize spelling only for recognition. Persist the customer's literal
    # clause, including its missing apostrophe, as the reported source.
    for clause in re.split(r'(?<=[.!?])\s+|\n+', text):
        normalized = re.sub(r'\b(dont|doesnt|wont)\b',
                            lambda match: {'dont': "don't", 'doesnt': "doesn't", 'wont': "won't"}[match[1].lower()],
                            clause, flags=re.I)
        if normalized != clause and observed_symptom_quote(normalized):
            return clause.strip()
    from .light_out import _observed
    if _observed(text) in {'replacement', 'direct', 'all_dark'}:
        return text
    return ''


def _remote_battery_action(clause, text):
    """Require an asserted battery action on the current remote's batteries.

    Full-clause grammar prevents an embedded quote/hypothesis or a battery
    belonging to another device from inheriting a remote mention elsewhere.
    """
    if not re.search(r'\bremotes?\b', text, re.I):
        return ''
    report = re.fullmatch(
        r'(?:I|we)\s+(?:have\s+)?(checked|tested|replaced|changed)\s+'
        r'(?:(?:each|the|both|all|my|our)\s+)?batter(?:y|ies)'
        r'(?:\s+(?:in|of|for)\s+(?:(?:the|my|our|both)\s+)?(?:remote controls?|remotes?))?'
        r'(?:\s+with\s+(?:a\s+)?new\s+(?:one|ones|batter(?:y|ies)))?'
        r'(?:,?\s+and it (?:looks|appears|is|was) (?:to be )?within normal range)?[.!]?',
        clause.strip(), re.I)
    return report[1].lower() if report else ''


def _checks(text):
    actions = _reported_actions(text)
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        if '?' in clause or re.search(r'\b(?:if|not|never|will|would|should|could|didn.t|haven.t|cannot)\b', clause, re.I):
            continue
        for kind, pattern in (
            ('remote_battery_replacement', r'\b(?:I|we)\s+(?:have\s+)?(?:replaced|changed)\b[^.!?]{0,50}\b(?:each |the |both |all )?batter(?:y|ies)\b'),
            ('remote_battery_check', r'\b(?:I|we)\s+(?:have\s+)?(?:checked|tested|replaced|changed)\b[^.!?]{0,50}\b(?:each |the |both |all )?batter(?:y|ies)\b'),
            ('electrical_checks', r'\b(?:I|we)\s+(?:have\s+)?(?:checked|tested|inspected)\b[^.!?]{0,100}\b(?:power load|transformer|wiring|voltage)\b'),
            ('connector_change', r'\b(?:I[’\']ve |I have |I |we |)(?:changed|replaced|swapped)\b[^.!?]{0,45}\bconnector\b'),
            ('wire_position_change', r'\b(?:changed|moved|swapped)\b[^.!?]{0,35}\bposition\b[^.!?]{0,25}\bwire\b'),
        ):
            if (re.search(pattern, clause, re.I)
                    and (not kind.startswith('remote_battery_') or
                         _remote_battery_action(clause, text) in
                         ({'replaced', 'changed'} if kind == 'remote_battery_replacement' else {'checked', 'tested'}))):
                actions.append({'kind': kind, 'quote': clause.strip(), 'verification': 'customer_reported'})
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        if ('?' not in clause and not re.search(r'\b(?:if|suppose|would|will|should|not tested|never tested)\b', clause, re.I)
                and re.search(r'\b(?:I|we) (?:have )?tested (?:all )?\d+\b', clause, re.I)):
            actions.append({'kind': 'reported_test', 'quote': clause.strip(), 'verification': 'customer_reported'})
    return actions


def _facts(row, db=None, gaps=None):
    text = current_customer_text(row.get('body_text') or '')
    result = {}
    from .case_fact_extractors import _without_media_links
    orders = extract_order_ids(_without_media_links(text))
    if not orders:
        orders = subject_order_ids(row.get('subject') or '')
    if orders:
        result['order_ids'] = _slot(orders, row, text if extract_order_ids(text) else row['subject'])
    if len(products := _identity_values(row, db, gaps)) == 1:
        result['sku'] = _slot(next(iter(products)), row, text)
    if symptom := _issue_quote(text):
        result['issue'] = _slot(symptom, row, symptom)
    purpose = current_transaction_request(text)
    if not purpose and re.search(r'\b(?:please|want|need|request)\b[^.!?\n]{0,45}\breplacement\b', text, re.I):
        purpose = 'return_refund'
    if purpose:
        result['request_purpose'] = _slot(purpose, row, text)
    from .return_intake import current_case_choice
    if (choice := current_case_choice(text)) in ('declined', 'on_hold'):
        result['customer_choice'] = _slot(choice, row, text)
    if quantity := re.search(r'\b(\d{1,3})\s+(?:defective |broken |replacement )?(?:lights?|units?|lamps?|transformers?|parts?)\b', text, re.I):
        result['reported_count'] = _slot(int(quantity[1]), row, quantity[0])
        if re.search(r'\b(?:defective|broken)\b', quantity[0], re.I):
            result['affected_quantity'] = _slot(int(quantity[1]), row, quantity[0])
    if quantity := re.search(r'\b(\d{1,3}) of (?:the |my |our )?lights?\s+(?:are |is )?(?:off|not working|broken|defective)\b', text, re.I):
        result['affected_quantity'] = _slot(int(quantity[1]), row, quantity[0])
        result['reported_count'] = _slot(int(quantity[1]), row, quantity[0])
    from .quantity_reports import analyze as quantity_report
    if report := quantity_report(text, row.get('message_id')):
        result['component_quantity_report'] = _slot(report, row, report['quote'], report['verification'])
        # Compatibility fields are projections of the same assertion, never a
        # second pass that can recover a quoted or rejected relation's numbers.
        result.pop('reported_count', None)
        result.pop('affected_quantity', None)
        if not report.get('status') and report.get('object', {}).get('role') == 'light':
            affected = _slot(report['affected']['value'], row, report['quote'])
            affected.update(unit=report['affected']['unit'], object=report['object'])
            result['affected_quantity'] = affected
            result['reported_count'] = dict(affected)
    labels = r'(?:recipient(?: name)?|full name|name|shipping address|delivery address|address|phone(?: number)?)'
    from .return_intake import _shipping_address, _ADDRESS
    from .sent_case_continuation import _contacts
    contact_text = re.sub(r'(?i)\s*[-*]?\s*(?=' + labels + r'\s*:)', '\n', text)
    for match in re.finditer(r'(?im)(?<!\w)(' + labels + r')\s*:\s*([^\r\n]*?)'
                             r'(?=\s*(?:[-*]\s*)?' + labels + r'\s*:|[\r\n]|$)', text):
        label = match[1].lower()
        name = ('delivery_phone' if label.startswith('phone') else 'shipping_address' if 'address' in label else 'recipient')
        value = match[2].strip(' \t-*')
        if (name == 'delivery_phone' and _contacts(contact_text)[1]
                and _PHONE.fullmatch(value)
                or name == 'shipping_address' and _shipping_address(value)
                or name == 'recipient' and re.fullmatch(r"[A-Z][A-Za-z'’-]+(?:[ \t]+[A-Z][A-Za-z'’-]+){1,3}", value)):
            result[name] = _slot(value, row, match[0].strip(' \t-*'))
    phone_text = text
    for order in extract_order_ids(phone_text):
        phone_text = phone_text.replace(order, '')
    if phone := _PHONE.search(phone_text):
        result['delivery_phone'] = _slot(phone[0], row, phone[0])
    from .after_sales_followup import _replacement_contact_fields
    compact_address, _ = _contacts(contact_text)
    normalized = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', contact_text)
    normalized = re.sub(r'\b([A-Za-z]{2})\.\s*(?=\d{5}\b)', r'\1 ', normalized)
    normalized = normalized.replace('[', '\n').replace(']', '\n')
    address_present, _ = _replacement_contact_fields(normalized)
    if 'shipping_address' not in result and (_shipping_address(normalized) or address_present or compact_address):
        if address := _ADDRESS.search(normalized):
            result['shipping_address'] = _slot(address[0].strip(' []'), row, text)
        elif address_present:
            result['shipping_address'] = _slot(normalized.strip(), row, text)
        elif compact_address:
            # The established contact parser handles phones joined to the door
            # number and states joined to ZIPs. Preserve the literal contact
            # block when it proves presence without returning parsed segments.
            result['shipping_address'] = _slot(text, row, text)
    if 'recipient' not in result:
        name = re.search(r'\bmy name is\s+([A-Z][A-Za-z\'’-]+(?:\s+[A-Z][A-Za-z\'’-]+){1,3})(?=[.!\n]|$)', text, re.I)
        if not name:
            name = re.search(r'(?m)^\s*([A-Z][A-Za-z\'’-]+(?:[ \t]+[A-Z][A-Za-z\'’-]+){1,3})\s*\n(?=\s*\d{1,6}\s)', normalized)
        if not name and compact_address and (phone := _PHONE.search(phone_text)):
            name = re.fullmatch(r'\s*([A-Z][A-Za-z\'’-]+(?:[ \t]+[A-Z][A-Za-z\'’-]+){1,3})\s*', phone_text[:phone.start()])
        if name:
            result['recipient'] = _slot(name[1].strip(), row, name[0].strip())
        elif 'shipping_address' in result and row.get('customer_name'):
            result['recipient'] = _slot(row['customer_name'], row, row['customer_name'])
    return result


def _contact_supplement(row):
    """Do not merge a substantive new request as a shipping-detail supplement."""
    text = current_customer_text(row.get('body_text') or '')
    from .return_intake import current_case_choice
    if current_case_choice(text):
        return False
    facts = _facts(row)
    return bool(any(facts.get(key) for key in ('recipient', 'shipping_address', 'delivery_phone'))
                and '?' not in text and not _DIFFERENT_CASE.search(text) and not current_transaction_request(text)
                and not _issue_quote(text)
                and not re.search(r'\b(?:refund|cancel|instead|rather than|manual|instructions?|diagram|'
                                  r'please (?:wait|hold|pause)|do not (?:send|proceed))\b', text, re.I))


def _physical_promise(text):
    """A delivered promise to send physical goods, excluding documents/marketing."""
    goods = r'(?:(?:replacement|new|another)\s+)?(?:photocell\s+)?(?:sensors?|bulbs?|transformers?|lights?|lamps?|parts?|connectors?|remotes?|adapters?)'
    for clause in re.split(r'(?<=[.!?])\s+|\n+', text):
        if re.search(r'\b(?:not|cannot|can.t|unable|never|won.t|no longer)\b', clause, re.I):
            continue
        if not _AFFIRMATIVE.search(clause):
            continue
        if not re.search(r'\b(?:send|ship|offer|arrange)\b', clause, re.I):
            continue
        match = re.search(r'\b(?:send|ship|offer)\b(?:\s+(?:you|out|a|an|the|some|one|two|another|new)){0,3}\s*'
                          r'(?:(\d{1,3})\s+)?(' + goods + r')\b', clause, re.I)
        if match:
            return match[2], int(match[1]) if match[1] else None, clause.strip()
    return None


def _archive(db, state):
    """Return same-party, known-subject messages strictly before current inbound."""
    from .return_intake import _mail_time
    current = _rows(db, "SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'",
                    (state.get('conversation_id'), state.get('message_id')))
    if len(current) != 1:
        return None, []
    current = current[0]
    cutoff = _mail_time(current.get('email_time'))
    if cutoff is None:
        return current, []
    current['time_position'] = cutoff.timestamp()
    if current_customer_text(current.get('body_text') or '') != current_customer_text(state.get('body_text') or ''):
        return None, []
    sender, subject = _party(current.get('from_email')), _subject(current.get('subject'))
    if not sender or not subject:
        return current, []
    # SQLite treats naive timestamps as UTC; this project explicitly treats
    # them as local +08. Read times first and normalize before loading bodies.
    metadata = _rows(db, 'SELECT rowid AS position,email_time FROM emails WHERE conversation_id=?',
                     (current['conversation_id'],))
    positions = [row['position'] for row in metadata if (time := _mail_time(row.get('email_time')))
                 and (time, row['position']) < (cutoff, current['position'])]
    if not positions:
        return current, []
    placeholders = ','.join('?' for _ in positions)
    prior = _rows(db, 'SELECT rowid AS position,* FROM emails WHERE rowid IN (' + placeholders + ')', positions)
    for row in prior:
        row['time_position'] = _mail_time(row['email_time']).timestamp()
    prior.sort(key=_position)
    return current, [row for row in prior if _subject(row.get('subject')) == subject and (
        row.get('direction') == '收' and _party(row.get('from_email')) == sender
        or row.get('direction') == '发' and _party(row.get('to_email')) == sender
        and _party(row.get('from_email')) == _party(current.get('to_email')))]


def _delivery(db, current, prior):
    inbound = [row for row in prior if row.get('direction') == '收'] + [current]
    outbound = [row for row in prior if row.get('direction') == '发']
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    deliveries = []
    if 'ai_reply_delivery' in tables:
        columns = {row[1] for row in db.execute('PRAGMA table_info(ai_reply_delivery)')}
        if {'message_id', 'reply_body', 'sent_at'} <= columns:
            from .return_intake import _mail_time
            cutoff = _mail_time(current.get('email_time'))
            candidate_ids = {value for row in outbound for value in (row['message_id'], row.get('in_reply_to')) if value}
            if candidate_ids:
                placeholders = ','.join('?' for _ in candidate_ids)
                metadata = _rows(db, 'SELECT message_id,sent_at FROM ai_reply_delivery WHERE message_id IN (' + placeholders + ')', tuple(candidate_ids))
                for metadata_row in metadata:
                    sent_at = _mail_time(metadata_row.get('sent_at'))
                    if cutoff and sent_at and sent_at < cutoff:
                        deliveries.extend(_rows(db, 'SELECT * FROM ai_reply_delivery WHERE message_id=? AND sent_at=?',
                                                (metadata_row['message_id'], metadata_row['sent_at'])))
    result = []
    for row in outbound:
        status = str(row.get('send_status') or '').strip().lower()
        if status in _DRAFT or status and status not in _SENT:
            continue
        proof = None
        text = _compact(current_customer_text(row.get('body_text') or ''))
        if not text:
            continue
        if status in _SENT:
            proof = {'kind': 'sent_status', 'source_message_id': row['message_id']}
        if not proof:
            replies = [reply for reply in inbound if reply.get('in_reply_to') == row['message_id']
                       and _position(reply) > _position(row)]
            if replies:
                proof = {'kind': 'customer_reply', 'source_message_id': replies[0]['message_id']}
        if not proof or proof['kind'] == 'sent_status':
            for delivery in deliveries:
                # Delivery.message_id is normally the inbound source, not the outbound ID.
                if (delivery['message_id'] in {row['message_id'], row.get('in_reply_to')}
                        and text == _compact(current_customer_text(delivery.get('reply_body') or ''))):
                    proof = {'kind': 'delivery_record', 'source_message_id': delivery['message_id']}
                    break
        if not proof and len(text) >= 80:
            for reply in inbound:
                if _position(reply) <= _position(row):
                    continue
                raw = reply.get('body_text') or ''
                # Text in the customer's fresh paragraph is not an archived quotation.
                quoted = _quotation(raw)
                if text not in _compact(quoted):
                    continue
                candidates = [other for other in outbound if _compact(current_customer_text(other.get('body_text') or '')) == text]
                if len(candidates) == 1:
                    proof = {'kind': 'unique_full_quote', 'source_message_id': reply['message_id']}
                    break
        if proof:
            result.append({**_slot(current_customer_text(row.get('body_text') or ''), row,
                                   verification='delivered_support_message'),
                           'message_id': row['message_id'], 'delivery_proof': proof})
    return result


def _snapshot(state, db):
    current = {'message_id': state.get('message_id'), 'body_text': state.get('body_text') or ''}
    prior, sent, gaps, conflicts = [], [], [], []
    if db is not None:
        try:
            archived, prior = _archive(db, state)
            if archived is not None:
                current = archived
                sent = _delivery(db, current, prior)
        except (sqlite3.Error, KeyError, TypeError) as error:
            gaps.append('history_unavailable:' + type(error).__name__)
    text = current_customer_text(current.get('body_text') or '')
    fresh = _facts(current, db, gaps)
    current_products = _identity_values(current, db, gaps)
    # A subject is a boundary, never by itself a continuation proof. Walk actual
    # reply ancestry, supplemented only by a proven unique quotation/delivery.
    by_id = {row['message_id']: row for row in prior}
    delivered_ids={item['message_id'] for item in sent}
    ancestry = {current.get('message_id')}
    references = set(re.findall(r'<[^>]+>', current.get('references_text') or ''))
    ancestry.update(reference for reference in references if reference in by_id)
    for parent in [current.get('in_reply_to'), *references]:
        visited = set()
        while parent in by_id and parent not in visited:
            if by_id[parent].get('direction')=='发' and parent not in delivered_ids:
                break
            visited.add(parent)
            ancestry.add(parent)
            parent = by_id[parent].get('in_reply_to')
    customer_roots = [row for row in prior if row.get('direction') == '收'
                      and not row.get('in_reply_to')]
    for item in sent:
        proof = item['delivery_proof']
        quotation_link = proof['kind'] == 'unique_full_quote' and proof['source_message_id'] in ancestry
        # Missing imported references may use an actual delivery record only
        # when there is one customer origin, never between competing cases.
        delivery_parent = by_id[item['message_id']].get('in_reply_to')
        delivery_link = (proof['kind'] == 'delivery_record' and (delivery_parent in ancestry or len(customer_roots) == 1
                         and delivery_parent == customer_roots[0]['message_id']))
        if quotation_link or delivery_link:
            parent = item['message_id']
            while parent in by_id and parent not in ancestry:
                ancestry.add(parent)
                parent = by_id[parent].get('in_reply_to')
    sent = [item for item in sent if item['message_id'] in ancestry]
    # A requested address and phone may arrive as two consecutive replies to
    # the same support message. This is a direct shared-parent link, never a
    # subject-only history search. Keep each field's actual customer source.
    parent = next((item for item in sent if item['message_id'] == current.get('in_reply_to')), None)
    from .case_fact_extractors import _order_only, _SKU_ANSWER, _MEDIA_NOTE, _MEDIA_LINK_REPLY, _MEDIA_UNABLE_REPLY
    def collection_supplement(row):
        source_text=current_customer_text(row.get('body_text') or '')
        return bool(_contact_supplement(row) or _order_only(source_text,extract_order_ids(source_text))
                    or _SKU_ANSWER.fullmatch(source_text) or _MEDIA_NOTE.fullmatch(source_text)
                    or _MEDIA_LINK_REPLY.fullmatch(source_text) or _MEDIA_UNABLE_REPLY.fullmatch(source_text))
    if parent and collection_supplement(current):
        expected = dict(fresh)
        for row in reversed(prior):
            if row['message_id'] in ancestry and row.get('direction') == '收':
                for key, value in _facts(row, db, gaps).items():
                    expected.setdefault(key, value)
        for row in prior:
            if (row.get('direction') != '收' or row.get('in_reply_to') != parent['message_id']
                    or _position(row) <= _position(by_id[parent['message_id']])):
                continue
            from .return_intake import current_case_choice
            row_text = current_customer_text(row.get('body_text') or '')
            choice = current_case_choice(row_text) or current_transaction_request(row_text)
            if not collection_supplement(row) and not choice:
                continue
            facts = _facts(row, db, gaps)
            if any(key in facts and key in expected and facts[key]['value'] != expected[key]['value']
                   for key in ('order_ids', 'sku')):
                continue
            row['_contact_scope_proof'] = {'kind': 'same_delivered_contact_request',
                'request_source_message_id': parent['message_id'], 'current_reply_message_id': current.get('message_id')}
            if choice:
                # A later phone number is not consent to discard this customer's
                # linked pause, refusal or alternate remedy request.
                conflicts.append({'slot': 'customer_choice', 'reason': 'prior_customer_choice_requires_resolution',
                                  **_slot(choice, row)})
                continue
            ancestry.add(row['message_id'])
    connected = []
    for row in reversed(prior):
        if row['message_id'] in ancestry:
            if row.get('direction')!='发' or row['message_id'] in delivered_ids:
                ancestry.add(row.get('in_reply_to'))
            if row.get('direction') == '收':
                connected.append(row)
    customers = list(reversed(connected))
    # Boundaries persist through later short contact answers. A change in the
    # middle of the ancestry must not attach its new identity to an old offer.
    previous_facts = {}
    segment_start = None
    for row in [*customers, current]:
        row_text = current_customer_text(row.get('body_text') or '')
        facts = _facts(row, db, gaps)
        changed = [name for name in ('order_ids', 'sku') if name in facts and name in previous_facts
                   and facts[name]['value'] != previous_facts[name]['value']]
        if _DIFFERENT_CASE.search(row_text) or changed:
            segment_start = row
            for name in changed:
                conflicts.append({'slot': name, 'previous': previous_facts[name], 'current': facts[name]})
            if not changed:
                conflicts.append({'slot': 'case_identity', 'reason': 'customer_new_case',
                                  'source_message_id': row['message_id'], 'quote': row_text})
            previous_facts = {}
        previous_facts.update(facts)
    if segment_start:
        if segment_start.get('message_id') != current.get('message_id'):
            for conflict in conflicts:
                conflict['resolved_by_scope'] = True
        customers = [row for row in customers if _position(row) >= _position(segment_start)]
        sent = [item for item in sent if _position(by_id[item['message_id']]) >= _position(segment_start)]
    reset = bool(_DIFFERENT_CASE.search(text))
    for row in customers:
        old = _facts(row, db, gaps)
        old_products = _identity_values(row, db, gaps)
        if current_products and old_products and (current_products != old_products or len(current_products) > 1):
            reset = True
            conflicts.append({'slot': 'sku', 'previous': _slot(sorted(old_products), row),
                              'current': _slot(sorted(current_products), current)})
        for name in ('order_ids', 'sku'):
            if name in fresh and name in old and fresh[name]['value'] != old[name]['value']:
                reset = True
                conflicts.append({'slot': name, 'previous': old[name], 'current': fresh[name]})
    if reset:
        if not conflicts:
            conflicts.append({'slot': 'case_identity', 'reason': 'current_new_case', 'source_message_id': current.get('message_id'), 'quote': text})
        customers, sent = [], []
    slots, checks = {}, []
    for row in [*customers, current]:
        incoming = _facts(row, db, gaps)
        quantity = incoming.get('component_quantity_report') or {}
        previous_quantity = slots.get('component_quantity_report') or {}
        if (quantity.get('verification') == 'not_asserted'
                and previous_quantity.get('verification') == 'customer_reported'
                and not previous_quantity.get('value', {}).get('status')):
            # A fresh quotation/question is an observation, not a correction of
            # a still-scoped earlier customer assertion. Keep both provenances.
            incoming['component_quantity_observation'] = incoming.pop('component_quantity_report')
        slots.update(incoming)
        for check in _checks(current_customer_text(row.get('body_text') or '')):
            recorded = {**_slot(check['kind'], row, check['quote']), 'kind': check['kind'], 'status': 'reported_completed'}
            if check['kind'] == 'reported_test':
                request = next((item for item in sent if item['message_id'] == row.get('in_reply_to')
                                and re.search(r'\btest\w*\b', item['quote'], re.I)), None)
                if request:
                    recorded['request_source_message_id'] = request['message_id']
                gaps.append('diagnostic_test_scope_not_confirmed')
            checks.append(recorded)
    # Current explicit redirection invalidates continuation of an older offer.
    redirections = [row for row in [*customers, current] if re.search(
        r'\b(?:instead|cancel|do not send|don.t send|different (?:model|item)|(?:want|request|need) (?:a )?refund)\b',
        current_customer_text(row.get('body_text') or ''), re.I)]
    commitments = []
    for item in sent:
        quote = item['quote']
        later_redirection = next((row for row in redirections if _position(row) > _position(by_id[item['message_id']])), None)
        redirected = later_redirection is not None
        kinds = []
        physical = _physical_promise(quote)
        if physical or any(_AFFIRMATIVE.search(clause) and re.search(r'\breplacement\b', clause, re.I)
               and not re.search(r'\b(?:not|cannot|can.t|unable|never|won.t|no longer)\b', clause, re.I)
               and not re.search(r'\breplacement\s+(?:instructions?|manuals?|invoices?|documents?|offers?)\b', clause, re.I)
               for clause in re.split(r'(?<=[.!?])\s+|\n+', quote)):
            kinds.append('replacement_offer')
        positive = [clause for clause in re.split(r'(?<=[.!?])\s+|\n+', quote)
                    if _AFFIRMATIVE.search(clause)
                    and not re.search(r'\b(?:cannot|can.t|not|never|unable|won.t|no longer)\b', clause, re.I)]
        if any(re.search(r'\brefund\b', clause, re.I) and re.search(r'\d{1,2}\s*%', clause) for clause in positive):
            kinds.append('refund_offer')
        if any(re.search(r'\bdiscount code\b', clause, re.I) for clause in positive):
            kinds.append('discount_offer')
        conditions = [clause.strip() for clause in re.split(r'(?<=[.!?])\s+|\n+', quote)
                      if re.search(r'\b(?:if|subject to|once|after (?:review|verification|approval))\b', clause, re.I)
                      and not re.search(r'\b(?:if you have|if you need|questions|concerns|appreciate.{0,15}if)\b', clause, re.I)
                      and re.search(r'\b(?:send|ship|offer|arrange|approv|confirm|verif|eligib)\w*\b', clause, re.I)]
        rejected = bool(re.search(r'\b(?:cannot|can.t|unable to|will not|won.t|no longer)\b[^.!?]{0,50}\breplacement\b', quote, re.I))
        rejected_kinds = {'replacement_offer'} if rejected else set()
        for rejected_kind, target in (('refund_offer', r'refund'), ('discount_offer', r'discount(?: code)?')):
            if re.search(r'\b(?:cannot|can.t|unable to|will not|won.t|no longer)\b[^.!?]{0,65}\b' + target + r'\b', quote, re.I):
                rejected_kinds.add(rejected_kind)
        for previous in commitments:
            if (previous['kind'] in kinds or previous['kind'] in rejected_kinds
                    or kinds and re.search(r'\binstead\b', quote, re.I)) and previous['status'] == 'active':
                previous.update(status='superseded', superseded_by_message_id=item['message_id'])
        item['status'] = 'superseded' if redirected else 'delivered'
        if redirected:
            item['superseded_by_message_id'] = later_redirection.get('message_id')
        else:
            for kind in kinds:
                commitment = {**item, 'kind': kind, 'status': 'active', 'conditions': conditions}
                if physical and kind == 'replacement_offer':
                    support_row = by_id[item['message_id']]
                    commitment['promised_item'] = _slot(physical[0], support_row, physical[2], 'delivered_support_message')
                    if physical[1] is not None:
                        commitment['quantity'] = _slot(physical[1], support_row, physical[2], 'delivered_support_message')
                commitments.append(commitment)
    events = []
    if re.search(r'\b(?:I|we)\s+(?:have\s+)?received\b', text, re.I):
        events.append({**_slot(text, current), 'kind': 'customer_receipt_report'})
    if re.search(r'\b(?:pay|payment|credit card|charged)\b', text, re.I) and '?' in text:
        events.append({**_slot(text, current), 'kind': 'payment_question'})
    if re.search(r'\b(?:wrong (?:item|style|product)|not the sensor|do not match|does not match)\b', text, re.I):
        events.append({**_slot(text, current), 'kind': 'wrong_item_report'})
    if sent and not current_transaction_request(text) and '?' not in text:
        request = sent[-1]
        if (current.get('in_reply_to') == request['message_id']
                and re.search(r'\b(?:confirm|which|whether)\b', request['quote'], re.I)):
            choices = re.findall(r'\b(?:umbrella|spotlights?|path(?:way)? lights?|transformers?)\b', request['quote'], re.I)
            answered = next((choice for choice in choices if re.search(r'\b' + re.escape(choice) + r'\b', text, re.I)), None)
            if answered:
                detail = {**_slot(answered, current, text), 'request_source_message_id': request['message_id']}
                slots['requested_detail'] = detail
                events.append({**detail, 'kind': 'requested_product_identity_answer'})
    if db is not None:
        try:
            columns = {row[1] for row in db.execute('PRAGMA table_info(attachments)')}
            if 'email_id' in columns:
                count = db.execute('SELECT count(*) FROM attachments WHERE email_id=?', (current.get('message_id'),)).fetchone()[0]
                if count:
                    events.append({**_slot(count, current, '', 'present_unreviewed'), 'kind': 'current_attachment_present'})
                    gaps.append('attachment_content_review_required')
        except sqlite3.Error:
            pass
    resolved = _reports_resolved(text)
    fault = bool(_issue_quote(text))
    phase = ('diagnostics_reported_fault_persists' if checks and fault else 'customer_reported_resolved' if resolved and not fault
             else 'awaiting_service_review' if commitments else 'collecting_case_information' if not slots.get('order_ids') else 'case_open')
    if 'order_ids' not in slots:
        gaps.append('order_identifier_missing')
    if 'sku' not in slots:
        gaps.append('product_identity_not_verified')
    if slots.get('reported_count') and not slots.get('affected_quantity'):
        gaps.append('quantity_semantics_unknown')
    if commitments or slots.get('request_purpose', {}).get('value') == 'return_refund' or phase == 'diagnostics_reported_fault_persists':
        gaps.append('remedy_authorization_not_established')
    if sent and not any(item.get('status') == 'active' for item in commitments) and any(
            re.search(r'\b(?:replacement|refund|discount code|send|ship)\b', item['quote'], re.I) for item in sent):
        gaps.append('support_terms_not_an_active_commitment')
    result = {'schema_version': 1, 'conversation_id': state.get('conversation_id'),
            'current_message_id': state.get('message_id'), 'current_customer_message': text,
            'slots': slots, 'checks': checks, 'sent_history': sent, 'commitments': commitments, 'events': events,
            'phase': phase, 'gaps': list(dict.fromkeys(gaps)), 'conflicts': conflicts,
            'history_message_ids': [row['message_id'] for row in customers] + [item['message_id'] for item in sent]}
    last_inbound=next((row for row in reversed(prior) if row.get('direction')=='收'),None)
    result['intake_scope_valid']=bool(not last_inbound or last_inbound['message_id'] in ancestry)
    from .case_fact_record import enrich
    return enrich(state, db, current, customers, result)


def build(state, db=None):
    """Build from current input and scoped archive; old snapshots are never trusted."""
    if db is not None:
        return _snapshot(state, db)
    try:
        with _database(None) as connection:
            return _snapshot(state, connection)
    except (sqlite3.Error, OSError):
        return _snapshot(state, None)


def prepare_input(state, db=None):
    """Return a new input with consistent reported identity for existing lookup."""
    from .case_fact_extractors import media_link_order_tokens
    tokens=set(media_link_order_tokens(state.get('body_text') or ''))
    if tokens & set(state.get('order_ids') or []):
        state={**state,'order_ids':[order for order in state.get('order_ids') or [] if order not in tokens]}
    progress = build(state, db)
    result = {**state, 'case_progress': progress}
    slots = progress['slots']
    blocked = any(not item.get('resolved_by_scope') and item.get('slot') in
                  ('order_ids','order_identity','sku','case_identity','verified_product_identity')
                  for item in progress['conflicts'])
    if not blocked and not state.get('order_ids') and slots.get('order_ids'):
        result['order_ids'] = list(slots['order_ids']['value'])
    issue = slots.get('issue')
    if (issue and issue['source_message_id'] != state.get('message_id') and not blocked
            and not state.get('customer_statement_context')):
        # Keep the statement API's explicit non-verification markers. A received
        # support email does not prove a shipped item or diagnostic completion.
        source = next((item for item in [slots.get('order_ids'), issue] if item and item['source_message_id'] == issue['source_message_id']), issue)
        result['customer_statement_context'] = {
            'source_message_id': issue['source_message_id'], 'current_message_id': state.get('message_id'),
            'customer_message': source['quote'], 'symptom_quote': issue['quote'], 'issue_summary': issue['value'],
            'issue_kind': 'fault', 'symptom_specific': True, 'verification': 'customer_reported',
            'claimed_order_ids': slots.get('order_ids', {}).get('value', []),
            'reported_checks': progress['checks'], 'delivery_verified': False, 'plan_completion_verified': False,
            'request_purpose': slots.get('request_purpose', {}).get('value', 'troubleshooting')}
    return result


def refresh(state, db=None):
    """Graph node update containing only the rebuilt persisted snapshot."""
    return {'case_progress': build(state, db)}
