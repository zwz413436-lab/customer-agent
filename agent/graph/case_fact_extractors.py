"""Pure source extractors owned by the canonical case-fact writer, never pilot state."""

import json

import hashlib

from pathlib import Path

import re

import sqlite3

from .diagnostic_followup import _reported_actions

from .human_review import needs_manual_review

from .order_identifiers import extract_order_ids, subject_order_ids

from .service_flow import current_customer_text, observed_symptom_quote, remote_control_failure_quote

KIND = 'fault_slot_pilot'

_SUB_INTENT = {'replace': 'replace', 'return': 'return_item', 'refund': 'refund_money', 'fault_followup': None}

_PRODUCT = re.compile(r'\b(?:lights?|fixtures?|lamps?|bulbs?|spotlights?|transformers?|remote controls?|remotes?|photocells?|light sensors?|connectors?)\b|灯具?|变压器|遥控器|光感器', re.I)

_VAGUE = re.compile(r'\b(?:broken|defective|faulty|stopped working|not working|isn.t working|doesn.t work)\b|坏了|故障|不工作', re.I)

_VAGUE_ONLY = re.compile(
    r'^(?:(?:my|the|our|one)\s+)?(?:lights?|lamps?|bulbs?|fixtures?|transformers?|remotes?)\s+'
    r'(?:(?:is|are) (?:not working|broken|defective|faulty)|(?:does|do) not work|doesn.t work|stopped working)[.!。]?$',
    re.I,
)

_GOAL = {
    'replace': r'\b(?:please\s+|(?:could|can|would) you\s+|would it be possible for you to\s+)(?:please\s+)?(?:replace\b|(?:send|provide)\b[^.!?]{0,40}\b(?:replacements?|new (?:photocell|light sensor|remote control))\b)|\b(?:want|need|request|would like|can (?:i|we) get)\s+(?:a |an?other |the |two |\d+ )?replacements?\b|(?:请|能否|希望|想要|申请)(?:给我)?(?:补发|换货|换新)',
    'return': r'\b(?:(?:want|need|would like|wish) to|can (?:i|we))\s+return\b|(?:想|要|希望|申请|能否)退货',
    'refund': r'\b(?:want|need|request|would like|can (?:i|we) get)\s+(?:a |the |full |partial )?refund\b|\bplease\s+refund\b|(?:想要|申请|要求|能否)退款',
}

_REPLACEMENT_REQUEST = re.compile(
    r"\b(?:request(?: you process)?\s+(?:a\s+)?warranty replacement|request\s+(?:a\s+)?replacement\s+(?:transformer|photocell)"
    r"|would you be so kind to replace|possible to replace it|see if (?:i|we) can get (?:the |a )?replacement"
    r"|do you still send (?:a )?replacement|need to replace (?:one|a few|some) of (?:these|the) lights)\b", re.I,
)

_NON_REQUEST = re.compile(
    r"\b(?:not|never) (?:ask(?:ed)? for|request(?:ed)?|want(?:ed)?|need(?:ed)?)\b"
    r"|\b(?:manual|instructions?|website|previous (?:email|reply)) (?:says?|said|states?)\b", re.I,
)

_COMMERCIAL = re.compile(r'\b(?:buy|purchase|pay for)\s+(?:a |an |another |the )?replacement\b|购买.{0,12}(?:配件|替换)|\bunopened\b|未开封', re.I)

_CONDITIONAL = re.compile(r'\b(?:if(?!\s+(?:i|we) can get (?:the |a )?replacement)|unless|suppose|hypothetically)\b|如果|假如', re.I)
_NEGATED = re.compile(r'\b(?:never said|no longer need|do not want|don.t want)\b|不想|不需要', re.I)

_POLITE_QUALIFIER = re.compile(r'^if possible\b[,\s]*|\bif possible(?=\s*[.!?]?$)', re.I)
_TEMPORAL_EVENT = re.compile(
    r'\b(?:when\s+(?!(?:possible|convenient)\b|you can\s*[,!?.]?$)'
    r'|once\s+(?!(?:again|more|or twice|(?:a|per|each|every) (?:day|week|month|year))\b))'
    r'(?=\w[\w’-]*\s+\w)', re.I)
_FUTURE_TIME = re.compile(r'\b(?:next (?:year|month|week|time)|tomorrow|in the future)\b', re.I)
_OBSERVATION_END = re.compile(
    r'\b(?:failed|worked|stopped working|broke|went (?:out|dark)|burn(?:ed|t) out'
    r"|(?:(?:do|does|did) not|(?:don|doesn|didn)['’]t) (?:work|turn on|light up))\s*$", re.I)
_DIRECT_ACTION = re.compile(
    r'^(?:(?:please|kindly)\s+|(?:can|could|would) you\s+(?:(?:please|kindly)\s+)?'
    r"|(?:can|could|may) (?:i|we)\s+(?=return\b)|(?:(?:i(?: am|['’]m)|we(?: are|['’]re)) asking you"
    r'|(?:i|we) (?:ask you|(?:would like|want|need) (?:you|us)))\s+to\s+(?:(?:please|kindly)\s+)?)?'
    r'(?:send|replace|return|refund)\b', re.I)
_NON_AFFIRMATIVE_ACTION_PREFIX = re.compile(
    r"\b(?:not|never|no longer|(?:don|won|didn|can|couldn)['’]t|cannot)\s+"
    r'(?:(?:want|need|wish|ask)\s+(?:(?:you|us|them)\s+)?to\s+)?(?:(?:please|kindly)\s+)?$'
    r'|\b(?:asked|told|instructed|advised)\s+(?:(?:me|us|you|them)\s+)?to\s+(?:(?:please|kindly)\s+)?$',
    re.I)
_ATTRIBUTED = re.compile(
    r'\b(?:manual|instructions?|website|support|technician|you|he|she|they)\b[^.!?]{0,30}'
    r'\b(?:says?|said|wrote|told|states?)\b'
    # Advice can be background ("as you advised") or identify the product in
    # the customer's own statement. Attribute it only as the main predicate.
    r'|^(?:(?:the|a|my|our)\s+)?(?:support(?: technician)?|technician|you|he|she|they)\s+'
    r'(?:(?:has|have|had)\s+)?(?:(?:just|already|previously)\s+)?(?:asked|instructed|advised)\b'
    r"|\b(?:i|we)(?:\s+(?:was|were|(?:have|had) been)|['’]ve been)\s+"
    r'(?:told|asked|instructed|advised)\b'
    r"|\b(?:i|we)(?:\s+(?:have|had)|['’]ve)?\s+(?:heard|read)\b[^.!?;]*"
    r'\b(?:say|said|ask|asked|write|wrote|state|stated)\b', re.I)
_ACTIVE_INSTRUCTION = re.compile(
    r'\b(?:(?:the|a|my|our)\s+)?(?:support(?: technician)?|technician|you|he|she|they)\s+'
    r'(?:(?:has|have|had)\s+)?(?:(?:just|already|previously)\s+)?(?:asked|instructed|advised)\s+'
    r'(?:me|us|you|them)\s+to\s+', re.I)
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
_OWN_CLAUSE_START = re.compile(r'^(?:please|kindly|(?:can|could|would|may) (?:you|i|we)|i|we)\b', re.I)
_REPLACEMENT_WITHDRAWAL = re.compile(
    r"(?:(?:actually|to clarify|correction)[,:]?\s+)?"
    r"(?:(?:i|we) (?:do not|don['’]t|no longer) want you to|(?:please )?(?:do not|don['’]t)) replace "
    r"(?P<object>it|them|(?:my|our|the|this|these|those) (?:\w+ ){0,2}(?:sensors?|lights?|units?|fixtures?|remotes?|items?))"
    r"(?: any ?more)?[.!]?", re.I)
_REPLACEMENT_OBJECT = re.compile(r'\b(?:light sensors?|sensors?)\b|' + _PRODUCT.pattern, re.I)
_BEFORE_PURCHASE = re.compile(r"\b(?:before (?:i|we) (?:buy|purchase)|(?:have not|haven['’]t|never) "
                              r"(?:bought|purchased|ordered)|(?:considering|planning|thinking about) "
                              r"(?:buying|purchasing|ordering))\b", re.I)

_NEW_ISSUE = re.compile(r'\b(?:a different|another|second|new)\s+(?:item|order|product|problem|issue|lights?|transformer)\b|(?:另一个|另一款|另一笔|新的)(?:订单|问题|商品|灯具)',re.I)

_CORRECTION = re.compile(r'^(?:actually|to clarify|correction|sorry|only)\b|^(?:更正|实际|只有)',re.I)

_CHANGE_GOAL = re.compile(r'\b(?:instead|changed my mind)\b|改成|改为|改要',re.I)

_FAILURE = re.compile(r"\b(?:still\s+)?(?:not lighting|do not (?:turn on|work)|did not (?:light up|work)|doesn.t (?:turn on|work)|will not turn on|won.t turn on|still (?:dark|dead|broken|not working))\b|仍不亮|还是不亮|仍然不工作", re.I)

_RECOVERED = re.compile(r'\b(?:works? (?:again|now)|(?:now|working) (?:work(?:s|ing)?|again|now)|(?:is|are) working now|now turns? on)\b|恢复正常|现在能亮', re.I)

_LOOSE_CLIP = re.compile(
    r"\b(?:retaining clips?|lamp base clips?|clips?)\b.{0,45}\b(?:will not|won.t|cannot|can.t|do not)\b.{0,35}\b(?:hold|secure|fit)\b",
    re.I,
)

_SENSOR_FAULT = re.compile(
    r"\b(?:photocells?|light sensors?)\b.{0,30}\b(?:isn.t working|doesn.t work|not working)\b",
    re.I,
)

_ADDITIONAL_SYMPTOM = re.compile(
    r"\ball (?:of )?(?:the |my )?lights? worked except (?:for )?one\b"
    r"|\b(?:one of (?:the |my )?lights?|\d+ (?:of the )?lights?) (?:are off and )?(?:do(?:es)?n['’]?t|do(?:es)? not) (?:work|light up)\b"
    r"|\b(?:lights?|lamps?) no longer receive power\b"
    r"|\b(?:lights?|lamps?) (?:have|has|and they['’]ve) been flickering\b"
    r"|\b(?:it has |(?:the |my )?(?:transformer|photocell) has )stopped working\b"
    r"|\b(?:led|display|screen)\b[^.!?]{0,22}\b(?:burn[te]|burned) out\b"
    r"|\b(?:unit|transformer) (?:doesn['’]?t|does not) stay working\b"
    r"|\b(?:automatic )?light[- ]sensing function no longer operates reliably\b"
    r"|\b(?:piercing )?pins?\b[^.!?]{0,90}\b(?:is|are) bent\b",
    re.I,
)

_TRANSFORMER_COMPARISON = re.compile(
    r'\b(?:i|we) connected\b[^.!?]{0,110}\b(?:other|another|different)\b[^.!?]{0,55}\btransformers?\b'
    r'[^.!?]{0,100}(?:\.\s*|\s+and\s+)all (?:\d+ )?(?:led )?lights illuminated\b', re.I,
)

_TEST_INSTRUCTION = re.compile(r'\b(?:suggest testing|please test|kindly test)\b.{0,125}\bdirectly to the transformer\b', re.I)

_TEST_ANSWER = re.compile(
    r"\bi (?:have )?(?:tested|connected|coected)\b[^.!?]{0,95}(?:\bas you suggested\b|\b(?:all |each |the )?lights?\b[^.!?]{0,28}\b(?:to|on) (?:the )?transformer\b)",
    re.I,
)

_TEST_FAILURE = re.compile(r"\b(?:did not|didn['’]?t) light up\b|\b(?:lights?\s+(?:do not|don['’]?t) work)\b", re.I)

_TEST_BLOCKED = re.compile(
    r"\b(?:before (?:the |this )?test|(?:couldn['’]?t|could not|cannot|unable to) (?:connect|test)|(?:would not|wouldn['’]?t) fit)\b",
    re.I,
)

_ORDER_REQUEST = re.compile(r'\b(?:provide|share|send|confirm) (?:me |us )?(?:your|the) (?:amazon )?order (?:number|id)\b', re.I)

_TOTAL_REQUEST = re.compile(r'\b(?:let us know|provide|confirm|share) the total (?:quantity|number)\b', re.I)

_SEPARATE_PHOTOS = re.compile(r'\b(?:photos?|pictures?) for each (?:affected )?light\b', re.I)

_REMEDY_IN_SENT_MAIL = re.compile(r'\b(?:we will (?:send|arrange|help you)|we will (?:gladly|definitely) (?:send|arrange|help you))\b[^.!?]{0,45}\breplace(?:ments?| it)?\b', re.I)

_FINAL_ACTION = re.compile(r"\b(?:has been (?:shipped|refunded|sent)|was (?:already )?(?:shipped|refunded)|case (?:is )?closed|tracking number is)\b", re.I)

_PURCHASE_DOCUMENT = re.compile(r'\b(?:invoice|receipt|order (?:summary|details|total)|payment information)\b', re.I)

_DIRECT_ATTEMPT = re.compile(r'\b(?:i|we)\s+(?:have\s+)?(?:already\s+)?(?:tried|tested|connected)\b.{0,110}?\bdirectly\b.{0,45}?\b(?:transformer|power source)\b|(?:已|已经|我).{0,12}直连', re.I)

_MEDIA_NOTE = re.compile(r'^(?:(?:hi|hello|thanks|thank you)[,.!\s]+)?(?:please see|(?:i.ve|i have) attached|attached(?: is| are)?|here (?:is|are))?\s*(?:the |my |a )?(?:photo|photos|picture|pictures|video|videos)(?:\s+(?:is |are )?attached)?[.!\s]*$|^(?:已附|附件是|请看)(?:图|图片|照片|视频)[。！\s]*$', re.I)

_MEDIA_CLAIM = re.compile(r'\b(?:i (?:have )?attached|i.ve attached|attached (?:is|are))\b.{0,30}\b(?:photos?|pictures?|videos?)\b|已附(?:上)?(?:图片|照片|视频)',re.I)

_MEDIA_KIND = r'(?:videos?|photos?|pictures?)'

_MEDIA_LINK_REPLY = re.compile(
    rf'(?:here is (?:a |the )?link to (?:the |my |a )?{_MEDIA_KIND}'
    rf'|(?:here is (?:the |my )?)?{_MEDIA_KIND} link|(?:故障)?(?:视频|照片|图片)链接)'
    r'\s*[:：]?\s*https?://[^\s<>]+', re.I)

_EMBEDDED_VIDEO_LINK = re.compile(r'\[image:\s*video file\]\s*<?https?://[^\s<>]+>?', re.I)

_MEDIA_UNABLE_REPLY = re.compile(
    rf"(?:(?:i|we)\s+(?:cannot|can['’]t|could not|couldn['’]t|(?:am|are) unable to)\s+"
    rf'(?:upload|attach|send|provide|share)\s+(?:(?:a|any|the|my|our)\s+)?{_MEDIA_KIND}'
    r'|(?:我|我们)?(?:无法|不能|没办法)(?:上传|发送|提供)(?:视频|照片|图片))[.!。！]?', re.I)

_ORDER_GREETING = re.compile(r"(?i:hi|hello|dear)(?: [A-Z][A-Za-z'’-]*){0,3}[,!.]?")

_ORDER_SIGNOFF = re.compile(r'(?:thank you|thanks|best regards|kind regards|regards|sincerely)[,!.]?', re.I)

_ORDER_SIGNATURE = re.compile(r"[A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+){0,2}")

_ORDER_FORMAT_REQUEST = re.compile(r'\b(?:please|refund|return|cancel|replace|send|ship|order|stop)\b', re.I)

_SKU_ANSWER = re.compile(r'^(?:(?:the |my )?(?:model(?: number| no\.?)?|sku)\s*(?:is|[:：])?\s*)?'
                         r'((?=[A-Z0-9_-]*\d)[A-Z0-9]+(?:[-_][A-Z0-9]+)+)[.!]?$', re.I)

_TRANSFORMER_MODEL_QUESTION = 'Could you send the model number printed on the transformer label?'

_NUMBER_WORDS = ('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty').split()

_NUMBER = r'(\d{1,3}|' + '|'.join(_NUMBER_WORDS) + r')'

_TOTAL_ANSWER = re.compile(rf'total (?:number|quantity) of (?:pathway |path |spot )?(?:lights?|lamps?|bulbs?)\s*(?:is\s*|[:：]\s*)?{_NUMBER}[.!]?', re.I)

_QUANTITIES = {
    'affected': (
        rf'\b{_NUMBER}\s+(?:of\s+(?:(?:my|our|the)\s+)?(?:\w+\s+){{0,2}})?(?:lights?|lamps?|fixtures?|bulbs?)\s+'
        r'(?:(?:(?:will|do|does|did) not|don[\x27’]?t) (?:turn on|work)|(?:is|are) (?:faulty|broken|not working)|stopped working)',
        rf'\b(?:i|we) (?:bought|purchased|ordered) (?:(?:these|the|some) )?'
        r'(?:(?:led|outdoor|indoor|landscapes?|spot|path|pathway|low[- ]voltage) ){0,4}(?:lights?|lamps?|fixtures?|bulbs?)'
        r'(?: (?:last|this) (?:year|month|week))?\s*,?\s+and '
        rf'{_NUMBER} of them (?:have )?stopped working[.!。！]?$',
        r'(\d{1,3})\s*(?:盏|只|个)(?:灯)?(?:不亮|坏了|闪烁|不工作)',
    ),
    'purchased': (rf'\b(?:bought|purchased|ordered|of (?:my|our|the))\s+{_NUMBER}\s+(?:lights?|lamps?|fixtures?|bulbs?)\b', r'(?:买了|一共|总共|总计)\s*(\d{1,3})\s*(?:盏|只|个)(?:灯)?'),
    'requested': (rf'\b(?:send|replace|return|refund)\s+(?:me |us )?(?:the )?{_NUMBER}\s+(?:replacements?|lights?|lamps?|fixtures?|bulbs?)\b', r'(?:换|补发|退)\s*(\d{1,3})\s*(?:盏|只|个)(?:灯)?'),
}

_QUESTIONS = {
    'symptom': 'Could you tell us what the product is doing, such as whether it will not turn on or flickers?',
    'order': 'Could you share your order number so we can verify your purchase?',
    'product': 'Could you confirm which item in your order has the issue?',
    'affected_quantity': 'How many items are currently affected?',
    'media': 'Could you send a photo or short video showing the issue?',
}

def _fact(value, source, state='reported', **extra):
    return {'value': value, 'source_message_id': source, 'state': state, **extra}

def _customer_text(body):
    text = current_customer_text(body or '')
    return re.split(r'(?im)^\s*sent from my (?:mobile device|iphone|ipad|android)\s*$', text, maxsplit=1)[0].strip()

def customer_words(clause):
    """Use only words outside double quotes for interpreting the customer's request."""
    return _QUOTED.sub(' ', clause).strip()

def customer_request_words(clause):
    """Exclude actions governed by another speaker, keeping the source text intact."""
    words = customer_words(clause)
    for instruction in reversed(list(_ACTIVE_INSTRUCTION.finditer(words))):
        end = len(words)
        for boundary in re.finditer(r'(?:[,，]\s*|\s+)(?:and\b(?!\s+(?:please|kindly)\b)\s+|(?:but|however)\b[,\s]*)'
                                    r'|[,，]\s*',
                                    words[instruction.end():], re.I):
            after = instruction.end() + boundary.end()
            if _starts_own_clause(words[after:]):
                end = instruction.end() + boundary.start()
                break
        # Keep both an earlier request with a relative instruction and a later
        # independent customer subject. "And please" can still be instructed.
        words = words[:instruction.start()] + ' ' * (end - instruction.start()) + words[end:]
    return words

def requests_direct_action(words):
    return bool(_DIRECT_ACTION.match(_POLITE_QUALIFIER.sub('', customer_request_words(words)).strip()))

def _pending_events(words):
    """Yield temporal clauses that can govern the request, outside past observations."""
    events = list(_TEMPORAL_EVENT.finditer(words))
    start = 0
    for index, event in enumerate(events):
        end = events[index + 1].start() if index + 1 < len(events) else len(words)
        preceding = words[start:event.start()]
        following = words[event.end():end].split(',', 1)[0].split('，', 1)[0]
        start = event.end()
        if _FUTURE_TIME.search(following) or not _OBSERVATION_END.search(preceding):
            yield following

def is_current_clause(clause):
    """Recognize a current clause without changing its evidence text."""
    # Remove the qualifier only from the matching view. Evidence retains the customer's wording.
    words = customer_words(clause)
    if not re.search(r'\w', words) or re.search(r'["“”]', words):
        return False
    request = _POLITE_QUALIFIER.sub('', words).strip()
    events = tuple(_pending_events(request))
    if (_ATTRIBUTED.search(request) or _CONDITIONAL.search(request) or _NEGATED.search(request)
            or _REPLACEMENT_WITHDRAWAL.fullmatch(request)
            or any(_FUTURE_TIME.search(event) for event in events)):
        return False
    if request != words:
        direct = re.sub(r'^(?:i|we)\s+(?:(?:would like|want|need) to\s+)?', '', request, flags=re.I)
        return bool(not events and not _NON_REQUEST.search(request) and
                    (requests_direct_action(request) or re.match(_GOAL['replace'], direct, re.I)
                     or _REPLACEMENT_REQUEST.match(direct)))
    return not (events and (requests_direct_action(request) or _REPLACEMENT_REQUEST.search(request)
                            or any(re.search(pattern, request, re.I) for pattern in _GOAL.values())))

def _replacement_object(text):
    match = _REPLACEMENT_OBJECT.search(text)
    if not match:
        return ''
    name = match[0].lower().rstrip('s')
    return 'sensor' if name == 'light sensor' else name

def _apply_replacement_withdrawals(clauses, prior_object):
    """Apply a direct refusal only to matching earlier requests in this scoped conversation."""
    active = {}
    removed = set()
    decline = None
    reference = _replacement_object(prior_object)
    for index, clause in enumerate(clauses):
        if withdrawal := _REPLACEMENT_WITHDRAWAL.fullmatch(clause):
            target = _replacement_object(withdrawal['object']) or reference
            matching = [i for i, item in active.items() if not target or _same_product_type(item, target)]
            for i in matching:
                removed.add(i)
                del active[i]
            removed.add(index)
            if matching or not reference or not target or _same_product_type(reference, target):
                decline = index
        elif _goal([clause]) == 'replace':
            action = re.search(r'\b(?:replace(?:ments?)?|send|provide)\b', clause, re.I)
            target = _replacement_object(clause[action.end():]) if action else ''
            reference = target or reference
            active[index] = reference
            decline = None
        elif symptom := _symptom([clause]):
            reference = _replacement_object(symptom) or reference
    if not active and decline is not None:
        removed.discard(decline)
    return [clause for index, clause in enumerate(clauses) if index not in removed]

def _starts_own_clause(text):
    words = customer_words(re.split(r'[.!?。！？;；]', text, maxsplit=1)[0])
    # A first-person subject may relay someone else's words or make its own request.
    return bool(_OWN_CLAUSE_START.match(words) and not _ATTRIBUTED.search(words))

def _source_sentences(text):
    # Keep punctuation inside quoted speech with its speaker, including across quoted sentences.
    start = 0
    for token in re.finditer(r'"[^"]*"|“[^”]*”|(?:[,，]\s*|\s+)(?:but|however)\b[,\s]*|[.!?。！？;；]', text, re.I):
        if token.start() < start:
            continue
        value = token[0]
        if value[0] in '"“':
            introduction = customer_words(text[start:token.start()])
            continuation = re.match(r'(?:\s*[,，]\s*(?:(?:but|and|however)\b[,\s]*)?|\s+(?:but|and|however)\b[,\s]*)',
                                    text[token.end():], re.I)
            if continuation and _ATTRIBUTED.search(introduction) and not _CONDITIONAL.search(introduction):
                after = token.end() + continuation.end()
                if _starts_own_clause(text[after:]):
                    yield text[start:token.end()].strip()
                    start = after
                continue
            if value[-2] not in '.!?。！？':
                continue
        elif value[0] in ',，' or value[0].isspace():
            introduction = customer_words(text[start:token.start()])
            if (_ATTRIBUTED.search(introduction) and not _CONDITIONAL.search(introduction)
                    and _starts_own_clause(text[token.end():])):
                yield text[start:token.start()].strip()
                start = token.end()
            continue
        end = token.start() if value in (';', '；') else token.end()
        yield text[start:end].strip()
        start = token.end()
    if start < len(text):
        yield text[start:].strip()

def _clauses(text, *, prior_object=''):
    from .return_intake import current_case_choice
    clauses = []
    sentences = list(_source_sentences(' '.join(text.split())))
    customer_context = ' '.join(customer_words(s) for s in sentences if not _ATTRIBUTED.search(customer_words(s)))
    has_withdrawal = False
    for sentence in sentences:
        if _REPLACEMENT_WITHDRAWAL.fullmatch(sentence):
            has_withdrawal = True
            clauses.append(sentence)
            continue
        parts = re.split(r'\s+(?=Would you be so kind to replace)|(?<!if possible)[,，]\s*'
                         r'(?=(?:can|could|would) you (?:please |help|replace\b)|please replace\b|请问|能帮)',
                         sentence, flags=re.I)
        for index, part in enumerate(map(str.strip, parts)):
            # Retain a preceding observation, but never detach a request from its condition or speaker.
            preceding = re.split(r'[,，]', part)[-1].strip()
            if index < len(parts) - 1 and (
                    _CONDITIONAL.search(part) or _TEMPORAL_EVENT.match(preceding) or _ATTRIBUTED.search(part)):
                break
            if not part or not is_current_clause(part):
                continue
            if _POLITE_QUALIFIER.search(part) and (
                    _BEFORE_PURCHASE.search(customer_context) or current_case_choice(customer_context) in ('declined', 'on_hold')):
                continue
            clauses.append(part)
    return _apply_replacement_withdrawals(clauses, prior_object) if has_withdrawal else clauses

def _goal(clauses):
    from .return_intake import current_exchange_request, current_case_choice
    clauses = [customer_request_words(c) for c in clauses]
    if (choice := current_case_choice(' '.join(clauses))) in ('declined', 'on_hold'):
        return choice
    if any(_REPLACEMENT_WITHDRAWAL.fullmatch(c) for c in clauses):
        return choice if choice in ('refund', 'return') else 'declined'
    if any(_COMMERCIAL.search(clause) for clause in clauses):
        return ''
    clauses = [clause for clause in clauses if not _NON_REQUEST.search(clause)]
    exchange = current_exchange_request(' '.join(clauses))
    replacement = bool(exchange) or any(_REPLACEMENT_REQUEST.search(clause) or re.search(_GOAL['replace'], clause, re.I) for clause in clauses)
    matches = ['replace'] if replacement else []
    for goal in ('return', 'refund'):
        if any(re.search(_GOAL[goal], c, re.I) and not (goal == 'return' and exchange and c.strip() == exchange['quote']) and not (
                replacement and goal == 'return' and re.match(r'^or do i need to return\b', c, re.I)) for c in clauses):
            matches.append(goal)
    return matches[0] if len(matches)==1 else ''

def _symptom(clauses):
    comparison = _TRANSFORMER_COMPARISON.search(' '.join(clauses))
    if comparison and any(re.search(r'\btransformer\b[^.!?]{0,40}\b(?:is|must be) (?:apparently )?the problem\b', c, re.I)
                          for c in clauses):
        return comparison[0]
    for clause in clauses:
        if _VAGUE_ONLY.fullmatch(clause):
            continue
        observation = re.split(r'\s*(?:[-–—]\s*possible to replace|and (?:i|l) want to see if)', clause,
                               maxsplit=1, flags=re.I)[0]
        quote = observed_symptom_quote(observation) or remote_control_failure_quote(observation)
        if quote:
            return quote
        if '?' not in observation and '？' not in observation:
            if _LOOSE_CLIP.search(observation) or _SENSOR_FAULT.search(observation):
                return observation
            if detail := _ADDITIONAL_SYMPTOM.search(observation):
                return detail[0]
    return ''

def _case_product(text, symptom):
    return _PRODUCT.search(symptom) or _PRODUCT.search(text)

def _same_product_type(first, second):
    light_names = {'light', 'spotlight', 'lamp', 'bulb', 'fixture'}
    first, second = first.casefold().rstrip('s'), second.casefold().rstrip('s')
    return first == second or {first, second} <= light_names

def requested_quantity_matches(pattern, clause):
    """A current request can also mention an action it refuses or recalls."""
    clause = customer_request_words(clause)
    for match in re.finditer(pattern, clause, re.I):
        if not _NON_AFFIRMATIVE_ACTION_PREFIX.search(clause[:match.start()]):
            yield match

def _counts(clauses, source, *, requested_clauses=None):
    counts = {}
    for key, patterns in _QUANTITIES.items():
        found = {}
        sources = requested_clauses if key == 'requested' and requested_clauses is not None else clauses
        for clause in sources:
            for pattern in patterns:
                matches = requested_quantity_matches(pattern, clause) if key == 'requested' else re.finditer(pattern, clause, re.I)
                for match in matches:
                    number = match[1].lower()
                    value = int(number) if number.isdigit() else _NUMBER_WORDS.index(number)
                    found.setdefault(value, match[0])
        if len(found)==1:
            value, quote = next(iter(found.items()))
            counts[key] = _fact(value, source, unit='piece', quote=quote)
    return counts

def _checks(clauses, source):
    results = {}
    for position, clause in enumerate(clauses):
        if '?' in clause or '？' in clause:
            continue
        direct = _DIRECT_ATTEMPT.search(clause)
        actions = _reported_actions(clause)
        if direct:
            actions = [*actions, {'kind':'direct_connection', 'quote':clause}]
        for check in actions:
            following = clauses[position+1] if position+1<len(clauses) else ''
            if not re.match(r'^(?:it|they|the (?:lights?|unit|transformer)|still)\b',following,re.I):
                following = ''
            result = 'still_failing' if _FAILURE.search(clause+' '+following) else 'unknown'
            results[check['kind']] = _fact({'action':check['kind'], 'result':result}, source,
                                         quote=check['quote'][:360])
    if comparison := _TRANSFORMER_COMPARISON.search(' '.join(clauses)):
        action = 'transformer_comparison'
        results[action] = _fact({'action':action, 'result':'lights_work_with_alternate'}, source,
                                quote=comparison[0][:360])
    return list(results.values())

def _present_media(db, mid):
    return db.execute("""SELECT 1 FROM attachments WHERE email_id=?
        AND (lower(mime_type) LIKE 'image/%' OR lower(mime_type) LIKE 'video/%') LIMIT 1""", (mid,)).fetchone() is not None

def _receipt_item(db, state, expected_orders):
    """Match the current attachment to one active, synchronized item in this conversation."""
    try:
        docs = db.execute('''SELECT id,storage_path FROM attachments WHERE email_id=?
            AND lower(trim(mime_type))='application/pdf' LIMIT 2''', (state['message_id'],)).fetchall()
        if len(docs) != 1 or not docs[0]['storage_path']:
            return None
        path = Path(docs[0]['storage_path'])
        if path.stat().st_size > 8 * 1024 * 1024:
            return None
        import pymupdf
        with pymupdf.open(path) as pdf:
            if not pdf.is_pdf or pdf.needs_pass or not 1 <= pdf.page_count <= 8:
                return None
            receipt = '\n'.join(page.get_text(sort=True) for page in pdf)
        orders = extract_order_ids(receipt)
        if len(orders) != 1 or not _PURCHASE_DOCUMENT.search(receipt) or expected_orders - set(orders):
            return None
        order = orders[0]
        items = db.execute('''SELECT i.id,i.sku FROM order_item i JOIN order_item_sync s
            ON s.conversation_id=i.conversation_id AND s.order_id=i.order_id
            WHERE i.conversation_id=? AND i.order_id=? AND i.active=1
            AND s.status='ok' AND s.item_count=1 LIMIT 2''', (state['conversation_id'], order)).fetchall()
    except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error):
        return None
    if len(items) != 1 or not (sku := (items[0]['sku'] or '').strip()):
        return None
    item = {'item_id': str(items[0]['id']), 'sku': sku, 'order_id': order}
    context = state.get('service_order_context')
    if context:
        selected = context.get('selected_item') or {}
        if context.get('status') != 'found' or any(str(selected.get(key)) != value for key, value in item.items()):
            return None
    return docs[0]['id'], item

def _order_only(text, orders):
    if len(orders)!=1:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines)>1 and _ORDER_GREETING.fullmatch(lines[0]) and not _ORDER_FORMAT_REQUEST.search(lines[0]):
        lines.pop(0)
    if (len(lines)>2 and _ORDER_SIGNOFF.fullmatch(lines[-2])
            and _ORDER_SIGNATURE.fullmatch(lines[-1]) and not _ORDER_FORMAT_REQUEST.search(lines[-1])):
        lines.pop()
    if len(lines)>1 and _ORDER_SIGNOFF.fullmatch(lines[-1]):
        lines.pop()
    return len(lines)==1 and bool(re.fullmatch(
        r'(?:(?:my |the )?(?:(?:amazon|walmart|shopify|ebay)\s+)?order(?: number| id)?\s*(?:is\s*)?[:#]?\s*)?'
        + re.escape(orders[0]) + r'[. !]*', lines[0], re.I))

def _without_media_links(text):
    return _EMBEDDED_VIDEO_LINK.sub('', _MEDIA_LINK_REPLY.sub('', text))

def media_link_order_tokens(text):
    """Identify numeric URL fragments that must not be sent to order lookup."""
    return sorted(set(extract_order_ids(text)) - set(extract_order_ids(_without_media_links(text))))

def _object(state, prior, orders, product, mid, inherited):
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    catalog = state.get('service_product_context') or {}
    old = prior.get('object') or {}
    old_order = (old.get('order') or {}).get('value')
    old_item = (old.get('item') or {}).get('value') or {}
    if len(orders)>1 or (old_order and orders and old_order not in orders):
        return None
    order = orders[0] if orders else old_order
    selected = context.get('status')=='found' and item.get('sku') and item.get('item_id')
    if selected and ((order and order!=item.get('order_id')) or
                     (old_item and str(item['item_id'])!=old_item.get('item_id')) or
                     (catalog.get('status')=='found' and catalog.get('sku') and catalog['sku']!=item['sku'])):
        return None
    if inherited and (catalog.get('status')=='found' and old_item.get('sku') and catalog.get('sku')!=old_item['sku']):
        return None
    result = dict(old)
    if product:
        result['product'] = _fact(product[0],mid)
    if order:
        order_source = mid if orders else old['order']['source_message_id']
        result['order'] = _fact(order,order_source,'verified' if selected else 'reported',
                                **({'verified_in_message_id':mid} if selected else {}))
    context_order = item.get('order_id')
    selected_in_current_context = context_order and set(state.get('order_ids') or []) == {context_order}
    if selected and (order or selected_in_current_context):
        result['item'] = _fact({'item_id':str(item['item_id']), 'sku':item['sku']},mid,'verified')
    elif 'item' in result:
        # Preserve the historical identity, but the current action needs a fresh verified binding.
        result['item'] = {**result['item'], 'state':'previously_verified'}
    if catalog.get('status')=='found' and catalog.get('sku'):
        result['catalog_product'] = _fact(catalog['sku'],mid,'verified')
    return result

def _current_receipt_observation(db, state):
    """Read one asserted current purchase document, without borrowing synced facts."""
    text = _customer_text(state.get('body_text'))
    # A document can be present while explicitly described as unrelated, or
    # merely quoted as an example of what support requested. Only the current
    # affirmative purchase-document assertion supplies a lookup identifier.
    excluded = re.search(
        r'\b(?:example|sample|template|unrelated|for reference|reference only|'
        r'not (?:my|our) (?:order|purchase|receipt|invoice)|'
        r'(?:someone|somebody) else[’\']?s|another person[’\']?s|different order|'
        r'(?:did not|didn.t|have not|haven.t) attach)\b', text, re.I)
    document = r'(?:(?:amazon|walmart|shopify|ebay)\s+)?(?:receipt|invoice)'
    assertion = (
        r'(?:attached\s+(?:is|are)\s+(?:(?:a |the )?copy of\s+)?(?:my|our)\s+' + document
        + r'|(?:my|our)\s+' + document + r'\s+(?:is|are)\s+attached'
        + r'|(?:i|we)\s+(?:have\s+)?attached\s+(?:my|our|the)\s+' + document
        + r'|(?:please\s+)?see\s+the\s+invoice\s+below)'
        + r'(?:\s+(?:with\s+(?:(?:the|my|our)\s+)?order (?:number|id)'
        r'|which includes\s+(?:the\s+)?order (?:number|id)|for this purchase|as (?:you (?:asked|requested)|requested)))?')
    # Match an entire current statement, never an attributed or quoted substring.
    # Unsupported prose remains with the existing collection/review owner.
    asserted = any(re.fullmatch(assertion, clause.strip(), re.I)
                   for clause in re.split(r'[.!?。！？\r\n]+', text))
    if excluded or not asserted:
        return None
    try:
        current = db.execute('''SELECT direction,body_text,subject FROM emails
            WHERE conversation_id=? AND message_id=?''',
            (state.get('conversation_id'), state.get('message_id'))).fetchone()
        if (not current or current['direction'] != '收' or _customer_text(current['body_text']) != text
                or (current['subject'] or '') != (state.get('subject') or '')):
            return None
        docs = db.execute('''SELECT id,storage_path FROM attachments WHERE email_id=?
            AND lower(trim(mime_type))='application/pdf' LIMIT 2''', (state['message_id'],)).fetchall()
        if len(docs) != 1 or not docs[0]['storage_path']:
            return None
        path = Path(docs[0]['storage_path'])
        if path.stat().st_size > 8 * 1024 * 1024:
            return None
        data = path.read_bytes()
        if len(data) > 8 * 1024 * 1024:
            return None
        import pymupdf
        with pymupdf.open(stream=data, filetype='pdf') as pdf:
            if not pdf.is_pdf or pdf.needs_pass or not 1 <= pdf.page_count <= 8:
                return None
            receipt = '\n'.join(page.get_text(sort=True) for page in pdf)
        orders = extract_order_ids(receipt)
        expected = set(extract_order_ids(text)) | set(subject_order_ids(state.get('subject')))
        if len(orders) != 1 or not _PURCHASE_DOCUMENT.search(receipt) or expected - set(orders):
            return None
        return {'order_id': orders[0], 'attachment_id': docs[0]['id'],
                'source_message_id': state['message_id'], 'file_sha256': hashlib.sha256(data).hexdigest(),
                'verification': 'document_reported_not_order_verified'}
    except (ImportError, OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError):
        return None
