"""Specific intake steps for documented faults and mixed after-sales requests."""
import re

from .service_flow import current_customer_text, current_manual_review_quote


def reviewed_fault_path(state):
    if state.get('service_flow_mode') not in ('shadow', 'enforce') or state.get('error') or state.get('deferred'):
        return ''
    text = current_customer_text(state.get('body_text') or '')
    if current_manual_review_quote(text):
        return ''
    text = ' '.join(text.lower().replace('’', "'").split())

    def has(pattern):
        return re.search(pattern, text)

    if (has(r'\bconnectors?\b.{0,30}\bdamaged\b')
            and has(r'\bfloodlights?\b.{0,45}\bnot working\b')
            and has(r'\breplacement\b.{0,30}\bconnectors?\b')):
        return 'damaged_connector_and_light_diagnostics'
    if has(r'\bwarranty replacement\b') and has(r'\bthe product i purchased\b.{0,100}\bno longer working\b'):
        return 'warranty_order_and_symptom'
    if has(r'\bflash(?:ing)? blue\b') and has(r'\b(?:only (?:1|one) time|neither of the remotes)\b'):
        return 'complex_remote_review'
    if has(r'\b(?:alternate colors|change just one light)\b') and has(r'\b(?:one light|individually)\b'):
        return 'remote_model_for_individual_control'
    if has(r'\breplacement\b') and has(r'\b(?:order details|details of the order|order number)\b.{0,60}\battached invoice\b'):
        return 'order_attachment_first'
    if has(r'\b(?:burnt|burned) up\b') and has(r'\bmelted\b.{0,30}\b(?:connection|connector)\b'):
        return 'burnt_connection_order'
    if has(r'\bmissing\b.{0,45}\b(?:screws|connectors|parts)\b') and has(r'\bbrighter than\b|\bcome on and off\b'):
        return 'missing_parts_and_fault_diagnostics'
    if has(r'\bwhite\b.{0,40}\b(?:controllers?|remotes?)\b.{0,20}\bwork') and has(r"\bblack\b.{0,40}\b(?:don't work|do not work|not working)\b"):
        return 'mixed_remote_knowledge_check'
    if has(r'\bremote\b.{0,65}\b(?:will not operate|does not work|doesn.t work)\b') and has(r'\btested the batter(?:y|ies)\b.{0,25}\b(?:good|fine|working)\b'):
        return 'remote_fault_order'
    if has(r'\bremote\b.{0,80}\b(?:malfunctioned|stopped working entirely)\b'):
        return 'remote_fault_diagnostics'
    if has(r'\bnot responding to the remote\b') and has(r'\bsome\b.{0,45}\b(?:random colors|random patterns)\b'):
        return 'partial_remote_response_return'
    if has(r'\bsensor or (?:the )?light itself\b') and has(r'\bno longer works\b'):
        return 'sensor_or_light_diagnostics'
    if has(r'\blight go out\b.{0,55}\bother lights are working\b|\b(?:1|one) of \d+ lights? that no longer works?\b'):
        return 'single_light_diagnostics'
    if has(r'\blights will not light at all\b') and has(r'\b(?:the other|others)\b.{0,55}\b(?:normal light|brightness)\b'):
        return 'mixed_light_diagnostics'
    return ''


_DIAGNOSTIC_QUESTIONS = {
    'damaged_connector_and_light_diagnostics': (
        'Thank you for explaining that one connector arrived damaged and one floodlight does not work. '
        'Please leave the damaged connector out of use. From what you have already observed, did the '
        'floodlight ever turn on, and was it connected through the damaged connector? Once we have clarified '
        'these two issues, we can use your order details to confirm the product and purchase date.'
    ),
    'sensor_or_light_diagnostics': (
        'From what you already observed, did the light stay off even when it was dark, or was it switching '
        'on and off at unexpected times? If you already tried another identical light in the same place, '
        'please share what happened. That helps distinguish the sensor from the light itself.'
    ),
    'single_light_diagnostics': (
        'You mentioned that the other lights still work. If you already tried a spare in the same location, '
        'please tell us whether it worked there. Is the original light completely dark or does it come on intermittently?'
    ),
    'mixed_light_diagnostics': (
        'Thank you for explaining that some lights are completely dark and others are very dim, and for trying '
        'spares. Please tell us whether the spares worked normally in each affected location and whether the '
        'remaining dim lights are on the same run. There is no need to repeat checks already completed.'
    ),
    'remote_fault_diagnostics': (
        'Does the remote fail on every button, or only on certain buttons? If you already tried a known-good '
        'battery or tested it at close range, please tell us the result.'
    ),
    'missing_parts_and_fault_diagnostics': (
        'Please share the order number for the box missing screws and connectors, and the order numbers for the '
        'affected lights if they are from different orders. For the lights that differ in brightness or switch '
        'on and off, please tell us whether they are on the same transformer zone and whether the symptoms '
        'started together. Please share the results of any checks already completed.'
    ),
}


def remote_types(text):
    text = ' '.join(current_customer_text(text).lower().split())
    patterns = {
        'black': r'\bblack\b.{0,26}\b(?:remotes?|controllers?|up close|close.range)\b|黑色.{0,8}遥控',
        'white': r'\bwhite\b.{0,26}\b(?:remotes?|controllers?|50\b|long.range)\b|白色.{0,8}遥控',
        'urtom': r'\burtom\b.{0,24}\b(?:remotes?|controllers?)\b|urtom.{0,8}遥控',
    }
    return [kind for kind, pattern in patterns.items() if re.search(pattern, text, re.I)]


def _remote_manual(state, kinds):
    from app.config import get_settings
    from agent.manual_workbench import ask
    from .manual_reply import _manual_answer

    order = state.get('service_order_context') or {}
    catalog = state.get('service_product_context') or {}
    sku = ((order.get('selected_item') or {}).get('sku') if order.get('status') == 'found' else None)
    sku = sku or (catalog.get('sku') if catalog.get('status') == 'found' else None)
    details = {'remote_types': kinds, 'sku': sku, 'sources': []}
    if not sku or not kinds:
        return {**details, 'status': 'identity_unconfirmed'}
    settings = get_settings()
    database = settings.service_manual_catalog_path or settings.db_path
    question = 'How do I troubleshoot or set one light individually using the ' + ' and '.join(kinds) + ' remote?'
    try:
        result = _manual_answer(database, sku, question, ask)
    except Exception as error:
        from .run_budget import BudgetExceeded
        if isinstance(error, BudgetExceeded):
            raise
        return {**details, 'status': 'retrieval_failed'}
    evidence = result.get('evidence') or []
    cited = [evidence[i-1] for i in result.get('citations', []) if type(i) is int and 0 < i <= len(evidence)]
    supported = ' '.join(str(x.get('text') or '') for x in cited)
    scoped = all(re.search(r'\b'+kind+r'\b', supported, re.I) for kind in kinds)
    if result.get('status') != 'answered' or not cited or not scoped or not result.get('answer'):
        return {**details, 'status': 'applicable_section_unverified'}
    return {**details, 'status': 'answered', 'answer': result['answer'],
            'sources': [{k: row.get(k) for k in ('filename', 'section_title', 'page_start', 'page_end')}
                        for row in cited]}


def render_reviewed_fault_path(state, reason):
    if reason in ('single_light_diagnostics', 'mixed_light_diagnostics'):
        from .light_out import branch, render
        if key := branch(state):
            return render(state, key)
    from .business_policy import known_orders
    from .return_intake import KIND, render_return_intake

    service = state.get('service_classification') or {}
    if reason == 'complex_remote_review':
        from .human_review import internal_review
        return internal_review({**state, 'service_review_reason': reason,
                                'suggested_actions_zh': ['人工复核蓝闪及遥控失效；若缺订单号，可在人工处理中补齐。']})
    if reason == 'order_attachment_first' and not known_orders(state):
        from .human_review import internal_review
        return internal_review({**state, 'service_review_reason': 'order_attachment_unverified',
                                'suggested_actions_zh': ['先核实发票是否可读取及是否含可用订单号。无法核验时再向客户索单。']})
    if reason == 'partial_remote_response_return':
        return render_return_intake({**state, 'service_classification': {
            **service, 'return_fault_diagnostics': False,
        }})
    if reason in ('mixed_remote_knowledge_check', 'remote_model_for_individual_control'):
        manual = _remote_manual(state, remote_types(state.get('body_text') or ''))
        state = {**state, 'manual_reply': manual}
        if manual['status'] == 'answered':
            message = re.sub(r' *\[\d+(?:\s*,\s*\d+)*\]', '', manual['answer'])
            stage = 'troubleshooting'
        elif reason == 'mixed_remote_knowledge_check':
            from .human_review import internal_review
            return internal_review({**state, 'service_review_reason': 'mixed_remote_manual_unverified'})
        else:
            message = ('Could you share the model number from the light or power supply label and a photo '
                       'or model number of the remote? Please let us know whether it is black, white, or marked URTOM. '
                       'That will help us locate the instructions for controlling one light at a time.')
            stage = 'clarifying_product'
    elif reason in ('order_attachment_first', 'warranty_order_and_symptom'):
        have_order = bool(known_orders(state))
        stage = 'verifying_return_order' if have_order else 'awaiting_order'
        message = ('We will use the order number already provided to verify the purchase.'
                   if have_order else 'Could you share your order number so we can verify the purchase?')
        if reason == 'warranty_order_and_symptom':
            message += ' Please also tell us what happens when you try to use the product and which part is affected.'
    elif reason in ('remote_fault_order', 'burnt_connection_order'):
        have_order = bool(known_orders(state))
        stage = 'verifying_return_order' if have_order else 'awaiting_order'
        message = ('We will use the order number already provided to verify your purchase and review the applicable options.'
                   if have_order else 'Could you share your order number so we can verify your purchase and review the applicable replacement or return options?')
        if reason == 'burnt_connection_order':
            message = 'Please stop using the affected light and connector. Do not power them on again or perform further tests. ' + message
    else:
        stage = 'troubleshooting'
        message = _DIAGNOSTIC_QUESTIONS[reason]
        if reason == 'missing_parts_and_fault_diagnostics' and known_orders(state):
            message = message[message.index('For the lights'):]
    name = state.get('customer_name') or 'Customer'
    return {
        **state, 'service_stage': stage, 'service_review_reason': reason,
        'service_stage_proposal': {'stage': stage, 'reason': reason},
        'service_followup': {'kind': KIND, 'requires_human_review': False, 'customer_reply_required': True},
        'return_plan': None, 'refund_plan': None,
        'reply_draft': f'Dear {name},\n\n{message}\n\nBest regards,\nSUNVIE Support Team',
    }
