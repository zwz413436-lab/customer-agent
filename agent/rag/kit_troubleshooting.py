"""Approved first-turn evidence for a verified transformer in a failed kit."""

import re

from .product_identity import kit_wide_outage, reported_power

TEMPLATE_ID = 'm2-000122'
_RESET = 'Unplug the transformer from the outlet, wait about 5 minutes, then plug it back in.'
_CHECK = ('With the power on, check whether the display lights up, then press the button again '
          'to see whether the duration setting cycles.')
_VIDEO_CONDITION = 'If the display stays blank or the button still does not respond after the power cycle'
_VIDEO_REQUEST = 'Could you please send us a video showing this issue for our verification?'


def eligible(query, identity):
    from .fault_intake_fields import replacement_requested

    sku = identity.get('sku')
    if (not identity.get('parent_sku') or identity.get('conflicts')
            or sku not in ('LVT-MH-60W', 'LVT-MH-100W')
            or identity.get('model') not in ('', sku)
            or not any(c.get('sku') == sku and c.get('verified') is True and c.get('component_type') == 'transformer'
                       for c in identity.get('components', ()))
            or not kit_wide_outage(query) or replacement_requested(query)
            or re.search(r'\b(?:refund|return|breaker|GFCI|smoke|sparks?|burn\w*|shock\w*|exposed|'
                         r'unplug\w*|power[ -]?cycl\w*|reset\w*|plugged (?:it )?back in|'
                         r'not (?:the |my )?whole|only (?:some|one|two)|'
                         r'if (?:all|both|none|the (?:whole |entire )?system))\b', query, re.I)):
        return False
    stated_power = reported_power(query)
    return stated_power is None or stated_power == (identity.get('specs') or {}).get('power_w')


def approved_template():
    from agent.graph.return_address_reply import _lookup

    row = _lookup(TEMPLATE_ID)
    source = row.get('reply') or ''
    if row.get('record_id') != TEMPLATE_ID or not all(
            fragment in source for fragment in (_RESET, _CHECK, _VIDEO_CONDITION, _VIDEO_REQUEST)):
        return None
    return {**row, 'reply': f'{_RESET}\n{_CHECK}\n{_VIDEO_CONDITION}, please share a short video.'}


def draft_step(evidence, *, media_present):
    for row in evidence:
        if (row.get('scope_status') == 'verified' and row.get('authority') == 'approved_reference'
                and row.get('source_type') == 'customer_template'
                and row.get('canonical_id', '').startswith(TEMPLATE_ID + ':')
                and _RESET in (row.get('supported_quote') or '') and _CHECK in row['supported_quote']):
            number = row['citation_number']
            media = (' If the display stays blank or the button does not respond, please share a short video showing '
                     'what happens.') if not media_present else ''
            return f'Please {_RESET[0].lower() + _RESET[1:]} {_CHECK.replace("check whether", "please check whether", 1)} [{number}]{media}'
    return None
