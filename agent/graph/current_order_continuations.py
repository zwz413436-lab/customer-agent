"""Draft review-only next steps from explicit current and preceding mail facts."""
import re

from .order_identifiers import extract_order_ids
from .service_flow import current_customer_text

_CANCEL = re.compile(r'^\s*please cancel (?:this order|order\s*#?\s*(SV\d{4,}))\b', re.I)
_REORDER = re.compile(r'\b(?:reordered|placed (?:a|another) new order)\b[^.!?]{0,100}\b(SV\d{4,})\b', re.I)
_SENSOR_PROGRESS = re.compile(r'^\s*(?:was|has) (?:this|the) (?:photocell )?sensor (?:been )?(?:shipped|sent)\b', re.I)
_AC_DIMMER = re.compile(r'\b(?:in[ -]?line|inline)\b[^.!?]{0,42}\b(?:dimmable|dimming)\b[^.!?]{0,25}\bAC adapter\b', re.I)
_REPLACED_AND_FAILED = re.compile(r'\b(?:I|we) (?:have )?replaced (\d{1,3}) already\b[^.!?]*[.!?]\s*'
                                  r'(?:I|we) have another (\d{1,3}) (?:that |which )?'
                                  r'(?:have )?(?:gone|went) out\b', re.I)
_FAILED_COUNT = re.compile(r'\b(?:it was|there (?:are|were)) ([1-9]\d{0,2}) lights? (?:that )?'
                           r'(?:are no longer working|have stopped working|are not working)\b', re.I)
_ADDRESS = re.compile(r'\b\d{1,6}\s+[a-z0-9 .\x27-]{2,65}\b(?:st|street|ave|avenue|rd|road|dr|drive|ln|lane|way)\.?'
                      r'[\s,.a-z]{2,70}\s+\d{5}(?:-\d{4})?\b', re.I)
_WORKING_OTHERS = re.compile(
    r'\b(?:the\s+)?(?:other\s+)?([2-9]|[1-9]\d)\s+(?:(?:other\s+)?(?:lights?|lamps?|fixtures?)\s+|that\s+)?'
    r'(?:(?:still|are)\s+)?(?:works?|working(?:\s+fine)?)(?:\s+normally)?\b', re.I)
_ONE_STILL_FAILED = re.compile(
    r"\b(?:just|only)\s+(?:the\s+)?(?:one|1)\b[^.!?]{0,65}\b(?:had an issue|(?:has|had) a problem|"
    r"is faulty|stopped working|does not work|doesn['’]t work|won['’]t turn on)\b", re.I)
_ONE_REPLACEMENT = re.compile(
    r'\breplacement\b[^.!?]{0,30}\bfor\s+(?:the\s+)?(?:one|1|single)\s+'
    r'(?:(?:faulty|LED|landscape)\s+){0,3}(?:light|lamp|fixture|bulb)\b', re.I)


def _action(reason, stage, purpose, issue, message):
    return dict(reason=reason, stage=stage, purpose=purpose, issue=issue, message=message)


def _prior_text(row):
    return ' '.join(current_customer_text(row['body_text'] or '').split())


def _single_light_continuation(state, prior, working_count):
    from .light_out import complete_shipping, single_light_failure
    from agent.rag.fault_intake_fields import replacement_requested

    prior = [dict(row) for row in prior]
    cache = state.get('retrieval_order_context') or {}
    item = cache.get('selected_item') or {}
    business = state.get('service_order_context') or {}
    selected = business.get('selected_item') or {}
    if (cache.get('status') != 'found' or len(cache.get('items') or []) != 1
            or not all(item.get(field) for field in ('order_id', 'sku', 'item_id'))
            or not ((item.get('product') or {}).get('is_bundle') or item['sku'].upper().startswith(('KT', 'KIT')))
            or business.get('status') not in (None, 'not_provided', 'found')
            or (business.get('status') == 'found'
                and any(selected.get(k) != item[k] for k in ('order_id', 'item_id')))):
        return None

    previous_outbound = next((i for i, row in enumerate(prior) if row['direction'] == '发'), None)
    if previous_outbound is None:
        return None
    sent = prior[previous_outbound]
    if (sent.get('send_status') not in ('sent', '已发送')
            or not re.search(r'\b(?:provide|share|send|confirm)\b[^.!?]{0,36}\border number\b',
                             _prior_text(sent), re.I)):
        return None
    replies = [row for row in prior[:previous_outbound] if row['direction'] == '收']
    supplied = [(row, extract_order_ids((row['order_ids'] or '') + '\n' + _prior_text(row))) for row in replies]
    related = [row for row, ids in supplied if ids]
    if {order for _, ids in supplied for order in ids} != {item['order_id']}:
        return None
    request = next((row for row in prior[previous_outbound + 1:] if row['direction'] == '收'), None)
    original_text = _prior_text(request) if request else ''
    if not (replacement_requested(original_text)
            and (single_light_failure(original_text) or _ONE_REPLACEMENT.search(original_text))):
        return None

    latest = current_customer_text(state.get('body_text') or '')
    shipping_present = any(complete_shipping(value) for value in [
        latest, *(current_customer_text(row['body_text'] or '') for row in [*replies, request])])
    shipping = ' We have the shipping information you already provided.' if shipping_present else ''
    action = _action('single_light_replacement_continuation', 'verifying_replacement_fulfillment',
                     'return_refund', 'fault',
                     f'Thank you for confirming that {working_count} lights are working and that one light had an issue.'
                     f'{shipping} We’ll review your request for one replacement light using the order details you provided.')
    return {**action, 'verified_order_item': item, 'affected_quantity': 1, 'shipping_details_present': shipping_present,
            'request_message_id': request.get('message_id'), 'order_evidence_message_id': related[0].get('message_id')}


def match(state, prior=None):
    text = ' '.join(current_customer_text(state.get('body_text') or '').split())
    context = state.get('service_order_context') or {}
    cancel, reorder = _CANCEL.match(text), _REORDER.search(text)
    if cancel and reorder and not re.search(r'\b(?:refund|exchange|return)\b', text, re.I):
        originals = [cancel[1].upper()] if cancel[1] else extract_order_ids(state.get('subject') or '')
        new = reorder[1].upper()
        if len(originals) == 1 and originals[0] != new:
            original, = originals
            return _action('order_cancellation_review', 'order_status', 'order_shipping', 'other',
                           f'Thank you for clarifying that you want to cancel order {original} and keep order {new}. '
                           f'We’ll check whether order {original} can still be canceled. The cancellation has not been confirmed.')

    repeated = _REPLACED_AND_FAILED.search(text)
    if (repeated and context.get('status') in ('found', 'ambiguous')
            and re.search(r'\b(?:(?:can|could) (?:I|we|you)|(?:any ?way|way) (?:I|we|you) (?:can|could)) '
                          r'replace all (?:of )?the lights\b', text, re.I)):
        from .diagnostic_followup import _claimed_media

        has_media = bool((state.get('customer_statement_context') or {}).get('attachment_count') or _claimed_media(text))
        media = '' if has_media else ' Could you share a photo or short video showing the lights that are currently out?'
        return _action('repeat_light_failures_review', 'evaluating_measures', 'return_refund', 'fault',
                       f'I’m sorry the lights have continued to fail. I’ve noted that you already replaced {repeated[1]} '
                       f'and that {repeated[2]} more are currently out.{media} We’ll review the order and the replacement options.')

    orders = extract_order_ids(text)
    order_only = len(orders) == 1 and bool(re.fullmatch(
        r'(?:hi(?: there)?[!,. ]+)?(?:this was from amazon\s*[:. ]+)?(?:amazon\s+)?order(?: number)?\s*[:# ]+'
        r'(?:\d{3}-\d{7}-\d{7}|SV\d{4,})[.! ]*(?:(?:thanks|thank you)[!. ]*(?:[A-Za-z]{1,20})?[!. ]*)?', text, re.I))
    failed = _FAILED_COUNT.search(text)
    count_and_address = bool(failed and context.get('status') == 'found' and context.get('selected_item')
                             and _ADDRESS.search(text))
    sensor_progress = _SENSOR_PROGRESS.match(text)
    partial_failure = _WORKING_OTHERS.search(text) if _ONE_STILL_FAILED.search(text) else None
    if partial_failure and (extract_order_ids(text) or re.search(
            r"\b(?:refund|cancel|different order|another order|all (?:the )?lights|works? again|issue (?:is )?resolved|"
            r"do not think|don['’]t think)\b",
            text, re.I)):
        partial_failure = None
    if not (sensor_progress or order_only or count_and_address or partial_failure):
        return None
    if prior is None:
        from .light_out import _prior_rows

        prior = _prior_rows(state)
    if partial_failure and (continuation := _single_light_continuation(state, prior, partial_failure[1])):
        return continuation
    outgoing = [row for row in prior if row['direction'] == '发']
    if sensor_progress and any(
        row['send_status'] in ('已发送', 'sent') and re.search(
            r"\b(?:we will|we['’]ll)\s+(?:send|ship|arrange)\b[^.!?]{0,100}\breplacement\b[^.!?]{0,35}\bsensor\b",
            _prior_text(row), re.I)
        for row in outgoing
    ):
        return _action('replacement_sensor_progress', 'order_status', 'order_shipping', 'other', '')
    if count_and_address and outgoing and re.search(r'\bhow many lights\b', _prior_text(outgoing[0]), re.I):
        return _action('replacement_count_and_address_received', 'verifying_replacement_fulfillment',
                       'return_refund', 'fault',
                       f'Thank you for confirming that {failed[1]} lights have stopped working and for sending your '
                       'shipping information. We’ll review the order and the details you’ve already provided.')
    if not order_only or not outgoing or not re.search(r'\bprovide your order number\b', _prior_text(outgoing[0]), re.I):
        return None
    earlier = next((row for row in prior if row['direction'] == '收'), None)
    transformers = {item['sku'] for item in context.get('items', []) if item.get('order_id') == orders[0]
                    and (item.get('sku') or '').startswith('LVT-')}
    if (context.get('status') in ('found', 'ambiguous') and len(transformers) == 1
            and earlier and _AC_DIMMER.search(_prior_text(earlier))):
        return _action('ordered_transformer_dimmer_review', 'clarifying_product', 'product_question', 'other',
                       'Thank you for sending your Amazon order number. We’ll check whether an inline AC dimming '
                       'adapter is supported by the transformer on that order. Please hold off on connecting '
                       'the adapter until compatibility is confirmed.')
    return None


def render(state, action):
    if action['reason'] == 'replacement_sensor_progress':
        from .after_sales_followup import render as render_progress

        return render_progress(state, 'replacement_progress')
    reason, stage = action['reason'], action['stage']
    result = {**state, 'intent': 'A', 'service_stage': stage, 'service_review_reason': reason,
            'service_classification': {'status': 'ok', 'request_purpose': action['purpose'],
                                       'issue_kind': action['issue'], 'missing_slots': []},
            'service_stage_proposal': {'stage': stage, 'reason': reason},
            'service_followup': {'kind': reason, 'requires_human_review': True, 'customer_reply_required': True},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f"Dear Customer,\n\n{action['message']}\n\nBest regards,\nSUNVIE Support Team"}
    if item := action.get('verified_order_item'):
        result['service_order_context'] = {'status': 'found', 'items': [item], 'selected_item': item,
                                           'authorization_scope': 'followup_review_only'}
        result['service_followup'].update({k: action[k] for k in (
            'affected_quantity', 'shipping_details_present', 'request_message_id', 'order_evidence_message_id')})
    return result
