"""Opt-in execution observations for the isolated debugging workbench.

Records evaluator-visible business content, excluding credentials and model reasoning.
The context is inherited by asyncio.to_thread; disabled in ordinary runs.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import asyncio
from datetime import datetime, timezone
from functools import wraps
from hashlib import sha256
from inspect import iscoroutinefunction, signature
import json
import re
import time

_events = ContextVar('workbench_trace', default=None)
_execution = ContextVar('langfuse_execution', default=None)
_parent_node = ContextVar('langfuse_parent_node', default=None)
_fields = set('conversation_id message_id body_text subject order_ids intent sub_intent confidence urgency '
    'product_sku product_series problem_category_code problem_subcategory_code taxonomy_source '
    'service_flow_mode service_classification service_order_context service_product_context order_intake '
    'service_stage_proposal service_stage service_review_reason product_warranty troubleshooting_progress '
    'troubleshooting_decision knowledge_request knowledge_result citation_check reply_checks stage_timings '
    'model_diagnostics service_review_revision service_measures_context service_followup '
    'service_followup_context rag_status rag_error rag_latency_ms rag_evidence rag_route rag_route_diagnostics rag_requires_product_identity knowledge_trace workflow_contract current_request_recovery '
    'customer_statement_context case_progress case_progress_action workflow_action reply_draft agent_intent_id suggestion_id handoff_reason error skipped tokens_used latency_ms'.split())
_private = re.compile(r'api.?key|token|secret|password|authorization|webhook|customer_email|customer_name|prompt|raw_response', re.I)
_credential = re.compile(r'api.?key|secret|password|authorization|credential|webhook|'
                         r'^(?:access_?token|refresh_?token|token|headers|reasoning_content|thinking)$', re.I)


def observation_content(value):
    """Detach JSON content without copying clients, settings or credential fields."""
    if isinstance(value, dict):
        return {str(key): observation_content(item) for key, item in value.items()
                if not _credential.search(str(key))}
    if isinstance(value, (list, tuple)):
        return [observation_content(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return type(value).__name__


def _state_content(state):
    from .state import AgentState
    fields = _fields | AgentState.__annotations__.keys()
    excluded = {'conversation_id', 'message_id', 'customer_name', 'customer_email'}
    return observation_content({key: value for key, value in state.items()
                                if key in fields and key not in excluded})


def _update_observation(context, **fields):
    try:
        context.update_current_observation(**fields)
    except Exception:
        pass


def configure_langfuse(settings):
    """Configure the SDK once at service startup, before any observations."""
    if not _langfuse_enabled(settings):
        return
    try:
        from langfuse.decorators import langfuse_context
        langfuse_context.configure(host=settings.langfuse_host, public_key=settings.langfuse_public_key,
                                   secret_key=settings.langfuse_secret_key)
    except Exception:
        return


def _langfuse_enabled(settings):
    return (getattr(settings, 'langfuse_enabled', False)
            and settings.langfuse_public_key and settings.langfuse_secret_key)


def trace_agent_run(invoke, state):
    """Wrap one Graph invocation and keep its node observations in one trace."""
    from app.config import get_settings
    settings = get_settings()
    if not _langfuse_enabled(settings):
        return invoke()
    try:
        from langfuse.decorators import langfuse_context, observe as langfuse_observe
    except Exception:
        return invoke()

    @contextmanager
    def run_trace():
        execution = {'decisions': [], 'nodes': [], 'children': [], 'sequence': [], 'retrievals': []}
        token = _execution.set(execution)
        parent_token = _parent_node.set(None)
        outcome = {}
        try:
            trace_input = _trace_input(state)
            _update_trace(langfuse_context, input=trace_input)
            _update_observation(langfuse_context, input=trace_input)
            yield outcome
        finally:
            _parent_node.reset(parent_token)
            _execution.reset(token)
            try:
                result = outcome.get('result')
                metadata, output = _trace_summary(result, execution, getattr(settings, 'service_flow_mode', None))
                _update_trace(langfuse_context, metadata=metadata, output=output)
                if result is not None:
                    _trace_outcome(langfuse_context, result, output)
            except Exception:
                pass

    decorate = _redacted_observation(langfuse_observe, langfuse_context, 'after_service_agent')
    if iscoroutinefunction(invoke):
        @decorate
        async def traced_async():
            with run_trace() as outcome:
                outcome['result'] = await invoke()
                return outcome['result']
        return traced_async()

    @decorate
    def traced():
        with run_trace() as outcome:
            outcome['result'] = invoke()
            return outcome['result']
    return traced()


def _update_trace(context, **fields):
    try:
        context.update_current_trace(**fields)
    except Exception:
        pass


async def trace_image_order_hold(held, state):
    def defer():
        record_business_route('image_order_gate', 'defer', held['error'], state, condition='image_order_hold')
        return held

    return await asyncio.to_thread(trace_agent_run, defer, state)


def _redacted_observation(observe, context, name, **options):
    """Keep the SDK from copying raw exception messages into observation status."""
    decorate = observe(name=name, capture_input=False, capture_output=False, **options)

    @contextmanager
    def capture():
        outcome = {}
        try:
            yield outcome
        except Exception as exc:
            outcome['error'] = exc
            try:
                context.update_current_observation(level='ERROR', status_message=type(exc).__name__)
            except Exception:
                pass

    def unwrap(outcome):
        if 'error' in outcome:
            raise outcome['error']
        return outcome['result']

    def instrument(fn):
        if iscoroutinefunction(fn):
            @decorate
            @wraps(fn)
            async def guarded_async(*args, **kwargs):
                with capture() as outcome:
                    outcome['result'] = await fn(*args, **kwargs)
                return outcome

            @wraps(fn)
            async def run_async(*args, **kwargs):
                return unwrap(await guarded_async(*args, **kwargs))
            return run_async

        @decorate
        @wraps(fn)
        def guarded(*args, **kwargs):
            with capture() as outcome:
                outcome['result'] = fn(*args, **kwargs)
            return outcome

        @wraps(fn)
        def run(*args, **kwargs):
            return unwrap(guarded(*args, **kwargs))
        return run

    return instrument


def _trace_input(state):
    summary = {
        'order_count': len(state.get('order_ids') or []),
        'has_subject': bool(state.get('subject')),
        'body_chars': len(state.get('body_text') or ''),
        'regenerate_reply': state.get('regenerate_reply') is True,
        'image_order_revision': state.get('image_order_revision') or 0,
    }
    for key in ('conversation', 'message'):
        value = state.get(f'{key}_id')
        if value:
            summary[f'{key}_ref'] = sha256(value.encode('utf-8')).hexdigest()[:24]
    return {**_state_content(state), **summary}


def _codes(fields):
    return {key: value for key, value in fields.items()
            if isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.:-]{0,79}', value)}


def record_business_route(source, target, reason, state=None, *, condition=None):
    """Capture the selected edge without changing the value returned to LangGraph."""
    execution = _execution.get()
    if execution is not None:
        state = state or {}
        classification = state.get('service_classification') or {}
        order = state.get('service_order_context') or {}
        decision_state = _codes({
            **{key: state.get(key) for key in ('intent', 'sub_intent', 'service_stage', 'service_flow_mode')},
            **{key: classification.get(key) for key in ('request_purpose', 'issue_kind', 'customer_feedback')},
            'order_status': order.get('status'),
        })
        decision_state.update(order_count=len(state.get('order_ids') or []),
                              product_selected=bool((order.get('selected_item') or {}).get('sku')),
                              has_error=bool(state.get('error')))
        reason_code = _codes({'reason': reason}).get('reason', 'reason_unavailable')
        execution['decisions'].append({'from': source, 'to': target, 'reason': reason_code,
                                       'condition_matched': condition or reason_code, 'decision_state': decision_state})
    return target


def _trace_summary(result, execution, configured_flow_mode):
    completed = result is not None
    result = result or {}
    route = execution['decisions']
    classification = result.get('service_classification') or {}
    decision = result.get('business_decision') or {}
    followup = result.get('service_followup') or {}
    lv018 = followup.get('lv018') or {}
    proposal = result.get('service_stage_proposal') or {}
    final_stage = result.get('service_stage')
    troubleshooting = result.get('troubleshooting_decision') or {}
    workflow_action = result.get('workflow_action') or {}
    fields = {
        'flow_mode': result.get('service_flow_mode'),
        'intent': result.get('intent'),
        'sub_intent': result.get('sub_intent'),
        'request_purpose': classification.get('request_purpose'),
        'issue_kind': classification.get('issue_kind'),
        'configured_flow_mode': configured_flow_mode,
        'final_stage': final_stage,
        'proposed_stage': proposal.get('stage'),
        'route_reason': result.get('service_review_reason') or
                        (troubleshooting.get('reason') if final_stage == 'troubleshooting' else None) or
                        (proposal.get('reason') if final_stage and proposal.get('stage') == final_stage else None) or
                        (route[-1]['reason'] if result.get('deferred') and route else None),
        'business_action': decision.get('current_action'),
        'business_reason': decision.get('reason'),
        'workflow_node': workflow_action.get('node'),
        'workflow_reason': workflow_action.get('reason'),
        'workflow_handler': workflow_action.get('handler'),
        'case_progress_phase': (result.get('case_progress') or {}).get('phase'),
        'case_progress_action': (result.get('case_progress_action') or {}).get('action'),
        'rule_version': decision.get('rule_version'),
        'warranty_status': result.get('warranty_status'),
        'followup_kind': followup.get('kind'),
        'followup_step': followup.get('step'),
        'policy_match': followup.get('policy_match'),
        'lv018_fulfillment': lv018.get('fulfillment'),
        'image_order_status': result.get('image_order_status'),
    }
    timings = {}
    for event in execution['nodes']:
        timings[event['node']] = timings.get(event['node'], 0) + event['duration_ms']
    draft = result.get('reply_draft') or ''
    reused = result.get('reused_suggestion') is True
    sid = result.get('suggestion_id')
    has_reply = bool(draft.strip()) or reused
    review = followup.get('requires_human_review')
    if final_stage == 'manual_review' or result.get('handoff_id'):
        review = True
    output = {
        'intent': _codes(fields).get('intent'),
        'service_stage': _codes(fields).get('final_stage'),
        'rag_status': _rag_status(result, execution),
        'reply_status': ('deferred' if result.get('deferred') else 'reused_draft' if reused else
                         'draft_saved' if has_reply and sid else 'draft_generated' if has_reply else
                         'failed' if result.get('error') or not completed else 'no_draft'),
        'reply_chars': len(draft) if has_reply and not reused else None,
        'reply_ref': f'agent_suggestion:{sid}' if has_reply and type(sid) is int and sid > 0 else None,
        'final_action': _final_action(result, final_stage, decision, review),
        'human_review_required': review if isinstance(review, bool) else None,
    }
    rules = _codes({i: value for i, value in enumerate(decision.get('rules_applied') or [])})
    reply_checks = result.get('reply_checks') or {}
    metadata = {
        **_codes(fields), **output,
        'schema_version': 2,
        'graph_completed': completed and not any(item['from'] == 'image_order_gate' for item in route),
        'business_route': [{key: item[key] for key in ('from', 'to', 'reason')} for item in route],
        'routing_decisions': route,
        'node_sequence': execution['sequence'],
        'stage_timings_ms': timings,
        'child_timings_ms': execution['children'],
        'rag_retrievals': execution['retrievals'],
        'rules_applied': list(rules.values()),
    }
    if reply_checks.get('status') in ('passed', 'held'):
        metadata['reply_check_status'] = reply_checks['status']
        checks = _codes({i: value for i, value in enumerate(reply_checks.get('rules') or [])})
        metadata['reply_check_rules'] = list(checks.values())
    if type(followup.get('step')) is int:
        metadata['followup_step'] = followup['step']
    if isinstance(result.get('deferred'), bool):
        metadata['deferred'] = result['deferred']
    if type(sid) is int:
        metadata['suggestion_id'] = sid
    return metadata, {**_state_content(result), **output}


def _final_action(result, stage, decision, review):
    if result.get('deferred'):
        return 'defer'
    if review:
        return 'human_review'
    if decision.get('status') == 'active' and decision.get('stage') == stage:
        return _codes({'action': decision.get('current_action')}).get('action')
    if stage == 'troubleshooting' and (result.get('troubleshooting_decision') or {}).get('reason') in (
            'awaiting_step_feedback', 'awaiting_final_result'):
        return 'await_troubleshooting_feedback'
    return {
        'awaiting_order':'request_order', 'verifying_return_order':'verify_order',
        'clarifying_product':'confirm_product', 'clarifying_issue':'confirm_issue',
        'troubleshooting':'troubleshoot', 'verifying_return_policy':'verify_return_policy',
        'awaiting_return_choice':'await_customer_choice', 'awaiting_return_address':'request_shipping_address',
        'single_item_return':'single_item_return',
        'return_address_received':'verify_replacement_fulfillment', 'return_not_continued':'close_return_request',
        'knowledge_reply':'draft_knowledge_reply', 'order_status':'report_order_status',
    }.get(stage)


def _rag_status(result, execution):
    outcomes = {entry['status'] for entry in execution['retrievals']}
    if outcomes & {'found', 'answered', 'success'}:
        return 'success'
    if outcomes & {'failed', 'deadline_exceeded', 'retrieval_failed'}:
        return 'failed'
    if outcomes & {'not_found', 'ambiguous', 'insufficient_evidence'}:
        return 'success'  # A completed search may return no suitable evidence.
    if execution['retrievals']:
        return 'not_run'
    if result.get('service_review_reason') == 'deadline_exceeded':
        return 'not_run'
    if result.get('deferred'):
        return 'skipped_by_route'
    nodes = {entry['node'] for entry in execution['nodes']}
    followup = result.get('service_followup') or {}
    if (nodes & {'order_status', 'refund_advisor', 'return_advisor'} or
            followup.get('kind') == 'standard_return_intake'):
        return 'not_required'
    if nodes & {'service_response', 'reply_drafter', 'draft_from_manual', 'feishu_handoff'}:
        return 'skipped_by_route'
    return 'not_run'


def _trace_outcome(context, result, output=None):
    try:
        context.update_current_observation(
            output=output if output is not None else _state_content(result),
            level='WARNING' if result.get('error') or result.get('service_review_reason') == 'deadline_exceeded' else 'DEFAULT',
        )
    except Exception:
        pass


def _trace_node(name, node, summarize=None, *, child=False):
    from app.config import get_settings
    if not _langfuse_enabled(get_settings()):
        return node
    try:
        from langfuse.decorators import langfuse_context, observe as langfuse_observe
    except Exception:
        return node

    @contextmanager
    def observation(args, kwargs):
        execution = _execution.get()
        event = {'node': name}
        parent_token = None
        if execution is not None:
            parent = _parent_node.get()
            event['sequence'] = len(execution['nodes']) + len(execution['children']) + 1
            if child:
                event['parent_node'] = parent['node'] if parent else None
                event['parent_sequence'] = parent['sequence'] if parent else None
            if not summarize:
                execution['sequence'].append(name)
            execution['children' if child else 'nodes'].append(event)
            parent_token = _parent_node.set(event)
        started = time.perf_counter_ns()
        outcome = {}
        try:
            try:
                if not summarize and len(args) == 1 and not kwargs and isinstance(args[0], dict):
                    node_input = _state_content(args[0])
                else:
                    bound = signature(node).bind(*args, **kwargs).arguments
                    node_input = (_state_content(bound['state']) if set(bound) == {'state'}
                                  else observation_content(bound))
                _update_observation(langfuse_context, input=node_input)
            except Exception:
                pass
            yield outcome
        finally:
            duration = (time.perf_counter_ns() - started) / 1_000_000
            if parent_token is not None:
                _parent_node.reset(parent_token)
            event['duration_ms'] = duration
            result = outcome.get('result')
            try:
                if summarize:
                    summary = summarize(result) if result is not None else {'status':'failed', 'used_chunks':0}
                    content = (_state_content(result) if name == 'rag_retrieval' else observation_content(result))
                    output = {**(content or {}), **summary}
                    if execution is not None and not any(
                            entry['parent_sequence'] == event['sequence'] for entry in execution['retrievals']):
                        status = _codes({'status':output['status']}).get('status', 'unknown')
                        execution['retrievals'].append({'node':name, 'status':status, 'sequence':event['sequence'],
                                                        'parent_sequence':event.get('parent_sequence')})
                    output['duration_ms'] = duration
                    langfuse_context.update_current_observation(
                        output=output, level='WARNING' if output['status'] in
                        ('failed', 'deadline_exceeded', 'retrieval_failed') else 'DEFAULT',
                    )
                elif result is not None:
                    _trace_outcome(langfuse_context, result)
            except Exception:
                pass

    decorate = _redacted_observation(langfuse_observe, langfuse_context, name)
    if iscoroutinefunction(node):
        @decorate
        @wraps(node)
        async def traced_async(*args, **kwargs):
            with observation(args, kwargs) as outcome:
                outcome['result'] = await node(*args, **kwargs)
                return outcome['result']
        return traced_async

    @decorate
    @wraps(node)
    def traced(*args, **kwargs):
        with observation(args, kwargs) as outcome:
            outcome['result'] = node(*args, **kwargs)
            return outcome['result']
    return traced


def _rag_summary(result):
    from .knowledge_state import project
    knowledge = result.get('knowledge_result') or {}
    status = knowledge.get('status') or result.get('rag_status')
    used_chunks = 0
    if result.get('rag_context'):
        if knowledge.get('status') == 'found':
            used_chunks = len(knowledge.get('evidence') or [])
        else:
            used_chunks = sum(bool(chunk.get('used_in_context')) for chunk in result.get('rag_evidence') or [])
    summary = project(result)
    return {'status': status, 'used_chunks': used_chunks,
            'available_counts': summary['available_counts'], 'adopted_count': summary['adopted_count'],
            'retrieval_executed': summary['retrieval_executed'],
            'vector_search_executed': summary['vector_search_executed']}


def observe_rag_retrieval(retrieve):
    return _trace_node('rag_retrieval', retrieve, summarize=_rag_summary, child=True)


def observe_knowledge_retrieval(retrieve):
    """Observe a structured or manual search only inside an active Agent trace."""
    @wraps(retrieve)
    def run(*args, **kwargs):
        if _execution.get() is None:
            return retrieve(*args, **kwargs)
        def summarize(result):
            return {'status': result.get('status'), 'used_chunks': len(result.get('evidence') or [])}
        return _trace_node(retrieve.__name__, retrieve, summarize=summarize, child=True)(*args, **kwargs)
    return run


def observe_child(name, node):
    return _trace_node(name, node, child=True)


def _safe(value):
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items() if not _private.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(type(value).__name__)


def _snapshot(state):
    return json.loads(json.dumps(_safe({k: v for k, v in state.items() if k in _fields}), ensure_ascii=False))


@contextmanager
def capture_trace():
    events = []
    token = _events.set(events)
    try:
        yield events
    finally:
        _events.reset(token)


def observe(name, node):
    from app.mail_runs import note_error, set_stage
    node = _trace_node(name, node)

    @contextmanager
    def track(state, outcome):
        set_stage(name)
        try:
            yield
        except Exception:
            note_error(name)
            raise
        result = outcome['result']
        if ((result.get('error') and result.get('error') != state.get('error')) or
                (result.get('service_review_reason') == 'deadline_exceeded' and
                 state.get('service_review_reason') != 'deadline_exceeded')):
            note_error(name)
    @contextmanager
    def snapshot(state):
        events = _events.get()
        outcome = {}
        if events is None:
            yield outcome
            return
        event = {'node': name, 'sequence': len(events) + 1, 'status': 'running',
                 'started_at': datetime.now(timezone.utc).isoformat(), 'input': _snapshot(state)}
        events.append(event)
        start = time.perf_counter()
        try:
            yield outcome
            result = outcome['result']
            event['output'] = _snapshot(result)
            event['status'] = 'warning' if result.get('service_review_reason') == 'deadline_exceeded' or result.get('error') else 'success'
        except Exception as exc:
            event['status'] = 'error'
            event['error'] = type(exc).__name__
            raise
        finally:
            event['duration_ms'] = round((time.perf_counter() - start) * 1000, 2)
    if iscoroutinefunction(node):
        @wraps(node)
        async def run_async(state):
            with snapshot(state) as outcome, track(state, outcome):
                outcome['result'] = await node(state)
                return outcome['result']
        return run_async

    @wraps(node)
    def run(state):
        with snapshot(state) as outcome, track(state, outcome):
            outcome['result'] = node(state)
            return outcome['result']
    return run
