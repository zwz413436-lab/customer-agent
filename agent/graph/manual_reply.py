"""Manual requests produce a draft and optional preview metadata only."""

from pathlib import Path
import re
import sqlite3

from .debug_trace import observe_knowledge_retrieval
from .product_catalog import mentions_product_identity
from .service_flow import (
    INSTALLATION_USAGE, current_customer_text, current_manual_review_quote, current_transaction_request,
    normalize_service, observed_symptom_quote, remote_control_failure_quote,
)


_ATTACHMENT = re.compile(
    r'\b(?:send|share|provide|attach|email|forward|get|download|need|want|looking for)\s+'
    r'(?:(?:me|us|the|a|an|your|my|this|that|product|official|pdf|user|installation(?:\s*/\s*user)?|copy of)\s+){0,7}'
    r'\b(?:manual|user guide|instruction manual|instructions pdf)\b'
    r'|(?:发|提供|索要|下载|需要|求一份).{0,14}(?:说明书|使用手册)'
    r'|(?:说明书|使用手册).{0,10}(?:发给我|发一下|发一份)', re.I)
_NEGATED = re.compile(r"\b(?:don't|do not|no need to|not|never)\b[^.!?。！？\n]{0,36}(?:manual|user guide)|(?:不用|不要|不需要).{0,14}(?:说明书|使用手册)", re.I)
_IMPLIED_ATTACHMENT = re.compile(
    r"\bI (?:don['’]t|do not) have (?:the |an? )?(?:installation |user |instruction )?manual\b"
    r"[^.!?\n]*[.!?]\s*(?:I (?:bought|purchased) (?:it|this)[^.!?\n]*\.\s*)?"
    r"(?:could you|can you|would you|are you able to|please)\s+"
    r"(?:send|email|share|forward)\s+me\s+(?:one|a copy|it)\b", re.I)
_SHORT_ATTACHMENT = re.compile(r'\b(?:user |installation |instruction )?(?:manual|user guide)(?:\s+pdf)?\s+please\b', re.I)
_MANUAL_DOCUMENT = re.compile(r'\b(?:manual|user guide)\b', re.I)
_DOWNLOAD_WILL_NOT_OPEN = re.compile(
    r"\b(?:download|link|file|pdf)\b[^.!?\n]{0,24}"
    r"\b(?:did not|didn['’]t|does not|doesn['’]t|won['’]t|will not)\s+open\b", re.I)
_PDF_REQUEST = re.compile(
    r'\b(?:send|provide|prefer|need|request)\b[^.!?\n]{0,40}\bPDF\b'
    r'|\bPDF\s+(?:would be|is)\s+(?:best|preferred)\b', re.I)
_NEGATED_PDF_REQUEST = re.compile(
    r"\b(?:don['’]t|do not|no need to|never)\s+(?:send|provide|prefer|need|request)\b[^.!?\n]{0,40}\bPDF\b", re.I)
_OPERATION = re.compile(
    r'\b(?:how (?:do|can|should|to)|steps (?:to|for)|help me)\b[^.!?。！？\n]{0,80}'
    r'\b(?:install|set|setting|program|configure|pair|operate|use|adjust|wire|reset)\b'
    r'|(?:如何|怎么|怎样).{0,24}(?:安装|设置|设定|定时|配对|操作|使用|接线)', re.I)
_WIRING_POLARITY_REQUEST = re.compile(
    r'\b(?:is|are|does|do)\b[^.!?\n]{0,75}\b(?:polarity[ -]sensitive|polarized)\b'
    r'|\bwhich\s+wire\b[^.!?\n]{0,40}\b(?:positive|negative)\b', re.I)
_INSTALLATION_VIDEO_REQUEST = re.compile(
    r'\b(?:send|share|provide|looking for|do you have|is there)\b[^.!?\n]{0,40}'
    r'\b(?:installation|step[ -]by[ -]step)\s+video\b'
    r'|\b(?:send|share|provide|looking for|do you have|is there)\b[^.!?\n]{0,30}\bvideo\b'
    r'[^.!?\n]{0,50}\b(?:install(?:ing|ation)?|step[ -]by[ -]step)\b', re.I)
_FAMILY = re.compile(r'\b(?:transformer|power supply)\b|变压器|电源', re.I)
_WATTS = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:watts?\b|w\b|瓦)', re.I)
_INSTALLATION_SAFETY = re.compile(
    r'\b(?:safety (?:tips|precautions)|install(?:ing)? safely|extension cords?|wet hands)\b'
    r'|\b(?:watch out for|be careful about)\b[^.!?\n]*\b(?:install\w*|setting|set|putting)\b',
    re.I)
_LIGHT_FAILURE = re.compile(
    r"\b(?:none of the lights? (?:turn|come) on"
    r"|lights?\b[^.!?\n]{0,24}\b(?:won['’]t|doesn['’]t|don['’]t|will not|does not|do not) (?:turn on|come on|work)"
    r"|lights? (?:stopped working|fail(?:s)? to (?:turn on|work)))\b", re.I)
_DIAGNOSTIC_QUESTION = re.compile(r'\b(?:what|how) (?:can|should|do) I (?:check|test|troubleshoot)\b', re.I)
_PREPURCHASE = re.compile(
    r"\b(?:i|we)\s+(?:(?:am|are)\s+(?:going|planning|looking)\s+to|plan\s+to|(?:would like|want)\s+to)\s+(?:buy|purchase)\b"
    r'|\bbefore (?:i|we) (?:buy|purchase)\b|(?:准备|打算|计划|想要)购买|购买前', re.I)


def _installation_safety_and_diagnosis(text):
    return bool(_INSTALLATION_SAFETY.search(text) and _LIGHT_FAILURE.search(text)
                and _DIAGNOSTIC_QUESTION.search(text))


_GAUGE_12 = re.compile(r"\b12\s*(?:awg|gauge)\b", re.I)
_GAUGE_RESTRICTION = re.compile(
    r"\b(?:not|no|never|cannot|can.t|don.t|unsupported|incompatible|inapplicable|"
    r"exclud\w*|except|avoid|prohibited)\b|不适用|不支持|不兼容|禁止", re.I)


def _excludes_12_awg(sources):
    for source in sources:
        text = ' '.join((source.get('text') or '').split())
        for clause in re.split(r'[.!?。！？;；]', text):
            if _GAUGE_12.search(clause) and _GAUGE_RESTRICTION.search(clause):
                return True
    return False


def _connector_video_request(text):
    return bool(re.search(r"\b(?:quick|low[ -]voltage)\s+connectors?\b", text, re.I)
                and _GAUGE_12.search(text)
                and re.search(r"\bvideo\b", text, re.I)
                and re.search(r"\b(?:how|install\w*|correct|proper)\b", text, re.I))


_WIRE_GAUGE_PHRASE = r'(?:wire gauge|wiring (?:gauge|gague)|gauge wire|AWG)'
_WIRE_GAUGE_REQUEST = re.compile(
    rf"\b(?:what|which)\s+(?:gauge(?: of)? (?:(?:landscape|landscaping|outdoor) )?wire|{_WIRE_GAUGE_PHRASE})\b"
    r"|\bhow (?:do|can|should) I (?:choose|determine|select) (?:the )?(?:wire gauge|gauge wire)\b"
    r"|(?:多粗|几号|什么线规|多大线径)", re.I)
_PHYSICAL_PART = r"(?:wires?|cables?|parts?|accessor(?:y|ies)|connectors?|remotes?|lights?|screws?|sensors?)"
_MISSING_CONTENT = re.compile(
    rf"\breceived\b[^.!?]{{0,90}}\bexcept\b[^.!?]{{0,40}}\b{_PHYSICAL_PART}\b"
    rf"|\b{_PHYSICAL_PART}\s+(?:is|was|are|were) missing\b"
    rf"|\b(?:did not receive|didn['’]t receive)\b[^.!?]{{0,40}}\b{_PHYSICAL_PART}\b"
    r"|(?:缺少|漏发|少发|没收到).{0,12}(?:线材|配件|接头|遥控器|灯具|螺丝|传感器)", re.I)
_PATHWAY_SPACING = re.compile(
    r'\b(?:distance|spacing)\s+between\s+(?:(?:the|these|my|pathway)\s+)*lights?\b|\blight spacing\b', re.I,
)
_PATHWAY_BRANCH_COUNT = re.compile(
    r'\b(two|[1-9]\d?)\s+(?:strings|runs|sets)\s+of\s+([1-9]\d?)\b'
    r'(?!\.\d|[\s-]*(?:ft|feet|foot|m|met(?:er|re)s?|cm|mm|in|inch(?:es)?|yd|yards?)\b|[\s-]*[\'"′″])', re.I,
)
_PATHWAY_MANUAL_SHA256 = 'e45a5dd6febc2ff5173bc385504ed811c8f53c9a3d6f54958985d3a5be52ea27'
_CONNECTOR_PDF_REQUEST = re.compile(
    r'\b(?:please|could you|can you|would you)\s+(?:re)?send\b[^.!?\n]{0,55}\bPDF\b', re.I,
)
_FASTLOCK2_SUBJECT = re.compile(r'\b(fastlock|rastlock)[ -]?2\s+connectors?\s+manual\b', re.I)
_FASTLOCK2_ARCHIVED_FILE = re.compile(r'^fastlock[ -]?2\s+connectors?\.(?:pdf|zip(?:\.\d{3})?)$', re.I)
_OTHER_CONNECTOR_DOCUMENT = re.compile(
    r'\b(?:(?:first|third|1st|3rd)\s+gen(?:eration)?|original\s+fastlock\s+connectors?)\b'
    r'|\b(?:[LR]VCO[-\s](?!02[-\s])\d{2}[-\s][\w-]+|LVT[-\s][\w-]+)\b'
    r'|\b(?:pdf|manual|instructions|guide)\s+(?:for|of)\s+(?:(?:my|our|the|a|this|your)\s+)?'
    r'(?:transformer|power supply|timer|lights?)\b'
    r'|\b(?:transformer|power supply|timer|lights?)\s+(?:pdf|manual|instructions|guide)\b', re.I,
)


def _pathway_bundle_named(text):
    if mentions_product_identity(text, 'KTW-W8PA'):
        return True
    # The older SKU and the listed 60 W kit can conflict, so both need review.
    return (mentions_product_identity(text, 'KT-W8PA')
            and bool(re.search(r'\b8[ -]?pack\b', text, re.I))
            and bool(re.search(r'\b60\s*W\s+(?:transformer|power supply)\b', text, re.I)))


def _manual_pdf_download_requested(text):
    from .order_request_reply import current_purchase_intake

    return bool(_MANUAL_DOCUMENT.search(text) and _DOWNLOAD_WILL_NOT_OPEN.search(text)
                and _PDF_REQUEST.search(text) and not _NEGATED_PDF_REQUEST.search(text)
                and not _PREPURCHASE.search(text) and not current_purchase_intake(text))


def manual_intent(text):
    if text.lstrip().startswith('QQ邮箱退信') or current_manual_review_quote(text) or current_transaction_request(text):
        return None
    if re.search(r'\b(?:order status|tracking number|where is my order|circuit breaker|gfci)\b|断路器|跳闸|物流单号', text, re.I):
        return None
    attachment = bool(_IMPLIED_ATTACHMENT.search(text)) or any(
        (_ATTACHMENT.search(part) or _SHORT_ATTACHMENT.search(part)) and not _NEGATED.search(part)
        for part in re.split(r'[.!?。！？\n]+', text)) or _manual_pdf_download_requested(text)
    operation = (bool(_OPERATION.search(text)) or _connector_video_request(text)
                 or bool(_WIRING_POLARITY_REQUEST.search(text) or _INSTALLATION_VIDEO_REQUEST.search(text))
                 or _installation_safety_and_diagnosis(text)
                 or (_pathway_bundle_named(text) and bool(_PATHWAY_SPACING.search(text) or _PATHWAY_BRANCH_COUNT.search(text)))
                 or (bool(_WIRE_GAUGE_REQUEST.search(text)) and _wire_gauge_inputs(text) is not None))
    return (operation, attachment) if operation or attachment else None


def _connector_pdf_requested(state, database=None):
    from .human_review import needs_manual_review

    text = current_customer_text(state.get('body_text') or '')
    match = _FASTLOCK2_SUBJECT.search(state.get('subject') or '')
    if (not match or not _CONNECTOR_PDF_REQUEST.search(text) or _NEGATED.search(text)
            or current_transaction_request(text) or needs_manual_review(state) or observed_symptom_quote(text)
            or _OTHER_CONNECTOR_DOCUMENT.search(text)):
        return False
    order = state.get('service_order_context') or {}
    selected = (order.get('selected_item') or {}).get('sku') if order.get('status') == 'found' else None
    if selected and not selected.upper().startswith('LVCO-02-'):
        return False
    if match.group(1).lower() == 'fastlock':
        return True
    if not state.get('message_id') or not state.get('conversation_id'):
        return False
    if database is None:
        from app.config import get_settings

        database = get_settings().db_path
    try:
        with sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True) as db:
            rows = db.execute('''SELECT a.filename FROM emails e JOIN emails previous
                ON previous.message_id=e.in_reply_to AND previous.conversation_id=e.conversation_id
                JOIN attachments a ON a.email_id=previous.message_id
                WHERE e.message_id=? AND e.conversation_id=? AND e.direction='收' AND previous.direction='发'
                  AND lower(trim(e.from_email))=lower(trim(previous.to_email))
                  AND length(trim(e.from_email))>0 AND julianday(previous.email_time)<julianday(e.email_time)''',
                              (state['message_id'], state['conversation_id'])).fetchall()
    except sqlite3.Error:
        return False
    # A directly linked archive attachment resolves the family typo; it is not proof of delivery.
    return any(_FASTLOCK2_ARCHIVED_FILE.fullmatch(name or '') for name, in rows)


def should_route(state, *, database=None):
    if state.get('deferred') or state.get('error') or (state.get('troubleshooting_progress') or {}).get('current'):
        return False
    if _connector_pdf_requested(state, database):
        return True
    text = _request_text(state)
    if _pathway_bundle_named(text):
        from .human_review import needs_manual_review

        if needs_manual_review(state):
            return False
    if not manual_intent(text) or remote_control_failure_quote(text) or _MISSING_CONTENT.search(text):
        return False
    if _installation_safety_and_diagnosis(text):
        return True
    return not (observed_symptom_quote(text) or _LIGHT_FAILURE.search(text))


def _request_text(state):
    text = current_customer_text(state.get('body_text') or '')
    statement = state.get('customer_statement_context') or {}
    if statement.get('manual_model_confirmation') or statement.get('manual_request_inherited'):
        text = (statement.get('customer_message') or '')+'\n'+text
    subject = state.get('subject') or ''
    return text if re.match(r'(?i)^(?:re|fw|fwd):', subject) else text+'\n'+subject


def _candidates(database, text, order):
    with sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute('''SELECT p.sku,p.seller_sku,p.asin,p.name_en,p.name_zh,
            EXISTS (SELECT 1 FROM product_manual_file f WHERE f.product_sku=p.sku) AS has_file
            FROM product p WHERE p.active=1 ORDER BY p.sku''').fetchall()

    def mentioned(value):
        return bool(value and re.search(r'(?<![A-Za-z0-9_-])'+re.escape(value)+r'(?![A-Za-z0-9_-])', text, re.I))

    exact = [row for row in rows if any(mentions_product_identity(text, row[key])
                                      for key in ('sku','seller_sku','asin'))]
    if _pathway_bundle_named(text) and (_PATHWAY_SPACING.search(text) or _PATHWAY_BRANCH_COUNT.search(text)):
        exact.extend(row for row in rows if row['sku'] == 'KTW-W8PA')
    selected = (order.get('selected_item') or {}).get('sku') if order.get('status') == 'found' else None
    verified = [row for row in rows if selected and row['sku'] == selected]
    if exact or verified:
        matches = {row['sku']: row for row in [*exact, *verified]}
        return list(matches.values()), len(matches) == 1
    if re.search(r'\bLVT\s*[-‐‑‒–—−]\s*M[A-Z0-9-]*300(?:W)?\b', text, re.I):
        return [row for row in rows if re.fullmatch(r'LVT-M[A-Z0-9-]*300W?', row['sku'], re.I)], False
    names = [row for row in rows if any(mentioned(row[key]) for key in ('name_en','name_zh'))]
    if names:
        return names, len(names) == 1
    watts = set(_WATTS.findall(text))
    if watts and _FAMILY.search(text):
        return [row for row in rows if (_FAMILY.search(_name(row)) or row['sku'].startswith('LVT-'))
                and watts.intersection(_WATTS.findall(_name(row)))], False
    return [], False


def _attachment_files(database, sku):
    with sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro', uri=True) as db:
        return [{'filename': name, 'page_count': pages} for name, pages in db.execute('''
            SELECT file_name,page_count FROM product_manual_file WHERE product_sku=?
            ORDER BY file_order,file_name''', (sku,))]


def _name(row):
    return ' '.join(filter(None, (row['name_en'], row['name_zh'])))


def _wire_gauge_inputs(question):
    titles = re.findall(r'\b(?:\d+\s*V Transformer|\d+ Volt) Tap Cable Length\b', question, re.I)
    watts = {match[1] for match in re.finditer(
        r'(?<![\w.\-‐‑‒–—−])(\d+)\s*-?\s*(?:watts?|w)\b'
        r'(?!\s+(?:low[- ]voltage\s+)?(?:transformer|power supply)\b)', question, re.I)
        if not re.search(r'\b(?:transformer|power supply)\s+(?:(?:is\s+)?rated\s+(?:for|at)|'
                         r'(?:wattage|capacity)(?:\s+is)?)\s*[:=]?\s*$', question[:match.start()], re.I)}
    feet = set(re.findall(r"(?<![\d.])(\d+)\s*(?:-?\s*(?:feet|foot|ft)\b|['’′])", question, re.I))
    taps = set(re.findall(r'(?<![\w.-])(\d+)\s*(?:V|volts?)\b', question, re.I))
    if not titles and not ((re.search(rf'\b{_WIRE_GAUGE_PHRASE}\b', question, re.I) or _WIRE_GAUGE_REQUEST.search(question))
                           and (watts or feet or taps)):
        return None
    taps.update(re.match(r'\d+', title)[0] for title in titles)
    return list(dict.fromkeys(titles)), taps, {int(value) for value in watts}, {int(value) for value in feet}


def _split_run_answer(database, request, ask, taps, loads, lengths):
    question = request['question']
    feet = r"\s*(?:[- ]?(?:feet|foot|ft)\b|['’′])"
    layout = {}
    for count, word in ((1, 'one'), (2, 'two')):
        matches = re.findall(rf'\b{word}\s+(\d+){feet}\s+(?:wiring\s+)?(?:runs?|circuits?|cables?)\b',
                             question, re.I)
        if len(set(matches)) != 1:
            return None
        layout[count] = int(matches[0])
    total = re.search(r'\btotal of\s+(\d+)\s*(?:watts?|w)\b', question, re.I)
    fixtures = re.search(r'\b(\d+)\s+of\s+your\s+(\d+)\s*(?:watts?|w)\s+LED\s+(?:light\s+)?fixtures\b',
                         question, re.I)
    if set(layout.values()) != lengths or not total or not fixtures or taps - {12, 14}:
        return None
    quantity, per_light = map(int, fixtures.groups())
    load = int(total[1])
    if quantity < 2 or quantity % 2 or quantity * per_light != load or loads - {load, per_light}:
        return None
    result = ask(database, {**request, 'wire_gauge_tables': True})
    evidence = result.get('evidence') or []
    recommendations = {1: [], 2: []}
    cited = []
    for tap in sorted(taps or {12, 14}):
        tables = [s for s in evidence if re.match(rf'^{tap}\s*(?:V|Volt)\b', s['section_title'], re.I)]
        if not tables:
            return {'status': 'not_found', 'citations': []}
        for count, distance in layout.items():
            values = [_wire_gauge_cells(s, load // count, {distance}) for s in tables]
            choices = {value[distance].removesuffix('¹') for value in values if value}
            if any(value is None for value in values) or len(choices) != 1:
                return {'status': 'not_found', 'citations': []}
            for table, value in zip(tables, values):
                if value[distance].endswith('¹') and not re.fullmatch(
                        r'(?:AWG)?¹\s+Not recommended for Halogen Landscape\.?',
                        _wire_gauge_footnote(table) or '', re.I):
                    return {'status': 'not_found', 'citations': []}
            gauge = choices.pop()
            if not re.fullmatch(r'\d+ AWG', gauge):
                return {'status': 'not_found', 'citations': []}
            recommendations[count].append((tap, gauge))
        cited.append(tables[0])

    def describe(choices):
        if len(choices) == 2 and choices[0][1] == choices[1][1]:
            return f'{choices[0][1]} on either the {choices[0][0]} V or {choices[1][0]} V tap'
        return ' or '.join(f'{gauge} on the {tap} V tap' for tap, gauge in choices)

    single, split = (describe(recommendations[count]) for count in (1, 2))
    answer = (
        'Thanks for sharing the details of your setup. Based on the manual’s wire-size chart:\n\n'
        f'• One {layout[1]}-foot run with all {quantity} lights ({load} W): I’d recommend {single}.\n'
        f'• Two {layout[2]}-foot runs with {quantity // 2} LED lights on each run ({load // 2} W per run): '
        f'I’d recommend {split} for each run.\n\n'
        'The chart gives wire sizes for those loads and distances. It doesn’t specify which layout to use '
        'for your setup or how to connect two runs at the transformer.'
    )
    return {'status': 'answered', 'answer': answer, 'evidence': cited,
            'citations': list(range(1, len(cited) + 1)),
            'suggested_actions_zh': ['按说明书线径表回复两种布线条件。双路在变压器端的接法需另行核实。']}


def _wire_gauge_answer(database, request, ask):
    inputs = _wire_gauge_inputs(request['question'])
    if inputs is None:
        return None
    titles, taps, watts, feet = inputs
    comparison = _split_run_answer(database, request, ask, taps, watts, feet)
    if comparison is not None:
        return comparison
    if len(watts) != 1:
        return _wire_gauge_clarification('the total wattage of all fixtures on the run')
    load = next(iter(watts))
    if len(taps) != 1 or len(feet) != 1:
        return _compare_wire_gauge_tables(database, request, ask, taps, load, feet)
    distance = next(iter(feet))
    if not titles:
        voltage = next(iter(taps))
        titles = [f'{voltage}V Transformer Tap Cable Length', f'{voltage} Volt Tap Cable Length']
    matches = []
    for title in titles:
        result = ask(database, {**request, 'exact_section_title': title})
        if result['status'] == 'answered':
            matches.append((title, result))
        elif result['status'] != 'not_found':
            return None
    if len(matches) != 1:
        return None
    title, result = matches[0]
    if len(result['evidence']) != 1:
        return None
    section = result['evidence'][0]
    values = _wire_gauge_cells(section, load, {distance})
    if values is None:
        return None
    gauge = values[distance]
    context = (f"For a {load}-watt total load and a {distance}-foot cable, the "
               f"{title} table (PDF page {section['page_start']})")
    if gauge == 'outside':
        answer = (f"This setup is outside the ranges listed in the {title} table "
                  f"(PDF page {section['page_start']}). The table does not specify a wire size "
                  f"for {load} watts and {distance} feet.")
        return {**result, 'answer': answer}
    if gauge.casefold() == 'not recommend':
        return {**result, 'answer': f'{context} lists “{gauge}” and does not specify a wire size.'}
    answer = f'{context} lists {gauge}.'
    if gauge.endswith('¹'):
        footnote = _wire_gauge_footnote(section)
        if footnote is None:
            return None
        answer += '\n\n' + footnote
    return {**result, 'answer': answer}


def _wire_gauge_cells(section, load, lengths):
    if section['page_start'] != section['page_end']:
        return None
    lines = section['full_text'].splitlines()
    rows = [line.strip().strip('|').split('|') for line in lines if line.strip().startswith('|')]
    if len(rows) < 3 or rows[0][0].strip() != 'Total Fixture Wattage':
        return None

    def axis_range(label, unit):
        bounds = re.fullmatch(rf'(\d+)\s*[-–]\s*(\d+)\s+{unit}', label.strip(), re.I)
        if bounds is None or int(bounds[1]) > int(bounds[2]):
            return None
        return int(bounds[1]), int(bounds[2])

    distances = [axis_range(label, 'Feet') for label in rows[0][1:]]
    loads = [axis_range(row[0], 'Watts') for row in rows[2:]]
    if (not distances or not all(distances) or not all(loads)
            or any(len(row) != len(rows[0]) for row in rows[1:])
            or not all(re.fullmatch(r':?-{3,}:?', cell.strip()) for cell in rows[1])):
        return None
    matching_rows = [row for row, (low, high) in zip(rows[2:], loads) if low <= load <= high]
    if len(matching_rows) > 1:
        return None
    values = {}
    for length in sorted(lengths or {low for low, _ in distances}):
        columns = [index for index, (low, high) in enumerate(distances, 1) if low <= length <= high]
        if len(columns) > 1:
            return None
        gauge = matching_rows[0][columns[0]].strip() if columns and matching_rows else 'outside'
        if not re.fullmatch(r'\d+ AWG¹?|Not Recommend|outside', gauge, re.I):
            return None
        values[length] = gauge
    return values


def _wire_gauge_footnote(section):
    notes = [line.strip() for line in section['full_text'].splitlines()
             if re.match(r'^\s*(?:AWG)?¹\s+\S', line)]
    return notes[0] if len(notes) == 1 else None


def _wire_gauge_clarification(parameters):
    return {'status': 'clarification_needed', 'citations': [],
            'answer': f'Could you confirm {parameters} so we can check the correct wire size?'}


def _compare_wire_gauge_tables(database, request, ask, taps, load, feet):
    voltage = 'the voltage tap on your transformer'
    distance = 'the cable length in feet'
    parameters = [name for values, name in ((taps, voltage), (feet, distance)) if len(values) != 1]
    result = ask(database, {**request, 'wire_gauge_tables': True})
    evidence = [section for section in result.get('evidence', [])
                if not taps or re.match(r'\d+', section['section_title'])[0] in taps]
    available = {re.match(r'\d+', section['section_title'])[0] for section in evidence}
    if not evidence or taps - available:
        return _wire_gauge_clarification(voltage)
    cells = [_wire_gauge_cells(section, load, feet) for section in evidence]
    if any(cell is None for cell in cells):
        return _wire_gauge_clarification(' and '.join(parameters))
    gauges = [value for cell in cells for value in cell.values()]
    outcomes = {gauge.removesuffix('¹').casefold() for gauge in gauges}
    if len(outcomes) != 1:
        return _wire_gauge_clarification(' and '.join(parameters))

    refs = '; '.join(dict.fromkeys(f"{s['section_title']} (PDF page {s['page_start']})" for s in evidence))
    scope = ' within the cable-length ranges shown' if not feet else ''
    outcome = outcomes.pop()
    if outcome == 'outside':
        answer = f'The setup is outside the ranges listed in the {refs}. The tables do not specify a wire size.'
    elif outcome == 'not recommend':
        answer = f'The {refs} list “Not Recommend” for this setup{scope} and do not specify a wire size.'
    else:
        footnotes = {_wire_gauge_footnote(section) for section in evidence}
        include_note = all(gauge.endswith('¹') for gauge in gauges) and len(footnotes) == 1 and None not in footnotes
        gauge = outcome.upper() + ('¹' if include_note else '')
        answer = f'For a {load}-watt total load{scope}, the applicable entries in the {refs} list {gauge}.'
        if include_note:
            answer += '\n\n' + footnotes.pop()
    return {'status': 'answered', 'answer': answer, 'evidence': evidence,
            'citations': list(range(1, len(evidence) + 1))}


def _pathway_layout_answer(database, sku, question):
    from .verified_evidence_gap import _manual_quote

    if sku != 'KTW-W8PA':
        return None
    if branch_count := _PATHWAY_BRANCH_COUNT.search(question):
        rating = _manual_quote(sku, 2, r'Wattage:\s*\d+(?:\.\d+)?\s*Watts?', database=database)
        if not rating:
            return {'status': 'manual_section_unverified', 'reason': 'fixture_load_unverified'}
        watts = float(re.search(r'\d+(?:\.\d+)?', rating['supported_quote'])[0])
        branches = 2 if branch_count[1].lower() == 'two' else int(branch_count[1])
        fixtures = branches * int(branch_count[2])
        load = f'{fixtures} of its {watts:g} W fixtures draw {fixtures * watts:g} W total'
        answer = (f'The kit manual lists {watts:g} W per fixture, so {load}. '
                  'The fixture manual does not establish whether the included transformer supports both runs. '
                  'Could you share the transformer model from the kit listing or label so we can check how the runs can be connected?')
        title = 'SPECIFICATIONS'
    elif _PATHWAY_SPACING.search(question):
        rating = _manual_quote(sku, 2, r'Place the wire at the notch of the stake', database=database,
                               expected_sha256=_PATHWAY_MANUAL_SHA256)
        if not rating:
            return {'status': 'manual_section_unverified', 'reason': 'fixture_spacing_unverified'}
        answer = ('The installation manual for this kit does not specify a required distance between the lights. '
                  'You can choose the spacing to suit the lighting effect you want.')
        title = 'INSTALLATION'
    else:
        return None
    locator = rating['locator']
    evidence = {**rating, 'filename': locator['file'], 'section_title': title,
                'page_start': locator['page_start'], 'page_end': locator['page_end']}
    return {'status': 'answered', 'answer': answer, 'evidence': [evidence], 'citations': [1],
            **({'fixture_load': load} if branch_count else {})}


@observe_knowledge_retrieval
def _manual_answer(database, sku, question, ask):
    request = {'sku': sku, 'question': question, 'language': 'en', 'answer_language': 'English'}
    if layout := _pathway_layout_answer(database, sku, question):
        return layout
    if sku in {'SHRSX-05B-02B', 'SHRSX-05G-04B', 'SHRSX-05G-04W', 'SHRSX-05W-02W'} and re.search(
        r'\bindividual(?:ly)?\b|\bone light at a time\b|逐灯|单灯', question, re.I
    ) and re.search(r'\b(?:light|lights|remote|color|mode)\b|遥控|颜色|单灯|逐灯', question, re.I):
        section = ask(database, {**request, 'exact_section_title': 'Other'})
        for evidence in section.get('evidence', []):
            if evidence.get('filename') != 'URTOM室内RGBW-6W小射灯说明书（改）.pdf':
                continue
            steps = re.search(
                r'If you want to program lights individually, unplug the rest of the lights and keep the light '
                r'you want to program\. The lights will remember the color and mode you set\.',
                ' '.join(evidence.get('full_text', '').split()),
                re.I,
            )
            if section['status'] == 'answered' and steps:
                return {**section, 'answer': steps[0], 'evidence': [evidence], 'citations': [1]}
        return {'status': 'not_found', 'reason': 'urtom_individual_setup_unverified'}
    wire_gauge = _wire_gauge_answer(database, request, ask)
    if wire_gauge is not None:
        return wire_gauge
    if (sku.startswith('LVCO-')
            and re.search(r'\b(?:wiring|installation) steps\b', question, re.I)
            and not re.search(r'\b(?:AWG|gauge|video)\b', question, re.I)):
        steps = ask(database, {**request, 'exact_section_titles': ['3.How to Install']})
        if steps['status'] == 'answered':
            return steps
    if (_installation_safety_and_diagnosis(question)
            or (re.search(r'\bsafety guidelines\b', question, re.I)
                and re.search(r'\btrouble[ -]?shooting\b', question, re.I))):
        excerpts = ask(database, {**request, 'exact_section_titles': ['SAFETY GUIDELINES', 'TROUBLE SHOOTING']})
        if excerpts['status'] == 'answered':
            return excerpts
    if re.search(r'\bhow (?:do|can|should) I (?:wire(?: and install)?|connect) (?:my|the|these) '
                 rf'(?:{re.escape(sku)} )?'
                 r'(?:(?:outdoor|landscape|low[- ]voltage) )*(?:lights|(?:light )?fixtures)'
                 r'(?: to the main (?:wire|cable))?\s*\?', question, re.I):
        wiring = ask(database, {**request, 'exact_section_titles': ['Connect Light Fixtures To Main Wire']})
        if wiring['status'] == 'answered':
            return wiring
    modes = []
    if re.search(r'\bphotoeye on[/ ]time off\b', question, re.I) or (
        re.search(r'\b(?:dusk|sunset)\b|黄昏|日落', question, re.I)
        and re.search(r'\b(?:off|shutoff|shut off)\b|关闭|关灯', question, re.I)
        and re.search(r'\b(?:time|scheduled|timer)\b|时间|定时', question, re.I)
    ):
        modes.append('PHOTOEYE ON TIME OFF Mode')
    if re.search(r'\btime on/off\b|\b(?:fixed|specific|set) on and off times?\b|特定时间开启和关闭|定时开关', question, re.I):
        modes.append('TIME ON/OFF Mode')
    if modes:
        sections = [ask(database, {**request, 'question': mode, 'exact_section_title': mode}) for mode in modes]
        if all(section['status']=='answered' for section in sections):
            evidence = [section['evidence'][0] for section in sections]
            return {'status': 'answered', 'answer': '\n\n'.join(section['answer'] for section in sections),
                    'evidence': evidence, 'citations': list(range(1, len(evidence)+1))}
    return ask(database, request)


def _shared_connector_pdf_reply(state, database):
    from agent.manual_attachments import resolve_files
    from .human_review import internal_review

    try:
        with sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True) as db:
            candidates = [sku for sku, in db.execute('''SELECT sku FROM product WHERE active=1
                AND sku LIKE 'LVCO-02-%' ORDER BY sku''')]
        files_by_sku = {sku: resolve_files(database, sku)[1] for sku in candidates}
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        files_by_sku = {}
    hashes = {tuple(file['sha256'] for file in files) for files in files_by_sku.values()}
    if len(hashes) != 1 or len(next(iter(hashes))) != 1:
        return internal_review({**state, 'service_review_reason': 'shared_connector_pdf_unverified'})
    # The attachment approval API takes a catalog key. The hash is identical for every active pack.
    preview_sku = candidates[0]
    file = files_by_sku[preview_sku][0]
    reason = 'manual_shared_connector_pdf_preview'
    classification = normalize_service({'request_purpose': INSTALLATION_USAGE, 'issue_kind': 'other',
        'knowledge_needs': ['usage_guide'], 'knowledge_scope': 'product_specific', 'missing_slots': []},
        current_customer_text(state.get('body_text') or ''))
    return {**state, 'intent': 'A', 'service_classification': classification, 'service_stage': 'knowledge_reply',
            'service_review_reason': reason, 'service_stage_proposal': {'stage': 'knowledge_reply', 'reason': reason},
            'manual_reply': {'status': 'shared_connector_pdf_preview', 'candidate_skus': candidates,
                'attachment_requested': True, 'attachment_sku': preview_sku,
                'attachment_files': [{'filename': file['path'].name, 'page_count': file['pages']}],
                'shared_pdf_sha256': file['sha256']},
            'suggested_actions_zh': ['提交二代接线器共用 PDF 的附件预览，核实并批准后再与草稿一同发送。'],
            'reply_draft': (f'Dear {state.get("customer_name") or "Customer"},\n\n'
                'I found the PDF instructions for the second-generation Fastlock connectors. '
                'We can provide the guide as a PDF.\n\nBest regards,\nLinda\nSUNVIE Support Team')}


def _explicit_document_ids(text):
    from .customer_statements import _identity_parts, _product_ids
    ids = _product_ids(text)
    for match in re.finditer(r'\b(?:sku|asin|model(?:\s+number)?)\s*(?:is\b|[:#])?\s*[A-Za-z0-9][A-Za-z0-9_-]{1,119}', text, re.I):
        for kind, value in _identity_parts(match[0]) or []:
            if kind in ('sku', 'asin', 'model', 'model number') and re.search(r'\d', value):
                ids.add(value.upper())
    return ids


def _shared_explicit_pdf(state, database, text, matches):
    """Offer a common document, without resolving an ambiguous product identity."""
    from agent.manual_attachments import resolve_files
    from agent.rag.request_runtime import record_source_execution

    if len(matches) < 2 or _PREPURCHASE.search(text):
        return None
    selected = ((state.get('service_order_context') or {}).get('selected_item') or {}).get('sku')
    keys = {row['sku'] for row in matches}
    if selected and selected not in keys:
        return None
    # Only explicitly named catalog models qualify. Unknown identifiers remain
    # unresolved and must never inherit the known models' common document.
    tokens = _explicit_document_ids(text)
    aliases = {str(row[key]).upper() for row in matches for key in ('sku', 'seller_sku', 'asin') if row[key]}
    if not tokens or any(not any(
            mentions_product_identity(text, row[key]) for key in ('sku', 'seller_sku', 'asin')) for row in matches):
        return None
    try:
        record_source_execution('product_manual', True, 'common_explicit_model_files_lookup_started')
        products_and_files = [resolve_files(database, row['sku']) for row in matches]
        if any(not product.get('source_version') or not files for product, files in products_and_files):
            return None
        signatures = {tuple(sorted(file['sha256'] for file in files)) for _, files in products_and_files}
        if len(signatures) != 1:
            return None
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return None
    record_source_execution('product_manual', True, 'common_explicit_model_files_hash_verified')
    product, files = products_and_files[0]
    certification = bool(re.search(r'\b(?:UL|ETL|certification|certificat(?:e|es))\b', text, re.I))
    unresolved = sorted(tokens - aliases)
    answer = ('The verified catalog models ' + ' and '.join(sorted(keys)) + ' both use the same PDF installation manual. '
              'We can provide that common guide for those models as a PDF.')
    if unresolved:
        answer += (' The identifier ' + ', '.join(unresolved) + ' and the exact model you purchased remain unverified. '
                   'Could you share the product label so we can confirm the purchased model?')
    if certification:
        answer += ' The manual does not verify the requested certification documents; those still need to be checked separately.'
    return {'status': 'shared_pdf_preview', 'candidate_skus': sorted(keys),
            'identity_confirmed': False, 'certification_verified': False,
            'document_scope_skus': sorted(keys), 'unresolved_identifiers': unresolved,
            'attachment_requested': True, 'attachment_sku': product['sku'],
            'attachment_files': [{'filename': f['path'].name, 'page_count': f['pages']} for f in files],
            'shared_pdf_sha256': next(iter(signatures))[0] if len(next(iter(signatures))) == 1 else None,
            'shared_pdf_sha256s': list(next(iter(signatures))),
            'source_versions': {p['sku']: p['source_version'] for p, _ in products_and_files},
            'answer': answer}


def run(state, *, database=None, ask=None):
    connector_pdf = _connector_pdf_requested(state, database)
    if database is None:
        from app.config import get_settings
        settings = get_settings()
        database = settings.service_manual_catalog_path or settings.db_path
    if connector_pdf:
        return _shared_connector_pdf_reply(state, database)
    if ask is None:
        from agent.manual_workbench import ask

    subject = state.get('subject') or ''
    text = _request_text(state)
    operation, attachment = manual_intent(text)
    try:
        matches, confirmed = _candidates(database, text, state.get('service_order_context') or {})
    except sqlite3.Error:
        matches, confirmed = [], False
        catalog_status = 'unavailable'
    else:
        catalog_status = 'available'
    if attachment and matches:
        tokens = _explicit_document_ids(text)
        known = {str(row[key]).upper() for row in matches for key in ('sku', 'seller_sku', 'asin') if row[key]}
        if not tokens <= known:
            confirmed = False
    details = {'candidate_skus': [row['sku'] for row in matches], 'operation_requested': operation,
               'attachment_requested': attachment, 'attachment_sku': '', 'catalog_status': catalog_status}
    connector_request = _connector_video_request(text)
    prepurchase = not confirmed and bool(_PREPURCHASE.search(text))
    suggested_actions = []
    order_intake_decision = None
    shared = (_shared_explicit_pdf(state, database, text, matches)
              if not confirmed and attachment and not operation else None)
    if shared:
        answer = shared.pop('answer')
        details = shared
        suggested_actions = ['所有明确候选型号的现有说明书文件哈希一致；提交共同 PDF 附件预览，人工批准后再发送。型号与认证资料仍未核实。']
    elif not confirmed and {row['sku'] for row in matches} == {'KT-W8PA', 'KTW-W8PA'} and _PATHWAY_BRANCH_COUNT.search(text):
        details['status'] = 'confirm_listing'
        answer = ('Could you share the product listing so we can confirm which kit and transformer you are considering? '
                  'KT-W8PA and KTW-W8PA are different kit numbers.')
        layout = _pathway_layout_answer(database, 'KTW-W8PA', text)
        if layout and layout.get('fixture_load'):
            answer += (f' If you mean KTW-W8PA, {layout["fixture_load"]}. That does not establish '
                       'whether the included transformer supports both runs.')
            details['sources'] = [{key: row[key] for key in ('filename', 'section_title', 'page_start', 'page_end')}
                                  for row in layout['evidence']]
    elif prepurchase:
        details['status'] = 'confirm_model'
        answer = ('Which kit are you considering? Please share its model or product link so we can check the lead length '
                  'and which extension or connector options are compatible.')
    elif connector_request and not confirmed:
        from .business_policy import known_orders
        from .order_intake import decide, order_question

        decision = decide(state, required=True)
        if decision and decision['action'] == 'request_order':
            order_intake_decision = {**decision, 'goal': 'identify_product', 'resume_target': 'manual_reply'}
        details['status'] = 'confirm_model'
        answer = ('We need to verify which connector model is associated with the order information you provided.'
                  if known_orders(state) else
                  order_question(order_intake_decision) if order_intake_decision else
                  'Could you please share the connector model so we can check the applicable installation guide?')
    elif not confirmed and attachment and _manual_pdf_download_requested(text):
        details['status'] = 'confirm_model'
        model = 'the transformer model number' if _FAMILY.search(text) else 'the model number'
        answer = ('Thanks for letting us know the download did not open. '
                  f'Could you share {model} or the product link so we can find the right PDF manual?')
        suggested_actions = ['请客户提供产品型号或商品链接，再核对对应的 PDF 说明书。']
    elif not confirmed:
        from .business_policy import known_orders
        from .order_intake import decide, order_question

        decision = decide(state, required=True)
        if decision and decision['action'] == 'request_order':
            order_intake_decision = {**decision, 'goal': 'identify_product', 'resume_target': 'manual_reply'}
        details['status'] = 'confirm_model'
        introduction = ('There are different versions of the SUNVIE 120W low-voltage transformer, and their '
                        'timer controls differ. ' if len(matches) > 1 and '120' in _WATTS.findall(text)
                        and _FAMILY.search(text) and re.search(r'\bsunvie\b', text, re.I) else '')
        answer = introduction + (
            'We need to verify which model is associated with the order information you provided.'
            if known_orders(state) else
            order_question(order_intake_decision) if order_intake_decision else
            'Could you share the model number so we can find the right instructions?')
        if operation and introduction:
            answer += (' Once we confirm the model, we can check which settings your unit supports and '
                       'walk you through turning the lights on at dusk with a scheduled shutoff, or setting fixed on and off times.')
    else:
        product = matches[0]
        sku = product['sku']
        details['sku'] = sku
        details['status'] = 'attachment_preview' if attachment and product['has_file'] else 'manual_unavailable'
        answer = ''
        if operation and _INSTALLATION_VIDEO_REQUEST.search(text) and not connector_request:
            details['status'] = 'installation_video_unverified'
            answer = 'We need to verify which installation video applies to your model before sharing a link.'
        elif operation:
            try:
                result = _manual_answer(database, sku, text.strip()[:2000] or subject, ask)
            except Exception as error:
                from .run_budget import BudgetExceeded
                if isinstance(error, BudgetExceeded):
                    raise
                result = {'status': 'retrieval_failed', 'error_type': type(error).__name__}
            details['status'] = result['status']
            details['error_type'] = result.get('error_type')
            details['retrieval_reason'] = result.get('reason')
            suggested_actions = result.get('suggested_actions_zh') or []
            details['sources'] = [{key: result['evidence'][i-1].get(key) for key in
                                   ('filename', 'section_title', 'page_start', 'page_end')}
                                  for i in result.get('citations', [])]
            for source, i in zip(details['sources'], result.get('citations', [])):
                evidence = result['evidence'][i-1]
                if 'printed_page_start' in evidence:
                    source.update(printed_page_start=evidence['printed_page_start'],
                                  printed_page_end=evidence['printed_page_end'])
            answer = re.sub(r' *\[\d+(?:\s*,\s*\d+)*\]', '', result.get('answer') or '')
            if connector_request:
                sources = result.get('evidence') or []
                applicable = (sku.startswith('LVCO-') and product['has_file'] and result['status'] == 'answered'
                              and not _excludes_12_awg(sources)
                              and any(sources[i-1].get('filename')
                                      and _GAUGE_12.search(sources[i-1].get('text') or '')
                                      and re.search(r'install|connect|wiring', sources[i-1].get('section_title') or '', re.I)
                                      for i in result.get('citations', [])))
                if applicable:
                    details['attachment_sku'] = sku
                    answer = ('The installation guide for your connector model includes instructions for a '
                              '12 AWG main cable. Please refer to the installation section of that guide.')
                else:
                    details.update(status='applicable_guide_unverified', attachment_sku='')
                    answer = ('We need to verify the installation instructions for your connector model '
                              'and 12 AWG main cable before recommending any steps.')
            if not answer:
                answer = 'We need to verify the instructions for your specific model before recommending any steps.'
        if attachment:
            if product['has_file'] and (not connector_request or details['status'] != 'applicable_guide_unverified'):
                details['attachment_sku'] = sku
            else:
                answer = (answer+'\n\n' if answer else '')+'We need to verify which manual is available for your model.'
        if not answer:
            answer = 'Thank you for reaching out. We have located the user manual for your model.'
        if details['attachment_sku']:
            details['attachment_files'] = _attachment_files(database, details['attachment_sku'])
            if attachment and not operation and details['attachment_files']:
                from .return_address_reply import _lookup

                try:
                    template = _lookup('m2-000033')
                except Exception:
                    template = {}
                source = template.get('source_reply') or template.get('original_text') or ''
                if template.get('record_id') == 'm2-000033' and 'attached the user manual' in source.lower():
                    details['attachment_template_id'] = 'm2-000033'
                    answer = 'Please find the user manual for your model attached.'
    stage = 'knowledge_reply' if shared else 'clarifying_product' if not confirmed else 'knowledge_reply'
    if details['status'] in ('applicable_guide_unverified', 'installation_video_unverified', 'manual_section_unverified'):
        stage = 'manual_review'
    classification = normalize_service({
        'request_purpose': INSTALLATION_USAGE, 'issue_kind': 'other',
        'knowledge_needs': ['usage_guide'], 'knowledge_scope': 'product_specific',
        'missing_slots': [] if confirmed else ['product'],
    }, text)
    return {**state, 'intent': 'A', 'service_classification': classification,
            **({'order_intake': {**order_intake_decision, 'question': order_question(order_intake_decision)}} if order_intake_decision else {}),
            'service_stage': stage, 'manual_reply': details,
            'service_stage_proposal': {'stage': stage, 'reason': 'manual_prepurchase_confirm_model' if prepurchase else 'manual_'+details['status']},
            **({'suggested_actions_zh': ['请客户提供看中的套装型号或商品链接，再核对适用的接线配件。']} if prepurchase else {}),
            **({'suggested_actions_zh': suggested_actions} if suggested_actions else {}),
            'reply_draft': f"Dear {state.get('customer_name') or 'Customer'},\n\n{answer}\n\nBest regards,\nLinda\nSUNVIE Support Team"}
