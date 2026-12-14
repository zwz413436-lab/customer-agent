"""Classification consumes the same detached mail sources in both prompt formats."""
import json
import re

from .mail_context_provider import project_mail_context

SOURCE_RULES = ('The current request, corrections, cancellation and independent questions after thanks take priority. '
                'If the customer only supplies a requested detail, continue the active issue using delivered support '
                'requests and customer reports. Background cannot establish current facts. Unavailable history is unknown.')


def fits_input(system, user, output_tokens, window):
    # Byte-level upper estimate for ordinary text; reserve extra role/template framing.
    return len(system.encode('utf-8')) + len(user.encode('utf-8')) + output_tokens + 128 <= window


def scoped_current_text(body):
    """Recover an explicitly marked correction immediately following a quoted line."""
    from .service_flow import current_customer_text
    body = body or ''
    current = current_customer_text(body)
    header = re.search(r'(?im)^[ \t]*(?:On [^\n]+ wrote:|From:|发件人[：:]|[- ]*Original Message[- ]*'
                       r'|[- ]*Forwarded message[- ]*|On (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b[^\n]*\n[ \t]*wrote:)'
                       r'[^\n]*$', body)
    if header:
        inline = re.findall(r'(?im)^[ \t]*>[^\n]*\n[ \t]*((?:Correction[ \t]*:|更正[：:])[^\n]+)', body[header.end():])
        if inline:
            current = '\n'.join([current, *inline]).strip()
    return current


def continuation_sources(view):
    """Verified support request plus a narrow, detail-only answer from this turn."""
    from .customer_statements import _identity_parts
    from .after_sales_followup import _CONTACT_CHANGE, _CONTACT_PHONE_ONLY, _CONTACT_NAME, _PHONE, _SHIPMENT_PROMISE
    if view['availability'].get('status') != 'available':
        return []
    text = re.sub(r'(?im)\n+Sent from my (?:iPhone|Android)\s*$', '', view['current']['text']).strip()
    if (not text or re.search(r'[?？]|\b(?:correction|new|different|also|but|instead|cancel)\b', text, re.I)
            or _CONTACT_CHANGE.search(text)):
        return []
    rows = view['history']
    if not rows or rows[-1].get('verification') != 'delivered_support_message' or not rows[-1].get('delivery_proof'):
        return []
    request = rows[-1]['text']
    request_words = r'\b(?:send|confirm|share|provide|need|what is)\b'
    if _SHIPMENT_PROMISE.search(request) and not re.search(r'\b(?:address|phone)\b', request, re.I):
        earlier = next((r for r in reversed(rows[:-1]) if r.get('verification') == 'delivered_support_message'), {})
        request = earlier.get('text', '') if earlier.get('delivery_proof') else ''
    if not re.search(request_words, request, re.I):
        return []
    address_block = re.fullmatch(
        rf'(?:{_CONTACT_NAME}\n)?\d{{1,6}} [\w .-]{{2,75}}\n'
        rf'[A-Za-z .-]{{2,45}},\s*[A-Za-z]{{2}}\.?\s+\d{{5}}(?:-\d{{4}})?(?:\n{_PHONE})?',
        '\n'.join(line.strip() for line in text.splitlines() if line.strip()))
    street = re.fullmatch(r'(?:(?:here is |this is )?(?:my |the )?(?:shipping )?address[ :]+)?'
                          r'\d{1,6} (?:[\w.-]+ ){1,6}(?:road|rd|street|st|avenue|ave|lane|ln|drive|dr)'
                          r'\.?(?:, [A-Za-z .]+,? [A-Z]{2} \d{5}(?:-\d{4})?)?[.!]?', text, re.I)
    if not (((street or address_block) and re.search(r'\baddress\b', request, re.I))
            or (_CONTACT_PHONE_ONLY.fullmatch(text) and re.search(r'\bphone\b', request, re.I))
            or (_identity_parts(text) and re.search(r'\b(?:order|model|sku|asin)\b', request, re.I))):
        return []
    return [r for r in rows[:-1] if r.get('verification') == 'customer_reported']


def scoped_input(state, source):
    view = project_mail_context(state, 'classification', 12000)
    if view is None:
        return None
    if view['availability'].get('reason') == 'required_input_exceeds_budget':
        view['availability'] = dict(state['mail_context']['availability'])
        view['omissions'].append('required_input_exceeds_budget')
    view['current']['text'] = scoped_current_text(source)
    if view['background']:
        view['background'] = []
        view['omissions'].append('background_excluded_from_classification')
    return view


def render(view):
    return json.dumps(view, ensure_ascii=False, separators=(',', ':'), default=str)


def compact_input(data, view, system, window):
    data = json.loads(data)
    for key in ('subject', 'current_email', 'linked_statement', 'prior_customer_context'):
        data.pop(key, None)
    data = {key: value for key, value in data.items() if value not in (None, {}, [], '')}
    anchor = view.get('anchor')
    if anchor:
        view['anchor'] = {key: anchor[key] for key in ('conversation_id', 'position', 'email_time') if key in anchor}
    view['history'] = [{key: row[key] for key in ('message_id', 'verification', 'text', 'delivery_proof')
                        if key in row} for row in view['history']]
    data['mail_context'] = view
    data['source_rules'] = ('Current corrections, cancellations and new questions override history. '
                            'A requested detail continues the active issue. Unavailable history is unknown.')
    # Prefer removing expensive optional catalog detail before dropping mail evidence.
    if not fits_input(system, render(data), 480, window):
        products = [*data.get('order_items', []), data.get('selected_item', {}), data.get('catalog', {})]
        for field in ('specs', 'issue_candidates'):
            if any(field in product for product in products):
                for product in products:
                    product.pop(field, None)
                view['omissions'].append(field + '_model_budget')
                if fits_input(system, render(data), 480, window):
                    return render(data)
    history = view['history']
    initial_report = next((row for row in history if row.get('verification') == 'customer_reported'), None)
    last_support = next((row for row in reversed(history)
                         if row.get('verification') == 'delivered_support_message'), None)
    while True:
        prompt = render(data)
        if fits_input(system, prompt, 480, window):
            return prompt
        optional = next((row for row in history if row is not initial_report and row is not last_support), None)
        if optional is not None:
            history.remove(optional)
            reason = 'history_model_budget'
        elif view['facts']:
            view['facts'].popitem()
            reason = 'facts_model_budget'
        else:
            return None
        if reason not in view['omissions']:
            view['omissions'].append(reason)
