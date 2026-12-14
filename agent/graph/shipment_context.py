"""Bind a customer-visible shipping answer to the order and source that produced it."""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

from .mail_classification_input import scoped_current_text
from .mail_reply_input import input_error, manual_review, reply_sources
from .reply_order_evidence import verified_order_rows
from .run_budget import BudgetExceeded, check_budget, remaining_seconds

# Receipts are issued and consumed inside one agent run. A worker restart requires a new lookup.
_KEY = secrets.token_bytes(32)
_MAX_AGE = 600
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,100}')
_ORDER_TAG = re.compile(r'(?:[A-Z]+[-_]?\d[\w-]*|[A-Z]+-[\w-]+|\d{8,}(?:-\d+)*)', re.I)
_QUESTION = re.compile(
    r"(?:(?:hello|hi|dear support)(?: support(?: team)?)?[,!. ]+)?"
    r"(?:(?:can|could|would) you (?:please )?(?:(?:let me know|tell me|check) )?|please )?"
    r"(?:(?:do you have (?:an? )?|what(?: is|'s) (?:the )?|the )?(?:current )?"
    r"(?:(?:update on the )?(?:shipping |delivery )?status|tracking number|update) (?:of|for|on) "
    r"|where(?: is|'s) |track |has |is |when (?:(?:will|did) )?)"
    r"(?:(?:my|our|the) )?(?P<object>original (?:order|purchase)|replacement|reshipment|exchange|order|#?[\w-]+)"
    r"(?: (?:order|shipment|package))?(?: #?(?P<order_id>" + _ORDER_TAG.pattern + r"))?"
    r"(?: (?:you (?:approved|sent)|I ordered)(?: (?:last|this) (?:week|month)| yesterday))?"
    r"(?: (?:will arrive|arrive|shipped|arrived|on (?:its|the) way))?"
    r"(?: for me)?(?: please)?[?.! ]*(?:(?:thank you|thanks)(?: very much)?[.! ]*)?",
    re.I)
_GENERAL_SUBJECT = re.compile(
    r'(?:(?:lamp|product|support|shipping|delivery|order) )?'
    r'(?:question|inquiry|enquiry|help)|(?:my )?order(?: status| tracking)?|'
    r'(?:(?:status of|tracking for) (?:my |the )?)?original (?:order|purchase)',
    re.I)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _seal(receipt):
    return hmac.new(_KEY, _hash(receipt).encode(), hashlib.sha256).hexdigest()


def _fresh(stamp):
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace('Z', '+00:00'))).total_seconds()
    except (AttributeError, ValueError, TypeError):
        return False
    return 0 <= age <= _MAX_AGE


def _binding(state):
    return _hash([state.get(k) for k in ('conversation_id','message_id','subject','body_text','order_ids','mail_context','intent')])


def _target(state):
    """Only a positive object of a shipping question may select a source."""
    orders = state.get('order_ids') or []
    if len(orders) != 1 or not isinstance(orders[0], str) or not orders[0].strip():
        return None, None
    text = ' '.join(scoped_current_text(state.get('body_text')).split())
    match = _QUESTION.fullmatch(text)
    if not match:
        return None, None
    original = orders[0].casefold()
    reference = match['object'].lstrip('#').casefold()
    identifier = (match['order_id'] or '').casefold()
    if reference in ('original order', 'original purchase', original):
        return ('original', None) if identifier in ('', original) else (None, None)
    if reference in ('replacement', 'exchange', 'reshipment'):
        return ('reshipment', identifier or None) if identifier != original else (None, None)
    if reference == 'order':
        if not identifier:
            subject = re.sub(r'^(?:re:\s*)+', '', (state.get('subject') or '').strip(), flags=re.I)
            if subject and not _GENERAL_SUBJECT.fullmatch(subject.rstrip('?.! ')):
                return None, None
            return 'original', 'first_order_query'
        return ('original', None) if identifier == original else ('reshipment', identifier)
    if _ORDER_TAG.fullmatch(reference) and not identifier:
        return 'reshipment', reference
    return None, None


def review_unbound_shipment(state):
    """A known case shipment should not start a fresh customer order-number intake."""
    context = state.get('mail_context') or {}
    if context.get('mode') != 'enforce' or not context.get('anchor') or state.get('order_ids'):
        return state
    match = _QUESTION.fullmatch(' '.join(scoped_current_text(state.get('body_text')).split()))
    if not match:
        return state
    reference = match['object'].casefold().lstrip('#')
    if reference == 'it':
        subject = re.sub(r'^(?:re:\s*)+', '', (state.get('subject') or '').strip(), flags=re.I)
        if not re.fullmatch(r'(?:tracking|shipping status|delivery status)(?: (?:for|of))? '
                            r'(?:(?:my|our|the) )?(?:replacement|reshipment|shipment|package|order)[?.! ]*',
                            subject, re.I):
            return state
    if (reference not in ('original order', 'original purchase', 'order', 'replacement',
                          'reshipment', 'exchange', 'shipment', 'package', 'it')
            and not _ORDER_TAG.fullmatch(reference)):
        return state
    from app.db import get_db
    db = get_db()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reshipments'").fetchone():
        return state
    linked = db.execute("""SELECT 1 FROM reshipments WHERE conversation_id=? AND status='created'
                            AND length(trim(original_order_id))>0 LIMIT 1""", (state['conversation_id'],)).fetchone()
    if not linked:
        return state
    return manual_review({**state, 'intent':'B'}, 'shipment_original_selection_required')


def _selected(rows, cid, original, identifier):
    if not isinstance(rows, list) or any(not isinstance(row, dict) or
            row.get('conversation_id') != cid or row.get('original_order_id') != original for row in rows):
        return None
    if identifier:
        rows = [row for row in rows if str(row.get('reshipment_order_id', row.get('order_id'))).casefold() == identifier]
    return _identity(rows[0]) if len(rows) == 1 else None


def _identity(row):
    replacement = row.get('reshipment_order_id', row.get('order_id'))
    if row.get('order_id', replacement) != replacement:
        return None
    fields = {key: row.get(key) for key in ('conversation_id','original_order_id','request_key','shop_id','status')}
    fields['reshipment_order_id'] = replacement
    if (fields['status'] != 'created' or not all(isinstance(fields[k], str) and fields[k].strip()
            for k in ('conversation_id','original_order_id','request_key','reshipment_order_id'))
            or replacement == fields['original_order_id'] or not str(fields['shop_id']).isdigit()
            or int(fields['shop_id']) <= 0):
        return None
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', fields['request_key']):
        return None
    fields['shop_id'] = str(fields['shop_id'])
    return fields


def _snapshot(raw, identity):
    if (not isinstance(raw, dict) or raw.get('query_status') != 'available'
            or raw.get('order_id') != identity['reshipment_order_id']
            or str(raw.get('shop_id')) != identity['shop_id'] or not _fresh(raw.get('checked_at'))
            or not isinstance(raw.get('packages'), list)):
        raise ValueError('invalid_snapshot')
    packages = []
    for row in raw['packages']:
        if not isinstance(row, dict):
            raise ValueError('invalid_package')
        package = {}
        for key in ('shipment_id','package_number','status','shipment_status','tracking_number','shipped_at'):
            if row.get(key) is None:
                continue
            value = str(row[key])
            if key == 'shipped_at':
                parsed = datetime.fromisoformat(value.replace('Z','+00:00'))
                if parsed.tzinfo is None or parsed > datetime.now(timezone.utc):
                    raise ValueError('invalid_ship_time')
            elif not _IDENTIFIER.fullmatch(value):
                raise ValueError('invalid_package_field')
            package[key] = value
        packages.append(package)
    status = raw.get('order_status')
    if status is not None and not re.fullmatch(r'[A-Za-z0-9 _-]{1,60}',str(status)):
        raise ValueError('invalid_order_status')
    return {'packages': packages, 'order_status':status}


def _render(target, data):
    if target == 'original':
        lines = []
        for number, row in enumerate(data, 1):
            status = str(row.get('order_status') or row.get('_order_status') or '').lower()
            detail = {'shipped':'has shipped','dispatched':'has shipped','delivered':'has been delivered',
                      'processing':'is processing'}.get(status)
            if detail:
                label = 'Your original order' if len(data) == 1 else f'Original order shipment {number}'
                lines.append(f'{label} {detail}.')
            code = row.get('tracking_number') or row.get('tracking_no')
            if code and _IDENTIFIER.fullmatch(str(code)):
                label = 'your original order' if len(data) == 1 else f'original order shipment {number}'
                lines.append(f'The tracking number for {label} is {code}.')
        if not lines:
            raise ValueError('no_original_status')
    else:
        lines = ['Your replacement order has been created.']
        for n, package in enumerate(data['packages'], 1):
            status = (package.get('status') or '').upper()
            description = {'IN_TRANSIT':'in transit','INTRANSIT':'in transit','DELIVERED':'delivered',
                           'PENDING':'pending'}.get(status)
            if not description:
                shipment = (package.get('shipment_status') or '').upper()
                description = {'PENDING':'pending', 'PROCESSING':'processing', 'SHIPPED':'shipped'}.get(
                    shipment, 'shipping status unconfirmed')
            line = f'Package {n}: {description}.'
            if package.get('tracking_number'):
                line += f" Tracking number: {package['tracking_number']}."
            lines.append(line)
    return 'Dear Customer,\n\n' + '\n'.join(lines) + '\n\nBest regards,\nLinda\nSUNVIE Support Team'


def _order_selection(db, state):
    """Cross-check the selected original against durable mail and reshipment identities."""
    mail = db.execute('SELECT * FROM emails WHERE conversation_id=? AND message_id=?',
                      (state['conversation_id'], state['message_id'])).fetchone()
    if not mail:
        raise ValueError('missing_current_mail')
    durable = str(dict(mail).get('order_ids') or '').strip()
    original = state['order_ids'][0]
    if durable and set(re.split(r'[,，\s]+', durable)) != {original}:
        raise ValueError('mail_order_selection_changed')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(reshipments)')}
    if columns:
        if ('reshipment_order_id' in columns) == ('order_id' in columns):
            raise ValueError('ambiguous_ledger_schema')
        column = 'reshipment_order_id' if 'reshipment_order_id' in columns else 'order_id'
        if db.execute(f'SELECT 1 FROM reshipments WHERE {column}=? LIMIT 1', (original,)).fetchone():
            raise ValueError('reshipment_used_as_original')
    return _hash(durable)


def _uncontested_original(state, db):
    context = state.get('mail_context') or {}
    if not context.get('anchor') or context.get('history'):
        return False
    params = (state['conversation_id'], state['order_ids'][0])
    return (not db.execute('SELECT 1 FROM reshipments WHERE conversation_id=? AND original_order_id=? LIMIT 1',
                           params).fetchone()
            and not db.execute("""SELECT 1 FROM returns WHERE conversation_id=? AND order_id=?
                                 AND action_type IN ('replace','resend','resend_plus_discount') LIMIT 1""",
                               params).fetchone())


def _local_record(db, cid, original, identifier):
    rows = [dict(row) for row in db.execute(
        'SELECT * FROM reshipments WHERE conversation_id=? AND original_order_id=?',
        (cid, original))]
    identity = _selected(rows, cid, original, identifier)
    if identity is None:
        return None, None
    row = next(row for row in rows if row['request_key'] == identity['request_key'])
    if not row.get('payload_hash'):
        return None, None
    version = _hash({k:row.get(k) for k in ('payload_hash','upstream_request_id','upstream_code','upstream_error_details')})
    return identity, version


def _original_source(client, settings, original):
    response = client.get(settings.lingxing_proxy_url.rstrip('/') + '/' + quote(original,safe=''),
                          timeout=remaining_seconds(10))
    response.raise_for_status()
    raw = response.json()
    rows = verified_order_rows(original, raw)
    if not rows:
        raise ValueError('original_order_unverified')
    # The proxy has validated each source row. Keep only shipping evidence.
    for row, source in zip(rows,raw['data']):
        if source.get('_source') == 'mcf' and source.get('seller_fulfillment_order_id') not in (None,'',original):
            raise ValueError('original_order_unverified')
        if source.get('sid') is not None:
            row['shop_id'] = str(source['sid'])
    return rows


def query(state, settings, db=None):
    state = {**state, 'shipment_evidence': None, 'order_info': None, 'reply_draft': ''}
    view = reply_sources(state)
    if not view or (reason := input_error(view)) or not view.get('anchor'):
        return manual_review(state, (reason if view else None) or 'unverified_mail_anchor')
    target, identifier = _target(state)
    cid = state.get('conversation_id')
    if (not target or not isinstance(cid, str) or not cid.strip() or cid in ('.','..')
            or state['order_ids'][0] in ('.','..') or not state.get('message_id')):
        return manual_review(state, 'replacement_fulfillment_unverified')
    original = state['order_ids'][0]
    receipt = dict(target=target, original_order_id=original, conversation_id=cid,
                   message_id=state['message_id'], input_sha256=_binding(state))
    try:
        if db is None:
            from app.db import get_db
            db = get_db()
        receipt['order_selection_sha256'] = _order_selection(db, state)
        if identifier == 'first_order_query' and not _uncontested_original(state, db):
            return manual_review(state, 'replacement_fulfillment_unverified')
        with httpx.Client(timeout=10) as client:
            if target == 'original':
                data = _original_source(client,settings,original)
                receipt.update(source='lingxing_order', checked_at=datetime.now(timezone.utc).isoformat())
                state['order_info'] = {'code':0, 'data':data}
            else:
                base = settings.order_item_sync_base_url.rstrip('/') + '/' + quote(cid,safe='') + '/reshipments'
                response = client.get(base, params={'original_order_id':original,'include_pending':'1'}, timeout=remaining_seconds(10))
                response.raise_for_status()
                rows = response.json()['records']
                identity = _selected(rows, cid, original, identifier)
                if not identity:
                    raise ValueError('invalid_identity')
                local, version = _local_record(db, cid, original, identifier)
                if local != identity or any(row.get('simulated') for row in rows):
                    raise ValueError('invalid_ledger')
                receipt['ledger_sha256'] = version
                response = client.get(base + '/' + quote(identity['request_key'],safe='') + '/logistics',
                                      timeout=remaining_seconds(10))
                response.raise_for_status()
                snapshot = response.json()
                data = _snapshot(snapshot, identity)
                receipt.update(**identity, source='reshipment_logistics', checked_at=snapshot['checked_at'])
        check_budget()
        draft = _render(target, data)
    except (BudgetExceeded, httpx.TimeoutException):
        return manual_review(state, 'shipment_lookup_timeout')
    except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, httpx.HTTPError):
        return manual_review(state, 'replacement_fulfillment_unverified' if target == 'reshipment' else 'order_lookup_unverified')
    receipt.update(evidence_sha256=_hash(data), draft_sha256=_hash(draft))
    return {**state, 'reply_draft':draft,'shipment_evidence':{**receipt,'signature':_seal(receipt)},
            'suggested_actions_zh':[]}


def matches_draft(state):
    receipt = state.get('shipment_evidence')
    if not isinstance(receipt, dict):
        return False
    fields = dict(receipt)
    signature = fields.pop('signature', None)
    try:
        return (isinstance(signature, str) and hmac.compare_digest(signature, _seal(fields))
                and fields['input_sha256'] == _binding(state) and fields['target'] == _target(state)[0]
                and _fresh(fields['checked_at']) and fields['draft_sha256'] == _hash(state.get('reply_draft')))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def original_still_current(state):
    """Recheck the original proxy before acquiring the SQLite writer lock."""
    fields = state.get('shipment_evidence') or {}
    if not matches_draft(state):
        return False
    if fields['target'] != 'original':
        return True
    from app.config import get_settings
    try:
        with httpx.Client(timeout=10) as client:
            data = _original_source(client, get_settings(), fields['original_order_id'])
        check_budget()
        return _hash(data) == fields['evidence_sha256']
    except (BudgetExceeded, ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError):
        return False


def valid_at_save(state, db):
    if not matches_draft(state) or state.get('return_plan') or state.get('refund_plan'):
        return False
    fields = state['shipment_evidence']
    from .mail_context import read_scoped_history
    anchor = (state.get('mail_context') or {}).get('anchor')
    live = read_scoped_history(db, state)
    if not anchor or live.get('anchor') != anchor:
        return False
    try:
        if _order_selection(db, state) != fields['order_selection_sha256']:
            return False
    except (sqlite3.Error, ValueError, KeyError):
        return False
    if fields['target'] == 'original':
        if _target(state)[1] == 'first_order_query':
            try:
                if live.get('history') or not _uncontested_original(state, db):
                    return False
            except sqlite3.Error:
                return False
        info = state.get('order_info')
        return (isinstance(info,dict) and info.get('code') == 0 and set(info) == {'code','data'}
                and fields['evidence_sha256'] == _hash(info['data']))
    try:
        identity, version = _local_record(db, fields['conversation_id'], fields['original_order_id'], _target(state)[1])
        if not identity or version != fields['ledger_sha256'] or any(fields.get(k) != v for k,v in identity.items()):
            return False
        record = db.execute('SELECT payload,checked_at,query_status FROM mcf_logistics_snapshot WHERE order_id=? AND shop_id=?',
                            (fields['reshipment_order_id'], fields['shop_id'])).fetchone()
        if not record:
            return False
        raw = json.loads(record['payload'])
        if (raw.get('checked_at') != record['checked_at'] or raw.get('query_status') != record['query_status']
                or record['checked_at'] != fields['checked_at']):
            return False
        data = _snapshot(raw, identity)
    except (sqlite3.Error, TypeError, ValueError, AttributeError, KeyError):
        return False
    return fields['evidence_sha256'] == _hash(data)


def pending_reply_action(stored, current, draft):
    """Compare an existing suggestion with the independently verified current answer."""
    if not isinstance(stored, dict) or not isinstance(current, dict):
        return 'hold'
    previous = dict(stored)
    signature = previous.pop('signature', None)
    try:
        skip = {'checked_at','signature'}
        if (current['draft_sha256'] != _hash(draft)
                or {k:v for k,v in stored.items() if k not in skip}
                != {k:v for k,v in current.items() if k not in skip}):
            return 'hold'
        if isinstance(signature,str) and hmac.compare_digest(signature,_seal(previous)):
            return 'reuse'
        return 'replace'
    except (KeyError,TypeError,ValueError):
        return 'hold'
