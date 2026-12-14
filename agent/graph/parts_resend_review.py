"""Keep in-warranty parts proposals in the internal review queue."""

import re

from .service_flow import current_customer_text


REVIEW_KIND = 'parts_resend_review'
SKU_REVIEW_KIND = 'in_warranty_replacement_sku_review'


def prepare_replacement_sku_review(state):
    if (state.get('intent') != 'C' or state.get('sub_intent') not in ('replace','resend_part')
            or state.get('error') or state.get('deferred')
            or (state.get('product_warranty') or {}).get('reason') != 'order_items_all_in_warranty'):
        return None
    from .human_review import internal_review
    return internal_review({**state, 'service_review_reason':SKU_REVIEW_KIND,
        'service_followup':{'kind':SKU_REVIEW_KIND},
        'suggested_actions_zh':['人工确认具体故障商品和补发 SKU，再核对库存及是否已有补发记录。']})


def prepare_parts_resend_review(state):
    plan = state.get('return_plan') or {}
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    if (state.get('intent') != 'C' or state.get('sub_intent') != 'resend_part'
            or state.get('error') or state.get('deferred') or state.get('reply_draft')
            or context.get('status') != 'found' or not item.get('sku')
            or item.get('order_id') not in (state.get('order_ids') or [])
            or state.get('warranty_status') != 'in_warranty' or plan.get('warranty_status') != 'in_warranty'
            or plan.get('action_type') != 'resend' or plan.get('product_sku') != item['sku']):
        return state

    text = current_customer_text(state.get('body_text') or '')
    stakes = re.search(r'\bmissing\s+([1-9]\d?)\s+(?:(?:ground|mounting)\s+)?stakes\b', text, re.I)
    quantity = int(stakes.group(1)) if stakes else None
    shipping_details_supplied = bool(re.search(r'\b(?:send|ship)\s+to\s+(?:the\s+)?following\s+address\b[\s:：.]+\S', text, re.I))
    part_zh = f'{quantity} 个地插' if quantity else '缺少的配件'
    address_step = ('使用客户已提供的收件信息，核对现有补发状态，避免重复补发。'
                    if shipping_details_supplied else '先检查会话中是否已有收件信息，缺失时再补问。')
    return {
        **state, 'service_stage':'manual_review', 'service_review_reason':REVIEW_KIND,
        'service_stage_proposal':{'stage':'manual_review','reason':REVIEW_KIND},
        'service_followup':{'kind':REVIEW_KIND,'requires_human_review':True,'customer_reply_required':False,
                            'sku':item['sku'],'quantity':quantity,'shipping_details_supplied':shipping_details_supplied},
        'suggested_actions_zh':[
            f'按订单 SKU {item["sku"]} 核对{part_zh}的规格及库存。',
            address_step,
            '客服确认后按现有流程安排补发；有物流单号后再通知客户。',
        ],
        'refund_plan':None,'return_plan':None,'reply_draft':'',
    }
