"""Template previews for untouched faults; published progress remains authoritative."""

from .debug_trace import observe_knowledge_retrieval

def initial_template_probe(db,state):
    from agent.app.config import get_settings
    if not getattr(get_settings(),'service_template_manifest_path',''):return None
    service=state.get('service_classification') or {}
    decision=state.get('troubleshooting_decision') or {}
    if (state.get('service_flow_mode')!='enforce' or state.get('error')
            or service.get('status')!='ok' or service.get('issue_kind')!='fault'
            or service.get('customer_feedback') in ('working','refused','unable')
            or decision.get('case_source')
            or decision.get('reason') not in ('step_ready','knowledge_missing_or_version_changed')):return None
    from .diagnostic_followup import _claimed_media
    if _claimed_media(state.get('body_text') or ''):return None
    from .troubleshooting import available
    if not available(db):return None
    issue=db.execute('''SELECT i.*,o.sku,o.order_id FROM service_issue i JOIN order_item o
        ON o.id=i.order_item_id AND o.conversation_id=i.conversation_id
        WHERE i.conversation_id=? AND i.is_current=1 AND o.active=1''',(state['conversation_id'],)).fetchone()
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    if (not issue or issue['record_id'] in ('product-issue-power-018','product-issue-power-019')
            or str(selected.get('item_id'))!=str(issue['order_item_id'])
            or selected.get('sku')!=issue['sku'] or selected.get('order_id')!=issue['order_id']):return None
    # Current persisted steps, not a potentially older state snapshot.
    if db.execute("SELECT 1 FROM service_step WHERE issue_id=? AND status IN ('drafted','sent','completed')",(issue['id'],)).fetchone():return None
    from .case_steps import hard_hold
    if hard_hold(db,issue['id']):return None
    from agent.rag.service_knowledge import build_request,search_knowledge
    request=build_request({**state,'service_stage':'troubleshooting'})
    request['template_context']['initial_fault']=True
    result=observe_knowledge_retrieval(search_knowledge)(request,db=db,templates_only=True)
    return {'request':request,'result':result,'issue_id':issue['id']}


def annotate_fallback(result,probe):
    attempt=probe['result'];knowledge=dict(result.get('knowledge_result') or {})
    if attempt.get('template_result'):knowledge['template_result']=attempt['template_result']
    diagnostics={**attempt.get('diagnostics',{}),**knowledge.get('diagnostics',{}),
        'selected_source':'product_issue_summary' if knowledge.get('evidence') else 'none',
        'template_fallback_used':bool(knowledge.get('evidence'))}
    if attempt.get('diagnostics',{}).get('template_fallback_reason'):
        diagnostics['template_fallback_reason']=attempt['diagnostics']['template_fallback_reason']
    knowledge['diagnostics']=diagnostics
    return {**result,'knowledge_request':probe['request'],'knowledge_result':knowledge}
