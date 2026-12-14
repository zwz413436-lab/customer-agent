# agent/api/routes/query.py
# 5 个 GET 端点: 查 9 张表

from fastapi import APIRouter, Query
from app.db import get_db
from api.schemas import (
    SuggestionItem, RefundItem, ReturnItem, HandoffItem,
    IntentItem, CaseItem, RefundsReturnsResponse
)

router = APIRouter()


def _row_to_dict(row) -> dict:
    """sqlite3.Row → dict"""
    return dict(row) if row else {}


@router.get('/suggestions', response_model=list[SuggestionItem])
async def get_suggestions(conversation_id: str = Query(...)):
    """查某 conv 的所有草稿 (reply / status_answer / refund_plan / return_plan)"""
    db = get_db()
    rows = db.execute(
        """SELECT id, conversation_id, suggestion_type, payload, editor_text, status,
                  case_group_id, created_at
           FROM agent_suggestions
           WHERE conversation_id=?
           ORDER BY id DESC""",
        (conversation_id,)
    ).fetchall()
    return [SuggestionItem(**dict(r)) for r in rows]


@router.get('/refunds-returns', response_model=RefundsReturnsResponse)
async def get_refunds_returns(conversation_id: str = Query(...)):
    """查某 conv 的退款 + 退货"""
    db = get_db()
    refunds = db.execute(
        """SELECT id, conversation_id, order_id, refund_method, action_type,
                  refund_amount, currency, discount_pct, status, warranty_status
           FROM refunds WHERE conversation_id=? ORDER BY id DESC""",
        (conversation_id,)
    ).fetchall()
    returns = db.execute(
        """SELECT id, conversation_id, order_id, action_type, return_method, warehouse,
                  product_condition, product_sku, product_name, status
           FROM returns WHERE conversation_id=? ORDER BY id DESC""",
        (conversation_id,)
    ).fetchall()
    return RefundsReturnsResponse(
        refunds=[RefundItem(**dict(r)) for r in refunds],
        returns=[ReturnItem(**dict(r)) for r in returns]
    )


@router.get('/handoffs', response_model=list[HandoffItem])
async def get_handoffs(conversation_id: str = Query(...)):
    """查某 conv 的转人工记录"""
    db = get_db()
    rows = db.execute(
        """SELECT id, conversation_id, handoff_reason, urgency,
                  feishu_webhook_sent, feishu_response
           FROM agent_handoffs
           WHERE conversation_id=?
           ORDER BY id DESC""",
        (conversation_id,)
    ).fetchall()
    return [HandoffItem(**dict(r)) for r in rows]


@router.get('/intents', response_model=list[IntentItem])
async def get_intents(conversation_id: str = Query(...)):
    """查某 conv 的分类历史"""
    db = get_db()
    rows = db.execute(
        """SELECT id, conversation_id, intent, confidence, urgency,
                  json_extract(intent_detail, '$.problem_label_zh') AS problem_label_zh,
                  tokens_used, error
           FROM agent_intents
           WHERE conversation_id=?
           ORDER BY id DESC""",
        (conversation_id,)
    ).fetchall()
    return [IntentItem(**dict(r)) for r in rows]


@router.get('/cases', response_model=list[CaseItem])
async def get_cases(customer_email: str = Query(...)):
    """查某客户的 case 串联"""
    db = get_db()
    rows = db.execute(
        """SELECT id, customer_email, product_sku, product_series, status,
                  total_attempts, root_cause
           FROM case_groups
           WHERE customer_email=?
           ORDER BY id DESC""",
        (customer_email,)
    ).fetchall()
    return [CaseItem(**dict(r)) for r in rows]
