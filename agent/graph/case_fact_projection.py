"""Read-only, version-bound compatibility input for the fault intake renderer."""
from copy import deepcopy

from .case_fact_record import digest, compatibility_valid, order_list
from .service_flow import current_customer_text


def canonical_present(state):
    record=state.get('case_progress') or {}
    view=state.get('fault_slot_pilot') or {}
    return bool(any(k in record for k in ('facts','facts_schema_version','facts_sha256','slots_derived_from'))
                or view.get('derived_from')=='case_progress.facts' or view.get('version')==2)


def bound(state):
    record=state.get('case_progress') or {}
    return bool(record.get('facts_schema_version')==1 and record.get('facts')
                and record.get('conversation_id')==state.get('conversation_id')
                and record.get('current_message_id')==state.get('message_id')
                and record.get('current_customer_message')==current_customer_text(state.get('body_text') or '')
                and record['facts'].get('order_context',{})==(state.get('service_order_context') or {})
                and record['facts'].get('catalog_context',{})==(state.get('service_product_context') or {})
                and (set(order_list(state.get('order_ids')))==set(record['facts'].get('lookup_order_ids') or [])
                     or set(order_list(state.get('order_ids')))==set((record['facts'].get('order_ids') or {}).get('value') or []))
                and record.get('facts_sha256')==digest(record['facts'])
                and compatibility_valid(record))


def _fact(value):
    if not value:
        return None
    verification=value.get('verification')
    state='verified' if verification in ('verified_order_context','verified_catalog') else 'sent' if verification=='delivered_support_message' else 'reported'
    return {**deepcopy(value),'state':state}


def project(state):
    if not bound(state):
        return None
    record=state['case_progress']
    facts=record['facts']
    if facts.get('resolution') or not facts.get('intake_eligible') or any(not c.get('resolved_by_scope') and (
            c.get('slot') in ('order_identity','verified_product_identity') or
            c.get('slot') in ('order_ids','case_identity','sku') and not facts.get('current_new_case')
            and c.get('source_message_id')!=state.get('message_id')) for c in facts.get('conflicts',[])):
        return None
    goal=_fact(facts.get('customer_goal'))
    if not goal and facts.get('collection_mode'):
        goal={'value':'fault_followup','source_message_id':facts['pending_request']['source_message_id'],
              'state':'sent','verification':'delivered_collection_request','is_workflow_mode':True}
    if not goal or goal['value'] not in ('replace','return','refund','fault_followup','declined','on_hold'):
        return None
    obj={}
    if value:=facts.get('reported_product'):
        obj['product']=_fact(value)
    if value:=facts.get('order_ids'):
        if len(value['value'])==1:
            obj['order']={**_fact(value),'value':value['value'][0]}
            if observation:=facts.get('receipt_observation'):
                obj['order'].update(verification_basis='purchase_receipt_reported',
                                    attachment_id=observation['attachment_id'],file_sha256=observation['file_sha256'])
    if value:=facts.get('verified_order'):
        obj['order']=_fact(value)
    elif facts.get('receipt_observation') and (facts.get('order_context') or {}).get('status')=='found':
        obj.pop('order',None)
    if value:=facts.get('verified_item'):
        obj['item']=_fact(value)
        obj['item']['value']={k:v for k,v in obj['item']['value'].items() if k in ('item_id','sku')}
    if value:=facts.get('catalog_product'):
        obj['catalog_product']=_fact(value)
    if value:=facts.get('component_model'):
        obj['component_model']=_fact(value)
    media=deepcopy(facts.get('media'))
    if media and media.get('state') not in ('claimed','received','reviewed','unable'):
        media['state']='claimed'
    pending=facts.get('pending_request') or {}
    checks=deepcopy(facts.get('checks') or [])
    for check in checks:
        check.setdefault('state','reported')
    result={'version':2,'derived_from':'case_progress.facts','source_message_id':state.get('message_id'),
            'inbound_email_time':facts.get('inbound_email_time'),
            'facts_schema_version':record['facts_schema_version'],'facts_sha256':record['facts_sha256'],
            'issue_key':facts.get('issue_key') or state.get('message_id'),'goal':goal,'object':obj,
            'symptom':_fact(facts.get('issue')) if (facts.get('issue') or {}).get('is_specific',True) else None,'quantity':{name:_fact(facts[key]) for name,key in (
                ('affected','affected_quantity'),('purchased','purchased_quantity'),('requested','requested_quantity'),('total_reported','total_reported_quantity')) if facts.get(key)},
            'checks':checks,'reported_case_checks':deepcopy(facts.get('checks') or []),'media':media,
            'progress':{'last_sent':{'field':pending['field'],'source_message_id':pending['source_message_id'],'state':'sent'} if pending else None},
            'current_semantics':deepcopy(facts.get('current_semantics') or {})}
    return result


def valid_view(state):
    view=state.get('fault_slot_pilot')
    expected=project(state)
    return bool(view and expected and view==expected)
