"""Project a narrowly understood sourced policy into one native intake action.

This is an intake proposal, never a financial or fulfillment authorization.
Unknown conditions stay unknown; a source threshold is not a case finding.
"""
import hashlib
import json
import re
import sqlite3


def _sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _sources(evidence):
    return [{key: row.get(key) for key in ('source_type', 'canonical_id', 'version', 'locator',
             'supported_quote', 'scope_status', 'authority', 'applicability', 'common_policy_group')}
            for row in evidence if row.get('source_type') in ('product_issue_reference', 'return_pdf_policy_rule')]


def _binding(state, evidence):
    from .case_progress_action import _fingerprint
    from .service_flow import current_customer_text
    item = (state.get('service_order_context') or {}).get('selected_item') or {}
    return _sha({'message': state.get('message_id'), 'conversation': state.get('conversation_id'),
        'current_text': current_customer_text(state.get('body_text') or ''),
        'progress': _fingerprint(state.get('case_progress') or {}),
        'item': {key: item.get(key) for key in ('item_id', 'order_id', 'sku', 'quantity', 'purchase_at')},
        'goal': state.get('sub_intent'), 'classification': state.get('service_classification'),
        'warranty': state.get('product_warranty'),
        'media': (state.get('fault_slot_pilot') or {}).get('media'),
        'quantity_scope': (((state.get('customer_statement_context') or {}).get('case_progress_handoff') or {}).get('quantity_scope')),
        'sources': _sources(evidence)})


def _condition(name, value, source):
    return {'name': name, 'status': 'unknown' if value is None else 'true' if value else 'false',
            'source': source}


def _reported_component(state):
    """Retain an explicit scoped customer noun without selecting a child SKU."""
    progress = state.get('case_progress') or {}
    fact = (progress.get('slots') or {}).get('issue') or {}
    allowed = {state.get('message_id'), *(progress.get('history_message_ids') or [])}
    if fact.get('verification') != 'customer_reported' or fact.get('source_message_id') not in allowed:
        from .return_pdf_policy import _case_kind
        if progress.get('current_message_id') != state.get('message_id') or _case_kind(state) != 'damage':
            return None
        fact = {'source_message_id': state.get('message_id'),
                'quote': progress.get('current_customer_message'), 'verification': 'customer_reported'}
    nouns = {re.sub(r'\s+', ' ', match[0].lower()).rstrip('s') for match in re.finditer(
        r'\b(?:path(?:way)? lights?|spotlights?|flood lights?|lights?|lamps?|bulbs?|connectors?|photocells?)\b',
        fact.get('quote') or '', re.I)}
    # A generic light noun accompanying one more specific light description is
    # the same reported component, rather than a commercial item selection.
    specific = nouns - {'light', 'lamp'}
    if len(specific) == 1 and nouns <= specific | {'light', 'lamp'}:
        noun = next(iter(specific))
    elif len(nouns) == 1:
        noun = next(iter(nouns))
    else:
        return None
    return {'description': noun, 'source_message_id': fact['source_message_id'],
            'quote': fact.get('quote'), 'verification': 'customer_reported'}


def _optional_fault_context(state, relation):
    """Existing fault evidence collection is helpful, not a remedy prerequisite."""
    from agent.rag.fault_intake_fields import missing_light_evidence
    progress = state.get('case_progress') or {}
    sources = {state.get('message_id'), *(progress.get('history_message_ids') or [])}
    media = (state.get('fault_slot_pilot') or {}).get('media') or {}
    proof = [{**event, 'purpose': 'unknown', 'fault_verification': 'not_established'} for event in progress.get('events') or []
             if event.get('kind') == 'current_attachment_present' and event.get('source_message_id') in sources
             and event.get('verification') == 'present_unreviewed' and event.get('value')]
    if media.get('source_message_id') in sources and media.get('state') in ('received', 'reviewed', 'claimed', 'unable'):
        proof.append({'source_message_id': media['source_message_id'],
                      'status': media['state'], 'purpose': 'unknown', 'fault_verification': 'not_established',
                      'verification': 'present_unreviewed' if media['state'] == 'received' else media['state']})
    # The object and symptom are already sourced in this selected branch. Use
    # the native intake helper only for optional media, never to ask their count
    # or the described abnormality again.
    query = 'light ' + (relation.get('quote') or '')
    missing = missing_light_evidence(query, bool(proof), order_verified=True)
    return {'fields': ['fault_photo_or_video'] if 'fault photo or video' in missing else [],
            'source': 'native_fault_intake_fields', 'required_for_replacement': False,
            'issue_source_message_id': relation.get('source_message_id'), 'media_sources': proof}


def project(state, item, evidence, scope):
    """Return only an understood action; other native policies retain their owner."""
    from .return_intake import _missing_part_object
    from .case_progress_action import _fingerprint
    rows = _sources(evidence)
    if not rows or any(row.get('scope_status') != 'verified' or not row.get('version') for row in rows):
        return None
    if len(rows) > 1 and (len({row.get('common_policy_group') for row in rows}) != 1
                         or not rows[0].get('common_policy_group')
                         or len({re.sub(r'\s+', '', row.get('supported_quote') or '') for row in rows}) != 1):
        return None
    source = rows[0]
    quote = source.get('supported_quote') or ''
    compact = re.sub(r'[\s，,。；;]', '', quote).replace('（', '(').replace('）', ')')
    warranty = state.get('product_warranty') or {}
    status = warranty.get('status', 'unknown')
    base = {'schema_version': 1, 'source_message_id': state.get('message_id'),
        'conversation_id': state.get('conversation_id'), 'progress_sha256': _fingerprint(state.get('case_progress') or {}),
        'binding_sha256': _binding(state, evidence), 'policy_refs': rows,
        'execution_authorized': False, 'financial_execution_authorized': False,
        'conditions': [_condition('in_warranty', None if status == 'unknown' else status == 'in_warranty', warranty)]}
    role = _missing_part_object(state)
    applicability = source.get('applicability') or {}
    # The recognized parenthetical is a warranty-duration note. It cannot change
    # the omission target into a whole kit. Unparsed restrictions do not qualify.
    simple_part_rule = re.fullmatch(r'保修期内正常补发(?:\(套装2年保修\))?保修期外支付运费\(支架\)', compact)
    if (role == 'mounting_hardware' and applicability.get('sku') == item.get('sku')
            and role in applicability.get('part_roles', []) and simple_part_rule
            and source.get('authority') == 'approved_product_handling_policy'):
        base.update(target={'role': role, 'unit': 'part', 'sku': item['sku'], 'order_item_id': str(item['item_id'])},
                    branch={'status': 'selected' if status == 'in_warranty' else 'unselected',
                            'id': 'in_warranty_missing_part' if status == 'in_warranty' else None})
        if status == 'in_warranty':
            slots = (state.get('case_progress') or {}).get('slots') or {}
            sources = {state.get('message_id'), *((state.get('case_progress') or {}).get('history_message_ids') or [])}
            missing = [key for key in ('recipient', 'shipping_address', 'delivery_phone')
                       if not (slots.get(key, {}).get('value') and slots[key].get('source_message_id') in sources
                               and slots[key].get('verification') == 'customer_reported')]
            base.update(action='collect_missing_part_shipping', required_fields=missing)
        else:
            base.update(action='clarify_missing_part_conditions', required_fields=[
                'warranty_basis' if status == 'unknown' else 'shipping_fee_for_missing_bracket'])
        return base
    # A complete recognized expired-warranty rule has TWO concurrent bounds.
    # Both counts must be sourced customer reports about this same light scope.
    tail = compact.split('超过保修期', 1)[-1] if '超过保修期' in compact else ''
    small = re.fullmatch(r'数量相对较少\(一般不超过(\d+)个特殊情况除外\)正常补发/数量较多'
                         r'\(超过\1个或超过订单数量的(\d+)%\)提供(\d+(?:\.\d+)?)折折扣', tail)
    # Recognize the complete existing primary measure, including the high-count
    # evidence branch. Only the customer's selected replacement goal is projected;
    # a reported fraction never establishes diagnosis, a refund price or shipment.
    head, separator, _ = compact.partition('2.超过保修期')
    in_warranty = re.fullmatch(r'1\.保修期内损坏的数量不超过购买数量的(\d+)%正常补发或根据客户的需求退'
        r'\(退款的金额为损坏产品的数量x单价\)超过购买数量的\1%-搞清楚损坏的原因必须提供产品损坏的相关照片或者视频'
        r'然后再进行补发\(订单数量低于\d+可以进行退款\)', head)
    relation = scope.get('reported_quantity_relation') or {}
    if (source.get('authority') == 'approved_product_handling_policy' and small and in_warranty
            and (scope.get('reported_quantity_relation_status') == 'unresolved'
                 or relation and relation.get('object', {}).get('role') != 'light')):
        base.update(action='resolve_reported_policy_conditions', target={'role': 'reported_component',
            'unit': 'unresolved', 'sku': item['sku'], 'order_item_id': str(item['item_id'])},
            branch={'status': 'unselected', 'id': None},
            required_fields=['consistent_component_quantity_scope'])
        return base
    if (source.get('authority') == 'approved_product_handling_policy' and separator and small and in_warranty
            and status == 'in_warranty' and relation.get('object', {}).get('role') == 'light'):
        from .return_intake import current_case_choice, current_exchange_request
        choice = current_case_choice(state.get('body_text') or '')
        affected, total = relation['affected']['value'], relation['total']['value']
        within = affected * 100 <= total * int(in_warranty[1])
        exchange = current_exchange_request(state.get('body_text') or '')
        requested_matches = not exchange or exchange['quantity'] == affected
        requested = scope.get('requested_quantity_report') or {}
        if requested.get('source_message_id') == state.get('message_id') and type(requested.get('value')) is int:
            requested_matches = requested_matches and requested['value'] == affected
        base['conditions'].append(_condition('reported_fraction_within_limit', within,
                                             {'report': relation, 'policy': rows}))
        if exchange:
            base['conditions'].append(_condition('requested_exchange_matches_affected', requested_matches,
                {**exchange, 'source_message_id': state.get('message_id')}))
        base.update(target={'role': 'light', 'unit': 'fixture', 'quantity': affected,
            'reported_component': relation['object'], 'sku': item['sku'], 'order_item_id': str(item['item_id'])},
            branch={'status': 'unselected', 'id': None}, action='resolve_reported_policy_conditions',
            required_fields=['current_remedy_choice' if choice in ('refund', 'return', 'declined', 'on_hold')
                             or state.get('sub_intent') not in ('replace', 'resend_part') else 'high_count_fault_evidence'])
        if not requested_matches:
            base['required_fields'] = ['requested_replacement_quantity']
        if within and requested_matches and state.get('sub_intent') in ('replace', 'resend_part') and choice not in ('refund', 'return', 'declined', 'on_hold'):
            slots = (state.get('case_progress') or {}).get('slots') or {}
            allowed = {state.get('message_id'), *((state.get('case_progress') or {}).get('history_message_ids') or [])}
            base.update(action='collect_reported_replacement_shipping',
                branch={'status': 'selected', 'id': 'in_warranty_reported_small_quantity'},
                eligibility='conditional_on_customer_report', required_fields=[key for key in
                    ('recipient', 'shipping_address', 'delivery_phone') if not (slots.get(key, {}).get('value')
                    and slots[key].get('source_message_id') in allowed and slots[key].get('verification') == 'customer_reported')])
            context = _optional_fault_context(state, relation)
            base.update(optional_fields=context['fields'], optional_context=context)
        return base
    if (source.get('authority') == 'approved_product_handling_policy' and small
            and status == 'out_of_warranty' and state.get('sub_intent') in ('replace', 'resend_part')):
        def report(fact):
            return (fact.get('value') if isinstance(fact, dict)
                    and fact.get('source_message_id') == state.get('message_id')
                    and (fact.get('state') == 'reported' or fact.get('verification') == 'customer_reported')
                    and type(fact.get('value')) is int and fact['value'] > 0 else None)
        affected = report(scope.get('affected_quantity_report'))
        total = report(scope.get('reported_total_quantity'))
        within_count = affected <= int(small[1]) if affected else None
        within_ratio = affected * 100 <= total * int(small[2]) if affected and total and affected <= total else None
        base['conditions'].extend([
            _condition('reported_small_count', within_count, {'report': scope.get('affected_quantity_report'), 'policy': rows}),
            _condition('reported_fraction_within_limit', within_ratio, {'affected': scope.get('affected_quantity_report'),
                'total': scope.get('reported_total_quantity'), 'policy': rows})])
        base.update(target={'role': 'light', 'unit': 'fixture', 'quantity': affected,
                    'sku': item['sku'], 'order_item_id': str(item['item_id'])},
                    branch={'status': 'unselected', 'id': None},
                    action='resolve_out_of_warranty_policy', required_fields=['out_of_warranty_branch_conditions'])
        if within_count is True and within_ratio is True:
            slots = (state.get('case_progress') or {}).get('slots') or {}
            allowed = {state.get('message_id'), *((state.get('case_progress') or {}).get('history_message_ids') or [])}
            base.update(action='collect_reported_replacement_shipping',
                branch={'status': 'selected', 'id': 'out_of_warranty_small_quantity'},
                eligibility='conditional_on_customer_report',
                required_fields=[key for key in ('recipient', 'shipping_address', 'delivery_phone')
                    if not (slots.get(key, {}).get('value') and slots[key].get('source_message_id') in allowed
                            and slots[key].get('verification') == 'customer_reported')])
        elif within_count is None or within_ratio is None:
            base.update(action='clarify_component_quantity',
                        required_fields=['affected_component_type', 'total_same_component_quantity'])
        return base
    # Quantity-dependent policy cannot select a case branch while the affected
    # component denominator is unknown. Packaging metadata does not fill it.
    if (re.search(r'50\s*%|一半|半数|half', quote, re.I)
            and scope.get('affected_denominator') is None
            and not (scope.get('reported_total_quantity') or {}).get('value')
            and (state.get('service_classification') or {}).get('issue_kind') in ('fault', 'missing_part')):
        base.update(action='clarify_component_quantity', target={'role': 'affected_component', 'unit': 'component',
            'sku': item['sku'], 'order_item_id': str(item['item_id'])},
            branch={'status': 'unselected', 'id': None},
            required_fields=['affected_component_type', 'total_same_component_quantity'])
        if component := _reported_component(state):
            base['target']['reported_component'] = component
            base['required_fields'] = ['total_same_component_quantity']
        base['conditions'].append(_condition('affected_component_denominator_known', None,
                                             {'quantity_scope': scope}))
        if source.get('source_type') == 'return_pdf_policy_rule' and status == 'out_of_warranty':
            # The auxiliary warranty flow cannot silently become an expired-
            # warranty offer. Applicable primary exception policy is still a gap.
            base.update(action='resolve_out_of_warranty_policy',
                required_fields=['applicable_out_of_warranty_product_policy'])
        return base
    return None


def _live_sources(evidence, db, state):
    from .issue_taxonomy import _fields
    for source in _sources(evidence):
        try:
            if source['source_type'] == 'product_issue_reference':
                row = db.execute('''SELECT full_text,source_file FROM product_issue_reference WHERE record_id=? AND version=?
                    AND active=1 AND review_status='approved' AND scope_status='source_verified' ''',
                    (source['canonical_id'], source['version'])).fetchone()
                if not row or _fields(row[0]).get('处理措施（完整原文）') != source['supported_quote']:
                    return False
                fields = _fields(row[0])
                applicability = source.get('applicability') or {}
                if (applicability.get('issue_details') != fields.get('问题详情')
                        or applicability.get('issue_type') != fields.get('问题类型')
                        or (row[1] or '').replace('\\', '/').split('/')[-1] != (source.get('locator') or {}).get('file')
                        or not db.execute('SELECT 1 FROM product_issue_sku WHERE record_id=? AND version=? AND sku=?',
                            (source['canonical_id'], source['version'], applicability.get('sku'))).fetchone()):
                    return False
            else:
                row = db.execute('SELECT source_sha256,policy_text FROM return_pdf_policy_rule WHERE rule_id=?',
                                 (source['canonical_id'],)).fetchone()
                if not row or row[0] != source['version'] or row[1] != source['supported_quote']:
                    return False
        except sqlite3.Error:
            return False
    rows = _sources(evidence)
    if any(row.get('common_policy_group') for row in rows):
        from .return_intake import _common_fault_policy_evidence
        sku = (state.get('service_order_context') or {}).get('selected_item', {}).get('sku')
        return _sources(_common_fault_policy_evidence(state, sku, db)) == rows
    return True


def valid(state, *, db=None):
    decision = (state.get('service_followup') or {}).get('policy_decision')
    if not decision:
        return not (state.get('service_review_reason') == 'typed_policy_intake'
                    or (state.get('service_stage_proposal') or {}).get('reason') == 'typed_policy_intake'
                    or ((state.get('knowledge_result') or {}).get('diagnostics') or {}).get('route') == 'native_policy_decision')
    if not isinstance(decision, dict):
        return False
    from app.db import get_db
    evidence = (state.get('knowledge_result') or {}).get('evidence') or []
    sealed = {key: value for key, value in decision.items() if key != 'decision_sha256'}
    return bool(decision.get('decision_sha256') == _sha(sealed)
                and decision.get('binding_sha256') == _binding(state, evidence)
                and decision.get('reply_sha256') == _sha(state.get('reply_draft') or '')
                and decision.get('actions_sha256') == _sha(state.get('suggested_actions_zh') or [])
                and _live_sources(evidence, db if db is not None else get_db(), state))


def render(state, decision, evidence):
    """Use the selected action for both customer wording and internal actions."""
    from .human_review import internal_review
    if decision.get('binding_sha256') != _binding(state, evidence):
        return internal_review({**state, 'service_review_reason': 'policy_decision_context_changed'})
    action = decision['action']
    allowed = {'collect_missing_part_shipping', 'collect_reported_replacement_shipping',
        'clarify_missing_part_conditions', 'clarify_component_quantity',
        'resolve_reported_policy_conditions', 'resolve_out_of_warranty_policy'}
    if action not in allowed:
        return internal_review({**state, 'service_review_reason': 'policy_decision_action_unrecognized',
            'service_followup': {'kind': 'standard_return_intake', 'specific_gaps': ['policy_decision_action_unrecognized']},
            'suggested_actions_zh': ['政策动作未识别；保留来源并核实当前受理动作。']})
    scope = ((state.get('customer_statement_context') or {}).get('case_progress_handoff') or {}).get('quantity_scope') or {}
    item = (state.get('service_order_context') or {}).get('selected_item') or {}
    if project(state, item, evidence, scope) != decision:
        return internal_review({**state, 'service_review_reason': 'policy_decision_context_changed'})
    fields = decision['required_fields']
    if action in ('collect_missing_part_shipping', 'collect_reported_replacement_shipping'):
        in_warranty = decision['branch']['id'] == 'in_warranty_reported_small_quantity'
        part = 'bracket replacement' if action == 'collect_missing_part_shipping' else 'replacement shipment' if in_warranty else 'proposed replacement'
        text = ('Your order is within warranty, and the applicable policy supports sending the missing mounting bracket separately.'
                if action == 'collect_missing_part_shipping' else
                f'Your order is within warranty. Based on your report, we can arrange {decision["target"]["quantity"]} replacement lights under the applicable policy.'
                if in_warranty else
                f'Your order is outside its standard warranty. Based on your report, {decision["target"]["quantity"]} affected lights '
                'fall within the policy’s usual small-quantity replacement conditions outside warranty. '
                'We can continue a conditional replacement request for those reported faulty lights; this is not a shipment confirmation.')
        labels = {'recipient': 'recipient name', 'shipping_address': 'shipping address', 'delivery_phone': 'phone number'}
        text += (' Could you please provide your ' + ', '.join(labels[key] for key in fields) +
                 f' so we can arrange the {part}?' if fields else
                 f' Thank you for providing the shipping details; we can use them to arrange the {part}.')
        if 'fault_photo_or_video' in decision.get('optional_fields', []):
            text += ' If available, a photo or short video showing the affected lights would also help us understand the issue.'
        actions = (['按本案已核保内缺件政策补对应安装支架；仅补齐缺少的配送字段，履约前核对库存和已有寄送记录。']
                   if action == 'collect_missing_part_shipping' else
                   [f'按客户报告的受影响数量及同类总量，接续主政策{"保内" if decision["branch"]["id"] == "in_warranty_reported_small_quantity" else "保外"}少量补件条件受理；只补缺配送，保留条件限制，未执行发货。'])
        if in_warranty:
            actions = [f'按已核保内政策可安排 {decision["target"]["quantity"]} 盏补发，仅补缺配送；故障仍为客户报告，未执行发货。']
            if decision.get('optional_fields'):
                actions.append('可选请客户分享故障照片或短视频以帮助了解问题；不作为补发前置条件。')
            else:
                actions.append('保留已来源的异常描述及已提供材料，不重复索图或问已述经过，不声称已判读影像。')
        stage = 'awaiting_return_address' if fields else 'verifying_replacement_fulfillment'
    elif action == 'clarify_missing_part_conditions':
        text = ('The policy allows an out-of-warranty mounting bracket replacement with shipping paid by the customer. '
                'The shipping fee still needs to be confirmed before you decide whether to proceed.'
                if 'shipping_fee_for_missing_bracket' in fields else
                'Could you confirm the purchase date so we can apply the correct warranty conditions for the missing mounting bracket?')
        actions = ['保留缺支架及保外运费条件；未核实运费或保修依据前不选无条件补发，不编造金额。']
        stage = 'verifying_return_policy'
    elif action == 'clarify_component_quantity':
        component = (decision.get('target') or {}).get('reported_component')
        text = (f'To apply the policy to the reported {component["description"]} issue, could you confirm '
                'the total number of that same type of component in your set?' if component else
                'To apply the policy to the affected items, could you confirm which type of component is faulty '
                'and the total number of that same component in your set?')
        text += ' The ordered sales units do not establish the number of those components.'
        actions = (['保留已来源的故障部件描述，仅补同类总量；未选择比例对应的补发或退款分支。'] if component else
                   ['本案同类部件类型和总量尚未核实；先补这两项，未选择比例对应的补发或退款分支。'])
        stage = 'clarifying_issue'
    elif action == 'resolve_reported_policy_conditions':
        text = ''
        actions = ['保留客户已报告的数量关系和当前诉求；按尚未满足的分支条件继续受理，不默认补发、不生成无来源金额。']
        stage = 'manual_review'
    elif action == 'resolve_out_of_warranty_policy':
        text = ''
        actions = ['保留已核保外状态；核实尚未满足的主政策过保条件，不沿一般PDF保内比例分支生成换货或退款。']
        stage = 'manual_review'
    draft = f'Dear Customer,\n\n{text}\n\nBest regards,\nLinda\nSUNVIE Support Team' if text else ''
    sealed = {**decision, 'reply_sha256': _sha(draft), 'actions_sha256': _sha(actions)}
    sealed['decision_sha256'] = _sha(sealed)
    return {**state, 'reply_draft': draft, 'suggested_actions_zh': actions,
        'service_stage': stage, 'service_review_reason': 'typed_policy_intake',
        'service_stage_proposal': {'stage': stage, 'reason': 'typed_policy_intake'},
        'service_followup': {'kind': 'standard_return_intake', 'customer_reply_required': bool(draft),
            'requires_human_review': not bool(draft), 'proposal_only': True, 'execution_authorized': False,
            'policy_decision': sealed, 'requested_fields': fields},
        'return_plan': None, 'refund_plan': None,
        'knowledge_result': {'status': 'found', 'evidence': evidence,
            'diagnostics': {'route': 'native_policy_decision'}}, 'rag_status': 'found'}
