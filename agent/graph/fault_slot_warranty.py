"""Resolve standard warranty expiry from a verified order and dated product policy."""

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from .product_catalog import calculate_warranty
from .service_flow import current_customer_text


_SHANGHAI = timezone(timedelta(hours=8))
_ORDER_SOURCES = {'lingxing_amazon', 'lingxing_mcf', 'lingxing_multi_platform'}
_PRODUCT_FAMILY = re.compile(
    r'(?P<transformer>\b(?:transformers?|power suppl(?:y|ies))\b|变压器)'
    r'|(?P<sensor>\b(?:photo[ -]?cells?|light[ -]sensors?)\b|光感器|光控器)'
    r'|(?P<remote>\bremote(?: controls?)?\b|遥控器)'
    r'|(?P<connector>\bconnectors?\b|连接器|接线器)'
    r'|(?P<bulb>\bbulbs?\b|灯泡)'
    r'|(?P<light>\b(?:lights?|fixtures?|lamps?|spotlights?)\b|灯具?|射灯)', re.I,
)
_BUNDLE = re.compile(r'\b(?:kits?|bundles?)\b|套装', re.I)
_TRANSFORMER_MODEL = re.compile(r'\bLVT-[A-Z0-9]+(?:-[A-Z0-9]+)*\b', re.I)
_DASHES = str.maketrans({dash: '-' for dash in '‐‑‒–—−'})


def _inbound_time(slots):
    try:
        timestamp = datetime.fromisoformat(slots.get('inbound_email_time') or '')
    except (ValueError, TypeError):
        return None
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=_SHANGHAI)
    return timestamp.astimezone(_SHANGHAI)


def _case_item(state, slots):
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    order_id = item.get('order_id')
    if (context.get('status') != 'found' or not order_id or not item.get('sku')
            or not item.get('item_id') or item.get('source') not in _ORDER_SOURCES):
        return None

    known_orders = set(state.get('order_ids') or [])
    if known_orders and known_orders != {order_id}:
        return None
    obj = slots.get('object') or {}
    order_fact = obj.get('order') or {}
    if order_fact:
        if (order_fact.get('state') != 'verified' or order_fact.get('value') != order_id
                or order_fact.get('verification_basis') == 'purchase_receipt'):
            return None
    elif not (known_orders == {order_id} and slots.get('issue_key') == state.get('message_id')):
        return None

    item_fact = obj.get('item') or {}
    if item_fact and (item_fact.get('state') != 'verified' or item_fact.get('value') != {
            'item_id': str(item['item_id']), 'sku': item['sku']}):
        return None
    return item


def _product_families(*values):
    return {match.lastgroup for value in values if isinstance(value, str) for match in _PRODUCT_FAMILY.finditer(value)}


def _product_attributes(product, field):
    try:
        attributes = json.loads(product.get(field) or '{}')
    except (TypeError, ValueError):
        return {}
    return attributes if isinstance(attributes, dict) else {}


def _transformer_identity_conflicts(text, item, product):
    from agent.rag.candidate_evaluation import power_values
    from agent.rag.product_identity import reported_power

    owned = '\n'.join(clause for clause in re.split(r'[!?\n]|\.(?!\d)', text) if not re.search(
        r'\b(?:another|different|borrowed|known[ -]good)\b|另一台', clause, re.I))
    reported_models = set(_TRANSFORMER_MODEL.findall(owned.translate(_DASHES).upper()))
    models = {item['sku']}
    if isinstance(product.get('model'), str):
        models.add(product['model'])
    for field in ('attributes_en', 'attributes_zh'):
        for key, value in _product_attributes(product, field).items():
            if key.strip().casefold() in {'model', 'model number', 'product model', '型号', '产品型号'} and isinstance(value, str):
                models.add(value)
    if len(reported_models) == 1 and reported_models.isdisjoint(model.translate(_DASHES).strip().upper() for model in models):
        return True

    owned = re.sub(r'(?<=\d)[ -]+watts?\b', 'W', owned, flags=re.I)
    claimed_watts = {float(value) for value in re.findall(
        r'(?:\b(?:rated power|power rating|wattage)\b|额定功率)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(?:W\b|瓦)', owned, re.I)}
    if (watts := reported_power(owned)) is not None:
        claimed_watts.add(watts)
    ordered_watts = set(power_values(' '.join([*models, product.get('name_en') or ''])))
    power_spec = (product.get('specs') or {}).get('power_w')
    if type(power_spec) in (int, float):
        ordered_watts.add(power_spec)
    return len(claimed_watts) == len(ordered_watts) == 1 and claimed_watts != ordered_watts


def _matches_affected_product(state, slots, item, product):
    affected = ((slots.get('object') or {}).get('product') or {}).get('value')
    symptom = (slots.get('symptom') or {}).get('value')
    body = current_customer_text(state.get('body_text') or '')
    # A mention of another component makes the target uncertain when the first product name was generic.
    reported = _product_families(affected, symptom, body)
    if len(reported) != 1:
        return False

    snapshot = item.get('product') or {}
    names = (product.get('name_en'), product.get('name_zh'))
    categories = (product.get('category_en'), product.get('category_zh'))
    if (product.get('is_bundle') or product.get('components') or snapshot.get('is_bundle')
            or snapshot.get('components') or re.match(r'^(?:KIT|KTW?-|K-)', item['sku'], re.I)
            or any(_BUNDLE.search(value) for value in (*categories, *names, item.get('name')) if isinstance(value, str))):
        return False
    purchased = _product_families(*categories) or _product_families(*names) or _product_families(item.get('name'))
    return purchased == reported and not (
        reported == {'transformer'} and _transformer_identity_conflicts(body, item, product))


def _catalog_as_of(db, sku, timestamp):
    if timestamp is None:
        return None
    try:
        rows = db.execute('''SELECT source_version, payload, julianday(imported_at) FROM product_revision
            WHERE sku=? AND julianday(imported_at)<=julianday(?)
            ORDER BY julianday(imported_at) DESC LIMIT 2''', (sku, timestamp.isoformat())).fetchall()
        if not rows or (len(rows) == 2 and rows[0][2] == rows[1][2]):
            return None
        version, payload, _ = rows[0]
        # Re-importing a past version updates product but does not duplicate its product_revision row.
        current = db.execute('''SELECT source_version, active FROM product
            WHERE sku=? AND julianday(imported_at)<=julianday(?)''', (sku, timestamp.isoformat())).fetchone()
        if current and (current[0] != version or current[1] != 1):
            return None
        product = json.loads(payload)
    except (sqlite3.Error, ValueError, TypeError):
        return None
    if (not isinstance(product, dict) or product.get('sku') != sku
            or product.get('source_version') != version or product.get('active') in (False, 0)):
        return None
    return product


def _marketplace_listing(product):
    from agent.rag.purchase_catalog import _valid_link

    attributes = _product_attributes(product, 'attributes_en')
    status = attributes.get('Status')
    listing = attributes.get('Amazon Link')
    asin = product.get('asin')
    if (isinstance(status, str) and ''.join(status.split()).casefold() in {'onsale', 'forsale', 'available', 'active'}
            and isinstance(listing, str) and isinstance(asin, str)
            and _valid_link({'link': listing, 'asin': asin})):
        return listing
    return ''


def dated_order_warranty(state, item, db):
    """Return standard coverage for the exact order item at the incoming message date."""
    from .business_policy import known_orders
    from .return_intake import _mail_time

    cid, mid = state.get('conversation_id'), state.get('message_id')
    if (not cid or not mid or item.get('source') not in _ORDER_SOURCES
            or set(known_orders(state)) != {item['order_id']}):
        return None
    try:
        inbound = db.execute("""SELECT email_time FROM emails WHERE conversation_id=? AND message_id=?
                               AND direction='收'""", (cid, mid)).fetchone()
    except sqlite3.Error:
        return None
    timestamp = _mail_time(inbound[0]) if inbound else None
    product = _catalog_as_of(db, item['sku'], timestamp)
    if not product or not product.get('warranty_kind'):
        return None
    return calculate_warranty(item, product, today=timestamp.astimezone(_SHANGHAI).date())


def expired_replacement_reply(state, slots, *, today=None, db=None):
    """Render the standard warranty decision and an optional dated catalog listing."""
    if (slots.get('goal') or {}).get('value') != 'replace':
        return None
    item = _case_item(state, slots)
    timestamp = _inbound_time(slots)
    as_of = today or (timestamp.date() if timestamp else None)
    if not item or not as_of:
        return None

    # A historical replay may have selected an item using the current catalog.
    product = _catalog_as_of(db, item['sku'], timestamp) if db is not None else item.get('product')
    if not product or not product.get('source_version') or not product.get('warranty_kind'):
        return None
    if not _matches_affected_product(state, slots, item, product):
        return None
    warranty = calculate_warranty(item, product, today=as_of)
    if warranty['status'] != 'out_of_warranty':
        return None

    text = ('I’m sorry the product stopped working. I verified your purchase and found that its '
            'standard warranty has expired. We cannot provide a free replacement under that warranty.')
    link = _marketplace_listing(product) if db is not None and item['source'] == 'lingxing_amazon' else ''
    if link:
        text += f' If you’d like to buy the same item again, here is its Amazon listing: {link}'
    else:
        text += ' We can check the options for purchasing a replacement if you’d like.'
    return {'text': text, 'warranty': warranty}
