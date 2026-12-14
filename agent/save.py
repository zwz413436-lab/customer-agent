# agent/graph/nodes/save.py
# 落 9 张表: agent_intents + agent_suggestions + refunds / returns / agent_handoffs
# case_group / follow_ups / review_requests 由其他节点独立处理

import json
from ..state import AgentState
from app.db import get_db


def _maybe_write_handoff(state: AgentState, agent_intent_id: int) -> int:
    """D/E/F (或 advisor 校验失败) → 写 agent_handoffs"""
    handoff_reason = state.get('handoff_reason') or state.get('error') and 'llm_error'
    if not handoff_reason:
        return None
    # 如果只是 error 没显式 handoff_reason, 用 llm_error 兜底
    if not state.get('handoff_reason') and state.get('error'):
        handoff_reason = 'llm_error'

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO agent_handoffs
          (conversation_id, agent_intent_id, handoff_reason, urgency,
           suggested_action, deep_link, product_sku, product_series,
           problem_category_code, feishu_response)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            handoff_reason,
            state.get('urgency') or 'normal',
            state.get('error') or '',
            '',
            state.get('product_sku') or '',
            state.get('product_series') or '',
            state.get('problem_category_code') or '',
            state.get('feishu_response') or ''
        )
    )
    return cur.lastrowid


def _maybe_update_suggestion(state: AgentState, agent_intent_id: int) -> int:
    """A/B/F 类: 写 agent_suggestions (A=reply, B=status_answer, F=reply 含 ask_for_order_id action)"""
    intent = state.get('intent')
    if intent not in ('A', 'B', 'F'):
        return None

    if intent == 'A':
        stype = 'reply'
        payload = state.get('reply_draft') or ''
    elif intent == 'B':
        stype = 'status_answer'
        payload = json.dumps({
            'draft': state.get('reply_draft') or '',
            'order_info': state.get('order_info') or {}
        }, ensure_ascii=False)
    else:  # F: 用 reply 类型, payload 标 action=ask_for_order_id (避免 DB CHECK 冲突)
        stype = 'reply'
        payload = json.dumps({
            'action': 'ask_for_order_id',
            'draft': state.get('reply_draft') or ''
        }, ensure_ascii=False)

    db = get_db()
    cur = db.execute(
        """
        INSERT INTO agent_suggestions
          (conversation_id, agent_intent_id, suggestion_type, payload,
           problem_category_code, problem_subcategory_code, case_group_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            stype,
            payload,
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id')
        )
    )
    return cur.lastrowid


def _maybe_write_refund(state: AgentState, agent_intent_id: int) -> int:
    """C-退: 写 refunds"""
    if state.get('intent') != 'C' or not state.get('refund_plan'):
        return None
    plan = state['refund_plan']
    db = get_db()
    cur = db.execute(
        """
        INSERT INTO refunds
          (conversation_id, agent_intent_id, order_id, refund_method, action_type,
           refund_amount, currency, discount_pct, problem_category_code,
           problem_subcategory_code, case_group_id, damaged_qty, damaged_pct,
           photo_provided, video_provided, warranty_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            (state.get('order_ids') or [''])[0],
            plan.get('refund_method') or 'online',
            plan.get('action_type'),
            plan.get('refund_amount') or 0,
            plan.get('currency') or 'USD',
            plan.get('discount_pct') or 0,
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id'),
            state.get('damaged_qty') or 0,
            state.get('damaged_pct') or 0,
            1 if plan.get('photo_provided') else 0,
            0,
            plan.get('warranty_status') or state.get('warranty_status') or ''
        )
    )

    # 也写 agent_suggestions (refund_plan 类型)
    db.execute(
        """
        INSERT INTO agent_suggestions
          (conversation_id, agent_intent_id, suggestion_type, payload,
           problem_category_code, problem_subcategory_code, case_group_id)
        VALUES (?,?, 'refund_plan', ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            json.dumps({**plan, 'refund_id': cur.lastrowid}, ensure_ascii=False),
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id')
        )
    )
    return cur.lastrowid


def _maybe_write_return(state: AgentState, agent_intent_id: int) -> int:
    """C-退/换: 写 returns"""
    if state.get('intent') != 'C' or not state.get('return_plan'):
        return None
    plan = state['return_plan']
    db = get_db()
    cur = db.execute(
        """
        INSERT INTO returns
          (conversation_id, agent_intent_id, order_id, action_type, return_method, warehouse,
           product_condition, mcf_tracking_number, product_sku, product_name,
           problem_category_code, problem_subcategory_code, case_group_id,
           damaged_qty, damaged_pct, photo_provided, video_provided, warranty_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            (state.get('order_ids') or [''])[0],
            plan.get('action_type'),
            plan.get('return_method'),
            plan.get('warehouse') or '',
            plan.get('product_condition') or '',
            plan.get('mcf_tracking_number') or '',
            plan.get('product_sku') or '',
            plan.get('product_name') or '',
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id'),
            plan.get('damaged_qty') or 0,
            plan.get('damaged_pct') or 0,
            1 if plan.get('photo_provided') else 0,
            0,
            plan.get('warranty_status') or state.get('warranty_status') or ''
        )
    )

    # 也写 agent_suggestions (return_plan 类型)
    suggestion_cur = db.execute(
        """
        INSERT INTO agent_suggestions
          (conversation_id, agent_intent_id, suggestion_type, payload,
           problem_category_code, problem_subcategory_code, case_group_id)
        VALUES (?,?, 'return_plan', ?, ?, ?, ?)
        """,
        (
            state['conversation_id'],
            agent_intent_id,
            json.dumps({**plan, 'return_id': cur.lastrowid}, ensure_ascii=False),
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('case_group_id')
        )
    )
    return cur.lastrowid, suggestion_cur.lastrowid  # (return_id, suggestion_id)


def run(state: AgentState) -> AgentState:
    """落 agent_intents 主表 + 4 张关联表 (suggestions/refunds/returns/handoffs)"""
    db = get_db()

    # 写 agent_intents
    if not state.get('intent'):
        # classify 失败 (LLM 偶发 SSL/超时), 用 F 兜底 + error 字段记录
        # 这样 e2e 和监控能查到 (而不是完全无声)
        intent_for_log = 'F'
    else:
        intent_for_log = state['intent']

    # 同步 state, 让下游 _maybe_update_suggestion / _maybe_write_* 看到正确的 intent
    state = {**state, 'intent': intent_for_log}

    detail = {
        'problem_label_zh': state.get('problem_label_zh'),
        'problem_label_en': state.get('problem_label_en'),
        'keywords': state.get('keywords'),
        'product_sku': state.get('product_sku'),
        'product_series': state.get('product_series'),
        'sub_intent': state.get('sub_intent'),
        'warranty_status': state.get('warranty_status'),
        'is_repeat_case': state.get('is_repeat_case'),
        'damaged_qty': state.get('damaged_qty'),
        'damaged_pct': state.get('damaged_pct'),
        'photo_or_video_needed': state.get('photo_or_video_needed'),
    }
    # 幂等: UNIQUE(conversation_id, message_id) 已存在则跳过
    existing = db.execute(
        "SELECT id FROM agent_intents WHERE conversation_id=? AND message_id=?",
        (state['conversation_id'], state['message_id'])
    ).fetchone()
    if existing:
        # 已分类过, 返空 (不重复落)
        return {**state, 'agent_intent_id': existing['id'], 'skipped': True}

    cur = db.execute(
        """
        INSERT INTO agent_intents
          (conversation_id, message_id, intent, confidence, urgency, intent_detail,
           problem_category_code, problem_subcategory_code, tokens_used, latency_ms,
           raw_response, error)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            state['conversation_id'],
            state['message_id'],
            intent_for_log,
            state.get('confidence') or 0,
            state.get('urgency') or 'normal',
            json.dumps(detail, ensure_ascii=False),
            state.get('problem_category_code') or '',
            state.get('problem_subcategory_code') or '',
            state.get('tokens_used') or 0,
            state.get('latency_ms') or 0,
            '',
            state.get('error') or ''  # advisor 校验失败也存
        )
    )
    agent_intent_id = cur.lastrowid

    # 写各分支结果
    suggestion_id = _maybe_update_suggestion(state, agent_intent_id)
    refund_result = _maybe_write_refund(state, agent_intent_id)
    return_result = _maybe_write_return(state, agent_intent_id)
    # handoff 由 feishu_handoff 节点自己写 (避免重复写, 也让飞书结果落地)
    handoff_id = state.get('handoff_id')

    # refund_result: int | None (返 return_id)
    # return_result: tuple (return_id, suggestion_id) | None
    refund_id = refund_result if isinstance(refund_result, int) else None

    if return_result is None:
        return_id = None
        return_suggestion_id = None
    else:
        return_id, return_suggestion_id = return_result

    # 用 return 路径的 suggestion_id 优先 (refund 也有但语义重复)
    if return_suggestion_id:
        suggestion_id = return_suggestion_id

    return {
        **state,
        'agent_intent_id': agent_intent_id,
        'suggestion_id': suggestion_id,
        'refund_id': refund_id,
        'return_id': return_id,
        'handoff_id': handoff_id,
    }
