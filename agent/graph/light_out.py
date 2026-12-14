"""Approved low-voltage light troubleshooting and replacement intake."""
import re
import sqlite3

from .business_policy import known_orders
from .light_out_templates import REPLIES
from .service_flow import current_customer_text, current_manual_review_quote, OBSERVATION_REQUEST_BOUNDARY

KIND = 'approved_light_out'
NIGHT_MODE_ENABLED = False
DARK = (r"(?:dark|dead|out\b|off\b|not (?:working|lighting|turning on)|no longer work\w*|"
        r"stopped working|(?:won't|don't|doesn't|didn't|will not|do not|did not|does not|cannot|fails? to) "
        r"(?:work|light|illuminate|turn on|come on)|不亮|全黑|不工作|坏了)")
LIGHT = r"(?:\blights?\b|\blamps?\b|\bbulbs?\b|灯)"
WORDS = 'one two three four five six seven eight nine ten eleven twelve'.split()
COUNT = r'(?:\d+|' + '|'.join(WORDS) + ')'
MAX_DIAGNOSTIC_TURNS = 2
DIAGNOSTIC_KEYS = ('direct', 'swap', 'zone_test', 'all_dark', 'wiring',
                   'single_test', 'all_dark_power', 'all_dark_result', 'direct_result', 'clarify')
LIGHT_FAULT = (
    r"(?:(?:do(?:es)?|did)(?: not|n'?t)\s+(?:work|light|turn on|come on|illuminate)"
    r"|(?:will not|won't|cannot|can't)\s+(?:work|light|turn on|come on|illuminate)"
    r"|(?:is|stays?|remains?)\s+(?:completely\s+)?(?:dark|dead|off|not working)"
    r"|(?:isn't|is not)\s+(?:working|lighting(?: up)?)"
    r"|(?:has\s+)?(?:stopped|quit)\s+working|no longer\s+(?:works?|lights? up)"
    r"|failed\s+to\s+(?:light|turn on))"
)
LIGHT_FAULT_GAP = r"(?:(?!\b(?:transformers?|zones?|sensors?|remotes?|controllers?)\b|变压器|区域|传感器|[.!?;。！？；]).){0,40}?"


def single_light_failure(text):
    """Attribute a reported failure to one fixture within a kit."""
    subject = (r"\b(?:only\s+)?(?:a\s+)?(?:one|1|single)\s+"
               r"(?:(?:of|out of)\s+(?:(?:the|my|our)\s+)?(?:"+COUNT+r"\s+)?)?"
               r"(?:(?:landscape|pathway|path|outdoor|led|low.voltage)\s+){0,3}"
               r"(?:lights?|lamps?|bulbs?|fixtures?)\b")
    if re.search(subject+LIGHT_FAULT_GAP+LIGHT_FAULT,text,re.I):
        return True
    if re.search(r'(?:其中|只有|有)?(?:一|1)(?:盏|个)(?:灯具|灯泡|灯)?'
                 +LIGHT_FAULT_GAP+r'(?:不亮|没亮|不工作|坏了)',text):
        return True
    plural_lights = re.search(r'\b(?:lights|lamps|bulbs|fixtures)\b',text,re.I)
    other_plural_parts = re.search(r'\b(?:transformers|zones|sensors|remotes|controllers)\b',text,re.I)
    return bool(plural_lights and not other_plural_parts and re.search(
        r'\b(?:one|1)\s+of them\b'+LIGHT_FAULT_GAP+LIGHT_FAULT,text,re.I))


def _prior_rows(state, db=None):
    """Immediate sent instruction and preceding facts in the same conversation."""
    if not state.get('conversation_id') or not state.get('message_id'):
        return []
    from app.db import get_db
    from .return_intake import _mail_time
    try:
        rows = (db or get_db()).execute("""SELECT rowid, message_id, email_time, direction,
            send_status, order_ids, body_text FROM emails WHERE conversation_id=?""",
            (state['conversation_id'],)).fetchall()
    except sqlite3.OperationalError:
        return []
    current = next((r for r in rows if r['message_id'] == state['message_id']), None)
    if not current or not _mail_time(current['email_time']):
        return []
    orders = set(known_orders(state))
    prior = []
    dated = [(t, r['rowid'], r) for r in rows if (t := _mail_time(r['email_time']))]
    for t, _, row in sorted(dated, reverse=True):
        if not t or (t, row['rowid']) >= (_mail_time(current['email_time']), current['rowid']):
            continue
        ids = set(re.findall(r'[\w-]+', row['order_ids'] or ''))
        if ids and orders and not ids.issubset(orders):
            break
        if row['direction'] == '收' or (row['direction'] == '发' and row['send_status'] in (None, '', '已发送', 'sent')):
            prior.append(row)
    return prior


def _history(state):
    return [(r['direction'],current_customer_text(r['body_text'] or '')) for r in _prior_rows(state)]


def diagnostic_turns(history):
    """Count delivered instructions in the current light-flow episode."""
    count = 0
    for direction, body in history:  # Newest first; _prior_rows excludes unsent drafts.
        if direction != '发':
            continue
        text = _text(body)
        if any(_text(REPLIES[k]) in text for k in ('resolved', 'replacement', 'shipping_received')):
            break
        if any(_text(REPLIES[k]) in text for k in DIAGNOSTIC_KEYS):
            count += 1
    return count


def previous_order(db, state):
    """Carry the order only across a delivered light-flow question and its answer."""
    prior = _prior_rows(state, db)
    sent = next((r for r in prior if r['direction'] == '发'), None)
    if not sent or not any(_text(reply) in _text(sent['body_text'] or '') for reply in REPLIES.values()):
        return ''
    body = current_customer_text(state.get('body_text') or '')
    conversation = [(r['direction'],current_customer_text(r['body_text'] or '')) for r in prior]
    if not (_continuation(_text(body), conversation) or
            (_text(REPLIES['replacement']) in _text(sent['body_text'] or '') and complete_shipping(body)) or
            (_text(REPLIES['clarify']) in _text(sent['body_text'] or '') and _observed(body))):
        return ''
    for row in prior:
        body = current_customer_text(row['body_text'] or '')
        if row['direction'] == '发' and not any(_text(reply) in _text(body) for reply in REPLIES.values()):
            break
        ids = known_orders({'body_text':body,'order_ids':re.findall(r'[\w-]+',row['order_ids'] or '')})
        if ids:
            return ids[0] if len(ids) == 1 else ''
    return ''


def _text(body):
    return ' '.join(body.lower().replace('’', "'").split())


def _observed(body):
    t = _text(body)
    def has(pattern):
        return re.search(pattern, t)
    from agent.rag.template_applicability import observed_facts
    from .fault_intake import _light_comparison
    if has(r"\b(?:if|suppose|what if)\b|如果|假如"):
        # Only assertions can establish a defect.
        t = ' '.join(c for c in re.split(r'[.!?。！？]|'+OBSERVATION_REQUEST_BOUNDARY, t) if not re.search(r'\bif\b|suppose|如果|假如', c))
    if not t:
        return ''
    facts = observed_facts(t)
    from .light_diagnostic_facts import isolated_light_fault_quote
    if isolated_light_fault_quote(body) and has(DARK) and has(LIGHT):
        return 'replacement'
    if NIGHT_MODE_ENABLED and (
            has(r'manual(?:ly)?(?: on| mode)? (?:works|turns? on|lights? up)|(?:works?|turns? on) (?:in manual|manually)|(?:can|able to) only turn.{0,50}manually|手动.{0,6}(?:能亮|正常)')
            and has(r'night|automatic|\bauto\b|photo.?cell|dusk|夜间|自动') and has(DARK+r'|not at night|never come on|(?:will not|won.t|cannot) schedule')):
        return 'night'
    checks_passed_except_one = (
        has(r'\b(?:i|we)\s+(?:have\s+)?(?:checked|tested|inspected)\b')
        and has(r'\b(?:power\s+)?load\b') and has(r'\btransformer\b') and has(r'\bwiring\b')
        and has(r'\ball\s+(?:of them\s+)?(?:work|are working|check out)\b.{0,30}\b(?:but|except(?: for)?)\s+one\b')
    )
    voltage_is_normal = has(
        r'\b(?:voltage|reading|meter)\b.{0,30}\b(?:normal|correct)\b|'
        r'\b(?:normal|correct)\b.{0,20}\b(?:voltage|reading)\b|(?:电压|读数).{0,12}(?:正常|正常范围)'
    ) and not has(r'\b(?:not|never|isn.t|is not)\b.{0,20}\b(?:normal|correct)\b|(?:不正常|异常)')
    if checks_passed_except_one or (
            'voltage_measured' in facts and voltage_is_normal and has(DARK) and has(LIGHT)):
        return 'replacement'
    if has(r'\btransformer\b') and has(r'\b(?:overload|blinking red|red blinking)\b') and has(DARK):
        return 'all_dark'
    if has(r'\btransformer\b') and has(r'none of the.{0,20}settings work|not turn on and off with any setting'):
        return 'all_dark'
    if ('transformer_fault_isolated' in facts or
            (has(r'swapped|switched.{0,15}wires|换线|对调') and has(r'(?:same|original) (?:output|zone|location).{0,22}'+DARK+r'|原.{0,5}区.{0,8}不亮'))):
        return 'zone_test'
    if 'dual_one_zone_dark' in facts or has(r'(?:only )?one (?:zone|area).{0,20}'+DARK+r'|一个区.{0,6}不亮'):
        return 'swap'
    spare = r'(?:spare|replacement light|new (?:one|light)|备用灯|新灯)'
    if (_light_comparison(t) or
        (has(r'same (?:location|spot|position|connector)|同一位置|同一接头|原位置')
         and not has(r"(?:doesn't|does not|never|didn't|did not) (?:work|turn on|light up)")
         and has(spare+r'(?: (?:light|one|does|also|now|still|immediately|actually))* (?:works?\b|lights? up|turns? on)|'
                 +spare+r'.{0,50}same (?:location|spot|position|connector).{0,20}(?:it works|it lights up)|(?:备用灯|新灯)(?:就|可以|能|工作)*(?:亮|正常)'))):
        return 'replacement'
    if has(DARK) and has(r'\b(?:dim|very faint|10% of the normal light)\b|很暗|明显变暗') and has(LIGHT+'|盏'):
        return 'replacement'
    if (has(r'all (?:of )?(?:my |the )?(?:'+COUNT+r' )?lights?\b.{0,36}'+DARK+r'|none of (?:my |the )?lights? (?:turn on|work|light up)|no lights (?:work|turn on)|所有灯.{0,6}不亮|全部.{0,4}不亮')
            and not has(r'zone|same (?:line|run)|同一条')):
        return 'all_dark'
    if single_light_failure(t):
        return 'direct'
    symptom_text = re.sub(r'\bout of\s+'+COUNT+r'\b','',t)
    if re.search(DARK+r'|light go out|不亮',symptom_text) and (
            has(r'(?:\bone\b|\b1\b|single|only|other lights|(?:others|the rest) (?:still )?(?:work|light up)|same (?:line|run|location|circuit)|一盏|同一条|其他灯正常|原位置|那个位置)')
            and has(LIGHT+'|'+spare) and not (
                has(r'\btransformer\b') and not has(
                    r'\b(?:lights?|lamps?|bulbs?|fixtures?)\b'+LIGHT_FAULT_GAP+LIGHT_FAULT))):
        return 'direct'
    if re.fullmatch(r"(?:(?:my|the|our|these) )?lights? (?:are |is )?"+DARK+r"[.! ]*|(?:我(?:的|家))?灯(?:具)?不亮(?:了)?[。！ ]*", t):
        return 'direct'
    return ''


def _continuation(t, prior):
    t = ' '.join(c for c in re.split(r'(?<=[.!?。！？])\s+',t)
                 if not re.search(r'[?？]|\b(?:if|suppose|whether)\b|如果|假如',c))
    sent = next((_text(body) for direction, body in prior if direction == '发'), '')
    def previous(key):
        if key == 'all_dark' and any(_text(REPLIES[k]) in sent for k in ('all_dark_power','all_dark_result')):
            return True
        if key == 'direct' and _text(REPLIES['direct_result']) in sent:
            return True
        return bool(sent and _text(REPLIES[key]) in sent)
    if re.search(r'\b(?:sv\d{4,}|\d{3}-\d{7}-\d{7}|test-[\w-]+)\b', t) and not _observed(t):
        if any(previous(k) for k in ('order','direct','all_dark')):
            return next((_observed(b) for d,b in prior if d=='收' and _observed(b)), '')
    if previous('all_dark') and re.search(r'\b(?:will|going to)\b.{0,35}(?:convert|change|retry)|will convert',t):
        return 'await_test'
    if re.search(r"\b(?:if|suppose|whether)\b|[?？]|如果|假如|没有.{0,8}(?:测试|试过)|\b(?:not|never|haven't|didn't|have not|did not)\b.{0,20}\b(?:test|tested|try|tried|connect|connected)\b", t):
        return ''
    if previous('clarify'):
        if re.fullmatch(r'(?:all(?: of them| of the lights)?|none (?:work|light up)|全部|所有灯)(?:[, .!。].*)?', t):
            return 'all_dark'
        if re.search(r'^(?:(?:just|only) )?(?:'+COUNT+r'|several)(?:\s+(?:lights?|bulbs?|of them)|[,.! ]|$)|只有一盏|同一条线', t):
            return 'direct'
        return _observed(t)
    if previous('night'):
        if re.search(r'\b(?:repurchase|buy a new|purchase (?:the|a) replacement)\b', t):
            return 'repurchase'
        if re.search(r"\b(?:not|never|don't|wouldn't|if|whether)\b|[?？]", t):
            return ''
        if re.fullmatch(r'yes(?:,? please)?[.! ]*', t) or re.search(r"(?:accept|prefer|choose|would like|proceed with) (?:a |the )?(?:full )?refund", t):
            return 'refund_accepted'
    if previous('single_test') and re.search(r'known.good|known.working|works elsewhere|正常的灯', t):
        return 'transformer_replacement' if re.search(DARK, t) else ''
    from .order_request_reply import ORDER_ONLY
    if (previous('order') or _text(ORDER_ONLY) in sent) and re.search(r'\b(?:sv\d{4,}|\d{3}-\d{7}-\d{7}|test-[\w-]+)\b', t):
        for i, (direction, body) in enumerate(prior):
            if direction == '收':
                key = _observed(body) or _continuation(_text(body), prior[i+1:])
                return key if key in ('night','replacement','transformer_replacement') else ''
        return ''
    if not any(previous(k) for k in ('direct','zone_test','swap','all_dark','wiring','await_test')):
        return ''
    if re.search(r'no (?:further|more) overload errors|problem (?:is )?(?:fixed|resolved)|(?:lights?|they) (?:are (?:all )?working|work) (?:again|now)|恢复正常', t):
        return 'resolved'
    if previous('swap'):
        if re.search(r"\b(?:yes|correct|confirmed)\b",t) and re.search(r'\b(?:one|same|original) (?:zone|area|output)\b',t) and re.search(r'\b(?:bad|faulty|broken)\b',t):
            return 'zone_test'
        if re.search(r'followed the (?:wire|line)|other (?:zone|output) is now|随线路', t):
            return 'direct'
        if re.search(r'(?:same|original|one) (?:zone|area|output|location)|zone [12].{0,20}still|原.{0,4}区|一个区', t) and re.search(DARK, t):
            return 'zone_test'
    if previous('direct') or previous('zone_test') or previous('all_dark'):
        if re.search(r'\b(?:tested|tried|connected)\b|when connected|after (?:testing|connecting)|已.{0,4}(?:测试|直连)|直连.{0,12}(?:后|仍|还是)', t):
            if re.search(DARK, t):
                if previous('all_dark'):
                    return 'single_test' if 'zone' not in t else 'zone_test'
                return 'transformer_replacement' if previous('zone_test') else 'replacement'
            if re.search(r'works?|lights? up|turns? on|能亮|亮了', t):
                return 'wiring'
    return ''


def branch(state):
    from .return_intake import current_commercial_review
    if current_commercial_review(state):
        return ''
    svc = state.get('service_classification') or {}
    if (state.get('service_flow_mode') not in ('shadow','enforce') or state.get('error') or state.get('deferred')
            or state.get('intent') in ('B','D','E') or svc.get('status') not in (None,'ok')
            or svc.get('customer_feedback') in ('refused','unable')
            or svc.get('request_purpose') in ('purchase','order_shipping')
            or (state.get('business_decision') or {}).get('reason') in ('R07_pending_support_alignment','required_history_unavailable')
            or state.get('sub_intent') in ('return_item','wrong_item','resend_part')):
        return ''
    body = current_customer_text(state.get('body_text') or '')
    t = _text(body)
    item = (state.get('service_order_context') or {}).get('selected_item') or {}
    product = state.get('service_product_context') or {}
    identity = ' '.join(str(x or '') for x in (item.get('name'), product.get('name'), t))
    if re.search(r'\b(?:line.voltage|mains.voltage|high.voltage|(?:110|120|220|230|240)\s*v(?:ac)?)\b|高压灯|市电灯', identity, re.I):
        return ''
    from .service_flow import _detached_light_lead_quote
    if (current_manual_review_quote(body) or _detached_light_lead_quote(body)
            or re.search(r'purchase another light|purchase just one|one of the transformers', t)
            or re.search(r'退货|missing |solar|太阳能|burnt|burned|melted|烧毁|熔化|选定颜色|随机颜色', t)):
        return ''
    if re.search(r'\brefund\b|退款|\byes\b|repurchase|buy a new|purchase (?:the|a) replacement', t):
        choice = _continuation(t, _history(state))
        if choice in ('refund_accepted','repurchase'):
            return choice
    if state.get('sub_intent') == 'refund_money' or re.search(r'\brefund\b|退款', t):
        return ''
    result = _observed(body)
    if (re.search(r'directly (?:to|on) the transformer|直连变压器', t)
            and re.search(LIGHT, t) and re.search(DARK, t)
            and re.search(r'still|failed|didn.t|remained|stayed|仍|还是', t)
            and not re.search(r'\bif\b|\bshould\b|如果|[?？]', t)):
        result = 'replacement'
    if result == 'replacement' and re.search(r"(?:don't|do not|never) (?:want|need) (?:a )?replacement|不要补发|不用补发", t):
        return ''
    if result not in ('night', 'replacement') and (re.search(r'\bstill\b|tested|swapped|tried|direct|now|again|fixed|resolved|no further|followed|known.working|single light|one (?:area|zone)|same (?:zone|area|output)|仍|直连|换线|一个区|恢复|sv\d{4,}|\d{3}-\d{7}-\d{7}', t) or (not result and len(t)<100)):
        result = _continuation(t, _history(state)) or result
    if not result and svc.get('issue_kind') == 'fault' and diagnostic_turns(_history(state)) >= MAX_DIAGNOSTIC_TURNS:
        return 'diagnostic_limit'
    return result


def quantity(body):
    t = _text(body)
    if re.search(r'\ball\s+(?:of them\s+)?(?:work|are working|check out)\b.{0,30}\b(?:but|except(?: for)?)\s+one\b', t):
        return 1
    if re.search(r'\b'+COUNT+r'\s*(?:to|-|or)\s*'+COUNT+r'\b', t):
        return None
    # A reported affected group can precede a breakdown of the same fixtures.
    # Keep its total instead of adding that breakdown a second time.
    total_pattern = (r'\b('+COUNT+r')\s+(?:out\s+)?of\s+(?:(?:the|my|our)\s+)?'
                     +COUNT+r'\s+(?:lights?|lamps?|bulbs?|fixtures?)\s+'
                     r'(?:(?:have|has|are|were|all|already|now)\s+){0,3}'
                     r'(?:started\s+to\s+(?:show|have)\s+(?:issues|problems)'
                     r'|failed\b|stopped\s+working\b)')
    from .service_flow import _symptom_quote
    totals = []
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n+', current_customer_text(body)):
        quote = _symptom_quote(clause, [total_pattern])
        for match in re.finditer(total_pattern, quote, re.I):
            number = match[1].lower()
            totals.append(int(number) if number.isdigit() else WORDS.index(number)+1)
    if totals:
        if len(set(totals)) != 1:
            return None
        additional = re.search(r'\banother\s+'+COUNT+r'\s+(?:lights?|lamps?|bulbs?|fixtures?)\b', t)
        if additional:
            extra = quantity(t[additional.start()+len('another '):])
            return totals[0]+extra if extra is not None else None
        return totals[0]
    # A subset of an affected group is already included in that group's count.
    t = re.split(r'(?:,|;|\band\b)\s*'+COUNT+r' (?:of (?:them|those|these)|of which)\b|其中',t,maxsplit=1)[0]
    groups = re.finditer(r'\b('+COUNT+r')\s+(?:(?:(?:out )?of (?:the )?'+COUNT+r'\s+)?(?:lights?|bulbs?)\s+)?'
                         r'(?:(?:are|were|still|very|completely|totally|remain|only|of them)\s+){0,4}'
                         r'(?:'+DARK+r'|dim\b|put out about 10%)', t)
    amounts = [int(m[1]) if m[1].isdigit() else WORDS.index(m[1])+1 for m in groups]
    if not amounts:
        chinese = dict(zip('一二三四五六七八九十',range(1,11)), 两=2)
        amounts = [int(n) if n.isdigit() else chinese[n] for n in
                   re.findall(r'(\d+|[一二两三四五六七八九十])\s*盏(?:灯)?(?:完全|仍然|还是)?(?:全黑|不亮|很暗|坏)', t)]
    return sum(amounts) or None


def complete_shipping(body):
    from .return_intake import _shipping_address
    address = re.sub(r'(?im)^\s*(?:shipping )?address:\s*', '', body)
    return bool(_shipping_address(address) and re.search(r'(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}\b', body)
                and re.search(r'(?im)^(?:(?:recipient )?name:\s*\S+|[a-z][a-z .\x27-]+ [a-z][a-z .\x27-]+\s*$)', body))


def _replacement_intake(state, diagnostic_result, count, have_address, reported):
    """Completed checks permit intake review, never a fulfillment instruction."""
    import hashlib
    from .human_review import internal_review
    from .return_address_reply import _unverified_intake_shipment
    from agent.rag.intake_evidence import retrieve_intake_evidence

    text = current_customer_text(state.get('body_text') or '')
    item = (state.get('service_order_context') or {}).get('selected_item') or {}
    service = {**(state.get('service_classification') or {}), 'status': 'ok',
               'issue_kind': 'fault', 'request_purpose': 'return_refund'}
    followup = {**(state.get('service_followup') or {}), 'kind': KIND,
                'requires_human_review': True, 'customer_reply_required': False,
                'diagnostic_result': diagnostic_result, 'diagnostic_evidence_source': 'customer_report',
                'affected_item': dict(item), 'reported_affected_quantity': count,
                'specific_gaps': ['Applicable replacement policy and fulfillment authorization require review.']}
    for stale in ('pending_replacement_plan', 'replacement_proposal', 'policy_decision'):
        followup.pop(stale, None)
    if reported:
        followup['reported_diagnostic_facts'] = reported
    working = {**state, 'intent': 'C', 'sub_intent': 'replace', 'service_classification': service,
               'service_followup': followup, 'return_plan': None, 'refund_plan': None, 'reply_draft': '',
               'service_review_reason': 'light_out_replacement_intake_review',
               'suggested_actions_zh': ['沿用本案商品和已完成检查，核对适用补发政策及履约授权；不要重复排障。']}
    if have_address:
        followup['address_status'] = 'received_unverified'
        return internal_review(working)
    try:
        entries = retrieve_intake_evidence(text, {**working, 'service_intake_action': 'request_address',
            'classified_query_sha256': hashlib.sha256(text.encode()).hexdigest()})
        lookup_error = None
    except Exception as exc:
        entries, lookup_error = [], type(exc).__name__
    old = state.get('knowledge_result') or {}
    diagnostics = {**(old.get('diagnostics') or {}), 'intake_lookup_error': lookup_error,
                   'intake_source': 'approved_customer_template_lookup', 'intake_lookup_executed': True,
                   'source_executions': [*((old.get('diagnostics') or {}).get('source_executions') or []),
                       {'source': 'intake_templates', 'executed': True,
                        'method': 'approved_customer_template_lookup', 'action': 'request_address',
                        'reason': lookup_error}]}
    knowledge = {**old, 'status': 'found' if entries else 'failed' if lookup_error else 'not_found',
                 'actionable': False, 'plan': None, 'intake_evidence': entries, 'diagnostics': diagnostics}
    working['knowledge_result'] = knowledge
    if not entries or _unverified_intake_shipment(entries[0]['text']):
        followup['specific_gaps'].append('An applicable approved intake template without an unverified shipping promise is required.')
        return internal_review(working)
    entry = entries[0]
    followup.update(customer_reply_required=True, intake_template_id=entry['record_id'],
                    requested_fields=list(entry['requested_fields']))
    reason = 'light_out_replacement_intake_review'
    return {**working, 'service_stage': 'awaiting_return_address',
            'service_stage_proposal': {'stage': 'awaiting_return_address', 'reason': reason},
            'rag_evidence': [*(state.get('rag_evidence') or []), {**entry, 'used_in_context': True}],
            'reply_draft': entry['text']}


def render(state, key):
    from .human_review import internal_review
    from app.config import get_settings
    manifest = getattr(get_settings(),'service_approved_light_template_manifest_path','')
    t = current_customer_text(state.get('body_text') or '')
    reported = None
    history = _history(state)
    if manifest and key in ('all_dark','direct'):
        from .light_diagnostic_facts import facts, pending_slot
        reported = facts(t,history)
        if any(reported.values()) or diagnostic_turns(history) or (history and re.search(r'\b(?:sv\d{4,}|\d{3}-\d{7}-\d{7})\b',t,re.I)):
            slot = pending_slot(reported,key == 'all_dark')
            if slot in ('wiring','replacement','transformer_replacement','single_test'):
                key = slot
            elif slot == 'power':
                key = 'all_dark_power'
            else:
                key = 'all_dark_result' if key == 'all_dark' else 'direct_result'
    turns = diagnostic_turns(history)
    if key == 'diagnostic_limit' or (key in DIAGNOSTIC_KEYS and turns >= MAX_DIAGNOSTIC_TURNS):
        from app.db import get_db
        from .troubleshooting import hold_light_diagnostics
        progress = hold_light_diagnostics(get_db(), state, 'light_out_diagnostic_limit') if state.get('conversation_id') else state.get('troubleshooting_progress') or {}
        return internal_review({**state, 'troubleshooting_progress':progress,
            'troubleshooting_decision':{'stage':'manual_review','reason':'light_out_diagnostic_limit','progress':progress},
            'service_review_reason':'light_out_diagnostic_limit',
            'service_followup':{'kind':KIND,'diagnostic_turns':turns,'diagnostic_turn_limit':MAX_DIAGNOSTIC_TURNS},
            'suggested_actions_zh':['已发送两轮排障引导，尚未确认故障。停止自动排障，人工核对已有结果及后续处理措施。']})
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    diagnostic_result = {
        'night':'transformer_fault_confirmed',
        'replacement':'light_fault_confirmed',
        'transformer_replacement':'transformer_fault_confirmed',
        'resolved':'recovered',
        'wiring':'light_works_directly_check_wiring',
    }.get(key, 'testing_pending')
    progress = state.get('troubleshooting_progress') or {}
    if diagnostic_result in ('light_fault_confirmed','transformer_fault_confirmed','recovered') and state.get('conversation_id'):
        from app.db import get_db
        from .troubleshooting import finish_light_diagnostics
        progress = finish_light_diagnostics(get_db(),state,diagnostic_result,
                                           'warranty_refund_choice' if key == 'night' else 'replacement')
        state = {**state, 'troubleshooting_progress':progress,
                 'troubleshooting_decision':{'stage':'evaluating_measures','reason':diagnostic_result,'progress':progress}}
    stage = 'troubleshooting'
    plan = None
    intent = 'A'
    sub = None
    if key in ('replacement','transformer_replacement','night'):
        transformer = key == 'transformer_replacement'
        if not known_orders(state):
            key, stage = 'order', 'awaiting_order'
        elif (context.get('status') != 'found' or not item.get('sku')
                or item.get('order_id') not in known_orders(state) or state.get('warranty_status') != 'in_warranty'):
            return internal_review({**state, 'service_review_reason':'light_out_remedy_review',
                                    'service_followup': {'kind': KIND, 'diagnostic_result': diagnostic_result,
                                        'diagnostic_evidence_source': 'customer_report', 'affected_item': dict(item),
                                        'specific_gaps': ['Verify the same-case order item, SKU and applicable warranty before replacement intake.']},
                                    'suggested_actions_zh':['核实已提供的订单、受影响商品和保修资格。']})
        elif key == 'night':
            stage = 'awaiting_return_choice'
        else:
            history = _history(state)
            # Shipping contact numbers are not competing diagnostic quantities.
            diagnostic_text = re.split(r'(?im)^\s*(?:recipient name|shipping address|phone number):', t, maxsplit=1)[0]
            count = 1 if transformer else quantity(diagnostic_text)
            damage = (state.get('service_classification') or {}).get('damage') or {}
            count = count or damage.get('quantity') or state.get('damaged_qty')
            if not count:
                count = next((n for d,b in history if d=='收' and (n := quantity(b))), None)
            have_address = any(complete_shipping(b) for b in [t, *(b for d,b in history if d=='收')])
            return _replacement_intake(state, diagnostic_result, count, have_address, reported)
    elif key == 'resolved':
        stage = 'resolved'
    elif key == 'refund_accepted':
        stage, intent, sub = 'verifying_return_policy', 'C', 'refund_money'
    elif key == 'repurchase':
        stage = 'knowledge_reply'
    reason = 'light_out_' + key
    reply = '' if key == 'shipping_received' else REPLIES[key]
    knowledge = state.get('knowledge_result') or {}
    if manifest and key != 'shipping_received':
        from agent.rag.approved_light_templates import retrieve
        retrieval_stage = {'all_dark_power':'all_dark','all_dark_result':'all_dark','direct_result':'direct'}.get(key,key)
        try:
            retrieved = retrieve(t,_history(state),retrieval_stage,manifest)
        except Exception as exc:
            retrieved = {'status':'failed','selected':None,'error_type':type(exc).__name__}
        knowledge = {**knowledge,'template_result':retrieved,
                     'diagnostics':{'selected_source':'approved_customer_template'}}
        if not retrieved.get('selected'):
            return internal_review({**state,'knowledge_result':knowledge,
                                    'service_review_reason':'approved_template_retrieval_unavailable'})
        reply = retrieved['selected']['reply']
        if key in ('all_dark_power','all_dark_result','direct_result'):
            reply = retrieved['selected'].get('followup_replies',{}).get(key)
            if not reply:
                return internal_review({**state,'knowledge_result':knowledge,
                                        'service_review_reason':'template_followup_fragment_missing'})
            retrieved.update(rendered_reply=reply,requested_stage=key,
                             reused_facts=reported,pending_slot=key)
    elif manifest:
        knowledge = {**knowledge,'template_result':{'status':'not_requested',
                     'reason':'shipping_received_no_reply','selected':None}}
    if key == 'all_dark':
        from .fault_rag import _controller_action, _controller_identity_unconfirmed
        from .order_request_reply import draft_missing_fault_order

        if _controller_action(reply) and _controller_identity_unconfirmed(state):
            grounded = {**state, 'knowledge_result':knowledge}
            if clarification := draft_missing_fault_order(grounded, 'fault_model_step_requires_order'):
                return clarification
            return internal_review({**grounded, 'service_review_reason':'rag_model_step_unverified'})
    from .business_policy import decide
    decision = state.get('business_decision') or decide(state) or {}
    if decision.get('status') == 'active':
        action = 'LOOKUP_KNOWLEDGE'
        if key == 'order':
            action = 'REQUEST_ORDER'
        elif plan or key in ('night','refund_accepted'):
            action = 'AFTER_SALES_REVIEW'
        decision = {**decision, 'stage':stage,'reason':reason,'allowed_next_node':'service_response',
                    'current_action':action,
                    'order_need_now':key=='order','allow_advisors':bool(plan)}
    result = {**state,'intent':intent,'sub_intent':sub,'business_decision':decision,'knowledge_result':knowledge,
            'troubleshooting_progress':progress,
            **({'troubleshooting_decision':{'stage':stage,'reason':'light_out_'+key,'progress':progress}}
               if diagnostic_result in ('light_fault_confirmed','transformer_fault_confirmed','recovered') else {}),
            'service_stage':stage,'service_review_reason':reason,'service_stage_proposal':{'stage':stage,'reason':reason},
            'service_followup':{'kind':KIND,'requires_human_review':False,'customer_reply_required':key != 'shipping_received',
                                'diagnostic_turns':turns,'diagnostic_turn_limit':MAX_DIAGNOSTIC_TURNS,
                                **({'reported_diagnostic_facts':reported} if reported else {}),
                                'diagnostic_result':diagnostic_result,
                                'diagnostic_evidence_source':'customer_report',
                                **({'financial_review_required':True, 'financial_review_reason':'accepted_warranty_refund'}
                                   if key == 'refund_accepted' else {}),
                                **({'pending_replacement_plan':{'product_name':'变压器' if transformer else '故障灯具',
                                     'quantity':count,'original_sku':item['sku'],'warranty_status':'in_warranty'}}
                                   if plan else {})},
            'suggested_actions_zh':(['客户已接受已提供的全额退款方案，按原订单核对可退金额及既有退款记录后办理。'] if key=='refund_accepted' else
                                    ['按已确认的灯不亮流程处理。' if not plan else '按故障数量拟补发，沿用已有收件资料，核对库存与已有履约记录。']),
            'return_plan':plan,'refund_plan':None,'reply_draft':reply}
    if key == 'order':
        from .order_intake import decide as order_decision, render as order_reply

        return order_reply(result, order_decision(result, required=True), reason=reason)
    return result

