"""Request-local elapsed-time budget; late technical results fail closed."""
from contextlib import contextmanager
from contextvars import ContextVar
from inspect import iscoroutinefunction
import time

_deadline=ContextVar('service_deadline',default=None)

class BudgetExceeded(TimeoutError):
    pass

@contextmanager
def budget(seconds,deadline=None):
    token=_deadline.set(deadline if deadline is not None else time.monotonic()+max(0,seconds))
    try:yield
    finally:_deadline.reset(token)

def check_budget():
    end=_deadline.get()
    if end is not None and time.monotonic()>=end:raise BudgetExceeded('deadline_exceeded')

def remaining_seconds(default):
    check_budget()
    end=_deadline.get()
    return min(default,max(.001,end-time.monotonic())) if end is not None else default

def protect(name,node):
    def timed(state,result,start):
        return {**result,'stage_timings':{**state.get('stage_timings',{}),
                name:(time.perf_counter_ns()-start)/1_000_000}}

    if iscoroutinefunction(node):
        async def run_async(state):
            start=time.perf_counter_ns()
            try:
                check_budget();result=await node(state);check_budget()
            except BudgetExceeded:
                result=deadline_fallback(state)
            return timed(state,result,start)
        return run_async

    def run(state):
        start=time.perf_counter_ns()
        try:
            check_budget();result=node(state);check_budget()
        except BudgetExceeded:
            result=deadline_fallback(state)
        return timed(state,result,start)
    return run

def deadline_fallback(state):
    from .human_review import current_message_review
    review=current_message_review(state)
    if review is not None:return review
    from agent.rag.request_runtime import current_runtime
    runtime = current_runtime()
    attempts = list(runtime.source_executions) if runtime is not None else []
    if any(row.get('executed') for row in attempts):
        knowledge = state.get('knowledge_result') or {}
        diagnostics = {**(state.get('rag_route_diagnostics') or {}),
                       **(knowledge.get('diagnostics') or {}),
                       'source_executions': attempts, 'final_status': 'deadline_exceeded'}
        state = {**state, 'rag_status': 'failed', 'rag_error': 'deadline_exceeded',
                 'rag_context': '', 'rag_evidence': [], 'manual_reply': {},
                 'rag_route_diagnostics': diagnostics,
                 'knowledge_result': {'status': 'deadline_exceeded', 'evidence': [],
                                      'diagnostics': diagnostics}}
    return {**state,'service_stage':'manual_review','service_review_reason':'deadline_exceeded',
            'service_flow_mode':state.get('service_flow_mode') if state.get('business_policy_enabled') is True else 'enforce',
            'service_stage_proposal':{'stage':'manual_review','reason':'deadline_exceeded'},
            'reply_draft':'Your request needs further review by our support team. We will verify the information before confirming the next steps.',
            'refund_plan':None,'return_plan':None}
