# agent/app/main.py
# FastAPI app 入口
# 现阶段只有 /run /run/batch hello world, 业务逻辑 12:00 之后再加

import asyncio
from contextlib import asynccontextmanager
import time
from fastapi import FastAPI, Depends
from loguru import logger

from .config import get_settings
from .db import get_db, get_ai_config, close_db
from .deps import get_settings_dep, get_db_dep

MEMORY_PREPARE_TIMEOUT_SECONDS = 3.0


def _warm_local_rag():
    # Load the same module and singleton models used by the live retrieval path.
    from agent.rag.retriever import get_embedder, get_reranker

    text = 'Product support startup check'
    get_embedder().embed(text)
    get_reranker().rerank(text, [text])


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动: 校验 ai_config, 启 scheduler; 关闭: 停 scheduler + 关 DB"""
    settings = get_settings()
    from graph.debug_trace import _langfuse_enabled, configure_langfuse
    configure_langfuse(settings)
    logger.info(f'[startup] agent {settings.agent_host}:{settings.agent_port}')
    logger.info(f'[startup] DB: {settings.db_path}')

    # 校验 ai_config 有 4 prompt (KD-6: 端到端前必须)
    cfg = get_ai_config()
    for field in ['intent_prompt', 'refund_prompt', 'return_prompt', 'reply_prompt']:
        if not cfg.get(field):
            logger.warning(f'[startup] ai_config.{field} is EMPTY — Agent will fail')

    # 启 6h 定时任务
    try:
        from scheduler.case_updater import start as start_scheduler
        if settings.scheduler_enabled:
            start_scheduler(interval_hours=settings.scheduler_interval_hours)
    except Exception as e:
        logger.error(f'[startup] scheduler failed: {e}')

    if getattr(settings, 'rag_enabled', False):
        started = time.perf_counter()
        try:
            await asyncio.to_thread(_warm_local_rag)
            logger.info('[startup] local RAG warmup completed in {:.2f}s', time.perf_counter() - started)
        except Exception as exc:
            logger.warning('[startup] local RAG warmup failed ({})', type(exc).__name__)

    if getattr(settings, 'rag_enabled', False) and _langfuse_enabled(settings):
        try:
            from agent.rag.vector_store import probe_index_type
            await asyncio.to_thread(probe_index_type, settings.milvus_host, settings.milvus_port,
                                    settings.milvus_collection)
        except Exception as exc:
            logger.warning(f'[startup] Milvus index telemetry unavailable ({type(exc).__name__})')

    yield

    # 关闭 scheduler
    try:
        from scheduler.case_updater import stop as stop_scheduler
        stop_scheduler()
    except Exception:
        pass

    close_db()
    logger.info('[shutdown] DB closed')


app = FastAPI(
    title='After-Service Agent',
    version='0.1.0',
    description='LangChain + LangGraph + FastAPI agent module',
    lifespan=lifespan
)

# 挂 16 个路由 (3 已有 + 13 新)
# 重要: Node 端 /api/agent/* 代理剥掉 /api/agent 前缀
# 所以 Python 端要 include_router(..., prefix='/api/agent') 还原完整路径
from api.routes.refund_reply import router as refund_reply_router
from api.routes.query import router as query_router
from api.routes.accept import router as accept_router
from api.routes.lingxing import router as lingxing_router
from api.routes.config import router as config_router

app.include_router(refund_reply_router, include_in_schema=False)
app.include_router(query_router, prefix='/api/agent', tags=['query'])
app.include_router(accept_router, prefix='/api/agent', tags=['action'])
app.include_router(lingxing_router, prefix='/api/agent', tags=['lingxing'])
app.include_router(config_router, prefix='/api/agent', tags=['config'])


@app.get('/health')
async def health(settings=Depends(get_settings_dep)):
    return {'ok': True, 'service': 'after-service-agent',
            'marketing_close_policy': 'verified_v2_confidence90',
            'marketing_close_min_confidence': 0.90,
            'intent_classifier_provider': 'ollama_local' if getattr(settings,'intent_local_enabled',False) else 'ai_config',
            'intent_classifier_model': getattr(settings,'intent_local_model',None) if getattr(settings,'intent_local_enabled',False) else None,
            'intent_compact_classifier_model': getattr(settings, 'intent_local_compact_model', None) or None,
            'service_flow_mode': settings.service_flow_mode,
            'mail_context_mode': getattr(settings, 'mail_context_mode', 'off'),
            'rag_product_archive_enabled': getattr(settings, 'rag_product_archive_enabled', False),
            'service_run_budget_seconds': settings.service_run_budget_seconds}


@app.get('/config')
async def get_config(settings=Depends(get_settings_dep)):
    """读 ai_config + .env (调试用)"""
    cfg = get_ai_config()
    return {
        'ai_config': {
            'model': cfg.get('model', ''),
            'base_url': cfg.get('base_url', ''),
            'agent_enabled': cfg.get('agent_enabled', 0),
            'agent_confidence_threshold': cfg.get('agent_confidence_threshold', 0.5),
            'prompt_lengths': {
                'intent': len(cfg.get('intent_prompt', '') or ''),
                'refund': len(cfg.get('refund_prompt', '') or ''),
                'return':  len(cfg.get('return_prompt',  '') or ''),
                'reply':  len(cfg.get('reply_prompt',  '') or '')
            }
        },
        'env': {
            'intent_local_enabled': getattr(settings,'intent_local_enabled',False),
            'intent_local_model': getattr(settings,'intent_local_model',''),
            'service_flow_mode': settings.service_flow_mode,
            'service_run_budget_seconds': settings.service_run_budget_seconds,
            'rag_enabled': settings.rag_enabled,
            'rag_embedding_provider': settings.rag_embedding_provider,
            'bge_model_name': settings.bge_model_name,
            'bge_device': settings.bge_device,
            'bge_reranker_device': settings.effective_bge_reranker_device,
            'bge_endpoint': settings.bge_endpoint or '(local sentence-transformers)',
            'scheduler_enabled': settings.scheduler_enabled,
            'memory_enabled': settings.memory_enabled,
            'memory_recent_turns': settings.memory_recent_turns,
            'memory_summary_trigger_turns': settings.memory_summary_trigger_turns,
            'memory_summary_token_threshold': settings.memory_summary_token_threshold,
            'memory_retention_days': settings.memory_retention_days,
        }
    }


@app.get('/api/agent/mail-runs')
def mail_run_status(conversation_id: str, db=Depends(get_db_dep)):
    from graph.latest_inbound import latest_inbound
    from .mail_runs import list_runs
    latest = latest_inbound(db, conversation_id)
    runs = list_runs(db, conversation_id)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_order_batch'").fetchone():
        recorded = {row['message_id'] for row in runs}
        for batch in db.execute('''SELECT message_id,status FROM image_order_batch
            WHERE conversation_id=? AND status IN ('pending','needs_review')''', (conversation_id,)):
            if batch['message_id'] not in recorded:
                runs.append({'message_id': batch['message_id'], 'attempt': 0,
                             'status': 'waiting' if batch['status'] == 'pending' else 'manual_review',
                             'stage': 'image_order'})
    return {'latest_message_id': latest['message_id'] if latest else None, 'runs': runs}


@app.post('/run')
async def run_agent(body: dict, db=Depends(get_db_dep)):
    from graph.latest_inbound import latest_inbound
    from .mail_runs import _active, claim, finish, progress

    cid = body.get('conversation_id')
    if not cid:
        return {'ok': False, 'error': 'conversation_id required'}
    latest = latest_inbound(db, cid)
    if not latest:
        return {'ok': False, 'error': 'no_email'}
    message_id = latest['message_id']
    if body.get('message_id') and body['message_id'] != message_id:
        return {'ok': False, 'error': 'inbound_changed'}
    image_event = body.get('image_order_event')
    if isinstance(image_event, dict) and image_event.get('target_message_id') and image_event['target_message_id'] != message_id:
        return {'ok': False, 'error': 'image_order_event_stale'}
    token, previous = claim(db, cid, message_id, retry=body.get('regenerate_reply') is True,
                            resume=image_event is not None)
    if not token:
        if image_event is not None and previous['status'] == 'running':
            return {'ok': False, 'error': 'image_order_resume_in_progress'}
        return {'ok': True, 'run_status': previous['status'], 'duplicate': True,
                'suggestion_id': previous['suggestion_id'], 'reused_suggestion': bool(previous['suggestion_id'])}

    tracker = {'stage': 'preparing', 'error_stage': None,
               'write': lambda stage: progress(get_db(), token, stage)}
    context = _active.set(tracker)
    try:
        result = await _run_inbound(body, db, latest)
    except asyncio.CancelledError:
        finish(db, token, {'error': 'run_interrupted'}, tracker['stage'])
        raise
    except Exception as exc:
        logger.error('[mail run] {} failed ({})', tracker['stage'], type(exc).__name__)
        result = {'ok': False, 'error': 'agent_error'}
    finally:
        _active.reset(context)
    finish(db, token, result, tracker['error_stage'] or tracker['stage'], tracker.get('error_code'))
    return result


async def _run_inbound(body, db, email_row):
    """Hello world: 12:00 之后接 LangGraph"""
    wall_started = time.perf_counter()
    conversation_id = body.get('conversation_id', '')
    if not conversation_id:
        return {'ok': False, 'error': 'conversation_id required'}

    conv = db.execute(
        'SELECT email, customer_name FROM conversations WHERE conversation_id=?',
        (conversation_id,)
    ).fetchone()

    if not conv:
        return {'ok': False, 'error': 'no_conversation', 'conversation_id': conversation_id}

    # 解析 order_ids
    import re as _re
    order_ids = [s for s in _re.split(r'[,，\s]+', email_row['order_ids'] or '') if s]

    from graph.image_order_gate import claim_image_resume, finish_image_resume
    image_event = body.get('image_order_event')
    if image_event is not None:
        if not isinstance(image_event, dict):
            return {'ok': False, 'error': 'image_order_event_stale'}
        previous = claim_image_resume(db, image_event, conversation_id, email_row['message_id'])
        if previous is not None:
            return previous

    from graph.image_order_gate import image_order_hold, image_order_revision
    held = image_order_hold(db, conversation_id, email_row['message_id'], email_row['body_text'], order_ids)
    if held:
        response = {'ok': True, **held}
        if image_event is not None:
            finish_image_resume(db, image_event['id'], response)
        from graph.debug_trace import trace_image_order_hold
        await trace_image_order_hold(held, {
            'conversation_id':conversation_id, 'message_id':email_row['message_id'],
            'subject':email_row['subject'], 'body_text':email_row['body_text'], 'order_ids':order_ids,
            'image_order_revision':image_order_revision(db, conversation_id),
            'regenerate_reply':body.get('regenerate_reply') is True and image_event is None,
        })
        return response

    result = None
    if body.get('regenerate_reply') is True and image_event is None:
        from graph.missed_question import saved_clarification
        settings = get_settings()
        known = saved_clarification(db, {
            'conversation_id': conversation_id, 'message_id': email_row['message_id'],
            'subject': email_row['subject'] or '', 'body_text': email_row['body_text'] or '',
            'order_ids': order_ids, 'regenerate_reply': True,
            'image_order_revision': image_order_revision(db, conversation_id),
            'service_flow_mode': settings.service_flow_mode,
            'business_policy_enabled': settings.service_business_rules_enabled,
        })
        if known is not None:
            from graph.nodes.save import run as save
            result = await asyncio.to_thread(save, known)

    if result is None:
        from graph.order_facts import order_financials
        financials = order_financials(db,conversation_id,order_ids)

        memory_thread_id = ''
        if getattr(get_settings(), 'mail_context_mode', 'off') != 'enforce':
            from .memory_preparation import prepare_request_memory
            memory_thread_id = await prepare_request_memory(
                conversation_id=conversation_id,
                email=conv['email'] or '',
                message_id=email_row['message_id'],
                subject=email_row['subject'] or '',
                body_text=email_row['body_text'] or '',
                timeout=MEMORY_PREPARE_TIMEOUT_SECONDS,
            )
        from graph.graph import run_agent
        result = await run_agent(
            conversation_id=conversation_id,
            message_id=email_row['message_id'],
            subject=email_row['subject'] or '',
            body_text=email_row['body_text'] or '',
            order_ids=order_ids,
            order_amount=financials['amount'],
            customer_name=conv['customer_name'] or '',
            customer_email=conv['email'] or '',
            memory_thread_id=memory_thread_id,
            regenerate_reply=body.get('regenerate_reply') is True and image_event is None,
        )

    if result.get('intent') != 'D' and (
            image_event is None or result.get('service_review_reason') == 'deadline_exceeded'):
        from graph.reply_fallback import try_reply_fallback, try_timeout_reply
        try:
            fallback = try_timeout_reply if result.get('service_review_reason') == 'deadline_exceeded' else try_reply_fallback
            result = await asyncio.to_thread(fallback, result)
        except Exception as exc:
            logger.warning('[reply fallback] failed ({})', type(exc).__name__)

    response = {
        'ok': True,
        'conversation_id': conversation_id,
        'intent': result.get('intent'),
        'service_flow_mode': result.get('service_flow_mode'),
        'service_stage': result.get('service_stage'),
        'confidence': result.get('confidence'),
        'problem_label_zh': result.get('problem_label_zh'),
        'problem_category_code': result.get('problem_category_code'),
        'agent_intent_id': result.get('agent_intent_id'),
        'suggestion_id': result.get('suggestion_id'),
        'return_approval': result.get('return_approval'),
        'reused_suggestion': result.get('reused_suggestion',False),
        'refund_id': result.get('refund_id'),
        'return_id': result.get('return_id'),
        'handoff_id': result.get('handoff_id'),
        'error': result.get('error'),
        'deferred': result.get('deferred', False),
        'skipped': result.get('skipped', False),
        'service_review_reason': result.get('service_review_reason'),
        'image_order_status': result.get('image_order_status'),
        'image_order_reason': result.get('image_order_reason'),
        'tokens_used': result.get('tokens_used', 0),
        'latency_ms': result.get('latency_ms', 0),
        'wall_latency_ms': int((time.perf_counter() - wall_started) * 1000),
    }
    if image_event is not None:
        finish_image_resume(db, image_event['id'], response)
    return response


if __name__ == '__main__':
    import uvicorn
    settings = get_settings()
    uvicorn.run('app.main:app', host=settings.agent_host, port=settings.agent_port, reload=True)
