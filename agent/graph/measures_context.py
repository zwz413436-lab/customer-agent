"""Internal handoff after diagnostics; never authorizes a financial action."""
import re

from .issue_taxonomy import _fields
from .service_flow import _symptom_quote, current_customer_text, current_manual_review_quote


_PHONE_TICKET = r'\b(?:i|we) (?:have )?(?:already )?called and started a (?:support )?ticket\b'
_PHONE_DIAGNOSTICS = r'\b(?:i|we) (?:have )?(?:already )?(?:done|completed|finished) all (?:the )?diagnostics\b'
_POWER_POLICY = 'product-issue-power-002'
_LIGHT_POLICY = 'product-issue-lv-023'
_COMPLETED_FAULT_REASONS = {'verified_steps_completed_unsolved', 'sensor_isolation_confirms_sensor_fault'}


def completed_diagnostics(state):
    decision = state.get('troubleshooting_decision') or {}
    current = (decision.get('progress') or {}).get('current') or {}
    return (decision.get('stage') == 'evaluating_measures' and decision.get('reason') in _COMPLETED_FAULT_REASONS
            and current.get('status') == 'troubleshooting_failed'
            and (state.get('service_classification') or {}).get('customer_feedback') == 'still_broken')


def reported_replacement_handoff(db, state, slots):
    """Pass scoped customer reports into reviewed policy without upgrading the diagnostic evidence."""
    from .case_fact_extractors import _NUMBER, _NUMBER_WORDS
    from .fault_slot_warranty import _case_item, dated_order_warranty
    from .return_intake import _approved_light_order_quantity, _product_policy_evidence

    item = _case_item(state, slots)
    if not item:
        return None
    body = ' '.join(current_customer_text(state.get('body_text') or '').split())
    if current_manual_review_quote(body):
        return None
    mid = state.get('message_id')
    comparison = next((check for check in slots['checks'] if check.get('source_message_id') == mid
                       and (check.get('value') or {}).get('result') == 'lights_work_with_alternate'), None)
    phone = _symptom_quote(body, [_PHONE_TICKET]) and _symptom_quote(body, [_PHONE_DIAGNOSTICS])
    count_pattern = rf'\b{_NUMBER} (?:out )?of (?:the )?{_NUMBER} lights? (?:were not|are not) working\b'
    light_count = re.search(count_pattern, _symptom_quote(body, [count_pattern]), re.I) if phone else None
    media = slots.get('media') or {}
    if comparison and item['sku'].startswith('LVT-') and not (item.get('product') or {}).get('is_bundle'):
        record = _POWER_POLICY
    elif light_count and media.get('state') == 'received' and media.get('source_message_id') == mid:
        record = _LIGHT_POLICY
    else:
        return None
    warranty = dated_order_warranty(state, item, db)
    if not warranty or warranty['status'] != 'in_warranty':
        return None
    classified = {**state, 'service_classification': {'status': 'ok', 'issue_kind': 'fault',
                  'request_purpose': 'return_refund', 'record_id': record},
                  'product_warranty': warranty, 'warranty_status': warranty['status']}
    policy = _product_policy_evidence(classified, item['sku'], db)
    if len(policy) != 1:
        return None
    handoff = {'order_id': item['order_id'], 'order_item_id': str(item['item_id']), 'sku': item['sku'],
               'customer_goal': 'replace', 'diagnostic_status': 'customer_reported',
               'observation_message_id': mid, 'warranty_status': warranty['status'],
               'warranty_version': warranty.get('source_version'), 'media_status': media.get('state'),
               'policy_record_id': record, 'policy_record_version': policy[0]['version'], 'approval_status': 'pending'}
    if record == _POWER_POLICY:
        if not re.search(r'保修期内[^\n]*连接单灯[^\n]*拍摄单灯视频[^\n]*确定故障原因', policy[0]['supported_quote']):
            return None
        handoff.update(diagnostic_result='lights_work_with_alternate', diagnostic_quote=comparison['quote'],
                       affected_quantity=1, pending_field='single_light_video')
        reason = 'reported_transformer_comparison_warranty_evidence_needed'
        text = ('Thank you for confirming that all the lights came on with a different transformer. '
                'I located the transformer on your order and will review your warranty replacement request. '
                'If you already have a short video showing what happens with one light connected to the original '
                'transformer, please send it so we can document the issue for the review.')
    else:
        affected, stated_total = (int(value) if value.isdigit() else _NUMBER_WORDS.index(value.lower())
                                  for value in light_count.groups())
        ordered = _approved_light_order_quantity(db, item, policy, record)
        if not ordered or ordered != stated_total or not 0 < affected * 2 <= ordered:
            return None
        requested = (slots['quantity'].get('requested') or {}).get('value')
        if requested is not None and requested != affected:
            return None
        text = (f'Thank you for going through the checks with our support team. I understand that {affected} of '
                f'the {ordered} lights still aren’t working. We’ll use the order and the information you already '
                'shared to review your request for replacement lights.')
        handoff.update(diagnostic_result='phone_diagnostics_reported', diagnostic_quote=light_count[0],
                       affected_quantity=affected, ordered_quantity=ordered)
        reason = 'reported_phone_diagnostics_replacement_shipping_review'
    return classified, policy, handoff, reason, text


def build_measures_context(db,state):
    current=(state.get('troubleshooting_progress') or {}).get('current') or {}
    issue=db.execute('''SELECT i.*,o.sku,o.order_id FROM service_issue i JOIN order_item o
        ON o.id=i.order_item_id AND o.conversation_id=i.conversation_id
        WHERE i.id=? AND i.conversation_id=? AND i.is_current=1 AND o.active=1''',
        (current.get('id'),state.get('conversation_id'))).fetchone()
    if not issue:return {}
    ref=db.execute('''SELECT r.* FROM product_issue_reference r JOIN product_issue_sku s
        ON s.record_id=r.record_id AND s.version=r.version WHERE r.record_id=? AND r.version=?
        AND r.active=1 AND r.scope_status='source_verified' AND s.sku=?''',
        (issue['record_id'],issue['record_version'],issue['sku'])).fetchone()
    if not ref:return {}
    fields=_fields(ref['full_text']);reason=(state.get('troubleshooting_decision') or {}).get('reason')
    sensor=reason=='sensor_isolation_confirms_sensor_fault'
    return {'record_id':issue['record_id'],'record_version':issue['record_version'],'sku':issue['sku'],'order_id':issue['order_id'],
            'source_measures':fields.get('处理措施（完整原文）',''),'warranty':state.get('product_warranty') or {'status':'unknown'},
            'diagnosis':'sensor_fault_confirmed' if sensor else 'sensor_test_inconclusive' if reason=='sensor_test_requires_review' else 'electrical_fault_requires_review' if reason=='electrical_fault_requires_review' else 'steps_completed_issue_persists',
            'suggested_action':'review_sensor_replacement' if sensor else 'review_sensor_test_result' if reason=='sensor_test_requires_review' else 'evaluate_source_measures',
            'customer_request':state.get('sub_intent') or state.get('intent'),'financial_authorized':False}


def draft_tracked_replacement_review(db, state):
    from .business_policy import known_orders
    from .fault_slot_warranty import dated_order_warranty
    from .human_review import needs_manual_review
    from .return_intake import KIND, _product_policy_evidence

    decision = state.get('troubleshooting_decision') or {}
    current = (decision.get('progress') or {}).get('current') or {}
    context = state.get('service_measures_context') or {}
    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    if (state.get('intent') not in ('A', 'C') or state.get('sub_intent') not in (None, '', 'replace')
            or needs_manual_review(state) or not completed_diagnostics(state)
            or state.get('error') or state.get('deferred') or not context.get('record_id')
            or order.get('status') != 'found' or not item.get('item_id') or not item.get('sku')
            or str(current.get('order_item_id')) != str(item['item_id'])
            or context.get('sku') != item['sku'] or context.get('order_id') != item.get('order_id')
            or set(known_orders(state)) != {item['order_id']}):
        return None
    warranty = dated_order_warranty(state, item, db) or {'status': 'unknown'}
    classification = {**state['service_classification'], 'record_id': context['record_id'],
                      'request_purpose': 'return_refund', 'knowledge_needs': ['return_refund_policy']}
    policy = [row for row in _product_policy_evidence({**state, 'service_classification': classification}, item['sku'], db)
              if row['version'] == context.get('record_version')]
    steps = [{key: step.get(key) for key in ('step_id', 'completed_message_id', 'result_quote')}
             for step in current.get('steps', []) if step.get('status') == 'completed' and step.get('result_quote')]
    if not steps:
        return None
    covered_replacement = (warranty['status'] == 'in_warranty' and len(policy) == 1
                           and re.search(r'保修期内[^\n]*正常补发', policy[0]['supported_quote']))
    reason = ('tracked_diagnostics_replacement_policy_review' if covered_replacement
              else 'tracked_diagnostics_remedy_eligibility_review')
    stage = 'verifying_return_policy'
    handoff = {'diagnostic_status': 'tracked_steps_completed', 'diagnostic_result': context['diagnosis'],
               'observation_message_id': state.get('message_id'), 'completed_steps': steps,
               'order_id': item['order_id'], 'order_item_id': str(item['item_id']), 'sku': item['sku'],
               'customer_goal': state.get('sub_intent') or 'remedy_options',
               'warranty_status': warranty['status'], 'warranty_version': warranty.get('source_version'),
               'policy_record_id': context['record_id'], 'policy_record_version': context['record_version'],
               'pending_fields': (['warranty'] if warranty['status'] == 'unknown' else []) + ([] if policy else ['policy']),
               'approval_status': 'pending'}
    next_action = ('review replacement options under the warranty' if covered_replacement
                   else 'check which after-sales options apply to your purchase')
    return {**state, 'intent': 'C', 'product_warranty': warranty, 'warranty_status': warranty['status'],
            'service_classification': classification, 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': KIND, 'requires_human_review': True, 'customer_reply_required': True,
                                 'remedy_handoff': handoff},
            'knowledge_result': {**(state.get('knowledge_result') or {}), 'policy_evidence': policy},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': ('Dear Customer,\n\nThank you for completing the checks and telling us the problem is still there. '
                            f'We’ll use your test results and order details to {next_action}.'
                            '\n\nBest regards,\nLinda')}
