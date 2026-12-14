"""Follow-up fields for an unconfirmed light replacement request."""

import re

from agent.graph.light_out import LIGHT_FAULT, WORDS


def polite_replacement_requested(text):
    """Recognize an affirmative request without treating a buying enquiry as a claim."""
    return any(re.search(r'\b(?:i|we)\s+would\s+(?:really\s+)?appreciate\s+'
                         r'(?:(?:receiving|getting)\s+)?(?:a|an|another)\s+replacement\b', clause, re.I)
               and not re.search(r'\b(?:if|unless|not|never|buy|purchase|pay)\b', clause, re.I)
               for clause in re.split(r'[.!?;\n]+', text))


def replacement_requested(text):
    return polite_replacement_requested(text) or any(not re.search(r"\b(?:if|unless|no longer|do not want|don't want)\b", clause, re.I)
               and re.search(r'\b(?:get|requesting|request|like|want|need|send|ship|arrange|help)\b[^.!?]{0,100}'
                             r'\b(?:replacement\w*|replaced)\b', clause, re.I)
               for clause in re.split(r'(?<=[.!?])\s+', ' '.join(text.split())))


def transformer_replacement_requested(text):
    """The requested replacement itself is a transformer, rather than a fixture or part."""
    if re.search(r"\b(?:want|prefer|would like) (?:a )?(?:full |partial )?refund\b"
                 r"|\b(?:it|the transformer) (?:works? (?:now|again)|is working (?:now|again))\b", text, re.I):
        return False
    for clause in re.split(r'[.!?;\n]+', text):
        if re.search(r"\b(?:if|unless|buy|purchase|pay for|price)\b"
                     r"|(?:\b(?:not|never|no longer)\b|n['’]t\b)\s+(?:want|need|request|like|send|replace)\b",
                     clause, re.I):
            continue
        if re.search(r'\b(?:want|need|request|like|get|send|provide|arrange|appreciate)\b[^.!?]{0,65}'
                     r'\breplacement\s+(?:(?:low[- ]voltage|\d{2,3}\s*w)\s+)*transformer\b'
                     r'|\b(?:can|could|would) you (?:please )?replace (?:my|our|the|this) transformer\b'
                     r'|\bplease replace (?:my|our|the|this) transformer\b', clause, re.I):
            if not re.search(r'\btransformer\s+(?:remote|sensor|photocell|holder|bracket|cover|cable|cord|part)\b', clause, re.I):
                return True
    return False


def reviewed_replacement_kind(text):
    clauses = [clause for clause in re.split(r'[.!?;\n]+', text)
               if not re.search(r'\b(?:if|unless|suppose|hypothetically)\b', clause, re.I)]
    if polite_replacement_requested(text) and any(
        re.search(r'\b(?:defective|faulty)\b|\b(?:does not|doesn.t|will not|won.t)\s+(?:work|light up|turn on)\b', clause, re.I)
        and not re.search(r"\b(?:not|never)\s+(?:defective|faulty)\b|\b(?:works? now|works? again|working again)\b", clause, re.I)
        for clause in clauses
    ):
        return 'polite_fault_replacement'
    short_failure = any(re.search(
        r'\bshort[ -]range remote(?: control)?\s+(?:has\s+)?(?:stopped working|does not work|doesn.t work|won.t respond)\b',
        clause, re.I) for clause in clauses)
    long_works = any(re.search(
        r'\blong[ -]range(?: remote(?: control)?)?\s+(?:still\s+)?(?:works?|controls?|responds?)\b'
        r'|\b(?:can|able to)\s+(?:still\s+)?(?:control|change|operate)\b[^.!?]{0,75}\blong[ -]range\b',
        clause, re.I) and not re.search(r'\blong[ -]range\b[^.!?]{0,20}\b(?:not|never|doesn.t|can.t)\b', clause, re.I)
        for clause in clauses)
    battery_failed = any(re.search(
        r'\b(?:tried|tested|installed|put in|swapped|changed|replaced)\b[^.!?]{0,65}\b(?:new|fresh|known.good)\s+batter(?:y|ies)\b'
        r'[^.!?]{0,45}\b(?:still no go|still (?:does not|doesn.t|won.t) (?:work|respond)|did not help|no change)\b',
        clause, re.I) and not re.search(r'\b(?:will|going to|haven.t|have not|did not)\s+(?:try|test|install|put in|swap|change|replace)\b',
                                      clause, re.I) for clause in clauses)
    if short_failure and long_works and battery_failed:
        from agent.graph.service_flow import current_transaction_request

        recovered = re.search(r'(?:^|[.!?;,]|\bbut)\s*(?:the\s+)?(?:short[ -]range remote|remote|it)\s+'
                              r'(?:is\s+)?(?:works? again|working again|works? now|working now)\b', text, re.I)
        if not recovered and not current_transaction_request(text):
            return 'remote_battery_test_failed'
    return ''


def direct_light_failure(text):
    if not re.search(r'\b(?:lights?|fixtures?|lamps?)\b', text, re.I):
        return False
    return any(not re.search(r'\b(?:if|unless|will test|now works?|works? now|working again)\b', clause, re.I)
               and re.search(r'\b(?:I|we)\s+(?:have\s+)?(?:also\s+)?(?:tried|tested|connected)\b'
                             r'[^.!?]{0,130}\bdirectly\b[^.!?]{0,60}\b(?:power source|transformer)\b'
                             r'[^.!?]{0,70}\bstill\b[^.!?]{0,28}(?:didn[’\']t light up|do not work|'
                             r'does not work|did not light up|won[’\']t turn on|will not turn on)', clause, re.I)
               for clause in re.split(r'(?<=[.!?])\s+', ' '.join(text.split())))


_REPLACED_LIGHTS = re.compile(
    r'\b(?:i|we)\s+(?:have\s+)?replaced\s+all\s+(?P<count>\d{1,3})\s+of\s+'
    r'(?:my|our|the)\s+(?:last|latest|previous)\s+order\b', re.I)
_MULTIPLE = r'(?:[2-9]|[1-9]\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|several|multiple)'
_MULTIPLE_PURCHASES = re.compile(
    rf'\b(?:bought|purchased|ordered)\s+{_MULTIPLE}\s+(?:(?:different|separate)\s+)?'
    r'(?:\d+\s*[- ]?packs?|orders)\b'
    rf'|\b(?:from|across)\s+{_MULTIPLE}\s+(?:(?:different|separate)\s+)?orders\b'
    r'|\bfrom\s+(?:my|our|a|the)\s+(?:other|second|different|separate)\s+order\b', re.I)
_MULTIPLE_LIGHT_PRODUCTS = re.compile(rf'\b{_MULTIPLE}\s+(?:different\s+)?(?:types|kinds|models)\s+of\s+lights\b', re.I)
_LIGHT_NOUN = r'(?:lights?|spotlights?|lamps?|fixtures?|bulbs?)'
_LIGHT_MODIFIERS = r'(?:(?:landscape|pathway|path|outdoor|led|low[- ]voltage|solar)\s+){0,3}'
_LIGHT_PRODUCT = re.compile(rf'\b{_LIGHT_MODIFIERS}{_LIGHT_NOUN}$', re.I)
_NUMBER = r'(?:\d{1,3}|' + '|'.join(WORDS) + r'|single)'
_CHINESE_NUMBER = r'(?:\d{1,3}|[二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])'
_CHINESE_LIGHT_FAILURE = r'\s*盏(?:灯)?(?:坏了|不亮|不工作)'
_COUNTED_LIGHT = rf'(?:(?:out\s+)?of\s+(?:them|(?:(?:the|my|our)\s+)?(?:{_NUMBER}\s+)?{_LIGHT_MODIFIERS}{_LIGHT_NOUN})|{_LIGHT_MODIFIERS}{_LIGHT_NOUN})'
_LIGHT_SCOPE = r'(?:\s+from\s+(?:the|my|our|this)\s+(?:lighting\s+)?(?:kit|set|pack|order))?'
_FAULT_PREDICATE = (
    rf'(?:{LIGHT_FAULT}|(?:(?:have|has)\s+(?:also\s+|still\s+)?)?(?:gone bad|failed|stopped working)'
    r'|(?:is|are)\s+(?:still\s+)?(?:faulty|defective|dark|dead|not working))\b'
)
_EXPLICIT_LIGHT_COUNT = re.compile(
    rf'(?<!\d[.,])\b(?P<count>{_NUMBER})\s+(?P<fixture>{_COUNTED_LIGHT})\b{_LIGHT_SCOPE}\s+(?:still\s+|also\s+)?{_FAULT_PREDICATE}'
    rf'|\b(?:i|we)\s+(?:have|found)\s+(?:(?:just|only)\s+)?(?:a\s+)?(?P<singular>one|1|single)\s+'
    rf'(?:faulty|defective)\s+(?P<singular_fixture>{_LIGHT_MODIFIERS}{_LIGHT_NOUN})\b'
    rf'|\b(?:i|we)\s+(?:have|had|found)\s+a\s+(?:faulty|defective)\s+(?P<one_fixture>{_LIGHT_MODIFIERS}{_LIGHT_NOUN})\b'
    rf'\s*,?\s*(?:just|only)\s+(?P<one_only>one)\b(?:\s+of\s+(?:them|the\s+{_LIGHT_MODIFIERS}{_LIGHT_NOUN}))?'
    r'(?=\s*(?:[.!?;,。！？；，]|$))'
    rf'|(?<![\d零一二两三四五六七八九十百千万])(?<!\d[.,])(?P<chinese>{_CHINESE_NUMBER}){_CHINESE_LIGHT_FAILURE}', re.I)
_COUNT_RANGE = rf'{_NUMBER}\s*(?:or|to|[-–—])\s*{_NUMBER}'
_UNCERTAIN_COUNT = re.compile(
    rf'\b(?:{_COUNT_RANGE}|(?:maybe|perhaps|possibly|about|around|approximately|at least|at most|more than|up to|less than|not)\s+{_NUMBER})\b'
    rf'(?:\s+{_COUNTED_LIGHT}\b)?\s+(?:also\s+)?{_FAULT_PREDICATE}'
    rf'|\b(?:just|only)\s+{_COUNT_RANGE}\b'
    r"|\b(?:unsure|uncertain|not sure|don't know)\s+(?:exactly\s+)?how many\b"
    rf'|\b(?:several|some|many|multiple|a few|other|another)(?:\s+{_NUMBER})?'
    rf'(?:\s+{_COUNTED_LIGHT}\b)?\s+(?:also\s+)?{_FAULT_PREDICATE}'
    rf'|(?:{_CHINESE_NUMBER}\s*(?:至|到|或|[-–—])|约|至少|最多|可能有|并非|不是|没有)\s*'
    rf'{_CHINESE_NUMBER}{_CHINESE_LIGHT_FAILURE}', re.I)
_WITHDRAWN_FAULT = re.compile(
    r'\b(?:not|never)\s+(?:faulty|defective)\b|\b(?:thought|suspected)\b[^.!?]*\b(?:faulty|defective)\b'
    r'|\b(?:it|they|(?:the\s+)?lights?)\s+(?:(?:is|are)\s+)?(?:works?|working)\s+(?:now|again)\b'
    r'|\b(?:it|they|(?:the\s+)?lights?)\s+(?:now\s+works?|(?:is|are)\s+no longer\s+(?:faulty|defective))\b', re.I)
_QUOTED_TEXT = re.compile(r'"[^"\n]*"|“[^”]*”|`[^`]*`|(?<!\w)\x27[^\x27\n]+\x27')
_CHINESE_COUNTS = dict(zip('一二三四五六七八九十', range(1, 11)), 两=2)


def _reported_light_total(text: str) -> int | None:
    from agent.graph.service_flow import OBSERVATION_REQUEST_BOUNDARY, _symptom_quote

    text = ' '.join(_QUOTED_TEXT.sub('', text).replace('’', "'").split())
    clauses = re.split(r'(?<=[!?。！？;；])\s*|(?<=\.)(?!\d)\s*|,\s*(?=(?:can|could|would)\s+(?:you|i|we)\b)|'
                       + OBSERVATION_REQUEST_BOUNDARY, text, flags=re.I)
    counts = set()
    products = set()
    for clause in clauses:
        if not _symptom_quote(clause, [_EXPLICIT_LIGHT_COUNT.pattern, _UNCERTAIN_COUNT.pattern, _WITHDRAWN_FAULT.pattern]):
            continue
        if _UNCERTAIN_COUNT.search(clause) or _WITHDRAWN_FAULT.search(clause):
            return None
        matches = list(_EXPLICIT_LIGHT_COUNT.finditer(clause))
        if len(matches) != 1:
            return None
        match = matches[0]
        number = next(match[key] for key in ('count', 'singular', 'one_only', 'chinese') if match[key]).lower()
        if '十' in number:
            tens, units = number.split('十')
            count = 10 * _CHINESE_COUNTS.get(tens, 1) + _CHINESE_COUNTS.get(units, 0)
        else:
            count = (int(number) if number.isdecimal() else WORDS.index(number) + 1 if number in WORDS
                     else _CHINESE_COUNTS.get(number, 1))
        counts.add(count)
        fixture = match['fixture'] or match['singular_fixture'] or match['one_fixture'] or ''
        if product := _LIGHT_PRODUCT.search(fixture):
            name = product[0].lower().removesuffix('s')
            if name not in ('light', 'lamp', 'bulb', 'fixture'):
                products.add(name)
    return next(iter(counts)) if len(counts) == 1 and 0 not in counts and len(products) <= 1 else None


def reported_affected_light_count(text: str) -> int | None:
    """Return a current, unambiguous affected fixture count for one product and purchase."""
    from agent.graph.service_flow import current_customer_text

    text = current_customer_text(text)
    normalized = ' '.join(text.split())
    if _MULTIPLE_PURCHASES.search(normalized) or _MULTIPLE_LIGHT_PRODUCTS.search(normalized):
        return None
    return _reported_light_total(text)


def missing_light_evidence(query, media_present, *, order_verified=False):
    from agent.graph.diagnostic_followup import _claimed_media
    from agent.graph.service_flow import current_customer_text

    text = current_customer_text(query)
    if transformer_replacement_requested(text):
        return {}
    if not re.search(rf'\b{_LIGHT_NOUN}\b|灯具|盏(?:灯)?', text, re.I):
        return {}
    normalized = ' '.join(text.split())
    count = _reported_light_total(text) if not _MULTIPLE_LIGHT_PRODUCTS.search(normalized) else None
    fields = {}
    replaced = _REPLACED_LIGHTS.search(normalized)
    if count and order_verified and _MULTIPLE_PURCHASES.search(normalized):
        fields['affected lights by order'] = 'Of the lights that failed, how many came from the order we have on file?'
    elif not count and order_verified and replaced:
        fields['affected light count'] = (
            f'You mentioned replacing {replaced["count"]} lights from your last order. '
            'How many of those lights are affected now?')
    elif not count:
        fields['affected light count'] = 'How many lights are currently affected?'
    if not media_present and not _claimed_media(text):
        fields['fault photo or video'] = 'Could you share a photo or short video showing the issue?'
    return fields
