# agent/api/routes/accept.py
# 7 个 POST 端点: 客服审批

import json
import logging

from fastapi import APIRouter, HTTPException
from app.db import get_db, transaction
from graph.memory import (
    SHARED_NAMESPACE,
    enqueue_outbox,
    ensure_business_schema,
    get_memory_manager,
)
from api.schemas import (
    AcceptSuggestionRequest, RejectSuggestionRequest,
    ApproveRefundRequest, RejectRefundRequest,
    ApproveReturnRequest, RejectReturnRequest,
    CompleteFollowUpRequest, MarkReviewedRequest,
    SimpleOk
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _row_or_404(db, table: str, row_id: int) -> dict:
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"{table}#{row_id} not found")
    return dict(row)


def _suggestion_content(row: dict, editor_text: str = '') -> str:
    if (editor_text or '').strip():
        return editor_text.strip()
    payload = row.get('payload') or ''
    try:
        parsed = json.loads(payload)
        if isinstance(parsed, dict) and parsed.get('draft'):
            return str(parsed['draft'])
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return str(payload)


def _suggestion_namespace(suggestion_type: str) -> str:
    if suggestion_type == 'refund_plan':
        return 'refund_advisor'
    if suggestion_type == 'return_plan':
        return 'return_advisor'
    return 'support_reply'


def _flush_memory(conversation_id: str) -> None:
    try:
        get_memory_manager().process_outbox(get_db(), conversation_id)
    except Exception as exc:
        # The business mutation already committed and the pending outbox is the
        # retry contract. Memory availability must not change approval results.
        logger.warning('memory outbox flush failed for %s: %s', conversation_id, exc)


@router.post('/suggestion/{suggestion_id}/accept', response_model=SimpleOk)
async def accept_suggestion(suggestion_id: int, body: AcceptSuggestionRequest):
    """客服接受草稿"""
    db = get_db()
    ensure_business_schema(db)
    with transaction() as tx:
        row = _row_or_404(tx, 'agent_suggestions', suggestion_id)
        from graph.image_order_gate import suggestion_image_hold
        media_hold = suggestion_image_hold(tx, row)
        if media_hold:
            raise HTTPException(409, media_hold)
        tx.execute(
            """UPDATE agent_suggestions
               SET status='accepted', editor_text=?, reviewed_by=?, reviewed_at=datetime('now','localtime')
               WHERE id=?""",
            (body.editor_text, body.reviewed_by, suggestion_id)
        )
        if row['suggestion_type'] in ('reply', 'status_answer'):
            enqueue_outbox(
                tx, conversation_id=row['conversation_id'],
                event_key=f'suggestion:{suggestion_id}:accepted',
                namespace=SHARED_NAMESPACE, event_kind='approved_reply', role='agent',
                content=_suggestion_content(row, body.editor_text),
                metadata={'suggestion_type': row['suggestion_type'], 'reviewed_by': body.reviewed_by},
            )
    _flush_memory(row['conversation_id'])
    return SimpleOk(ok=True, updated=1)


@router.post('/suggestion/{suggestion_id}/reject', response_model=SimpleOk)
async def reject_suggestion(suggestion_id: int, body: RejectSuggestionRequest):
    """客服拒绝草稿"""
    db = get_db()
    ensure_business_schema(db)
    with transaction() as tx:
        row = _row_or_404(tx, 'agent_suggestions', suggestion_id)
        tx.execute(
            """UPDATE agent_suggestions
               SET status='rejected', reject_reason=?, reviewed_by=?, reviewed_at=datetime('now','localtime')
               WHERE id=?""",
            (body.reason, body.reviewed_by, suggestion_id)
        )
        enqueue_outbox(
            tx, conversation_id=row['conversation_id'],
            event_key=f'suggestion:{suggestion_id}:rejected',
            namespace=_suggestion_namespace(row['suggestion_type']),
            event_kind='negative_constraint', role='system',
            content=f"被拒绝方案: {_suggestion_content(row)}\n原因: {body.reason or ''}",
            metadata={'suggestion_type': row['suggestion_type'], 'reviewed_by': body.reviewed_by},
        )
    _flush_memory(row['conversation_id'])
    return SimpleOk(ok=True, updated=1)


@router.post('/refund/{refund_id}/approve', response_model=SimpleOk)
async def approve_refund(refund_id: int, body: ApproveRefundRequest):
    """客服批准退款"""
    db = get_db()
    ensure_business_schema(db)
    with transaction() as tx:
        row = _row_or_404(tx, 'refunds', refund_id)
        tx.execute(
            "UPDATE refunds SET status='approved', approved_by=?, notes=? WHERE id=?",
            (body.approved_by, body.notes, refund_id)
        )
        payload = {**row, 'status': 'approved', 'approved_by': body.approved_by, 'notes': body.notes}
        enqueue_outbox(
            tx, conversation_id=row['conversation_id'], event_key=f'refunds:{refund_id}:approved',
            namespace=SHARED_NAMESPACE, event_kind='approved_action', role='agent',
            content=json.dumps(payload, ensure_ascii=False, default=str),
            metadata={'source_table': 'refunds', 'record_id': refund_id},
        )
    _flush_memory(row['conversation_id'])
    return SimpleOk(ok=True, updated=1)


@router.post('/refund/{refund_id}/reject', response_model=SimpleOk)
async def reject_refund(refund_id: int, body: RejectRefundRequest):
    """客服拒绝退款"""
    db = get_db()
    ensure_business_schema(db)
    with transaction() as tx:
        row = _row_or_404(tx, 'refunds', refund_id)
        tx.execute(
            "UPDATE refunds SET status='rejected', approved_by=?, notes=? WHERE id=?",
            (body.approved_by, body.notes, refund_id)
        )
        payload = {**row, 'status': 'rejected', 'approved_by': body.approved_by, 'notes': body.notes}
        enqueue_outbox(
            tx, conversation_id=row['conversation_id'], event_key=f'refunds:{refund_id}:rejected',
            namespace='refund_advisor', event_kind='negative_constraint', role='system',
            content=json.dumps(payload, ensure_ascii=False, default=str),
            metadata={'source_table': 'refunds', 'record_id': refund_id},
        )
    _flush_memory(row['conversation_id'])
    return SimpleOk(ok=True, updated=1)


@router.post('/return/{return_id}/approve', response_model=SimpleOk)
async def approve_return(return_id: int, body: ApproveReturnRequest):
    """客服批准退货"""
    db = get_db()
    ensure_business_schema(db)
    with transaction() as tx:
        row = _row_or_404(tx, 'returns', return_id)
        tx.execute(
            "UPDATE returns SET status='approved', approved_by=?, notes=? WHERE id=?",
            (body.approved_by, body.notes, return_id)
        )
        payload = {**row, 'status': 'approved', 'approved_by': body.approved_by, 'notes': body.notes}
        enqueue_outbox(
            tx, conversation_id=row['conversation_id'], event_key=f'returns:{return_id}:approved',
            namespace=SHARED_NAMESPACE, event_kind='approved_action', role='agent',
            content=json.dumps(payload, ensure_ascii=False, default=str),
            metadata={'source_table': 'returns', 'record_id': return_id},
        )
    _flush_memory(row['conversation_id'])
    return SimpleOk(ok=True, updated=1)


@router.post('/return/{return_id}/reject', response_model=SimpleOk)
async def reject_return(return_id: int, body: RejectReturnRequest):
    """客服拒绝退货"""
    db = get_db()
    ensure_business_schema(db)
    with transaction() as tx:
        row = _row_or_404(tx, 'returns', return_id)
        tx.execute(
            "UPDATE returns SET status='rejected', approved_by=?, notes=? WHERE id=?",
            (body.approved_by, body.notes, return_id)
        )
        payload = {**row, 'status': 'rejected', 'approved_by': body.approved_by, 'notes': body.notes}
        enqueue_outbox(
            tx, conversation_id=row['conversation_id'], event_key=f'returns:{return_id}:rejected',
            namespace='return_advisor', event_kind='negative_constraint', role='system',
            content=json.dumps(payload, ensure_ascii=False, default=str),
            metadata={'source_table': 'returns', 'record_id': return_id},
        )
    _flush_memory(row['conversation_id'])
    return SimpleOk(ok=True, updated=1)


@router.post('/follow-up/{follow_up_id}/complete', response_model=SimpleOk)
async def complete_follow_up(follow_up_id: int, body: CompleteFollowUpRequest):
    """标记回访完成"""
    db = get_db()
    _row_or_404(db, 'follow_ups', follow_up_id)
    db.execute(
        """UPDATE follow_ups
           SET completed_at=datetime('now','localtime'), notes=?
           WHERE id=?""",
        (body.notes, follow_up_id)
    )
    db.commit()
    return SimpleOk(ok=True, updated=1)


@router.post('/review-request/{review_id}/mark-reviewed', response_model=SimpleOk)
async def mark_reviewed(review_id: int, body: MarkReviewedRequest):
    """标记索评请求已处理"""
    db = get_db()
    _row_or_404(db, 'review_requests', review_id)
    db.execute(
        """UPDATE review_requests
           SET status='reviewed', reviewed_at=datetime('now','localtime'),
               amazon_review_url=COALESCE(NULLIF(?, ''), amazon_review_url)
           WHERE id=?""",
        (body.amazon_review_url, review_id)
    )
    db.commit()
    return SimpleOk(ok=True, updated=1)
