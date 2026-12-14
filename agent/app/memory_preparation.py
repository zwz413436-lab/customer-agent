"""Bound optional memory work without occupying the HTTP event loop."""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from loguru import logger


_workers=ThreadPoolExecutor(max_workers=2,thread_name_prefix='memory-prepare')
_slots=threading.BoundedSemaphore(2)


async def prepare_request_memory(*,conversation_id,email,message_id,subject,body_text,timeout,namespace=None):
    from graph.memory import prepare_for_run
    from graph.run_budget import budget,check_budget
    from .db import get_db,close_db

    # An unresolved ID must be resolved from the frozen mapping by the graph
    # worker. Rebuilding it from today's email can switch historical threads.
    fallback=''
    if not _slots.acquire(blocking=False):
        logger.warning('[memory] preparation busy; continuing current mail')
        return fallback
    deadline=time.monotonic()+timeout

    def work():
        # A timed-out worker can still be unwinding. Never share the route's
        # SQLite connection with it, or free its slot until it actually exits.
        try:
            with budget(timeout,deadline=deadline):
                check_budget()
                db=get_db()
                result=prepare_for_run(db,conversation_id=conversation_id,email=email,
                    message_id=message_id,subject=subject,body_text=body_text)
                check_budget()
                if namespace:
                    from graph.memory import get_memory_manager
                    if not result:
                        return fallback
                    context, hints = get_memory_manager().render_context(result, namespace)
                    check_budget()
                    return result, context, hints
                return result
        finally:
            close_db()

    try:
        future=_workers.submit(work)
    except Exception:
        _slots.release()
        logger.warning('[memory] preparation unavailable; continuing current mail')
        return fallback
    future.add_done_callback(lambda _: _slots.release())
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future),timeout=timeout)
    except TimeoutError:
        logger.warning('[memory] preparation timed out; continuing current mail')
    except Exception as exc:
        logger.warning('[memory] preparation failed ({}); continuing current mail',type(exc).__name__)
    return fallback
