"""Resolve confirmed timer failures using the affected product's handling policy."""
import re
import sqlite3

from agent.rag.intake_evidence import (
    TRANSFORMER_REPLACEMENT_STAGE, TRANSFORMER_VIDEO_ACTION, transformer_video_template, verified_transformer_sku,
)

from .service_flow import current_customer_text, current_manual_review_quote


_DECLINED_FURTHER_TESTS = re.compile(
    r'\b(?:rather than (?:continue|keep) troubleshooting|(?:do not|don[’\']t) want to (?:do |run )?'
    r'(?:any )?(?:more tests|(?:any )?further troubleshooting))\b', re.I)


def transformer_order_item(item):
    product = item.get('product') or {}
    names = ' '.join(str(value or '') for value in (item.get('name'), product.get('name_en'), product.get('name_zh')))
    return bool(
        (item.get('sku') or '').upper().startswith(('LVT-', 'KT-', 'KTW-', 'KIT'))
        or any(part.get('verified') is True and part.get('component_type') == 'transformer'
               for part in product.get('components') or [])
        or re.search(r'\btransformer\b|变压器|电源', names, re.I)
    )


def _has_fault_video(state):
    from app.db import get_db

    statement = state.get('customer_statement_context') or {}
    ids = [message_id for message_id in (state.get('message_id'), *(statement.get('attachment_message_ids') or []))
           if message_id]
    if not ids:
        return False
    marks = ','.join('?' for _ in ids)
    try:
        return bool(get_db().execute(f"""SELECT 1 FROM attachments WHERE email_id IN ({marks})
            AND mime_type LIKE 'video/%' LIMIT 1""", ids).fetchone())
    except sqlite3.Error:
        return True


def _apply_warranty_video_intake(state):
    from agent.rag.service_knowledge import build_request, search_knowledge
    from .return_intake import _product_policy_evidence
    from .run_budget import remaining_seconds

    sku = state['service_followup']['component_sku']
    stage = state['service_stage']
    query = current_customer_text(state.get('body_text') or '')
    if (state.get('warranty_status') != 'in_warranty' or not transformer_video_template(query, sku, stage)
            or _has_fault_video(state)):
        return state

    classification = {**state['service_classification'], 'request_purpose': 'return_refund'}
    request = build_request({**state, 'service_classification': classification, 'troubleshooting_decision': {}},
                            deadline_ms=min(12000, int(remaining_seconds(60) * 1000)))
    request['routing_context']['service_intake_action'] = TRANSFORMER_VIDEO_ACTION
    knowledge = search_knowledge(request, rewrite_enabled=False)
    state = {**state, 'knowledge_request': request, 'knowledge_result': knowledge,
             'rag_status': knowledge['status'], 'rag_route_diagnostics': knowledge.get('diagnostics') or {}}
    entries = knowledge.get('intake_evidence') or []
    if not entries:
        return state

    policy_id = 'product-issue-power-003'
    scoped = {**state, 'service_classification': {**classification, 'record_id': policy_id}}
    evidence = _product_policy_evidence(scoped, sku)
    if not evidence or not re.search(r'保修期内[^\n]*拍摄单灯视频[^\n]*自动模式下', evidence[0]['supported_quote']):
        return state
    state = {**state, 'rag_status': 'found', 'rag_evidence': evidence,
             'rag_route': (knowledge.get('diagnostics') or {}).get('rag_route') or {}}

    entry = entries[0]
    if _DECLINED_FURTHER_TESTS.search(query):
        from .return_intake import render_return_intake

        item = state['service_order_context']['selected_item']
        followup = {**state['service_followup'], 'intake_template_id': entry['record_id'],
                    'policy_record_id': policy_id, 'remedy_handoff': {
                        'order_id': item['order_id'], 'order_item_id': str(item['item_id']), 'sku': item['sku'],
                        'component_sku': sku, 'observation_message_id': state.get('message_id'),
                        'diagnostic_result': 'auto_mode_intermittent', 'diagnostic_status': 'customer_reported',
                        'policy_record_id': policy_id, 'policy_record_version': evidence[0].get('version'),
                        'further_tests_declined': True, 'warranty_status': 'in_warranty'}}
        return render_return_intake({**state, 'service_followup': followup,
                    'knowledge_result': {**knowledge, 'status': 'found', 'evidence': evidence, 'policy_evidence': evidence}})
    reason = 'transformer_warranty_video_requested'
    followup = {**state['service_followup'], 'intake_template_id': entry['record_id'],
                'policy_record_id': policy_id, 'requested_fields': entry['requested_fields']}
    return {**state, 'service_review_reason': reason, 'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': followup, 'knowledge_result': {**knowledge, 'status': 'found', 'evidence': evidence},
            'suggested_actions_zh': ['按 power-003 仅收集 AUTO 模式下只接一盏灯的短视频，收到后核对适用更换措施。'],
            'reply_draft': entry.get('applicable_excerpt') or entry['text']}


def render_replacement_intake(state):
    from .return_intake import KIND

    item = state['service_order_context']['selected_item']
    sku = verified_transformer_sku(item)
    stage = TRANSFORMER_REPLACEMENT_STAGE if sku else 'clarifying_product'
    reason = 'verified_transformer_replacement_review' if sku else 'transformer_replacement_model_needed'
    action = (f'按已核实订单和变压器 {sku} 核对适用换货措施及库存。' if sku else
              '沿用已核实订单，只确认变压器铭牌型号。再按该电源型号核对换货措施和库存。')
    text = ("I'm sorry the transformer hasn't been working reliably. "
            + ("I've identified the transformer on your order. I'll check the next steps for a warranty replacement." if sku else
               "I've located your order. Could you send the model number printed on the transformer label? A photo of the label is fine too. "
               "That will help me check which replacement matches the transformer you have."))
    return _apply_warranty_video_intake({
            **state, 'intent': 'C', 'sub_intent': 'replace', 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': KIND, 'affected_component': 'transformer',
                                 'component_sku': sku, 'component_sku_pending': not sku,
                                 'requires_human_review': True, 'customer_reply_required': True},
            'suggested_actions_zh': [action], 'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear customer,\n\n{text}\n\nLinda'})


def matches(state):
    service = state.get('service_classification') or {}
    if (state.get('service_flow_mode') not in ('shadow','enforce') or state.get('error') or state.get('deferred')
            or service.get('status') != 'ok' or service.get('issue_kind') != 'fault'):
        return False
    text = current_customer_text(state.get('body_text') or '')
    if current_manual_review_quote(text) or re.search(r"\bif\b|couldn't reset|cannot reset|unable to reset",text,re.I):
        return False
    return bool(re.search(r'\b(?:i|we)\s+(?:have\s+)?(?:tried\s+)?(?:resetting|reset|restored)\b.{0,35}\bfactory\b',text,re.I)
                and re.search(r'\btransformer\b',text,re.I)
                and re.search(r'(?:still\s+)?(?:will not|cannot|won.t)\s+schedule',text,re.I)
                and re.search(r'\b(?:can|able to)\s+only\s+turn\b.{0,60}\bmanually\b',text,re.I))


def render(state):
    from app.db import get_db
    from .return_intake import _product_policy_evidence
    from .human_review import internal_review
    from .light_out import render as render_light
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    if context.get('status') != 'found' or not item.get('sku'):
        return render_light(state,'transformer_replacement')
    db = get_db()
    from app.config import get_settings
    from agent.rag.product_handling import retrieve_for_facts
    settings = get_settings()
    mode = getattr(settings,'service_product_policy_mode','sql')
    manifest = getattr(settings,'service_product_policy_manifest_path','')
    retrieval = {'candidates':[],'status':'index_not_enabled'}
    if mode == 'sql':
        rows = db.execute("""SELECT r.record_id,r.version,r.issue_type FROM product_issue_reference r
            JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version
            WHERE s.sku=? AND r.active=1 AND r.review_status='approved'
              AND r.scope_status='source_verified' AND r.issue_type='定时/倒计时异常'
            ORDER BY r.record_id""",(item['sku'],)).fetchall()
        retrieval = {'source':'product_issue_reference','method':'sql','sku':item['sku'],
                     'status':'found' if rows else 'not_found','candidates':[dict(row) for row in rows]}
    elif manifest:
        try:
            facts = {'symptoms':[current_customer_text(state.get('body_text') or '')],
                     'completed_tests':[check['quote'] for check in
                         (state.get('service_classification') or {}).get('reported_checks',[]) if check.get('quote')],
                     'affected_component':'transformer','diagnostic_result':'transformer_fault_confirmed'}
            retrieval = retrieve_for_facts(item['sku'],facts,manifest)
        except Exception as exc:
            retrieval = {'candidates':[],'status':'failed','error_type':type(exc).__name__}
    for row in retrieval['candidates']:
        if row.get('issue_type') != '定时/倒计时异常' or (mode == 'rag_test' and row['score'] < .2):
            continue
        scoped = {**state,'service_classification':{**state['service_classification'],'record_id':row['record_id']}}
        evidence = _product_policy_evidence(scoped,item['sku'],db)
        if (state.get('warranty_status') == 'in_warranty' and evidence
                and evidence[0]['version'] == row['version']
                and '保修期内' in evidence[0]['supported_quote'] and '正常补发' in evidence[0]['supported_quote']):
            result = render_light({**scoped,'knowledge_result':{**(state.get('knowledge_result') or {}),
                                  'evidence':evidence,'policy_retrieval':retrieval}},'transformer_replacement')
            result['service_followup'] = {**result['service_followup'],'policy_source':'product_issue_summary',
                                         'policy_record_id':row['record_id']}
            return result
    return internal_review({**state,'knowledge_result':{'policy_retrieval':retrieval},
                            'service_review_reason':'transformer_handling_policy_unverified',
                            'suggested_actions_zh':['按当前订单商品和保修状态核对已确认定时故障的退换货措施。']})


def render_case_fact_intake(state, slots, db):
    from .fault_slot_pilot import _draft
    from agent.rag.fault_intake_fields import transformer_replacement_requested
    from agent.rag.intake_evidence import TRANSFORMER_REPLACEMENT_STAGE, transformer_video_template, verified_transformer_sku
    from .fault_slot_warranty import dated_order_warranty
    from .transformer_resolution import render_replacement_intake

    body = current_customer_text(state.get('body_text') or '')
    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    if (order.get('status') != 'found' or not all(item.get(key) for key in ('order_id', 'item_id', 'sku'))
            or (slots.get('goal') or {}).get('value') != 'replace'
            or not transformer_video_template(body, verified_transformer_sku(item), TRANSFORMER_REPLACEMENT_STAGE)):
        return None
    warranty = dated_order_warranty(state, item, db)
    if not warranty or warranty['status'] != 'in_warranty':
        return None
    scoped = _draft({**state, 'warranty_status': warranty['status'], 'product_warranty': warranty},
                    slots, TRANSFORMER_REPLACEMENT_STAGE, 'verified_transformer_replacement_review', '')
    result = render_replacement_intake(scoped)
    followup = result['service_followup']
    result['service_followup'] = {**followup, 'remedy_handoff': {**(followup.get('remedy_handoff') or {}),
        'order_id': item['order_id'], 'order_item_id': str(item['item_id']), 'sku': item['sku'],
        'component_sku': followup['component_sku'], 'customer_goal': 'replace', 'warranty_status': warranty['status'],
        'warranty_version': warranty.get('source_version'), 'diagnostic_status': 'customer_reported',
        'observation_message_id': state.get('message_id'), 'media_status': (slots.get('media') or {}).get('state'),
        'policy_record_id': followup.get('policy_record_id'), 'approval_status': 'pending'}}
    return result
