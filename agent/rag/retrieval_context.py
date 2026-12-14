"""Pure retrieval context: component candidates do not select a business order."""
from copy import deepcopy
import re


def cached_order_ids(db, conversation_id):
    """Only same-conversation active rows with a successful sync snapshot."""
    if not conversation_id:return []
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('order_item','order_item_sync')")}
    if tables!={'order_item','order_item_sync'}:return []
    rows=db.execute('''SELECT DISTINCT i.order_id FROM order_item i
        JOIN order_item_sync s ON s.conversation_id=i.conversation_id AND s.order_id=i.order_id
        WHERE i.conversation_id=? AND i.active=1 AND s.status='ok'
        ORDER BY i.order_id LIMIT 21''',(conversation_id,)).fetchall()
    return [r[0] for r in rows]


def cached_retrieval_orders(db,conversation_id):
    ids=cached_order_ids(db,conversation_id)
    if not ids:return {'status':'not_provided','items':[]}
    if len(ids)>20:return {'status':'ambiguous','items':[],'reason':'too_many_cached_orders'}
    from agent.graph.product_catalog import lookup_product
    records=db.execute('SELECT * FROM order_item WHERE conversation_id=? AND active=1 AND order_id IN ('+
        ','.join('?' for _ in ids)+') ORDER BY id LIMIT 101',(conversation_id,*ids)).fetchall()
    if len(records)>100:return {'status':'ambiguous','items':[],'reason':'too_many_cached_items'}
    items=[]
    for row in records:
        value=dict(row)
        if not value.get('sku'):continue
        items.append({'sku':value['sku'],'name':value.get('product_name') or '',
            'order_id':value['order_id'],'item_id':str(value.get('id') or ''),
            'product':lookup_product(db,value['sku']) or {},
            'identity_source':'same_conversation_synced_snapshot_retrieval_only'})
    return {'status':'ambiguous' if len(items)>1 else 'found' if items else 'not_provided',
            'items':items,**({'selected_item':items[0]} if len(items)==1 else {}),
            'authorization_scope':'retrieval_only'}


def _family(product):
    sku=str(product.get('sku') or '')
    if product.get('is_bundle') or re.match(r'^(?:KT|KIT)',sku,re.I):return 'bundle'
    value=' '.join(str(product.get(k) or '') for k in ('component_type','product_family','name','name_en','name_zh','sku'))
    if re.search(r'transformer|变压器|电源|\bLVT-',value,re.I):return 'transformer'
    if re.search(r'\blights?\b|灯具|灯|^CL|^LS',value,re.I):return 'light'
    return None


def build_retrieval_context(query, state):
    from .product_identity import reported_component,reported_power
    business_order=state.get('service_order_context') or {}
    order=business_order
    if ((state.get('service_classification') or {}).get('request_purpose')=='troubleshooting'
            and order.get('status') in (None,'not_provided','not_found')
            and state.get('retrieval_order_context')):
        order=state['retrieval_order_context']
    catalog=state.get('service_product_context') or {}
    status=order.get('status')
    result={'status':'generic','product':{},'business_order_status':business_order.get('status'),
            'missing_items':[],'conflicts':[],'component_candidates':[],
            'related_history':deepcopy(state.get('retrieval_history') or []),
            'completed_checks':deepcopy(state.get('retrieval_completed_checks') or [])}
    def flatten(value):return {**deepcopy(value.get('product') or {}),**deepcopy(value)}
    selected=flatten(order.get('selected_item') or {}) if status in (None,'found') else {}
    public=(state.get('service_classification') or {}).get('request_purpose') in ('purchase','product_question')
    if catalog.get('status')=='found' and (public or not selected.get('sku')):
        result['product']=flatten(catalog)
    elif selected.get('sku'):
        if catalog.get('status')=='found' and catalog.get('sku') and catalog['sku']!=selected['sku']:
            result.update(status='conflict',conflicts=[{'reason':'catalog_order_identity_conflict'}]);return result
        result['product']=selected
    elif status in (None,'ambiguous','found'):
        subject=reported_component(query)
        candidates=[]
        for item in (order.get('items') or [])[:100]:
            product=flatten(item)
            if not product.get('sku'):continue
            kind=_family(product)
            if kind==subject or subject=='controller' and kind=='transformer':candidates.append(product)
        power=reported_power(query,subject='transformer' if subject=='controller' else subject)
        if power is not None:
            from .candidate_evaluation import power_values
            candidates=[p for p in candidates if power in power_values(p.get('sku') or '') or power==(p.get('specs') or {}).get('power_w')]
        unique={p['sku']:p for p in candidates}
        result['component_candidates']=[{'sku':p['sku'],'component_type':_family(p)} for p in unique.values()]
        if len(unique)==1:
            result['product']={**next(iter(unique.values())),'identity_source':'conversation_order_component'}
        elif len(unique)>1:
            result.update(status='needs_confirmation',missing_items=['multiple_matching_components'])
    product=result['product']
    if product.get('sku'):
        family=_family(product)
        if family and family!='bundle':product.setdefault('product_family',family)
        if family=='bundle':product['is_bundle']=True
        from .candidate_evaluation import power_values
        actual=(product.get('specs') or {}).get('power_w')
        powers=power_values(product['sku'])
        if actual is None and len(powers)==1:actual=powers[0]
        reported=reported_power(query,subject='transformer') if family=='transformer' else None
        if reported is not None and actual is not None and float(reported)!=float(actual):
            result.update(status='conflict',product={},conflicts=[{'reason':'reported_order_power_conflict',
                'reported_power_w':reported,'order_power_w':actual,'order_sku':product['sku']}])
        else:result['status']='resolved'
    elif result['status']=='generic':result['missing_items']=['product_identity']
    return result
