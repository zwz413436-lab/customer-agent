"""Recognize order identifiers, retaining conservative rules for repairs."""

import re
import unicodedata


_EXACT = re.compile(r'\b(?:\d{3}-\d{7}-\d{7}|SV\d{4,})\b', re.I)
_WALMART_REFERENCE = re.compile(r'(?<![A-Za-z0-9_])(?<![0-9]-)[0-9]{15}(?![A-Za-z0-9_]|-[0-9])')
_LABEL = r'\b(?:amazon\s+)?order(?:\s+(?:number|id))?\s*[:#]\s*'
_MISSING_SEPARATOR = re.compile(_LABEL + r'(\d{10}-\d{7}|\d{3}-\d{14})(?![\w-])', re.I)
_GLUED_ORDER_SENTENCE = re.compile(
    r'\b(?:amazon\s+)?order\s+(?:number|id)\s*[:#]?\s*(\d{3}-\d{7}-\d{7})'
    r'(?=(?:I|We|My|Our)\s+[a-zA-Z])', re.I)
_DASHES = str.maketrans({dash: '-' for dash in '‐‑‒–—−'})
_ORDER_SUBJECT = re.compile(
    r'^\s*(?:re\s*:\s*)*(?:(?:(?:amazon|walmart|shopify)\s+)?order(?:\s+(?:number|id))?\s*[:#]?\s*(?=\d|SV\d)'
    r'|\d{3}-\d{7}-\d{7}\s*$)', re.I,
)


def _text(value):
    return unicodedata.normalize('NFKC', value or '').translate(_DASHES)


def _restore(number):
    digits = number.replace('-', '')
    return f'{digits[:3]}-{digits[3:10]}-{digits[10:]}'


def extract_order_ids(text):
    text = _text(text)
    matches = [(m.start(), m[0].upper()) for m in _EXACT.finditer(text)]
    matches.extend((m.start(), m[0]) for m in _WALMART_REFERENCE.finditer(text))
    matches.extend((m.start(), _restore(m[1])) for m in _MISSING_SEPARATOR.finditer(text))
    matches.extend((m.start(1), m[1]) for m in _GLUED_ORDER_SENTENCE.finditer(text))
    return list(dict.fromkeys(value for _, value in sorted(matches)))


def subject_order_ids(subject):
    """Use explicit order subjects, excluding product or media URLs."""
    text = _text(subject)
    if not _ORDER_SUBJECT.match(text):
        return []
    return extract_order_ids(re.sub(r'https?://\S+', '', text, flags=re.I))


def restored_order_only(text):
    match = _MISSING_SEPARATOR.fullmatch(_text(text).strip().rstrip('.'))
    return _restore(match[1]) if match else ''
