"""Evidence-only technical fault path, with business/safety holds preserved."""

import re


_ENTER_CONTROL = re.compile(
    r'\b(?:hold(?:ing)?|press(?:ing)?(?:\s+and\s+hold)?)(?:\s+down)?\s+(?:the\s+)?'
    r'["“‘\'\[]?Enter\b', re.I,
)


def verified_transformer_outage(state):
    """Fast route for affirmative transformer outages with a grounded model."""
    from agent.rag.retrieval_context import build_retrieval_context
    from agent.rag.symptom_normalization import normalize_symptoms
    from agent.rag.fault_intake_fields import replacement_requested
    from .service_flow import current_customer_text, current_transaction_request

    text = current_customer_text(state.get('body_text') or '')
    if (state.get('service_flow_mode') not in ('shadow', 'enforce') or current_transaction_request(text)
            or replacement_requested(text) or not re.search(r'\b(?:transformer|timers?)\b|变压器', text, re.I)
            or re.search(r'\b(?:breaker|GFCI|smoke|sparks?|burning|refund|warranty|replacement)\b|跳闸|冒烟|退款|换货', text, re.I)):
        return None
    symptoms = normalize_symptoms(text)
    tags = set(symptoms['tags'])
    blank_screen = ('display_blank' in tags and
                    (state.get('service_order_context') or {}).get('status') == 'found')
    if symptoms['resolved_observations'] or not (tags & {'lights_off', 'no_power_to_lights'} or blank_screen):
        return None
    service = {'status': 'ok', 'issue_kind': 'fault', 'request_purpose': 'troubleshooting',
               'knowledge_needs': ['product_troubleshooting'], 'missing_slots': []}
    classified = {**state, 'intent': 'A', 'sub_intent': None, 'service_classification': service}
    context = build_retrieval_context(text, classified)
    if not re.fullmatch(r'LVT-[A-Z0-9-]+', context['product'].get('sku') or '', re.I) or context['conflicts']:
        return None
    return classified if eligible(classified) else None


def run_verified_outage(state):
    from .human_review import internal_review

    classified = verified_transformer_outage(state)
    if classified is None:
        return internal_review({**state, 'service_review_reason': 'rag_outage_context_changed'})
    return render(classified, source_step_only=True)


def _verified_reset_step(text, evidence):
    if re.search(r'\b(?:reset|restored factory settings|factory reset)\b', text, re.I):
        return None
    for index, row in enumerate(evidence, 1):
        if row.get('scope_status') != 'verified' or row.get('authority') not in ('approved_reference', 'product_issue_measures'):
            continue
        source = row.get('supported_quote') or ''
        if re.search(r'\bhold(?:ing)?(?: down)? the ["“]?Enter["”]? key for 3 (?:to|[-–]) 5 seconds to restore factory settings\b', source, re.I):
            number = row.get('citation_number', index)
            return f'Please hold down the Enter key for 3 to 5 seconds to restore factory settings [{number}].'
    return None


def _scoped_controller_evidence(query, routing, template, evidence):
    from agent.rag.product_identity import reported_power, resolve_identity
    from agent.rag.retrieval_context import build_retrieval_context

    candidates = [row for row in evidence if row.get('scope_status') == 'verified'
                  and _controller_action(row.get('supported_quote') or '')]
    if not candidates:
        return []
    context = build_retrieval_context(query, routing)
    product = context['product']
    identity = resolve_identity(query, product)
    sku = identity['sku']
    if (context['conflicts'] or not sku or product.get('identity_source') in
            ('same_conversation_synced_snapshot_retrieval_only', 'conversation_order_component')):
        return []
    model = identity.get('model')
    if identity.get('parent_sku'):
        matching_models = [part.get('model') for part in identity['components'] if part['sku'] == sku]
    else:
        matching_models = [product.get('model')]
    actual_power = identity['specs'].get('power_w')
    stated_power = reported_power(query)
    if ((model and model.upper() not in {m.upper() for m in (sku, *matching_models) if m})
            or (stated_power is not None and actual_power is not None and stated_power != float(actual_power))):
        return []

    record_id = template.get('record_id')
    for_model = template.get('scope_kind') == 'explicit_sku' and sku in (template.get('sku_ids') or [])
    # An approved general record's verified scope allows retrieval. Operating a
    # control requires approval for the affected model itself.
    return [row for row in candidates
            if ((for_model and record_id and row.get('authority') == 'approved_reference'
                 and row.get('source_type') == 'customer_template'
                 and (row.get('locator') or {}).get('record_id') == record_id)
                or (row.get('authority') == 'product_issue_measures'
                    and (row.get('locator') or {}).get('sku') == sku))]


def _verified_media_step(state, evidence):
    from .service_flow import current_customer_text

    body = current_customer_text(state.get('body_text') or '')
    statements = state.get('customer_statement_context') or {}
    if (statements.get('attachment_count') or state.get('attachments') or re.search(
            r'\b(?:attach(?:ed|ing)|sent|included|here is)\b[^.!?\n]{0,30}\b(?:photos?|pictures?|video)\b'
            r'|\b(?:photos?|pictures?|video)\s+(?:is|are)?\s*attached\b', body, re.I)):
        return None
    for index, row in enumerate(evidence, 1):
        if (row.get('scope_status'), row.get('authority'), row.get('source_type')) != (
                'verified', 'approved_reference', 'customer_template'):
            continue
        source = row.get('supported_quote') or ''
        if re.match(r'^(?:Also,\s+)?could you share (?:some )?photos or a short video showing the current condition\?', source, re.I):
            number = row.get('citation_number', index)
            return f'Could you share some photos or a short video showing the current condition [{number}]?'
    return None


def persisted_hold(state):
    from agent.app.config import get_settings
    if not getattr(get_settings(),'service_fault_rag_enabled',False):return False
    if (state.get('service_classification') or {}).get('issue_kind')!='fault':return False
    current=(state.get('troubleshooting_progress') or {}).get('current') or {}
    if current.get('status') in ('manual_review','resolved','closed') or current.get('record_id')=='product-issue-power-019':return True
    if current.get('record_id')=='product-issue-power-018':
        from .builtin_breaker import breaker_kind
        return breaker_kind(state,current)!='builtin'
    return False

def eligible(state, *, symptom_clarification=False):
    from agent.app.config import get_settings
    from .human_review import needs_manual_review
    from .service_flow import propose_stage,requires_order
    if not getattr(get_settings(),'service_fault_rag_enabled',False):return False
    service=state.get('service_classification') or {}
    if (state.get('error') or state.get('deferred') or state.get('intent') not in ('A','C')
            or service.get('status')!='ok' or service.get('issue_kind')!='fault'
            or service.get('customer_feedback') in ('working','refused','unable')
            or ('issue_description' in service.get('missing_slots',[]) and not symptom_clarification)
            or needs_manual_review(state)):
        return False
    # A fault mentioned in a warranty/return request is not itself permission
    # to replace the current policy/transaction workflow with technical checks.
    if service.get('request_purpose')!='troubleshooting' and service.get('return_fault_diagnostics') is not True:
        return False
    from .transformer_resolution import matches
    from .fault_intake import remedy_options_stage
    if matches(state) or remedy_options_stage(state):return False
    if persisted_hold(state):return False
    decision=state.get('business_decision') or {}
    if decision.get('current_action') in ('HANDOFF_HUMAN','REQUEST_ORDER','APPROVE_REFUND','APPROVE_REPLACEMENT'):
        return False
    stage=(state.get('troubleshooting_decision') or {}).get('stage') or state.get('service_stage')
    if stage in ('resolved','evaluating_measures','closed'):return False
    proposal=state.get('service_stage_proposal') or propose_stage(state)
    if proposal.get('stage') in ('resolved','evaluating_measures','closed'):return False
    if requires_order(state) and proposal.get('stage') in ('awaiting_order','clarifying_product','manual_review'):
        from .service_flow import current_transaction_request
        from agent.rag.retrieval_context import build_retrieval_context

        text = state.get('body_text') or ''
        technical_only = (service.get('request_purpose') == 'troubleshooting'
                          and proposal.get('stage') == 'awaiting_order'
                          and not current_transaction_request(text)
                          and bool(build_retrieval_context(text, state)['product'].get('sku')))
        if not technical_only:
            return False
    return service.get('request_purpose')=='troubleshooting' or proposal.get('stage') in ('troubleshooting','knowledge_reply')


def clarification_eligible(state):
    """Search for the next observation only when this turn identifies the affected part."""
    from .fault_intake import clarification_observation, needs_symptom_clarification
    from .service_flow import current_transaction_request

    service = state.get('service_classification') or {}
    followup = state.get('service_followup') or {}
    body = state.get('body_text') or ''
    return (state.get('intent') == 'A' and state.get('service_flow_mode') in ('shadow', 'enforce')
            and service.get('request_purpose') == 'troubleshooting'
            and 'issue_description' in service.get('missing_slots', [])
            and not followup.get('requires_human_review') and not current_transaction_request(body)
            and needs_symptom_clarification(state) and bool(clarification_observation(body)[0])
            and not (state.get('troubleshooting_progress') or {}).get('current')
            and eligible(state, symptom_clarification=True))


def _clarification_source_question(component, evidence):
    for index, row in enumerate(evidence, 1):
        if (row.get('scope_status') != 'verified' or not row.get('source_available')
                or row.get('completeness') != 'complete' or row.get('authority') not in
                ('approved_reference', 'product_issue_measures', 'product_documentation', 'verified_product_manual')):
            continue
        for sentence in re.split(r'(?<=[.!?。！？])\s+|\n+', row.get('supported_quote') or ''):
            if re.search(r"\b(?:not|never|avoid|don['’]t|uncover|disconnect)\b", sentence, re.I):
                continue
            number = row.get('citation_number', index)
            if (component == 'photocell' and re.search(r'\bauto(?:matic)? mode\b', sentence, re.I)
                    and re.search(r'\bcover (?:the |your )?(?:photocell|(?:light|photo) sensor)\b', sentence, re.I)
                    and re.search(r'\b(?:turn on|light up|illuminate)\b', sentence, re.I)):
                return f'If you’ve already covered the photocell in automatic mode, did the lights turn on [{number}]?'
            if (component == 'remote' and re.search(r'\bpress(?:ing)? (?:a |any |the )?button\b', sentence, re.I)
                    and re.search(r'\bremote\b', sentence, re.I)
                    and re.search(r'\bindicator(?: light)? (?:will |should )?flash(?:es)? red\b', sentence, re.I)):
                return (f'When you press a button on the remote, does its indicator flash red [{number}], '
                        'and do the lights respond?')
    return ''


def render_clarification(state):
    """Keep an observation question when a narrow search cannot support a more useful one."""
    from agent.rag.service_knowledge import build_request, search_knowledge, validate_citations
    from .debug_trace import observe_knowledge_retrieval
    from .fault_intake import clarification_observation, clarify_symptom
    from .run_budget import remaining_seconds

    fallback = clarify_symptom(state)
    if not clarification_eligible(state):
        return fallback
    component, quote = clarification_observation(state.get('body_text') or '')
    request = build_request({**state, 'body_text': quote, 'service_stage': 'troubleshooting'},
                            deadline_ms=min(7000, int(remaining_seconds(60) * 1000)))
    request['plan_context'] = {}
    result = observe_knowledge_retrieval(search_knowledge)(request, rewrite_enabled=False)
    status = result['status'] if result['status'] in ('found', 'not_found') else 'failed'
    from .template_turn import execution_evidence
    evidence = execution_evidence(result, state.get('body_text') or '')
    diagnostics = result.get('diagnostics') or {}
    reason = 'rag_clarification_lookup_failed' if status == 'failed' else 'rag_clarification_no_applicable_evidence'
    draft, citation, used = fallback['reply_draft'], {}, []
    if status == 'found' and (question := _clarification_source_question(component, evidence)):
        candidate = clarify_symptom(state, source_question=question)['reply_draft']
        check = validate_citations(candidate, evidence)
        if check['status'] == 'ok':
            draft, citation = candidate, check
            reason = 'rag_clarification_source_question'
            used = [row for i, row in enumerate(evidence, 1)
                    if row.get('citation_number', i) in citation['cited_numbers']]
    return {**fallback, 'reply_draft': draft, 'service_review_reason': reason,
            'service_stage_proposal': {**fallback['service_stage_proposal'], 'reason': reason},
            'knowledge_request': request, 'knowledge_result': result, 'citation_check': citation,
            'rag_status': status, 'rag_route': diagnostics.get('rag_route', {}),
            'rag_route_diagnostics': diagnostics, 'rag_evidence': used}


def refresh_progress(state,db):
    """Read past delivery/completion and holds; never generate a SQL next step."""
    from .troubleshooting import available,snapshot
    from .human_review import internal_review
    if not available(db):return state
    progress=snapshot(db,state['conversation_id']);current=progress.get('current') or {}
    updated={**state,'troubleshooting_progress':progress}
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    mismatch=current and selected.get('item_id') and str(selected['item_id'])!=str(current.get('order_item_id'))
    hold=False
    if current.get('id'):
        from .case_steps import hard_hold
        hold=bool(hard_hold(db,current['id']))
    if mismatch or hold or not eligible(updated):
        return internal_review({**updated,'service_review_reason':'review_required',
            'model_diagnostics':{**(state.get('model_diagnostics') or {}),'rag_progress':{'hold':hold,'item_mismatch':bool(mismatch)}}})
    return updated


def _timer_model_clarification(state):
    from agent.rag.product_identity import resolve_identity
    from agent.rag.retrieval_context import build_retrieval_context
    from .service_flow import current_customer_text, current_transaction_request

    text = ' '.join(current_customer_text(state.get('body_text') or '').split())
    if (not re.search(r'\btimer\b[^.!?]{0,40}\bstopped working\b', text, re.I)
            or not re.search(r'\bnone of the (?:auto|automatic) or hours work\b', text, re.I)
            or not re.search(r'\bonly works? (?:in|on) (?:the )?["“]?ON["”]? setting\b', text, re.I)
            or current_transaction_request(text) or not eligible(state)
            or (state.get('troubleshooting_progress') or {}).get('current')):
        return None
    product = build_retrieval_context(text, state)['product']
    identity = resolve_identity(text, product)
    if identity.get('model') or (identity.get('sku') or '').startswith('LVT-'):
        return None
    from .verified_evidence_gap import _reply

    return _reply(state, 'clarifying_product', 'timer_controller_model_needed',
        'Thanks for checking the settings. You’ve confirmed that ON works, while the automatic and timed settings do not. '
        'Could you share the model number printed on the timer or transformer label?')


def render(state, *, source_step_only=False):
    from agent.rag.service_knowledge import build_request,search_knowledge,format_evidence,validate_citations
    from .human_review import internal_review
    from .order_request_reply import current_technical_question, draft_missing_fault_order
    from .run_budget import remaining_seconds
    from .verified_evidence_gap import draft as evidence_gap_draft, draft_reported_transformer_manual
    if not source_step_only and current_technical_question(state):
        return _render_product_question(state)
    request=build_request({**state,'service_stage':'troubleshooting'},deadline_ms=min(12000,int(remaining_seconds(60)*1000)))
    request['plan_context']={}
    request['knowledge_scope']='product_specific'
    request['knowledge_needs']=['product_troubleshooting']
    routing=request.setdefault('routing_context',{})
    routing.setdefault('service_classification',{}).update(status='ok',request_purpose='troubleshooting',issue_kind='fault')
    from agent.app.config import get_settings
    settings = get_settings()
    compact_model = settings.intent_local_compact_model
    used_compact = bool(compact_model and (state.get('model_diagnostics') or {}).get('classify', {}).get('model') == compact_model)
    result=search_knowledge(request, rewrite_enabled=False) if source_step_only or used_compact else search_knowledge(request)
    result.setdefault('diagnostics',{})['troubleshooting_backend']='rag'
    prepared={**state,'knowledge_request':request,'knowledge_result':result,'refund_plan':None,'return_plan':None}
    if not source_step_only:
        from .verified_evidence_gap import draft_after_fault_lookup

        if next_action := draft_after_fault_lookup(prepared):
            return next_action
    if result.get('status')!='found' or not result.get('evidence'):
        if result.get('status') == 'not_found':
            if reviewed_manual := draft_reported_transformer_manual(prepared):
                return reviewed_manual
            if clarification := _timer_model_clarification(prepared):
                return clarification
            if recovery := evidence_gap_draft(prepared):
                return recovery
            if order_reply := draft_missing_fault_order(prepared, 'fault_knowledge_unavailable_request_order'):
                return order_reply
        return internal_review({**prepared,'service_review_reason':'rag_no_usable_knowledge','reply_draft':''})
    previous=((state.get('troubleshooting_progress') or {}).get('current') or {}).get('steps') or []
    if any(step.get('status') in ('drafted','sent','completed') for step in previous):
        return internal_review({**prepared,'service_review_reason':'rag_existing_steps_require_review','reply_draft':''})
    from .template_turn import execution_evidence
    evidence = execution_evidence(result, state.get('body_text') or '')
    context = format_evidence({**result, 'evidence': evidence})
    from agent.rag.kit_troubleshooting import draft_step
    from .diagnostic_followup import _claimed_media
    from .service_flow import current_customer_text

    body = state.get('body_text') or ''
    query = current_customer_text(body)
    kit_step = None
    if (result.get('template_result') or {}).get('selection_reason') == 'verified_kit_transformer_outage':
        kit_step = draft_step(evidence, media_present=bool(
            (state.get('customer_statement_context') or {}).get('attachment_count') or state.get('attachments')
            or _claimed_media(query)))
        if kit_step and _controller_identity_unconfirmed(state):
            order_reply = draft_missing_fault_order(prepared, 'fault_model_step_requires_order')
            if order_reply:
                return order_reply
            return internal_review({**prepared,'service_review_reason':'rag_model_step_unverified','reply_draft':''})
    if not source_step_only and _unconfirmed_controller_steps(state, evidence):
        order_reply = draft_missing_fault_order({**prepared, 'rag_context': context}, 'fault_model_step_requires_order')
        if order_reply:
            return order_reply
    template = result.get('template_result') or {}
    template_draft = template.get('verbatim_draft')
    control_in_template = _controller_action(template_draft or '')
    enter_in_template = bool(template_draft and _ENTER_CONTROL.search(template_draft))
    selected_template = template.get('selected') or {}
    control_evidence = _scoped_controller_evidence(query, routing, selected_template, evidence) if (
        source_step_only or used_compact or control_in_template) else []
    template_control_verified = any(
        row.get('source_type') == 'customer_template'
        and (row.get('locator') or {}).get('record_id') == selected_template.get('record_id')
        for row in control_evidence
    )
    if control_in_template and not template_control_verified:
        if not source_step_only:
            order_reply = draft_missing_fault_order(prepared, 'fault_model_step_requires_order')
            if order_reply:
                return order_reply
            return internal_review({**prepared,'service_review_reason':'rag_model_step_unverified','reply_draft':''})
        template_draft = None
    if template_draft and (not enter_in_template or not source_step_only):
        return {**prepared, 'service_stage': 'troubleshooting', 'service_review_reason': '',
                'service_stage_proposal': {'stage': 'troubleshooting', 'reason': 'rag_verbatim_template'},
                'rag_context': context, 'reply_draft': template_draft}
    reset = _verified_reset_step(body, control_evidence) if source_step_only or used_compact else None
    clarification = _verified_media_step(state, evidence) if used_compact and not source_step_only and not reset else None
    step = kit_step or (f'{reset} Please let us know whether the lights turn on after the reset.' if reset else clarification)
    if clarification and not kit_step and not source_step_only:
        if order_reply := draft_missing_fault_order(prepared, 'fault_media_intake_product_identity_needed'):
            return order_reply
    if source_step_only or step:
        if step is None:
            return internal_review({**prepared, 'service_review_reason': 'rag_source_step_unverified', 'reply_draft': ''})
        draft = f'Dear Customer,\n\n{step}\n\nBest regards,\nLinda'
        check = validate_citations(draft, evidence)
        if check['status'] != 'ok':
            return internal_review({**prepared, 'service_review_reason': 'rag_reply_requires_review', 'citation_check': check})
        return {**prepared, 'service_stage': 'troubleshooting', 'service_review_reason': '',
                'service_stage_proposal': {'stage': 'troubleshooting', 'reason': 'rag_verified_source_step'},
                'rag_context': context, 'reply_draft': draft, 'citation_check': check}
    if recovery := evidence_gap_draft(prepared):
        return recovery
    if not source_step_only:
        if order_reply := draft_missing_fault_order(prepared, 'fault_no_applicable_draft_request_order'):
            return order_reply
    return internal_review({**prepared, 'service_review_reason': 'rag_no_verbatim_fault_draft', 'reply_draft': ''})


def _render_product_question(state):
    from agent.rag.service_knowledge import build_request, search_knowledge
    from .human_review import internal_review
    from .order_request_reply import _REPORTED_MODEL
    from .run_budget import remaining_seconds
    from .service_flow import current_customer_text
    from .verified_evidence_gap import _reply

    body = current_customer_text(state.get('body_text') or '')
    subject_models = _REPORTED_MODEL.findall(state.get('subject') or '')
    lookup_text = '\n'.join([*dict.fromkeys(subject_models), body])
    classification = {**state['service_classification'], 'request_purpose': 'product_question',
                      'issue_kind': 'other', 'record_id': ''}
    prepared = {**state, 'service_classification': classification, 'service_stage': 'knowledge_reply',
                'refund_plan': None, 'return_plan': None}
    request = build_request({**prepared, 'body_text': lookup_text},
                            deadline_ms=min(12000, int(remaining_seconds(60) * 1000)))
    result = search_knowledge(request, rewrite_enabled=False)
    prepared.update(knowledge_request=request, knowledge_result=result)
    if manual := _reported_timer_programs(prepared, lookup_text):
        return manual
    product = state.get('service_product_context') or {}
    if (result.get('status') == 'not_found' and product.get('status') != 'found'
            and not _REPORTED_MODEL.search(lookup_text)
            and re.search(r'\b(?:led(?: light(?:ing)?)?|light(?:ing)?) source\b', body, re.I)
            and re.search(r'\b(?:swap|chang\w*|replac\w*)\b', body, re.I)):
        return _reply(prepared, 'clarifying_product', 'fixture_light_source_model_needed',
                      'Could you share the model number on the fixture label? '
                      'That will help us check whether its light source can be changed.')
    return internal_review({**prepared, 'service_review_reason': 'product_question_requires_verified_answer'})


def _reported_timer_programs(state, query):
    from .order_request_reply import _REPORTED_MODEL
    from .verified_evidence_gap import _PRINTED_TRANSFORMER_MODELS, _manual_quote, _reply

    model_ids = {model.upper() for model in _REPORTED_MODEL.findall(query)}
    if (len(model_ids) != 1 or not re.search(r'\b(?:program\w*|schedul\w*)\b', query, re.I)
            or not re.search(r'\b(?:dusk|dawn)\b', query, re.I)):
        return None
    model = next(iter(model_ids))
    sku = _PRINTED_TRANSFORMER_MODELS.get(model)
    product = state.get('service_product_context') or {}
    order = state.get('service_order_context') or {}
    if (not sku or any(context.get('status') in ('ambiguous', 'conflict') for context in (product, order))
            or any(value and value != sku for value in (product.get('sku'), (order.get('selected_item') or {}).get('sku')))):
        return None
    passages = (
        (9, r'the landscape lights will automatically turn on at dusk and turn off at dawn\.'),
        (10, r'the landscape light will automatically turn on at dusk and turn off at the set time\.'),
        (11, r'the landscape lights will turn on and off at the time you set\.'),
    )
    evidence = [_manual_quote(sku, page, passage, cover_model=model) for page, passage in passages]
    if not all(evidence):
        return None
    message = (f'The {model} manual describes a dusk-to-dawn mode [1], dusk to a set shutoff time [2], '
               'and a mode with a set on time and off time [3]. '
               'The manual does not confirm the combined evening and early-morning schedule you described.')
    if re.search(r'\b(?:channels?|outputs?)\b', query, re.I):
        message += ' It also does not confirm separate settings for the two outputs.'
    return _reply(state, 'knowledge_reply', 'verified_transformer_timer_modes', message, evidence=evidence)


_CONTROLLER_STEP = re.compile(
    r'\b(?:press(?:ing)?|hold(?:ing)?)(?: down)?\b[^.!?\n]{0,38}\b(?:key|button)\b'
    r'|\bset\b[^.!?\n]{0,50}\bmode to\b', re.I)


def _controller_action(text):
    return bool(_CONTROLLER_STEP.search(text) or _ENTER_CONTROL.search(text))


def _unconfirmed_controller_steps(state, evidence):
    if not evidence or not all(_controller_action(row.get('supported_quote') or '') for row in evidence):
        return False
    return _controller_identity_unconfirmed(state)


def _controller_identity_unconfirmed(state):
    from agent.rag.retrieval_context import build_retrieval_context
    from .service_flow import current_customer_text

    context = build_retrieval_context(current_customer_text(state.get('body_text') or ''), state)
    source = context['product'].get('identity_source')
    slots = (state.get('service_classification') or {}).get('missing_slots') or []
    return (not context['product'].get('sku') or bool(context.get('conflicts'))
            or source in ('same_conversation_synced_snapshot_retrieval_only', 'conversation_order_component')
            or bool({'product', 'product_identity', 'product_sku', 'product_model'} & set(slots)))
