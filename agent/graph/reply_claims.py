"""Conservative checks on customer-facing claims before a draft is saved."""

import re


_ACTION = (
    r'forwarded|escalated|submitted|approved|issued|processed|processing|'
    r'shipped|dispatched|sent|arranged|scheduled|cancelled|canceled|refunded|placed'
)
_TARGET = (
    r'case|request|issue|ticket|refund|replacement|shipment|package|return|label|'
    r'order|callback|call|technical support|support team|team|it|this'
)
_ACTIVE = re.compile(
    rf"\b(?:we(?:['’](?:ve|re))?|our (?:team|support team))\s+(?:have\s+|are\s+)?"
    rf"(?:already\s+|currently\s+)?(?:{_ACTION})\b[^.!?\n]{{0,100}}\b(?:{_TARGET})\b",
    re.I,
)
_COORDINATED = re.compile(
    rf"\bwe\b[^.!?\n]{{1,90}}\band\s+(?:have|are)\s+(?:already\s+|currently\s+)?"
    rf"(?:{_ACTION})\b[^.!?\n]{{0,100}}\b(?:{_TARGET})\b",
    re.I,
)
_PASSIVE = re.compile(
    rf"\b(?P<target>{_TARGET})\s+(?:(?:has(?:\s+already)?(?:\s+been)?|was|is\s+(?:being|already|now))\s+"
    rf"(?P<action>{_ACTION})|is\s+(?:in progress|underway))\b",
    re.I,
)
_CONDITIONAL = re.compile(r"\b(?:if|whether|once|after|when)\b[^.!?\n]*$", re.I)
_RETURN_ROUTE = re.compile(
    r"\b(?:amazon(?:\.com)?\s+order(?:s| page)?|your orders|return cent(?:er|re)|"
    r"(?:walmart|amazon|sunvie|ebay|target)(?:\.com)?\s+(?:returns?|order)\s+(?:page|portal|desk|counter)|"
    r"return portal|(?:ship|send|mail|drop)\s+(?:it|the (?:item|package|product))\s+"
    r"(?:back\s+)?(?:to|at)\b|use\s+(?:the|this|our)\s+(?:return (?:address|link|label)|prepaid label))",
    re.I,
)
_AMAZON_ROUTE = re.compile(r'\b(?:amazon(?:\.com)?\s+order(?:s| page)?|your orders)\b', re.I)
_STREET_ADDRESS = re.compile(r"\b\d{1,6}\s+(?:[\w.'-]+\s+){1,6}(?:street|st|road|rd|avenue|ave|drive|dr|lane|ln)\b", re.I)


def draft_claim_error(text, *, channel=None, original_order_shipped=False, approved_return_path=False):
    """Replacement and refund proposals do not establish execution."""
    for pattern in (_ACTIVE, _COORDINATED, _PASSIVE):
        for match in pattern.finditer(text):
            if (pattern is _PASSIVE and original_order_shipped and match['target'].lower() == 'order'
                    and (match['action'] or '').lower() in ('shipped','dispatched')
                    and not re.search(r'\b(?:replacement|reshipment)\s+$', text[:match.start()], re.I)):
                continue
            prefix = re.split(r'[.!?\n]', text[:match.start()])[-1]
            if not _CONDITIONAL.search(prefix):
                return 'draft_operation_unverified'
    for clause in re.split(r'(?<=[!?])\s+|(?<=\.)\s+|\n', text):
        if not re.search(r'\breturns?\b', clause, re.I):
            continue
        if re.search(r'https?://', clause, re.I) or _STREET_ADDRESS.search(clause):
            return 'draft_return_path_unverified'
        for match in _RETURN_ROUTE.finditer(clause):
            if not approved_return_path or channel != 'amazon' or not _AMAZON_ROUTE.fullmatch(match[0]):
                return 'draft_return_path_unverified'
    if channel is None and re.search(r'\breturn\b', text, re.I) and _STREET_ADDRESS.search(text):
        return 'draft_return_path_unverified'
    return None
