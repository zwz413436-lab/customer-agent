# agent/app/main.py
# FastAPI app 入口
# 现阶段只有 /run /run/batch hello world, 业务逻辑 12:00 之后再加

from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends
from loguru import logger

from .config import get_settings
from .db import get_db, get_ai_config, close_db
from .deps import get_settings_dep, get_db_dep


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动: 校验 ai_config; 关闭: 关 DB"""
    settings = get_settings()
    logger.info(f'[startup] agent {settings.agent_host}:{settings.agent_port}')
    logger.info(f'[startup] DB: {settings.db_path}')

    # 校验 ai_config 有 4 prompt (KD-6: 端到端前必须)
    cfg = get_ai_config()
    for field in ['intent_prompt', 'refund_prompt', 'return_prompt', 'reply_prompt']:
        if not cfg.get(field):
            logger.warning(f'[startup] ai_config.{field} is EMPTY — Agent will fail')

    yield

    close_db()
    logger.info('[shutdown] DB closed')


app = FastAPI(
    title='After-Service Agent',
    version='0.1.0',
    description='LangChain + LangGraph + FastAPI agent module',
    lifespan=lifespan
)


@app.get('/health')
async def health():
    return {'ok': True, 'service': 'after-service-agent'}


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
            'rag_enabled': settings.rag_enabled,
            'rag_embedding_provider': settings.rag_embedding_provider,
            'bge_model_name': settings.bge_model_name,
            'bge_device': settings.bge_device,
            'bge_endpoint': settings.bge_endpoint or '(local sentence-transformers)',
            'scheduler_enabled': settings.scheduler_enabled
        }
    }


@app.post('/run')
async def run_agent(body: dict, db=Depends(get_db_dep)):
    """Hello world: 12:00 之后接 LangGraph"""
    conversation_id = body.get('conversation_id', '')
    if not conversation_id:
        return {'ok': False, 'error': 'conversation_id required'}

    conv = db.execute(
        'SELECT email, customer_name FROM conversations WHERE conversation_id=?',
        (conversation_id,)
    ).fetchone()

    if not conv:
        return {'ok': False, 'error': 'no_conversation', 'conversation_id': conversation_id}

    # 读最新收件 (LangGraph 入口)
    email_row = db.execute(
        """
        SELECT message_id, subject, body_text, order_ids
        FROM emails
        WHERE conversation_id=? AND direction='收'
        ORDER BY email_time DESC LIMIT 1
        """,
        (conversation_id,)
    ).fetchone()
    if not email_row:
        return {'ok': False, 'error': 'no_email', 'conversation_id': conversation_id}

    # 解析 order_ids
    import re as _re
    order_ids = [s for s in _re.split(r'[,，\s]+', email_row['order_ids'] or '') if s]

    from graph.memory import build_thread_id, prepare_for_run
    try:
        memory_thread_id = prepare_for_run(
            db,
            conversation_id=conversation_id,
            email=conv['email'] or '',
            message_id=email_row['message_id'],
            subject=email_row['subject'] or '',
            body_text=email_row['body_text'] or '',
        )
    except Exception as exc:
        logger.warning(f'[memory] prepare failed, continuing without persisted context: {type(exc).__name__}')
        memory_thread_id = build_thread_id(conv['email'] or '', conversation_id)

    # 调 LangGraph
    from graph.graph import run_agent
    result = await run_agent(
        conversation_id=conversation_id,
        message_id=email_row['message_id'],
        subject=email_row['subject'] or '',
        body_text=email_row['body_text'] or '',
        order_ids=order_ids,
        order_amount=0.0,  # 暂未从 orders 查, 后续可加
        customer_name=conv['customer_name'] or '',
        customer_email=conv['email'] or '',
        memory_thread_id=memory_thread_id,
    )

    return {
        'ok': True,
        'conversation_id': conversation_id,
        'intent': result.get('intent'),
        'confidence': result.get('confidence'),
        'problem_label_zh': result.get('problem_label_zh'),
        'problem_category_code': result.get('problem_category_code'),
        'agent_intent_id': result.get('agent_intent_id'),
        'suggestion_id': result.get('suggestion_id'),
        'refund_id': result.get('refund_id'),
        'return_id': result.get('return_id'),
        'handoff_id': result.get('handoff_id'),
        'error': result.get('error'),
        'tokens_used': result.get('tokens_used', 0),
        'latency_ms': result.get('latency_ms', 0),
    }


if __name__ == '__main__':
    import uvicorn
    settings = get_settings()
    uvicorn.run('app.main:app', host=settings.agent_host, port=settings.agent_port, reload=True)
