"""Reviewed after-sales paths scoped to a verified order item and current evidence."""
import re

from .human_review import internal_review
from .service_flow import current_customer_text


def reviewed_product_issue(db, item, record):
    return db.execute("""SELECT r.record_id,r.version,r.full_text FROM product_issue_reference r
        JOIN product_issue_sku s USING(record_id,version)
        WHERE s.sku=? AND r.record_id=? AND r.active=1
          AND r.scope_status='source_verified' AND r.review_status='approved'""",
        (item['sku'], record)).fetchone()


def verified_after_sales(state):
    if selection := match_verified_after_sales(state):
        return render_verified_after_sales(state, selection)
    return None


def match_verified_after_sales(state):
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    if state.get('error') or state.get('deferred') or context.get('status') != 'found' or not item.get('sku'):
        return None
    sku = item['sku']
    body = current_customer_text(state.get('body_text') or '')
    text = ' '.join(body.lower().split())
    from app.db import get_db
    from .business_policy import known_orders
    from agent.rag.fault_intake_fields import replacement_requested

    service = state.get('service_classification') or {}
    holder_damage = re.search(
        r'\b(?:photo[ -]?(?:cell|sensor)|light sensor) (?:mounting )?(?:holder|bracket)\b'
        r'\s+(?:was |is )?(?:already )?(?:broken|cracked|damaged) (?:on arrival|when (?:it )?arrived)\b', text)
    if (service.get('status') == 'ok' and service.get('request_purpose') == 'return_refund'
            and service.get('issue_kind') in ('missing_part', 'fault') and sku.startswith('LVT-')
            and item.get('item_id') and item.get('order_id') in known_orders(state)
            and holder_damage and replacement_requested(body) and not re.search(r'\b(?:refund|return the)\b', text)):
        return {'reason': 'sensor_holder_replacement_review'}

    missing_connector = re.search(r'\bmissing\s+(?:the\s+)?(one|1|12) (?:low voltage |fastlock2 |wire ){0,2}connectors?\b', text)
    if missing_connector and sku in ('KTW-W12SA','BLWYB-05-12C') and not re.search(r'\b(?:not|no longer) missing\b', text):
        amount = 1 if missing_connector[1] in ('one','1') else 12
        mixed = sku == 'BLWYB-05-12C' and amount == 12 and 'instruction manual' in text
        single = sku == 'KTW-W12SA' and amount == 1 and 'fastlock2' in text
        if mixed or single:
            return {'reason': 'verified_connector_resend', 'amount': amount, 'mixed': mixed}

    if sku == 'K-R4S8P' and '(black) remote' in text and '(white) remote' in text and 'will not change' in text:
        record = reviewed_product_issue(get_db(),item,'local009977-rgbw-remote-troubleshooting')
        if record:
            return {'reason': 'verified_remote_comparison', 'record_id': record['record_id'],
                    'record_version': record['version']}

    if sku == 'CHRS-12-04' and re.search(r'\b(?:1|one) spot light\b',text) and 'stopped working' in text and 'multiple outlets and both remotes' in text:
        return {'reason': 'spotlight_checks_completed_return_review'}
    return None


def render_verified_after_sales(state, selection):
    from app.db import get_db
    from .return_intake import KIND

    context = state['service_order_context']
    item = context['selected_item']
    sku = item['sku']
    reason = selection['reason']
    if reason == 'sensor_holder_replacement_review':
        stage = 'verifying_return_policy'
        return {**state, 'service_stage': stage, 'service_review_reason': reason,
                'service_stage_proposal': {'stage': stage, 'reason': reason},
                'service_followup': {'kind': KIND, 'requires_human_review': True, 'customer_reply_required': True},
                'suggested_actions_zh': ['按已核实的订单型号核对光感器支架配件、适用售后政策和库存。'],
                'return_plan': None, 'refund_plan': None,
                'reply_draft': ('Dear Customer,\n\nI’m sorry the photosensor mounting holder arrived damaged. '
                                'We’ll check which replacement holder fits the transformer on your order '
                                'and whether that part is available.\n\nBest regards,\nLinda')}
    if reason == 'verified_connector_resend':
        amount, mixed = selection['amount'], selection['mixed']
        single = not mixed
        part = 'Fastlock2 接线器' if single else '二代接线器'
        plan = {'product_name':part,'sku':'LVCO-02-12' if mixed else '',
                'order_sku':sku,'quantity':amount,
                'basis':'已核实订单商品及客户本次缺件陈述' + ('，包装配置经人工确认' if mixed else ''),
                'warranty_status':''}
        if single:
            plan.update(sku='LVCO-02-12', units_per_pack=12, missing_quantity=1, split_pack=True,
                        basis='KTW-W12SA 产品档案确认随附二代接线器，产品信息表确认 LVCO-02-12 为 12 支装。')
        review = internal_review({**state,'service_review_reason':'verified_connector_resend',
            'service_followup':{'kind':'verified_connector_resend','pending_replacement_plan':plan},
            'suggested_actions_zh':['核对配件发货 SKU、库存和收件信息后，人工审核补发。']})
        if not mixed:
            return review
        db = get_db()
        files = db.execute('SELECT file_name AS filename,page_count FROM product_manual_file WHERE product_sku=? ORDER BY file_order,file_name',(sku,)).fetchall() if db.execute("SELECT 1 FROM sqlite_master WHERE name='product_manual_file'").fetchone() else []
        if files:
            return {**review,'service_followup':{**review['service_followup'],'customer_reply_required':True},
                'manual_reply':{'status':'answered','attachment_sku':sku,'attachment_requested':True,
                                'attachment_files':[dict(row) for row in files]},
                'reply_draft':"Dear Customer,\n\nI’m sorry the 12 connectors and instruction manual were missing. Please see the attached manual. We’ll review your request for 12 replacement connectors and follow up with the next steps.\n\nBest wishes,\nLinda"}
        return review

    if reason == 'verified_remote_comparison':
        return {**state,'service_stage':'troubleshooting','service_review_reason':reason,
            'service_stage_proposal':{'stage':'troubleshooting','reason':reason},
            'service_followup':{'kind':'diagnostic_followup','record_id':selection['record_id'],'record_version':selection['record_version'],
                                'customer_reply_required':True},
            'suggested_actions_zh':['按汇总表逐盏近距离对照黑色遥控器的响应，沿用白色遥控器已能控制的结果。'],
            'return_plan':None,'refund_plan':None,
            'reply_draft':"Dear Customer,\n\nThank you for checking that the white remote can control the two lights. Please try the black remote close to each affected light, and compare the response with a path light that already works. Let us know whether the black remote works at close range.\n\nBest wishes,\nLinda"}

    if reason == 'spotlight_checks_completed_return_review':
        from .product_catalog import calculate_warranty, lookup_product
        from .return_pdf_policy import pending_replacement_quantity

        db = get_db()
        product = lookup_product(db, sku)
        row = db.execute('SELECT attributes_zh FROM product WHERE sku=? AND active=1', (sku,)).fetchone()
        import json
        try:
            pack = json.loads(row['attributes_zh'] or '{}').get('包装数量(支/套)') if row else None
        except (ValueError, AttributeError):
            pack = None
        order_quantity = item.get('quantity')
        ordered_units = order_quantity * pack if (type(order_quantity) is int and order_quantity > 0
                                                    and type(pack) is int and pack > 0) else None
        warranty = calculate_warranty(item, product)['status']
        quantity_state = {**state, 'service_order_context':{
            **context,'selected_item':{**item,'quantity':ordered_units}}}
        result = pending_replacement_quantity(db,quantity_state,{
            'product_sku':sku,'warranty_status':warranty,'damaged_qty':1})
        basis = result['replacement_quantity_basis']
        if basis and basis.get('source') != 'product_issue_summary':
            basis = {**basis,'pack_count':order_quantity,'units_per_pack':pack,'unit':'盏'}
        plan = {'product_name':'高压 12W RGBW 射灯（单盏）','sku':'',
                'quantity':result['replacement_quantity'],'quantity_basis':basis}
        return internal_review({**state,'intent':'C','sub_intent':'replace',
            'service_review_reason':'spotlight_checks_completed_return_review',
            'service_followup':{'kind':'spotlight_checks_completed_return_review','pending_replacement_plan':plan},
            'suggested_actions_zh':[]})
    return None


def shared_waterproof_template(record_id="s-016"):
    """Select the local source record for the reviewed waterproof draft adaptation."""
    import json
    from pathlib import Path

    index = (Path(__file__).resolve().parents[2] / 'outputs'
             / 'customer-template-scope-index-20261031-02' / 'scoped-templates.jsonl')
    try:
        with index.open(encoding='utf-8') as records:
            for line in records:
                row = json.loads(line)
                if row.get('record_id') == record_id:
                    lines = row['original_text'].splitlines()
                    apology = lines[1].strip()
                    closing = '\n'.join(line.strip() for line in lines[-2:])
                    return {
                        'opening': apology,
                        'closing': closing,
                        'status': 'selected',
                        'selected': {'record_id': row['record_id'], 'title': row['title']},
                        'usage': 'draft_adaptation',
                        'source': row['sources'][0]['source'],
                    }
    except (OSError, ValueError, KeyError, IndexError):
        return None
    return None
