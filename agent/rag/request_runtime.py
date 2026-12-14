"""Bounded request-local inference reuse; never cache product decisions."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass,field
from functools import wraps
from threading import RLock
from time import perf_counter

_current=ContextVar('rag_request_runtime',default=None)
_model_lock=RLock()
_model_references={}


@dataclass
class RequestRuntime:
    scores:dict=field(default_factory=dict)
    source_executions:list=field(default_factory=list)
    local_models:dict=field(default_factory=dict)
    metrics:dict=field(default_factory=lambda:{'rerank_requested_pairs':0,'rerank_scored_pairs':0,
        'rerank_cache_hits':0,'local_model_unloads':0,'local_model_unload_ms':0,
        'local_model_cleanup_errors':0})


def current_runtime():return _current.get()


def record_source_execution(source, executed, reason=None):
    """Keep content-free execution facts even when a node result times out."""
    state = _current.get()
    if state is not None:
        state.source_executions.append({'source': source, 'executed': bool(executed), 'reason': reason})


def count(name,value=1):
    state=_current.get()
    if state is not None:state.metrics[name]=state.metrics.get(name,0)+value


def score_cache():
    state=_current.get()
    return state.scores if state is not None else {}


def lease_local_model(base,model,post,configured_keep_alive):
    state=_current.get()
    if state is None or configured_keep_alive!=0:return configured_keep_alive
    key=(base,model)
    if key not in state.local_models:
        def unload():
            response=post(base+'/api/generate',json={'model':model,'keep_alive':0},timeout=2.0,trust_env=False)
            response.raise_for_status()
        with _model_lock:
            _model_references[key]=_model_references.get(key,0)+1
        state.local_models[key]=unload
    return 30  # Finite crash fallback; normal exits explicitly release earlier.


def release_local_models(state=None):
    state=state or _current.get()
    if state is None:return
    for key,unload in list(state.local_models.items()):
        del state.local_models[key]
        with _model_lock:
            remaining=_model_references.get(key,1)-1
            if remaining>0:
                _model_references[key]=remaining
                continue
            _model_references.pop(key,None)
            started=perf_counter()
            try:
                unload();state.metrics['local_model_unloads']+=1
            except Exception:
                state.metrics['local_model_cleanup_errors']+=1
            finally:
                state.metrics['local_model_unload_ms']+=round((perf_counter()-started)*1000,3)


@contextmanager
def request_scope():
    existing=_current.get()
    if existing is not None:
        yield existing
        return
    state=RequestRuntime();token=_current.set(state);started=perf_counter()
    try:yield state
    finally:
        release_local_models(state)
        state.metrics['request_duration_ms']=round((perf_counter()-started)*1000,3)
        state.scores.clear()
        _current.reset(token)


def request_scoped(fn):
    @wraps(fn)
    def run(*args,**kwargs):
        root=_current.get() is None
        with request_scope() as state:result=fn(*args,**kwargs)
        if root and isinstance(result,dict):
            result['diagnostics']={**(result.get('diagnostics') or {}),'request_performance':dict(state.metrics)}
            if result.get('mode')=='rag_only':result['elapsed_ms']=round(state.metrics['request_duration_ms'])
        return result
    return run
