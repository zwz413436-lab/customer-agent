"""Stage proposals are persisted even in shadow mode, with no outbound effects."""

from ..service_flow import propose_stage, is_public_request, requires_order


def run(state):
    from ..after_sales_followup import replacement_thanks, render
    if replacement_thanks(state):
        return render(state, 'replacement_thanks_no_reply')
    from ..human_review import current_message_review
    review=current_message_review(state)
    if review is not None:return review
    if (state.get('service_classification') or {}).get('connector_cap_purchase'):
        return {**state, 'service_stage_proposal': {'stage': 'knowledge_reply', 'reason': 'connector_cap_purchase'}}
    from ..fault_intake import early_diagnostic_reason
    reason=early_diagnostic_reason(state)
    if reason and reason!='fault_persists_after_light_comparison':
        stage = 'resolved' if reason == 'fault_resolved_after_light_comparison' else 'troubleshooting'
        return {**state,'service_stage':stage,
                'service_stage_proposal':{'stage':stage,'reason':reason}}
    from ..business_policy import enabled, apply_decision
    if state.get('service_flow_mode') == 'shadow':
        from ..spotlight_return_shadow import evaluate, eligible
        if eligible(state):
            from app.db import get_db
            state = {**state, 'service_measures_context': evaluate(get_db(), state)}
    if enabled(state):
        return apply_decision(state)
    if state.get('service_flow_mode', 'legacy') == 'legacy':
        return state
    skip_tracker = is_public_request(state) or (requires_order(state) and not state.get('order_ids'))
    from ..fault_intake import remedy_options_stage
    proposal = remedy_options_stage(state) or (None if skip_tracker else state.get('troubleshooting_decision') if state.get('service_flow_mode')=='enforce' else None) or propose_stage(state)
    proposal = {'stage':proposal['stage'],'reason':proposal['reason']}
    update = {'service_stage_proposal': proposal}
    service = state.get('service_classification') or {}
    product = state.get('service_product_context') or {}
    if (state.get('service_flow_mode') == 'shadow' and state.get('intent') == 'A'
            and service.get('issue_kind') == 'fault'
            and product.get('status') == 'not_provided' and not state.get('order_ids')
            and proposal['reason'] == 'product_identity_order_needed'):
        update['service_stage'] = 'awaiting_order'
    if state.get('service_flow_mode') == 'enforce' and state.get('intent') not in ('D', 'E'):
        update['service_stage'] = proposal['stage']
    return {**state, **update}
