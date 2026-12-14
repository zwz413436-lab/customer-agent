# agent/graph/nodes/case_group.py
# T-2.4 (Python 版): linkOrCreateCaseGroup

from datetime import datetime
from ..state import AgentState
from app.db import get_db


def run(state: AgentState) -> AgentState:
    db = get_db()
    email = state.get('customer_email') or ''
    if not email:
        return {**state}  # 没邮箱, 不串联

    sku = state.get('product_sku') or ''

    # 查 open case
    open_row = db.execute(
        """
        SELECT id, total_attempts FROM case_groups
        WHERE customer_email=? AND product_sku=? AND status='open'
        ORDER BY first_open_at DESC LIMIT 1
        """,
        (email, sku)
    ).fetchone()

    case_group_id = None
    if open_row:
        db.execute(
            """
            UPDATE case_groups
            SET total_attempts = total_attempts + 1,
                last_close_at = datetime('now','localtime')
            WHERE id=?
            """,
            (open_row['id'],)
        )
        case_group_id = open_row['id']
    else:
        # 新建
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        cur = db.execute(
            """
            INSERT INTO case_groups
              (customer_email, product_sku, product_series, first_open_at, status, total_attempts, root_cause)
            VALUES (?, ?, ?, ?, 'open', 1, ?)
            """,
            (email, sku, state.get('product_series') or '', now, state.get('problem_subcategory_code') or '')
        )
        case_group_id = cur.lastrowid

    # 根据 intent 预填 handoff_reason (下游 feishu_handoff 节点用)
    intent = state.get('intent')
    handoff_reason = None
    if intent == 'D':
        handoff_reason = 'cooperation'
    elif intent == 'E':
        handoff_reason = 'test_product'
    elif intent == 'F' or intent is None:
        handoff_reason = 'no_order_id'
    elif state.get('error'):
        # advisor 校验失败 → 后续 feishu_handoff 节点写 reason=llm_error
        handoff_reason = 'llm_error'

    return {**state, 'case_group_id': case_group_id, 'handoff_reason': handoff_reason}
