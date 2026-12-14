"""Read conversation-bound financial facts; absence never means a zero balance."""
from decimal import Decimal, InvalidOperation
import sqlite3
import re

_CURRENCIES={'USD','EUR','GBP','CAD','AUD','CNY','JPY','NZD','CHF','SGD','HKD'}


def _display_money(value,currency=None):
    text=str(value or '').strip()
    codes=re.findall(r'\b[A-Z]{3}\b',text)
    if codes:
        if any(code not in _CURRENCIES for code in codes) or len(set(codes))!=1 or currency and currency!=codes[0]:
            return None,None
        currency=codes[0]
        text=re.sub(r'\b[A-Z]{3}\b','',text).strip()
    # A dollar symbol identifies an amount, not USD versus CAD/AUD/etc.
    text=re.sub(r'^[$€£¥]\s*','',text)
    return _amount(text),currency


def _amount(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def order_financials(db, conversation_id, order_ids):
    unknown = {'status':'unknown','amount':None,'currency':None,'source':None,'order_id':None}
    ids = list(dict.fromkeys(order_ids or []))
    if len(ids) != 1:
        return {**unknown,'reason':'single_order_required'}
    order_id = ids[0]
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'order_item' in tables:
            sync = db.execute('SELECT status,item_count FROM order_item_sync WHERE conversation_id=? AND order_id=?',
                              (conversation_id,order_id)).fetchone()
            if sync and sync['status'] != 'ok':
                return {**unknown,'reason':'snapshot_incomplete'}
            rows = db.execute('SELECT item_paid_amount,currency FROM order_item WHERE conversation_id=? AND order_id=? AND active=1',
                              (conversation_id,order_id)).fetchall()
            if sync and sync['item_count'] != len(rows):
                return {**unknown,'reason':'snapshot_incomplete'}
            if rows:
                if not sync or sync['status'] != 'ok' or sync['item_count'] != len(rows):
                    return {**unknown,'reason':'snapshot_incomplete'}
                amounts = [_amount(r['item_paid_amount']) for r in rows]
                currencies = {r['currency'] for r in rows}
                if None in amounts or len(currencies) != 1 or not next(iter(currencies)):
                    return {**unknown,'reason':'snapshot_financials_missing'}
                # The adapter retains item_price_amount as reported. Its net
                # payment/refundable meaning is not established, so neither
                # summation nor guessed discount arithmetic proves a limit.
                return {**unknown,'reason':'snapshot_payment_semantics_unverified'}
        if 'orders' in tables:
            rows = db.execute('SELECT * FROM orders WHERE conversation_id=? AND order_id=? LIMIT 2',
                              (conversation_id,order_id)).fetchall()
            if len(rows) == 1:
                row = dict(rows[0]); amount,currency = _display_money(row.get('order_amount'),row.get('currency'))
                if amount is not None:
                    return {'status':'found','amount':float(amount),'currency':currency,
                            'source':'orders','order_id':order_id}
        return {**unknown,'reason':'order_amount_missing_or_ambiguous'}
    except sqlite3.Error:
        return {**unknown,'reason':'financial_lookup_failed'}
