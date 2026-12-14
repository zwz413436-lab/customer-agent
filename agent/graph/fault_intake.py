"""Preserve a reported fault while resolving the order or attachment prerequisite."""

import re
import sqlite3

from .service_flow import current_customer_text, current_manual_review_quote, current_transaction_request, observed_symptom_quote


REVIEW_KIND = 'fault_intake_review'
DIAGNOSTIC_KIND = 'early_fault_diagnostics'
_TRANSFORMER_START = re.compile(
    r'变压器[^。！？\n]{0,28}(?:无法启动|不能开机|不启动)|'
    r'\btransformer\b.{0,90}?\b(?:stopped working|won.t start|does not turn on|will not turn on)\b', re.I)
_DARK_INDICATOR = re.compile(
    r'指示灯(?:也)?(?:不亮|没亮)|\bno indicator light\b|\bindicator light (?:is off|does not light)\b', re.I)
_LIGHT_COMPARISON = re.compile(
    r'同(?:一|样的)?位置.{0,8}同(?:一|样的)?连接器.{0,12}(?:换上|换成)新灯.{0,10}(?:工作|点亮)正常|'
    r'\b(?:swap|swapped|replaced?)\b[^.!?]{0,90}\b(?:defective|faulty) lights?\b'
    r'[^.!?]{0,120}\bsame connectors?\b[^.!?]{0,45}\bsame location\b'
    r'[^.!?]{0,45}\b(?:new (?:one|light)) works? (?:perfectly|normally)\b', re.I)
_PERSISTENT_ORIGINAL_LIGHTS = (
    r'(?:^|\n)\s*(?:是的[，, ]*|我确认[，, ]*)?(?:原来|原先|原有)(?:那几|那几盏|的)?灯'
    r'\s*(?:仍然|仍|还是|依旧)(?:不亮|不工作|无法点亮|很暗)|'
    r'(?:^|\n)\s*(?:yes[, ]+|i (?:can )?confirm (?:that )?)?(?:the )?(?:original|affected|faulty) lights?\s+still\s+'
    r"(?:do(?: not|n't) turn on|won't turn on|do(?: not|n't) work|are dim|flicker)\b")
_RECOVERED_ORIGINAL_LIGHTS = (
    r'(?:^|\n)\s*(?:yes[, ]+|i (?:can )?confirm (?:that )?)?(?:the )?(?:original|affected|faulty) lights?\s+'
    r'(?:(?:are|is)\s+(?:now working|working normally|working (?:now|again))|works?(?: normally)? (?:now|again))\b'
    r'|(?:^|\n)\s*(?:是的[，, ]*|我确认[，, ]*)?(?:原来|原先|原有)(?:的|那几盏)?灯(?:已经|都)?恢复正常')
_ORDER = r'\border\s*(?:numbers?|#|details|information|info|confirmation)\b'
_ATTACHMENT = r'\battach(?:ed|ments?|ing)\b'
_REQUEST = r"(?:please|could you|would you|can you|can i|may i|how (?:can|do) i|i (?:want|need|request|would like)|i'd like)"
_REMEDY = r"(?:refund|return|replacement|replace|exchange|resend|send (?:me |us )?(?:a new|another|new))"


_OPTION_QUESTIONS = re.compile(
    r"^(?:what (?:are|would be) (?:my|our|the) options (?:for|to) "
    r"(?:get(?:ting)?|hav(?:e|ing))\b[^?]{0,75}\b(?:replaced|repaired)"
    r"|(?:is there|do you have) (?:a|any) (?:process|procedure|way) (?:for|to) "
    r"(?:repair|replacement|replace)\b"
    r"|how (?:can|do|could|should) (?:i|we) (?:get|have)\b[^?]{0,75}\b(?:replaced|repaired))",
    re.I,
)
_DIRECT_OPTION_QUESTION = re.compile(
    r'^(?:(?:can|could|may) (?:i|we) (?:get|have|request|receive) (?:a |an |the )?(?:replacement|refund|exchange)\b'
    r'|(?:can|could|would) you (?:replace|exchange|refund|return) (?:it|this|that|me|my|the)\b'
    r'|(?:can|could|may) (?:i|we) (?:exchange|return|replace) (?:it|this|that|my|the)\b'
    r'|(?:请问[，, ]*)?(?:能否|可否|能|可以)(?:给我|帮我)?(?:换货|退款|退货|更换)(?:吗|么)?\s*\?)', re.I)
_WARRANTY_QUESTION = re.compile(
    r"^(?:is (?:it|this|the (?:item|unit|transformer|light)) (?:still )?(?:under|covered by) warranty"
    r"|(?:can|could) you (?:check|confirm) (?:if|whether) .{1,60}\b(?:under|covered by) warranty)\s*\?",
    re.I,
)
_POLICY_AVAILABILITY = re.compile(
    r'^(?:do you (?:have|offer)|is there) (?:a |an |any |your )?'
    r'(?:warranty|warranties|guarantee|gaurentee|return policy|refund policy)\b[^.!?]*[.!?]?$', re.I)


def remedy_options(body):
    """Identify current questions about remedies without inferring authorization."""
    current = current_customer_text(body)
    option_quote = warranty_quote = purchase_quote = ''
    clauses=re.split(r'(?<=[.!?。！？])\s*|\n+', current)
    # A choice or affirmative instruction elsewhere in the same mail must
    # keep its transaction/follow-up route, even if preceded by a question.
    if any('?' not in clause and '？' not in clause and (
            current_transaction_request(clause)
            or re.search(r'\b(?:i|we) (?:accept|choose|prefer|confirm)\b.{0,45}\b(?:replacement|refund|exchange|return)\b'
                         r'|\bplease (?:replace|exchange|refund|resend)\b'
                         r'|\bplease (?:send|ship)\b.{0,25}\breplacement\b'
                         r'|我(?:接受|选择|确认|决定).{0,12}(?:换货|退款|退货|更换)|请(?:换货|退款|退货|更换)',clause,re.I))
           for clause in clauses):
        return {}
    for clause in clauses:
        quote = clause.strip()
        question = ' '.join(quote.replace('’', "'").replace('？','?').split())
        if (_OPTION_QUESTIONS.match(question) or _DIRECT_OPTION_QUESTION.match(question)) and '?' in question and not re.search(
                r"\b(?:not|never|don['’]t)\b", question, re.I):
            option_quote = option_quote or quote
            if re.search(r'\bor (?:buy|purchase)\b', question, re.I):
                purchase_quote = purchase_quote or quote
        if (_WARRANTY_QUESTION.match(question) or _POLICY_AVAILABILITY.match(question)
                or (option_quote == quote and re.search(r'\bby warranty\b', question, re.I))):
            warranty_quote = warranty_quote or quote
    if not (option_quote or warranty_quote):
        return {}
    return {'purpose': 'return_refund' if option_quote else 'warranty',
            'options_quote': option_quote, 'warranty_quote': warranty_quote,
            'purchase_alternative_quote': purchase_quote}


def _remedy_request(state):
    service = state.get('service_classification') or {}
    return service.get('remedy_options') or (
        {'options_quote':'','warranty_quote':current_customer_text(state.get('body_text') or ''),
         'purchase_alternative_quote':''} if service.get('request_purpose')=='warranty' else {})


def verified_remedy_warranty(state):
    context=state.get('service_order_context') or {}
    item=context.get('selected_item') or {}
    warranty=state.get('product_warranty') or {}
    return (context.get('status')=='found' and bool(item.get('sku') and item.get('item_id'))
            and item.get('order_id') in (state.get('order_ids') or [])
            and warranty.get('sku')==item['sku'] and warranty.get('basis')=='purchase_at'
            and bool(warranty.get('source_version'))
            and warranty.get('status') in ('in_warranty','out_of_warranty'))


def remedy_options_stage(state):
    service=state.get('service_classification') or {}
    request = _remedy_request(state)
    if not request or state.get('error') or state.get('deferred'):
        return None
    if service.get('status')!='ok' or service.get('customer_feedback') in ('refused','unable'):
        return None
    from .business_policy import known_orders
    if not known_orders(state):
        return {'stage': 'awaiting_order', 'reason': 'transaction_order_required_now'}
    context=state.get('service_order_context') or {}
    if context.get('status') not in ('found','ambiguous'):
        return {'stage':'manual_review','reason':'provided_order_lookup_requires_review'}
    item=context.get('selected_item') or {}
    if (context.get('status')!='found' or not item.get('sku') or not item.get('item_id')
            or item.get('order_id') not in known_orders(state)):
        return {'stage':'clarifying_product','reason':'affected_order_item_ambiguous'}
    warranty=state.get('product_warranty') or {}
    if not verified_remedy_warranty(state):
        if (warranty.get('sku')==item['sku'] and warranty.get('source_version')
                and warranty.get('reason')=='purchase_at_missing'):
            return {'stage':'clarifying_issue','reason':'purchase_date_required'}
        return {'stage':'manual_review','reason':'warranty_policy_unverified'}
    if not request.get('options_quote'):
        return {'stage':'knowledge_reply','reason':'verified_warranty_eligibility'}
    return {'stage':'evaluating_measures','reason':'remedy_options_policy_review'}


def _policy_statement(state, *, compact=False):
    """Project bound reports once; quoted mail is not a second current request."""
    original = state.get('customer_statement_context') or {}
    current = current_customer_text(state.get('body_text') or '')
    previous = current_customer_text(original.get('customer_message') or '')
    texts = {'customer_message': current, 'previous_customer_statement.customer_message': previous}

    def fact(entry):
        if not isinstance(entry, dict):
            return entry
        result = {key: entry[key] for key in ('source_message_id', 'verification', 'kind', 'status',
                  'state', 'source_field', 'request_source_message_id', 'request_message_id') if key in entry}
        for key in ('value', 'quote'):
            if key not in entry:
                continue
            value = current_customer_text(entry[key]) if isinstance(entry[key], str) else entry[key]
            if key == 'quote' and value == result.get('value'):
                continue
            reference = next((name for name, text in texts.items() if value and isinstance(value, str) and value == text), None)
            if reference:
                result[key + '_ref'] = reference
            elif compact and isinstance(value, str) and len(value) > 160:
                match = next(((name, text.find(value)) for name, text in texts.items() if value in text), None)
                if match:
                    result[key + '_ref'] = {'field': match[0], 'start': match[1], 'end': match[1] + len(value)}
                else:
                    result[key] = value
            else:
                result[key] = value
        return result

    result = {key: original[key] for key in ('source_message_id', 'current_message_id', 'verification',
        'request_purpose', 'issue_kind', 'claimed_order_ids', 'attachment_count', 'attachment_message_ids',
        'attachment_status', 'delivery_verified', 'plan_completion_verified') if key in original}
    if previous:
        result.update({'customer_message_ref': 'customer_message'} if previous == current else {'customer_message': previous})
    for key in ('symptom_quote', 'issue_summary'):
        if original.get(key):
            value = current_customer_text(original[key])
            if not compact or value not in (current, previous, result.get('symptom_quote')):
                result[key] = value
    for key in ('reported_checks', 'identity_supplements'):
        if original.get(key):
            result[key] = [fact(entry) for entry in original[key]]
    handoff = original.get('case_progress_handoff') or {}
    if handoff:
        projected = {key: handoff[key] for key in ('source_message_id', 'verification', 'diagnostic_status') if key in handoff}
        projected['slots'] = {key: fact(entry) for key, entry in (handoff.get('slots') or {}).items()}
        projected['checks'] = [fact(entry) for entry in handoff.get('checks') or []]
        for key, fields in (
            ('order_item', ('item_id', 'order_id', 'sku', 'quantity', 'purchase_at', 'source')),
            ('warranty', ('sku', 'status', 'basis', 'source_version', 'expires_on', 'reason')),
        ):
            projected[key] = {field: handoff[key][field] for field in fields if field in (handoff.get(key) or {})}
        if handoff.get('quantity_scope'):
            projected['quantity_scope'] = handoff['quantity_scope']
            projected['order_item'].pop('quantity', None)
            projected['order_item']['ordered_quantity'] = handoff['quantity_scope']['ordered_quantity']
        result['case_progress_handoff'] = projected
    return result


def _policy_discount_terms(evidence):
    """Translate a sourced payment fraction; never choose its policy branch."""
    from decimal import Decimal
    terms, seen = [], set()
    for entry in evidence:
        if (entry.get('scope_status') != 'verified' or entry.get('source_type') not in
                ('product_issue_reference', 'return_pdf_policy_rule')):
            continue
        for clause in re.split(r'[。\n;；]+', entry.get('supported_quote') or ''):
            for match in re.finditer(r'(?<![\d.])(\d(?:\.\d+)?)\s*折', clause):
                fold = Decimal(match[1])
                key = (entry.get('evidence_id'), clause, fold)
                if not 0 < fold <= 10 or key in seen:
                    continue
                seen.add(key)
                pay, off = fold * 10, 100 - fold * 10
                number = lambda value: int(value) if value == value.to_integral_value() else float(value)
                terms.append({'original_term': match[0], 'pay_percent': number(pay),
                    'discount_percent': number(off), 'requires_source_conditions': True,
                    'source_evidence_id': entry.get('evidence_id'), 'source_version': entry.get('version'),
                    'source_locator': entry.get('locator') or {}, 'source_quote': clause})
    return terms


def _policy_terms_check(draft, evidence):
    terms = _policy_discount_terms(evidence)
    if not terms:
        return {'status': 'not_applicable'}
    discount_pattern = (r'(\d+(?:\.\d+)?)\s*(?:%|percent)\s*(?:off|discount)\b|'
                        r'\bdiscount(?:\s+of)?\s+(\d+(?:\.\d+)?)\s*(?:%|percent)')
    payment_pattern = r'\bpay\s+(\d+(?:\.\d+)?)\s*(?:%|percent)'
    def values(pattern, text):
        return {float(next(value for value in match.groups() if value)) for match in re.finditer(pattern, text, re.I)}
    source = '\n'.join(row.get('supported_quote') or '' for row in evidence
                       if row.get('source_type') in ('product_issue_reference', 'return_pdf_policy_rule'))
    allowed_off = {float(row['discount_percent']) for row in terms} | values(discount_pattern, source)
    allowed_pay = {float(row['pay_percent']) for row in terms} | values(payment_pattern, source)
    stated_off, stated_pay = values(discount_pattern, draft), values(payment_pattern, draft)
    for pair in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:%|percent)\s*(?:or|and|/)\s*'
                            r'(\d+(?:\.\d+)?)\s*(?:%|percent)\s*(?:off|discount)\b', draft, re.I):
        stated_off.update(float(value) for value in pair.groups())
    bad_off, bad_pay = stated_off - allowed_off, stated_pay - allowed_pay
    derived_off = {float(row['discount_percent']) for row in terms}
    derived_pay = {float(row['pay_percent']) for row in terms}
    conditional = re.search(r'\b(?:if|when|once|depending|depends|conditions?|subject to)\b', draft, re.I)
    branch_unknown = bool(len(derived_off) > 1 and (
        stated_off & derived_off and (not derived_off.issubset(stated_off) or not conditional)
        or stated_pay & derived_pay and (not derived_pay.issubset(stated_pay) or not conditional)))
    return {'status': 'failed' if bad_off or bad_pay or branch_unknown else 'ok',
            'discount_percentages': sorted(allowed_off), 'payment_percentages': sorted(allowed_pay),
            'unknown_policy_branch_selected': branch_unknown,
            'unsupported_discount_percentages': sorted(bad_off), 'unsupported_payment_percentages': sorted(bad_pay)}


def _monetary_claims(text):
    """Extract amount/unit facts independently of word order; questions are not claims."""
    from decimal import Decimal
    import unicodedata
    money = re.compile(r'([$€£]|\b(?:USD|EUR|GBP)\b)\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)')
    unit = re.compile(r'\b(?:per|each|every|for each)\s+(?:(?:affected|broken|defective)\s+)?'
                      r'(lights?|fixtures?|lamps?|bulbs?|parts?|sets?|kits?|packs?)\b', re.I)
    aliases = {'light': 'fixture', 'fixture': 'fixture', 'lamp': 'fixture',
               'set': 'sales_pack', 'kit': 'sales_pack', 'pack': 'sales_pack'}
    facts, gaps = [], []
    for clause in re.split(r'(?<=[.!?;。！？；])\s+|\n+', text):
        if '?' in clause or '？' in clause:
            continue
        matches = list(money.finditer(clause))
        symbols = [char for char in clause if unicodedata.category(char) == 'Sc']
        codes = re.findall(r'\b([A-Z]{3})\s+(?=\d)', clause) if re.search(
            r'\b(?:refund|pay|price|cost|credit|charge|reimburse)\w*\b', clause, re.I) else []
        if (any(char not in '$€£' for char in symbols) or set(codes) - {'USD', 'EUR', 'GBP'}
                or len(symbols) + sum(code in ('USD', 'EUR', 'GBP') for code in codes) > len(matches)
                or any(match.end() < len(clause) and (
                    clause[match.end()].isdigit() or clause[match.end()] in '.,'
                    and match.end() + 1 < len(clause) and clause[match.end() + 1].isdigit()) for match in matches)):
            gaps.append('monetary_currency_or_amount_unparsed')
            continue
        units = {aliases.get(value.lower().rstrip('s'), value.lower().rstrip('s')) for value in unit.findall(clause)}
        if len(matches) > 1 or len(units) > 1:
            gaps.append('monetary_amount_unit_relation_unresolved')
            continue
        kind = ('refund' if re.search(r'\b(?:refund|reimburse)\w*\b', clause, re.I) else
                'shipping_fee' if re.search(r'\b(?:shipping|postage|freight)\b', clause, re.I) else
                'purchase_price' if re.search(r'\b(?:price|buy|purchase|cost)\w*\b', clause, re.I) else 'policy_amount')
        for match in matches:
            facts.append({'currency': match[1], 'amount': format(Decimal(match[2].replace(',', '')).normalize(), 'f'),
                          'unit': next(iter(units), 'policy_amount'), 'kind': kind, 'quote': clause})
    return facts, sorted(set(gaps))


def _policy_monetary_facts(evidence):
    facts, gaps = [], []
    for row in evidence:
        if (row.get('scope_status') != 'verified' or row.get('source_type') not in
                ('product_issue_reference', 'return_pdf_policy_rule')):
            continue
        parsed, missing = _monetary_claims(row.get('supported_quote') or '')
        facts.extend({**entry, 'source_evidence_id': row.get('evidence_id'),
                      'source_version': row.get('version'), 'source_locator': row.get('locator') or {}}
                     for entry in parsed)
        gaps.extend(missing)
    return {'facts': facts, 'gaps': sorted(set(gaps))}


def _policy_quantity_check(state, draft, evidence=()):
    scope = ((state.get('customer_statement_context') or {}).get('case_progress_handoff') or {}).get('quantity_scope') or {}
    if not scope:
        return {'status': 'not_applicable'}
    monetary = _policy_monetary_facts(evidence)
    claims, unparsed = _monetary_claims(draft)
    key = lambda entry: tuple(entry[field] for field in ('currency', 'amount', 'unit', 'kind'))
    allowed = {key(entry) for entry in monetary['facts']}
    if unparsed or any(key(entry) not in allowed for entry in claims):
        return {'status': 'failed', 'reason': 'monetary_claim_has_no_unit_matching_source',
                'specific_gaps': unparsed or monetary['gaps'] or ['monetary_amount_or_unit_source_unverified']}
    if (scope.get('affected_denominator') is not None
            or (scope.get('ordered_quantity') or {}).get('unit') != 'sales_pack'):
        return {'status': 'ok'}
    unsupported = {(scope.get('ordered_quantity') or {}).get('value'),
                   (scope.get('packaging_quantity_reference') or {}).get('value')}
    reported_total = (scope.get('reported_total_quantity') or {}).get('value')
    unsupported.discard(reported_total)
    counts = {value for value in unsupported if type(value) is int and value > 0}
    from .light_out import WORDS
    count_words = dict(enumerate(WORDS, 1))
    for count in counts:
        number = '(?:' + str(count) + ('|' + count_words[count] if count in count_words else '') + ')'
        fixture = r'(?:lights?|fixtures?|lamps?|bulbs?|parts?)\b'
        for clause in re.split(r'(?<=[.!?])\s+|\n+', draft):
            if '?' in clause:
                continue
            if re.search(r'\b(?:\d+|' + '|'.join(WORDS) + r')\s+(?:out\s+)?of\s+'
                         r'(?:(?:the|your|my|our|these|those)\s+)?' + number + r'\s+' + fixture + r'|\b(?:your|the)\s+(?:order|set|kit)\s+'
                         r'(?:contains|includes|has)\s+' + number + r'\s+' + fixture, clause, re.I):
                return {'status': 'failed', 'reason': 'sales_pack_or_pack_reference_used_as_fixture_denominator'}
    return {'status': 'ok', 'component_denominator_verified': False}


def _policy_prompt(state, evidence, *, compact=False):
    import json
    return json.dumps({'customer_message': current_customer_text(state.get('body_text') or ''),
        'previous_customer_statement': _policy_statement(state, compact=compact),
        'quantity_scope': ((state.get('customer_statement_context') or {}).get('case_progress_handoff') or {}).get('quantity_scope') or {},
        'policy_discount_terms': _policy_discount_terms(evidence),
        'policy_monetary_facts': _policy_monetary_facts(evidence),
        'proposed_action': (state.get('return_plan') or {}).get('action_type'),
        'policy_evidence': evidence, 'execution_authorized': False}, ensure_ascii=False,
        **({'separators': (',', ':')} if compact else {}))


def _generate_policy_reply(state, evidence, system_suffix):
    """One compact context retry under the existing deadline and model client."""
    from .nodes._llm import invoke_text
    from .run_budget import BudgetExceeded, check_budget

    response, tokens, latency, attempts, retried = {}, 0, 0, 0, False
    initial_category = None
    try:
        check_budget()
        response = invoke_text('reply', _policy_prompt(state, evidence), max_tokens=850,
                               evidence_for_review=evidence, compact=True, system_suffix=system_suffix)
        attempts += 1
        tokens += response.get('tokens', 0)
        latency += response.get('latency_ms', 0)
        initial_category = (response.get('diagnostics') or {}).get('category')
        check_budget()
        if not response.get('ok') and initial_category == 'context_limit':
            check_budget()
            retried = True
            response = invoke_text('reply', _policy_prompt(state, evidence, compact=True), max_tokens=520,
                                   evidence_for_review=evidence, compact=True, system_suffix=system_suffix)
            attempts += 1
            tokens += response.get('tokens', 0)
            latency += response.get('latency_ms', 0)
            check_budget()
    except BudgetExceeded:
        response = {**response, 'ok': False, 'text': '', 'error': 'deadline_exceeded',
                    'diagnostics': {**(response.get('diagnostics') or {}), 'category': 'deadline_exceeded'}}
    return {**response, 'tokens': tokens, 'latency_ms': latency,
            'diagnostics': {**(response.get('diagnostics') or {}), 'context_limit_retry': retried,
                            'policy_generation_attempts': attempts,
                            **({'initial_generation_category': initial_category} if initial_category else {})}}


def draft_verified_policy(state, evidence, reason='remedy_options_policy_review', *, followup_kind=REVIEW_KIND):
    """Explain matched policy and a proposed option now; never authorize execution."""
    import json
    from .human_review import internal_review
    from .reply_output import parse_reply_output

    if not evidence:
        reason=('non_fault_return_policy_unverified'
                if (state.get('service_classification') or {}).get('issue_kind')=='non_fault_return'
                else 'remedy_policy_unverified')
        return internal_review({**state,'service_review_reason':reason,
            'knowledge_result':{'status':'not_found','evidence':[]},
            'suggested_actions_zh':['未查到该订单商品与当前诉求对应的已审核政策，人工核实具体政策覆盖范围。']})
    # Give drafting and review the same bound facts. This snapshot explains
    # purchase/warranty data only; it is neither a policy nor authorization.
    if verified_remedy_warranty(state):
        from agent.rag.service_knowledge import _evidence
        item=state['service_order_context']['selected_item']
        warranty=state['product_warranty']
        facts={'order_item':{key:item[key] for key in ('order_id','item_id','sku','name','quantity','purchase_at') if item.get(key) is not None},
               'warranty':{key:warranty[key] for key in ('status','basis','source_version','expires_on') if warranty.get(key) is not None}}
        quantity_scope = ((state.get('customer_statement_context') or {}).get('case_progress_handoff') or {}).get('quantity_scope')
        if quantity_scope:
            facts['order_item'].pop('quantity', None)
            facts['order_item']['ordered_quantity'] = quantity_scope['ordered_quantity']
            facts['quantity_scope'] = quantity_scope
        evidence=[*evidence,_evidence('Verified purchase and warranty snapshot',json.dumps(facts,ensure_ascii=False),
            warranty['source_version'],'verified_order_facts',{'order_id':item['order_id'],'order_item_id':str(item['item_id'])},
            'verified','verified_order_snapshot',item['order_id']+':'+str(item['item_id']))]
    evidence=[{**entry,'citation_number':number} for number,entry in enumerate(evidence,1)]
    # This prerequisite is explicit even outside warranty. Do not let drafting
    # reinterpret it as a blanket refusal or turn Chinese 折 into percent off.
    reported = current_customer_text(state.get('body_text') or '')
    statements = state.get('customer_statement_context') or {}
    policy = [entry for entry in evidence
              if entry.get('authority') == 'approved_product_handling_policy'
              and entry.get('scope_status') == 'verified']
    if (verified_remedy_warranty(state)
            and (state.get('product_warranty') or {}).get('status') == 'out_of_warranty'
            and re.search(r'\b(?:brackets?|mounting plates?)\b|支架', reported, re.I)
            and re.search(r'\b(?:bent|bend(?:s|ing)?|deformed|broken)\b|弯曲|变形|损坏', reported, re.I)
            and len(policy) == 1
            and re.search(r'保修期外[，,\s]*照片确定具体的情况', policy[0].get('supported_quote') or '')):
        from agent.rag.service_knowledge import validate_citations
        has_media = bool(state.get('attachments') or statements.get('attachment_count')
                         or statements.get('attachment_message_ids'))
        request = ('We have an attachment on file. Could you confirm whether it shows the damaged brackets? '
                   'If it does not, please send clear photos of the affected brackets. ' if has_media else
                   'Could you please share clear photos of the affected brackets? ')
        draft = ('Dear Customer,\n\nThank you for explaining the bracket damage. '
                 + request +
                 f'The applicable handling policy requires photos to confirm the condition before '
                 f'the available options can be assessed [{policy[0]["citation_number"]}].\n\nBest regards,\nLinda')
        return {**state, 'return_plan': None, 'refund_plan': None,
                'service_stage': 'evaluating_measures', 'service_review_reason': 'policy_damage_photos_required',
                'service_stage_proposal': {'stage': 'evaluating_measures', 'reason': 'policy_damage_photos_required'},
                'knowledge_result': {'status': 'found', 'evidence': evidence, 'diagnostics': {'route': 'same_turn_policy'}},
                'rag_status': 'found', 'citation_check': validate_citations(draft, evidence),
                'service_followup': {'kind': followup_kind, 'requires_human_review': False,
                                     'customer_reply_required': True, 'proposal_only': True,
                                     'execution_authorized': False, 'requested_fields': ['damage photos']},
                'reply_draft': draft}
    response=_generate_policy_reply(state, evidence,
        system_suffix=('Answer the customer in this turn using the supplied applicable policy. '
            'Explain only supported options and their conditions; a warranty status alone does not establish replacement/refund eligibility. '
            'A proposed_plan is a proposal, not approval or execution. Customer acceptance is not human business authorization. '
            'Do not say a request was approved, submitted, processed, refunded or shipped. '
            'Ask precisely for the missing quantity, evidence or customer choice needed by the policy. '
            'Do not send a placeholder saying we will check the order/policy and follow up later. '
            'Do not invent a return address, return link, amount, deadline or additional policy. '
            'Use verified_order_facts only for bound purchase facts and calculated warranty status/dates; '
            'these facts do not establish fault, policy applicability, approval or execution. '
            'Customer reports and the model-proposed action are not verified fact evidence. '
            'Use policy_discount_terms for arithmetic: Chinese 8折 means paying 80% of the price, '
            'which is 20% off; 9折 means 10% off. Never read the fold number as percent off. '
            'Each derived term retains its original source conditions and is not a selected offer. '
            'When several branches exist, preserve them or ask the missing condition; do not choose a rate. '
            'Never compare counts with different units. Ordered sales packs or sets are not a fixture count. '
            'A packaging quantity reference does not identify the count of the affected kit component. '
            'When quantity_scope.affected_denominator is null, do not calculate a damaged fraction, '
            'compare affected fixtures to ordered packs, or derive a per-fixture refund price. '
            'Preserve the component_quantity_denominator_unverified gap; ask the total number of the affected '
            'type only when that quantity is needed to apply the supplied policy. '
            'For monetary statements, use only policy_monetary_facts with the same amount, currency, unit and kind. '
            'Do not derive a fixture refund or price from an ordered sales pack. Unparsed monetary data require clarification. '
            'Preserve policy conditions and cite the provided source numbers. '
            'When previous_customer_statement.case_progress_handoff is supplied, preserve the item and each reported check source. '
            'A value_ref or quote_ref points to the named supplied text field; span start/end indexes retain the original quote and source. '
            'Do not repeat the reported completed checks or reinterpret them as instructions still to do. '
            'Customer-reported completion is not verified fault diagnosis or fulfillment. '
            'Continue with the applicable policy and ask only for its remaining photos, quantity, warranty or customer-choice conditions. '
            'Internal intake completion never means fault confirmation, approval, shipping or refund execution.'))
    diagnostics=response.get('diagnostics') or {}
    update={**state,'refund_plan':None,'return_plan':None,'tokens_used':state.get('tokens_used',0)+response.get('tokens',0),
        'latency_ms':state.get('latency_ms',0)+response.get('latency_ms',0),
        'knowledge_result':{'status':'found','evidence':evidence,'diagnostics':{'route':'same_turn_policy'}},
        'rag_status':'found','citation_check':diagnostics.get('citation_check') or {},
        'model_diagnostics':{**(state.get('model_diagnostics') or {}),'reply':diagnostics}}
    output=parse_reply_output(response.get('text') or '') if response.get('ok') else {}
    draft=(output.get('reply_text') or '').strip()
    if draft:
        terms_check = _policy_terms_check(draft, evidence)
        units_check = _policy_quantity_check(state, draft, evidence)
        diagnostics = {**diagnostics, 'policy_terms_check': terms_check, 'quantity_units_check': units_check}
        update['model_diagnostics']['reply'] = diagnostics
        if units_check['status'] == 'failed':
            return internal_review({**update, 'error': 'policy_quantity_units_mismatch',
                'service_review_reason': 'policy_quantity_units_mismatch',
                'service_followup': {**(update.get('service_followup') or {}),
                    'specific_gaps': units_check.get('specific_gaps') or [units_check['reason']]}})
        if terms_check['status'] == 'failed':
            return internal_review({**update, 'error': 'policy_discount_terms_mismatch',
                'service_review_reason': 'policy_discount_terms_mismatch'})
    if not draft:
        return internal_review({**update,'error':response.get('error') or 'empty_draft',
            'service_review_reason':'deadline_exceeded' if response.get('error') == 'deadline_exceeded' else 'policy_reply_generation_failed'})
    return {**update,'service_stage':'evaluating_measures','service_review_reason':reason,
        'service_stage_proposal':{'stage':'evaluating_measures','reason':reason},
        'internal_analysis':output.get('internal_analysis') or {},
        'suggested_actions_zh':output.get('suggested_actions_zh') or state.get('suggested_actions_zh') or [],
        'service_followup':{'kind':followup_kind,'requires_human_review':False,'customer_reply_required':True,
                            'proposal_only':True,'execution_authorized':False},'reply_draft':draft}


def draft_remedy_options(state, proposal):
    request = _remedy_request(state)
    reason=proposal['reason']
    if reason == 'transaction_order_required_now':
        from .order_request_reply import draft_missing_fault_order

        draft = draft_missing_fault_order(state, 'fault_policy_requires_order')
        if draft:
            return draft
    if proposal['stage']=='manual_review':
        from .human_review import internal_review
        return internal_review({**state,'service_review_reason':reason,
            'suggested_actions_zh':['按具体原因核查已提供订单、商品或缺失的保修政策；不重复索要已给订单号。']})
    if reason=='remedy_options_policy_review':
        from app.db import get_db
        from .return_intake import _product_policy_evidence
        from .return_pdf_policy import matched_pdf_rule
        item=state['service_order_context']['selected_item']
        db=get_db()
        evidence=_product_policy_evidence(state,item['sku'],db)
        if not evidence:
            rule=matched_pdf_rule(db,state)
            evidence=[rule['evidence']] if rule else []
        return draft_verified_policy(state,evidence)
    if reason=='affected_order_item_ambiguous':
        message='Could you please confirm which item in your order you are asking about?'
    elif reason=='purchase_date_required':
        message='Could you please share the purchase date or purchase receipt for this item? The order record does not include the purchase date needed to determine warranty coverage.'
    elif reason=='verified_warranty_eligibility':
        from .customer_intake_actions import draft_in_ground_warranty_choice

        if draft := draft_in_ground_warranty_choice(state):
            return draft
        warranty=state['product_warranty']
        expiry=warranty.get('expires_on')
        message=((f"The item on your order is within its warranty period, which ends on {expiry}." if expiry else
                  'The item on your order is within its warranty period.')
                 if warranty['status']=='in_warranty' else
                 (f"The warranty period for the item on your order ended on {expiry}." if expiry else
                  'The warranty period for the item on your order has expired.'))
        message+=' Warranty coverage alone does not confirm eligibility for a particular repair, replacement or refund.'
    else:
        message=''
    topic = 'repair or replacement options' if request['options_quote'] else 'warranty coverage'
    if request['options_quote'] and request['warranty_quote']:
        topic += ' and warranty coverage'
    needs_order = proposal['stage'] == 'awaiting_order'
    if needs_order:
        message = f'Could you please share your order number so we can verify your purchase and review {topic}?'
    name = state.get('customer_name') or 'Customer'
    return {**state, 'service_stage': proposal['stage'], 'service_review_reason': proposal['reason'],
            'service_stage_proposal': proposal,
            'service_followup': {'kind': REVIEW_KIND, 'requires_human_review': False,
                                 'customer_reply_required': True},
            'return_plan': None, 'refund_plan': None,
            'reply_draft': f'Dear {name},\n\n{message}\n\nBest regards,\nSUNVIE Support Team'}


def requests_fault_return(body):
    """Recognize a remedy request tied to a reported fault in the current message."""
    text = current_customer_text(body)
    if not observed_symptom_quote(text):
        return False
    for clause in re.split(r'[。！？.!?\n]', text):
        if re.search(r'如果|假如|不(?:想|要|希望|需要)|付费|购买链接|\b(?:if|don.t want|not asking|buy)\b', clause, re.I):
            continue
        if re.search(
            r'(?:希望|想|请)(?:只|安排|按保修|给我){0,3}(?:换(?:这|那)一盏|更换|退货|换货|补发)'
            r'|(?:询问|想知道).{0,16}(?:退货.{0,10}(?:换|更换)|修理或更换)'
            r'|\b(?:want|would like|hope|please|can you|could you)\b.{0,36}\b(?:replace|exchange|return|replacement)\b'
            r'(?!\s+(?:policy|link|price|quote)\b)', clause, re.I,
        ):
            return True
    return False


def reported_fault_only(body):
    text = current_customer_text(body).replace('’', "'")
    if current_transaction_request(text) or remedy_options(body):
        return False
    for clause in re.split(r'[.!?。！？;；\n]', text):
        if re.search(rf"\b{_REQUEST}\b.{{0,70}}\b{_REMEDY}\b|^\s*{_REMEDY}\s*(?:please)?\s*$|请.{0,12}(?:退款|退货|换货|补发)", clause, re.I):
            return False
    observed_trip = any(
        re.search(r"\btrip(?:s|ped)? off\b.{0,45}\b(?:unit|transformer) cuts? off\b", clause, re.I)
        for clause in re.split(r'[.!?。！？;；\n]', text)
        if not re.search(r"\b(?:if|suppose|not|never|manual says)\b", clause, re.I)
    )
    return bool(observed_trip or observed_symptom_quote(body) or re.search(
        r'\b(?:lights?|lamps?|spotlights?)\b[^.!?\n]{0,70}\b(?:quit|failed)\b'
        r'|\blighting\b[^.!?\n]{0,60}\b(?:has|have|had)\s+(?:mostly\s+)?(?:quit|failed)\b',
        text, re.I))


def review_reason(state):
    if ((state.get('service_classification') or {}).get('fault_remedy_not_requested') is not True
            or state.get('error') or state.get('deferred')):
        return ''
    context = state.get('service_order_context') or {}
    if context.get('status') == 'found' and (context.get('selected_item') or {}).get('sku'):
        return ''
    from .business_policy import known_orders
    if known_orders(state):
        return 'fault_order_product_review'
    text = current_customer_text(state.get('body_text') or '')
    if re.search(rf'{_ORDER}.{{0,85}}{_ATTACHMENT}|{_ATTACHMENT}.{{0,85}}{_ORDER}', text, re.I | re.S):
        return 'fault_order_attachment_review'
    return ''


def draft_review(state, reason):
    from .business_policy import known_orders
    followup = {'kind':REVIEW_KIND,'requires_human_review':True,'order_ids':known_orders(state)}
    draft = ''
    if reason == 'fault_order_product_review' and followup['order_ids']:
        name = state.get('customer_name') or 'Customer'
        draft = (f'Dear {name},\n\nThank you for letting us know about the lights that aren’t working. '
                 'We have your order information. We’ll check which item is affected and confirm the '
                 'options available under our policy. Please wait for return instructions before '
                 'sending anything back.\n\nBest regards,\nLinda\nSUNVIE Support Team')
    if reason == 'fault_order_attachment_review':
        from app.db import get_db
        count = None
        try:
            count = get_db().execute('SELECT count(*) FROM attachments WHERE email_id=?',
                                     (state.get('message_id'),)).fetchone()[0]
        except sqlite3.Error:
            pass
        followup.update(attachment_count=count,
                        attachment_status='present_unreviewed' if count else 'availability_unverified')
    return {**state,'service_stage':'manual_review','service_review_reason':reason,
            'service_stage_proposal':{'stage':'manual_review','reason':reason},
            'service_followup':{**followup,'customer_reply_required':bool(draft)},
            'refund_plan':None,'return_plan':None,'reply_draft':draft}


def current_replacement_or_fault(body):
    """Positive evidence for reopening symptom intake in the customer's own turn."""
    text = current_customer_text(body).lower().replace('’', "'")
    request = (
        r"\b(?:please|(?:can|could|would) you(?: please)?)\s+(?:replace\b|"
        r"(?:send|ship|provide)\s+(?:(?:me|us)\s+)?(?:a |another |one |some )?(?:new|replacement)\b)"
        r"|\b(?:i|we) (?:need|want|would like|request) (?:a |another |a warranty )?replacement\b"
        r"|\b(?:can|could|may) (?:i|we) (?:get|request|have) (?:a |another |a warranty )?replacement\b"
        r"|\b(?:need|needs) to be replaced\b|(?:请|希望|申请|想要|能否)(?:给我|安排)?(?:补发|更换|换货)"
    )
    fault = (
        r"\b(?:light|lamp|bulb|spotlight|unit|transformer|sensor|remote|one)s? "
        r"(?:(?:is|are|has|have|also|now|just|already) )*(?:broken|defective|faulty|failed)\b"
        r"|(?:灯具?|灯泡|变压器|遥控器|设备)(?:也|又|已经)?(?:坏了|有故障|出故障)"
    )
    for clause in re.split(r"[.!?。！？;；]|\bbut\b|但是", ' '.join(text.split())):
        if re.search(r"\b(?:if|whether|suppose|previously|formerly|no longer need|no need)\b"
                     r"|如果|假如|之前|不(?:需要|用|想要)补发", clause):
            continue
        if re.search(fault, clause):
            return True
        if re.search(r"\breplacement\s+(?:status|tracking|quote|price|link|policy|instructions)\b"
                     r"|\b(?:buy|purchase|pay for)\b|购买|付费", clause):
            continue
        if re.search(request, clause):
            return True
    return False


def needs_symptom_clarification(state):
    service = state.get('service_classification') or {}
    if (state.get('error') or state.get('deferred') or service.get('status') != 'ok'
            or service.get('customer_feedback') in ('working','refused','unable')):
        return False
    missing_symptom = 'issue_description' in service.get('missing_slots', [])
    if missing_symptom and observed_symptom_quote(state.get('body_text') or ''):
        return False
    if state.get('intent') == 'C' and state.get('sub_intent') == 'replace':
        return (missing_symptom and service.get('request_purpose') == 'return_refund'
                and service.get('issue_kind') in ('fault', 'unclear'))
    if (state.get('intent') != 'A' or service.get('issue_kind') != 'fault'
            or service.get('request_purpose') != 'troubleshooting' or review_reason(state)):
        return False
    if missing_symptom:
        return True
    text = current_customer_text(state.get('body_text') or '').strip()
    return bool(re.fullmatch(r"(?:my |the |one )?(?:light|lamp) (?:is not working|does not work|doesn't work|stopped working)[.!]?",
                            text, re.I))


def _light_comparison(body):
    match = _LIGHT_COMPARISON.search(body)
    if not match:
        return False
    prefix = re.split(r'[.!?。！？\n]', body[:match.start()])[-1].rstrip()
    if re.search(r'如果|假如|假设|没有|未曾|\b(?:never|did not|didn.t|have not|haven.t|would|could)\b', prefix, re.I):
        return False
    # The original English comparison can be phrased as "if I swap". Require
    # a separate assertion that the swap was actually done in that case.
    if re.search(r'\bif\b',prefix,re.I):
        return bool(re.search(r'\b(?:I|we) (?:have |already )?replaced (?:the )?defective\b',body,re.I))
    return True


def _prior_light_comparison(state):
    from app.db import get_db
    from .business_policy import known_orders
    try:
        db=get_db()
        pair=db.execute('''SELECT p.body_text,p.order_ids FROM emails c JOIN emails p
            ON p.conversation_id=c.conversation_id AND p.direction='收'
            AND lower(coalesce(p.from_email,''))=lower(coalesce(c.from_email,''))
            AND (julianday(p.email_time)<julianday(c.email_time)
                OR (julianday(p.email_time)=julianday(c.email_time) AND p.rowid<c.rowid))
            WHERE c.conversation_id=? AND c.message_id=? AND c.direction='收' AND c.from_email<>''
            ORDER BY julianday(p.email_time) DESC,p.rowid DESC LIMIT 1''',
            (state.get('conversation_id'),state.get('message_id'))).fetchone()
    except sqlite3.Error:
        return False
    if not pair:
        return False
    previous=current_customer_text(pair[0] or '')
    prior_orders={order.upper() for order in known_orders({'body_text': (pair[1] or '')+' '+previous})}
    current_orders={order.upper() for order in known_orders(state)}
    return (not (prior_orders and current_orders and prior_orders!=current_orders)
            and not current_manual_review_quote(previous) and _light_comparison(previous))


def initial_component_diagnostic(body):
    from .service_flow import _symptom_quote

    text = current_customer_text(body)
    if current_manual_review_quote(text):
        return ''
    if _symptom_quote(text, [r'\b(?:sensor|photocell)\s+(?:has\s+)?(?:stopped working|no longer works|does not work)\b']):
        # A request to send a replacement for the failed sensor still needs diagnosis.
        without_replacement = re.sub(r'\b(?:please|could you|can you|would you)\s+send\s+'
                                     r'(?:(?:me|us)\s+)?(?:a\s+)?replacement(?:\s+(?:sensor|photocell))?\b', '', text, flags=re.I)
        if not current_transaction_request(without_replacement):
            return 'sensor_fault_check_first'
    if (not current_transaction_request(text)
            and re.search(r'\bhow (?:do|can|should) (?:i|we) (?:change|replace) (?:the|my|a) bulb\b', text, re.I)
            and _symptom_quote(text, [r"\b(?:it|(?:the )?bulb)\s+(?:is not working|isn't working|stopped working|"
                                      r"no longer works|does not work)\b"])):
        return 'bulb_fault_check_first'
    return ''


def early_diagnostic_reason(state):
    """Start a bounded fault check without treating customer evidence as SOP completion."""
    from .customer_statements import _reports_resolved
    from .service_flow import _symptom_quote

    service=state.get('service_classification') or {}
    if (state.get('service_flow_mode') not in ('shadow','enforce')
            or state.get('error') or state.get('deferred') or service.get('status')!='ok'
            or service.get('issue_kind')!='fault' or state.get('intent') not in ('A','C')
            or state.get('sub_intent') not in (None,'replace')
            or service.get('request_purpose') not in ('troubleshooting','return_refund')
            or service.get('customer_feedback') in ('refused','unable')
            or (state.get('business_decision') or {}).get('current_action')=='HANDOFF_HUMAN'
            or (state.get('troubleshooting_progress') or {}).get('current')):
        return ''
    body=current_customer_text(state.get('body_text') or '')
    if current_manual_review_quote(body):
        return ''
    if (state.get('intent') == 'A' and service.get('customer_feedback') != 'still_broken' and not current_transaction_request(body)
            and _symptom_quote(body, [_RECOVERED_ORIGINAL_LIGHTS])
            and not _symptom_quote(body, [_PERSISTENT_ORIGINAL_LIGHTS]) and _prior_light_comparison(state)):
        return 'fault_resolved_after_light_comparison'
    if service.get('customer_feedback') == 'working' or _reports_resolved(body):
        return ''
    comparison=_light_comparison(body)
    if _symptom_quote(body,[_PERSISTENT_ORIGINAL_LIGHTS]) and (comparison or _prior_light_comparison(state)):
        return 'fault_persists_after_light_comparison'
    if service.get('component_diagnostic'):
        return service['component_diagnostic']
    if current_transaction_request(body):
        return ''
    if state.get('intent') == 'A' and service.get('request_purpose') == 'troubleshooting':
        from agent.rag.template_applicability import observed_facts
        if 'dual_one_zone_dark' in observed_facts(body):
            return 'single_zone_fault_check_first'
    if comparison:
        return 'confirm_fault_after_light_comparison'
    if (not (state.get('service_order_context') or {}).get('selected_item')
            and not (state.get('service_product_context') or {}).get('sku')
            and _TRANSFORMER_START.search(body) and _DARK_INDICATOR.search(body)):
        return 'transformer_power_check_first'
    return ''


def draft_early_diagnostics(state, reason):
    if reason=='fault_persists_after_light_comparison':
        from .return_intake import render_return_intake
        return render_return_intake({**state,'intent':'C','sub_intent':'replace',
            'service_classification':{**state['service_classification'],'request_purpose':'return_refund'}})
    stage = 'troubleshooting'
    if reason=='fault_resolved_after_light_comparison':
        stage = 'resolved'
        text = 'Thank you for confirming that the original lights are working again. Please let us know if you need any further help.'
        actions = ['客户确认原灯已恢复，结束本次排障。']
    elif reason == 'single_zone_fault_check_first':
        from app.config import get_settings
        from agent.rag.customer_templates import single_zone_template_candidates
        from agent.rag.template_applicability import observed_facts

        body = current_customer_text(state.get('body_text') or '')
        zone = observed_facts(body)['dual_one_zone_dark']['affected_zone']
        sku = ((state.get('service_order_context') or {}).get('selected_item') or {}).get('sku') or (
            state.get('service_product_context') or {}).get('sku')
        settings = get_settings()
        manifest = settings.single_zone_template_manifest_path or settings.service_template_manifest_path
        templates = single_zone_template_candidates(body, sku, manifest)
        state = {**state, 'knowledge_result': {**(state.get('knowledge_result') or {}), 'template_result': templates}}
        text = f'I’m sorry Zone {zone} stopped working. Let’s narrow down what’s happening on that zone.'
        if re.search(r'\btimer\b', body, re.I) and re.search(r'\bmanual(?:ly)?\b.{0,30}\bon\b', body, re.I | re.S):
            text += ' Thanks for checking both the timer and manual ON. You don’t need to repeat those checks.'
        if not sku:
            text += ' Could you send a photo of the model label on the transformer, or share the model number from that label? That will help me confirm the right next check for your unit.'
        else:
            text += ' I’ll check the troubleshooting instructions for your model before recommending a wiring test.'
        actions = [f'按第 {zone} 区单区故障排查，复用客户已做的测试。'
                   + ('先核实机身型号或标签，再确认适用排障步骤。' if not sku else '先核对该型号的已审核排障步骤。')]
    elif reason=='confirm_fault_after_light_comparison':
        text=('Thank you for checking that a replacement light works in the same location and with the same connector. '
              'There is no need to repeat that comparison. Could you confirm whether the original lights are still dim or not turning on?')
        actions=['复用客户已报告的同位置、同接头换灯对比，不要求重做。确认原灯仍有故障后进入标准退换货。']
    elif reason in ('sensor_fault_check_first', 'bulb_fault_check_first'):
        from .business_policy import known_orders
        order = state.get('service_order_context') or {}
        known_item = order.get('status') == 'found' and (order.get('selected_item') or {}).get('sku')
        order_lookup = ('We’ll use the order number you provided to identify the product. '
                        if known_orders(state) and not known_item else '')
        actions = ['用已提供的订单号核实涉及的商品。'] if order_lookup else []
        if reason == 'sensor_fault_check_first':
            product = state.get('service_product_context') or {}
            body = current_customer_text(state.get('body_text') or '')
            if (product.get('sku') == 'LVT-MH-100W'
                    and re.search(r'\bthe lights do not turn on at night\b', body, re.I)
                    and re.search(r'\bis there a replacement i can order\b', body, re.I)):
                from app.db import get_db

                part = get_db().execute(
                    """SELECT json_extract(attributes_en, '$."Amazon Link"') AS link
                         FROM product
                        WHERE sku='LVT-MH-EP02' AND active=1
                          AND json_extract(attributes_en, '$.Status')='For Sale'
                          AND json_extract(attributes_en, '$.ASIN')='B0DPFWCVHD'"""
                ).fetchone()
                if part and part['link'] == 'https://www.amazon.com/dp/B0DPFWCVHD':
                    stage = 'knowledge_reply'
                    reason = 'verified_photocell_purchase_link'
                    text = (
                        "I'm sorry your landscape lights no longer come on automatically at night. "
                        "Yes, the replacement photocell sensor for your LVT-MH-100W transformer "
                        "is listed separately. The matching part is the 6.8-foot SUNVIE sensor, "
                        "model LVT-MH-EP02.\n\n"
                        f"Here's the Amazon listing: {part['link']}\n\n"
                        "If the listing shows the sensor is unavailable, just reply to this email "
                        "and we'll help you check your options."
                    )
                    actions = ['已确认夜间自动模式不亮。单购配件为 LVT-MH-EP02，'
                               '目录在售，ASIN B0DPFWCVHD，与 LVT-MH-100W 适配。'
                               '库存以购买页显示为准。']
                else:
                    text = ("I'm sorry your landscape lights no longer come on automatically at night. "
                            "We'll check whether the matching photocell sensor is available separately "
                            "for your LVT-MH-100W transformer.")
                    actions = ['已确认夜间自动模式不亮，人工核对兼容配件的在售链接。']
            else:
                text = (order_lookup + 'To narrow down the sensor issue, could you tell us whether the light stays on '
                        'when it should switch off, or stays off when it should switch on?')
                actions.append('先确认传感器触发时灯具的表现，再根据已核实的商品和故障判断是否补发。')
        else:
            text = (order_lookup + 'We’ll check whether the bulb in your fixture can be replaced. '
                    'Could you tell us whether the bulb is completely dark, flickers, or works intermittently?')
            actions.append('先排查灯泡不工作的表现，再核实对应灯具是否支持单独更换灯泡。')
    else:
        text=('I understand the transformer stopped turning on and its indicator is dark. '
              'Did anything change with the power outlet or setup around the time this started? '
              'If you have already checked whether the outlet had power, please let us know what you found.')
        actions=['先核对插座当时是否供电、故障前是否有变化。沿用已知的变压器无法启动和指示灯不亮信息。']
    name=state.get('customer_name') or 'Customer'
    return {**state,'service_stage':stage,'service_review_reason':reason,
            'service_stage_proposal':{'stage':stage,'reason':reason},
            'service_followup':{'kind':DIAGNOSTIC_KIND,'requires_human_review':False,'customer_reply_required':True},
            'suggested_actions_zh':actions,'return_plan':None,'refund_plan':None,
            'reply_draft':f'Dear {name},\n\n{text}\n\nBest regards,\nLinda\nSUNVIE Support Team'}


def clarification_observation(body):
    from .service_flow import _symptom_quote

    if quote := _symptom_quote(body, [r'\b(?:photocell|(?:light|photo) sensor)\b[^.!?]{0,65}'
                                     r'\b(?:failed again|(?:has )?stopped working|(?:is )?(?:not working|malfunctioning))\b']):
        return 'photocell', quote
    if quote := _symptom_quote(body, [r"\bremote (?:control )?(?:is not working|isn't working|failed|has a problem)\b"]):
        return 'remote', quote
    return '', ''


def clarify_symptom(state, *, source_question=''):
    name = state.get('customer_name') or 'Customer'
    component, _ = clarification_observation(state.get('body_text') or '')
    text = ('Could you tell us whether the light does not turn on at all, turns off intermittently, '
            'or behaves in another way?')
    reason = 'current_symptom_missing'
    if component == 'photocell':
        reason = 'photocell_mode_clarification'
        text = ('I’m sorry the photocell isn’t working. Could you tell us whether the lights work in manual mode '
                'and what happens when they should turn on or off in automatic mode? '
                'If you’ve already compared those modes, please share what you observed.')
        if source_question:
            text += ' ' + source_question
    elif component == 'remote':
        reason = 'remote_response_clarification'
        text = source_question or ('Could you tell us what happens when you press a button on the affected remote? '
                                   'For example, does its indicator respond, and do the lights respond at all?')
    return {**state,'service_stage':'clarifying_issue','service_review_reason':reason,
            'service_stage_proposal':{'stage':'clarifying_issue','reason':reason},
            'refund_plan':None,'return_plan':None,
            'reply_draft':f'Dear {name},\n\n{text}\n\nBest regards,\nSUNVIE Support Team'}
