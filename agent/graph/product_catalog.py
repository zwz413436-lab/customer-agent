"""Exact local-SKU product lookup and purchase-based calendar warranty dates."""

import calendar
import json
import re
from datetime import date, datetime, timedelta, timezone


_SKU_ALIASES = {'LVT-MH-300W': ('LVT-MT300',), 'LFAWB-03-08C': ('LFAWB0308C',)}
_SKU_DASHES = str.maketrans({dash: '-' for dash in '‐‑‒–—−'})
# Reviewed component relationships for exact kit SKUs.
_REVIEWED_KIT_COMPONENTS = {
    'KTW-W8SA': {
        'sku': 'LVT-MH-60W', 'model': 'LVT-MH-60W', 'component_type': 'transformer',
        'relationship': 'contains', 'verified': True,
        'source': 'KTW-W8SA package manual / MH-60W Manual.pdf',
    },
    'KTW-W8YA': {
        'sku': 'LVT-MH-60W', 'model': 'LVT-MH-60W', 'component_type': 'transformer',
        'relationship': 'contains', 'verified': True,
        'source': 'Product archive and user-confirmed KTW-W8YA component mapping, 2026-11-28',
    },
}


def mentions_product_identity(text, identity):
    """Match a full identifier, including when it adjoins CJK prose."""
    if not identity:
        return False
    normalized = re.sub(r'[ \t]*-[ \t]*', '-', text.translate(_SKU_DASHES))
    flags = re.IGNORECASE | (re.ASCII if identity.isascii() else 0)
    variants = (identity, *_SKU_ALIASES.get(identity.upper(), ()))
    pattern = '|'.join(re.escape(value) for value in variants)
    return bool(re.search(r'(?<![\w-])(?:' + pattern + r')(?![\w-])', normalized, flags))


def explicit_catalog_product(db, text):
    """Exact customer-text identities, never a name/fuzzy compatibility guess."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='product'").fetchone():
        return {'status':'not_provided'}
    matches = {}
    columns={r[1] for r in db.execute('PRAGMA table_info(product)')}
    extra=''.join(','+k for k in ('attributes_en','attributes_zh') if k in columns)
    for row in db.execute('SELECT sku,asin,seller_sku,name_en,name_zh,source_version'+extra+' FROM product WHERE active=1'):
        row = dict(row)
        models=[]
        for field in ('attributes_en','attributes_zh'):
            try:attributes=json.loads(row.get(field) or '{}')
            except (ValueError,TypeError):continue
            if isinstance(attributes,dict):
                models.extend(v for k,v in attributes.items() if isinstance(v,str) and k.strip().casefold() in
                    ('model','model number','product model','型号','产品型号','规格型号'))
        for identity in (row.get('sku'), row.get('asin'), row.get('seller_sku'),*models):
            if mentions_product_identity(text, identity):
                matches[row['sku']] = {'status':'found', 'sku':row['sku'],
                    'name':row['name_en'] or row['name_zh'], 'claimed_identity':identity,
                    'source_version':row['source_version'],'identity_source':'catalog_exact'}
                if models:matches[row['sku']]['model']=models[0]
    if len(matches)>1:
        return {'status':'ambiguous'}
    return next(iter(matches.values())) if matches else {'status':'not_provided'}


def lookup_product(db, sku):
    if not sku or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='product'").fetchone():
        return None
    row = db.execute('''SELECT sku,name_zh,name_en,warranty_kind,warranty_months,
                        source_version,review_reasons,attributes_en,attributes_zh FROM product WHERE sku=? AND active=1''', (sku,)).fetchone()
    if not row:
        return None
    product = dict(row)
    for field in ('attributes_en', 'attributes_zh'):
        try:
            attributes = json.loads(product.pop(field) or '{}')
        except (TypeError, ValueError):
            continue
        if not isinstance(attributes, dict):
            continue
        for key, value in attributes.items():
            if key.strip().casefold() in ('model', 'model number', 'product model', '型号', '产品型号', '规格型号'):
                if isinstance(value, str) and value.strip():
                    product.setdefault('model', value.strip())
            if key.strip().casefold() in ('verified_components','verified components','已核实组件') and isinstance(value,list):
                product['components']=[v for v in value if isinstance(v,dict) and v.get('verified') is True]
                product['is_bundle']=True
            if key.strip().casefold() in ('power_w','voltage_v','voltage_type','zones'):
                product.setdefault('specs',{})[key.strip().casefold()]=value
    reviewed_component = _REVIEWED_KIT_COMPONENTS.get(product['sku'])
    if reviewed_component and 'components' not in product:
        product.update(components=[dict(reviewed_component)], is_bundle=True)
    return product


def add_calendar_months(start, months):
    total = start.year * 12 + start.month - 1 + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def calculate_warranty(item, product, today=None):
    result = {'status': 'unknown', 'reason': 'product_not_found', 'expires_on': None,
              'sku': item.get('sku') or '', 'basis': 'purchase_at', 'source_version': None}
    if not product or product.get('sku') != result['sku']:
        return result
    result['source_version'] = product['source_version']
    result['warranty_kind'] = product['warranty_kind']
    months = product.get('warranty_months')
    if product['warranty_kind'] != 'fixed_months' or not isinstance(months, int) or months <= 0:
        return {**result, 'reason': 'warranty_' + product['warranty_kind']}
    if not item.get('purchase_at'):
        return {**result, 'reason': 'purchase_at_missing', 'warranty_months': months}
    try:
        text = str(item['purchase_at']).strip()[:10].replace('/', '-')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            raise ValueError('invalid purchase date')
        start = date.fromisoformat(text)
        end = add_calendar_months(start, months)
    except (ValueError, TypeError, OverflowError):
        return {**result, 'reason': 'invalid_purchase_at_or_duration'}
    current = today or datetime.now(timezone(timedelta(hours=8))).date()
    result.update(expires_on=end.isoformat(), purchased_on=start.isoformat(), warranty_months=months)
    if start > current:
        return {**result, 'reason': 'future_purchase_at'}
    # The exact expiration-day inclusion has not been specified by policy.
    if current == end:
        return {**result, 'reason': 'expiry_day_requires_policy'}
    return {**result, 'status': 'in_warranty' if current < end else 'out_of_warranty',
            'reason': 'calendar_months_from_purchase'}
