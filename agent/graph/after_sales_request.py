"""Reported after-sales facts shared by classification and standard intake.

Facts retain their source; they never establish ownership, warranty or approval.
"""
import re

from .service_flow import (connector_cap_purchase, current_customer_text, current_transaction_request,
                           observed_symptom_quote, reported_light_count_range, without_requested_links,
                           _bulb_replacement_alternative)


_PART = r'(?:mounting (?:plates?|brackets?)|brackets?|remotes?|sensors?|photocells?|parts?|roofs?|covers?|tops?|connectors?|安装支架|支架|安装板|配件|遥控器|光感器)'
_SEND_PART = re.compile(r'\b(?:send|sent|ship|provide)\b[^.!?]{0,65}\b(?:one|pieces?|parts?|brackets?|covers?|roofs?|tops?|mount|mounting plates?|plates?|remotes?|sensors?)\b'
                        r'|\b(?:pieces?|parts?|brackets?|covers?|roofs?|tops?|mount|plates?|remotes?|sensors?)\b[^.!?]{0,55}\b(?:sent|shipped)\b'
                        r'|\b(?:can|could|may) (?:i|we) (?:please )?(?:get|receive|have) (?:one|a new (?:one|part))\b'
                        r'|(?:请|能|可以).{0,12}(?:补寄|补发)', re.I)
_OBJECT = re.compile(r'\b' + _PART + r'\b|\b(?:lights?|fixtures?|transformers?)\b|安装支架|支架|安装板|配件|遥控器|光感器|灯具|变压器', re.I)
_NUMBER = r'(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|一|两|二|三|四|五|六|七|八|九|十)'
_COUNTS = dict(zip(('one','two','three','four','five','six','seven','eight','nine','ten'), range(1, 11)))
_COUNTS.update(dict(zip(('一','二','三','四','五','六','七','八','九','十'), range(1, 11))))
_COUNTS['两'] = 2
AFTER_SALES_GOALS = frozenset(('replace', 'resend_part', 'warranty', 'return_item', 'refund_money', 'wrong_item', 'return_refund'))
_SYMPTOM = re.compile(r'\b(?:my|our|the)\s+(?:sensor|photocell|light|transformer|remote)(?:\s+has)?\s+'
                      r'(?:stopped working|failed|is broken|does not work)\b', re.I)


def _text(state):
    return current_customer_text(state.get('body_text') or '')


def _missing_part(clauses):
    for clause in clauses:
        if re.search(r'\b(?:not missing|nothing is missing|no missing|do not have any missing)\b|没有缺少|并未缺少', clause, re.I):
            continue
        without = re.search(r'\bwithout\s+(?:(?:a|an|the|my|our|any|its|the supplied)\s+)?(?:' + _NUMBER + r'\s+)?('
                            + _PART + r')\b', clause, re.I)
        if without:
            return without[1]
        marker = re.search(r'\b(?:missing|lost|not in the box)\b|少了|缺少|漏发|丢了', clause, re.I)
        if marker:
            following = re.search(_PART, clause[marker.end():], re.I)
            preceding = list(re.finditer(_PART, clause[:marker.start()], re.I))
            if part := following or (preceding and preceding[-1]):
                return part[0]
    return ''


def purchase_request(state):
    """Identify a purchase and any independent after-sales request in this turn."""
    text = _text(state)
    sentences = [sentence for sentence in re.split(r'(?<=[.!?。！？])\s*|[;；]\s*|\n+', text)
                 if not re.match(r'\s*(?:if|unless|suppose|hypothetically)\b|\s*(?:如果|假如)', sentence, re.I)]
    clauses = [part.strip() for sentence in sentences for part in re.split(
        r'(?:,\s*|\s+(?:and|but)\s+)(?=(?:also\s+)?(?:please|can you|could you|I want|I need)\b)',
        sentence, flags=re.I) if part.strip()]
    factual = [part for part in clauses if not re.search(
        r'\b(?:do not|don.t|no longer|never)\s+(?:want|need|send|request|buy|purchase)\b'
        r'|如果|假如|不需要|不想', part, re.I)]
    from . import case_fact_extractors
    from .order_intake import _purchase_clauses, _review_product_heads

    described = []
    observed_light_fault = False
    for source in _purchase_clauses(text):
        heads = _review_product_heads(source)
        if observation := observed_symptom_quote(source):
            affected = _review_product_heads(observation) or described
            if any(case_fact_extractors._same_product_type(head[0], 'light') for head in affected):
                observed_light_fault = True
        if heads:
            described = heads
    paid_parts = []
    for part in factual:
        choice = _bulb_replacement_alternative(part, match=True) if observed_light_fault else None
        # Only this alternative is not a purchase assertion. Keep other paid
        # predicates in the same part, and leave the original source intact.
        paid_parts.append(part[:choice.start()] + ' ' + part[choice.end():] if choice else part)
    paid = (connector_cap_purchase(text) or any(re.search(
                r'\b(?:can|could|may|where (?:can|do)|how (?:can|do))\s+(?:i|we)\s+(?:buy|purchase)\b'
                r"|\b(?:i|we)(?:['’]d like to|\s+(?:want to|would like to|need to|will|can|am willing to|are willing to))\s+(?:buy|purchase|pay for)\b"
                r'|\b(?:send|share|provide)\b[^.!?]{0,24}\blink\s+to\s+(?:buy|purchase)\b'
                r'|(?:想买|想购买|付费购买|自费购买)', part, re.I) for part in paid_parts))
    if not paid:
        return False, None
    for part in factual:
        missing = _missing_part([part])
        if missing and re.search(r'\b(?:box|package|packaging|arrived|delivered|came)\b|包装|收到|漏发', part, re.I):
            return True, build(state, 'resend_part', kind='missing_part', missing_object=missing, fact_text=part)
        physical_request = without_requested_links(part)
        free_delivery = re.search(r'\b(?:please|can you|could you|would you)\s+(?:please\s+)?(?:send|ship|resend|provide)\b'
                                  r'[^.!?]{0,64}\b(?:for free|at no (?:charge|cost)|without charge)\b', physical_request, re.I)
        goal = None
        if free_delivery or current_transaction_request(physical_request):
            if re.search(r'\brefund\b|退款', part, re.I):
                goal = 'refund_money'
            elif re.search(r'\b(?:return|exchange)\b|退货|换货', part, re.I):
                goal = 'return_item'
            elif re.search(r'\b(?:send|resend|provide|ship|request|want|need)\b|补发|补寄|更换', physical_request, re.I):
                goal = 'resend_part' if re.search(_PART, part, re.I) else 'replace'
        if goal:
            return True, build(state, goal, fact_text=part)
        # A replacement can simply be the item to buy. Require an action or
        # explicit warranty remedy as well as the canonical affirmative goal.
        remedy = re.search(r'\breplace(?:d)?\b|\b(?:under warranty|warranty replacement|free replacement)\b|更换|换新',
                           physical_request, re.I)
        if remedy and case_fact_extractors._goal(case_fact_extractors._clauses(physical_request)) == 'replace':
            obj = _OBJECT.search(physical_request)
            fault = False
            for source in factual:
                match = _SYMPTOM.search(source)
                evidence = match[0] if match else observed_symptom_quote(source)
                if obj and evidence and obj[0].casefold() in evidence.casefold():
                    fault = True
                    break
            return True, build(state, 'replace', kind='fault' if fault else 'other', fact_text=part)
    return True, None


def extract(state):
    purchase, request = purchase_request(state)
    if purchase:
        return request
    text = _text(state)
    clauses = [part for part in re.split(r'(?<=[.!?。！？])\s*|\n+', text)
               if not re.match(r'\s*(?:if|unless|suppose|hypothetically)\b|\s*(?:如果|假如)', part, re.I)]
    text = ' '.join(clauses)
    if not text or re.search(r"\b(?:do not|don['’]t|no longer|never)\s+(?:send|want|need|request)\b|不要.{0,8}(?:补发|更换|寄)", text, re.I):
        return None
    if re.search(r'\b(?:considering|planning|thinking about)\b.{0,18}\b(?:buy|buying|purchase|purchasing)\b|\bbefore (?:i|we) (?:buy|purchase)\b', text, re.I):
        return None
    symptom = observed_symptom_quote(text) or _SYMPTOM.search(text)
    missing = _missing_part(clauses)
    part = re.search(_PART, text, re.I)
    # Keep operating/warranty-impact questions and already delivered replacements
    # in their existing routes, rather than turning them into new transactions.
    if re.search(r'\b(?:affect|impact|void)\w*\b.{0,40}\bwarranty\b', text, re.I):
        return None
    if re.search(r'\b(?:received|got)\b.{0,50}\breplacement\b|\breplacement\b.{0,30}\b(?:received|arrived)\b', text, re.I):
        return None
    owned = bool(re.search(r'\b(?:my|our|i have|we have|purchased|bought|ordered|installed)\b|我的|我买|收到|包装|箱', text, re.I))
    goal = None
    if missing and part:
        goal = 'resend_part'
    elif part and re.search(r'\b(?:could|can|would) you\s+(?:please )?(?:send|ship|provide)\b|请.{0,8}(?:补发|寄)|能.{0,12}(?:补寄|寄)', text, re.I):
        goal = 'resend_part'
    elif re.search(r'\b(?:eligible|eligibility|covered|warranty coverage)\b|保修资格|是否.{0,8}保修', text, re.I) and (owned or symptom):
        goal = 'warranty'
    elif (owned or symptom) and any(
            re.search(r'\b(?:is it possible to|can (?:you|i|we)|could (?:you|i|we)|please|'
                      r'(?:i|we) (?:want|need|request|would like))\b[^.!?]{0,65}\b(?:replace|replacement|be replaced)\b'
                      r'|\bis there a replacement\b|(?:请|希望|能否|可以).{0,12}更换', clause, re.I)
            and not re.search(r'\b(?:not|never|do not|don.t)\b[^.!?]{0,35}\breplac', clause, re.I)
            for clause in clauses):
        goal = 'replace'
    if not goal:
        return None
    kind = 'missing_part' if missing and part else 'fault' if symptom else 'other'
    return build(state, goal, kind=kind, missing_object=missing)


def build(state, goal, *, kind=None, missing_object='', fact_text=None):
    text = _text(state)
    mid = state.get('message_id')
    service = state.get('service_classification') or {}
    def fact(value, quote):
        return {'value': value, 'quote': quote, 'source_message_id': mid, 'state': 'reported'}
    facts = fact_text or text
    obj = re.search(_PART, facts, re.I) if goal == 'resend_part' else _OBJECT.search(facts)
    obj_text = missing_object or (obj[0] if obj else '')
    quantity = None
    affected_range = reported_light_count_range(facts) if goal != 'resend_part' else {}
    for clause in (() if affected_range else re.split(r'[.!?。！？\n]', facts)):
        if not (re.search(r'\b(?:missing|lost|broken|failed|faulty|do not work|don.t work)\b|少了|缺少|坏了|不亮', clause, re.I)
                or (missing_object and _missing_part([clause]) == missing_object)):
            continue
        match = re.search(r'(?:\b(?:missing|lost)\s+|少了|缺少)(' + _NUMBER + r')', clause, re.I)
        match = match or re.search(r'\b(' + _NUMBER + r')\s+(?:of (?:the |my )?)?(?:' + _PART + r'|lights?|fixtures?)\b', clause, re.I)
        if match:
            token = match[1].lower()
            count = int(token) if token.isascii() and token.isdigit() else _COUNTS.get(token)
            if count and _OBJECT.search(clause):
                quantity = fact(count, clause.strip())
                break
    labels = {m[1].lower(): m[2].strip() for m in re.finditer(
        r'(?mi)^\s*(recipient name|shipping address|phone number|phone)\s*:\s*([^\n]+)', text)}
    shipping = {key: fact(labels[label], labels[label]) for key, label in
                (('recipient_name', 'recipient name'), ('address', 'shipping address'), ('phone', 'phone number'))
                if labels.get(label)}
    if 'phone' not in shipping and labels.get('phone'):
        shipping['phone'] = fact(labels['phone'], labels['phone'])
    delivery = bool(_SEND_PART.search(text)) if goal == 'resend_part' else bool(re.search(
        r'\b(?:please (?:send|replace)|(?:i|we) (?:want|need|request)|send me)\b', text, re.I)) if goal == 'replace' else False
    return {'version': 1, 'goal': goal, 'source_message_id': mid, 'request_text': text,
            'delivery_requested': delivery,
            'issue_kind': kind or service.get('issue_kind') or 'other',
            'object': fact(obj_text, obj_text) if obj_text else {}, 'quantity': quantity,
            'shipping': shipping, 'order_status': (state.get('service_order_context') or {}).get('status', 'not_provided')}


def bind(state):
    decision = state.get('order_intake') or {}
    request = decision.get('after_sales_request')
    current = state.get('message_id')
    if not request or not (request.get('source_message_id') == current
                          or decision.get('resumed_in_message_id') == current):
        return state
    service = state.get('service_classification') or {}
    reported_range = (reported_light_count_range(request.get('request_text') or '')
                      if request.get('goal') != 'resend_part' else {})
    if reported_range:
        # The request may mention a total before the affected range. Neither
        # that total nor an old midpoint snapshot is an exact affected count.
        request = {**request, 'quantity': None}
        decision = {**decision, 'after_sales_request': request}
        state = {**state, 'order_intake': decision}
        damage = service.get('damage') or {}
        current_exact = (request.get('source_message_id') != current
                         and damage.get('source_message_id') == current and damage.get('quote')
                         and damage.get('quantity') and not damage.get('quantity_min'))
        if not current_exact:
            service = {**service, 'damage': {**damage, **reported_range,
                'source_message_id': request.get('source_message_id')}}
    quantity = request.get('quantity') or {}
    if quantity.get('value'):
        service = {**service, 'damage': {**(service.get('damage') or {}),
            'quantity': quantity['value'], 'unit': 'piece', 'quote': quantity['quote'],
            'source_message_id': quantity.get('source_message_id')}}
    return {**state, 'service_classification': {**service, 'after_sales_request': request,
        'request_purpose': 'warranty' if request['goal'] == 'warranty' else service.get('request_purpose', 'return_refund')}}
