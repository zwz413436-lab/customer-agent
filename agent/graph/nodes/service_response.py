import re
"""Safe drafts for enforced prerequisites; review is internal, with no webhook."""

from ..debug_trace import observe_knowledge_retrieval
from ..human_review import apply_review_reply_policy, current_message_review

def _connector_purchase_reply(state):
    from agent.rag.purchase_catalog import render_purchase
    from agent.rag.service_knowledge import build_request, search_knowledge, validate_citations
    from ..customer_statements import _identity_parts

    request = build_request(state)
    result = observe_knowledge_retrieval(search_knowledge)(request)
    purchase = result.get('purchase_result') or {'status': 'catalog_error', 'products': []}
    if result['status'] == 'deadline_exceeded':
        purchase = {'status': 'catalog_error', 'products': []}
    status = purchase['status']
    statements = state.get('customer_statement_context') or {}
    supplied_identity = ([(part['kind'], part['value']) for part in statements.get('identity_supplements', [])]
                         or _identity_parts(state.get('body_text') or '') or [])
    if status == 'needs_identity' and any(not kind.startswith('order') for kind, _ in supplied_identity):
        status = 'connector_caps_unverified'
        purchase = {**purchase, 'status': status}
    evidence = result['evidence']
    message, stage = render_purchase(purchase)
    if status in ('needs_identity', 'needs_version', 'ambiguous'):
        if statements.get('attachment_count'):
            message = 'Thank you for the photo. We’ll check it to identify the connector and verify which parts fit.'
            action = '核对已收到的接线器照片和目录中的兼容型号，再提供已核实的配件链接。'
        else:
            message = ('Could you please share a photo of the wire connector or its model number? '
                       'That will help us check which cap nuts or connectors fit.')
            action = '请客户提供接线器照片或型号，核实兼容配件和在售链接。'
    elif status == 'connector_caps_unverified':
        action = '已取得接线器型号，核对螺帽或整套接线器的兼容性和购买链接。'
    elif status == 'ready':
        action = '使用目录已核实的兼容配件购买链接。'
    else:
        action = '核实兼容配件的在售状态和购买链接。'
    reason = 'connector_purchase_' + status
    name = state.get('customer_name') or 'Customer'
    return {**state, 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'knowledge_request': request, 'knowledge_result': result,
            'citation_check': validate_citations(message, evidence) if evidence else {'status': 'not_required'},
            'suggested_actions_zh': [action], 'refund_plan': None, 'return_plan': None,
            'reply_draft': '' if stage == 'manual_review' else f'Dear {name},\n\n{message}\n\nBest regards,\nLinda\nSUNVIE Support Team'}


def run(state):
    return apply_review_reply_policy(_run_response(state))


def draft_product_question_identity(state):
    """Render an identity step already selected for the current public question."""
    service = state.get('service_classification') or {}
    if service.get('request_purpose') != 'product_question' or service.get('issue_kind') != 'other':
        return None
    proposal = state.get('service_stage_proposal') or {}
    reason = proposal.get('reason')
    messages = {
        'product_identity_order_needed': 'Could you please share your order number?',
        'product_identity_order_lookup': 'We’ll check the order you provided to identify the product.',
        'product_identity_order_selection': 'Could you please confirm which product in the order your question concerns?',
        'public_product_details_needed': 'Could you please share the product model or listing so we can check?',
    }
    if reason == 'product_identity_order_review':
        from ..human_review import internal_review

        return internal_review({**state, 'service_review_reason': reason})
    if reason not in messages:
        return None
    from ..business_action_plan import align_presentation

    name = state.get('customer_name') or 'Customer'
    return align_presentation({
        **state, 'service_stage': proposal['stage'], 'service_review_reason': reason,
        'reply_draft': f'Dear {name},\n\n{messages[reason]}\n\nBest regards,\nLinda\nSUNVIE Support Team',
        'refund_plan': None, 'return_plan': None,
    })


def match_lamp_refund_after_reset(state):
    from ..business_policy import known_orders
    from ..diagnostic_followup import _reported_actions
    from ..service_flow import current_customer_text

    classification = state.get('service_classification') or {}
    product = state.get('service_product_context') or {}
    decision = state.get('business_decision') or {}
    if (decision.get('reason') != 'sop_evidence_requires_review'
            or state.get('intent') != 'C' or state.get('sub_intent') != 'refund_money'
            or classification.get('issue_kind') != 'fault'
            or product.get('status') != 'found' or not product.get('sku')
            or known_orders(state)):
        return None
    body = current_customer_text(state.get('body_text') or '')
    if not re.search(r"\b(?:lamps?|lights?)\b.{0,45}\b(?:dark|not (?:turning on|light up)|won['’]t turn on)\b", body, re.I):
        return None
    reset_reported = re.search(r"\b(?:dark|still (?:does not|won't) work) after (?:a |the )reset\b", body, re.I)
    if not reset_reported and not any(
        action['kind'] in ('factory_reset', 'reset_unspecified') for action in _reported_actions(body)
    ):
        return None

    return product['sku']


def _render_lamp_refund_after_reset(state, sku):
    from ..return_intake import KIND, _LIGHT_FAILURE_RECORD, _product_policy_evidence

    classification = state.get('service_classification') or {}
    policy_state = {**state, 'service_classification': {
        **classification, 'record_id': classification.get('record_id') or _LIGHT_FAILURE_RECORD,
    }}
    evidence = _product_policy_evidence(policy_state, sku)
    reason = 'fault_refund_purchase_verification'
    message = ("Thank you for trying the reset. I'm sorry the light still isn't working. "
               "Could you please share your order number so we can verify the purchase for your refund request?")
    customer = state.get('customer_name') or 'Customer'
    return {
        **state, 'service_stage': 'verifying_return_order', 'service_review_reason': reason,
        'service_stage_proposal': {'stage': 'verifying_return_order', 'reason': reason},
        'service_followup': {'kind': KIND, 'customer_reply_required': True,
                             'policy_match': 'verified' if evidence else 'not_found'},
        'knowledge_result': {'status': 'found' if evidence else 'not_found', 'evidence': evidence},
        'suggested_actions_zh': [
            f'沿用客户已做的重置，按 SKU {sku} 核对退款政策并在收到订单号后核实购买记录。'
            if evidence else f'沿用客户已做的重置，SKU {sku} 未匹配到已审核的退换货措施，人工核实政策。'
        ],
        'reply_draft': f'Dear {customer},\n\n{message}\n\nBest regards,\nLinda\nSUNVIE Support Team',
        'return_plan': None, 'refund_plan': None,
    }


def _run_response(state):
    from ..edges import priority_service_action
    from ..human_review import internal_review

    workflow = state.get('workflow_action') or priority_service_action(state)
    if not workflow:
        return _render_service_stage(state)
    if (workflow.get('node') != 'service_response'
            or workflow.get('source_message_id') != state.get('message_id')
            or state.get('deferred')):
        return internal_review({**state, 'service_review_reason': 'workflow_action_context_changed'})
    handler = workflow.get('handler')
    argument = workflow.get('argument')
    if (review := current_message_review(state)) is not None:
        return {**review, 'intent': review.get('intent') or 'A'}
    if handler == 'case_progress':
        from ..case_progress_action import render
        return render(state, argument)
    if handler == 'sent_case_continuation':
        from ..sent_case_continuation import render
        return render(state, argument)
    if handler == 'current_request_recovery':
        from ..current_request_recovery import recover

        recovered = recover(state)
        recovery = (recovered or {}).get('current_request_recovery') or {}
        if (not recovered or recovery.get('source_message_id') != state.get('message_id')
                or recovery.get('kind') != argument):
            return internal_review({**state, 'service_review_reason': 'current_request_recovery_context_changed'})
        if recovery['action'] == 'reply':
            return recovered
        if recovery['kind'] == 'current_missing_installation_parts':
            from ..rag_remedy_intake import render
            return render(recovered, 'missing_part_return')
        return internal_review({**recovered, 'service_review_reason': 'current_request_recovery_owner_missing'})
    if handler == 'customer_followup_guidance':
        from ..customer_followup_guidance import render
        return render(state, argument)
    if handler == 'after_sales_followup':
        from ..after_sales_followup import render
        return render(state, argument)
    if handler == 'order_intake':
        from ..order_intake import run

        return run(state)
    if handler == 'current_diagnostic_feedback':
        from ..verified_evidence_gap import draft_current_diagnostic_feedback

        feedback = draft_current_diagnostic_feedback(state)
        if feedback and feedback['service_review_reason'] == workflow.get('reason'):
            return feedback
        return internal_review({**state, 'service_review_reason': 'current_diagnostic_feedback_context_changed'})
    if handler == 'sent_diagnostic':
        from ..sent_diagnostic_followup import render
        return render(state, argument)
    if handler == 'customer_intake':
        from ..customer_intake_actions import render
        return render(state, argument)
    if handler == 'remedy_intake':
        from ..rag_remedy_intake import render
        return render(state, argument)
    if handler == 'completed_diagnostics_review':
        from app.db import get_db
        from ..measures_context import build_measures_context, draft_tracked_replacement_review

        db = get_db()
        state = {**state, 'service_measures_context': build_measures_context(db, state)}
        if draft := draft_tracked_replacement_review(db, state):
            return draft
        return internal_review({**state, 'service_review_reason': 'completed_diagnostics_remedy_binding_review'})
    if handler == 'fault_rag':
        from ..fault_rag import render
        return render(state)
    if handler == 'fault_clarification_rag':
        from ..fault_rag import render_clarification
        return render_clarification(state)
    if handler == 'light_out':
        from ..light_out import render
        return render(state, argument)
    if handler == 'lamp_refund_after_reset':
        return _render_lamp_refund_after_reset(state, argument)
    if handler == 'verified_after_sales':
        from ..verified_after_sales import render_verified_after_sales
        return render_verified_after_sales(state, argument)
    if handler == 'provided_order_review':
        return _provided_order_review(state)
    if handler == 'reviewed_fault':
        from ..reviewed_fault_paths import render_reviewed_fault_path
        return render_reviewed_fault_path(state, argument)
    if handler == 'early_diagnostics':
        from ..fault_intake import draft_early_diagnostics
        return draft_early_diagnostics(state, argument)
    if handler == 'remedy_options':
        from ..fault_intake import draft_remedy_options
        return draft_remedy_options(state, argument)
    if handler == 'standard_return':
        from ..return_intake import render_return_intake
        return render_return_intake(state)
    if handler == 'return_review':
        from ..return_policy_review import draft_return_review
        return draft_return_review(state)
    if handler == 'connector_purchase':
        return _connector_purchase_reply(state)
    if handler == 'price_difference':
        return _price_difference_review(state)
    if handler == 'stage_response':
        return _run(state)
    if handler == 'service_stage':
        return _render_service_stage(state, check_priorities=workflow.get('source') != 'service_gate')
    return internal_review({**state, 'service_review_reason': 'workflow_action_requires_review'})


def _price_difference_review(state):
    from ..human_review import internal_review
    from ..return_intake import current_commercial_review

    if current := current_commercial_review(state):
        reason = 'current_' + current + '_request_review'
        action = ('承接当前购买折扣或额度诉求，核实适用商品、优惠和授权。' if current == 'discount'
                  else '承接客户的保修例外申请，核实同案承诺和例外授权。')
        return internal_review({**state, 'service_review_reason': reason, 'suggested_actions_zh': [action]})

    return internal_review({**state, 'service_review_reason': 'price_difference_review',
                            'suggested_actions_zh': ['沿用已有订单，优先人工审核退差价。仅在无法处理差价且客户确认退货时再评估退货。']})


def _provided_order_review(state):
    from ..human_review import internal_review

    return internal_review({**state, 'service_review_reason': 'provided_order_lookup_requires_review',
                            'suggested_actions_zh': ['沿用客户已提供的订单号，人工复核查单失败原因。']})


def _render_service_stage(state, *, check_priorities=True):
    if check_priorities:
        from .. import light_out, transformer_resolution
        from ..return_intake import price_difference_before_return, requests_order_discount_credit
        from ..verified_after_sales import verified_after_sales

        if transformer_resolution.matches(state):
            return transformer_resolution.render(state)
        if reason := light_out.branch(state):
            return light_out.render(state, reason)
        if sku := match_lamp_refund_after_reset(state):
            return _render_lamp_refund_after_reset(state, sku)
        if reviewed := verified_after_sales(state):
            return reviewed
        if price_difference_before_return(state) or requests_order_discount_credit(state):
            return _price_difference_review(state)
        if (state.get('business_decision') or {}).get('reason') == 'provided_order_lookup_requires_review':
            return _provided_order_review(state)
    from ..reviewed_fault_paths import render_reviewed_fault_path, reviewed_fault_path
    if reason := reviewed_fault_path(state):
        return render_reviewed_fault_path(state, reason)
    if (state.get('service_classification') or {}).get('connector_cap_purchase'):
        return _connector_purchase_reply(state)
    from ..fault_intake import draft_early_diagnostics, early_diagnostic_reason
    if reason := early_diagnostic_reason(state):
        return draft_early_diagnostics(state, reason)
    from ..business_policy import enabled, render_response
    from ..fault_intake import (
        clarify_symptom, draft_remedy_options, draft_review, needs_symptom_clarification,
        remedy_options_stage, review_reason,
    )
    options_proposal = remedy_options_stage(state)
    use_options = options_proposal and (not enabled(state)
        or (state.get('business_decision') or {}).get('reason') == options_proposal['reason'])
    if use_options:
        return draft_remedy_options(state, options_proposal)
    from ..return_intake import is_standard_return, render_return_intake
    if is_standard_return(state):
        return render_return_intake(state)
    reason = review_reason(state)
    if reason and (not enabled(state) or (state.get('business_decision') or {}).get('reason') == reason):
        return draft_review(state, reason)
    if needs_symptom_clarification(state) and (not enabled(state)
            or (state.get('business_decision') or {}).get('reason') == 'current_symptom_missing'):
        return clarify_symptom(state)
    from ..return_policy_review import draft_return_review, is_non_fault_return, uses_shadow_return_review
    action = (state.get('business_decision') or {}).get('current_action')
    if uses_shadow_return_review(state) or (
            is_non_fault_return(state) and (not enabled(state) or action in ('REQUEST_ORDER','AFTER_SALES_REVIEW'))):
        return draft_return_review(state)
    policy_response=render_response(state)
    if policy_response is not None:return policy_response
    from ..parts_resend_review import prepare_replacement_sku_review
    replacement_review = prepare_replacement_sku_review(state)
    if replacement_review is not None:
        return replacement_review
    # Only untouched order-bound faults may prefer a new template. Existing
    # source steps, delivery proofs and safety/manual holds keep their route.
    from ..template_priority import initial_template_probe,annotate_fallback
    from agent.app.config import get_settings
    probe=None
    if (getattr(get_settings(),'service_template_manifest_path','')
            and (state.get('troubleshooting_decision') or {}).get('reason') in ('step_ready','knowledge_missing_or_version_changed')):
        from app.db import get_db
        probe=initial_template_probe(get_db(),state)
    if probe:
        selected=(probe['result'].get('template_result') or {}).get('selected')
        if selected:
            from . import reply_drafter
            preview=reply_drafter.run({**state,'knowledge_request':probe['request']},knowledge=probe['result'])
            if preview.get('reply_draft') and preview.get('citation_check',{}).get('status')=='ok':
                # Pending source text is a human-reviewed preview, never an
                # automatically authorized replacement for the tracked plan.
                from app.db import get_db
                from ..troubleshooting import mark_manual_review
                mark_manual_review(get_db(),probe['issue_id'],state['message_id'],'template_draft_requires_review')
                return preview
            probe['result']['diagnostics']['template_fallback_reason']='template_draft_generation_failed'
            probe['result']['template_result']={**probe['result']['template_result'],'status':'draft_failed','selected':None}
            state={**state,'tokens_used':preview.get('tokens_used',state.get('tokens_used',0)),
                'latency_ms':preview.get('latency_ms',state.get('latency_ms',0)),
                'model_diagnostics':{**(state.get('model_diagnostics') or {}),
                    'template_preview':{'reason':preview.get('service_review_reason'),
                        'error':preview.get('error'),'model':preview.get('model_diagnostics') or {}}}}
        return annotate_fallback(_run(state),probe)
    return _run(state)


def _run(state):
    review=current_message_review(state)
    if review is not None:return review
    if identity := draft_product_question_identity(state):
        return identity
    if state.get('service_flow_mode')=='enforce':
        from app.db import get_db
        from ..diagnostic_followup import _claimed_media,finalize_followup
        if _claimed_media(state.get('body_text') or ''):
            reviewed=finalize_followup(state)
            followup=reviewed.get('service_followup') or {}
            if followup.get('kind')=='review_customer_media':
                issue_id=followup.get('source_issue_id')
                if issue_id:
                    from ..troubleshooting import mark_manual_review
                    mark_manual_review(get_db(),issue_id,state['message_id'],'customer_media_requires_review')
                return reviewed
        from ..issue_measures import draft_issue_measures
        drafted=draft_issue_measures(get_db(),state)
        if drafted is not None:return drafted
        if (state.get('service_stage')=='clarifying_issue'
                and (state.get('service_classification') or {}).get('issue_kind')=='fault'):
            from agent.app.config import get_settings
            if getattr(get_settings(),'service_template_manifest_path',''):
                from . import reply_drafter
                return reply_drafter.run(state)
    stage = state.get('service_stage')
    proposal=state.get('service_stage_proposal') or {}
    identity_review=proposal.get('reason')=='product_identity_order_review'
    public_identity=proposal.get('reason')=='product_identity_needed'
    if stage=='clarifying_product' and not state.get('order_ids'):
        stage='awaiting_order'
    decision=state.get('troubleshooting_decision') or {}
    if stage=='evaluating_measures' or decision.get('reason')=='electrical_fault_requires_review':
        from app.db import get_db
        from ..measures_context import build_measures_context, draft_tracked_replacement_review
        db = get_db()
        state={**state,'service_measures_context':build_measures_context(db,state)}
        if stage == 'evaluating_measures' and (draft := draft_tracked_replacement_review(db, state)):
            return draft
    messages = {
        'awaiting_order': 'Could you please share your order number?',
        'clarifying_product': 'Could you please confirm which item in your order has the issue? We will review each affected item separately.',
        'clarifying_issue': 'Could you please describe what is happening with the product so we can identify the appropriate next steps?',
        'resolved': 'Thank you for confirming that the product is now working. Please let us know if you need further assistance.',
    }
    if stage=='clarifying_product' and decision.get('reason')=='kit_component_identity_required':
        clarification=state.get('service_clarification') or decision.get('clarification') or {}
        acknowledgement=('Thank you for letting us know you have already tried a factory reset. '
                         if any(action.get('kind')=='factory_reset' for action in clarification.get('reported_actions',[])) else '')
        messages['clarifying_product']=(acknowledgement+
            'Could you please share the model number from the transformer label and tell us which operating mode is selected? '
            'We have identified your lighting kit and need to confirm the transformer included with it.')
    if public_identity:
        messages['clarifying_product']='Could you please share your order number?'
    if stage=='clarifying_issue' and (state.get('service_classification') or {}).get('issue_kind')=='fault':
        messages['clarifying_issue']=(
            'Could you please describe the specific problem—for example, whether the lights do not turn on, '
            'stay on, or flicker, or whether the display or buttons behave unexpectedly? '
            'Please tell us which mode or conditions the problem occurs in. '
            'If you have already tried troubleshooting, please tell us which steps you tried and what happened afterward.')
    if identity_review:
        messages['manual_review']='We will review the order you provided to identify the correct product and confirm the next steps.'
    reason = proposal.get('reason','') if identity_review else ''
    if stage=='troubleshooting' and decision:
        if decision.get('reason')=='awaiting_step_feedback':
            message='Could you please let us know the result of the step we previously sent? We will use your feedback to determine the next step.'
        elif decision.get('reason')=='awaiting_final_result':
            message='After completing the troubleshooting steps, is the product now working normally?'
        elif decision.get('step'):
            from app.db import get_db
            from ..troubleshooting import mark_drafted, snapshot
            from agent.rag.service_knowledge import build_request,search_knowledge
            request=build_request(state)
            result=observe_knowledge_retrieval(search_knowledge)(request,db=get_db())
            state={**state,'knowledge_request':request,'knowledge_result':result}
            if not result['actionable']:
                from ..troubleshooting import mark_manual_review
                current=(decision.get('progress') or {}).get('current')
                if current:mark_manual_review(get_db(),current['id'],state['message_id'],'knowledge_evidence_unavailable')
                return {**state,'service_stage':'manual_review','service_review_reason':'knowledge_evidence_unavailable',
                        'reply_draft':'Your request requires review by our support team.','refund_plan':None,'return_plan':None}
            step=decision['step']
            # Copy the complete verified instruction; no model can drop a condition
            # or add a promise. Generating this draft is not a delivery event.
            message=step['instruction']+' [1]'
            state={**state,'citation_check':{'status':'ok','cited_numbers':[1],'invalid_numbers':[]}}
            mark_drafted(get_db(),decision['issue_id'],step['step_id'],state['message_id'])
            decision={**decision,'progress':snapshot(get_db(),state['conversation_id'])}
        else:
            message='Your request requires review by our support team.'
            stage='manual_review'
            reason='missing_next_step'
    elif stage not in messages:
        # Neither the reviewed SKU-scoped troubleshooting store nor the policy
        # evaluator is ready yet. Fail closed rather than reuse a legacy advisor.
        reason = (state.get('service_stage_proposal') or {}).get('reason', 'review_required')
        if stage == 'troubleshooting':
            reason = 'verified_troubleshooting_not_connected'
        elif stage == 'evaluating_measures':
            reason = 'policy_evaluator_not_connected'
        stage = 'manual_review'
        message='Thank you for your patience and for helping us check the issue. We will review the available options and help you with the next steps.'
    else:
        message=messages[stage]
    current=(decision.get('progress') or {}).get('current')
    if stage=='manual_review' and current:
        from app.db import get_db
        from ..troubleshooting import mark_manual_review, snapshot
        mark_manual_review(get_db(),current['id'],state['message_id'],reason)
        decision={**decision,'progress':snapshot(get_db(),state['conversation_id'])}
    progress=decision.get('progress') or {}
    # Unmapped counts are historical request rows: the current complaint and
    # repeat messages can both contribute. Only a distinct, pending issue
    # establishes that there is an "other" issue to mention to the customer.
    current_id=(progress.get('current') or {}).get('id')
    other_pending=current_id is not None and any(
        issue.get('id') is not None and str(issue['id'])!=str(current_id)
        and issue.get('status') and issue['status'] not in ('resolved','closed')
        for issue in progress.get('issues') or [])
    if other_pending:
        message+='\n\nWe have also recorded your other reported issues and will address them separately.'
    customer = state.get('customer_name') or 'Customer'
    return {**state, 'service_stage': stage, 'service_review_reason': reason,
            'troubleshooting_decision':decision,'troubleshooting_progress':decision.get('progress',state.get('troubleshooting_progress') or {}),
            'reply_draft': f'Dear {customer},\n\n{message}\n\nBest regards,\nSunvie Lighting After-Sales Team',
            'refund_plan': None, 'return_plan': None}
