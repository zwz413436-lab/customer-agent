"""Apply verified per-item progress only when the staged service flow is enforced."""

from app.db import get_db
from ..troubleshooting import advance, snapshot, available, register_requests, atomic
from ..service_flow import is_public_request


def _reconcile_existing_progress(state):
    """Keep facts from delivered steps even when a policy action owns routing."""
    service=state.get('service_classification') or {}
    if (state.get('service_flow_mode')!='enforce' or state.get('intent') in ('D','E')
            or state.get('error') or state.get('deferred') or service.get('status')!='ok'):
        return state
    if not service.get('step_feedback') and service.get('customer_feedback','none')=='none':
        return state
    context=state.get('service_order_context') or {}
    selected=context.get('selected_item') or {}
    if context.get('status')!='found' or not selected.get('item_id'):
        return state
    db=get_db()
    if not available(db):return state
    progress=snapshot(db,state['conversation_id'])
    current=progress.get('current') or {}
    if (not current.get('steps') or current.get('status') in ('manual_review','closed','resolved')
            or not (current.get('plan_id') or any('"source_binding"' in (step.get('completion_json') or '') for step in current['steps']))
            or str(selected['item_id'])!=str(current.get('order_item_id'))
            or selected.get('order_id')!=current.get('order_id') or selected.get('sku')!=current.get('sku')
            or selected.get('order_id') not in (state.get('order_ids') or [])):
        return state
    from ..case_steps import hard_hold
    if hard_hold(db,current['id']):return state
    try:
        decision=advance(db,state)
    except Exception:
        return {**state,'error':'progress_storage_error','troubleshooting_progress':progress}
    return {**state,'troubleshooting_decision':decision,'troubleshooting_progress':decision.get('progress',progress)}


def run(state):
    from ..human_review import current_message_review
    review=current_message_review(state)
    if review is not None:return review
    from ..fault_rag import eligible,persisted_hold
    if persisted_hold(state):
        from ..human_review import internal_review
        return internal_review({**state,'service_review_reason':'review_required'})
    if eligible(state):
        if (state.get('service_classification') or {}).get('customer_feedback') == 'still_broken':
            from ..measures_context import completed_diagnostics

            state = _reconcile_existing_progress(state)
            if completed_diagnostics(state) or state.get('error'):
                return state
        if state.get('conversation_id'):
            from ..fault_rag import refresh_progress
            state=refresh_progress(state,get_db())
            if current_message_review(state) is not None:return state
        return {**state,'troubleshooting_decision':{'stage':'troubleshooting','reason':'rag_troubleshooting',
            'progress':state.get('troubleshooting_progress') or {}}}
    from ..fault_intake import remedy_options_stage
    from ..business_policy import enabled,apply_decision
    if remedy_options_stage(state) or enabled(state):
        state=_reconcile_existing_progress(state)
    if remedy_options_stage(state):
        return state
    if enabled(state):
        preliminary = apply_decision(state)
        if 'R05' not in (preliminary.get('business_decision') or {}).get('rules_applied', []):
            return preliminary
        from sqlite3 import Error as SQLiteError
        from ..sop_review import assess_sop
        try:
            review = assess_sop(get_db(), state)
        except (SQLiteError, ValueError, TypeError, KeyError, AttributeError):
            review = {'conversation_id':state.get('conversation_id'), 'message_id':state.get('message_id'),
                      'step_completion':'UNKNOWN', 'sop_assessment':'UNKNOWN', 'basis':'sop_evidence_unavailable'}
        return apply_decision({**state, 'sop_review':review})
    if state.get('service_flow_mode') != 'enforce' or state.get('intent') in ('D','E') or state.get('error'):
        return state
    if is_public_request(state):
        return state
    service=state.get('service_classification') or {}
    if service.get('status')!='ok':
        return state
    context=state.get('service_order_context') or {}
    if context.get('status') not in ('found','ambiguous'):
        return state
    if context.get('status')=='found' and not (context.get('selected_item') or {}).get('sku'):
        return state
    db=get_db()
    if not available(db):
        return state
    progress=snapshot(db,state['conversation_id'])
    current=progress.get('current')
    active_case=any('"source_binding"' in (step.get('completion_json') or '') for step in (current or {}).get('steps',[]))
    if (service.get('issue_kind') not in ('fault','missing_part') and service.get('customer_feedback','none')=='none'
            and not service.get('step_feedback') and not active_case):return state
    items=context.get('items') or ([context['selected_item']] if context.get('selected_item') else [])
    if current and not any(str(i['item_id'])==str(current['order_item_id']) for i in items):
        decision={'stage':'clarifying_product','reason':'current_issue_order_not_selected','progress':progress}
    else:
        try:
            if service.get('issue_kind')=='missing_part' and service.get('customer_feedback','none')=='none':
                with atomic(db):register_requests(db,state)
                progress=snapshot(db,state['conversation_id']);bound=progress.get('current')
                request=db.execute('SELECT 1 FROM service_issue_request WHERE conversation_id=? AND message_id=? AND issue_id=?',
                    (state['conversation_id'],state['message_id'],bound['id'] if bound else None)).fetchone()
                decision=({'stage':'evaluating_measures','reason':'missing_part_requires_policy_review','progress':progress} if request
                          else {'stage':'clarifying_product','reason':'select_current_issue','progress':progress})
            else:decision=advance(db,state)
        except Exception:
            decision={'stage':'manual_review','reason':'progress_storage_error','progress':progress}
    current=(decision.get('progress') or {}).get('current')
    from ..builtin_breaker import breaker_kind
    if current and (current.get('record_id')=='product-issue-power-019' or (current.get('record_id')=='product-issue-power-018' and breaker_kind(state,current)!='builtin')):
        decision={**decision,'stage':'manual_review','reason':'electrical_fault_requires_review'}
    if current and decision.get('reason')!='current_issue_order_not_selected':
        selected=next((i for i in items if str(i['item_id'])==str(current['order_item_id'])),None)
        if selected:
            context={**context,'status':'found','selected_item':selected}
    return {**state,'troubleshooting_decision':decision,'troubleshooting_progress':decision.get('progress',{}),
            'service_order_context':context,
            **({'service_clarification':decision['clarification']} if decision.get('clarification') else {})}
