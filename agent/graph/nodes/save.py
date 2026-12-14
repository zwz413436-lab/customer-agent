# agent/graph/nodes/save.py
# 落 9 张表: agent_intents + agent_suggestions + refunds / returns / agent_handoffs
# case_group / follow_ups / review_requests 由其他节点独立处理

import json
from ..state import AgentState
from app.db import get_db
from ..return_policy_review import REVIEW_KIND as RETURN_REVIEW_KIND
from ..fault_intake import DIAGNOSTIC_KIND, REVIEW_KIND as FAULT_REVIEW_KIND
from ..human_review import TIMEOUT_ACKNOWLEDGEMENT, apply_review_reply_policy, is_timeout_acknowledgement
from ..latest_inbound import latest_inbound
from ..return_intake import KIND as STANDARD_RETURN_KIND
from ..auto_return_approval import create_approval
from ..parts_resend_review import REVIEW_KIND as PARTS_REVIEW_KIND, SKU_REVIEW_KIND, prepare_parts_resend_review

_INTAKE_REVIEW_KINDS = (RETURN_REVIEW_KIND, FAULT_REVIEW_KIND, PARTS_REVIEW_KIND, SKU_REVIEW_KIND)
_LOCAL_REVIEW_KINDS = (*_INTAKE_REVIEW_KINDS, STANDARD_RETURN_KIND, TIMEOUT_ACKNOWLEDGEMENT,
                       'order_document_received', 'requested_case_photo_received')


def _knowledge_snapshot(state):
    return {key: state.get(key) for key in (
        'rag_status', 'rag_route_diagnostics', 'knowledge_trace', 'workflow_contract')}


def _maybe_write_handoff(state: AgentState, agent_intent_id: int) -> int:
    """D/E/F (或 advisor 校验失败) → 写 agent_handoffs"""
    handoff_reason = state.get('handoff_reason') or state.get('error') and 'llm_error'
    if not handoff_reason:
        return None
    # 如果只是 error 没显式 handoff_reason, 用 llm_error 兜底
    if not state.get('handoff_reason') and state.get('error'):
        handoff_reason = 'llm_error'

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO agent_handoffs
          (conversation_id, agent_intent_id, handoff_reason, urgency,
           suggested_action, deep_link, product_sku, product_series,
           problem_category_code, feishu_response)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            handoff_reason,
            state.get('urgency') or 'normal',
            state.get('error') or '',
            '',
            state.get('product_sku') or '',
            state.get('product_series') or '',
            state.get('problem_category_code') or '',
            state.get('feishu_response') or ''
        )
    )
    return cur.lastrowid


def _ensure_internal_review(state: AgentState, agent_intent_id: int):
    """Idempotent local review queue for both first saves and policy-version reruns."""
    if state.get('handoff_id'):return state['handoff_id']
    from ..business_policy import enabled
    followup = state.get('service_followup') or {}
    financial_review = (followup.get('kind') in (RETURN_REVIEW_KIND,'approved_light_out')
                        and followup.get('financial_review_required') is True)
    if not financial_review and (state.get('service_stage')!='manual_review' or not (
            enabled(state) or state.get('service_flow_mode')=='enforce'
            or followup.get('kind') in (*_LOCAL_REVIEW_KINDS, 'verified_connector_resend') or _internal_only_review(state))):
        return None
    db=get_db()
    reason = (followup.get('financial_review_reason') if financial_review else state.get('service_review_reason')) or 'review_required'
    urgency = state.get('urgency') or 'normal'
    identity = (state['conversation_id'], agent_intent_id, reason)
    cur=db.execute('''INSERT INTO agent_handoffs
        (conversation_id,agent_intent_id,handoff_reason,urgency,suggested_action,product_sku,product_series,problem_category_code)
        SELECT ?,?,'service_review',?,?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM agent_handoffs WHERE conversation_id=? AND agent_intent_id=?
              AND handoff_reason='service_review' AND suggested_action=?)''',
        (state['conversation_id'], agent_intent_id, urgency, reason,
         state.get('product_sku') or '', state.get('product_series') or '', state.get('problem_category_code') or '', *identity))
    if cur.rowcount:
        return cur.lastrowid
    existing = db.execute("""SELECT id FROM agent_handoffs WHERE conversation_id=? AND agent_intent_id=?
        AND handoff_reason='service_review' AND suggested_action=? ORDER BY id DESC LIMIT 1""", identity).fetchone()
    return existing['id'] if existing else None


def _internal_only_review(state):
    followup = state.get('service_followup') or {}
    return (state.get('service_stage') == 'manual_review' and not state.get('deferred')
            and followup.get('requires_human_review') is True
            and followup.get('customer_reply_required') is False)


def _workflow_action_snapshot(state: AgentState) -> dict:
    action = state.get('workflow_action') or {}
    if action.get('source_message_id') != state.get('message_id'):
        return {}
    keys = ('node', 'reason', 'handler', 'source', 'source_message_id', 'condition')
    return {key: action[key] for key in keys if key in action}


def _current_case_reply(state):
    """A reply belongs to one current, fingerprint-bound selected owner."""
    from ..case_progress_action import _fingerprint
    from ..service_flow import current_customer_text
    workflow = state.get('workflow_action') or {}
    decision = state.get('case_progress_action') or {}
    progress = state.get('case_progress') or {}
    mid = state.get('message_id')
    return bool(mid and state.get('reply_draft')
                and workflow.get('source_message_id') == mid and workflow.get('handler') == 'case_progress'
                and workflow.get('argument') == decision and decision.get('source_message_id') == mid
                and progress.get('current_message_id') == mid
                and progress.get('conversation_id') == state.get('conversation_id')
                and progress.get('current_customer_message') == current_customer_text(state.get('body_text') or '')
                and decision.get('progress_sha256') == _fingerprint(progress))


def _maybe_update_suggestion(state: AgentState, agent_intent_id: int) -> int:
    """A/B/F 类: 写 agent_suggestions (A=reply, B=status_answer, F=reply 含 ask_for_order_id action)"""
    intent = state.get('intent')
    from ..business_policy import enabled
    from ..fault_slot_pilot import KIND as FAULT_SLOT_KIND
    slot_reply = (state.get('service_followup') or {}).get('kind') == FAULT_SLOT_KIND and bool(state.get('reply_draft'))
    policy=state.get('business_decision') or {}
    if ((state.get('service_followup') or {}).get('customer_reply_required') is False
            and not state.get('reply_draft')):
        return None
    replacement_reply = (state.get('service_followup') or {}).get('kind') == 'replacement_acknowledgement'
    if _internal_only_review(state) or (policy.get('reason') == 'non_fault_return_policy_review' and not state.get('reply_draft')):
        return None
    replacement_clarification = (intent == 'C' and state.get('sub_intent') == 'replace'
                                 and state.get('service_stage') == 'clarifying_issue'
                                 and state.get('service_review_reason') == 'current_symptom_missing'
                                 and bool(state.get('reply_draft')))
    shadow_order_request = (state.get('service_flow_mode') == 'shadow'
                            and state.get('service_stage') == 'awaiting_order'
                            and (state.get('service_stage_proposal') or {}).get('reason') == 'product_identity_order_needed')
    case_reply = _current_case_reply(state)
    service_response = ((enabled(state) and policy.get('status')=='active'
                         and policy.get('allowed_next_node')=='service_response') or
                        replacement_clarification or replacement_reply or shadow_order_request or slot_reply or case_reply or
                        bool(state.get('order_intake') and state.get('reply_draft')) or
                        (state.get('service_followup') or {}).get('kind') in ('verified_connector_resend','approved_light_out') or
                        (state.get('service_flow_mode') == 'enforce'
                        and state.get('service_stage') not in (None,'','order_status','knowledge_reply'))
                        or is_timeout_acknowledgement(state)
                        or (state.get('service_followup') or {}).get('kind') in
                        (DIAGNOSTIC_KIND, STANDARD_RETURN_KIND, *_INTAKE_REVIEW_KINDS))
    if intent not in ('A', 'B', 'F') and not service_response:
        return None

    if service_response:
        stype = 'reply'
        payload = json.dumps({'draft': state.get('reply_draft') or '',
                              'service_stage': state.get('service_stage'),
                              'review_reason': state.get('service_review_reason') or ''}, ensure_ascii=False)
    elif intent == 'A':
        stype = 'reply'
        payload = state.get('reply_draft') or ''
    elif intent == 'B':
        stype = 'status_answer'
        payload = json.dumps({
            'draft': state.get('reply_draft') or '',
            'order_info': state.get('order_info') or {}
        }, ensure_ascii=False)
    else:  # F: 用 reply 类型, payload 标 action=ask_for_order_id (避免 DB CHECK 冲突)
        stype = 'reply'
        payload = json.dumps({
            'action': 'ask_for_order_id',
            'draft': state.get('reply_draft') or ''
        }, ensure_ascii=False)

    manual_evidence = ((state.get('knowledge_result') or {}).get('diagnostics') or {}).get('selected_source') == 'product_manual'
    if (state.get('shipment_evidence') or replacement_clarification or replacement_reply or shadow_order_request or slot_reply or state.get('manual_reply') or manual_evidence
            or (state.get('service_followup') or {}).get('kind') in (DIAGNOSTIC_KIND, STANDARD_RETURN_KIND, *_INTAKE_REVIEW_KINDS)
            or enabled(state) or state.get('service_flow_mode') == 'enforce' or state.get('image_order_revision', 0) > 0
            or state.get('regenerate_reply') is True):
        try:
            structured = json.loads(payload)
            if not isinstance(structured, dict):
                structured = {'draft': payload}
        except (ValueError, TypeError):
            structured = {'draft': payload}
        structured['service_snapshot'] = state.get('_service_snapshot') or {}
        payload = json.dumps(structured, ensure_ascii=False)

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO agent_suggestions
          (conversation_id, agent_intent_id, suggestion_type, payload,
           problem_category_code, problem_subcategory_code, case_group_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            stype,
            payload,
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id')
        )
    )
    return cur.lastrowid


def _refresh_pending_plan_snapshot(state, agent_intent_id, latest):
    """Refresh advice on a pending review proposal without recreating a transaction.

    Keep the old proposal and its financial identifiers intact for audit. This is
    only a versioned suggestion snapshot, not an approval or financial write.
    """
    policy=state.get('business_decision') or {}
    if policy.get('current_action')!='AFTER_SALES_REVIEW' or latest['suggestion_type'] not in ('refund_plan','return_plan'):
        return state,None
    try:
        payload=json.loads(latest['payload'])
    except (ValueError,TypeError):
        return state,None
    if not isinstance(payload,dict):return state,None
    from ..business_action_plan import align_presentation
    prior=payload.get('service_snapshot') or {}
    state=align_presentation({**state,'suggested_actions_zh':prior.get('suggested_actions_zh') or []})
    snapshot={**state['_service_snapshot'],'business_action_alignment':state['business_action_alignment']}
    state={**state,'_service_snapshot':snapshot}
    updated={**payload,'service_snapshot':snapshot}
    if state.get('reply_draft'):updated['draft']=state['reply_draft']
    db=get_db()
    cur=db.execute('''INSERT INTO agent_suggestions
        (conversation_id,agent_intent_id,suggestion_type,payload,problem_category_code,problem_subcategory_code,case_group_id)
        VALUES(?,?,?,?,?,?,?)''',
        (state['conversation_id'],agent_intent_id,latest['suggestion_type'],json.dumps(updated,ensure_ascii=False),
         state.get('problem_category_code') or '',state.get('problem_subcategory_code') or '',state.get('case_group_id')))
    return state,cur.lastrowid


def _maybe_write_refund(state: AgentState, agent_intent_id: int) -> int:
    """C-退: 写 refunds"""
    from ..business_policy import enabled
    if enabled(state) and not (state.get('business_decision') or {}).get('allow_advisors'):return None
    if state.get('intent') != 'C' or not state.get('refund_plan'):
        return None
    plan = state['refund_plan']
    db = get_db()
    cur = db.execute(
        """
        INSERT INTO refunds
          (conversation_id, agent_intent_id, order_id, refund_method, action_type,
           refund_amount, currency, discount_pct, problem_category_code,
           problem_subcategory_code, case_group_id, damaged_qty, damaged_pct,
           photo_provided, video_provided, warranty_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            (state.get('order_ids') or [''])[0],
            plan.get('refund_method') or 'online',
            plan.get('action_type'),
            plan.get('refund_amount') or 0,
            plan.get('currency') or 'USD',
            plan.get('discount_pct') or 0,
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id'),
            state.get('damaged_qty') or 0,
            state.get('damaged_pct') or 0,
            1 if plan.get('photo_provided') else 0,
            0,
            plan.get('warranty_status') or state.get('warranty_status') or ''
        )
    )

    # 也写 agent_suggestions (refund_plan 类型)
    db.execute(
        """
        INSERT INTO agent_suggestions
          (conversation_id, agent_intent_id, suggestion_type, payload,
           problem_category_code, problem_subcategory_code, case_group_id)
        VALUES (?,?, 'refund_plan', ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            json.dumps({**plan, 'refund_id': cur.lastrowid}, ensure_ascii=False),
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id')
        )
    )
    return cur.lastrowid


def _maybe_write_return(state: AgentState, agent_intent_id: int, *, local_proposal=False) -> int:
    """C-退/换: 写 returns"""
    from ..business_policy import enabled
    if local_proposal:
        from .return_advisor import valid_replacement_proposal
        if not valid_replacement_proposal(state, get_db(), formatted=True):return None
    elif enabled(state) and not (state.get('business_decision') or {}).get('allow_advisors'):return None
    if state.get('intent') != 'C' or not state.get('return_plan'):
        return None
    plan = state['return_plan']
    db = get_db()
    if (state.get('service_followup') or {}).get('kind') == 'replacement_acknowledgement':
        from ..return_pdf_policy import pending_replacement_quantity
        plan = {**plan, **pending_replacement_quantity(db, state, plan)}
    cur = db.execute(
        """
        INSERT INTO returns
          (conversation_id, agent_intent_id, order_id, action_type, return_method, warehouse,
           product_condition, mcf_tracking_number, product_sku, product_name,
           problem_category_code, problem_subcategory_code, case_group_id,
           damaged_qty, damaged_pct, photo_provided, video_provided, warranty_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            ((state['service_order_context']['selected_item']['order_id']) if local_proposal else
             plan['order_id'] if (state.get('service_followup') or {}).get('kind') == 'approved_light_out'
             else (state.get('order_ids') or [''])[0]),
            plan.get('action_type'),
            plan.get('return_method'),
            plan.get('warehouse') or '',
            plan.get('product_condition') or '',
            plan.get('mcf_tracking_number') or '',
            plan.get('product_sku') or '',
            plan.get('product_name') or '',
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id'),
            plan.get('damaged_qty') or 0,
            plan.get('damaged_pct') or 0,
            1 if plan.get('photo_provided') else 0,
            0,
            plan.get('warranty_status') or state.get('warranty_status') or ''
        )
    )

    # 也写 agent_suggestions (return_plan 类型)
    suggestion_cur = db.execute(
        """
        INSERT INTO agent_suggestions
          (conversation_id, agent_intent_id, suggestion_type, payload,
           problem_category_code, problem_subcategory_code, case_group_id)
        VALUES (?,?, 'return_plan', ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            json.dumps({**plan, 'return_id': cur.lastrowid,
                        **({'draft':state['reply_draft'], 'service_snapshot':state['_service_snapshot']}
                           if local_proposal else {})}, ensure_ascii=False),
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id')
        )
    )
    return cur.lastrowid, suggestion_cur.lastrowid  # (return_id, suggestion_id)


def _save_local_proposal(state, agent_intent_id):
    """Version a local review proposal; retries never recreate its transaction."""
    db = get_db()
    proposal_id = state['service_followup']['replacement_proposal']['proposal_id']
    prior = db.execute("""SELECT id,payload,status FROM agent_suggestions
        WHERE agent_intent_id=? AND suggestion_type='return_plan' ORDER BY id DESC""", (agent_intent_id,)).fetchall()
    for row in prior:
        try:
            payload = json.loads(row['payload'])
            seal = payload.get('service_snapshot', {}).get('service_followup', {}).get('replacement_proposal', {})
        except (ValueError, AttributeError):
            continue
        if seal.get('proposal_id') == proposal_id:
            reply = db.execute("SELECT id,status FROM agent_suggestions WHERE id=? AND agent_intent_id=? AND suggestion_type='reply'",
                               (payload.get('reply_suggestion_id'),agent_intent_id)).fetchone()
            reusable = row['status']=='pending' and reply and reply['status']=='pending'
            return {**state, 'agent_intent_id':agent_intent_id, 'return_id':payload.get('return_id'),
                    'suggestion_id':reply['id'] if reusable else None,
                    'reused_suggestion':bool(reusable), 'skipped':True}
    written = _maybe_write_return(state, agent_intent_id, local_proposal=True)
    if written is None:
        from ..human_review import internal_review
        return internal_review({**state, 'service_review_reason':'replacement_proposal_context_changed',
                                'suggestion_id':None})
    return_id, plan_suggestion_id = written
    suggestion_id = _maybe_update_suggestion(state, agent_intent_id)
    if suggestion_id is None:
        raise ValueError('replacement_proposal_reply_missing')
    db.execute("UPDATE agent_suggestions SET payload=json_set(payload,'$.reply_suggestion_id',?) WHERE id=?",
               (suggestion_id,plan_suggestion_id))
    # Never overwrite or withdraw an operator's edit or any processed history.
    db.execute("""UPDATE agent_suggestions SET status='expired' WHERE agent_intent_id=? AND id NOT IN (?,?)
        AND status='pending' AND coalesce(trim(editor_text),'')=''
        AND suggestion_type IN ('reply','status_answer','return_plan')""", (agent_intent_id,suggestion_id,plan_suggestion_id))
    db.execute('UPDATE agent_intents SET intent_detail=? WHERE id=?',
               (json.dumps(state['_service_snapshot'],ensure_ascii=False),agent_intent_id))
    return {**state,'agent_intent_id':agent_intent_id,'return_id':return_id,
            'suggestion_id':suggestion_id,'reused_suggestion':False}


def _expire_local_proposals(state, db):
    """Withdraw stale machine proposals while retaining operator/processed history."""
    pending = db.execute("""SELECT id,payload FROM agent_suggestions WHERE suggestion_type IN ('reply','return_plan')
        AND status='pending' AND coalesce(trim(editor_text),'')=''
        AND agent_intent_id IN (SELECT id FROM agent_intents WHERE conversation_id=? AND message_id=?)""",
        (state['conversation_id'],state['message_id'])).fetchall()
    for row in pending:
        try:
            seal = json.loads(row['payload']).get('service_snapshot', {}).get('service_followup', {}).get('replacement_proposal')
        except (ValueError, AttributeError):
            continue
        if seal:
            db.execute("""UPDATE agent_suggestions SET status='expired' WHERE id=? AND status='pending'
                AND coalesce(trim(editor_text),'')=''""", (row['id'],))


def _check_local_proposal(state, db):
    if not ((state.get('service_followup') or {}).get('replacement_proposal')
            or state.get('service_review_reason') == 'replacement_plan_proposed'):
        return state
    from .return_advisor import replacement_proposal_gap
    gap = replacement_proposal_gap(state, db)
    if gap is None:
        return state
    from ..human_review import internal_review
    _expire_local_proposals(state, db)
    return internal_review({**state, 'service_review_reason':'replacement_proposal_context_changed',
        'service_followup': {**(state.get('service_followup') or {}), 'specific_gaps':[gap]},
        'reply_checks': {'status':'held','rules':['replacement_proposal_context_changed']}})


def _invalid_case_facts(state):
    from ..case_fact_projection import bound, valid_view, canonical_present
    if canonical_present(state):
        if not bound(state) or state.get('fault_slot_pilot') and not valid_view(state):
            return {**state,'error':'case_facts_projection_stale','service_review_reason':'case_facts_projection_stale',
                    'reply_draft':'','suggestion_id':None,'return_plan':None,'refund_plan':None}
    return None


def _prepare_response(state: AgentState, *, record_progress: bool) -> AgentState:
    invalid = _invalid_case_facts(state)
    if invalid is not None:
        return invalid
    from ..knowledge_state import synchronize
    from ..business_policy import enabled, has_current_business_action, save_boundary
    from ..fault_slot_pilot import KIND as FAULT_SLOT_KIND
    from ..human_review import current_message_review
    from ..light_out import KIND as LIGHT_OUT_KIND
    from ..order_request_reply import apply_order_request_reply
    from ..return_address_reply import apply_return_address_reply
    from ..run_budget import BudgetExceeded, check_budget, deadline_fallback
    from ..smalltalk import is_smalltalk

    state = synchronize(state)
    review = current_message_review(state, record_progress=record_progress and not state.get('deferred'))
    if review is not None:
        state = review
    from ..policy_decision import valid as valid_policy_decision
    policy_reply = bool((state.get('service_followup') or {}).get('policy_decision')) and valid_policy_decision(state)
    approved_followup = (state.get('service_followup') or {}).get('kind') in (
        LIGHT_OUT_KIND, 'replacement_shipping_details_received', FAULT_SLOT_KIND,
      ) or bool(state.get('order_intake')) or _current_case_reply(state) or policy_reply
    if (not enabled(state) and not state.get('manual_reply') and not is_timeout_acknowledgement(state)
            and not approved_followup and not is_smalltalk(state)):
        from ..diagnostic_followup import finalize_followup
        state = finalize_followup(state)
    try:
        check_budget()
    except BudgetExceeded:
        state = {**(review if review is not None else deadline_fallback(state)), 'manual_reply': {}}
    planned = not record_progress and has_current_business_action(state)
    if enabled(state):
        local_proposal = False
        if ((state.get('service_followup') or {}).get('replacement_proposal')
                or state.get('service_review_reason') == 'replacement_plan_proposed'):
            from .return_advisor import valid_replacement_proposal
            local_proposal = valid_replacement_proposal(state, get_db())
        if local_proposal:
            # A current, source-bound proposal has no execution permissions.
            # Retain its review presentation without opening the advisor gate.
            from ..business_policy import decide
            decision = decide(state) or {}
            state = {**state, 'business_decision': {**decision, 'current_action':'AFTER_SALES_REVIEW',
                'reason':'replacement_plan_proposed', 'stage':state['service_stage'],
                'allowed_next_node':'service_response', 'allow_advisors':False}}
        else:
            state = save_boundary(state, record_progress=False, use_planned_action=planned)
    state = apply_review_reply_policy(prepare_parts_resend_review(state))
    state = apply_return_address_reply(state)
    if (not planned and state.get('reply_draft')
            and (state.get('service_followup') or {}).get('kind') != FAULT_SLOT_KIND
            and _workflow_action_snapshot(state).get('handler') != 'product_identity'
            and (state.get('service_stage') == 'awaiting_order'
                 or (state.get('business_decision') or {}).get('current_action') == 'REQUEST_ORDER')):
        state = apply_order_request_reply(state)
    return synchronize(state)


def prepare_response(state: AgentState) -> AgentState:
    """Complete the response before the graph's guarded persistence step."""
    invalid = _invalid_case_facts(state)
    if invalid is not None:
        return invalid
    from ..policy_decision import valid as valid_policy_decision
    from ..human_review import internal_review
    if not valid_policy_decision(state):
        return internal_review({**state, 'service_review_reason': 'policy_decision_context_changed'})
    if ((state.get('service_followup') or {}).get('kind') == 'replacement_thanks_no_reply'
            or (state.get('intent') == 'D' and not state.get('error'))):
        return state
    prepared = _prepare_response(state, record_progress=False)
    if prepared.get('reply_draft') and not valid_policy_decision(prepared):
        return internal_review({**prepared, 'service_review_reason': 'policy_decision_context_changed'})
    return {**prepared, 'prepared_response_turn': state.get('message_id')}


def _recheck_prepared_response(state: AgentState) -> AgentState:
    invalid = _invalid_case_facts(state)
    if invalid is not None:
        return invalid
    from ..business_policy import enabled, save_boundary
    from ..human_review import current_message_review
    from ..run_budget import BudgetExceeded, check_budget, deadline_fallback
    from ..policy_decision import valid as valid_policy_decision
    from ..human_review import internal_review

    if not valid_policy_decision(state):
        return internal_review({**state, 'service_review_reason': 'policy_decision_context_changed'})

    if state.get('deferred'):
        return state
    # Current safety reports supersede the prepared response. Record the hold
    # during persistence, after any live-context recheck.
    review = current_message_review(state)
    if review is not None:
        return save_boundary(review, record_progress=False) if enabled(review) else review
    try:
        check_budget()
    except BudgetExceeded:
        review = {**deadline_fallback(state), 'manual_reply': {}}
        if enabled(review):
            review = save_boundary(review, record_progress=False)
        return apply_review_reply_policy(review)
    return state


def _shipment_save(state):
    routed = (state.get('intent') == 'B' or state.get('service_stage') == 'order_status'
              or (state.get('workflow_action') or {}).get('node') == 'order_status')
    return bool(state.get('shipment_evidence') or (routed and (state.get('mail_context') or {}).get('mode') == 'enforce'))


def _shipment_review(state, db):
    from ..human_review import internal_review
    reason = (state.get('service_review_reason') if not state.get('reply_draft') else None) or 'replacement_fulfillment_unverified'
    # Withdraw a machine draft when its evidence or input has changed.
    db.execute("""UPDATE agent_suggestions SET status='expired' WHERE status='pending'
        AND coalesce(trim(editor_text),'')='' AND suggestion_type IN ('reply','status_answer')
        AND agent_intent_id IN (SELECT id FROM agent_intents WHERE conversation_id=? AND message_id=?)""",
        (state['conversation_id'], state['message_id']))
    review = internal_review({**state, 'suggestion_id':None, 'error':reason, 'reused_suggestion':False,
                              'service_review_reason':reason, 'deferred':False,
                              'service_followup':{'kind':'internal_review'}})
    latest = latest_inbound(db, state['conversation_id'])
    if latest and latest['message_id'] == state['message_id']:
        db.execute('''INSERT INTO agent_intents(conversation_id,message_id,intent,error) VALUES(?,?,?,?)
                      ON CONFLICT(conversation_id,message_id) DO NOTHING''',
                   (state['conversation_id'], state['message_id'], 'B', reason))
        intent = db.execute('SELECT id FROM agent_intents WHERE conversation_id=? AND message_id=?',
                            (state['conversation_id'],state['message_id'])).fetchone()
        review['agent_intent_id'] = intent['id']
        review['handoff_id'] = _ensure_internal_review(review, intent['id'])
    return review


def _run_unlocked(state: AgentState, *, prepared: bool = False) -> AgentState:
    """Validate and persist the response, with compatibility for direct saves."""
    from ..business_policy import enabled
    from ..fault_slot_pilot import KIND as FAULT_SLOT_KIND
    from ..light_out import KIND as LIGHT_OUT_KIND

    from ..shipment_context import matches_draft, valid_at_save
    shipment = _shipment_save(state)
    if shipment and not matches_draft(state):
        return _shipment_review(state, get_db())
    state = _recheck_prepared_response(state) if prepared else _prepare_response(state, record_progress=True)
    if shipment and not valid_at_save(state, get_db()):
        return _shipment_review(state, get_db())
    from ..knowledge_state import synchronize
    from ..workflow_contracts import annotate
    state = annotate(synchronize(state))
    db = get_db()
    if state.get('reply_draft'):
        from ..customer_reply import customer_reply,internal_reply_labels
        from ..reply_claims import draft_claim_error
        from ..reply_guard import check_before_save
        from ..return_policy_review import verified_purchase_channel
        channel = verified_purchase_channel(state)
        source_draft = state['reply_draft']
        knowledge = state.get('knowledge_result') or {}
        intake_evidence = knowledge.get('intake_evidence') or []
        preserve_template = (
            state.get('service_review_reason') == 'transformer_warranty_video_requested'
            and any(entry.get('record_id') == 'm2-000069' and entry.get('text') == source_draft
                    for entry in intake_evidence)
        ) or (
            ((state.get('service_stage_proposal') or {}).get('reason') == 'rag_verbatim_template'
             or state.get('service_review_reason') == 'template_draft_requires_review')
            and (knowledge.get('template_result') or {}).get('verbatim_draft') == source_draft
        )
        draft = customer_reply(source_draft, preserve_template_format=preserve_template)
        items = (state.get('service_order_context') or {}).get('items') or []
        original_order_shipped = (state.get('intent') == 'B' and bool(items)
                                  and all(item.get('shipped_at') and item.get('shipped_at_source') for item in items))
        if shipment:
            claim_error = None
        else:
            claim_error = draft_claim_error(draft, channel=channel, original_order_shipped=original_order_shipped)
        state = check_before_save(state, claim_error=claim_error)
        if claim_error and state.get('deferred'):
            return {**state, 'suggestion_id': None, 'reused_suggestion': False}
        if state.get('reply_draft'):
            labels=[*(state.get('internal_reply_labels') or []),*internal_reply_labels(state['reply_draft'])]
            check=state.get('citation_check') or {}
            if check.get('status')=='ok':
                check={**check,'status':'internal_only','source_validation_status':'ok',
                       'evidence_ids':[e.get('evidence_id') for e in (state.get('knowledge_result') or {}).get('evidence',[])]}
            state={**state,'reply_draft':draft,'citation_check':check,'internal_reply_labels':labels}
    if (state.get('reply_checks') or {}).get('status') != 'held':
        from ..shipment_sku_suggestion import add_shipment_sku_suggestion
        state = add_shipment_sku_suggestion(state, db)

    # 写 agent_intents
    if not state.get('intent'):
        # classify 失败 (LLM 偶发 SSL/超时), 用 F 兜底 + error 字段记录
        # 这样 e2e 和监控能查到 (而不是完全无声)
        intent_for_log = 'F'
    else:
        intent_for_log = state['intent']

    # 同步 state, 让下游 _maybe_update_suggestion / _maybe_write_* 看到正确的 intent
    state = {**state, 'intent': intent_for_log}

    detail = {
        'conversation_mode': state.get('conversation_mode', 'service'),
        'order_ids':list(dict.fromkeys(v.strip() for v in state.get('order_ids') or [] if isinstance(v,str) and v.strip())),
        'problem_category_code': state.get('problem_category_code') or '',
        'problem_subcategory_code': state.get('problem_subcategory_code') or '',
        'taxonomy_source': state.get('taxonomy_source'),
        'problem_label_zh': state.get('problem_label_zh'),
        'problem_label_en': state.get('problem_label_en'),
        'keywords': state.get('keywords'),
        'product_sku': state.get('product_sku'),
        'product_series': state.get('product_series'),
        'sub_intent': state.get('sub_intent'),
        'warranty_status': state.get('warranty_status'),
        'order_financial_context': state.get('order_financial_context') or {},
        'is_repeat_case': state.get('is_repeat_case'),
        'damaged_qty': state.get('damaged_qty'),
        'damaged_pct': state.get('damaged_pct'),
        'photo_or_video_needed': state.get('photo_or_video_needed'),
        'rag_route': state.get('rag_route') or {},
        'rag_route_diagnostics': state.get('rag_route_diagnostics') or {},
        'rag_requires_product_identity': bool(state.get('rag_requires_product_identity')),
        'rag_status': state.get('rag_status', 'not_run'),
        'rag_error': state.get('rag_error'),
        'rag_latency_ms': state.get('rag_latency_ms', 0),
        'rag_evidence': state.get('rag_evidence') or [],
        'knowledge_trace': state.get('knowledge_trace') or {},
        'workflow_contract': state.get('workflow_contract') or {},
        'current_request_recovery': state.get('current_request_recovery') or {},
        'service_flow_mode': state.get('service_flow_mode', 'legacy'),
        'workflow_action': _workflow_action_snapshot(state),
        'business_decision': state.get('business_decision') or {},
        'business_action_alignment': state.get('business_action_alignment') or {},
        'service_classification': state.get('service_classification') or {},
        'service_order_context': state.get('service_order_context') or {},
        'service_product_context': state.get('service_product_context') or {},
        'service_stage_proposal': state.get('service_stage_proposal') or {},
        'service_stage': state.get('service_stage') or '',
        'service_review_reason': state.get('service_review_reason') or '',
        'product_warranty': state.get('product_warranty') or {},
        'troubleshooting_progress': state.get('troubleshooting_progress') or {},
        'troubleshooting_decision': state.get('troubleshooting_decision') or {},
        'knowledge_request':state.get('knowledge_request') or {},
        'knowledge_result':state.get('knowledge_result') or {},
        'citation_check':state.get('citation_check') or {},
        'reply_checks':state.get('reply_checks') or {},
        'stage_timings':state.get('stage_timings') or {},
        'model_diagnostics':state.get('model_diagnostics') or {},
        'service_review_revision':state.get('service_review_revision') or 0,
        'image_order_revision':state.get('image_order_revision') or 0,
        'service_measures_context':state.get('service_measures_context') or {},
        'service_followup':state.get('service_followup') or {},
        'order_intake':state.get('order_intake') or {},
        'manual_reply':state.get('manual_reply') or {},
        'service_followup_context':state.get('service_followup_context') or {},
        'customer_statement_context':state.get('customer_statement_context') or {},
        'case_progress':state.get('case_progress') or {},
        'case_progress_action':state.get('case_progress_action') or {},
        'internal_analysis':state.get('internal_analysis') or {},
        'suggested_actions_zh':state.get('suggested_actions_zh') or [],
        'internal_reply_labels':state.get('internal_reply_labels') or [],
    }
    followup = state.get('service_followup') or {}
    if state.get(FAULT_SLOT_KIND) and (followup.get('kind') == FAULT_SLOT_KIND or followup.get('remedy_handoff')):
        detail[FAULT_SLOT_KIND] = state[FAULT_SLOT_KIND]
    if state.get('shipment_evidence'):
        detail['shipment_evidence'] = state['shipment_evidence']
    state = {**state, '_service_snapshot': detail}
    internal_only = _internal_only_review(state)
    replacement_reply = (state.get('service_followup') or {}).get('kind') == 'replacement_acknowledgement'
    if (state.get('service_followup') or {}).get('kind') == LIGHT_OUT_KIND and state.get('return_plan'):
        replacement_reply = True
    draft = state.get('reply_draft')
    silent_replacement = ((state.get('service_followup') or {}).get('customer_reply_required') is False
                          and state.get('service_stage') in ('return_address_received','verifying_replacement_fulfillment'))
    regenerate_failed = (state.get('regenerate_reply') is True and not internal_only and not silent_replacement
                         and (state.get('error') or not isinstance(draft, str) or not draft.strip()))
    shadow_measure = detail['service_measures_context']
    if shadow_measure.get('mode') != 'shadow':
        shadow_measure = {}
    if regenerate_failed and not shadow_measure:
        return {**state, 'suggestion_id': None, 'reused_suggestion': False,
                'error': state.get('error') or 'empty_draft'}
    # 幂等: UNIQUE(conversation_id, message_id) 已存在则跳过
    existing = db.execute(
        "SELECT id FROM agent_intents WHERE conversation_id=? AND message_id=?",
        (state['conversation_id'], state['message_id'])
    ).fetchone()
    local_proposal = False
    if ((state.get('service_followup') or {}).get('replacement_proposal')
            or state.get('service_review_reason') == 'replacement_plan_proposed'):
        from .return_advisor import valid_replacement_proposal
        local_proposal = valid_replacement_proposal(state, db, formatted=True)
    if existing:
        if local_proposal:
            return _save_local_proposal(state, existing['id'])
        if shadow_measure:
            db.execute("""
                UPDATE agent_intents SET intent_detail=json_set(intent_detail, '$.service_measures_context', json(?))
                WHERE id=? AND json_valid(intent_detail)
            """, (json.dumps(shadow_measure, ensure_ascii=False), existing['id']))
        if regenerate_failed:
            return {**state, 'agent_intent_id': existing['id'], 'suggestion_id': None,
                    'reused_suggestion': False, 'error': state.get('error') or 'empty_draft'}
        if internal_only or enabled(state) or (state.get('service_followup') or {}).get('kind') in _LOCAL_REVIEW_KINDS:
            state={**state,'handoff_id':_ensure_internal_review(state,existing['id'])}
        if internal_only:
            if state.get('reply_checks', {}).get('status') == 'held':
                db.execute("""UPDATE agent_suggestions SET status='expired'
                    WHERE agent_intent_id=? AND status='pending' AND suggestion_type IN ('reply','status_answer')
                      AND coalesce(trim(editor_text),'')=''""", (existing['id'],))
            else:
                preserve_plan = replacement_reply and bool(state.get('return_plan'))
                if preserve_plan and not db.execute('SELECT 1 FROM returns WHERE agent_intent_id=?', (existing['id'],)).fetchone():
                    _maybe_write_return(state,existing['id'])
                db.execute("""UPDATE agent_suggestions SET status='expired' WHERE agent_intent_id=? AND status='pending'
                              AND (?=0 OR suggestion_type<>'return_plan')""", (existing['id'], int(preserve_plan)))
            db.execute("UPDATE agent_intents SET intent=?, intent_detail=? WHERE id=?",
                       (intent_for_log, json.dumps(detail, ensure_ascii=False), existing['id']))
            return {**state,'agent_intent_id':existing['id'],'suggestion_id':None,'reused_suggestion':False}
        if state.get('regenerate_reply') is True:
            if replacement_reply and not db.execute('SELECT 1 FROM returns WHERE agent_intent_id=?', (existing['id'],)).fetchone():
                _maybe_write_return(state,existing['id'])
            suggestion_id=_maybe_update_suggestion(state,existing['id'])
            if suggestion_id:
                answered_manual = (state.get('manual_reply', {}).get('status') == 'answered'
                                   and detail['service_stage'] == 'knowledge_reply')
                regenerated_reply = not state.get('error') and state.get('regenerate_reply') is True
                if regenerated_reply or answered_manual or is_timeout_acknowledgement(state) or detail['service_review_reason'] in (
                        'reply_fallback_clarification', 'original_question_missing', 'replacement_received_working',
                        'replacement_shipping_details_received', 'replacement_progress', 'review_required'):
                    source = detail['service_classification']
                    verified_continuation = (
                        (detail['sub_intent'] == 'resend_part' and source.get('resend_basis') == 'packaging_omission')
                        or (detail['sub_intent'] == 'return_item'
                            and source.get('return_basis') == 'verified_purchase_followup')
                    )
                    if intent_for_log == 'C' and verified_continuation:
                        db.execute('UPDATE agent_intents SET intent=?,intent_detail=?,error=? WHERE id=?',
                                   (intent_for_log,json.dumps(detail,ensure_ascii=False),'',existing['id']))
                    else:
                        db.execute('UPDATE agent_intents SET intent_detail=?,error=? WHERE id=?',
                                   (json.dumps(detail,ensure_ascii=False),'',existing['id']))
                types="('reply','status_answer','refund_plan','return_plan')" if enabled(state) and not replacement_reply else "('reply','status_answer')"
                db.execute("UPDATE agent_suggestions SET status='expired' WHERE agent_intent_id=? AND id<>? AND status='pending' AND suggestion_type IN "+types,
                           (existing['id'],suggestion_id))
            return {**state,'agent_intent_id':existing['id'],'suggestion_id':suggestion_id,
                    'reused_suggestion':False}
        # 已分类过, 返空 (不重复落)
        revision = state.get('service_review_revision') or 0
        review_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_review'").fetchone()
        latest = db.execute('SELECT id,payload,status,suggestion_type,editor_text FROM agent_suggestions WHERE agent_intent_id=? ORDER BY id DESC LIMIT 1', (existing['id'],)).fetchone()
        selection = db.execute("SELECT max(id) FROM service_review WHERE conversation_id=? AND action='select_issue'", (state['conversation_id'],)).fetchone()[0] if review_table else 0
        previous_revision = 0
        previous_image_revision = 0
        if latest:
            try:
                previous_revision = json.loads(latest['payload']).get('service_snapshot', {}).get('service_review_revision', 0)
                previous_image_revision = json.loads(latest['payload']).get('service_snapshot', {}).get('image_order_revision', 0)
            except (ValueError, AttributeError):
                pass
        if enabled(state) and latest and latest['status']=='pending':
            try:
                prior_policy=json.loads(latest['payload']).get('service_snapshot',{}).get('business_decision',{})
            except (ValueError,AttributeError):
                prior_policy={}
            if prior_policy!=(state.get('business_decision') or {}):
                suggestion_id=_maybe_update_suggestion(state,existing['id'])
                if suggestion_id is None:
                    state,suggestion_id=_refresh_pending_plan_snapshot(state,existing['id'],latest)
                if suggestion_id:
                    db.execute("UPDATE agent_suggestions SET status='expired' WHERE agent_intent_id=? AND id<>? AND status='pending' AND suggestion_type IN ('reply','status_answer','refund_plan','return_plan')",
                               (existing['id'],suggestion_id))
                return {**state,'agent_intent_id':existing['id'],'suggestion_id':suggestion_id,'reused_suggestion':False}
        image_changed = (state.get('image_order_revision') or 0) > previous_image_revision
        if (state.get('service_flow_mode') == 'enforce' and revision == selection and revision > previous_revision) or image_changed:
            suggestion_id = _maybe_update_suggestion(state, existing['id'])
            return {**state, 'agent_intent_id': existing['id'], 'suggestion_id': suggestion_id}
        reusable = False
        if (latest and latest['status']=='pending' and latest['suggestion_type'] in ('reply','status_answer')
                and revision==(selection or 0)==previous_revision
                and (state.get('image_order_revision') or 0)==previous_image_revision):
            draft=latest['payload']
            structured = {}
            try:
                structured=json.loads(draft)
                draft=(structured.get('draft') or structured.get('reply_text') or '') if isinstance(structured,dict) else ''
            except (ValueError,TypeError):
                pass
            draft=latest['editor_text'] or draft
            reusable=isinstance(draft,str) and bool(draft.strip())
        if reusable:
            previous_snapshot = structured.get('service_snapshot') if isinstance(structured, dict) else None
            previous = previous_snapshot.get('shipment_evidence') if isinstance(previous_snapshot, dict) else None
            if (not shipment and (state.get('mail_context') or {}).get('mode') == 'enforce'
                    and (latest['suggestion_type'] == 'status_answer' or previous)):
                reusable = False
        if reusable and shipment:
            from ..shipment_context import pending_reply_action
            current = state.get('shipment_evidence')
            action = pending_reply_action(previous,current,draft)
            if action == 'hold' or (action == 'replace' and latest['editor_text']):
                return _shipment_review(state, db)
            if action == 'replace':
                # The earlier worker's receipt cannot authorize reuse. Only the
                # current node's separately queried, transaction-checked draft is inserted.
                suggestion_id = _maybe_update_suggestion(state, existing['id'])
                if suggestion_id is None:
                    return _shipment_review(state, db)
                db.execute("""UPDATE agent_suggestions SET status='expired' WHERE id=? AND status='pending'
                              AND coalesce(trim(editor_text),'')=''""", (latest['id'],))
                db.execute('UPDATE agent_intents SET intent_detail=? WHERE id=?',
                           (json.dumps(detail,ensure_ascii=False), existing['id']))
                return {**state, 'agent_intent_id':existing['id'], 'suggestion_id':suggestion_id,
                        'reused_suggestion':False}
            if previous != current:
                db.execute("UPDATE agent_suggestions SET payload=json_set(payload,'$.service_snapshot.shipment_evidence',json(?)) WHERE id=?",
                           (json.dumps(current), latest['id']))
        if reusable:
            from ..image_order_gate import image_order_revision
            has_mail=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='emails'").fetchone()
            current_mail=latest_inbound(db,state['conversation_id']) if has_mail else None
            reusable=bool(current_mail and current_mail['message_id']==state['message_id']
                          and image_order_revision(db,state['conversation_id'])==(state.get('image_order_revision') or 0))
        return {**state, 'agent_intent_id': existing['id'], 'skipped': True,
                'suggestion_id':latest['id'] if reusable else None,'reused_suggestion':reusable}

    cur = db.execute(
        """
        INSERT INTO agent_intents
          (conversation_id, message_id, intent, confidence, urgency, intent_detail,
           problem_category_code, problem_subcategory_code, tokens_used, latency_ms,
           raw_response, error)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            state['message_id'],
            intent_for_log,
            state.get('confidence') or 0,
            state.get('urgency') or 'normal',
            json.dumps(detail, ensure_ascii=False),
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('tokens_used') or 0,
            state.get('latency_ms') or 0,
            '',
            state.get('error') or ''  # advisor 校验失败也存
        )
    )
    agent_intent_id = cur.lastrowid
    if local_proposal:
        return _save_local_proposal(state, agent_intent_id)
    if regenerate_failed:
        return {**state, 'agent_intent_id': agent_intent_id, 'suggestion_id': None,
                'reused_suggestion': False, 'error': state.get('error') or 'empty_draft'}

    # 写各分支结果
    return_result = _maybe_write_return(state, agent_intent_id) if replacement_reply else None
    suggestion_id = _maybe_update_suggestion(state, agent_intent_id)
    refund_result = _maybe_write_refund(state, agent_intent_id)
    if not replacement_reply:
        return_result = _maybe_write_return(state, agent_intent_id)
    # handoff 由 feishu_handoff 节点自己写 (避免重复写, 也让飞书结果落地)
    # This helper never notifies Feishu or modifies existing financial records.
    handoff_id = _ensure_internal_review(state, agent_intent_id)

    # refund_result: int | None (返 return_id)
    # return_result: tuple (return_id, suggestion_id) | None
    refund_id = refund_result if isinstance(refund_result, int) else None

    if return_result is None:
        return_id = None
        return_suggestion_id = None
    else:
        return_id, return_suggestion_id = return_result

    # 用 return 路径的 suggestion_id 优先 (refund 也有但语义重复)
    if return_suggestion_id and not replacement_reply:
        suggestion_id = return_suggestion_id

    return {
        **state,
        'agent_intent_id': agent_intent_id,
        'suggestion_id': suggestion_id,
        'refund_id': refund_id,
        'return_id': return_id,
        'handoff_id': handoff_id,
    }


def _save_marketing(state: AgentState) -> AgentState:
    db = get_db()
    conversation_id, message_id = state['conversation_id'], state['message_id']
    result = {**state, 'suggestion_id': None, 'reply_draft': '', 'sub_intent': None}
    db.execute('SAVEPOINT marketing_close')
    try:
        # Take the writer lock before checking the latest inbound message.
        db.execute('UPDATE conversations SET status=status WHERE conversation_id=?', (conversation_id,))
        latest = latest_inbound(db, conversation_id)
        if latest and latest['message_id'] == message_id:
            controls = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_runtime_controls'"
            ).fetchone()
            setting = db.execute(
                "SELECT enabled FROM agent_runtime_controls WHERE name='marketing_auto_close'"
            ).fetchone() if controls else None
            from ..marketing_review import confirmed
            from ..service_flow import safe_confidence
            confidence = safe_confidence(state.get('confidence'))
            auto_close = bool(setting and setting[0] == 1
                              and confidence >= 0.90
                              and confirmed(state))
            stage = 'marketing_closed' if auto_close else 'marketing_no_action'
            detail = json.dumps({
                **_knowledge_snapshot(state),
                'problem_label_zh': '营销意图', 'service_stage': stage,
                'service_classification': state.get('service_classification') or {},
                'workflow_action': _workflow_action_snapshot(state),
            }, ensure_ascii=False)
            intent_id = db.execute("""
                INSERT INTO agent_intents
                    (conversation_id, message_id, intent, confidence, intent_detail, tokens_used, latency_ms)
                VALUES (?, ?, 'D', ?, ?, ?, ?)
                ON CONFLICT(conversation_id, message_id) DO UPDATE SET
                    intent=excluded.intent, confidence=excluded.confidence,
                    intent_detail=excluded.intent_detail, tokens_used=excluded.tokens_used,
                    latency_ms=excluded.latency_ms, urgency='normal', error='',
                    problem_category_code='', problem_subcategory_code=''
                RETURNING id
            """, (conversation_id, message_id, confidence, detail,
                  state.get('tokens_used', 0), state.get('latency_ms', 0))).fetchone()[0]
            if auto_close:
                db.execute("""
                    UPDATE agent_suggestions SET status='expired'
                    WHERE conversation_id=? AND status='pending'
                """, (conversation_id,))
                db.execute("""
                    UPDATE conversations
                    SET status='已关闭', updated_at=strftime('%Y-%m-%dT%H:%M:%S+08:00','now','+8 hours')
                    WHERE conversation_id=?
                """, (conversation_id,))
            result.update(agent_intent_id=intent_id, service_stage=stage, skipped=True)
        else:
            result.update(error='stale_marketing_classification', skipped=True)
        db.execute('RELEASE SAVEPOINT marketing_close')
        return result
    except Exception:
        db.execute('ROLLBACK TO SAVEPOINT marketing_close')
        db.execute('RELEASE SAVEPOINT marketing_close')
        raise


def _save_replacement_thanks(state):
    db = get_db()
    cid, mid = state['conversation_id'], state['message_id']
    db.execute('SAVEPOINT replacement_thanks_save')
    try:
        db.execute('UPDATE conversations SET status=status WHERE conversation_id=?', (cid,))
        from ..after_sales_followup import replacement_thanks
        latest = latest_inbound(db, cid)
        if not latest or latest['message_id'] != mid or not replacement_thanks(state, db):
            result = {**state, 'suggestion_id': None, 'deferred': True,
                      'error': 'replacement_thanks_context_changed'}
        else:
            detail = json.dumps({**_knowledge_snapshot(state), 'service_stage':'no_reply',
                'service_review_reason':'replacement_thanks_no_reply',
                'service_followup':state.get('service_followup') or {},
                'workflow_action':_workflow_action_snapshot(state),
                'service_classification':state.get('service_classification') or {}}, ensure_ascii=False)
            intent_id = db.execute("""
                INSERT INTO agent_intents(conversation_id,message_id,intent,confidence,intent_detail)
                VALUES (?,?,'A',?,?)
                ON CONFLICT(conversation_id,message_id) DO UPDATE SET
                  intent='A',intent_detail=excluded.intent_detail,error=''
                RETURNING id
            """, (cid,mid,state.get('confidence',0),detail)).fetchone()[0]
            db.execute("UPDATE agent_suggestions SET status='expired' WHERE conversation_id=? AND status='pending'", (cid,))
            result = {**state,'agent_intent_id':intent_id,'suggestion_id':None,
                      'reply_draft':'','return_plan':None,'refund_plan':None,'skipped':True}
        db.execute('RELEASE SAVEPOINT replacement_thanks_save')
        return result
    except Exception:
        db.execute('ROLLBACK TO SAVEPOINT replacement_thanks_save')
        db.execute('RELEASE SAVEPOINT replacement_thanks_save')
        raise


def run(state: AgentState) -> AgentState:
    """Serialize OCR-aware saves across manual/resume calls and recheck context."""
    invalid = _invalid_case_facts(state)
    if invalid is not None:
        return invalid
    local_proposal = bool((state.get('service_followup') or {}).get('replacement_proposal')
                          or state.get('service_review_reason') == 'replacement_plan_proposed')
    from ..policy_decision import valid as valid_policy_decision
    from ..human_review import internal_review
    if not valid_policy_decision(state):
        state = internal_review({**state, 'service_review_reason': 'policy_decision_context_changed'})
    from ..knowledge_state import synchronize
    from ..workflow_contracts import annotate
    state = annotate(synchronize(state))
    prepared_turn = state.get('prepared_response_turn')
    prepared = bool(prepared_turn and prepared_turn == state.get('message_id'))
    if prepared_turn:
        state = {**state, 'prepared_response_turn': None}
    shipment = _shipment_save(state)
    from ..shipment_context import original_still_current
    source_current = not shipment or original_still_current(state)
    if not shipment and (state.get('service_followup') or {}).get('kind') == 'replacement_thanks_no_reply':
        return _save_replacement_thanks(state)
    if not shipment and state.get('intent') == 'D' and not state.get('error'):
        return _save_marketing(state)
    if (not _shipment_save(state) and not state.get('image_order_revision')
            and state.get('regenerate_reply') is not True and not local_proposal):
        return create_approval(_run_unlocked(state, prepared=prepared))
    from ..image_order_gate import image_order_revision
    db = get_db()
    db.execute('SAVEPOINT image_order_context_save')
    try:
        # Acquire SQLite's writer lock before reading the latest saved revision.
        # This also works when the caller already owns an outer transaction.
        db.execute('UPDATE agent_intents SET id=id WHERE conversation_id=? AND message_id=?',
                   (state['conversation_id'], state['message_id']))
        latest = latest_inbound(db,state['conversation_id'])
        has_review = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_review'").fetchone()
        selection = db.execute("SELECT coalesce(max(id),0) FROM service_review WHERE conversation_id=? AND action='select_issue'",
                               (state['conversation_id'],)).fetchone()[0] if has_review else 0
        changed = (image_order_revision(db, state['conversation_id']) != (state.get('image_order_revision') or 0)
                   or not latest or latest['message_id'] != state['message_id']
                   or selection != (state.get('service_review_revision') or 0))
        if shipment and (changed or not source_current):
            result = _shipment_review(state, db)
        elif changed:
            if (state.get('service_followup') or {}).get('replacement_proposal'):
                _expire_local_proposals(state, db)
            result = {**state, 'suggestion_id': None, 'deferred': True, 'reply_draft': '',
                      'refund_plan': None, 'return_plan': None, 'service_stage': 'manual_review',
                      'error': 'image_order_context_changed'}
            from ..business_policy import enabled,save_boundary
            if enabled(result):
                result=save_boundary({**result,'service_review_reason':'image_order_context_changed'})
        else:
            result = _run_unlocked(_check_local_proposal(state, db), prepared=prepared)
        db.execute('RELEASE SAVEPOINT image_order_context_save')
        return result if shipment or db.in_transaction else create_approval(result)
    except Exception:
        db.execute('ROLLBACK TO SAVEPOINT image_order_context_save')
        db.execute('RELEASE SAVEPOINT image_order_context_save')
        raise
