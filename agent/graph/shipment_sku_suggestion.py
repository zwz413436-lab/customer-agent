"""Suggest an exact retail pack for the requested replacement units."""

import json
import re
import unicodedata

from .service_flow import current_customer_text


_NUMBERS = ('one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve')
_COUNT = r'(?P<count>[1-9]\d{0,2}|' + '|'.join(_NUMBERS) + r')'
_REQUEST = re.compile(
    r'\b(?:can|could|may|would)\s+(?:i|you)\b[^.!?\n]{0,100}?\b(?:send|ship|get|receive|replace)\s+'
    r'(?:me\s+)?' + _COUNT + r'\s+(?:separate\s+|replacement\s+)?(?:lights?|units?)\b'
    r'[^.!?\n]{0,45}(?:\bin return\b|\bas replacements?\b|\bin exchange\b|\bplease\b)'
    r'|\b(?:please\s+(?:send|ship|replace)\s+(?:me\s+)?|补发\s*)'
    r'(?P<direct>[1-9]\d{0,2}|' + '|'.join(_NUMBERS) + r')\s*(?:replacement\s+)?(?:lights?\b|units?\b|[支盏个]灯)',
    re.I,
)
_SPEC_FIELDS = ('型号', '产品型号', '规格型号', '颜色', '色温', '电压', '功率', '产品规格')


def _signature(row):
    try:
        attributes = json.loads(row['attributes_zh'] or '{}')
        if not isinstance(attributes, dict):
            return None
        raw = attributes.get('包装数量(支/套)')
        pack = int(str(raw))
    except (TypeError, ValueError):
        return None
    name = unicodedata.normalize('NFKC', row['name_zh'] or '').casefold()
    spec, removed = re.subn(r'(?<!\d)' + str(pack) + r'\s*(?:支装?|件装?|只装?|个装?)', '', name)
    if not removed or pack < 1 or not spec.strip():
        return None
    spec = re.sub(r'[\s-]+', '', spec)
    fields = tuple(str(attributes.get(field) or '').strip().casefold() for field in _SPEC_FIELDS)
    return pack, (spec, fields)


def add_shipment_sku_suggestion(state, db):
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    item_id = item.get('item_id', item.get('id'))
    followup = state.get('service_followup') or {}
    if (state.get('error') or state.get('deferred') or context.get('status') != 'found'
            or not item.get('sku') or not item.get('order_id') or item_id is None
            or followup.get('pending_replacement_plan')):
        return state
    text = current_customer_text(state.get('body_text') or '')
    counts = set()
    for match in _REQUEST.finditer(text):
        raw = (match['count'] or match['direct']).lower()
        counts.add(int(raw) if raw.isdecimal() else _NUMBERS.index(raw) + 1)
    if len(counts) != 1:
        return state
    units = counts.pop()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='product'").fetchone():
        return state
    products = db.execute('SELECT sku,name_zh,seller_sku,attributes_zh FROM product WHERE active=1')
    originals, matching_size = [], []
    for row in products:
        signature = _signature(row)
        if not signature:
            continue
        pack, spec = signature
        if row['sku'] == item['sku']:
            originals.append(spec)
        if pack == units and (row['seller_sku'] or '').strip():
            matching_size.append((row['sku'], spec))
    original = originals[0] if len(originals) == 1 else None
    matches = [sku for sku, spec in matching_size if original is not None and spec == original]
    sku = matches[0] if len(matches) == 1 else ''
    plan = {
        'status': 'matched' if sku else 'needs_confirmation',
        'order_id': item['order_id'], 'order_item_id': item_id, 'original_sku': item['sku'],
        'requested_units': units, 'sku': sku, 'package_quantity': 1 if sku else None,
    }
    return {**state, 'service_followup': {**followup, 'shipment_sku_suggestion': plan}}
