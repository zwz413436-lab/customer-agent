# agent/scheduler/case_updater.py
# 6h 定时任务: 扫 follow_ups / review_requests 到期, 写 handoffs, 发飞书
# 与 spec v2 KD-9 一致

import logging
from datetime import datetime, timedelta
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from app.db import get_db, get_ai_config
from app.config import get_settings

logger = logging.getLogger(__name__)

REVIEW_REQUEST_GRACE_DAYS = 7  # 索评邮件发后 7 天没回就提醒
DEFAULT_INTERVAL_HOURS = 6


def _now_str() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _write_handoff(db, conversation_id: str, handoff_id_in_state: Optional[int] = None,
                   reason: str = 'follow_up_due', extra: dict = None) -> int:
    """写一条 agent_handoffs, 返 lastrowid"""
    cur = db.execute(
        """
        INSERT INTO agent_handoffs
          (conversation_id, agent_intent_id, handoff_reason, urgency, suggested_action)
        VALUES (?, NULL, ?, 'normal', ?)
        """,
        (conversation_id, reason, extra.get('suggested_action', '') if extra else '')
    )
    return cur.lastrowid


def _notify_feishu(webhook_url: str, handoff_reason: str, customer_name: str,
                   customer_email: str, subject: str, snippet: str,
                   suggested_action: str, problem_category: str = '') -> dict:
    """发飞书 webhook, 返 {ok, response}"""
    import httpx
    color_map = {
        'cooperation': 'blue', 'test_product': 'purple', 'no_order_id': 'orange',
        'llm_error': 'red', 'low_confidence': 'orange', 'follow_up_due': 'blue',
    }
    title_map = {
        'cooperation': '🤝 商务合作', 'test_product': '🎁 测品/媒体合作',
        'no_order_id': '❓ 无订单号', 'llm_error': '⚠️ LLM 异常',
        'low_confidence': '⚠️ 低置信度', 'follow_up_due': '📅 回访/索评到期',
    }
    color = color_map.get(handoff_reason, 'blue')
    title = title_map.get(handoff_reason, handoff_reason)
    card = {
        'msg_type': 'interactive',
        'card': {
            'header': {'template': color, 'title': {'tag': 'plain_text', 'content': title}},
            'elements': [
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"客户: {customer_name or '?'} <{customer_email or '?'}>"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"主题: {subject or ''}"}},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"摘要: {(snippet or '')[:200]}"}},
                {'tag': 'hr'},
                {'tag': 'div', 'text': {'tag': 'plain_text', 'content': f"建议: {suggested_action}"}}
            ]
        }
    }
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(webhook_url, json=card)
            return {'ok': resp.status_code < 300, 'status': resp.status_code, 'response': resp.text[:200]}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:200]}


async def _scan_due_follow_ups(db) -> list[dict]:
    """扫到期的回访"""
    rows = db.execute(
        """
        SELECT f.id, f.conversation_id, f.follow_type, f.scheduled_at, f.notes,
               c.customer_name, c.email, c.last_subject, c.body_text
        FROM follow_ups f
        JOIN conversations c ON c.conversation_id = f.conversation_id
        WHERE f.scheduled_at <= datetime('now','localtime') AND (f.completed_at = '' OR f.completed_at IS NULL)
        LIMIT 50
        """
    ).fetchall()
    return [dict(r) for r in rows]


async def _scan_stale_review_requests(db) -> list[dict]:
    """扫索评邮件发后 7 天没回应的"""
    rows = db.execute(
        """
        SELECT r.id, r.conversation_id, r.order_id, r.requested_at, r.amazon_review_url,
               c.customer_name, c.email, c.last_subject, c.body_text
        FROM review_requests r
        JOIN conversations c ON c.conversation_id = r.conversation_id
        WHERE r.status = 'pending'
          AND r.requested_at <= datetime('now', '-' || ? || ' days')
        LIMIT 50
        """,
        (REVIEW_REQUEST_GRACE_DAYS,)
    ).fetchall()
    return [dict(r) for r in rows]


async def tick():
    """6h tick: 扫两张表 → 写 handoffs → 发飞书 (如果 webhook 配了)"""
    logger.info('[case_updater] tick start')
    db = get_db()
    settings = get_settings()
    cfg = get_ai_config()
    webhook = (cfg.get('feishu_webhook_url') or '').strip() or settings.feishu_webhook_url

    # 1. follow_ups
    try:
        due_followups = await _scan_due_follow_ups(db)
    except Exception as e:
        logger.error(f'[case_updater] follow_up scan failed: {e}')
        due_followups = []
    logger.info(f'[case_updater] follow_ups due: {len(due_followups)}')
    for f in due_followups:
        try:
            suggested = f"回访 {f['follow_type']} (计划 {f['scheduled_at']}): {f['notes'] or ''}"
            handoff_id = _write_handoff(db, f['conversation_id'], reason='follow_up_due',
                                        extra={'suggested_action': suggested})
            if webhook:
                r = _notify_feishu(webhook, 'follow_up_due',
                                    f.get('customer_name') or '', f.get('email') or '',
                                    f.get('last_subject') or '', f.get('body_text') or '',
                                    suggested)
                db.execute(
                    "UPDATE agent_handoffs SET feishu_response=?, feishu_webhook_sent=? WHERE id=?",
                    (str(r)[:500], 1 if r.get('ok') else 0, handoff_id)
                )
        except Exception as e:
            logger.error(f'[case_updater] follow_up {f["id"]} failed: {e}')

    # 2. review_requests
    try:
        stale_reviews = await _scan_stale_review_requests(db)
    except Exception as e:
        logger.error(f'[case_updater] review scan failed: {e}')
        stale_reviews = []
    logger.info(f'[case_updater] review_requests stale: {len(stale_reviews)}')
    for r in stale_reviews:
        try:
            suggested = f"索评邮件 {r['requested_at']} 发出, {REVIEW_REQUEST_GRACE_DAYS} 天没回应, 请客服人工跟进"
            handoff_id = _write_handoff(db, r['conversation_id'], reason='follow_up_due',
                                        extra={'suggested_action': suggested})
            if webhook:
                fr = _notify_feishu(webhook, 'follow_up_due',
                                    r.get('customer_name') or '', r.get('email') or '',
                                    r.get('last_subject') or '', r.get('body_text') or '',
                                    suggested)
                db.execute(
                    "UPDATE agent_handoffs SET feishu_response=?, feishu_webhook_sent=? WHERE id=?",
                    (str(fr)[:500], 1 if fr.get('ok') else 0, handoff_id)
                )
        except Exception as e:
            logger.error(f'[case_updater] review {r["id"]} failed: {e}')

    db.commit()
    # Retry durable memory deliveries and enforce inactivity retention. These
    # operations are isolated from the case scheduler's business outcome.
    try:
        from graph.memory import get_memory_manager

        memory = get_memory_manager()
        delivered = memory.process_outbox(db)
        purged = memory.purge_inactive()
        logger.info('[case_updater] memory delivered=%s purged=%s', delivered, purged)
    except Exception as e:
        logger.error(f'[case_updater] memory maintenance failed: {e}')
    logger.info('[case_updater] tick done')


# 单例 scheduler
_scheduler: Optional[AsyncIOScheduler] = None


def start(interval_hours: float = DEFAULT_INTERVAL_HOURS) -> AsyncIOScheduler:
    """启动 scheduler, 启动后 60s 第一次跑, 之后每 interval_hours 跑"""
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    settings = get_settings()
    if not settings.scheduler_enabled:
        logger.info('[case_updater] scheduler disabled (SCHEDULER_ENABLED=false)')
        return None

    sched = AsyncIOScheduler()
    sched.add_job(
        tick,
        'interval',
        hours=interval_hours,
        id='case_updater_tick',
        replace_existing=True,
        max_instances=1,
        next_run_time=datetime.now() + timedelta(seconds=60)  # 启动后 60s 第一次
    )
    sched.start()
    _scheduler = sched
    logger.info(f'[case_updater] scheduler started, interval={interval_hours}h, first run in 60s')
    return sched


def stop():
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info('[case_updater] scheduler stopped')
