"""Resolve an explicitly stated product against catalog, separately from orders."""
from app.db import get_db
from ..product_catalog import mentions_product_identity
from ..service_flow import (catalog_identity_applies, catalog_identity_provenance, current_catalog_identity_subject,
                            current_catalog_identity_text, current_product_identity_allowed,
                            current_product_order_ids, _verified_product_question_item, is_public_request)


def run(state):
    if state.get('service_flow_mode', 'legacy') == 'legacy' or not is_public_request(state):
        return state
    identity = (state.get('product_sku') or '').strip()
    prior = state.get('service_product_context') or {}
    if prior.get('status') == 'ambiguous':
        return state
    if prior.get('identity_source') == 'catalog_exact' and prior.get('claimed_identity') and catalog_identity_applies(state, prior):
        return state  # Exact source ASIN/SKU outranks model echoes, never a stale checkpoint.
    if not identity and prior.get('status')=='found':
        identity = prior.get('claimed_identity') or ''
    selected = (state.get('service_order_context') or {}).get('selected_item') or {}
    if (state.get('service_classification') or {}).get('request_purpose') == 'product_question':
        selected = _verified_product_question_item(state, current_product_order_ids(state))
    from_order = not identity and bool(selected.get('sku'))
    if from_order:
        identity = selected['sku']
    if not identity:
        return {**state, 'service_product_context': {'status':'ambiguous' if prior.get('status')=='ambiguous' else 'not_provided'}}
    text = current_catalog_identity_text(state)
    field = ('current_body' if mentions_product_identity(text, identity)
             else 'current_subject' if mentions_product_identity(current_catalog_identity_subject(state, text), identity)
             else '')
    context = {'status':'unconfirmed','claimed_identity':identity}
    if not current_product_identity_allowed(state, context):
        return {**state, 'service_product_context':context}
    # A model-supplied catalog identifier must also occur in customer text.
    if not from_order and not field:
        # A model echo of the exact verified order SKU retains order provenance;
        # it does not become a fresh customer identity assertion.
        if ((state.get('service_order_context') or {}).get('status')=='found'
                and selected.get('item_id') and selected.get('order_id') in (state.get('order_ids') or [])
                and identity==selected.get('sku')):
            from_order=True
        else:
            return {**state, 'service_product_context':context}
    try:
        db = get_db()
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='product'").fetchone():
            context['status'] = 'not_found'
        else:
            rows = db.execute('''SELECT sku,name_en,name_zh,source_version FROM product
                WHERE active=1 AND (sku=? COLLATE NOCASE OR asin=? COLLATE NOCASE
                                    OR seller_sku=? COLLATE NOCASE) LIMIT 2''',
                (identity,identity,identity)).fetchall()
            context['status'] = 'found' if len(rows)==1 else 'ambiguous' if rows else 'not_found'
            if len(rows)==1:
                row = dict(rows[0])
                context.update(sku=row['sku'],name=row['name_en'] or row['name_zh'],
                               source_version=row['source_version'],
                               identity_source='verified_order_item' if from_order else 'catalog_exact')
                if not current_product_identity_allowed(state, context):
                    return {**state, 'service_product_context':{'status':'unconfirmed','claimed_identity':identity}}
                if not from_order:
                    context['identity_provenance'] = catalog_identity_provenance(state, context, field, state.get('message_id'))
    except Exception:
        context['status'] = 'error'
    return {**state, 'service_product_context':context}
