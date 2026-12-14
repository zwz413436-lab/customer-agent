"""Preserve the customer's completed checks when a purchase fact is still missing."""

import re

from .business_policy import known_orders
from .human_review import needs_manual_review
from .order_identifiers import restored_order_only
from .service_flow import current_customer_text


def _current_transaction_action(state):
    service = state.get('service_classification') or {}
    action = service.get('transaction_action') or ''
    proof = service.get('request_validation') or {}
    quote = proof.get('quote') or ''
    field = proof.get('source_field', 'body_text')
    source = current_customer_text(state.get(field) or '') if field in ('body_text', 'subject') else ''
    if (action in ('cancel_order', 'refund_status', 'replacement_basis') and proof.get('source_message_id') == state.get('message_id')
            and quote and quote in source):
        return action
    return ''


_SUPPLEMENT_REVIEWS = {
    'refund_payment_evidence_review': ('return_refund', 'other', 'refund_money', ['reported_payment_screenshot'],
        '已取得客户提交退款凭据的说明，核对截图、对应商品、金额和既有退款方案。'),
    'replacement_component_shipment_review': ('order_shipping', 'missing_part', None, ['replacement_receipt', 'missing_component'],
        '客户报告换件收到但仍缺配件，核对包装清单、该配件的补寄记录和分开发送状态。'),
    'contact_case_link_review': ('unclear', 'other', None, ['shipping_contact'],
        '保留本轮配送资料，核对对应的原事项、已实发承诺及履约记录后续办。'),
}
_SUPPLEMENT_REPLIES = ('provided_order_needs_issue', 'current_request_needed',
                       'submitted_photos_receipt', 'original_item_return_policy')


def _current_supplement(state, text):
    from app.config import get_settings
    from .service_flow import current_transaction_request, observed_symptom_quote

    if not get_settings().service_fault_slot_pilot_enabled:
        return ''
    visible = re.sub(r'https?://\S+', '', text)
    if re.search(r'\b(?:cancel|changed my mind|instead)\b', visible, re.I):
        return ''
    context = state.get('service_order_context') or {}
    if (re.match(r'\s*the following is (?:a )?copy of my order\b', visible, re.I)
            and known_orders(state) and context.get('status') == 'found'
            and not state.get('customer_statement_context') and '?' not in visible):
        return 'provided_order_needs_issue'
    if (re.search(r'\b(?:attached|sent|provided)\b[^.!?]{0,60}\bpayment (?:screenshot|receipt)\b', visible, re.I)
            and re.search(r'\brefund\b', visible, re.I)
            and not re.search(r"\b(?:not|never|haven[’']t|didn[’']t)\b[^.!?]{0,20}\b(?:attached|sent|provided)\b[^.!?]{0,60}\bpayment (?:screenshot|receipt)\b", visible, re.I)):
        return 'refund_payment_evidence_review'
    if (re.search(r'\b(?:pictures?|photos?)\b', visible, re.I)
            and re.search(r'\bdid\s+you\s+receive\s+(?:them|the pictures|the photos)\b', visible, re.I)
            and not current_transaction_request(visible)):
        return 'submitted_photos_receipt'
    if (re.search(r'\breceived\b[^.!?]{0,40}\breplacement\b', visible, re.I)
            and re.search(r'\b(?:no|missing) (?:connectors?|brackets?|parts?|remotes?|sensors?)\b', visible, re.I)
            and re.search(r'\bshipped sep[ae]rately\b', visible, re.I)
            and not re.search(r"\b(?:not|never|haven[’']t|didn[’']t)\b[^.!?]{0,15}\breceived?\b", visible, re.I)):
        return 'replacement_component_shipment_review'
    if (re.search(r'\btransformer\b[^.!?]{0,35}\breceived\b|\breceived\b[^.!?]{0,35}\btransformer\b', visible, re.I)
            and re.search(r'\bwhat\b[^.!?]{0,35}\bdo\s+with\s+(?:(?:the|my)\s+)?(?:broken|old|original)\s+(?:one|unit|transformer)\b', visible, re.I)):
        return 'original_item_return_policy'
    physical_issue = re.search(r'\b(?:light|connector|sensor|transformer|product|lens)\b[^.\n]{0,25}\b(?:damaged|cracked|broken|faulty|defective)\b', visible, re.I)
    if (len(visible) <= 360 and '?' not in visible and not current_transaction_request(visible)
            and not observed_symptom_quote(visible) and not physical_issue):
        from .after_sales_followup import _replacement_contact_fields
        address, phone = _replacement_contact_fields(visible)
        if address and phone:
            return 'contact_case_link_review'
    service = state.get('service_classification') or {}
    empty = not re.sub(r'(?im)^\s*sent from my (?:iphone|ipad|android)\.?\s*$', '', visible).strip()
    if (empty and service.get('request_purpose') == 'unclear' and not state.get('customer_statement_context')
            and not state.get('service_followup_context') and state.get('conversation_id') and state.get('message_id')
            and '?' not in (state.get('subject') or '') and not current_transaction_request(state.get('subject') or '')):
        from app.db import get_db
        from .after_sales_followup import _current_image
        if not _current_image(get_db(), state['message_id']):
            return 'current_request_needed'
    return ''


def match(state):
    from .diagnostic_followup import _claimed_media

    if (state.get('service_flow_mode') not in ('shadow', 'enforce') or state.get('error') or state.get('deferred')
            or (state.get('troubleshooting_progress') or {}).get('current') or needs_manual_review(state)):
        return ''
    text = current_customer_text(state.get('body_text') or '')
    context = state.get('service_order_context') or {}
    status = context.get('status')
    orders = known_orders(state)
    transaction = _current_transaction_action(state)
    if transaction:
        return transaction + '_request'
    if supplement := _current_supplement(state, text):
        return supplement
    restored = restored_order_only(text)
    if status in ('found', 'ambiguous') and restored and any(
            item.get('order_id') == restored for item in context.get('items') or []):
        # If the original problem is already known, let the continuation use it.
        previous = (state.get('customer_statement_context') or {}).get('customer_message') or ''
        if not previous and not state.get('service_followup_context'):
            return 'restored_order_needs_item_and_issue'
    supply_checked = re.search(r'\b(?:verified|confirmed)\b[^.!?\n]{0,100}\b(?:power|voltage|current)\b'
                               r'[^.!?\n]{0,42}\b(?:reaching|getting to|being sent|at the (?:light|fixture))\b', text, re.I)
    photos_provided = _claimed_media(text) or bool(re.search(
        r'\b(?:see|please see)\s+(?:the\s+)?attached\s+(?:photos|pictures|images)\b', text, re.I))
    if (status == 'ambiguous' and supply_checked and photos_provided
            and not re.search(r'\b(?:not|never|haven.t|couldn.t)\s+(?:verified|confirmed|verify|confirm)\b', text, re.I)
            and re.search(r'\b(?:light|fixture|lamp|pathway)\b', text, re.I)
            and re.search(r'\b(?:not turning on|still not working|won.t turn on|does not light up)\b', text, re.I)
            and re.search(r'\b(?:help (?:please )?replace|replacement|replace (?:it|the light))\b', text, re.I)):
        return 'power_reported_item_needs_binding'
    cable = re.search(r'\b(?:wire|cable)\b[^.!?\n]{0,75}\b(\d+)\s*(?:ft|feet)\b'
                      r'[^.!?\n]{0,55}\b(?:received|got)\s+(?:only\s+)?(\d+)\s*(?:ft|feet)\b', text, re.I)
    battery_test = re.search(r'\b(?:checked|tested|tried)\b[^.!?\n]{0,60}\bconnect\w*\b'
                             r'[^.!?\n]{0,30}\b12\s*[- ]?\s*(?:volt|v)\s+battery\b', text, re.I)
    if (status in (None, 'not_provided') and not orders and cable and int(cable[1]) > int(cable[2])
            and battery_test and re.search(r'\blights?\b[^.!?\n]{0,30}\b(?:did not work|does not work)\b', text, re.I)
            and not re.search(r'\b(?:will|going to|not|never)\s+(?:test|try|connect)\b', battery_test[0], re.I)
            and re.search(r'\breplacement\b', text, re.I) and re.search(r'\brefund(?:ed)?\b[^.!?\n]{0,25}\bdifference\b', text, re.I)):
        return 'mixed_fault_purchase_requires_order'
    from .current_order_continuations import match as continuation
    if action := continuation(state):
        return action['reason']
    return ''


def render(state, reason):
    from .return_intake import KIND

    if reason in (*_SUPPLEMENT_REPLIES, *_SUPPLEMENT_REVIEWS):
        from .human_review import internal_review

        if match(state) != reason:
            return internal_review({**state, 'service_review_reason': 'current_order_context_changed'})
        if reason == 'original_item_return_policy':
            from .nodes.reply_drafter import run
            service = {'status': 'ok', 'issue_kind': 'other', 'request_purpose': 'warranty',
                       'missing_slots': [], 'knowledge_needs': ['return_refund_policy']}
            return run({**state, 'intent': 'A', 'sub_intent': None, 'service_classification': service})
        if reason == 'submitted_photos_receipt':
            from app.db import get_db
            from .after_sales_followup import _current_image, render as render_followup
            db = get_db()
            if _current_image(db, state['message_id']):
                count = db.execute("SELECT count(*) FROM attachments WHERE email_id=? AND lower(mime_type) LIKE 'image/%'",
                                   (state['message_id'],)).fetchone()[0]
                context = {**(state.get('customer_statement_context') or {}), 'attachment_count': count,
                           'attachment_status': 'present_unreviewed', 'attachment_message_ids': [state['message_id']]}
                return render_followup({**state, 'customer_statement_context': context}, 'requested_case_photo_received', db)
            return internal_review({**state, 'service_review_reason': 'referenced_photos_unavailable',
                                    'suggested_actions_zh': ['核对客户提到的前轮照片和存储记录，确认可用性后承接错发事项。']})
        if reason in _SUPPLEMENT_REVIEWS:
            purpose, kind, sub_intent, fields, instruction = _SUPPLEMENT_REVIEWS[reason]
            return internal_review({**state, 'intent': 'C' if purpose == 'return_refund' else 'A',
                'sub_intent': sub_intent, 'service_review_reason': reason, 'suggested_actions_zh': [instruction],
                'service_classification': {'status': 'ok', 'request_purpose': purpose, 'issue_kind': kind},
                'service_followup': {'kind': reason, 'source_message_id': state.get('message_id'), 'received_fields': list(fields)},
                'return_plan': None, 'refund_plan': None})
        if reason == 'provided_order_needs_issue':
            slot = 'issue_description'
            message = 'Thank you for the order information. Could you tell us what problem you are having with this product?'
        else:
            slot = 'customer_request'
            message = 'Could you tell us what you need help with?'
        return {**state, 'intent': 'A', 'sub_intent': None, 'service_stage': 'clarifying_issue',
                'service_review_reason': reason, 'service_stage_proposal': {'stage': 'clarifying_issue', 'reason': reason},
                'service_classification': {'status': 'ok', 'request_purpose': 'unclear', 'issue_kind': 'unclear', 'missing_slots': [slot]},
                'service_followup': {'kind': KIND, 'missing_slot': slot, 'customer_reply_required': True},
                'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda\nSUNVIE Support Team',
                'return_plan': None, 'refund_plan': None}

    if reason in ('cancel_order_request', 'refund_status_request', 'replacement_basis_request'):
        from .human_review import internal_review

        action = _current_transaction_action(state)
        if reason != action + '_request':
            return internal_review({**state, 'service_review_reason': 'current_order_context_changed'})
        if action == 'replacement_basis':
            message = ('Was the part missing from the package, or are you replacing a part that was lost or stopped working?')
            return {**state, 'service_stage': 'clarifying_issue', 'service_review_reason': reason,
                    'service_stage_proposal': {'stage': 'clarifying_issue', 'reason': reason},
                    'service_followup': {'kind': KIND, 'missing_slot': 'resend_basis', 'customer_reply_required': True},
                    'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda\nSUNVIE Support Team',
                    'return_plan': None, 'refund_plan': None}
        if known_orders(state):
            review_reason = 'cancellation_requires_review' if action == 'cancel_order' else 'refund_status_lookup_required'
            return internal_review({**state, 'service_review_reason': review_reason,
                                    'suggested_actions_zh': ['核对该订单能否取消并审核取消请求。' if action == 'cancel_order'
                                                            else '核对该订单退款执行记录和支付渠道状态。']})
        from .order_intake import decide, render as order_reply

        decision = decide(state, required=True)
        prepared = {**state, 'service_stage': 'awaiting_order', 'service_review_reason': reason,
                'service_stage_proposal': {'stage': 'awaiting_order', 'reason': reason},
                'service_followup': {'kind': KIND, 'missing_slot': 'order', 'customer_reply_required': True},
                'return_plan': None, 'refund_plan': None}
        return order_reply(prepared, {**decision, 'goal': action} if decision else decision, reason=reason)

    if reason not in ('mixed_fault_purchase_requires_order', 'power_reported_item_needs_binding',
                      'restored_order_needs_item_and_issue'):
        from .current_order_continuations import match as continuation, render as render_continuation
        from .human_review import internal_review

        action = continuation(state)
        return (render_continuation(state, action) if action and action['reason'] == reason
                else internal_review({**state, 'service_review_reason': 'current_order_context_changed'}))

    if reason == 'mixed_fault_purchase_requires_order':
        from .rag_remedy_intake import render as render_template

        service = {'status': 'ok', 'issue_kind': 'fault', 'request_purpose': 'return_refund',
                   'knowledge_needs': ['return_refund_policy'], 'missing_slots': ['order']}
        result = render_template({**state, 'intent': 'C', 'sub_intent': 'replace', 'service_classification': service},
                                 'request_order_before_policy_review')
        if not result.get('reply_draft'):
            return result
        message = ('Thank you for describing the cable length difference and for having the light tested. '
                   'Could you please provide your Amazon order number? With that, we can identify the affected light '
                   'for your replacement request and check the cable price difference.')
        if re.search(r'\btransformer\b[^.!?]{0,100}\b(?:cover|covered)\b', state['body_text'], re.I):
            message += ' We can also identify the transformer and verify what the receiver cover is for.'
        return {**result, 'service_review_reason': reason,
                'service_stage_proposal': {'stage': 'awaiting_order', 'reason': reason},
                'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda'}
    if reason == 'power_reported_item_needs_binding':
        message = ('Thank you for checking that power reaches the light and for including the photos. '
                   'We’ll use them to match the affected pathway light to your order. If the model or product name '
                   'isn’t visible in those photos, could you tell us which light needs replacing?')
        actions = ['先用已提供的订单照片和灯具照片核对故障商品。型号仍不能区分时，只问具体商品。']
        purpose = 'return_refund'
    else:
        message = ('Thank you for providing your order number. We located the order. '
                   'Could you tell us which item needs warranty support and what problem you’re seeing?')
        actions = ['订单号已核实，补充客户实际遇到的问题和涉及商品，避免重复索单。']
        purpose = 'warranty'
    stage = 'clarifying_product'
    service = {'status': 'ok', 'issue_kind': 'fault' if purpose == 'return_refund' else 'unclear',
               'request_purpose': purpose, 'missing_slots': ['product']}
    return {**state, 'intent': 'C' if purpose == 'return_refund' else 'A', 'service_classification': service,
            'service_stage': stage, 'service_review_reason': reason, 'suggested_actions_zh': actions,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': KIND, 'requires_human_review': purpose == 'return_refund',
                                 'customer_reply_required': True},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda'}


def draft_in_ground_warranty_choice(state):
    """Use the reviewed failure policy after a unique order description match."""
    from app.db import get_db
    from .fault_intake import verified_remedy_warranty
    from .return_intake import KIND, _approved_light_order_quantity, _product_policy_evidence

    order = state.get('service_order_context') or {}
    if (order.get('selection_basis') != 'customer_in_ground_family_and_power'
            or not verified_remedy_warranty(state) or state['product_warranty']['status'] != 'in_warranty'
            or needs_manual_review(state)):
        return None
    text = current_customer_text(state.get('body_text') or '')
    count = re.search(r'\b([1-9]\d?)\s+(?:of\s+(?:the|these|my)\s+)?(?:lights?|lamps?)\b[^.!?\n]{0,90}'
                      r'\b(?:are out|have stopped working|are not working)\b', text, re.I)
    if not count or not re.search(r'\bwarranty replacement\b', text, re.I):
        return None
    record_id = 'product-issue-lv-089'
    item = order['selected_item']
    service = {**(state.get('service_classification') or {}), 'record_id': record_id}
    db = get_db()
    evidence = _product_policy_evidence({**state, 'service_classification': service}, item['sku'], db)
    ordered = _approved_light_order_quantity(db, item, evidence, record_id)
    if not ordered or int(count[1]) * 2 > ordered:
        return None
    reason, stage = 'verified_in_ground_warranty_choice', 'awaiting_return_choice'
    return {**state, 'service_classification': service, 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': KIND, 'customer_reply_required': True,
                                 'policy_match': 'verified', 'policy_record_id': record_id},
            'knowledge_result': {'status': 'found', 'policy_evidence': [{**entry, 'record_id': record_id} for entry in evidence]},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': ('Dear Customer,\n\nI found the in-ground lights on your order and confirmed they are still '
                            'under warranty. We can offer you a replacement for the affected lights. '
                            'Would you like to proceed with the replacement?\n\nBest regards,\nLinda')}
