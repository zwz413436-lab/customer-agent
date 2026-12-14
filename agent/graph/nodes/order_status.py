# agent/graph/nodes/order_status.py
# T-2.7: B 类, 调 Lingxing (经 Node proxy /api/lingxing/order/*) → 降级 A

import httpx
from urllib.parse import quote
from ..state import AgentState
from ..reply_order_evidence import explicitly_asks_original, original_order_reply, replacement_case, scoped_shipment_error, verified_order_rows
from app.config import get_settings
from ._llm import invoke_text
from ..mail_reply_input import REPLY_SOURCE_RULES, compact_sources, input_error, manifest, manual_review, reply_sources, source_section


def run(state: AgentState) -> AgentState:
    settings = get_settings()
    if ((state.get('mail_context') or {}).get('mode') == 'enforce'
            and (state.get('intent') == 'B' or state.get('service_stage') == 'order_status'
                 or (state.get('workflow_action') or {}).get('node') == 'order_status')):
        from ..shipment_context import query
        return query(state, settings)
    view = reply_sources(state)
    if view and (reason := input_error(view)):
        return manual_review(state, reason)
    restricted = bool(view and replacement_case(state))
    if restricted and not explicitly_asks_original(state):
        return manual_review(state, 'replacement_fulfillment_unverified')
    order_id = (state.get('order_ids') or [None])[0]
    if not order_id:
        return {**state, 'error': 'no_order_id_for_b'}

    # 调 Node proxy
    url = f"{settings.lingxing_proxy_url.rstrip('/')}/{quote(order_id, safe='')}"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                if view:
                    return manual_review(state, f'order_lookup_http_{resp.status_code}')
                raise Exception(f'lingxing status {resp.status_code}')
            order_info = resp.json()
    except Exception as e:
        if view:
            return manual_review(state, f'order_lookup_failed:{e.__class__.__name__}')
        # 降级 A 类
        return {**state, 'error': f'lingxing_failed:{e.__class__.__name__}'}

    prompt_order = order_info
    if view:
        prompt_order = verified_order_rows(order_id, order_info)
        if not prompt_order:
            return manual_review(state, 'order_lookup_unverified')
        if restricted:
            fixed = original_order_reply(state, prompt_order)
            if not fixed:
                return manual_review(state, 'replacement_fulfillment_unverified')
            return {**state, 'order_info': order_info, 'reply_draft': fixed,
                    'internal_analysis': {'summary_zh': '本轮明确查询原单，草稿仅采用已核实的原单物流。'},
                    'suggested_actions_zh': []}
    # 调 LLM 生成 friendly 语气回复
    user_prompt = f"""订单号: {order_id}
客户: {state.get('customer_name') or ''}
订单状态: {prompt_order}

请用 friendly 语气生成英文回复，不超过150词，以 Best regards,\\nLinda\\nSUNVIE Support Team 结尾。
内部中文摘要和建议与 reply_text 分开输出，不把 Problem/Action 标签写进正文。
不编造运单、送达时间或金额，缺失信息保留未知，不承诺稍后提供或已完成任何操作。"""

    if view:
        base_prompt = user_prompt
        user_prompt = base_prompt + '\n' + source_section(view)
        options = {'reply_window': settings.reply_request_budget, 'system_suffix': REPLY_SOURCE_RULES}
    else:
        options = {}
    r = invoke_text('reply', user_prompt, **options)
    if view:
        compact = not r.get('ok') and (r.get('diagnostics') or {}).get('category') == 'context_limit'
        if compact:
            view = compact_sources(view, settings.reply_request_budget // 2)
            user_prompt = base_prompt + '\n' + source_section(view)
            retry = invoke_text('reply', user_prompt, max_tokens=520, compact=True, **options)
            r = {**retry, 'tokens': r.get('tokens', 0) + retry.get('tokens', 0),
                 'latency_ms': r.get('latency_ms', 0) + retry.get('latency_ms', 0),
                 'diagnostics': {**(retry.get('diagnostics') or {}), 'context_limit_retry': True}}
        state = {**state, 'latency_ms': state.get('latency_ms', 0) + r.get('latency_ms', 0),
                 'model_diagnostics': {**(state.get('model_diagnostics') or {}),
                 'reply': {**(r.get('diagnostics') or {}), 'mail_input': manifest(view, user_prompt, compact)}}}
        if not r.get('ok') and (r.get('diagnostics') or {}).get('category') == 'context_limit':
            return manual_review(state, r.get('error') or 'context_limit')
    if not r.get('ok'):
        return {**state, 'error': r.get('error') or 'llm_error'}

    from ..reply_output import parse_reply_output
    output=parse_reply_output(r.get('text') or '')
    if view and (reason := scoped_shipment_error(state, output['reply_text'], prompt_order)):
        return manual_review(state, reason)
    if not output['reply_text'].strip():return {**state,'reply_draft':'','error':'empty_draft'}
    return {
        **state,
        'order_info': order_info,
        'reply_draft': output['reply_text'].strip(),
        'internal_analysis':output['internal_analysis'],
        'suggested_actions_zh':output['suggested_actions_zh'],
        'tokens_used': state.get('tokens_used', 0) + r.get('tokens', 0)
    }
