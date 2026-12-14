"""Read-only archived mail sources; no case facts or business authorization.

``read_scoped_history(db, state)`` accepts an existing SQLite connection. It
never opens a default database, writes, calls a model, or changes state. The
result contains ``current`` (unaltered caller text plus its unquoted projection),
an immutable-value ``anchor`` (archive IDs, parties, time/row cutoff and hashes),
``history`` (chronological sourced messages with active/background scope),
``availability`` and diagnostic ``gaps``. Background sources are context only,
never current case facts. Even active sources remain reports, not authorization.

Unavailable history is distinct from a successful empty read. On any unsafe
anchor or read failure, history is empty and caller-owned current text survives.
This source-only API deliberately does not prepare or project consumer prompts.
"""
import hashlib
import re
import sqlite3
from email.utils import getaddresses

from .service_flow import current_customer_text
from .troubleshooting import _as_time


_SENT = {'sent', '已发送'}


def _rows(db, sql, args=()):
    cursor = db.execute(sql, args)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _mail_time(value):
    # Same slash-date and naive +08 convention as return_intake._mail_time,
    # without importing that module's business rule dependencies.
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'\s*(\d{4})/(\d{1,2})/(\d{1,2})(?:\s+(\d{1,2}):(\d\d):(\d\d))?\s*', value)
    if match:
        year, month, day, hour, minute, second = match.groups()
        value = f'{year}-{month.zfill(2)}-{day.zfill(2)}T{(hour or "0").zfill(2)}:{minute or "00"}:{second or "00"}'
    return _as_time(value)


def _party(value):
    if not isinstance(value, str) or not value.strip():
        return ''
    addresses = getaddresses([value])
    if len(addresses) != 1:
        return ''
    address = addresses[0][1].strip().casefold()
    return address if re.fullmatch(r'[^\s<>@,;]+@[^\s<>@,;]+', address) else ''


def _subject(value):
    return re.sub(r'^(?:(?:re|fw|fwd)\s*:\s*)+', '', value or '', flags=re.I).strip().casefold()


def _body(value):
    return (value or '').replace('\r\n', '\n').replace('\r', '\n')


def _hash(value):
    return hashlib.sha256((value or '').encode('utf-8')).hexdigest()


def _compact(value):
    return ' '.join(current_customer_text(value or '').split()).casefold()


def _delivery_proofs(db, current, prior):
    """Require positive sent status, matching pre-cut delivery, or a real reply.

    Explicit non-sent status vetoes all alternative proof. Bound delivery events
    take priority over today's sent status: retries keep the old email_time.
    A null status alone is never success. Suggestions/drafts are never queried.
    """
    outbound = [row for row in prior if row['direction'] == '发']
    inbound = [row for row in prior if row['direction'] == '收'] + [current]
    deliveries = []
    if outbound and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_reply_delivery'").fetchone():
        candidate_ids = sorted({value for row in outbound for value in
                                (row['message_id'], row.get('in_reply_to')) if value})
        if candidate_ids:
            marks = ','.join('?' for _ in candidate_ids)
            deliveries = _rows(db, f'SELECT message_id,reply_body,sent_at FROM ai_reply_delivery WHERE message_id IN ({marks})', candidate_ids)
    proofs = {}
    for row in outbound:
        status = str(row.get('send_status') or '').strip().casefold()
        text = _compact(row.get('body_text'))
        if not text or (status and status not in _SENT):
            continue
        bound_deliveries = [item for item in deliveries
                            if item['message_id'] in {row['message_id'], row.get('in_reply_to')}]
        delivery = next((item for item in bound_deliveries
                         if (sent_at := _mail_time(item.get('sent_at'))) is not None
                         and sent_at < current['_time']
                         and _compact(item.get('reply_body')) == text), None)
        if delivery:
            proofs[row['message_id']] = {'kind': 'delivery_record', 'source_message_id': delivery['message_id']}
            continue
        if status in _SENT and not bound_deliveries:
            proofs[row['message_id']] = {'kind': 'sent_status', 'source_message_id': row['message_id']}
            continue
        reply = next((item for item in inbound if item.get('in_reply_to') == row['message_id']
                      and (item['_time'], item['position']) > (row['_time'], row['position'])), None)
        if reply:
            proofs[row['message_id']] = {'kind': 'customer_reply', 'source_message_id': reply['message_id']}
    return proofs


def _active_ids(current, eligible):
    """Only same-subject reply ancestry can promote sources out of background."""
    subject = _subject(current.get('subject'))
    if not subject:
        return set()
    by_id = {row['message_id']: row for row in eligible if _subject(row.get('subject')) == subject}
    active = set()
    references = re.findall(r'<[^>]+>', current.get('references_text') or '')
    for parent in [current.get('in_reply_to'), *references]:
        visited = set()
        while parent in by_id and parent not in visited:
            visited.add(parent)
            active.add(parent)
            parent = by_id[parent].get('in_reply_to')
    return active


def read_scoped_history(db, state) -> dict:
    """Return positively scoped archive sources, retaining current input on failure.

    Availability is ``available`` with reason ``scoped_history`` or
    ``no_eligible_history``, otherwise ``unavailable`` with a machine-readable
    reason. The anchor cutoff is the strict lexicographic (normalized mail time,
    SQLite rowid) pair; delivery events with no own stable sequence must precede
    the current time strictly. Hashes bind full subject/body, including quotes.
    """
    result = {
        'schema_version': 1,
        'anchor': None,
        'current': {'message_id': state.get('message_id'), 'subject': state.get('subject') or '',
                    'body_text': state.get('body_text') or '',
                    'text': current_customer_text(state.get('body_text') or ''),
                    'source': 'current_input', 'archive_verified': False},
        'history': [], 'availability': {}, 'gaps': [],
    }

    def unavailable(reason):
        result['availability'] = {'status': 'unavailable', 'reason': reason}
        return result

    if not state.get('conversation_id') or not state.get('message_id'):
        return unavailable('missing_current_anchor')
    if db is None:
        return unavailable('database_unavailable')
    try:
        current_rows = _rows(db, "SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'",
                             (state['conversation_id'], state['message_id']))
        if len(current_rows) != 1:
            return unavailable('current_anchor_not_found' if not current_rows else 'ambiguous_current_anchor')
        current = current_rows[0]
        sender, mailbox = _party(current.get('from_email')), _party(current.get('to_email'))
        if not sender or not mailbox:
            return unavailable('missing_current_parties')
        cutoff = _mail_time(current.get('email_time'))
        if cutoff is None:
            return unavailable('invalid_current_time')
        mismatch = ('body_text' not in state or _body(state.get('body_text')) != _body(current.get('body_text'))
                    or ('subject' in state and (state.get('subject') or '') != (current.get('subject') or '')))
        for key, expected in [('customer_email', sender), ('from_email', sender), ('to_email', mailbox)]:
            if key in state and _party(state.get(key)) != expected:
                mismatch = True
        if 'email_time' in state and _mail_time(state.get('email_time')) != cutoff:
            mismatch = True
        if mismatch:
            return unavailable('current_input_mismatch')
        current['_time'] = cutoff
        anchor = {key: current[key] for key in ('conversation_id', 'message_id', 'position')}
        anchor.update(email_time=cutoff.isoformat(), from_email=sender, to_email=mailbox,
                      body_sha256=_hash(current.get('body_text')), subject_sha256=_hash(current.get('subject')))
        # Read metadata first so future/foreign message bodies are never loaded.
        metadata = _rows(db, '''SELECT rowid AS position,message_id,email_time,direction,from_email,to_email
                               FROM emails WHERE conversation_id=?''', (state['conversation_id'],))
        positions = []
        for row in metadata:
            time = _mail_time(row.get('email_time'))
            parties = (_party(row.get('from_email')), _party(row.get('to_email')))
            expected = (sender, mailbox) if row['direction'] == '收' else (mailbox, sender)
            if row['direction'] not in {'收', '发'} or parties != expected or time is None:
                continue
            if (time, row['position']) < (cutoff, current['position']):
                positions.append(row['position'])
        prior = []
        if positions:
            marks = ','.join('?' for _ in positions)
            prior = _rows(db, f'SELECT rowid AS position,* FROM emails WHERE rowid IN ({marks})', positions)
        for row in prior:
            row['_time'] = _mail_time(row['email_time'])
        prior.sort(key=lambda row: (row['_time'], row['position']))
        proofs = _delivery_proofs(db, current, prior)
        eligible = [row for row in prior if row['direction'] == '收' or row['message_id'] in proofs]
        active = _active_ids(current, eligible)
        history = []
        for row in eligible:
            is_active = row['message_id'] in active
            source = {key: row.get(key) for key in ('message_id', 'conversation_id', 'position', 'direction',
                                                   'from_email', 'to_email', 'subject', 'body_text', 'in_reply_to')}
            source.update(email_time=row['_time'].isoformat(), text=current_customer_text(row.get('body_text') or ''),
                          body_sha256=_hash(row.get('body_text')), scope='active' if is_active else 'background',
                          verification='customer_reported' if row['direction'] == '收' else 'delivered_support_message',
                          scope_proof={'kind': 'reply_ancestry' if is_active else 'same_party_background',
                                       'source_message_id': current['message_id']})
            if row['message_id'] in proofs:
                source['delivery_proof'] = proofs[row['message_id']]
            history.append(source)
        result.update(anchor=anchor, history=history)
        result['current']['archive_verified'] = True
        result['availability'] = {'status': 'available', 'reason': 'scoped_history' if history else 'no_eligible_history'}
        return result
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        result['gaps'].append('history_read_failed:' + type(error).__name__)
        return unavailable('history_read_failed')
