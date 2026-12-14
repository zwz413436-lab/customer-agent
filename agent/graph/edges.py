# agent/graph/edges.py
# 条件路由: 返 string 路径名 (LangGraph 1.x 标准)
# handoff_reason 由 case_group 节点根据 intent 设置 (Command 模式不能用, 用节点内部 update)

from .debug_trace import record_business_route
from .state import AgentState


def route_after_classify(state: AgentState) -> str:
    if state.get('intent') == 'D':
        return 'save'
    from .smalltalk import is_smalltalk
    if is_smalltalk(state):
        return record_business_route('classify', 'smalltalk_reply', 'smalltalk_direct_llm', state)
    return 'service_product'


def _action(state, source, target, reason, *, handler=None, argument=None, condition=None):
    return {'node': target, 'reason': reason, 'source': source,
            'source_message_id': state.get('message_id'), 'handler': handler, 'argument': argument,
            'condition': condition}


def _response(state, source, handler, reason, argument=None):
    return _action(state, source, 'service_response', reason, handler=handler, argument=argument)


def route_workflow_action(state: AgentState, source=None) -> str:
    plan = state.get('workflow_action') or {}
    if (not plan or plan.get('source_message_id') != state.get('message_id')
            or (source and plan.get('source') != source)
            or state.get('service_review_reason') == 'deadline_exceeded'):
        return record_business_route(source or 'service_gate', 'prepare_response',
            state.get('service_review_reason') or 'workflow_action_context_changed', state)
    return record_business_route(plan['source'], plan['node'], plan['reason'], state, condition=plan['condition'])


def _current_case_response(state, source):
    from .human_review import needs_manual_review
    from .after_sales_followup import match as after_sales
    from .sent_diagnostic_followup import match as sent_diagnostic
    from .customer_intake_actions import match as customer_intake

    if needs_manual_review(state):
        return _response(state, source, 'human_review', 'review_required')
    from .case_progress_action import plan as case_action
    if selected := case_action(state):
        return _response(state, source, 'case_progress', 'case_progress_' + selected['action'], selected)
    from .customer_followup_guidance import match as followup_guidance
    if guidance := followup_guidance(state):
        return _response(state, source, 'customer_followup_guidance', guidance['kind'], guidance)
    from .current_request_recovery import recover as recover_current
    from .sent_case_continuation import match as sent_case

    if recovered := recover_current(state):
        recovery = recovered['current_request_recovery']
        return _response(state, source, 'current_request_recovery', recovery['kind'], recovery['kind'])
    if continuation := sent_case(state):
        return _response(state, source, 'sent_case_continuation', continuation['kind'], continuation)
    from .return_intake import current_commercial_review
    if (state.get('service_flow_mode') in ('shadow', 'enforce') and not state.get('error')
            and not state.get('deferred') and (current := current_commercial_review(state))):
        return _response(state, source, 'price_difference', 'current_' + current + '_request_review', current)
    if reason := after_sales(state):
        return _response(state, source, 'after_sales_followup', reason, reason)
    if diagnostic := sent_diagnostic(None, state):
        return _response(state, source, 'sent_diagnostic', diagnostic['reason'], diagnostic)
    if reason := customer_intake(state):
        return _response(state, source, 'customer_intake', reason, reason)
    return None


def plan_after_context(state: AgentState) -> dict:
    from .rag_remedy_intake import classify_explicit_intake
    from .fault_rag import verified_transformer_outage
    from .manual_reply import should_route as is_manual_request
    from .fault_slot_pilot import KIND
    from .order_intake import route as order_intake_action

    source = 'service_context'
    if state.get('service_review_reason') == 'shipment_original_selection_required':
        return _action(state, source, 'prepare_response', state['service_review_reason'])
    if action := _current_case_response(state, source):
        return action
    if is_manual_request(state):
        return _action(state, source, 'draft_from_manual', 'manual_request')
    if state.get(KIND):
        return _action(state, source, 'draft_fault_slots', KIND)
    if ((state.get('order_intake') or {}).get('resumed_in_message_id') == state.get('message_id')
            and state.get('message_id') and order_intake_action(state)):
        return _response(state, source, 'order_intake', 'unified_order_required')
    if classify_explicit_intake(state):
        return _action(state, source, 'draft_remedy_intake', 'explicit_replacement_intake')
    if verified_transformer_outage(state):
        return _action(state, source, 'draft_verified_outage', 'verified_transformer_outage')
    return _action(state, source, 'classify', 'standard_classification')


def plan_after_classify(state: AgentState) -> dict:
    source = 'classify'
    if state.get('intent') == 'D':
        return _action(state, source, 'prepare_response', 'marketing_no_reply')
    from .smalltalk import is_smalltalk

    if is_smalltalk(state):
        return _action(state, source, 'smalltalk_reply', 'smalltalk_direct_llm')
    return _action(state, source, 'service_product', 'resolve_product_and_order_context')


def priority_service_action(state):
    """Select a current-case response shared by graph and direct callers."""
    source = 'service_gate'
    if plan := _current_case_response(state, source):
        return plan
    from .verified_evidence_gap import draft_current_diagnostic_feedback

    if feedback := draft_current_diagnostic_feedback(state):
        return _response(state, source, 'current_diagnostic_feedback', feedback['service_review_reason'])
    from .order_intake import route as order_intake_action

    if order_intake_action(state):
        return _response(state, source, 'order_intake', 'unified_order_required')
    from .fault_intake import remedy_options_stage
    from .rag_remedy_intake import action as remedy_intake_action
    from .fault_rag import clarification_eligible, eligible
    from .measures_context import completed_diagnostics

    decision = state.get('business_decision') or {}
    if (state.get('intent') in ('A', 'C') and state.get('sub_intent') in (None, '', 'replace')
            and decision.get('current_action') != 'HANDOFF_HUMAN' and completed_diagnostics(state)):
        return _response(state, source, 'completed_diagnostics_review', 'completed_diagnostics_remedy_review')
    if ((state.get('troubleshooting_decision') or {}).get('reason') == 'kit_component_identity_required'
            and state.get('service_stage') == 'clarifying_product' and not state.get('error') and not state.get('deferred')):
        return _response(state, source, 'stage_response', 'kit_component_identity_required')
    if (options := remedy_options_stage(state)) and options['reason'] in (
            'verified_warranty_eligibility', 'remedy_options_policy_review') and decision.get('current_action') != 'HANDOFF_HUMAN':
        return _response(state, source, 'remedy_options', options['reason'], options)
    if intake := remedy_intake_action(state):
        return _response(state, source, 'remedy_intake', 'rag_remedy_intake', intake)
    if clarification_eligible(state):
        return _response(state, source, 'fault_clarification_rag', 'rag_before_component_clarification')
    if eligible(state):
        return _response(state, source, 'fault_rag', 'rag_troubleshooting')
    return None


def plan_after_intent(state: AgentState) -> dict:
    """Choose a route and its response handler after the service gate."""
    source = 'service_gate'

    def choose(target, reason, condition=None, *, handler=None, argument=None):
        if target == 'service_response' and handler != 'light_out':
            from .nodes.service_response import match_lamp_refund_after_reset
            from .verified_after_sales import match_verified_after_sales

            if sku := match_lamp_refund_after_reset(state):
                return _response(state, source, 'lamp_refund_after_reset', 'fault_refund_purchase_verification', sku)
            if selection := match_verified_after_sales(state):
                return _response(state, source, 'verified_after_sales', selection['reason'], selection)
            if (handler != 'price_difference' and (state.get('business_decision') or {}).get('reason')
                    == 'provided_order_lookup_requires_review'):
                return _response(state, source, 'provided_order_review', 'provided_order_lookup_requires_review')
            handler = handler or 'service_stage'
        return _action(state, source, target, reason, handler=handler, argument=argument, condition=condition)

    if (state.get('service_followup') or {}).get('kind') == 'replacement_thanks_no_reply':
        return choose('prepare_response', 'replacement_thanks_no_reply')
    if plan := priority_service_action(state):
        return plan
    from .light_out import branch
    from .transformer_resolution import matches
    if matches(state):
        return choose('return_advisor','confirmed_transformer_timer_remedy')
    if light_branch := branch(state):
        return choose('service_response', 'light_out_' + light_branch, handler='light_out', argument=light_branch)
    from .return_intake import price_difference_before_return, requests_order_discount_credit
    if price_difference_before_return(state) or requests_order_discount_credit(state):
        return choose('service_response', 'price_difference_review', handler='price_difference')
    from .reviewed_fault_paths import reviewed_fault_path
    if reason := reviewed_fault_path(state):
        return choose('service_response', reason, handler='reviewed_fault', argument=reason)
    if (state.get('service_classification') or {}).get('connector_cap_purchase'):
        return choose('service_response', 'connector_cap_purchase', handler='connector_purchase')
    from .fault_intake import early_diagnostic_reason
    if reason := early_diagnostic_reason(state):
        return choose('service_response', reason, 'early_fault_diagnostics', handler='early_diagnostics', argument=reason)
    from .return_intake import is_standard_return
    if is_standard_return(state):
        if (state.get('service_classification') or {}).get('return_fault_diagnostics'):
            return choose('service_response', 'return_fault_diagnostics')
        return choose('service_response', 'standard_return_intake', handler='standard_return')
    from .return_policy_review import is_non_fault_return, uses_shadow_return_review
    if uses_shadow_return_review(state):
        return choose('service_response', 'shadow_return_review', handler='return_review')
    from .business_policy import enabled
    decision=state.get('business_decision') or {}
    if enabled(state) and decision.get('status')=='active':
        return choose(decision.get('allowed_next_node') or 'service_response', decision.get('reason') or 'active_business_policy', 'active_business_policy')
    intent = state.get('intent')

    # D / E → feishu_handoff (转人工, 飞书通知客服)
    if intent in ('D', 'E'):
        return choose('feishu_handoff', 'intent_human_handoff')

    from .fault_intake import needs_symptom_clarification, remedy_options_stage, review_reason
    if options := remedy_options_stage(state):
        return choose('service_response', 'fault_remedy_options', handler='remedy_options', argument=options)
    fault_reason = review_reason(state)
    if fault_reason:
        return choose('service_response', fault_reason, 'fault_review_required')
    if needs_symptom_clarification(state):
        return choose('service_response', 'current_symptom_missing')
    if is_non_fault_return(state):
        return choose('service_response', 'non_fault_return')

    if (state.get('service_flow_mode') == 'shadow' and state.get('service_stage') == 'awaiting_order'
            and (state.get('service_stage_proposal') or {}).get('reason') == 'product_identity_order_needed'):
        return choose('service_response', 'product_identity_order_needed')

    if state.get('service_flow_mode') == 'enforce' and state.get('service_stage'):
        if state['service_stage']=='order_status':
            return choose('order_status', 'enforced_order_status')
        if state['service_stage']=='knowledge_reply':
            return choose('reply_drafter', 'enforced_knowledge_reply')
        return choose('service_response', state.get('service_review_reason') or 'enforced_service_stage', 'enforced_service_stage')

    # F (无订单号) → 自动 ask_for_order_id 草稿, 不发飞书
    if intent == 'F' or intent is None:
        return choose('reply_drafter', 'missing_order_intent' if intent == 'F' else 'intent_unavailable')

    if intent == 'A':
        return choose('reply_drafter', 'intent_product_question')
    if intent == 'B':
        return choose('order_status', 'intent_order_status')

    if intent == 'C':
        sub = state.get('sub_intent')
        # 优先用 LLM 推断的 sub_intent
        if sub == 'refund_money':
            return choose('refund_advisor', 'refund_sub_intent')
        if sub in ('return_item', 'replace', 'resend_part', 'want_more', 'wrong_item'):
            return choose('return_advisor', 'return_sub_intent')
        # Fallback: 看 body 关键词 (LLM 漏填 sub_intent)
        body = (state.get('body_text') or '').lower()
        refund_kw = ['refund', '退款', 'paypal', '返现', '退钱', 'full refund', 'partial refund', 'money back']
        if any(kw in body for kw in refund_kw):
            return choose('refund_advisor', 'refund_keyword_fallback')
        return choose('return_advisor', 'fault_intent_fallback')

    # 兜底
    return choose('feishu_handoff', 'unrecognized_intent')


def route_after_intent(state: AgentState) -> str:
    """Compatibility entry point for callers that do not use the graph's plan state."""
    return route_workflow_action({**state, 'workflow_action': plan_after_intent(state)})


def route_after_advisor(state: AgentState, source='advisor') -> str:
    """advisor 校验失败 → feishu_handoff, 成功 → save"""
    if state.get('error'):
        return record_business_route(source, 'feishu_handoff', 'advisor_error', state)
    return record_business_route(source, 'save', 'advisor_completed', state)
