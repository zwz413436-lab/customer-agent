# agent/graph/graph.py
# LangGraph StateGraph 编译 + SqliteSaver checkpointer
# 10 节点 + 条件边用 Command 模式 (能写 handoff_reason)

from pathlib import Path
import asyncio
import time
from .run_budget import protect, budget, remaining_seconds, check_budget
from .debug_trace import observe, observe_child, trace_agent_run, trace_image_order_hold

from langgraph.graph import StateGraph, END, START
from langgraph.checkpoint.sqlite import SqliteSaver

from .state import AgentState, initial_state
from .edges import plan_after_classify, plan_after_context, plan_after_intent, route_workflow_action, route_after_advisor
from .nodes.classify import run as classify
from .nodes.compute_fields import run as compute_fields
from .nodes.resolve_taxonomy import run as resolve_taxonomy
from .nodes.case_group import run as case_group
from .nodes.reply_drafter import run as reply_drafter
from .nodes.order_status import run as order_status
from .nodes.refund_advisor import run as refund_advisor
from .nodes.return_advisor import run as return_advisor
from .human_review import internal_review as feishu_handoff
from .nodes.save import prepare_response, run as save_node
from .nodes.service_context import run as service_context
from .nodes.service_gate import run as service_gate
from .nodes.service_response import run as service_response
from .nodes.service_tracker import run as service_tracker
from .nodes.service_product import run as service_product
from .manual_reply import run as manual_reply
from .smalltalk import run as smalltalk_reply

from app.config import get_settings
from .mail_context_provider import prepare_mail_context, refresh_mail_context, scoped_thread_id, unavailable_mail_context
from .memory import get_memory_manager


def _build_expert_graph(node_fn, checkpointer):
    """Build a one-role subgraph with its own checkpoint namespace."""
    builder = StateGraph(AgentState)
    builder.add_node('run', node_fn)
    builder.add_edge(START, 'run')
    builder.add_edge('run', END)
    return builder.compile(checkpointer=checkpointer)


def _expert_runner(namespace: str, node_fn, checkpointer):
    expert_graph = _build_expert_graph(observe_child(namespace + '.run', node_fn), checkpointer)

    def run(state: AgentState) -> AgentState:
        thread_id = state.get('memory_thread_id') or state.get('conversation_id') or ''
        manager = None
        enforced = (state.get('mail_context') or {}).get('mode') == 'enforce'
        memory_context, rag_hints = '', ''
        if enforced:
            thread_id = scoped_thread_id(state)
            if namespace in ('refund_advisor', 'return_advisor'):
                # Protect the role itself. Optional PG preparation and rendering
                # share one bounded worker and leave at least one second and
                # half the remaining budget for business processing.
                remaining = remaining_seconds(60.0)
                timeout = min(3.0, remaining / 2, remaining - 1.0)
                if timeout > 0:
                    from app.memory_preparation import prepare_request_memory
                    try:
                        rendered = asyncio.run(prepare_request_memory(
                            conversation_id=state['conversation_id'], email=state.get('customer_email') or '',
                            message_id=state['message_id'], subject=state.get('subject') or '',
                            body_text=state.get('body_text') or '', timeout=timeout, namespace=namespace))
                    except Exception:
                        check_budget()
                        rendered = None
                    if (isinstance(rendered, tuple) and len(rendered) == 3
                            and all(isinstance(value, str) for value in rendered) and rendered[0]):
                        thread_id, memory_context, rag_hints = rendered
        else:
            try:
                manager = get_memory_manager()
                memory_context, rag_hints = manager.render_context(thread_id, namespace)
            except Exception:
                pass
        prepared = {
            **state,
            'memory_context': memory_context,
            'memory_rag_hints': rag_hints,
        }
        config = {
            'configurable': {
                'thread_id': thread_id,
                'checkpoint_ns': namespace,
            }
        }
        result = dict(expert_graph.invoke(prepared, config=config))
        if manager and namespace == 'intent_classifier' and result.get('message_id'):
            try:
                manager.record_inference(thread_id, result['message_id'], {
                    'intent': result.get('intent'),
                    'sub_intent': result.get('sub_intent'),
                    'confidence': result.get('confidence'),
                    'problem_label_zh': result.get('problem_label_zh'),
                    'problem_label_en': result.get('problem_label_en'),
                    'product_sku': result.get('product_sku'),
                    'product_series': result.get('product_series'),
                })
            except Exception:
                pass
        return result

    return run


def build_graph(checkpointer):
    builder = StateGraph(AgentState)
    class Nodes:
        def add_node(self,name,fn):
            builder.add_node(name, observe(name, fn if name in ('prepare_response', 'save') else protect(name, fn)))
    nodes=Nodes()

    # 10 节点
    classify_expert = _expert_runner('intent_classifier', classify, checkpointer)

    def classify_current_turn(state):
        classified = classify_expert(state)
        return {**classified, 'workflow_action': plan_after_classify(classified)}

    nodes.add_node('classify', classify_current_turn)
    nodes.add_node('compute_fields', lambda state: refresh_mail_context(compute_fields(state)))
    nodes.add_node('resolve_taxonomy', resolve_taxonomy)
    nodes.add_node('case_group', case_group)
    nodes.add_node('reply_drafter', _expert_runner('support_reply', reply_drafter, checkpointer))
    nodes.add_node('order_status', order_status)
    nodes.add_node('refund_advisor', _expert_runner('refund_advisor', refund_advisor, checkpointer))
    nodes.add_node('return_advisor', _expert_runner('return_advisor', return_advisor, checkpointer))
    nodes.add_node('feishu_handoff', feishu_handoff)
    nodes.add_node('prepare_response', prepare_response)
    nodes.add_node('save', save_node)
    from . import fault_slot_pilot

    def with_fault_slots(state):
        settings = get_settings()
        from app.db import get_db
        from .order_intake import prepare as prepare_order_intake

        db = get_db()
        mode = getattr(settings, 'mail_context_mode', 'off')
        if mode == 'enforce':
            state = prepare_mail_context(state, db, mode)
        elif mode == 'observe' and not state.get('mail_context'):
            # Direct graph invocations without a preflight skip optional I/O.
            state = prepare_mail_context(state, None, mode)
        state = prepare_order_intake(db, state)
        if not getattr(settings, 'service_fault_slot_pilot_enabled', False):
            context = service_context(state)
        else:
            from app.db import get_db
            db = get_db()
            from .case_progress import prepare_input
            canonical_input = prepare_input(state, db)
            context = service_context(canonical_input)
            context = fault_slot_pilot.prepare(db, context)
        if state.get('order_intake') and state['order_intake'].get('resumed_in_message_id') == state.get('message_id'):
            context = {**context, 'order_intake': state['order_intake'],
                       'intent': state['intent'], 'sub_intent': state.get('sub_intent'),
                       'service_classification': state['service_classification'],
                       'customer_statement_context': {**(context.get('customer_statement_context') or {}),
                           **state['customer_statement_context']}}
        context = refresh_mail_context(context)
        return {**context, 'workflow_action': plan_after_context(context)}

    def decide_service_action(state):
        gated = service_gate(state)
        return {**gated, 'workflow_action': plan_after_intent(gated)}

    def draft_fault_slots(state):
        from app.db import get_db

        technical = (fault_slot_pilot.source_diagnostic
                     if getattr(get_settings(), 'service_fault_rag_enabled', False) else None)
        return fault_slot_pilot.render(state, technical_draft=technical, db=get_db())

    nodes.add_node('service_context', with_fault_slots)
    nodes.add_node('draft_fault_slots', draft_fault_slots)
    nodes.add_node('service_gate', decide_service_action)
    nodes.add_node('service_response', service_response)
    nodes.add_node('service_tracker', lambda state: refresh_mail_context(service_tracker(state)))
    nodes.add_node('service_product', lambda state: refresh_mail_context(service_product(state)))
    nodes.add_node('draft_from_manual', manual_reply)
    from .rag_remedy_intake import run_explicit_intake
    nodes.add_node('draft_remedy_intake', run_explicit_intake)
    from .fault_rag import run_verified_outage
    nodes.add_node('draft_verified_outage', run_verified_outage)
    nodes.add_node('smalltalk_reply', smalltalk_reply)

    # 入口
    builder.add_edge(START, 'service_context')
    builder.add_conditional_edges('service_context', lambda state: route_workflow_action(state, 'service_context'), {
        'draft_from_manual': 'draft_from_manual', 'draft_remedy_intake': 'draft_remedy_intake',
        'draft_verified_outage': 'draft_verified_outage',
        'draft_fault_slots': 'draft_fault_slots',
        'classify': 'classify', 'service_response': 'service_response', 'prepare_response': 'prepare_response',
    })
    builder.add_edge('draft_from_manual', 'prepare_response')
    builder.add_edge('draft_remedy_intake', 'prepare_response')
    builder.add_edge('draft_verified_outage', 'prepare_response')
    builder.add_edge('draft_fault_slots', 'prepare_response')

    # 主流
    builder.add_conditional_edges(
        'classify', lambda state: route_workflow_action(state, 'classify'),
        {'prepare_response': 'prepare_response', 'service_product': 'service_product', 'smalltalk_reply': 'smalltalk_reply'},
    )
    builder.add_edge('smalltalk_reply', 'prepare_response')
    builder.add_edge('service_product', 'service_tracker')
    builder.add_edge('service_tracker', 'compute_fields')
    builder.add_edge('compute_fields', 'resolve_taxonomy')
    builder.add_edge('resolve_taxonomy', 'case_group')

    # 条件边 1: case_group → 5 路 (Command 模式, 返 Command(goto=..., update=...))
    # LangGraph 1.x: add_conditional_edges 的 path_map key 必须是 Command 返的 goto 字符串
    builder.add_edge('case_group', 'service_gate')
    builder.add_conditional_edges('service_gate', lambda state: route_workflow_action(state, 'service_gate'), {
        'service_response': 'service_response',
        'reply_drafter':  'reply_drafter',
        'order_status':   'order_status',
        'refund_advisor': 'refund_advisor',
        'return_advisor': 'return_advisor',
        'feishu_handoff': 'feishu_handoff',
        'prepare_response': 'prepare_response',
    })

    # 条件边 2/3: advisor → save OR feishu_handoff
    builder.add_conditional_edges('refund_advisor', lambda state: route_after_advisor(state, 'refund_advisor'), {
        'save':           'prepare_response',
        'feishu_handoff': 'feishu_handoff',
    })
    builder.add_conditional_edges('return_advisor', lambda state: route_after_advisor(state, 'return_advisor'), {
        'save':           'prepare_response',
        'feishu_handoff': 'feishu_handoff',
    })

    # 终边
    builder.add_edge('reply_drafter', 'prepare_response')
    builder.add_edge('service_response', 'prepare_response')
    builder.add_edge('order_status', 'prepare_response')
    builder.add_edge('feishu_handoff', 'prepare_response')
    builder.add_edge('prepare_response', 'save')
    builder.add_edge('save', END)

    return builder.compile(checkpointer=checkpointer)


# 全局单例
_graph = None
_graph_cm = None


def get_graph():
    global _graph, _graph_cm
    if _graph is None:
        settings = get_settings()
        checkpoint_path = Path(settings.checkpoint_db_path)
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        _graph_cm = SqliteSaver.from_conn_string(settings.checkpoint_db_path)
        checkpointer = _graph_cm.__enter__()
        _graph = build_graph(checkpointer)
    return _graph


async def run_agent(
    conversation_id: str, message_id: str, subject: str, body_text: str,
    order_ids: list, order_amount: float, customer_name: str, customer_email: str,
    memory_thread_id: str = '', regenerate_reply: bool = False, *, reviewed_fault_media: dict | None = None
) -> dict:
    from app.db import get_db
    from .image_order_gate import image_order_context
    db = get_db()
    order_ids, image_revision, held = image_order_context(db, conversation_id, message_id, body_text, order_ids)
    state = initial_state(
        conversation_id=conversation_id, message_id=message_id,
        subject=subject, body_text=body_text, order_ids=order_ids or [],
        order_amount=order_amount, customer_name=customer_name, customer_email=customer_email,
        memory_thread_id=memory_thread_id,
    )
    state['image_order_revision'] = image_revision
    state['regenerate_reply'] = regenerate_reply is True
    # Internal callers can supply observations from a reviewed video. Customer
    # content and the intent model do not populate this channel.
    state['reviewed_fault_media'] = dict(reviewed_fault_media or {})
    if held:
        return await trace_image_order_hold(held, state)
    settings = get_settings()
    mode = getattr(settings, 'mail_context_mode', 'off')
    if mode == 'observe':
        def observe_sources():
            from app.db import close_db
            try:
                return prepare_mail_context(state, get_db(), mode)
            finally:
                close_db()
        try:
            state = await asyncio.to_thread(observe_sources)
        except Exception:
            state = unavailable_mail_context(state, mode, 'observation_read_failed')
    seconds=getattr(settings,'service_run_budget_seconds',20.0)
    deadline=time.monotonic()+seconds
    graph = get_graph()
    enforced = mode == 'enforce'
    config = {"configurable": {
        "thread_id": scoped_thread_id(state) if enforced else memory_thread_id or conversation_id,
        "checkpoint_ns": "orchestrator",
    }}
    def invoke():
        from agent.rag.request_runtime import request_scope
        with request_scope() as runtime:
            with budget(seconds,deadline=deadline):
                if not enforced and not memory_thread_id:
                    try:
                        frozen=get_memory_manager().resolve_thread(conversation_id,customer_email)
                    except Exception:
                        frozen=conversation_id
                    state['memory_thread_id']=frozen
                    config['configurable']['thread_id']=frozen
                result=graph.invoke(state, config=config)
        result['model_diagnostics']={**(result.get('model_diagnostics') or {}),'request_performance':dict(runtime.metrics)}
        return result
    result = await asyncio.to_thread(trace_agent_run, invoke, state)
    return dict(result)
