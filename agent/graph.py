# agent/graph/graph.py
# StateGraph 编译 + SqliteSaver checkpointer
# 与 spec v2 §5.4 一致

import sqlite3
import logging
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import RunnableConfig

from .state import AgentState
from .edges import route_by_intent, route_c, route_after_advisor
from .nodes import (
    classify, compute_fields, resolve_taxonomy, case_group,
    reply_drafter, order_status, refund_advisor, return_advisor,
    feishu_handoff, save,
)
from app.config import get_settings

logger = logging.getLogger(__name__)

_compiled_graph = None


def build_graph():
    """建 StateGraph, 返回编译后的 graph"""
    builder = StateGraph(AgentState)

    builder.add_node('classify', classify.run)
    builder.add_node('compute_fields', compute_fields.run)
    builder.add_node('resolve_taxonomy', resolve_taxonomy.run)
    builder.add_node('case_group', case_group.run)
    builder.add_node('reply_drafter', reply_drafter.run)
    builder.add_node('order_status', order_status.run)
    builder.add_node('refund_advisor', refund_advisor.run)
    builder.add_node('return_advisor', return_advisor.run)
    builder.add_node('feishu_handoff', feishu_handoff.run)
    builder.add_node('save', save.run)

    builder.set_entry_point('classify')
    builder.add_edge('classify', 'compute_fields')
    builder.add_edge('compute_fields', 'resolve_taxonomy')
    builder.add_edge('resolve_taxonomy', 'case_group')

    # case_group → A/B/C/D/E/F 分发
    builder.add_conditional_edges('case_group', route_by_intent, {
        'reply_drafter':  'reply_drafter',
        'order_status':   'order_status',
        'route_c':        'route_c',  # 虚拟路由节点
        'feishu_handoff': 'feishu_handoff',
    })

    # route_c → refund/return advisor
    builder.add_conditional_edges('route_c', route_c, {
        'refund_advisor': 'refund_advisor',
        'return_advisor': 'return_advisor',
    })

    # advisor 校验失败 → feishu_handoff, 否则 save
    builder.add_conditional_edges('refund_advisor', route_after_advisor, {
        'save':           'save',
        'feishu_handoff': 'feishu_handoff',
    })
    builder.add_conditional_edges('return_advisor', route_after_advisor, {
        'save':           'save',
        'feishu_handoff': 'feishu_handoff',
    })

    # 工具节点 → save
    builder.add_edge('reply_drafter', 'save')
    builder.add_edge('order_status', 'save')

    # handoff → save
    builder.add_edge('feishu_handoff', 'save')

    # save → END
    builder.add_edge('save', END)

    return builder


def get_graph():
    """单例: 编译 + checkpointer"""
    global _compiled_graph
    if _compiled_graph is None:
        settings = get_settings()
        builder = build_graph()
        try:
            checkpointer = SqliteSaver.from_conn_string(settings.checkpoint_db_path)
            _compiled_graph = builder.compile(checkpointer=checkpointer)
            logger.info(f'[graph] compiled with SqliteSaver: {settings.checkpoint_db_path}')
        except Exception as e:
            logger.warning(f'[graph] SqliteSaver init failed, fallback to memory: {e}')
            _compiled_graph = builder.compile()
    return _compiled_graph


async def run_agent(conversation_id: str, message_id: str = '', subject: str = '',
                    body_text: str = '', order_ids: list[str] | None = None,
                    order_amount: float = 0, customer_name: str = '',
                    customer_email: str = ''):
    """run_agent 入口"""
    graph = get_graph()

    initial_state: AgentState = {
        'conversation_id': conversation_id,
        'message_id': message_id,
        'subject': subject,
        'body_text': body_text,
        'order_ids': order_ids or [],
        'order_amount': order_amount,
        'customer_name': customer_name,
        'customer_email': customer_email,
        'confidence': 0.0,
        'urgency': 'normal',
        'problem_label_zh': '',
        'problem_label_en': '',
        'keywords': [],
        'product_sku': '',
        'product_series': '',
        'is_repeat_case': False,
        'damaged_qty': 0,
        'damaged_pct': 0.0,
        'photo_or_video_needed': False,
        'problem_category_code': '',
        'problem_subcategory_code': '',
        'taxonomy_source': '',
        'case_group_id': None,
        'refund_plan': None,
        'return_plan': None,
        'shipment_evidence': None,
        'order_info': None,
        'reply_draft': '',
        'feishu_response': '',
        'handoff_id': None,
        'agent_intent_id': None,
        'suggestion_id': None,
        'refund_id': None,
        'return_id': None,
        'tokens_used': 0,
        'latency_ms': 0,
        'error': None,
    }

    config = RunnableConfig(configurable={'thread_id': conversation_id})
    result = await graph.ainvoke(initial_state, config=config)
    return result
