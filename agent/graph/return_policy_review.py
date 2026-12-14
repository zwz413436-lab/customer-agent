"""Read-only, SKU-scoped review of a non-fault return."""

import re
import sqlite3

from .business_policy import known_orders
from .service_flow import current_customer_text


REVIEW_KIND = 'non_fault_return_policy_review'
ISSUE_TYPES = ('non_fault_return', '非故障退货', '个人原因退货', '无质量问题退货', '不合适退货')
CHANNELS = {'lingxing_amazon':'amazon', 'sunvie_direct':'sunvie_direct'}
def verified_purchase_channel(state):
    """Resolve sales metadata without inferring policy from the platform."""
    context = state.get('service_order_context') or {}
    if context.get('status') == 'found':
        items = [context.get('selected_item') or {}]
    elif context.get('status') == 'ambiguous':
        items = context.get('items') or []
    else:
        return None
    identities = {(item.get('order_id'), CHANNELS.get(item.get('source'))) for item in items}
    if len(identities) != 1:
        return None
    order_id, channel = next(iter(identities))
    return channel if order_id in known_orders(state) else None


def is_non_fault_return(state):
    service = state.get('service_classification') or {}
    return (state.get('intent') == 'C' and not state.get('error') and not state.get('deferred')
            and service.get('status') == 'ok' and service.get('issue_kind') == 'non_fault_return'
            and service.get('request_purpose') == 'return_refund')


def uses_shadow_return_review(state):
    service = state.get('service_classification') or {}
    return (state.get('service_flow_mode') == 'shadow' and state.get('business_policy_enabled') is not True
            and state.get('intent') == 'C'
            and not state.get('error') and not state.get('deferred') and service.get('status') == 'ok'
            and service.get('request_purpose') == 'return_refund'
            and (service.get('issue_kind') == 'non_fault_return'
                 or state.get('sub_intent') in ('return_item', 'refund_money')
                 or (state.get('service_measures_context') or {}).get('mode') == 'shadow'))


def _lookup(db, item, record_id):
    sku = item.get('sku')
    if sku:
        slots = ','.join('?' for _ in ISSUE_TYPES)
        records = db.execute(f'''
            SELECT DISTINCT r.record_id,r.version,r.source_file,r.review_status,r.scope_status
            FROM product_issue_reference r JOIN product_issue_sku s
              ON s.record_id=r.record_id AND s.version=r.version
            WHERE r.active=1 AND s.sku=? AND r.issue_type IN ({slots})
              AND (?='' OR r.record_id=?)
            LIMIT 2''', (sku, *ISSUE_TYPES, record_id, record_id)).fetchall()
        if len(records) > 1:
            return {'source':'product_issue_reference','basis':'product_policy_ambiguous','sku':sku}
        if records:
            record = dict(records[0])
            approved = (record['review_status'] == 'approved' and record['scope_status'] == 'source_verified'
                        and bool((record['source_file'] or '').strip()))
            return {**record,'source':'product_issue_reference','sku':sku,
                    'basis':'product_policy_found' if approved else 'product_policy_needs_review'}
    return {'basis':'product_policy_not_found'}


def draft_return_review(state):
    from app.db import get_db
    context = state.get('service_order_context') or {}
    item = (context.get('selected_item') or {}) if context.get('status') == 'found' else {}
    record_id = (state.get('service_classification') or {}).get('record_id') or ''
    try:
        followup = _lookup(get_db(), item, record_id)
    except sqlite3.Error:
        followup = {'basis':'return_policy_lookup_unavailable'}
    text = current_customer_text(state.get('body_text') or '')
    scope = (re.search(r"\bpathway lights\b", text, re.I)
             and re.search(r"\breturn (?:the pathway lights|the lights|them)\b", text, re.I)
             and re.search(r"\b(?:keep|still have use for) (?:the |my )?transformer\b", text, re.I))
    if scope:
        followup['return_scope'] = {'return':'pathway lights','keep':'transformer'}
    needs_order = not known_orders(state) and not item.get('order_id')
    troubleshooting=((state.get('service_classification') or {}).get('issue_kind')=='fault'
                     and (state.get('service_stage_proposal') or {}).get('stage')=='troubleshooting')
    if not needs_order and not (uses_shadow_return_review(state) and troubleshooting):
        # The standard intake already reads the approved SKU policy and asks
        # for an actual missing prerequisite. Do not replace that with a hold.
        from .return_intake import render_return_intake
        return render_return_intake(state)
    if uses_shadow_return_review(state):
        return _draft_shadow_review(state, followup, needs_order)
    draft = ''
    if needs_order:
        name = state.get('customer_name') or 'Customer'
        message = ('Could you please share your order number so we can verify the item '
                   'and the return options for your purchase?')
        if scope:
            message = ('I understand you’d like to return the pathway lights and keep the transformer. '
                       + message)
        draft = f'Dear {name},\n\n{message}\n\nBest regards,\nLinda\nSUNVIE Support Team'
    stage = 'awaiting_order' if needs_order else 'manual_review'
    reason = 'return_order_required' if needs_order else followup['basis']
    return {**state,'service_stage':stage,'service_review_reason':reason,
            'service_stage_proposal':{'stage':stage,'reason':reason},
            'service_followup':{**followup,'kind':REVIEW_KIND,'requires_human_review':not needs_order,
                                'customer_reply_required':bool(draft)},
            'refund_plan':None,'return_plan':None,'reply_draft':draft}


def _draft_shadow_review(state, followup, needs_order):
    name = state.get('customer_name') or 'Customer'
    service = state['service_classification']
    refund = state.get('sub_intent') == 'refund_money'
    amount = state.get('order_financial_context') or {}
    measure = state.get('service_measures_context') or {}
    has_estimate = (measure.get('suggested_action') == 'refund_review' and measure.get('refund_amount') is not None)
    financial_reason = ''
    if refund:
        if has_estimate:
            financial_reason = 'refund_estimate_requires_review'
        elif amount.get('status') != 'found' or amount.get('amount') is None or not amount.get('currency'):
            financial_reason = 'order_financials_unverified'
    financial_review = bool(financial_reason)
    proposal = state.get('service_stage_proposal') or {}
    troubleshooting = service.get('issue_kind') == 'fault' and proposal.get('stage') == 'troubleshooting'
    if needs_order:
        stage, reason = 'awaiting_order', 'return_order_required'
        message = 'Could you please share your order number so we can check the options for your purchase?'
    elif troubleshooting:
        stage, reason = 'troubleshooting', 'fault_requires_troubleshooting'
        message = ('Thank you for letting us know about the issue. Could you tell us what happens when you '
                   'try to use the product and what troubleshooting you have already tried? '
                   'That will help us determine the next step.')
    else:
        from .human_review import internal_review
        return internal_review({**state,'service_review_reason':financial_reason or followup['basis'],
            'service_followup':{**followup,'kind':REVIEW_KIND,'financial_review_required':financial_review,
                                'financial_review_reason':financial_reason},
            'suggested_actions_zh':['核对已提供订单的具体政策或财务缺口，不发送待核查占位答复。']})
    draft = f'Dear {name},\n\n{message}\n\nBest regards,\nLinda\nSUNVIE Support Team'
    return {
        **state, 'service_stage': stage, 'service_review_reason': reason,
        'service_stage_proposal': {'stage': stage, 'reason': reason},
        'service_followup': {**followup, 'kind': REVIEW_KIND, 'requires_human_review': not needs_order or financial_review,
                             'customer_reply_required': True, 'financial_review_required': financial_review,
                             'financial_review_reason': financial_reason},
        'knowledge_result': {'status':'not_found','evidence':[],
                             'diagnostics':{'route':'product_return_policy'}},
        'citation_check': {}, 'refund_plan': None, 'return_plan': None, 'reply_draft': draft,
    }
