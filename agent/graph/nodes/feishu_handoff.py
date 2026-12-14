# agent/graph/nodes/feishu_handoff.py
# T-2.9 (Python 版): D/E/F + 校验失败 → 转人工, 飞书 webhook

import httpx
from ..state import AgentState
from app.config import get_settings
from app.db import get_db, get_ai_config

COLOR_MAP = {
    'cooperation':    'blue',
    'test_product':   'purple',
    'no_order_id':    'orange',
    'llm_error':      'red',
    'low_confidence': 'orange',
    'follow_up_due':  'blue',
}
TITLE_MAP = {
    'cooperation':    '🤝 商务合作',
    'test_product':   '🎁 测品/媒体合作',
    'no_order_id':    '❓ 无订单号',
    'llm_error':      '⚠️ LLM 异常',
    'low_confidence': '⚠️ 低置信度',
    'follow_up_due':  '📅 回访/索评到期',
}
RETRY_DELAYS = [0, 1000, 4000, 16000]  # ms


def _build_card(state: AgentState, handoff_reason: str, db_id: int):
    color = COLOR_MAP.get(handoff_reason, 'blue')
    title = TITLE_MAP.get(handoff_reason, handoff_reason)
    return {
        'msg_type': 'interactive',
        'card': {
            'header': {'template': color, 'title': {'tag': 'plain_text', 'content': title}},
            'elements': [
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"客户: {state.get('customer_name') or '?'} <{state.get('customer_email') or '?'}>"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"主题: {state.get('subject') or ''}"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"摘要: {(state.get('body_text') or '')[:200]}"}},
                {'tag': 'hr'},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"建议: {_suggested_action(state, handoff_reason)}"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"产品: {state.get('product_series') or ''} {state.get('product_sku') or ''}"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"问题: {state.get('problem_category_code') or ''}"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"紧急度: {state.get('urgency') or 'normal'}"}},
                {'tag': 'note', 'elements': [{'tag': 'plain_text', 'content': f"agent_intent_id={db_id}"}]}
            ]
        }
    }


def _suggested_action(state: AgentState, handoff_reason: str) -> str:
    if handoff_reason == 'cooperation':
        return '转销售团队跟进'
    if handoff_reason == 'test_product':
        return '转市场团队跟进'
    if handoff_reason == 'no_order_id':
        return '需要客户补充订单号'
    if handoff_reason == 'llm_error':
        return f'LLM 异常: {state.get("error")}'
    if handoff_reason == 'low_confidence':
        return f'LLM 置信度 {state.get("confidence")} 偏低, 需人工确认'
    if handoff_reason == 'follow_up_due':
        return '回访/索评到期'
    return '人工确认'


async def run_async(state: AgentState) -> AgentState:
    """异步版 (LangGraph 用)"""
    import asyncio
    return await asyncio.get_event_loop().run_in_executor(None, _run_sync, state)


def run(state: AgentState) -> AgentState:
    """同步版 — LangGraph node 入口 (实际 HTTP POST 是 I/O, 但 state graph 同步)"""
    return _run_sync(state)


def _run_sync(state: AgentState) -> AgentState:
    settings = get_settings()
    # 优先从 ai_config 表读 (Node 端配的), 兜底用 .env
    cfg = get_ai_config()
    webhook = (cfg.get('feishu_webhook_url') or '').strip() or settings.feishu_webhook_url

    # 无论 webhook 是否配, 都先写 agent_handoffs (记录 handoff 事件)
    db = get_db()
    reason = state.get('handoff_reason') or 'llm_error'
    cur = db.execute(
        """
        INSERT INTO agent_handoffs
          (conversation_id, handoff_reason, urgency, suggested_action,
           product_sku, product_series, problem_category_code)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            reason,
            state.get('urgency') or 'normal',
            _suggested_action(state, reason),
            state.get('product_sku') or '',
            state.get('product_series') or '',
            state.get('problem_category_code') or ''
        )
    )
    handoff_id = cur.lastrowid

    if not webhook:
        # 没配 webhook, 标记一下但仍记录 handoff
        db.execute(
            "UPDATE agent_handoffs SET feishu_response=? WHERE id=?",
            ('no_webhook_url', handoff_id)
        )
        return {**state, 'handoff_id': handoff_id, 'feishu_response': 'no_webhook_url'}

    card = _build_card(state, reason, handoff_id)

    # 3 次重试
    last_err = ''
    for delay in RETRY_DELAYS:
        if delay:
            import time
            time.sleep(delay / 1000.0)
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(webhook, json=card)
                if resp.status_code < 300:
                    db.execute(
                        """
                        UPDATE agent_handoffs
                        SET feishu_webhook_sent=1, feishu_response=?, feishu_sent_at=datetime('now','localtime')
                        WHERE id=?
                        """,
                        (resp.text[:500], handoff_id)
                    )
                    return {
                        **state,
                        'handoff_id': handoff_id,
                        'feishu_response': resp.text[:500]
                    }
                last_err = f'status_{resp.status_code}'
        except Exception as e:
            last_err = f'{e.__class__.__name__}:{e}'[:200]

    # 重试耗尽
    db.execute(
        "UPDATE agent_handoffs SET feishu_response=? WHERE id=?",
        (f'retry_exhausted:{last_err}', handoff_id)
    )
    return {
        **state,
        'handoff_id': handoff_id,
        'feishu_response': f'retry_exhausted:{last_err}'
    }
