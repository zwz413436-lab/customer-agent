"""Scoped knowledge and evidence collection; never remedy authorization.

Only the current customer report and the shared, delivery-verified case snapshot
are consumed here. Technical advice requires an applicable existing source.
"""
import re

from .case_progress_action import _fingerprint, _safe


_REDIRECT = re.compile(
    r'\b(?:instead|cancel|refund|chargeback|return label|send back|different (?:order|product)|'
    r'(?:want|like|need) to (?:buy|purchase)|(?:where|how)\b[^.!?\n]{0,35}(?:buy|purchase)|do not send|don.t send|'
    r'please (?:wait|pause|hold|stop)|'
    r'(?:please )?(?:wait|pause|hold|stop)\b[^.!?\n]{0,45}(?:proceed|send|ship|continu|process)\w*|'
    r'(?:how|where|when|what)\b[^.!?\n]{0,50}(?:pay|payment)|'
    r'(?:send|share|provide|need|want)\b[^.!?\n]{0,45}(?:manual|instructions?))\b', re.I)
_STAKES = re.compile(r'\bstakes?\s+(?:keep\s+breaking|have\s+broken|broke|are\s+broken)\b', re.I)
_WATTS = re.compile(r'\b(\d+(?:\.\d+)?)\s*(?:w|watts?)\b', re.I)


def _base(state, action, missing, sources):
    progress = state['case_progress']
    return {'owner': 'case_progress_knowledge', 'source_message_id': state.get('message_id'),
            'progress_sha256': _fingerprint(progress), 'financial_execution_authorized': False,
            'action': action, 'missing_fields': missing, 'source_refs': sources,
            'remaining_authorization_gaps': ['evidence_collection_does_not_authorize_remedy']}


def _current_ref(state):
    return {'source_message_id': state.get('message_id'), 'verification': 'customer_reported',
            'quote': state['case_progress']['current_customer_message']}


def _asserted_observation(text, pattern):
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        match = pattern.search(clause)
        if not match:
            continue
        if not re.search(r'\b(?:if|unless|whether|hypothetical|did not|didn.t|never|no|not)\b', clause[:match.start()], re.I):
            return True
    return False


def _wrong_item(state, text, service):
    # The typed label alone cannot supply a customer observation.
    wrong = re.search(r'\b(?:wrong (?:item|part|product)|not the (?:sensor|photocell)|'
                      r'(?:received|sent|got)\b[^.!?\n]{0,65}\b(?:instead of|rather than))\b', text, re.I)
    if not wrong or not _asserted_observation(text, re.compile(re.escape(wrong[0]), re.I)) or service.get('issue_kind') not in (None, 'wrong_item'):
        return None
    media = _asserted_observation(text, re.compile(r'\b(?:photos?|pictures?|images?)\b[^.!?\n]{0,90}\b(?:attached|included|sent)\b|'
                           r'\b(?:attached|included|sent)\b[^.!?\n]{0,90}\b(?:photos?|pictures?|images?)\b', re.I))
    if re.search(r'\b(?:photos?|pictures?|images?)\b[^.!?\n]{0,35}\bnot\b[^.!?\n]{0,20}\b(?:attached|included|sent)\b', text, re.I):
        media = False
    attachments = [item for item in state['case_progress'].get('events') or []
                   if item.get('kind') == 'current_attachment_present']
    # Unreviewed attachments may already contain any requested view. Review
    # before asking again; availability does not prove the depicted contents.
    missing = [] if media or attachments else ['wrong_item_photo', 'packaging_photo', 'shipping_label_photo']
    return _base(state, 'wrong_item_evidence', missing, [_current_ref(state), *attachments])


def _stake_damage(state, text, service):
    if not _asserted_observation(text, _STAKES) or service.get('issue_kind') not in (None, 'fault', 'missing_part'):
        return None
    missing = []
    if not re.search(r'\b(?:\d+|one|two|three|four|five|all)\s+(?:of (?:the |my )?)?(?:ground )?stakes?\b', text, re.I):
        missing.append('affected_stake_quantity')
    if not re.search(r'\b(?:removed|remove|removable|stuck|lodged)\b[^.!?\n]{0,65}\b(?:pieces?|parts?|stakes?)\b|'
                     r'\b(?:pieces?|parts?)\b[^.!?\n]{0,65}\b(?:removed|removable|stuck|lodged)\b', text, re.I):
        missing.append('broken_piece_removable')
    if not re.search(r'\b(?:stakes? alone|only (?:the )?stakes?)\b[^.!?\n]{0,65}\b(?:solve|fix|enough|help|sufficient)\b|'
                     r'\b(?:solve|fix)\b[^.!?\n]{0,65}\b(?:stakes? alone|only (?:the )?stakes?)\b', text, re.I):
        missing.append('stake_only_resolution')
    return _base(state, 'stake_damage_evidence', missing, [_current_ref(state)])


def _load_plan(state, text):
    if not (re.search(r'\b(?:will|plan|going to)\b[^.!?\n]{0,80}\b(?:disconnect|reduce|remove|lower)\b', text, re.I)
            and (values := list(_WATTS.finditer(text)))):
        return None
    # Acknowledgement must retain an explicit, delivered numeric conclusion.
    for sent in reversed(state['case_progress'].get('sent_history') or []):
        quote = sent.get('quote') or ''
        if sent.get('verification') != 'delivered_support_message' or not sent.get('delivery_proof'):
            continue
        if not re.search(r'\b(?:load|maximum|capacity|80\s*%)\b', quote, re.I):
            continue
        value = values[-1]
        if any(float(old[1]) == float(value[1]) for old in _WATTS.finditer(quote)):
            return {**_base(state, 'acknowledge_load_plan', [], [_current_ref(state), sent]),
                    'reported_load': value[0], 'remaining_authorization_gaps': ['technical_load_suitability_not_approved']}
    # A received-product report and a concrete future load change can still be
    # acknowledged as the customer's plan without endorsing a technical limit.
    if re.search(r'\b(?:already )?received\b[^.!?\n]{0,65}\b(?:\d+\s*w|transformer|model)\b', text, re.I):
        return {**_base(state, 'acknowledge_load_plan', [], [_current_ref(state)]),
                'reported_load': values[-1][0],
                'remaining_authorization_gaps': ['load_limit_not_verified_in_current_scope']}
    return None


def _scoped_order_item(state, text, family):
    """Narrow existing synchronized items by an explicit family and power."""
    from .nodes.service_context import order_item_selection

    context = state.get('service_order_context') or {}
    if context.get('status') == 'found':
        return context.get('selected_item') or {}
    if context.get('status') != 'ambiguous' or not re.search(r'\b' + family + r'\b', text, re.I):
        return {}
    items = context.get('items') or []
    if family == 'remote':
        narrowed = [item for item in items if re.match(r'^(?:YSRC|YLRC|YMRC)-', str(item.get('sku') or ''), re.I)
                    or re.search(r'\bremote\b', ' '.join(str(value or '') for value in (
                        item.get('name'), (item.get('product') or {}).get('name_en'),
                        (item.get('product') or {}).get('component_type'))), re.I)]
    else:
        powers = {float(match[1]) for match in _WATTS.finditer(text)}
        if len(powers) != 1:
            return {}
        narrowed = [item for item in items if str(item.get('sku') or '').startswith('LVT-')
                    and {float(match[1]) for match in _WATTS.finditer(str(item.get('sku')))} == powers]
    # Keep the established selector's ambiguity behavior after deterministic
    # family filtering. Two 300W transformers still require clarification.
    selected = order_item_selection(narrowed, text)
    return selected.get('selected_item') or {} if selected.get('status') == 'found' else {}


def _read_manual(sku, page, pattern):
    from .verified_evidence_gap import _manual_quote
    from agent.rag.request_runtime import record_source_execution

    record_source_execution('product_manual', True, 'sql_catalog_and_local_pdf_lookup_started')
    evidence = _manual_quote(sku, page, pattern)
    record_source_execution('product_manual', True, 'verified' if evidence else 'not_found_or_unverified')
    return evidence


def _transformer_manual(state, text, service):
    from .verified_evidence_gap import _reported_reset_attempt

    item = _scoped_order_item(state, text, 'transformer')
    reported_sku = (state['case_progress'].get('slots') or {}).get('sku', {}).get('value')
    if (item.get('sku') != 'LVT-MH2Z-300W'
            or (reported_sku and reported_sku != item['sku'])
            or service.get('issue_kind') != 'fault' or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or (state.get('troubleshooting_progress') or {}).get('current')
            or _reported_reset_attempt(text) or any('reset' in str(check.get('kind')) for check in state['case_progress'].get('checks') or [])
            or not re.search(r'\btransformer\b', text, re.I)
            or not re.search(r'\b(?:led|display|stops?|working)\b', text, re.I)):
        return None
    evidence = _read_manual(item['sku'], 12,
        r'(?:If you want to restore|To restore) the transformer to factory settings, press and hold the "ENTER" key for \d+ seconds')
    if not evidence:
        return None
    return {**_base(state, 'source_backed_transformer_reset', ['reset_result_if_fault_persists'],
                   [_current_ref(state), evidence]), 'manual_evidence': [evidence], 'selected_sku': item['sku']}


def _remote_manual(state, text):
    from .sent_diagnostic_followup import match as sent_owner

    if not re.search(r'\bremote\b|\btest (?:mode|button)\b', text, re.I):
        return None
    # Reuse the existing owner that validates the actual sent parent, party,
    # subject, cutoff and current diagnostic result. Do not rebuild history.
    previous = sent_owner(None, state)
    if not previous or previous.get('reason') not in ('sent_remote_near_result_followup', 'sent_lighting_test_mode_followup'):
        return None
    item = _scoped_order_item(state, text, 'remote')
    sku = item.get('sku')
    reported_sku = (state['case_progress'].get('slots') or {}).get('sku', {}).get('value')
    if reported_sku and reported_sku != sku:
        return None
    conditional = previous['reason'] == 'sent_lighting_test_mode_followup' and not sku
    if sku not in ('YSRC-24N', 'YLRC-24N') and not conditional:
        return None
    patterns = {
        'YSRC-24N': r'The black one is a short-range remote with a control range about \d+ inches, used to control the lights individually\.',
        'YLRC-24N': r'The white one is a wide-range remote with a control range about \d+ feet, used to control the lights within the range\.',
    }
    skus = list(patterns) if conditional else [sku]
    evidence = [_read_manual(key, 1, patterns[key]) for key in skus]
    if not all(evidence) or len({row['version'] for row in evidence}) != 1:
        return None
    return {**_base(state, 'source_backed_remote_followup', ['normal_mode_remote_result'] if conditional else ['other_lights_remote_result'],
                   [_current_ref(state), {**previous, 'verification': 'delivered_support_message'}, *evidence]),
            'manual_evidence': evidence, 'selected_sku': sku, 'conditional_remote_identity': conditional,
            'remote_followup_reason': previous['reason']}


def _manual_projection(state, evidence, sku):
    # These reads use the SQL catalog and a hash-checked local PDF, not the
    # vector retriever. Keep one identity when projecting availability/adoption.
    sources = [{**row, 'source_type': 'product_manual'} for row in evidence]
    knowledge = state.get('knowledge_result') or {}
    diagnostics = knowledge.get('diagnostics') or {}
    executions = diagnostics.get('source_executions') or []
    return {'manual_reply': {'sources': sources, 'sku': sku, 'citations': list(range(1, len(sources) + 1))},
            'knowledge_result': {**knowledge, 'status': 'found', 'evidence': sources,
                'retrieval_source': 'existing_product_manual',
                'diagnostics': {**diagnostics, 'source_executions': [*executions,
                    {'source': 'product_manual', 'executed': True, 'method': 'sql_catalog_and_hash_checked_local_pdf'}]}}}


def plan(state):
    """Keep unsupported questions with their existing graph owner."""
    progress = state.get('case_progress') or {}
    if not _safe(state, progress) or progress.get('phase') == 'customer_reported_resolved':
        return None
    text = progress['current_customer_message']
    service = state.get('service_classification') or {}
    redirect_text = re.sub(r'\binstead of sending\b[^.!?\n]{0,100}\byou sent\b', '', text, flags=re.I)
    if _REDIRECT.search(redirect_text) or service.get('request_purpose') == 'purchase':
        return None
    return (_wrong_item(state, text, service) or _stake_damage(state, text, service)
            or _load_plan(state, text) or _transformer_manual(state, text, service) or _remote_manual(state, text))


def render(state, decision):
    """Revalidate current facts and typed intent before rendering collection."""
    from .human_review import internal_review

    progress = state.get('case_progress') or {}
    if (not decision or not _safe(state, progress)
            or decision.get('source_message_id') != state.get('message_id')
            or decision.get('progress_sha256') != _fingerprint(progress) or plan(state) != decision):
        return internal_review({**state, 'service_review_reason': 'case_progress_action_context_changed'})
    missing = decision['missing_fields']
    action = decision['action']
    extra = {}
    if action == 'wrong_item_evidence':
        text = ('I’m sorry you received the wrong item. Please send photos of the item received, its packaging, '
                'and the shipping label so our support team can review the shipping discrepancy.' if missing else
                'Thank you for the information and attachments. Our support team needs to review the existing '
                'material and the shipping discrepancy before deciding the next step.')
        stage, required = 'evaluating_measures', bool(missing)
    elif action == 'stake_damage_evidence':
        questions = {'affected_stake_quantity': 'How many ground stakes have broken?',
                     'broken_piece_removable': 'If any broken pieces remain in the fixtures, can you remove them?',
                     'stake_only_resolution': 'Would replacing the stakes alone solve the problem?'}
        text = 'Thank you for describing the broken stakes. ' + (' '.join(questions[key] for key in missing) if missing else
                'We have your reported quantity and repairability details for our support team to review the next step.')
        stage, required = 'clarifying_issue', bool(missing)
    elif action == 'source_backed_transformer_reset':
        evidence = decision['manual_evidence']
        text = ('I’m sorry the transformer is not operating as expected. The applicable manual states: "'
                + evidence[0]['supported_quote'] + '." [1] If the problem persists after this reset, please '
                'share a short video showing the reset and what happens afterward so our support team can review it.')
        extra = _manual_projection(state, evidence, decision['selected_sku'])
        stage, required = 'troubleshooting', True
    elif action == 'source_backed_remote_followup':
        evidence = decision['manual_evidence']
        guide = ' '.join(row['supported_quote'] + f' [{index}]' for index, row in enumerate(evidence, 1))
        if decision['conditional_remote_identity']:
            text = ('Thank you for describing the lights in test mode. If your remotes match the black and white '
                    'ones described in this guide: ' + guide + ' Is the transformer now working in normal mode, '
                    'and do the lights respond to each remote in that mode?')
        else:
            text = ('Thank you for testing the remote close to the light and checking its indicator. '
                    'The applicable guide states: ' + guide
                    + ' Did you see the same result on the other lights, or only on the one you tried?')
        extra = _manual_projection(state, evidence, decision['selected_sku'])
        stage, required = 'troubleshooting', True
    else:
        text = ('Thank you for confirming your plan to reduce the load to ' + decision['reported_load']
                + '. Please let us know how the transformer '
                'performs after that change.')
        stage, required = 'knowledge_reply', False
    reason = 'case_progress_' + action
    return {**state, **extra, 'case_progress_action': decision, 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': 'case_progress_knowledge', 'source_message_id': state.get('message_id'),
                                 'requested_fields': missing, 'source_refs': decision['source_refs'],
                                 'customer_reply_required': required, 'requires_human_review': action != 'acknowledge_load_plan',
                                 'financial_execution_authorized': False},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear Customer,\n\n{text}\n\nBest regards,\nLinda\nSUNVIE Support Team'}
