# agent/graph/nodes/refund_advisor.py
# T-2.6: refund + Pydantic 校验

from pydantic import BaseModel, Field, field_validator
from typing import Literal, Optional, Dict, Any
from ..state import AgentState
from ._llm import invoke_json


class RefundPlan(BaseModel):
    action_type: Literal['resend', 'partial_refund', 'full_refund', 'discount',
                         'resend_plus_discount', 'pay_shipping', 'buy_more', 'extend_warranty']
    refund_method: Literal['online', 'paypal', 'gift_card', ''] = ''
    refund_amount: float = Field(default=0.0, ge=0, le=10000)
    currency: str = 'USD'
    discount_pct: float = 0.0
    photo_provided: bool = False
    warranty_status: Literal['in_warranty', 'out_of_warranty', 'extended']
    reasoning: str = ''

    @field_validator('discount_pct')
    @classmethod
    def check_discount_pct(cls, v):
        if v not in (0, 0.1, 0.2):
            raise ValueError(f'bad_discount_pct:{v}')
        return v

    @field_validator('refund_method')
    @classmethod
    def check_refund_method(cls, v, info):
        # partial_refund / full_refund 必填 refund_method
        action = info.data.get('action_type')
        if action in ('partial_refund', 'full_refund') and v not in ('online', 'paypal', 'gift_card'):
            raise ValueError(f'bad_refund_method:{v}')
        return v


def run(state: AgentState) -> AgentState:
    order_id = (state.get('order_ids') or [None])[0]
    import math
    amount = state.get('order_amount')
    currency = state.get('order_currency')
    if (not order_id or isinstance(amount, bool) or not isinstance(amount, (int, float))
            or not math.isfinite(amount) or amount < 0 or not currency):
        return {**state, 'refund_plan': None, 'error': 'order_financials_unverified'}
    amt = float(amount)
    if (state.get('warranty_status') not in ('in_warranty','out_of_warranty','extended')
            or (state.get('product_warranty') or {}).get('reason') == 'order_items_all_in_warranty'):
        return {**state,'refund_plan':None,'error':'warranty_unverified'}

    memory = state.get('memory_context') or ''
    user_prompt = f"""{memory}

订单号: {order_id or 'unknown'}
订单金额: {amt} {currency}
保修期: {state.get('warranty_status') or 'unknown'}
损坏率: {state.get('damaged_pct') or 0}
客户诉求: {state.get('body_text') or ''}

按系统提示输出严格 JSON, refund_amount 必须 <= {amt}.
action_type 8 选 1: resend / partial_refund / full_refund / discount / resend_plus_discount / pay_shipping / buy_more / extend_warranty
discount_pct: 0 / 0.1 / 0.2
refund_method: online / paypal / gift_card (partial_refund 和 full_refund 必填)"""

    r = invoke_json('refund', user_prompt, max_tokens=600)
    if not r.get('ok'):
        return {**state, 'error': r.get('error') or 'llm_error'}

    plan = r.get('data') or {}

    # Pydantic 校验
    try:
        validated = RefundPlan(**plan)
    except Exception as e:
        return {**state, 'error': f'validation_failed:{e}'[:200]}

    # R-6 硬约束: refund_amount <= order_amount
    if validated.refund_amount > amt:
        return {**state, 'error': 'amount_exceeds_order'}
    if validated.currency != currency:
        return {**state, 'error': 'refund_currency_mismatch'}
    if validated.warranty_status != state.get('warranty_status'):
        return {**state, 'error': 'warranty_status_mismatch'}

    return {
        **state,
        'refund_plan': validated.model_dump(),
        'tokens_used': state.get('tokens_used', 0) + r.get('tokens', 0)
    }
