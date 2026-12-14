"""Read only conversation-scoped orders; never treat model SKU as order fact."""

import re

from app.config import get_settings
from app.db import get_db
from urllib.parse import quote
from ..product_catalog import lookup_product, explicit_catalog_product, mentions_product_identity
from ..troubleshooting import candidates, snapshot, reconcile_delivery
from ..order_identifiers import extract_order_ids
from ..service_flow import (catalog_identity_can_use_context, catalog_identity_provenance,
                            current_catalog_identity_subject, current_catalog_identity_text)


_IN_GROUND = r'\bin[ -]?ground\b|\bburied light\b|埋地'


def _in_ground_order_matches(items, text):
    from agent.rag.candidate_evaluation import power_values

    if not re.search(_IN_GROUND, text, re.I):
        return []
    power = power_values(re.sub(r'\bwatts?\b', 'W', text, flags=re.I))
    if len(power) != 1:
        return []
    expected = next(iter(power))
    matches = []
    for item in items:
        product = item.get('product') or {}
        if not item.get('sku') or product.get('is_bundle') or re.match(r'^(?:KT|KIT)', item['sku'], re.I):
            continue
        description = ' '.join(str(x or '') for x in (item.get('name'), product.get('name_zh'), product.get('name_en')))
        if re.search(_IN_GROUND, description, re.I) and power_values(re.sub(r'\bwatts?\b', 'W', description, flags=re.I)) == [expected]:
            matches.append(item)
    return matches


def _owned_transformer_case(text):
    """Identify the reported subject, excluding equipment used for comparison."""
    text = ' '.join(text.split())
    clauses = re.split(r'(?<=[.!?])\s+', text)
    fault = r'\s+(?:(?:is|was|has|have)\s+)?(?:missing\b|broken\b|defective\b|faulty\b|stopped working\b|failed\b|'
    fault += r'does not work\b|doesn.t work\b|isn.t working\b|not working\b|no (?:power|output)\b)'
    unrelated = re.compile(r'\b(?:lights?|lamps?|fixtures?|pathway|with|using|powered|connected|tried|tested|'
                           r'another|other|different|borrowed|alternate|works?|does|have|has)\b', re.I)
    for index, clause in enumerate(clauses):
        for match in re.finditer(r'\b(?:my|our|this|the)\s+([^.!?]{0,70}?)\btransformer\b', clause, re.I):
            if not unrelated.search(match[1]) and re.match(fault, clause[match.end():], re.I):
                return True
        purchased = re.search(r'\b(?:I|we)\s+(?:have\s+)?(?:recently\s+)?(?:ordered|bought|purchased)\s+'
                              r'([^.!?]{0,120}?)\btransformer\b', clause, re.I)
        if purchased and not unrelated.search(purchased[1]):
            if re.match(fault, clause[purchased.end():], re.I):
                return True
            if any(re.search(r'\b(?:my|our|this|the|that)\s+(?:model|unit|transformer)' + fault, later, re.I)
                   for later in clauses[index + 1:]):
                return True
    return False


def _transformer_order_matches(items, text):
    """One reported transformer power can narrow existing lines, never invent one."""
    from agent.rag.candidate_evaluation import power_values
    from ..case_progress import _identity_values
    if not _owned_transformer_case(text) or _identity_values({'body_text': text}):
        return []
    powers = power_values(re.sub(r'\bwatts?\b', 'W', text, flags=re.I))
    if len(powers) != 1:
        return []
    matches = []
    for item in items:
        product = item.get('product') or {}
        if (not str(item.get('sku') or '').startswith('LVT-')
                or product.get('is_bundle') or product.get('components')):
            continue
        actual = power_values(' '.join(str(value or '') for value in (
            item.get('sku'), product.get('model'), product.get('name_en'))))
        if actual == powers:
            matches.append(item)
    return matches


def order_item_selection(items, customer_text):
    if not items:
        return {'status':'not_found','items':items}
    if len(items) == 1:
        return {'status':'found','items':items,'selected_item':items[0]}

    matches = [
        item for item in items
        if any(mentions_product_identity(customer_text, sku)
               for sku in (item.get('sku'), item.get('seller_sku')))
    ]
    if len(matches) == 1:
        return {'status':'found','items':items,'selected_item':matches[0],
                'selection_basis':'customer_exact_sku'}
    if not matches:
        name_matches = []
        for item in items:
            product = item.get('product') or {}
            if not item.get('sku') or product.get('sku') != item['sku']:
                continue
            identities = (product.get('model'), product.get('name_en'),
                          product.get('name_zh'), item.get('name'))
            match = next((name for name in identities if isinstance(name, str) and name.strip()
                          and mentions_product_identity(customer_text, name.strip())), None)
            if match:
                name_matches.append((item, match))
        if len(name_matches) == 1:
            item, identity = name_matches[0]
            return {'status':'found','items':items,'selected_item':item,
                    'selection_basis':'customer_exact_catalog_identity','matched_identity':identity}
        if not name_matches:
            transformers = _transformer_order_matches(items, customer_text)
            if len(transformers) == 1:
                return {'status': 'found', 'items': items, 'selected_item': transformers[0],
                        'selection_basis': 'customer_transformer_family_and_power'}
            described = _in_ground_order_matches(items, customer_text)
            if len(described) == 1:
                return {'status':'found','items':items,'selected_item':described[0],
                        'selection_basis':'customer_in_ground_family_and_power'}
    return {'status':'ambiguous','items':items}


def merge_statement_context(previous, current):
    """Keep sourced supplements when a follow-up adds no new issue description."""
    merged = {**previous, **current}
    for key, value in previous.items():
        if value and current.get(key) in (None, '', [], {}):
            merged[key] = value
    if previous.get('symptom_quote') and not current.get('symptom_quote'):
        merged['symptom_source_message_id'] = previous.get('symptom_source_message_id') or previous.get('source_message_id')
    return merged


def _catalog_match(db, state, text, field, source_message_id):
    product = explicit_catalog_product(db, text)
    if product.get('status') == 'found':
        product['identity_provenance'] = catalog_identity_provenance(state, product, field, source_message_id)
    return product


def _catalog_product(db, state, scoped):
    """Resolve current identity first, then eligible current or linked sources."""
    text = current_catalog_identity_text(state)
    product = _catalog_match(db, state, text, 'current_body', state.get('message_id'))
    if product.get('status') != 'not_provided':
        return product
    if not catalog_identity_can_use_context(state, text):
        return product
    subject = current_catalog_identity_subject(state, text)
    if subject:
        product = _catalog_match(db, state, subject, 'current_subject', state.get('message_id'))
        if product.get('status') != 'not_provided':
            return product
    if scoped is None:
        from ..mail_context import read_scoped_history

        scoped = read_scoped_history(db, state)
    if scoped['availability'].get('status') != 'available':
        return product
    prior = next((row for row in reversed(scoped['history']) if row.get('scope') == 'active'
                  and row.get('verification') == 'customer_reported' and row.get('message_id')
                  and row.get('scope_proof') == {'kind': 'reply_ancestry', 'source_message_id': state.get('message_id')}), None)
    if prior:
        product = _catalog_match(db, state, prior['text'], 'case_history', prior['message_id'])
    return product


def run(state):
    from ..case_progress import prepare_input, refresh
    from ..shipment_context import review_unbound_shipment
    settings = get_settings()
    if settings.service_flow_mode == 'legacy' or not getattr(settings, 'service_fault_slot_pilot_enabled', False):
        return review_unbound_shipment(_run(state))
    db = get_db()
    prepared = prepare_input(state, db)
    result = _run(prepared)
    return review_unbound_shipment({**result, **refresh(result, db)})


def _run(state):
    settings = get_settings()
    mode = settings.service_flow_mode
    updated = {**state, 'service_flow_mode': mode,
               'business_policy_enabled':getattr(settings,'service_business_rules_enabled',False) is True}
    if mode == 'legacy' and (state.get('mail_context') or {}).get('mode') != 'enforce':
        return updated
    order_ids = list(dict.fromkeys(state.get('order_ids') or []))
    db = get_db()
    from ..customer_statements import statement_context
    from ..mail_classification_input import continuation_sources, scoped_input
    scoped = scoped_input(state, state.get('body_text') or '')
    from ..mail_service_evidence import current_lookup_ids, visible_progress
    if scoped is not None:
        order_ids = current_lookup_ids(db, state, scoped)
    if mode == 'legacy':
        return {**updated, 'order_ids': order_ids}
    continuation = continuation_sources(scoped) if scoped is not None else []
    if scoped is None:
        statements=statement_context(db,updated)
        if (state.get('case_progress') or {}).get('facts_schema_version'):
            statements = {**statements, 'claimed_order_ids': ((state['case_progress']['facts'].get('order_ids') or {}).get('value') or [])}
        if getattr(settings, 'service_fault_slot_pilot_enabled', False):
            statements=merge_statement_context(state.get('customer_statement_context') or {}, statements)
    else:
        statements = {}
        if continuation:
            prior = continuation[-1]
            statements = {'customer_message': prior['text'], 'source_message_id': prior['message_id'],
                          'current_message_id': state.get('message_id')}
            order_values = {order for row in continuation for order in extract_order_ids(row['text'])}
            if len(order_values) == 1 and not order_ids:
                statements['claimed_order_ids'] = list(order_values)
    updated['customer_statement_context']=statements
    if statements.get('claimed_order_ids'):
        order_ids=list(dict.fromkeys([*order_ids,*statements['claimed_order_ids']]))
        updated['order_ids']=order_ids
    from ..diagnostic_followup import pending_followup_context
    updated['service_followup_context']={}
    from ..service_flow import current_customer_text
    customer_text = scoped['current']['text'] if scoped is not None else current_customer_text(state.get('body_text') or '')
    body_orders=(((state['case_progress']['facts'].get('order_ids') or {}).get('value') or [])
                 if scoped is None and (state.get('case_progress') or {}).get('facts_schema_version') else extract_order_ids(customer_text))
    if body_orders and getattr(settings, 'service_fault_slot_pilot_enabled', False):
        from ..case_fact_extractors import media_link_order_tokens
        link_tokens = set(media_link_order_tokens(customer_text.strip()))
        if link_tokens:
            order_ids = [value for value in order_ids if value not in link_tokens]
            body_orders = [value for value in body_orders if value not in link_tokens]
    order_ids=list(dict.fromkeys([*order_ids,*body_orders]))
    shipping_order = ''
    if not order_ids and scoped is None:
        from ..return_intake import shipping_continuation_order
        shipping_order = shipping_continuation_order(db, updated)
        if shipping_order:
            order_ids = [shipping_order]
        else:
            from ..light_out import previous_order
            if prior_order := previous_order(db, updated):
                order_ids = [prior_order]
    updated['order_ids']=order_ids
    product = _catalog_product(db, updated, scoped)
    if product.get('status')=='found':
        detail=lookup_product(db,product['sku']) or {}
        product.update({k:detail[k] for k in ('model','components','is_bundle','specs') if k in detail})
        product['issue_candidates']=candidates(db,product['sku'])
    updated['service_product_context']=product
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_review'").fetchone():
        updated['service_review_revision'] = db.execute("SELECT coalesce(max(id),0) FROM service_review WHERE conversation_id=? AND action='select_issue'", (state['conversation_id'],)).fetchone()[0]
    progress = snapshot(db,state['conversation_id'])
    if scoped is not None:
        allowed = {state.get('message_id'), *(row['message_id'] for row in scoped['history'])}
        progress = visible_progress(db, progress, scoped, order_ids)
        if not progress:
            updated['service_review_revision'] = 0
    if scoped is None and progress.get('current') and mode == 'enforce':
        reconcile_delivery(db,progress['current'],state['message_id'])
        progress = snapshot(db,state['conversation_id'])
    updated['troubleshooting_progress'] = progress
    if updated.get('service_review_revision') and progress.get('current'):
        order_ids = list(dict.fromkeys([*order_ids, progress['current']['order_id']]))
        updated['order_ids'] = order_ids
    if not order_ids and progress.get('current'):
        order_ids = [progress['current']['order_id']]
        updated['order_ids'] = order_ids
    updated['order_ids']=order_ids
    if scoped is None:
        updated['service_followup_context']=pending_followup_context(db,updated)
    from agent.rag.retrieval_context import cached_retrieval_orders
    updated['retrieval_order_context'] = cached_retrieval_orders(db,state['conversation_id']) if scoped is None else {}
    if not order_ids:
        return {**updated, 'service_order_context': {'status': 'not_provided', 'items': []},
                'service_product_context':product}
    if len(order_ids) > 20:
        return {**updated, 'service_order_context': {'status': 'ambiguous', 'items': [], 'reason': 'too_many_orders'}}
    if getattr(settings, 'order_item_sync_enabled', False):
        try:
            import httpx
            from app.mail_runs import note_error, set_stage
            url = settings.order_item_sync_base_url.rstrip('/') + '/' + quote(state['conversation_id'], safe='') + '/order-items/sync'
            from ..run_budget import remaining_seconds
            timeout = remaining_seconds(settings.order_item_sync_timeout_seconds)
            set_stage('lingxing_order_sync')
            try:
                with httpx.Client(timeout=timeout) as client:
                    response = client.post(url, json={'order_ids': order_ids})
                    response.raise_for_status()
                    payload = response.json()
            except httpx.TimeoutException:
                note_error('lingxing_order_sync', 'lingxing_connection_timeout')
                raise
            finally:
                set_stage('service_context')
            statuses = payload.get('data')
            if (not isinstance(statuses, list) or len(statuses) != len(order_ids)
                    or any(not isinstance(item, dict) or item.get('status') not in ('ok', 'not_found', 'error')
                           for item in statuses)):
                return {**updated, 'service_order_context': {
                    'status': 'error', 'items': [], 'reason': 'order_sync_incomplete'}}
            response_ids = [item.get('order_id') for item in statuses]
            bound_response = all(isinstance(value, str) for value in response_ids) and set(response_ids) == set(order_ids)
            # Older successful fixtures omit IDs; the scoped DB snapshot is still
            # checked below. A definitive absence always needs explicit identities.
            if (any('order_id' in item for item in statuses) and not bound_response):
                return {**updated, 'service_order_context': {
                    'status': 'error', 'items': [], 'reason': 'order_sync_incomplete'}}
            if bound_response and all(item['status'] == 'not_found' for item in statuses):
                return {**updated, 'service_order_context': {'status': 'not_found', 'items': []}}
            if any(item['status'] != 'ok' for item in statuses):
                return {**updated, 'service_order_context': {
                    'status': 'error', 'items': [], 'reason': 'order_sync_incomplete'}}
        except Exception as exc:
            return {**updated, 'service_order_context': {
                'status': 'error', 'items': [], 'error': type(exc).__name__, 'reason': 'order_sync_failed'}}
    try:
        db = get_db()
        has_order_items = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_item'").fetchone()
        if has_order_items:
            markers = ','.join('?' for _ in order_ids)
            sync_rows = db.execute(
                'SELECT order_id,status FROM order_item_sync WHERE conversation_id=? AND order_id IN (' + markers + ')',
                (state['conversation_id'], *order_ids),
            ).fetchall()
            if len(sync_rows) != len(order_ids) or any(row['status'] != 'ok' for row in sync_rows):
                return {**updated, 'service_order_context': {
                    'status': 'error', 'items': [], 'reason': 'order_snapshot_not_current'}}
            rows = db.execute(
                'SELECT * FROM order_item WHERE conversation_id=? AND active=1 AND order_id IN ('
                + markers + ') ORDER BY id LIMIT 101', (state['conversation_id'], *order_ids),
            ).fetchall()
        else:
            # Never query an arbitrary order belonging to another conversation.
            rows = db.execute(
                'SELECT * FROM orders WHERE conversation_id=? AND order_id IN ('
                + ','.join('?' for _ in order_ids) + ') ORDER BY id LIMIT 101',
                (state['conversation_id'], *order_ids),
            ).fetchall()
    except Exception as exc:
        return {**updated, 'service_order_context': {
            'status': 'error', 'items': [], 'error': type(exc).__name__}}
    items = []
    if len(rows) > 100:
        return {**updated, 'service_order_context': {
            'status': 'ambiguous', 'items': [], 'reason': 'too_many_items'}}
    for row in rows:
        value = dict(row)
        shipping=None
        if value.get('id') and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_item_shipping'").fetchone():
            shipping=db.execute('SELECT shipped_at,shipped_at_source FROM order_item_shipping WHERE order_item_id=?',(value['id'],)).fetchone()
        items.append({'item_id': str(value.get('id') or ''),
                      'order_id': str(value.get('order_id') or ''),
                      'sku': str(value.get('sku') or value.get('product_sku') or '').strip(),
                      'name': str(value.get('product_name') or '')[:300],
                      'seller_sku': value.get('seller_sku'),
                      'quantity': value.get('quantity'),
                      'purchase_at': value.get('purchase_at'),
                      'shipped_at': shipping['shipped_at'] if shipping else None,
                      'shipped_at_source': shipping['shipped_at_source'] if shipping else None,
                      'received_at': value.get('received_at'),
                      'received_at_source': value.get('received_at_source'),
                      'currency': value.get('currency'),
                      'item_paid_amount': value.get('item_paid_amount'),
                      'unit_price': value.get('unit_price'),
                      'identity_kind': value.get('identity_kind'),
                      'source': value.get('source') or 'legacy_orders'})
        items[-1]['product'] = lookup_product(db, items[-1]['sku'])
        items[-1]['issue_candidates'] = candidates(db,items[-1]['sku'])
    progress = state.get('case_progress') or {}
    prior_sku = (progress.get('slots') or {}).get('sku') or {}
    scoped_identity = (str(prior_sku.get('value') or '')
                       if getattr(settings, 'service_fault_slot_pilot_enabled', False)
                       and (scoped is None or (scoped.get('facts_status') == 'bound' and prior_sku.get('source_message_id') in allowed))
                       and progress.get('current_message_id') == state.get('message_id')
                       and not any(not conflict.get('resolved_by_scope') for conflict in progress.get('conflicts') or []) else '')
    context = order_item_selection(items, customer_text + '\n' + (state.get('subject') or '') + '\n' + scoped_identity)
    if scoped_identity and context.get('selection_basis') == 'customer_exact_sku':
        context['selection_source_message_id'] = prior_sku.get('source_message_id')
    if shipping_order and context.get('status') == 'found':
        context['shipping_continuation'] = True
    return {**updated, 'service_order_context': context}
