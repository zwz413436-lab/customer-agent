"""Recover a bounded reply from order-bound manuals, policy, or component facts."""

import re
import sqlite3

from .business_policy import known_orders
from .human_review import needs_manual_review
from .service_flow import current_customer_text, current_manual_review_quote, current_transaction_request


_MANUAL_STEPS = {
    'LHBW-05-12C': (7, r'Check if other lights on the same line stop working\.'),
    'FCL-01B-02S': (17, r'Please make sure Wi-Fi connected to your phone is 2\.4GHz\s*'
                        r'\(5GHz Wi-Fi network is not supported\)\.'),
    'LVT-MH-100W': (6, r'When the indicator of .2H. .4H. .6H. .8H. .10H. turns green separately, '
                       r'the transformer will turn off after 2/4/6/8/10 hours automatically\.'),
}


def _manual_quote(sku, page, pattern, *, database=None, cover_model=None, expected_sha256=None):
    from app.config import get_settings
    from agent.manual_attachments import resolve_files
    from agent.rag.service_knowledge import _evidence
    import pymupdf

    if database is None:
        settings = get_settings()
        database = settings.service_manual_catalog_path or settings.db_path
    try:
        _, files = resolve_files(database, sku)
        excerpts = []
        for source in files:
            if source['pages'] < page or (expected_sha256 and source['sha256'] != expected_sha256):
                continue
            with pymupdf.open(source['path']) as manual:
                if cover_model:
                    from .product_catalog import mentions_product_identity

                    cover = ' '.join(manual[0].get_text().split())
                    if not mentions_product_identity(cover, cover_model):
                        continue
                quote = re.search(pattern, ' '.join(manual[page - 1].get_text().split()), re.I)
            if quote:
                filename = source['path'].name
                excerpts.append(_evidence(filename, quote[0], source['sha256'], 'pdf',
                    {'file': filename, 'page_start': page, 'page_end': page, 'sku': sku},
                    'verified', 'verified_product_manual', f'manual:{sku}:p{page}'))
    except (OSError, ValueError, sqlite3.Error, RuntimeError):
        return None
    return excerpts[0] if len(excerpts) == 1 else None


_PRINTED_TRANSFORMER_MODELS = {
    'LVT-MT120-1214AC': 'LVT-MH-120W',
    'LVT-MT200-1214AC': 'LVT-MH-200W',
    'LVT-MT300-1214AC': 'LVT-MH-300W',
}
_NO_TRANSFORMER_DISPLAY = re.compile(r'\b(?:no power (?:showing|displayed)|display (?:is |stays? )?blank|'
                                     r'nothing (?:is )?show(?:s|ing) on the display)\b', re.I)
_RESET_ALREADY_TRIED = re.compile(
    r'\b(?:tried|did|performed|completed)\b[^.!?]{0,30}\breset\b'
    r'|\b(?:already\s+reset|restored (?:the unit to )?factory settings)\b'
    r'|\breset\b[^.!?]{0,25}\b(?:did not|didn.t|failed)\b'
    r'|\b(?:held|pressed|pushed)(?:\s+and\s+held)?\s+(?:down\s+)?(?:the\s+)?["“\']?enter\b', re.I,
)
_QUESTION_TAIL = re.compile(
    r'(?:[,;:–—]\s*(?:(?:and|but)\s+)?|\s+(?:and|but)\s+)'
    r'(?=(?:can|could|may|should|would|do|does|is|are|how|what)\b)', re.I,
)
_RESET_ACTION_BOUNDARY = re.compile(r'(?:[,;]\s*)?(?:and|but)\s+(?=(?:I|we|he|she|they)\b)', re.I)
_TRANSFORMER_ID = re.compile(r'\bLVT-[A-Z0-9]+(?:-[A-Z0-9]+)*\b', re.I)
_NAMED_MODEL = re.compile(
    r'\bmodel(?:\s+(?:number|no\.?))?\s*(?:is\s+|[.:#]\s*)?([A-Z0-9][A-Z0-9-]*)\b', re.I,
)
_REPORTED_SPARK = re.compile(
    r'\b(?:(?:the|my|our|this)\s+(?:transformer|unit|power supply|outlet|plug|connector)|it)\s+'
    r'(?:sparked|(?:was|started|began)\s+sparking)\b', re.I,
)


def _reported_manual_safety_hold(text):
    # The usual matcher skips questions. Preserve an actual observation before a follow-up question.
    return any(current_manual_review_quote(part) for part in _QUESTION_TAIL.split(text))


def _reported_spark_before_question(text):
    for sentence in re.split(r'(?<=[.!?。！？;；])|\n', text):
        for incident in _REPORTED_SPARK.finditer(sentence):
            # A question that follows the report does not make the report hypothetical.
            prefix = sentence[:incident.start()]
            if not re.search(r'\b(?:if|unless|whether|wonder|suppose|imagine|not|never)\b|don.t', prefix, re.I):
                return True
    return False


def _reported_reset_attempt(text):
    for clause in re.split(r'(?<=[.!?。！？;；])|\n', text):
        for attempt in _RESET_ALREADY_TRIED.finditer(clause):
            prefix = clause[:attempt.start()]
            if re.search(r'\b(?:if|unless)\b', prefix, re.I):
                continue
            prefix = _RESET_ACTION_BOUNDARY.split(prefix)[-1]
            if re.search(r'\b(?:no|not|never|haven.t|hasn.t|didn.t)\b[^,.!?]{0,32}$', prefix, re.I):
                continue
            if re.search(r'\b(?:have|has|had)\s+(?:i|you|we|they)\s*(?:already\s*)?$', prefix, re.I):
                continue
            return True
    return False


def _manual_source_statement(state):
    statement = state.get('customer_statement_context') or {}
    if (statement.get('source_message_id') and state.get('message_id')
            and statement.get('current_message_id') == state['message_id']
            and statement.get('source_message_id') != state['message_id']):
        return current_customer_text(statement.get('customer_message') or '')
    return ''


def draft_reported_transformer_manual(state):
    """A model on a verified manual cover authorizes technical guidance, not a remedy."""
    from .product_catalog import mentions_product_identity

    service = state.get('service_classification') or {}
    if (service.get('request_purpose') != 'troubleshooting'
            or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or state.get('error') or state.get('deferred') or needs_manual_review(state)
            or (state.get('troubleshooting_progress') or {}).get('current')):
        return None
    text = current_customer_text(state.get('body_text') or '')
    prior = _manual_source_statement(state)
    if current_transaction_request(text) or _reported_manual_safety_hold(text) or _reported_manual_safety_hold(prior):
        return None
    models = [model for model in _PRINTED_TRANSFORMER_MODELS if mentions_product_identity(text, model)]
    if len(models) != 1:
        return None
    model = models[0]
    sku = _PRINTED_TRANSFORMER_MODELS[model]
    order = state.get('service_order_context') or {}
    item_sku = (order.get('selected_item') or {}).get('sku') if order.get('status') == 'found' else None
    catalog = state.get('service_product_context') or {}
    catalog_sku = catalog.get('sku') if catalog.get('status') == 'found' else None
    normalized = re.sub(r'[ \t]*[-‐‑‒–—−][ \t]*', '-', text).upper()
    other_models = set(_TRANSFORMER_ID.findall(normalized))
    other_models.update(value for value in _NAMED_MODEL.findall(normalized) if re.search(r'\d', value))
    if (any(context.get('status') in ('ambiguous', 'conflict') for context in (order, catalog))
            or any(_PRINTED_TRANSFORMER_MODELS.get(identified, identified) != sku for identified in other_models)
            or any(identified and identified != sku for identified in (item_sku, catalog_sku))):
        return None

    if (_NO_TRANSFORMER_DISPLAY.search(text) and re.search(r'\breset\b', text, re.I)
            and not _reported_spark_before_question(text) and not _reported_spark_before_question(prior)
            and not _reported_reset_attempt(text) and not _reported_reset_attempt(prior)):
        evidence = _manual_quote(sku, 13,
            r'restore the transformer to factory settings, press and hold the "ENTER" key for 3 seconds'
            r'.{0,630}Press any key to open the transformer display', cover_model=model)
        message = ('The manual for your transformer notes that the display can go dark when idle. '
                   'Press any key to see whether it wakes. If the display wakes, hold ENTER for 3 seconds '
                   'to restore factory settings. If it stays blank, please let us know so we can review the next step.')
        reason = 'reported_transformer_manual_reset'
    elif (re.search(r'\bgarage door openers?\b', text, re.I)
            and re.search(r'\b(?:lights (?:are|switch|turn) on|turn (?:the )?lights on|'
                          r'lights\b[^.!?]{0,70}\bwhen they(?:[’\']re| are) on)\b', text, re.I)
            and re.search(r'\b(?:lights (?:are|switch|turn) off|turn (?:the )?lights off)\b', text, re.I)):
        evidence = _manual_quote(sku, 3,
            r'Increase the separation between the equipment and receiver\..{0,175}'
            r'Consult the dealer or an experienced radio/TV technician for help', cover_model=model)
        message = ('The on/off comparison is helpful. We can’t determine which component is causing the issue '
                   'from that observation alone. The manual’s general interference guidance suggests increasing the '
                   'separation between the equipment and the receiver. If that is impractical or doesn’t help, '
                   'please have a qualified technician assess the installation.')
        reason = 'reported_transformer_manual_interference'
    else:
        return None
    return _reply(state, 'troubleshooting', reason, message, evidence=[evidence]) if evidence else None


def _component_message(state, sku, text, tags):
    from agent.rag.product_identity import reported_power
    from agent.rag.retrieval_context import build_retrieval_context
    from .diagnostic_followup import _claimed_media

    service = state['service_classification']
    item = state['service_order_context']['selected_item']
    product = item.get('product') or {}
    names = ' '.join(str(v or '') for v in (item.get('name'), product.get('name_zh'), product.get('name_en')))
    if (service.get('record_id') != 'product-issue-power-042' or not
            (sku.startswith(('KT-', 'KTW-', 'KIT')) or re.search(r'\bkit\b|套装', names, re.I))):
        return None
    if re.search(r'\bLVT[-_][a-z0-9_-]+\b', text, re.I):
        return None
    context = build_retrieval_context(text, state)
    if context['conflicts'] or re.match(r'LVT[-_]', context['product'].get('sku') or '', re.I):
        return None
    blank = 'display_blank' in tags
    transformer_mentioned = re.search(r'\btransformer\b|变压器', text, re.I)
    all_dark = bool(re.search(r'\bnone (?:are|is) working\b|\ball (?:of )?(?:the )?lights are not working\b', text, re.I)
                    or 'lights_off' in tags)
    if not (blank or (transformer_mentioned and all_dark)):
        return None
    if blank:
        message = ('Thank you for checking the display. Could you share the model number printed on the transformer label? '
                   'We’ve identified your lighting kit and need to confirm which transformer it contains.')
        return 'clarifying_product', 'kit_component_identity_required', message
    if (_claimed_media(text) and re.search(r'\b(?:[2-9]|\d{2}|two|three|four|five|six|seven|eight|nine|all) lights\b', text, re.I)
            and not re.search(r'\b(?:single light|one light by itself|one light alone)\b', text, re.I)):
        message = ('Thank you for sending the test video. Did you also test one light by itself? '
                   'If so, could you tell us whether that light came on?')
        return 'clarifying_issue', 'kit_isolated_test_result_needed', message
    details = ' We have your note that it is rated at 60 watts.' if reported_power(text, subject='transformer') == 60 else ''
    message = ('Could you share the model number printed on the transformer label?'
               + details + ' This will help us identify the correct transformer for your lighting kit.')
    return 'clarifying_product', 'kit_component_identity_required', message


def _awaits_direct_light_test(state):
    from .light_out import _prior_rows

    sent = next((row for row in _prior_rows(state) if row['direction'] == '发'
                 and row['send_status'] in ('已发送', 'sent')), None)
    text = ' '.join(current_customer_text(sent['body_text'] or '').split()) if sent else ''
    return bool(re.search(r'\b(?:test|testing)\b[^.!?]{0,100}\bdirectly to the transformer\b', text, re.I))


def _policy_clarification(state, text):
    from .diagnostic_followup import _claimed_media
    from .return_intake import _product_policy_evidence

    record = state['service_classification'].get('record_id')
    sku = state['service_order_context']['selected_item']['sku']
    if (record == 'product-issue-lv-092' and _claimed_media(text)
            and re.search(r'\bflicker\w*\b', text, re.I)
            and re.search(r'\b(?:stopp(?:ed|ing) (?:completely|working)|stopped turning on)\b', text, re.I)):
        message = ('Thank you for sending the video. Is this the only light from that order that has stopped working? '
                   'We’ll use your answer and the video to review the service options.')
        reason = 'bound_light_fault_policy_quantity'
        if (re.search(r'\b(?:the|this|one) light\b', text, re.I) and not re.search(
                r'\bdirect(?:ly)?\b', text, re.I) and _awaits_direct_light_test(state)):
            message = ('Thank you for sending the video of the affected light. If you tested that light directly '
                       'on the transformer as discussed, did it still stay off? If the video shows the original '
                       'wiring instead, please let us know.')
            reason = 'bound_light_fault_policy_direct_test_result'
    elif (record == 'product-issue-hv-007' and re.search(
            r'\b(?:change\w* randomly|randomly change\w*)\b', text, re.I) and re.search(
            r'\b(?:video|record)\b', text, re.I)):
        message = ('Thank you for telling us how many lights are affected and why the color changes are difficult '
                   'to capture. Could you confirm how many of the affected lights came from the order we have on file? '
                   'If any came from another purchase, please share the order number for that purchase.')
        reason = 'bound_random_color_policy_order_scope'
    else:
        return None
    evidence = _product_policy_evidence(state, sku)
    return (reason, message, evidence) if evidence else None


def _reply(state, stage, reason, message, *, evidence=(), policy=False, classification=None):
    from agent.rag.service_knowledge import validate_citations
    from .return_intake import KIND

    result = state.get('knowledge_result') or {}
    diagnostics = {**(result.get('diagnostics') or {}), 'verified_gap_resolution': reason,
                   'previous_technical_status': result.get('status') or state.get('rag_status')}
    knowledge = {**result, 'diagnostics': diagnostics}
    check = {'status': 'not_required', 'reason': reason}
    if evidence and policy:
        knowledge.update(status='found', policy_evidence=[{**row, 'record_id': row['canonical_id']} for row in evidence])
    elif evidence:
        knowledge.update(status='found', evidence=list(evidence))
        message += ' [1]'
        check = validate_citations(message, evidence)
        if check['status'] != 'ok':
            return None
    return {**state, 'service_classification': classification or state['service_classification'],
            'knowledge_result': knowledge, 'service_stage': stage, 'service_review_reason': reason,
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': KIND if policy else 'verified_evidence_gap',
                                 'requires_human_review': policy, 'customer_reply_required': True},
            'rag_status': 'found' if evidence else state.get('rag_status'),
            'citation_check': check,
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear Customer,\n\n{message}\n\nBest regards,\nLinda'}


def wireless_replacement_requested(text):
    return (bool(re.search(r'\bonly connect\w* (?:via|through|using) Bluetooth\b', text, re.I))
            and bool(re.search(r'\b(?:replaced|replacement)\b', text, re.I))
            and not re.search(r'\b(?:refund|working now|no longer|not only|never)\b', text, re.I))


def _reviewed_media_address(state, text, tags):
    from agent.rag.fault_intake_fields import replacement_requested
    from agent.rag.service_knowledge import _evidence
    from .fault_intake import verified_remedy_warranty
    from .light_out import _prior_rows, complete_shipping
    from .return_intake import _product_policy_evidence

    review = state.get('reviewed_fault_media') or {}
    asset_hash = review.get('sha256') or ''
    found = review.get('finding')
    if (found not in ('one_fixture_failed_wiring_checked', 'transformer_blank_after_outlet_checks')
            or not state.get('message_id') or review.get('message_id') != state['message_id']
            or not re.fullmatch(r'[a-f0-9]{64}', asset_hash) or not verified_remedy_warranty(state)
            or state['product_warranty']['status'] != 'in_warranty'):
        return None
    prior = _prior_rows(state)
    inbound = [current_customer_text(row['body_text'] or '') for row in prior if row['direction'] == '收']
    if any(complete_shipping(body) for body in [text, *inbound]):
        return None
    service = state['service_classification']
    sku = state['service_order_context']['selected_item']['sku']
    component_pending = False
    policy = []
    if found == 'one_fixture_failed_wiring_checked' and service.get('record_id') == 'product-issue-lv-092':
        policy = _product_policy_evidence(state, sku)
        if not any('不超过购买数量的50%' in row['supported_quote'] and '正常补发' in row['supported_quote'] for row in policy):
            return None
        from app.db import get_db
        import json

        row = get_db().execute('SELECT attributes_zh FROM product WHERE sku=? AND active=1', (sku,)).fetchone()
        try:
            pack = json.loads(row[0] or '{}').get('包装数量(支/套)') if row else None
        except (ValueError, AttributeError):
            return None
        if type(pack) is not int or pack < 2:
            return None
        observation = 'One fixture remains dark while the other lights work. The customer reports checking the wiring.'
    elif found == 'transformer_blank_after_outlet_checks' and service.get('record_id') == 'product-issue-power-042':
        sent = next((current_customer_text(row['body_text'] or '') for row in prior if row['direction'] == '发'
                     and row['send_status'] in ('已发送', 'sent')), '')
        compact = ' '.join(text.split())
        if ('display_blank' not in tags or not re.search(r'\bunplug(?:ged)?\b[^.!?]{0,140}\bplugged it back\b', compact, re.I)
                or not re.search(r'\b(?:several|multiple)\b[^.!?]{0,32}\b(?:outlets|plugs)\b', compact, re.I)
                or not re.search(r'\bunplug\b[^.!?]{0,150}\bplug\s+it\s+back\b', sent, re.I)
                or not any(re.search(r'\btransformers?\b', body, re.I) and replacement_requested(body) for body in inbound)):
            return None
        component_pending = True
        observation = 'The transformer is plugged in and its indicators stay dark when the button is pressed. The customer reports trying several outlets.'
    else:
        return None
    reason = 'verified_media_replacement_address'
    checked = _reply(state, 'awaiting_return_address', reason, 'Could you provide your shipping details?',
                     evidence=policy, policy=True, classification={**service, 'issue_kind': 'fault',
                                                                 'request_purpose': 'return_refund'})
    source = _evidence('Reviewed customer video', observation, asset_hash, 'reviewed_fault_video',
                       {'sku': sku, 'finding': found}, 'verified', 'reviewed_case_evidence', 'reviewed-video:' + asset_hash[:16])
    checked['knowledge_result'].update(status='found', evidence=[source])
    followup = {**checked['service_followup'], 'customer_choice': 'replacement',
                'component_sku_pending': component_pending, 'reviewed_evidence_id': source['evidence_id']}
    if component_pending:
        followup['affected_component'] = 'transformer'
        checked['suggested_actions_zh'] = ['已足够确认变压器故障。按套装核对正确的变压器配件 SKU，再安排履约。']
    return {**checked, 'intent': 'C', 'sub_intent': 'replace', 'rag_status': 'found', 'service_followup': followup}


_CONFIRMED_WIRING_REPAIR = re.compile(
    r'^\s*(?:(?:I|we|the purchaser)\s+)?(?:replaced|repaired|fixed)\s+'
    r'(?:the\s+)?(?:broken\s+)?(?:wire|wiring|cable)\b', re.I,
)
_UNRESOLVED_FIXTURE = re.compile(
    r'\b(?:still|continues? to|keeps?)\s+(?:fail\w*|flicker\w*|cut(?:s|ting)? out|not work\w*|'
    r'(?:is |are )?(?:broken|dark|out))\b'
    r'|\b(?:affected|other|remaining)\s+(?:lights?|fixtures?)\b[^.!?;]{0,30}'
    r'\b(?:doesn[’\']t work|don[’\']t work|won[’\']t (?:work|turn on)|does not work|do not work)\b', re.I,
)
_SYSTEM_TEST_PASSED = re.compile(
    r'(?:^|[.!?\n])\s*(?:(?:i|we)\s+)?tested\s+(?:the\s+)?(?:system|lights)\s+'
    r'(?:and\s+)?(?:(?:it is|they are|it was|they were)\s+)?working (?:perfectly|normally|properly|fine)\b'
    r'[.!\s]*(?:(?:thanks|thank you)[.!\s]*)?(?:sent from my [\w ]+[.!\s]*)?$', re.I,
)
_TIMER_DURATION = re.compile(
    r'\b(?:setting for hours|hours? settings?|countdown(?: mode)?)\b[^.!?]{0,32}'
    r'\b(?:will not|does not|won[’\']t|isn[’\']t|doesn[’\']t|not)\s+work(?:ing)?\b', re.I,
)
_PHOTOCELL_SWITCHES = re.compile(
    r'\b(?:turns?|switch(?:es|ing)?)\s+(?:on and off|off and on)\b[^.!?]{0,75}\b(?:dark|night)\b', re.I,
)
_PHOTOCELL_CLEANED = re.compile(
    r'\b(?:cleaned|wiped)\s+(?:off\s+)?(?:the\s+)?(?:photo(?:cell|\s+sensor)|light sensor)\b'
    r'[^.!?]{0,65}\b(?:still intermittent|still (?:turns?|switches?)|did not help|didn[’\']t help)\b', re.I,
)
_MODE_INDICATORS_UNLIT = (
    r'\b(?:\d+\s*(?:and|or|/|,)\s*)+\d+\s*hour\s+indicator(?: lights?)?s?\s+'
    r'(?:will not|won.t|do not|don.t|does not|doesn.t)\s+(?:come on|light up)\b')
_MODE_CONTROL_TESTED = re.compile(
    r"\b(?:i|we)\s+(?:have\s+)?(?:already\s+)?(?:pressed|cycled|tried|checked)\b[^.!?\n]{0,60}"
    r"\b(?:mode button|button|mode settings?|modes?)\b", re.I)
_STILL_DARK_SINGLE_LIGHT = (
    r'\b(?:(?:this|the|only) one|one (?:light|fixture))\b[^.!?\n]{0,30}'
    r'\b(?:will not|won.t|does not|doesn.t|still won.t|still does not)\s+(?:light\b|turn on\b|work\b)')
_RESEATED_LIGHT_CONNECTOR = (
    r"^\s*(?:(?:i|we)(?:\s+(?:have|already)|['’]ve)?\s+)?"
    r'(?:changed|swapped|replaced)\s+(?:the|its|a)\s+(?:wire )?connector\b')
_MOVED_LIGHT_POSITION = (
    r"^\s*(?:(?:i|we)(?:\s+(?:have|already)|['’]ve)?\s+)?"
    r'(?:changed|swapped|moved)\s+(?:(?:its|the) )?(?:position|location)\s+(?:on|along)\s+the (?:wire|line|cable)\b')
_MANUAL_OFF_ATTEMPT = (
    r'\b(?:i|we)\s+(?:have\s+)?(?:already\s+)?(?:attempted|tried)\b[^.!?\n]{0,90}'
    r'\bturn(?:ing)? off\b[^.!?\n]{0,55}\bmanual off\b[^.!?\n]{0,75}\btransformer\b')
_LIGHTS_REMAIN_ON = r'\blights?\s+(?:continue(?:s)? to stay|still stay(?:s)?) on\b'
_DUAL_ZONE_MODEL = re.compile(r'\bLVT\s*[-‐‑‒–—−]\s*MH2Z\s*[-‐‑‒–—−]\s*(200|300)\s*W\b', re.I)
_AC_OUTPUT_TEST = r"\b(?:i|we)\s+(?:already\s+)?(?:tested|measured)\b[^.!?\n]{0,30}\b(?:12|14)\s*V\s*AC\b"
_AC_TEST_PASSED = re.compile(
    _AC_OUTPUT_TEST + r'\s*[.,]\s*(?:and\s+)?(?:it|the transformer)\s+worked\s+properly\b', re.I)
_PENDING_CONNECTOR_TEST = re.compile(
    r'\b(?:i|we)\s+(?:still |now |also )?(?:have to|need to|will)\s+(?:test|check)\b'
    r'[^.!?\n]{0,50}\b(?:piercing|quick(?:-connect)?) connector\b', re.I)
_INDIVIDUAL_LIGHT_COLOR = re.compile(
    r'\b(?:one|a single) light\b[^.!?\n]{0,65}\b(?:daylight|cool white|soft white|warm white)\b', re.I)
_SECOND_PACK_OF_LIGHTS = r'\b(?:purchased|bought)\s+(?:a|the)\s+second (?:box|set|pack)\s+of\b[^.!?\n]{0,35}\blights?\b'
_EQUALLY_CHARGED_LIGHTS = r'\b(?:all|both)\s+(?:the\s+)?lights\s+(?:were|have been)\s+(?:equally|fully)\s+charged\b'
_ONE_DARK_LIGHT = r'\b(?:one|a single) light\b\s+(?:did not|does not|would not)\s+(?:illuminate|light up|turn on)\b'
_CHRS_12_06_MANUAL = '5425c4dfb92cdac31f41f5ea6fd2cbdd06cd411437dfd14864b457b2b21060da'


def _mounting_reply(state, body):
    models = {f'LVT-MH2Z-{power}W' for power in _DUAL_ZONE_MODEL.findall(body)}
    if (len(models) != 1 or not re.search(r'\bmount(?:ed|ing)?\b', body, re.I)
            or not re.search(r'\b(?:height|inches|feet|upright|sideways|on its side)\b', body, re.I)
            or not any(marker in body for marker in ('?', '？'))):
        return None
    sku, = models
    catalog = state.get('service_product_context') or {}
    order = state.get('service_order_context') or {}
    selected = order.get('selected_item') or {}
    if (catalog.get('status') in ('ambiguous', 'conflict')
            or catalog.get('status') == 'found' and catalog.get('sku') != sku
            or order.get('status') == 'found' and selected.get('sku') and selected['sku'] != sku):
        return None
    evidence = _manual_quote(sku, 6, r'Keep the hanging plate within 12 in to 48 in'
        r'\s*\(0\.3 m to 1\.2 m\) from the ground\.', cover_model=sku)
    if not evidence:
        return None
    return _reply(state, 'knowledge_reply', 'verified_transformer_mounting_guidance',
        'The manual for your model specifies mounting the hanging plate 12 to 48 inches above ground. '
        'That guidance does not confirm a higher or sideways installation, or how either would affect warranty coverage. '
        'We’ll need to verify your proposed setup before advising you to install it that way.', evidence=[evidence])


def _failed_manual_off_reply(state, item):
    from app.db import get_db
    from .fault_slot_warranty import dated_order_warranty

    warranty = dated_order_warranty(state, item, get_db())
    if not warranty or warranty['status'] != 'out_of_warranty':
        return None
    reason = 'reported_manual_off_kit_warranty_expired'
    result = _reply(state, 'verifying_return_policy', reason,
        'Thank you for confirming that the lights stay on after you use manual OFF. '
        f'I checked your original purchase, and the kit’s {warranty["warranty_months"]}-month standard warranty has expired. '
        'We can check whether a compatible replacement transformer is available to purchase.')
    result.update(product_warranty=warranty, warranty_status=warranty['status'])
    return result


def _single_light_replacement_reply(state, body, item, service):
    from app.db import get_db
    from .after_sales_followup import documented_single_light_replacement

    reason = 'reported_isolation_replacement_review'
    text = 'We’ll review replacement options using the order we have on file.'
    followup = {'requires_human_review': True}
    if state.get('message_id') and state.get('conversation_id') and (
            commitment := documented_single_light_replacement(state, body, item['order_id'], get_db())):
        source_id, fields = commitment
        reason = ('reported_isolation_replacement_shipping_needed' if fields
                  else 'reported_isolation_replacement_shipping_received')
        if len(fields) > 1:
            details = ', '.join(fields[:-1]) + ' and ' + fields[-1]
        else:
            details = next(iter(fields), '')
        text = (f'Could you confirm your {details} so we can arrange the replacement for that one light?'
                if fields else 'Thank you for sharing your shipping details. We’ll use them to arrange the replacement for that one light.')
        followup.update(source_message_id=source_id, affected_quantity=1, customer_reply_required=bool(fields))
    prior = _reply(state, 'verifying_return_policy', reason,
        'Thank you for changing both the connector and the position on the wire. '
        'I understand that the same light is still not turning on. ' + text,
        classification={**service, 'issue_kind': 'fault'})
    return {**prior, 'service_followup': {**prior['service_followup'], **followup, 'kind': reason}}


def _connector_feedback_reply(state, body):
    from .service_flow import _symptom_quote

    if (_symptom_quote(body, [_AC_OUTPUT_TEST]) and _AC_TEST_PASSED.search(body)
            and _symptom_quote(body, [_PENDING_CONNECTOR_TEST.pattern])
            and not re.search(r'\b(?:transformer|unit)\b[^.!?\n]{0,45}\b(?:still fails|failed again|still has no output)\b',
                              body, re.I)):
        return _reply(state, 'troubleshooting', 'reported_transformer_output_connector_followup',
            'Thank you for confirming that the transformer worked when you tested it in AC mode. '
            'The wire connection is the next thing to check, as you suggested. '
            'If you have a chance to check the connector, please let us know whether it makes contact and whether the light then works.')
    return None


def draft_current_diagnostic_feedback(state):
    """Acknowledge evidenced current results before order-dependent actions.

    Reuse bounded observation replies without inventing a lookup, verifying
    a reported test, or issuing a new technical instruction.
    """
    from app.config import get_settings

    settings = get_settings()
    service = state.get('service_classification') or {}
    if (not settings.service_fault_slot_pilot_enabled or settings.service_business_rules_enabled
            or state.get('business_policy_enabled')
            or state.get('service_flow_mode') not in ('shadow', 'enforce')
            or state.get('intent') not in ('A', 'C', 'F') or service.get('status') != 'ok'
            or not state.get('message_id') or state.get('error') or state.get('deferred')
            or service.get('customer_feedback') in ('refused', 'unable')
            or state.get('service_stage') == 'manual_review'
            or state.get('return_plan') or state.get('refund_plan') or state.get('handoff_id')
            or (state.get('troubleshooting_progress') or {}).get('current')
            or state.get('service_followup') or state.get('service_followup_context')
            or (state.get('business_decision') or {}).get('current_action') in (
                'HANDOFF_HUMAN', 'APPROVE_REFUND', 'APPROVE_REPLACEMENT')
            or needs_manual_review(state)):
        return None
    text = current_customer_text(state.get('body_text') or '')
    if current_transaction_request(text):
        return None
    from .service_flow import _symptom_quote

    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    orders = known_orders(state)
    if (service.get('issue_kind') in ('fault', 'non_fault_return') and service.get('request_purpose') == 'troubleshooting'
            and order.get('status') == 'found' and item.get('sku') and item.get('item_id')
            and item.get('order_id') and (not orders or item['order_id'] in orders)
            and _symptom_quote(text, [_STILL_DARK_SINGLE_LIGHT])
            and _symptom_quote(text, [_RESEATED_LIGHT_CONNECTOR])
            and _symptom_quote(text, [_MOVED_LIGHT_POSITION])):
        committed = _single_light_replacement_reply(state, text, item, service)
        if committed['service_review_reason'] in ('reported_isolation_replacement_shipping_needed',
                                                 'reported_isolation_replacement_shipping_received'):
            return {**committed, 'service_classification': {**committed['service_classification'],
                'current_diagnostic_feedback': {'kind': committed['service_review_reason'],
                    'source_message_id': state['message_id'], 'quote': text, 'state': 'reported'}}}
    if service.get('customer_feedback') == 'still_broken':
        return None
    # The model's transaction label must not suppress the explicit repair and
    # passed-system-test evidence required by the existing recognizer.
    candidate = {**state, 'intent': 'A', 'sub_intent': None,
                 'service_classification': {**service, 'request_purpose': 'troubleshooting'}}
    reply = draft_from_current_observation(candidate)
    if reply is None and service.get('issue_kind') == 'fault':
        reply = _connector_feedback_reply(candidate, text)
    if reply is None:
        return None
    classification = {**reply['service_classification'],
        'customer_feedback': 'working' if reply['service_stage'] == 'resolved' else 'none',
        'current_diagnostic_feedback': {'kind': reply['service_review_reason'],
            'source_message_id': state['message_id'], 'quote': text, 'state': 'reported'}}
    return {**reply, 'service_classification': classification}


def draft_after_fault_lookup(state):
    """Choose a bounded diagnostic action or remedy review from current, verified context."""
    from .service_flow import _symptom_quote

    service = state.get('service_classification') or {}
    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    result = state.get('knowledge_result') or {}
    lookup_status = result.get('status') or state.get('rag_status')
    if (lookup_status not in ('found', 'not_found') or state.get('intent') != 'A'
            or state.get('service_flow_mode') not in ('shadow', 'enforce')
            or service.get('status') != 'ok' or service.get('request_purpose') != 'troubleshooting'
            or service.get('issue_kind') not in ('fault', 'non_fault_return')
            or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or state.get('error') or state.get('deferred') or needs_manual_review(state)
            or (state.get('service_followup') or {}).get('requires_human_review')
            or (state.get('troubleshooting_progress') or {}).get('current')
            or (state.get('business_decision') or {}).get('current_action') in (
                'HANDOFF_HUMAN', 'REQUEST_ORDER', 'APPROVE_REFUND', 'APPROVE_REPLACEMENT')):
        return None
    body = current_customer_text(state.get('body_text') or '')
    if current_transaction_request(body) or re.search(r'\b(?:another|different|new) (?:order|item|product|issue)\b', body, re.I):
        return None
    if service.get('issue_kind') == 'fault' and (mounting := _mounting_reply(state, body)):
        return mounting
    if service.get('issue_kind') == 'fault' and (feedback := _connector_feedback_reply(state, body)):
        return feedback
    if (service.get('issue_kind') == 'fault' and re.search(r'\bsolar\b', body + ' ' + (state.get('subject') or ''), re.I)
            and all(_symptom_quote(body, [observation]) for observation in (
                _SECOND_PACK_OF_LIGHTS, _EQUALLY_CHARGED_LIGHTS, _ONE_DARK_LIGHT))):
        from .order_request_reply import draft_missing_fault_order

        reason = 'reported_second_pack_replacement_order_needed'
        if intake := draft_missing_fault_order(state, reason):
            return {**intake, 'reply_draft': (
                'Dear Customer,\n\nThank you for checking the lights after charging them. '
                'We understand that one light from the second set still won’t turn on. '
                'Could you share the order number for the second set so we can check replacement options for that one light?'
                '\n\nBest regards,\nLinda')}
    supplied_orders = known_orders(state)
    if (order.get('status') != 'found' or not item.get('sku') or not item.get('item_id')
            or not item.get('order_id')
            or (supplied_orders and item['order_id'] not in supplied_orders)):
        return None
    if (_symptom_quote(body, [_STILL_DARK_SINGLE_LIGHT]) and _symptom_quote(body, [_RESEATED_LIGHT_CONNECTOR])
            and _symptom_quote(body, [_MOVED_LIGHT_POSITION])):
        return _single_light_replacement_reply(state, body, item, service)

    if service.get('issue_kind') != 'fault':
        return None
    if (item['sku'].startswith(('KT-', 'KTW-')) and _symptom_quote(' '.join(body.split()), [_MANUAL_OFF_ATTEMPT])
            and _symptom_quote(body, [_LIGHTS_REMAIN_ON]) and (reply := _failed_manual_off_reply(state, item))):
        return reply
    from .diagnostic_followup import _claimed_media
    from .order_request_reply import _has_customer_media

    def missing_media():
        return not (state.get('attachments') or _claimed_media(body) or _has_customer_media(state))

    if (item['sku'] == 'CHRS-12-06' and _INDIVIDUAL_LIGHT_COLOR.search(body)
            and re.search(r'\bremote\b', body, re.I)):
        evidence = _manual_quote(item['sku'], 4, r'black remote for individual control of each light within 19in\.',
                                 expected_sha256=_CHRS_12_06_MANUAL)
        if evidence:
            media = ' If it is still different, please send a photo or short video showing that light beside the others.' if missing_media() else ''
            return _reply(state, 'troubleshooting', 'verified_individual_light_remote_check',
                'The black remote can control each light individually at close range. '
                'Please use it close to the affected light and try adjusting that light on its own.' + media, evidence=[evidence])

    if (item['sku'] != 'LVT-MH-60W' or not _symptom_quote(body, [_MODE_INDICATORS_UNLIT])
            or _MODE_CONTROL_TESTED.search(body)):
        return None
    evidence = _manual_quote(item['sku'], 6,
        r'By pressing the button of the transformer you can switch and circle its function', cover_model=item['sku'])
    if not evidence:
        return None
    media = (
        ' If the modes do not change or those indicators still do not light up, please send a short video showing the display and button response.')
    if not missing_media():
        media = ''
    return _reply(state, 'troubleshooting', 'verified_mode_indicator_check',
        'Could you tell us whether the setting cycles when you press the mode button, and which indicators light up?' + media,
        evidence=[evidence])


def draft_from_current_observation(state):
    """A tested customer repair can close this turn without a technical recommendation."""
    service = state.get('service_classification') or {}
    text = current_customer_text(state.get('body_text') or '').strip()
    clauses = re.split(r'[,.!?:;\n]+|\b(?:and|then|but)\b', text, flags=re.I)
    if (state.get('intent') != 'A' or state.get('error') or state.get('deferred')
            or service.get('status') != 'ok' or service.get('request_purpose') != 'troubleshooting'
            or service.get('customer_feedback') in ('still_broken', 'refused', 'unable')
            or (state.get('troubleshooting_progress') or {}).get('current') or state.get('service_followup_context')
            or state.get('service_followup') or needs_manual_review(state)
            or current_transaction_request(text) or '?' in text or _UNRESOLVED_FIXTURE.search(text)
            or not any(_CONFIRMED_WIRING_REPAIR.match(clause) for clause in clauses)
            or not _SYSTEM_TEST_PASSED.search(text)):
        return None
    return _reply(state, 'resolved', 'customer_confirmed_system_recovery',
                  'I’m glad to hear the lights are working again after your test. '
                  'Thank you for the update. Please let us know if you need any more help.')


def _missing_fault_observation(state, service):
    """Ask for the evidence the current description actually lacks after a failed lookup."""
    order = state.get('service_order_context') or {}
    catalog = state.get('service_product_context') or {}
    text = ' '.join(current_customer_text(state.get('body_text') or '').split())
    if (state.get('intent') != 'A' or service.get('issue_kind') != 'fault'
            or service.get('request_purpose') != 'troubleshooting' or current_transaction_request(text)
            or (state.get('rag_status') != 'not_found' and (state.get('knowledge_result') or {}).get('status') != 'not_found')
            or (state.get('service_followup_context') or {}).get('pending_next_step')):
        return None
    if (order.get('status') in ('error', 'not_provided', 'ambiguous', 'not_found')
            and _TIMER_DURATION.search(text) and re.search(r'\b(?:dusk|sunset)\b', text, re.I)
            and re.search(r'\b(?:whole|entire|all)\s+(?:the\s+)?night\b', text, re.I)
            and not (catalog.get('status') == 'found' and (catalog.get('sku') or '').upper().startswith('LVT-'))
            and not re.search(r'\bLVT[-\s][A-Z0-9-]+\b|\b(?:timer|transformer)\s+model\s*(?:is\s+|[:#]\s*)?\w*\d\w*', text, re.I)):
        return _reply(state, 'clarifying_product', 'timer_controller_identity_missing',
                      'Could you share the model number on the timer or transformer label so we can check the correct countdown settings?')
    if _PHOTOCELL_SWITCHES.search(text) and _PHOTOCELL_CLEANED.search(text):
        from .diagnostic_followup import _claimed_media
        from .order_request_reply import _has_customer_media

        statements = state.get('customer_statement_context') or {}
        if not (state.get('attachments') or statements.get('attachment_count') or _claimed_media(text)
                or _has_customer_media(state)):
            return _reply(state, 'troubleshooting', 'photocell_intermittent_media_missing',
                          'Thank you for checking the sensor. Could you share a short video showing the light switching on and off when it is dark?')
    return None


def draft(state, *, wireless_replacement=False):
    from agent.rag.symptom_normalization import normalize_symptoms

    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    service = state.get('service_classification') or {}
    product = item.get('sku') or ''
    current = (state.get('troubleshooting_progress') or {}).get('current')
    if (state.get('service_flow_mode') not in ('shadow', 'enforce') or state.get('error') or state.get('deferred')
            or service.get('status') != 'ok' or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or current or needs_manual_review(state)):
        return None
    if not wireless_replacement and (clarification := _missing_fault_observation(state, service)):
        return clarification
    if (order.get('status') != 'found' or not item.get('item_id') or not product
            or item.get('order_id') not in known_orders(state)):
        return None
    text = current_customer_text(state.get('body_text') or '')
    if wireless_replacement:
        if (service.get('request_purpose') != 'return_refund' or product != 'FCL-01B-02S'
                or not wireless_replacement_requested(text) or re.search(r'\b2[.]4\s*GHz\b', text, re.I)):
            return None
        source = _manual_quote(product, *_MANUAL_STEPS[product])
        if not source:
            return None
        classification = {**service, 'issue_kind': 'fault', 'record_id': 'product-issue-hv-035'}
        return _reply(state, 'troubleshooting', 'verified_wireless_manual_check',
            'I understand you’d like to replace the bulb that only connects by Bluetooth. '
            'Could you check that your phone is connected to a 2.4 GHz Wi-Fi network and tell us '
            'whether the other bulbs can connect to that same network?', evidence=[source], classification=classification)
    if service.get('request_purpose') != 'troubleshooting' or current_transaction_request(text):
        return None
    symptoms = normalize_symptoms(text)
    tags = symptoms['tags']
    if symptoms['resolved_observations']:
        return None
    if product == 'LVT-MH-100W' and 'lights_stay_on' in tags and re.search(
            r'\b(?:2|4|6|8|10)\s*(?:H|hours?|hrs?)\b[^.!?]{0,24}\b(?:after dark|after dusk|mode|setting)\b', text, re.I
    ) and not re.search(r'\b(?:indicator|led|display)\b', text, re.I):
        from agent.rag.retrieval_context import build_retrieval_context

        context = build_retrieval_context(text, state)
        if not context['conflicts'] and context['product'].get('sku') == product:
            source = _manual_quote(product, *_MANUAL_STEPS[product])
            if source:
                return _reply(state, 'troubleshooting', 'verified_countdown_manual_observation',
                    'When the lights stay on past the selected time, could you tell us which mode indicator is lit? '
                    'That will help us check whether the countdown is still active.', evidence=[source])
    if (product == 'LFAWB-03-12C'
            and re.search(r'\bstakes?\s+(?:keep\s+breaking|have\s+broken|broke|are\s+broken)\b', text, re.I)
            and not re.search(r'\b(?:\d+|one|two|three|four|five|several|all)\s+(?:of (?:the |my )?)?(?:ground )?stakes?\b', text, re.I)
            and re.search(r'\b(?:see|sent|attached|included)\b[^.!?]{0,30}\b(?:pictures?|photos?)\b', text, re.I)):
        return _reply(state, 'clarifying_issue', 'stake_damage_quantity_needed',
            'Thank you for sending the photos. How many ground stakes have broken? '
            'Could you also tell us whether any broken pieces are still lodged in the light fixtures?')
    if recovery := _reviewed_media_address(state, text, tags):
        return recovery
    component = _component_message(state, product, text, tags)
    if component:
        stage, reason, message = component
        return _reply(state, stage, reason, message,
                      classification={**service, 'issue_kind': 'fault'})
    if policy := _policy_clarification(state, text):
        reason, message, evidence = policy
        return _reply(state, 'verifying_return_policy', reason, message, evidence=evidence, policy=True,
                      classification={**service, 'issue_kind': 'fault'})
    if (product == 'LHBW-05-12C' and 'partial_light_failure' in tags
            and not re.search(r'\b(?:other lights|rest of the lights|every other light)\b', text, re.I)):
        source = _manual_quote(product, *_MANUAL_STEPS[product])
        if source:
            return _reply(state, 'troubleshooting', 'verified_path_light_manual_check',
                'Could you confirm whether any of the other lights on the same line have also stopped working?',
                evidence=[source])
    return None
