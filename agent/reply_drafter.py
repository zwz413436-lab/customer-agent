# agent/graph/nodes/reply_drafter.py
# T-2.8: A 类 reply 草稿, F 类 ask_for_order_id 草稿 (不打扰客服)

from ..state import AgentState
from ._llm import invoke_text

TONE_MAP = {
    'A': 'professional',
    'B': 'friendly',
    'C': 'apologetic',
    'D': 'empathetic',
    'E': 'empathetic',
    'F': 'informative',  # 简洁请求补订单号
}


def _pick_tone(intent: str) -> str:
    return TONE_MAP.get(intent) or 'professional'


def _pick_action_type(intent: str) -> str:
    # F 类: action_type=ask_for_order_id (业务语义, 写在 payload 里)
    return 'ask_for_order_id' if intent == 'F' else 'reply'


def _build_user_prompt(intent, customer, plan, state):
    """F 类特殊: 让 LLM 写 ask_for_order_id 草稿"""
    if intent == 'F':
        return f"""客户: {customer}
意图: F (无订单号, 客户没提供)
语气: informative / friendly, 简短

请写一封 30-60 词的回复, 礼貌地请客户提供订单号, 不要瞎编运单/订单信息。

必含元素:
1. 开头称呼: "Dear {customer},"
2. 友好询问订单号: "Could you please share your order number so we can assist you better?"
3. 签名: "Best regards,\\nSunvie Lighting After-Sales Team"
4. 末尾标签: [Problem: needs_order_id | Action: ask_for_order_id]
"""
    return f"""客户: {customer}
意图: {intent}
语气: {_pick_tone(intent)}
紧急度: {state.get('urgency') or 'normal'}
处理结果: {plan}

必含元素:
1. 开头称呼: "Dear {customer},"
2. 签名: "Best regards,\\nSunvie Lighting After-Sales Team"
3. 末尾标签: [Problem: {plan.get('problem_label_zh') or 'general'} | SKU: {plan.get('product_sku') or 'N/A'} | Action: {plan.get('action_type') or 'reply'}]

不编造运单/送达/金额, 不知道的用 "we will provide shortly" 占位。
长度: 60-150 词 (en) / 80-200 字 (zh)。"""


def run(state: AgentState) -> AgentState:
    intent = state.get('intent') or 'A'
    customer = state.get('customer_name') or 'Customer'
    plan = {
        'problem_label_zh': state.get('problem_label_zh'),
        'product_sku': state.get('product_sku'),
        'action_type': _pick_action_type(intent),
    }

    user_prompt = _build_user_prompt(intent, customer, plan, state)

    r = invoke_text('reply', user_prompt)
    if not r.get('ok'):
        return {**state, 'error': r.get('error') or 'llm_error'}

    draft = (r.get('text') or '').strip()
    if not draft:
        return {**state, 'error': 'empty_draft'}

    return {
        **state,
        'reply_draft': draft,
        'tokens_used': state.get('tokens_used', 0) + r.get('tokens', 0)
    }
