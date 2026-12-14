"""One relational customer quantity report, with object, units and provenance.

Reported totals are never verified catalog, BOM or purchase quantities.
"""
import re


_WORDS = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split()
_NUMBER = r'(?:\d{1,3}|' + '|'.join(_WORDS[1:]) + r')'
_NOUN = r'(?:pathway lights?|path lights?|spotlights?|floodlights?|lights?|lamps?|fixtures?|bulbs?|connectors?|transformers?|photocells?|remotes?)'
_FAILURE = r'(?:(?:do|does|did|will) not (?:work|turn on)|don[’\x27]?t (?:work|turn on)|(?:are|is) (?:not working|broken|faulty|dead)|(?:have )?(?:failed|stopped working))'
_PAIRS = (
    re.compile(rf'\b(?P<affected>{_NUMBER})\s+of\s+(?:(?:the|my|our)\s+)?(?P<total>{_NUMBER})\s+'
               rf'(?P<object>{_NOUN})\s+(?:of them\s+)?{_FAILURE}', re.I),
    re.compile(rf'\bout of\s+(?:(?:the|my|our)\s+)?(?P<total>{_NUMBER})'
               rf'(?:\s+(?P<object>{_NOUN}))?\s*,?\s+(?P<affected>{_NUMBER})\s+of them\s+{_FAILURE}', re.I),
)


def _number(value):
    return int(value) if value.isdigit() else _WORDS.index(value.casefold())


def _object(text):
    names = {match[0].casefold().rstrip('s') for match in re.finditer(r'\b' + _NOUN + r'\b', text, re.I)}
    names = {'pathway light' if name == 'path light' else 'light' if name in ('lamp', 'fixture') else name for name in names}
    specific = names - {'light'}
    if len(specific) == 1 and names <= specific | {'light'}:
        name = next(iter(specific))
    elif len(names) == 1:
        name = next(iter(names))
    else:
        return None
    light = name in ('light', 'pathway light', 'spotlight', 'floodlight', 'bulb')
    return {'role': 'light' if light else name, 'description': name,
            'unit': 'fixture' if light else 'part'}


def extract(text, source_message_id):
    """Read asserted affected-of-total relations; never infer totals from boxes."""
    from .customer_statements import _reports_resolved
    text = text or ''
    # Keep offsets and punctuation while excluding attributed quotations from
    # assertions and from pronoun-object anchors.
    assertions = re.sub(r'"[^"\n]*"|“[^”]*”', lambda m: ' ' * len(m[0]), text)
    reports = []
    for sentence in re.finditer(r'[^.!?。！？\n]+[.!?。！？]?', assertions):
        clause = sentence[0]
        if ('?' in clause or '？' in clause
                or re.match(r'\s*(?:can|could|would|will|do|does|is|are)\s+(?:you|it|there|these|the)\b', clause, re.I)
                or re.search(r'\b(?:if|suppose|hypothetically|would|might|could fail)\b', clause, re.I)):
            continue
        if _reports_resolved(clause) and re.search(r'\ball\b', clause, re.I):
            recovered = _object(clause)
            if recovered:
                reports = [row for row in reports if row['object']['role'] != recovered['role']
                           or recovered['description'] not in ('light', row['object']['description'])]
        for pattern in _PAIRS:
            for match in pattern.finditer(clause):
                affected, total = _number(match['affected']), _number(match['total'])
                obj = _object(match['object'] or assertions)
                if not obj or not 0 < affected <= total:
                    continue
                report = {'object': obj, 'affected': {'value': affected, 'unit': obj['unit']},
                    'total': {'value': total, 'unit': obj['unit']}, 'source_message_id': source_message_id,
                    'verification': 'customer_reported', 'quote': text[sentence.start():sentence.end()].strip(),
                    'object_quote': match['object'] or next(re.finditer(r'\b' + _NOUN + r'\b', assertions, re.I))[0]}
                if not any(row['object'] == obj and row['affected'] == report['affected']
                           and row['total'] == report['total'] for row in reports):
                    reports.append(report)
    return reports


def bound(state):
    """Consume the same scoped report in the pilot, intake and policy owner."""
    from .service_flow import current_customer_text
    progress = state.get('case_progress') or {}
    from .case_fact_projection import bound as bound_case, canonical_present
    if canonical_present(state):
        if not bound_case(state):
            return None
    fact = (progress.get('facts') if canonical_present(state) else progress.get('slots') or {}).get('component_quantity_report') or {}
    report = fact.get('value') or {}
    allowed = {state.get('message_id'), *(progress.get('history_message_ids') or [])}
    if (progress.get('current_message_id') != state.get('message_id')
            or progress.get('conversation_id') != state.get('conversation_id')
            or progress.get('current_customer_message') != current_customer_text(state.get('body_text') or '')
            or fact.get('verification') != 'customer_reported' or fact.get('source_message_id') not in allowed
            or not isinstance(report, dict) or report.get('verification') != 'customer_reported'
            or report.get('source_message_id') != fact.get('source_message_id') or report.get('status') == 'conflicting'):
        return None
    affected, total, obj = report.get('affected') or {}, report.get('total') or {}, report.get('object') or {}
    if (type(affected.get('value')) is not int or type(total.get('value')) is not int
            or not 0 < affected['value'] <= total['value']
            or affected.get('unit') != total.get('unit') or affected.get('unit') != obj.get('unit')):
        return None
    if fact.get('source_message_id') != state.get('message_id'):
        from .customer_statements import _reports_resolved
        for clause in re.split(r'(?<=[.!?])\s+|\n+', progress.get('current_customer_message') or ''):
            if (_reports_resolved(clause) and re.search(r'\ball\b', clause, re.I)
                    and (recovered := _object(clause)) and recovered['role'] == obj.get('role')
                    and recovered['description'] in ('light', obj.get('description'))):
                return None
    # A fresh incompatible count is not permission to reuse an older fraction.
    fresh = (progress.get('facts') if canonical_present(state) else progress.get('slots') or {}).get('affected_quantity') or {}
    if (fresh.get('source_message_id') == state.get('message_id')
            and fact.get('source_message_id') != state.get('message_id')
            and fresh.get('value') != affected['value']):
        return None
    return report


def analyze(text, source_message_id):
    """Keep a rejected relation distinct from an absent, unrecognized report."""
    reports = extract(text, source_message_id)
    if len(reports) == 1:
        return reports[0]
    if reports:
        return {'status': 'conflicting', 'reports': reports,
                'source_message_id': source_message_id, 'verification': 'customer_reported', 'quote': text}
    from .customer_statements import _reports_resolved
    assertions = re.sub(r'"[^"\n]*"|“[^”]*”', '', text or '')
    if (_reports_resolved(assertions) and re.search(r'\ball\b', assertions, re.I)
            and (obj := _object(assertions))):
        return {'status': 'reported_resolved', 'object': obj, 'source_message_id': source_message_id,
                'verification': 'customer_reported', 'quote': text}
    if any(pattern.search(text or '') for pattern in _PAIRS):
        return {'status': 'not_asserted', 'source_message_id': source_message_id,
                'verification': 'not_asserted', 'quote': text}
    return None


def fact(report, field):
    """Project a reported member without losing the relation's object/source."""
    return {**report[field], 'source_message_id': report['source_message_id'], 'state': 'reported',
            'verification': 'customer_reported', 'quote': report['quote'], 'object': report['object']}
