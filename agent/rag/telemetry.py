"""RAG timings within the current Langfuse observation, without content capture."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from time import perf_counter

try:
    import langfuse.decorators as _sdk
except ImportError:
    _sdk = None

_active_metrics = ContextVar('rag_stage_metrics', default=None)


def record_rag_stage_error(exc):
    """Mark failures that the retrieval path already handles with a fallback."""
    metrics = _active_metrics.get()
    if metrics is not None:
        metrics.update(status='failed', error_message=type(exc).__name__)


def rag_tracing_active():
    try:
        return _sdk is not None and bool(_sdk.langfuse_context.get_current_trace_id())
    except Exception:
        return False


@contextmanager
def rag_step(name, input_summary, *, timing_field=None):
    metrics = {}
    if not rag_tracing_active():
        yield metrics
        return

    started_at = datetime.now(timezone.utc)
    started = perf_counter()
    error = None
    token = _active_metrics.set(metrics)
    try:
        yield metrics
    except Exception as exc:
        error = type(exc).__name__
        raise
    finally:
        _active_metrics.reset(token)
        duration = round((perf_counter() - started) * 1000, 3)
        ended_at = datetime.now(timezone.utc)
        if timing_field:
            metrics[timing_field] = duration
        status = 'failed' if error else metrics.pop('status', 'ok')
        recorded_error = metrics.pop('error_message', None)
        error = error or recorded_error
        try:
            context = _sdk.langfuse_context
            context.client_instance.span(
                name=name, trace_id=context.get_current_trace_id(),
                parent_observation_id=context.get_current_observation_id(),
                start_time=started_at, end_time=ended_at, input=input_summary,
                output={'duration_ms': duration, 'output_summary': metrics,
                        'status': status, 'error_message': error},
                level='WARNING' if error else 'DEFAULT',
            )
        except Exception:
            pass
