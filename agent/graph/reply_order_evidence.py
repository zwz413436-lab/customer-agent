"""Consume the successful order shapes emitted by server/lingxing-api.js."""
import re

_REPLACEMENT = re.compile(r'\b(?:replace(?:ment)?|reship(?:ped|ment)?|substitute|exchange)\b|'
                          r'\b(?:new|another) (?:unit|fixture|shipment|package)\b|补发', re.I)
_ORIGINAL_QUERY = re.compile(
    r"(?:where is|(?:what(?: is|'s) (?:the )?(?:status|tracking number|delivery status) (?:of|for))|"
    r"(?:can (?:you|I) (?:check|track))|(?:please (?:check|track))|(?:has)) "
    r"(?:my|the) original (?:order|purchase)(?: (?:shipped|arrived))?[?.! ]*", re.I)
_SIGNATURE = 'Best regards,\nLinda\nSUNVIE Support Team'


def normalize(value):
    value = str(value or '').strip()
    return value.lstrip('#').upper() if re.fullmatch(r'#?SV\d+', value, re.I) else value


def _matches(requested, row):
    source = row.get('_source')
    echo = normalize(row.get('_requested_order_id'))
    if echo and echo != requested:
        return False
    if source in ('mcf', 'multi_platform'):
        if echo != requested or not row.get('sid') or not isinstance(row.get('item_list'), list) or not row['item_list']:
            return False
        if source == 'mcf':
            # This adapter verifies seller_fulfillment_order_id AND sid before normalization.
            # _amazon_order_id is a separate Amazon identifier, not the seller fulfillment ID.
            return bool(row.get('_amazon_order_id') or normalize(row.get('seller_fulfillment_order_id')) == requested)
        platform = normalize(row.get('_platform_order_id'))
        if re.fullmatch(r'SV\d+', requested):
            other = normalize(row.get('order_id'))
            return platform == requested and not (re.fullmatch(r'SV\d+', other) and other != requested)
        # Walmart searches by referenceNo or platformOrderNo and normalizes
        # the exact query and the platform's distinct number together.
        return bool(re.fullmatch(r'\d{15}', requested) and platform)
    return source in (None, '', 'amazon') and normalize(row.get('amazon_order_id')) == requested


def verified_order_rows(order_id, payload):
    if not order_id or not isinstance(payload, dict) or payload.get('code') not in (0, '0', 200, '200'):
        return []
    rows = payload.get('data')
    if not isinstance(rows, list) or not rows:
        return []
    requested = normalize(order_id)
    result = []
    for row in rows:
        if not isinstance(row, dict) or not _matches(requested, row):
            return []
        record = {key: row[key] for key in ('amazon_order_id', '_platform_order_id', '_requested_order_id',
                  '_source', 'order_status', '_order_status', 'tracking_number', 'tracking_no',
                  'carrier', 'estimated_arrival_date') if isinstance(row.get(key), (str, int)) and row[key]}
        result.append(record)
    return result


def replacement_case(state):
    from .mail_classification_input import scoped_current_text

    context = state.get('mail_context') or {}
    messages = [scoped_current_text(state.get('body_text')), state.get('subject') or '']
    messages.extend(row.get('text') or '' for row in context.get('history', []) if row.get('scope') == 'active')
    service = state.get('service_classification') or {}
    goal = ((state.get('case_progress') or {}).get('facts') or {}).get('customer_goal') or {}
    return (any(_REPLACEMENT.search(msg) for msg in messages) or state.get('sub_intent') == 'replace'
            or goal.get('value') == 'replace' or service.get('requested_action') in ('replace', 'replacement'))


def explicitly_asks_original(state):
    from .mail_classification_input import scoped_current_text
    text = scoped_current_text(state.get('body_text')).strip() or (state.get('subject') or '').strip()
    return bool(_ORIGINAL_QUERY.fullmatch(text))


def original_order_reply(state, records):
    """Produce only checked status and tracking details for one original order."""
    if not records or not explicitly_asks_original(state) or len(state.get('order_ids') or []) != 1:
        return ''
    statuses = {str(r.get('order_status') or r.get('_order_status') or '').lower() for r in records}
    items = (state.get('service_order_context') or {}).get('items') or []
    requested = normalize(state['order_ids'][0])
    if statuses == {''} and items and all(normalize(i.get('order_id')) == requested and i.get('shipped_at')
                                           and i.get('shipped_at_source') for i in items):
        statuses = {'shipped'}
    words = {'shipped': 'Your original order has shipped.', 'dispatched': 'Your original order has shipped.',
             'delivered': 'Your original order has been delivered.', 'processing': 'Your original order is processing.'}
    lines = [words[next(iter(statuses))]] if len(statuses) == 1 and statuses <= words.keys() else []
    codes = {str(row[key]) for row in records for key in ('tracking_number', 'tracking_no') if row.get(key)}
    if len(codes) == 1:
        code = next(iter(codes))
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{1,79}', code):
            lines.append(('Tracking number: ' if lines else 'The tracking number for your original order is ') + code + '.')
    return 'Dear Customer,\n\n' + ' '.join(lines) + '\n\n' + _SIGNATURE if lines else ''


def scoped_shipment_error(state, draft, records, *, channel=None):
    """An unverified replacement has no free-form draft at either boundary."""
    from .reply_claims import draft_claim_error

    if replacement_case(state) or _REPLACEMENT.search(draft):
        fixed = original_order_reply(state, records)
        if not fixed:
            return 'replacement_fulfillment_unverified'
        body = fixed.removeprefix('Dear Customer,\n\n').removesuffix('\n\n' + _SIGNATURE)
        candidate = draft.strip().removeprefix('Dear Customer,\n\n').removesuffix('\n\n' + _SIGNATURE)
        variants = {body, body.replace('Tracking number: ', 'Its tracking number is '),
                    body.replace('Tracking number: ', 'The tracking number for the original order is ')}
        return None if candidate in variants else 'replacement_fulfillment_unverified'

    items = (state.get('service_order_context') or {}).get('items') or []
    requested = normalize((state.get('order_ids') or [''])[0])
    shipped = bool(items) and all(normalize(i.get('order_id')) == requested and i.get('shipped_at')
                                  and i.get('shipped_at_source') for i in items)
    shipped = shipped or bool(records) and all(str(r.get('order_status') or r.get('_order_status') or '').lower()
                                               in ('shipped', 'dispatched', 'delivered') for r in records)
    if reason := draft_claim_error(draft, original_order_shipped=shipped, channel=channel):
        return reason
    known = {str(row[key]).casefold() for row in records for key in ('tracking_number', 'tracking_no') if row.get(key)}
    tracking = re.finditer(r'\btracking(?:\s+(?:number|no|ID|code))?(?:\s+for\s+[^:.,\n]{1,65}?)?'
                           r'(?:\s+(?:is|was)\s*|\s*[:#]\s*|\s+)([A-Z0-9-]*\d[A-Z0-9-]*)\b', draft, re.I)
    return 'draft_tracking_unverified' if any(m[1].casefold() not in known for m in tracking) else None
