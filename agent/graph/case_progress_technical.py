"""Technical retrieval readiness does not select a commercial order component."""
import logging
import re

from .case_progress_action import _fingerprint, _safe
from .service_flow import current_customer_text


_MAINS = re.compile(r'\b(?:110|120|220|230|240)\s*(?:v|volts?)\b|\b(?:mains|high.voltage|line.voltage)\b|市电|高压', re.I)
_OTHER_GOAL = re.compile(r'\b(?:refund|cancel|chargeback|manual|instructions?|return label|send back|'
    r'please (?:wait|pause|hold|stop)|(?:where|how)\b[^.!?\n]{0,35}(?:buy|pay)|'
    r'(?:do not|don.t|will not|won.t)\b[^.!?\n]{0,40}(?:checks?|tests?|troubleshoot)|'
    r'(?:refuse|decline|unwilling|cannot|can.t)\b[^.!?\n]{0,35}(?:checks?|tests?|troubleshoot))\b', re.I)


def _low_voltage_report(text):
    text = re.sub(r'"[^"\n]*"|“[^”\n]*”', '', text)
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        match = re.search(r'\blow.voltage\b|\b12\s*(?:v|volts?)\b|低压', clause, re.I)
        if (match and '?' not in clause and not re.search(
                r'\b(?:if|unless|not|never)\b|manual (?:says|states)|you (?:said|wrote)', clause[:match.start()], re.I)):
            return clause.strip()
    return ''


def reported_test_progress(state):
    """Keep customer-reported completion/refusal distinct from verified results.

    This first-step owner cannot repeat a test merely because the shared fact
    extractor has not recognized the customer's wording. No commercial product
    or completed service operation is established by these assertions.
    """
    reports = []
    text = current_customer_text(state.get('body_text') or '')
    for clause in re.split(r'(?<=[.!?])\s*|\n+', text):
        assertion = re.sub(r'"[^"\n]*"|“[^”\n]*”', '', clause).strip()
        if (not assertion or '?' in assertion or re.search(
                r'\b(?:if|unless|suppose|hypothetically)\b|you (?:said|wrote)|'
                r'(?:manual|instructions?) (?:says?|states?)', assertion, re.I)):
            continue
        refusal = re.search(r'^no (?:more|further) (?:tests?|checks?|troubleshooting)\b|'
                            r'\b(?:I|we)\s+(?:refuse|decline)\b[^.!?]{0,35}\b(?:tests?|checks?|troubleshooting)\b',
                            assertion, re.I)
        action = re.search(r"\b(?:I|we)(?:['’]ve|\s+(?:have|had))?\s+(?:already\s+)?"
                           r'(?:tested|connected|tried|performed|completed|done|did)\b'
                           r'(?!\s+(?:not|never|nothing)\b)', assertion, re.I)
        performed = False
        if action:
            performed_clause = assertion[action.start():]
            direct = (re.search(r'\b(?:light|lamp|fixture)s?\b', performed_clause, re.I)
                      and re.search(r'\bdirectly\s+(?:(?:on|to|into)\s+)?(?:the\s+)?transformer\b',
                                    performed_clause, re.I))
            all_tests = re.search(r'\b(?:all\s+(?:of\s+)?)?(?:these|those|the|your|recommended|suggested)\s+'
                                  r'(?:(?:recommended|suggested)\s+)?(?:tests?|checks?|steps)\b',
                                  performed_clause, re.I)
            performed = bool(direct or all_tests)
        if refusal or performed:
            reports.append({'kind': 'diagnostic_refusal' if refusal else 'reported_diagnostic_test',
                            'status': 'refused' if refusal else 'reported_completed',
                            'verification': 'customer_reported', 'completion_verified': False,
                            'source_message_id': state.get('message_id'), 'quote': clause.strip()})
    return reports


def plan(state):
    from agent.app.config import get_settings
    from agent.rag.retrieval_context import build_retrieval_context
    from agent.rag.template_applicability import observed_facts
    from .diagnostic_followup import _reported_actions

    progress = state.get('case_progress') or {}
    service = state.get('service_classification') or {}
    text = current_customer_text(state.get('body_text') or '')
    reports = reported_test_progress(state)
    if reports:
        logging.getLogger(__name__).debug('initial technical step skipped: %s', {
            'reason': 'customer_reported_test_progress', 'source_message_id': state.get('message_id'),
            'statuses': [row['status'] for row in reports]})
        return None
    if (not _safe(state, progress) or not getattr(get_settings(), 'service_fault_rag_enabled', False)
            or (state.get('service_order_context') or {}).get('status') != 'ambiguous'
            or service.get('status') != 'ok' or service.get('issue_kind') != 'fault'
            or service.get('request_purpose') not in ('troubleshooting', 'return_refund', 'warranty')
            or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or _OTHER_GOAL.search(text) or _MAINS.search(text)
            or not _low_voltage_report(text)
            or (state.get('troubleshooting_progress') or {}).get('current')
            or state.get('retrieval_completed_checks') or service.get('reported_checks')
            or _reported_actions(text)
            or any(row.get('status') in ('reported_completed', 'completed') for row in progress.get('checks') or [])):
        return None
    facts = observed_facts(text)
    if 'partial_light_failure' not in facts:
        return None
    context = build_retrieval_context(text, state)
    candidates = context.get('component_candidates') or []
    product = context.get('product') or {}
    voltage = (product.get('specs') or {}).get('voltage_v')
    if (context.get('status') != 'resolved' or context.get('conflicts') or len(candidates) != 1
            or candidates[0].get('component_type') != 'light'
            or product.get('identity_source') != 'conversation_order_component'
            or not product.get('sku') or isinstance(voltage, (int, float)) and voltage >= 50
            or _MAINS.search(' '.join(str(product.get(key) or '')
                for key in ('name', 'name_en', 'name_zh', 'product_family', 'specs')))):
        return None
    return {'owner': 'case_progress_technical', 'action': 'initial_low_voltage_light_check',
            'source_message_id': state.get('message_id'), 'progress_sha256': _fingerprint(progress),
            'retrieval_context_sha256': _fingerprint(context), 'retrieval_product': product,
            'authorization_scope': 'technical_retrieval_only', 'financial_execution_authorized': False,
            'reported_customer_goal': 'replace' if re.search(r'\breplac(?:e|ement)\b', text, re.I) else 'troubleshooting',
            'reported_facts': {'partial_light_failure': {**facts['partial_light_failure'],
                                                       'source_message_id': state.get('message_id')}},
            'missing_fields': [], 'remaining_data_gaps': ['commercial_item_and_child_sku_not_verified']}


def _source_step(state, result):
    from agent.rag.content_processing import separate_content
    from .fault_rag import _controller_action
    from .template_turn import first_turn_fragment

    selected = (result.get('template_result') or {}).get('selected') or {}
    if (selected.get('review_status') not in ('approved', 'user_approved') or not selected.get('enabled')
            or selected.get('scope_kind') != 'general_technical'
            or selected.get('source_product_family') != 'low_voltage_light'
            or (selected.get('scene_applicability') or {}).get('status') != 'eligible'):
        return None
    excerpt = selected.get('technical_excerpt') or ''
    original = selected.get('original_text') or selected.get('source_reply') or ''
    if not excerpt or excerpt not in original:
        return None
    fragment = first_turn_fragment(excerpt, current_customer_text(state.get('body_text') or ''))
    if not fragment:
        return None
    precautions = []
    clauses = re.split(r'(?<=[.!?])\s+|\n+', fragment)
    for index, clause in enumerate(clauses):
        if re.match(r'\s*if\b', clause, re.I):
            break  # Result-dependent branches belong to the next customer turn.
        if re.search(r'\b(?:suggest|recommend)\s+(?:testing|checking)\b|'
                     r'\b(?:please|kindly)\s+(?:test|check|connect|inspect|try)\b', clause, re.I):
            step = '\n'.join([*precautions, clause.strip()])
            # An approved excerpt may include the immediate technical result
            # branch. Keep its conditional wording; full-source commercial
            # promises and diagnostic conclusions never enter this projection.
            for branch in clauses[index + 1:]:
                if (not re.match(r'\s*if\b[^.!?\n]*,\s*(?:please|kindly)\s+(?:check|inspect)\b', branch, re.I)
                        or _controller_action(branch) or _MAINS.search(branch)):
                    break
                content = separate_content(branch)
                if content['transaction_statements'] or content['policy_statements']:
                    break
                step += ' ' + branch.strip()
            if _controller_action(step) or _MAINS.search(step):
                return None
            separated = separate_content(step)
            if separated['transaction_statements'] or separated['policy_statements']:
                return None
            for row in result.get('evidence') or []:
                if (row.get('source_type') == 'customer_template' and row.get('scope_status') == 'verified'
                        and row.get('authority') == 'approved_reference'
                        and (row.get('locator') or {}).get('record_id') == selected.get('record_id')):
                    conditions = selected.get('required_conditions') or []
                    if conditions:
                        step = ' '.join(conditions) + '\n' + step
                    return step, row
            return None
        if re.search(r'\b(?:before|only|must|ensure|unplug|disconnect|do not|never|avoid)\b', clause, re.I):
            precautions.append(clause.strip())
    return None


def render(state, decision):
    from agent.rag.service_knowledge import build_request, search_knowledge, format_evidence, validate_citations
    from .human_review import internal_review
    from .run_budget import BudgetExceeded, check_budget, remaining_seconds

    if not decision or plan(state) != decision:
        return internal_review({**state, 'service_review_reason': 'case_progress_technical_context_changed'})
    service = {**(state.get('service_classification') or {}), 'request_purpose': 'troubleshooting',
               'knowledge_needs': ['product_troubleshooting']}
    prepared = {**state, 'intent': 'A', 'service_classification': service, 'service_stage': 'troubleshooting',
                'case_progress_action': decision, 'return_plan': None, 'refund_plan': None}
    try:
        check_budget()
        request = build_request(prepared, deadline_ms=min(12000, int(remaining_seconds(60) * 1000)))
        # This query-derived family is private retrieval context. The business
        # order remains ambiguous; its parent set is never asserted to be a child SKU.
        technical_product = {**decision['retrieval_product'], 'status': 'found',
                             'product_family': 'low_voltage_light', 'authorization_scope': 'retrieval_only'}
        request['routing_context']['service_product_context'] = technical_product
        request['product_context'] = technical_product
        request['plan_context'] = {}
        result = search_knowledge(request, templates_only=True, rewrite_enabled=False)
        check_budget()
    except BudgetExceeded:
        return internal_review({**prepared, 'error': 'deadline_exceeded', 'service_review_reason': 'deadline_exceeded'})
    prepared = {**prepared, 'knowledge_request': request, 'knowledge_result': result}
    selected = _source_step(state, result) if result.get('status') == 'found' else None
    if not selected:
        return internal_review({**prepared, 'service_review_reason': 'case_progress_technical_source_gap',
            'service_followup': {'kind': 'case_progress_technical', 'requires_human_review': True,
                'specific_gaps': ['approved_general_low_voltage_first_step_not_available']}})
    step, source = selected
    number = source.get('citation_number') or 1
    adopted = {**source, 'source_reply': source.get('supported_quote'), 'supported_quote': step,
               'applicable_excerpt': step, 'used_in_context': True}
    draft = f'Dear Customer,\n\n{step} [{number}]\n\nBest regards,\nLinda\nSUNVIE Support Team'
    check = validate_citations(draft, [adopted])
    if check.get('status') != 'ok':
        return internal_review({**prepared, 'service_review_reason': 'case_progress_technical_citation_failed', 'citation_check': check})
    reason = 'case_progress_initial_low_voltage_light_check'
    return {**prepared, 'reply_draft': draft, 'service_review_reason': reason, 'citation_check': check,
            'service_stage_proposal': {'stage': 'troubleshooting', 'reason': reason},
            'rag_context': format_evidence({**result, 'evidence': [adopted]}), 'rag_evidence': [adopted],
            'service_followup': {'kind': 'case_progress_technical', 'source_message_id': state.get('message_id'),
                'reported_customer_goal': decision['reported_customer_goal'], 'customer_reply_required': True,
                'authorization_scope': 'technical_retrieval_only', 'commercial_item_selected': False,
                'financial_execution_authorized': False, 'source_refs': [decision['reported_facts'], source]}}
