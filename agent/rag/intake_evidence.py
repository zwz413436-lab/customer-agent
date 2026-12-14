"""Approved customer templates for missing after-sales intake fields."""

import hashlib
import re


TRANSFORMER_VIDEO_ACTION = 'request_transformer_warranty_video'
TRANSFORMER_REPLACEMENT_STAGE = 'verifying_return_policy'
_TRANSFORMER_VIDEO_TEMPLATES = {
    ('LVT-MH-60W', TRANSFORMER_REPLACEMENT_STAGE): 'm2-000069',
}
_AUTO_FAULT = re.compile(
    r'\b(?:auto(?:matic)?(?: mode| light[- ]sens(?:ing|or)(?: function)?)?|photocell(?: sensor)?)\b'
    r'[^.!?\n]{0,100}\b(?:no longer|not working|does not work|doesn.t work|fail\w*|malfunction\w*|'
    r'intermittent\w*|inconsistent\w*|unreliable|erratic|turn(?:s|ing)? on and off)\b', re.I,
)
_ALWAYS_ON = re.compile(
    r'\b(?:always (?:stays? |remains? |is )?on|(?:stays?|remains?|is) (?:constantly |always )?on '
    r'(?:all (?:the time|day)|constantly|continuously)|(?:won.t|will not|doesn.t|does not|cannot) '
    r'(?:turn|switch|shut|go) off|stuck on)\b|常亮', re.I,
)
_TRANSFORMER_VIDEO_BLOCK = re.compile(
    r'^1\.[ \t]*We suggest that you cover the photocell sensor[^\r\n]*one low-voltage light[^\r\n]*\r?\n'
    r'2\.[^\r\n]*\bAUTO\b[^\r\n]*\r?\n'
    r'If the transformer malfunctions,[^\r\n]*\bvideo\b[^\r\n]*\r?\n'
    r'Please inform us of your test results, we are happy to send a replacement\.[ \t]*(\r?\n)'
    r'(?=Thanks for understanding\b)', re.I | re.M,
)
_TRANSFORMER_VIDEO_REQUEST = (
    'With only one low-voltage light connected to the transformer, '
    'could you send a short video showing what happens in AUTO mode?'
)


def verified_transformer_sku(item):
    product = item.get('product') or {}
    components = {part['sku'] for part in product.get('components') or []
                  if part.get('verified') is True and part.get('component_type') == 'transformer' and part.get('sku')}
    if len(components) == 1:
        return next(iter(components)).upper()
    sku = (item.get('sku') or '').upper()
    return sku if not components and sku.startswith('LVT-') and not product.get('is_bundle') else ''


def transformer_video_template(query, sku, stage):
    if _AUTO_FAULT.search(query) and not _ALWAYS_ON.search(query):
        return _TRANSFORMER_VIDEO_TEMPLATES.get((sku, stage))
    return None


def _transformer_video_evidence(query, state, item, lookup):
    from .fault_intake_fields import transformer_replacement_requested

    if not (item.get('order_id') and item.get('item_id') and transformer_replacement_requested(query)):
        return []
    template_id = transformer_video_template(query, verified_transformer_sku(item), state.get('service_stage'))
    if not template_id:
        return []
    row = lookup(template_id)
    if row.get('record_id') != template_id:
        return []
    source = row.get('source_reply') or row.get('original_text') or ''
    draft, replacements = _TRANSFORMER_VIDEO_BLOCK.subn(lambda match: _TRANSFORMER_VIDEO_REQUEST + match[1], source)
    if replacements != 1:
        return []
    return [{'source': 'customer_template', 'record_id': template_id, 'requested_fields': ['AUTO mode single-light video'],
             'text': source, 'source_reply': source, 'applicable_excerpt': draft,
             'preserve_source_text': True, 'execution_eligible': False}]


_TEMPLATES = {
    'request_fault_order': ('m2-000008', ('order number',)),
    'request_fault_order_and_media': ('m2-000098', ('order number',)),
    'request_fault_form_order': ('m2-000099', ('order number',)),
    'request_reviewed_order': ('m2-000099', ('order number',)),
    'request_order_before_evidence_review': ('m2-000008', ('order number',)),
    'request_order_before_policy_review': ('m2-000008', ('order number',)),
    'request_order': ('m2-000008', ('order number',)),
    'request_order_then_safety_review': ('m2-000008', ('order number',)),
    'request_order_and_address': ('m2-000110', ('order number', 'full name', 'shipping address', 'phone number')),
}


def _clarification_rows():
    """Read versioned clarification parents; no vector or model search is needed."""
    from pathlib import Path
    from app.config import get_settings
    from .customer_templates import IndexBackend

    settings = get_settings()
    path = (settings.service_template_manifest_path or settings.single_zone_template_manifest_path
            or Path(__file__).resolve().parents[2] / 'outputs/customer-template-index/current.json')
    backend = IndexBackend(path)
    try:
        ids = backend.clarification_ids()
        if len(ids) > 128:
            raise ValueError('clarification_candidate_pool_too_large')
        parents = backend.parents(ids)
        return [parents[key] for key in ids if key in parents]
    finally:
        if backend.client is not None:
            backend.client.close()


def _symptom_entries(state, diagnostics):
    from .customer_templates import _kind
    from agent.graph.reply_guard import _firm_remedy

    result = []
    candidates = diagnostics.setdefault('symptom_template_candidates', [])
    for row in _clarification_rows():
        source = row.get('source_reply') or row.get('original_text') or row.get('reply') or ''
        version = row.get('version') or row.get('content_version') or row.get('index_payload_sha256')
        eligible = (row.get('record_id') and version and row.get('enabled') is True
                    and row.get('review_status') in ('approved', 'user_approved')
                    and row.get('execution_eligible') is False and _kind(row) == 'general_qa'
                    and not row.get('sku_ids') and (row.get('response_policy') or {}).get('trigger') == 'fault_symptom_unclear'
                    and source and not _firm_remedy(source))
        candidates.append({'record_id': row.get('record_id'), 'version': version,
                           'status': 'applicable' if eligible else 'not_approved_applicable_symptom_clarification'})
        if eligible:
            result.append({'source': 'customer_template', 'record_id': row['record_id'], 'version': version,
                'text': source, 'source_reply': source, 'preserve_source_text': True,
                'requested_fields': ['issue description'], 'additional_requests': [], 'execution_eligible': False,
                'intake_action': 'request_symptoms', 'response_trigger': 'fault_symptom_unclear'})
    return result


def retrieve_intake_evidence(query, state, *, diagnostics=None):
    from agent.graph.business_policy import known_orders
    from agent.graph.light_out import complete_shipping
    from agent.graph.return_address_reply import _lookup

    if state.get('classified_query_sha256') != hashlib.sha256(query.encode()).hexdigest():
        return []
    classification = state.get('service_classification') or {}
    action = state.get('service_intake_action')
    purpose = classification.get('request_purpose')
    fault_order = action in ('request_fault_order', 'request_fault_order_and_media', 'request_fault_form_order')
    allowed = (purpose in ('troubleshooting', 'warranty') and classification.get('issue_kind') == 'fault'
               if fault_order else purpose == 'return_refund' or
               (purpose == 'warranty' and action == 'request_order_then_safety_review'))
    if classification.get('status') != 'ok' or not allowed:
        return []
    context = state.get('service_order_context') or {}
    if not action and state.get('service_stage') == 'awaiting_order':
        action = 'request_order'
    verified_item = (context.get('selected_item') or {}) if context.get('status') == 'found' else {}
    if action == 'request_symptoms':
        if (state.get('intent') != 'C' or state.get('service_stage') != 'clarifying_issue'
                or classification.get('issue_kind') != 'fault' or purpose != 'return_refund'
                or not all(verified_item.get(key) for key in ('order_id', 'sku', 'item_id'))):
            return []
        return _symptom_entries(state, diagnostics if diagnostics is not None else {})
    if action == TRANSFORMER_VIDEO_ACTION:
        return _transformer_video_evidence(query, state, verified_item, _lookup)
    if action in ('request_address', 'request_evidence'):
        if not (verified_item.get('order_id') and verified_item.get('sku')):
            return []
        if action == 'request_address' and complete_shipping(query):
            return []
        selection = ('m2-000103', ('recipient name', 'shipping address', 'phone number')) if action == 'request_address' else ('m2-000052', ())
    else:
        if context.get('status') not in (None, 'not_provided') or known_orders({**state, 'body_text': query}):
            return []
        selection = _TEMPLATES.get(action)
    if not selection:
        return []
    template_id, fields = selection
    if action == 'request_order_and_address' and complete_shipping(query):
        template_id, fields = _TEMPLATES['request_order']
    row = _lookup(template_id)
    source = row.get('source_reply') or row.get('original_text') or row.get('reply') or ''
    if not source or row.get('record_id') != template_id or not all(field in source.lower() for field in fields):
        return []
    requested_fields = list(fields)
    additional_requests = []
    if action == 'request_fault_order_and_media':
        if not re.search(r'\bphotos?\b[^.!?]{0,35}\b(?:short )?video\b', source, re.I):
            return []
        requested_fields.append('fault photo or video')
    if action in ('request_order_before_evidence_review', 'request_evidence'):
        from .fault_intake_fields import missing_light_evidence

        prompts = missing_light_evidence(query, state.get('intake_media_present') is True,
                                        order_verified=bool(verified_item.get('order_id')))
        requested_fields.extend(prompts)
        additional_requests.extend(prompts.values())
    if not requested_fields:
        return []
    return [{'source': 'customer_template', 'record_id': template_id, 'requested_fields': requested_fields,
             'text': source, 'source_reply': source, 'preserve_source_text': True,
             'additional_requests': additional_requests,
             'execution_eligible': False}]
