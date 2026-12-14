"""Read-only intake consumer of the canonical sourced case record."""

import re
from app.config import get_settings

from .human_review import needs_manual_review

from .service_flow import current_customer_text

from .case_fact_extractors import (
    _SUB_INTENT, _QUESTIONS, _LOOSE_CLIP, _TRANSFORMER_MODEL_QUESTION,
    _fact, _customer_text, _clauses, _goal, _counts, _symptom,
    _NUMBER, _NUMBER_WORDS, media_link_order_tokens,
)

KIND = "fault_slot_pilot"

def prepare(db, state):
    """Read a bound canonical record; never extract or consult archived pilot views."""
    from .case_fact_projection import project
    result = {key:value for key,value in state.items() if key != KIND}
    if (not getattr(get_settings(),'service_fault_slot_pilot_enabled',False)
            or state.get('error') or state.get('deferred') or state.get('service_flow_mode') not in ('shadow','enforce')
            or state.get('business_policy_enabled') or state.get('reviewed_fault_media')
            or (state.get('troubleshooting_progress') or {}).get('current') or needs_manual_review(state)):
        return result
    view = project(state)
    if view and (state['case_progress']['facts'].get('issue') or state['case_progress']['facts'].get('media')) and view.get('goal'):
        result[KIND] = view
    return result


def continuation_order_ids(db, state, mode):
    """Deprecated reader alias; canonical preparation belongs before lookup."""
    from .case_fact_projection import bound
    if mode not in ('shadow','enforce') or not bound(state):
        return []
    orders = (state['case_progress']['facts'].get('order_ids') or {}).get('value') or []
    return list(orders) if not state.get('order_ids') else []


def _draft(state, slots, stage, reason, text, field=None, *, question=None):
    goal = slots['goal']['value']
    symptom = slots['symptom']
    service = {
        'status':'ok', 'issue_kind':'fault', 'request_purpose':'troubleshooting' if goal == 'fault_followup' else 'return_refund',
        'missing_slots':[] if symptom else ['issue_description'],
        'knowledge_needs':['product_troubleshooting' if goal == 'fault_followup' else 'return_refund_policy'],
    }
    if symptom:
        service['issue_items'] = [{'issue':symptom['value']}]
    progress = {**slots['progress'], 'stage':stage, 'source_message_id':state.get('message_id'),
                'pending_field':field, 'question':question or _QUESTIONS.get(field)}
    result = {
        **state, KIND:slots, 'intent':'C', 'sub_intent':_SUB_INTENT[goal],
        'service_classification':service, 'service_stage':stage,
        'service_stage_proposal':{'stage':stage,'reason':reason}, 'service_review_reason':reason,
        'service_followup':{'kind':KIND,'customer_reply_required':True,
                            'requires_human_review':stage.startswith('verifying_'), 'intake_progress':progress},
        'reply_draft':f'Dear Customer,\n\n{text}\n\nBest regards,\nLinda\nSUNVIE Support Team',
        'return_plan':None, 'refund_plan':None,
    }
    if stage == 'awaiting_order':
        from .order_intake import decide, render as order_reply

        result = order_reply(result, decide(result, required=True), reason=reason)
        intake = result.get('order_intake') or {}
        result['service_followup'] = {**result.get('service_followup', {}), 'intake_progress': {**progress, 'question': intake.get('question') or progress['question']}}
    return result


def source_diagnostic(state):
    from .fault_rag import eligible, render as retrieve_step

    slots = state[KIND]
    initial = _draft(state, slots, 'troubleshooting', 'slot_pilot_diagnostic', '')
    technical = {**initial, 'service_classification':{
        **initial['service_classification'], 'return_fault_diagnostics': True}}
    if (slots.get('media') or {}).get('state') == 'received':
        statements = state.get('customer_statement_context') or {}
        technical['customer_statement_context'] = {
            **statements, 'attachment_count': statements.get('attachment_count') or 1,
        }
    if not eligible(technical):
        return None
    result = retrieve_step(technical, source_step_only=True)
    evidence = (result.get('knowledge_result') or {}).get('evidence') or []
    if (result.get('service_stage')!='troubleshooting'
            or (result.get('service_stage_proposal') or {}).get('reason')!='rag_verified_source_step'
            or (result.get('citation_check') or {}).get('status')!='ok' or not result.get('reply_draft')
            or not evidence or any(row.get('scope_status')!='verified' or row.get('authority')=='historical_case'
                                   for row in evidence)):
        from .knowledge_state import FIELDS
        return {key:result[key] for key in FIELDS
                if key in result}
    question = re.search(r'Please let us know whether the lights turn on after the reset\.', result['reply_draft'], re.I)
    execution_progress = (initial.get('service_followup') or {}).get('intake_progress') or {}
    if question:
        execution_progress = {**execution_progress, 'pending_field':'diagnostic_result', 'question':question[0]}
    return {**result, KIND:initial[KIND], 'service_classification':initial['service_classification'],
            'service_followup':{**initial['service_followup'], 'intake_progress':execution_progress}}


def _missing_transformer_model(state, slots):
    product = (slots['object'].get('product') or {}).get('value') or ''
    if slots['goal']['value'] != 'replace' or not re.fullmatch(r'transformers?|变压器', product, re.I):
        return False
    facts = (state.get('case_progress') or {}).get('facts') or {}
    if facts.get('reported_sku'):
        return False
    from agent.rag.intake_evidence import verified_transformer_sku
    from .transformer_resolution import transformer_order_item

    order_context = state.get('service_order_context') or {}
    item = order_context.get('selected_item') or {}
    return order_context.get('status') == 'found' and transformer_order_item(item) and not verified_transformer_sku(item)


def _covered_transformer_intake(state, slots, db):
    from .transformer_resolution import render_case_fact_intake
    return render_case_fact_intake(state, slots, db)



def _shared_case_response(state, slots, db):
    """Project the existing reported intake into the single current selector."""
    from .case_progress_action import plan, render as render_case, _safe, _technical_request
    progress = state.get('case_progress') or {}
    goal = (slots.get('goal') or {}).get('value')
    preserving = goal in ('declined', 'on_hold')
    if not preserving and (not _safe(state, progress) or goal not in ('replace', 'refund', 'return')
            or not slots.get('symptom') or slots.get('current_semantics', {}).get('technical_request')
            or (slots.get('media') or {}).get('state') in ('claimed', 'unable')
            or (state.get('service_order_context') or {}).get('status') not in ('found', 'ambiguous')
            or _missing_transformer_model(state, slots)
            or (state.get('troubleshooting_decision') or {}).get('reason') == 'kit_component_identity_required'):
        return None
    # _draft already defines the pilot's normalized goal and fault contract.
    # It does not validate media, establish a diagnosis, or approve execution.
    scoped = {**state, KIND: slots} if preserving else _draft(state, slots, 'evaluating_measures', 'slot_pilot_shared_intake', '')
    statements = state.get('customer_statement_context') or {}
    scoped['customer_statement_context'] = {**statements,
        'pilot_reported_quantities': slots.get('quantity') or {},
        'pilot_reported_checks': slots.get('checks') or [],
        'pilot_media': slots.get('media')}
    selected = plan(scoped, db)
    if selected is None:
        return None
    previous = state.get('workflow_action') or {}
    scoped['workflow_action'] = {'node': 'service_response', 'handler': 'case_progress',
        'reason': 'case_progress_' + selected['action'], 'source': previous.get('source') or 'service_context',
        'source_message_id': state.get('message_id'), 'argument': selected, 'condition': None,
        'selected_in': 'draft_fault_slots'}
    return render_case(scoped, selected)


def _shared_reported_fields(state, slots):
    """Compatibility identity: facts are already projected, never filled here."""
    return slots


def render(state, *, technical_draft=None, db=None):
    """Decide an intake action. Approval and shipment stay with existing owners."""
    if not getattr(get_settings(),'service_fault_slot_pilot_enabled',False) or state.get('service_flow_mode') not in ('shadow','enforce'):
        return state
    from .case_fact_projection import valid_view
    if not valid_view(state):
        return {**state, 'error':'case_facts_projection_stale', 'service_review_reason':'case_facts_projection_stale', 'reply_draft':''}
    slots = state[KIND]
    state = {**state, KIND: slots}
    obj = slots['object']
    order = obj.get('order') or {}
    media = (slots.get('media') or {}).get('state')
    last_field = (slots['progress'].get('last_sent') or {}).get('field')
    initial_report = slots['issue_key'] == state.get('message_id')
    if db is not None and initial_report and not last_field and slots['goal']['value'] == 'replace' and slots['symptom']:
        from .measures_context import reported_replacement_handoff

        if handoff := reported_replacement_handoff(db, state, slots):
            scoped, policy, facts, reason, text = handoff
            result = _draft(scoped, slots, 'verifying_return_policy', reason, text)
            result = {**result, 'service_classification': {**result['service_classification'],
                    'record_id': facts['policy_record_id']}, 'service_followup': {**result['service_followup'],
                    'remedy_handoff': facts}, 'knowledge_result': {**(state.get('knowledge_result') or {}),
                    'policy_evidence': policy}}
            if facts['diagnostic_result'] in ('phone_diagnostics_reported', 'lights_work_with_alternate'):
                from .return_intake import render_return_intake

                result = render_return_intake(result)
                saved = result[KIND]
                result['service_followup'] = {**result.get('service_followup', {}), 'intake_progress': {'stage': result['service_stage']}}
                previous = state.get('workflow_action') or {}
                result['workflow_action'] = {'node': 'service_response', 'handler': 'standard_return',
                    'source': previous.get('source') or 'service_context', 'source_message_id': state.get('message_id'),
                    'reason': result.get('service_review_reason') or reason, 'argument': None,
                    'condition': None, 'selected_in': 'draft_fault_slots'}
            return result
    if shared := _shared_case_response(state, slots, db):
        return shared
    component_model = obj.get('component_model') or {}
    if last_field == 'product' and component_model.get('source_message_id') == state.get('message_id'):
        return _draft(state, slots, 'verifying_return_policy', 'slot_pilot_transformer_model_reported',
                      'Thank you for sharing the transformer model. We’ll check the replacement options for that model against your order.')
    if last_field == 'total_quantity' and 'total_reported' in slots['quantity'] and media == 'received':
        return _draft(state, slots, 'verifying_return_order', 'slot_pilot_quantity_evidence_review',
                      'Thank you for confirming the total number of lights. We’ll review the photos you already provided and follow up if we need to confirm how many lights are affected.')
    if media=='received' and (last_field=='media' or not slots['symptom']):
        if (initial_report and not order and not state.get('order_ids')
                and (state.get('service_order_context') or {}).get('status') in (None, 'not_provided')
                and not (state.get('customer_statement_context') or {}).get('order_document')):
            question = _QUESTIONS['order']
            return _draft(state, slots, 'awaiting_order', 'slot_pilot_order_needed_after_media',
                          f'Thank you for sending the photo or video. We received it. {question}',
                          'order', question=question)
        stage = 'verifying_return_policy' if order.get('state')=='verified' and slots['symptom'] else 'verifying_return_order'
        return _draft(state,slots,stage,'slot_pilot_media_review',
                      'Thank you. We received the photo or video and will review it alongside your request.')
    if not slots['symptom']:
        return _draft(state,slots,'clarifying_issue','slot_pilot_symptom_needed',
                      _QUESTIONS['symptom'],'symptom')
    if (db is not None and technical_draft and initial_report and not last_field and slots['goal']['value'] == 'replace'
            and (intake := _covered_transformer_intake(state, slots, db))):
        return intake
    if (order.get('verification_basis') in ('purchase_receipt', 'purchase_receipt_reported') and not media
            and (order.get('verification_basis') == 'purchase_receipt' or
                 bool((state.get('case_progress') or {}).get('facts', {}).get('mechanical_clip_fault')))):
        if (state.get('case_progress') or {}).get('facts', {}).get('mechanical_clip_fault'):
            issue = 'how the retaining clips fail to hold the bulbs in the affected lights'
        else:
            issue = 'what happens when you try to use the affected item'
        question = f'Could you share a short video showing {issue}?'
        return _draft(state, slots, 'evaluating_measures', 'slot_pilot_receipt_video_needed',
                      f'Thank you for sending the purchase receipt. {question} This will help us review your request.',
                      'media', question=question)
    diagnostic_media_ready = not media or (initial_report and media == 'received')
    if technical_draft and not slots['checks'] and diagnostic_media_ready and not last_field and (
            (obj.get('catalog_product') or {}).get('state')=='verified'
            or (obj.get('item') or {}).get('state')=='verified' or order.get('state')=='verified'):
        result = technical_draft(state)
        if result and result.get('service_stage')=='troubleshooting':
            return result
        if result:
            state = {**state,**result}
            if (result.get('knowledge_result') or {}).get('status') in ('found', 'not_found') and _missing_transformer_model(state, slots):
                return _draft(state, slots, 'clarifying_product', 'slot_pilot_transformer_model_needed',
                              'We’ve located your order. ' + _TRANSFORMER_MODEL_QUESTION,
                              'product', question=_TRANSFORMER_MODEL_QUESTION)
    from .fault_slot_warranty import expired_replacement_reply

    if expiry := expired_replacement_reply(state, slots, db=db):
        warranty = expiry['warranty']
        return _draft({**state, 'product_warranty':warranty, 'warranty_status':warranty['status']},
                      slots, 'verifying_return_policy', 'slot_pilot_warranty_expired', expiry['text'])
    test_note = ''
    video_note = ''
    if last_field == 'diagnostic_result':
        test_note = 'Thank you for testing the lights and letting us know they still do not turn on. '
        if slots.get('current_semantics', {}).get('video_needed_question'):
            video_note = ' We’ll review your test results and let you know if a video would help.'
        if db is not None:
            from .fault_slot_warranty import _case_item, dated_order_warranty

            item = _case_item(state, slots)
            checks = [check for check in slots['checks'] if check.get('source_message_id') == state.get('message_id')
                      and (check.get('value') or {}).get('result') == 'still_failing']
            if item and checks:
                warranty = dated_order_warranty(state, item, db) or {'status': 'unknown'}
                goal = slots['goal']['value']
                purpose = {'replace': 'your replacement request', 'refund': 'your refund request',
                           'return': 'your return request'}.get(goal, 'your after-sales options')
                outcome = _draft({**state, 'product_warranty': warranty, 'warranty_status': warranty['status']},
                                 slots, 'verifying_return_policy', 'slot_pilot_completed_diagnostics_remedy_review',
                                 test_note + f'We’ll use those results and the verified order to review {purpose}.' + video_note)
                followup = outcome['service_followup']
                outcome = {**outcome, 'service_followup': {**followup, 'remedy_handoff': {
                    'order_id': item['order_id'], 'order_item_id': str(item['item_id']), 'sku': item['sku'],
                    'diagnostic_status': 'customer_reported', 'completed_checks': checks, 'diagnostic_result': 'still_failing',
                    'observation_message_id': state.get('message_id'), 'customer_goal': goal,
                    'affected_quantity': (slots['quantity'].get('affected') or {}).get('value'), 'media_status': media,
                    'warranty_status': warranty['status'], 'warranty_version': warranty.get('source_version'),
                    'pending_fields': ['warranty', 'policy'] if warranty['status'] == 'unknown' else ['policy'],
                    'approval_status': 'pending'}}}
                from .return_intake import render_return_intake

                facts = outcome['service_followup']['remedy_handoff']
                result = render_return_intake(outcome)
                # Intake owns the next action. Preserve the observed test and
                # item scope even when its renderer replaces followup metadata.
                followup = result.get('service_followup') or {}
                result = {**result, 'service_followup': {**followup, 'remedy_handoff': {
                    **facts, **(followup.get('remedy_handoff') or {}), 'intake_status': 'completed'}},
                    KIND: outcome[KIND]}
                result['service_followup']['intake_progress']={'stage':result.get('service_stage')}
                return result
    if not order:
        if (state.get('customer_statement_context') or {}).get('order_document') or (
                state.get('service_order_context') or {}).get('status')=='found':
            return _draft(state,slots,'verifying_return_order','slot_pilot_order_evidence_review',
                          test_note + 'We’ll review the order information associated with your request.' + video_note)
        question = _QUESTIONS['order']
        return _draft(state,slots,'awaiting_order','slot_pilot_order_needed',
                      test_note + question + video_note,'order',question=question)
    if order['state']!='verified':
        if (state.get('service_order_context') or {}).get('status')=='ambiguous':
            question = (_QUESTIONS['product'] if order.get('source_field') != 'subject' else
                        'Could you share the model number or listing for the affected item so we can match it to your order?')
            return _draft(state,slots,'clarifying_product','slot_pilot_item_needed',
                          test_note + question + video_note,'product',question=question)
        return _draft(state,slots,'verifying_return_order','slot_pilot_order_review',
                      (test_note or 'Thank you for providing the order number. ')
                      + 'We’ll verify the purchase and review your request.' + video_note)
    if media=='claimed':
        if slots['media'].get('channel')=='link':
            return _draft(state,slots,'verifying_return_policy','slot_pilot_media_access_review',
                          'Thank you for sharing the link. We’ll check whether it can be accessed and follow up if needed.')
        return _draft(state,slots,'verifying_return_policy','slot_pilot_media_access_review',
                      'Thank you for letting us know about the photo or video. We’ll check whether it can be accessed and follow up if needed.')
    if media=='unable':
        return _draft(state,slots,'verifying_return_policy','slot_pilot_media_alternative_review',
                      'Thank you for letting us know. We’ll review the information you’ve already provided and let you know if another way to document the issue would help.')
    if media=='received':
        return _draft(state,slots,'verifying_return_policy','slot_pilot_media_review',
                      'Thank you. We received the photo or video and will review it alongside your request.')
    if slots['goal']['value']=='replace' and 'affected' not in slots['quantity'] and re.search(
            r'\b(?:lights?|fixtures?|bulbs?|lamps?)\b|灯', (obj.get('product') or {}).get('value') or '', re.I):
        return _draft(state,slots,'clarifying_issue','slot_pilot_affected_quantity_needed',
                      test_note + _QUESTIONS['affected_quantity'] + video_note,'affected_quantity')
    if state.get('photo_or_video_needed') is True or last_field=='media':
        return _draft(state,slots,'evaluating_measures','slot_pilot_media_needed',
                      _QUESTIONS['media'],'media')
    return _draft(state,slots,'verifying_return_policy','slot_pilot_remedy_review',
                  (test_note or 'Thank you for the details. ')
                  + 'We’ll review the reported issue and the options for your order.' + video_note)
