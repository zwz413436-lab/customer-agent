"""Read-only mail inputs for ordinary experts. Budgets count serialized characters."""
from copy import deepcopy
import json

from .case_fact_projection import bound
from .case_fact_record import digest
from .mail_context import read_scoped_history
from .service_flow import current_customer_text


def _binding(state):
    keys = ('conversation_id', 'message_id', 'subject', 'body_text', 'customer_email',
            'from_email', 'to_email', 'email_time')
    return digest({key: state[key] for key in keys if key in state})


def scoped_thread_id(state):
    return 'mail-turn-v1:' + _binding(state)


def prepare_mail_context(state, db, mode=None):
    if mode is None:
        from app.config import get_settings
        mode = getattr(get_settings(), 'mail_context_mode', 'off')
    if mode not in ('observe', 'enforce'):
        return state
    try:
        sources = read_scoped_history(db, state)
    except Exception:
        return unavailable_mail_context(state, mode, 'provider_failed')
    context = {**sources, 'mode': mode, 'turn_binding': _binding(state)}
    return refresh_mail_context({**state, 'mail_context': context})


def unavailable_mail_context(state, mode, reason):
    """Retain the current input without retrying optional storage."""
    sources = {'schema_version': 1, 'anchor': None, 'history': [], 'gaps': [],
                   'current': {'message_id': state.get('message_id'), 'body_text': state.get('body_text') or '',
                               'subject': state.get('subject') or '', 'source': 'current_input',
                               'text': current_customer_text(state.get('body_text') or ''), 'archive_verified': False},
                   'availability': {'status': 'unavailable', 'reason': reason}}
    context = {**sources, 'mode': mode, 'turn_binding': _binding(state)}
    return refresh_mail_context({**state, 'mail_context': context})


def _fact_reference(state):
    record = state.get('case_progress') or {}
    if not record:
        return {'facts_status': 'missing'}
    try:
        valid = bound(state)
    except (AttributeError, TypeError, ValueError, KeyError):
        valid = False
    if not valid or not (state.get('mail_context') or {}).get('anchor'):
        return {'facts_status': 'stale'}
    active = {r['message_id']: r for r in state['mail_context']['history'] if r['scope'] == 'active'}
    ids = {state.get('message_id'), *active}
    if not set(record.get('history_message_ids') or []).issubset(ids):
        return {'facts_status': 'source_mismatch'}
    for sent in record.get('sent_history') or []:
        row = active.get(sent.get('message_id')) or {}
        if not row.get('delivery_proof') or row['delivery_proof'] != sent.get('delivery_proof'):
            return {'facts_status': 'source_mismatch'}
    return {'facts_status': 'bound', 'facts_schema_version': record['facts_schema_version'],
            'facts_sha256': record['facts_sha256']}


def _lookup_binding(state):
    keys = ('order_ids', 'service_order_context', 'service_product_context', 'product_sku')
    return digest({key: state.get(key) for key in keys})


def refresh_mail_context(state):
    context = state.get('mail_context')
    if not context:
        return state
    return {**state, 'mail_context': {**context, 'lookup_binding': _lookup_binding(state),
                                     'fact_reference': _fact_reference(state)}}


def validate_mail_context(state):
    context = state.get('mail_context') or {}
    return bool(context and context.get('turn_binding') == _binding(state)
                and context.get('lookup_binding') == _lookup_binding(state)
                and context.get('fact_reference') == _fact_reference(state))


def project_mail_context(state, purpose, budget):
    """Return detached, active-only inputs, or None for a non-enforced turn."""
    context = state.get('mail_context') or {}
    if context.get('mode') != 'enforce':
        return None
    current = {'message_id': state.get('message_id'), 'text': current_customer_text(state.get('body_text') or ''),
               'subject': state.get('subject') or '', 'source': 'current_input'}
    if purpose == 'reply':
        from .mail_classification_input import scoped_current_text
        current['text'] = scoped_current_text(state.get('body_text'))
    view = {'purpose': purpose, 'availability': dict(context['availability']), 'current': current,
            'anchor': deepcopy(context.get('anchor')), 'history': [], 'background': [], 'facts': {}, 'omissions': []}
    if _binding(state) != context['turn_binding']:
        view.update(availability={'status': 'unavailable', 'reason': 'turn_changed'}, anchor=None, facts_status='stale')
        return view
    ref = _fact_reference(state)
    if ref != context.get('fact_reference') or context.get('lookup_binding') != _lookup_binding(state):
        ref = {'facts_status': 'stale'}
    view.update(ref)
    active = [r for r in context['history'] if r['scope'] == 'active']
    allowed = {current['message_id'], *(row['message_id'] for row in active)}

    def fits():
        return len(json.dumps(view, ensure_ascii=False, default=str)) <= budget

    if not fits():
        view['availability'] = {'status': 'unavailable', 'reason': 'required_input_exceeds_budget'}
        view['omissions'].append('current_retained_in_full')
        return view
    if ref['facts_status'] == 'bound':
        facts = state['case_progress']['facts']
        for key in ('order_ids', 'verified_order', 'verified_item', 'catalog_product', 'customer_goal',
                    'requested_quantity', 'affected_quantity', 'reported_product'):
            item = facts.get(key) or {}
            if item.get('source_message_id') in allowed:
                view['facts'][key] = deepcopy(item)
                if not fits():
                    del view['facts'][key]
                    view['omissions'].append('facts_budget')
                    break
    if purpose == 'reply':
        from .mail_reply_input import bounded_history
        if ref['facts_status'] == 'bound':
            facts = state['case_progress']['facts']
            derived = [facts.get('pending_request') or {}, *(facts.get('commitments') or [])]
            delivered = {r['message_id'] for r in active if r.get('verification') == 'delivered_support_message'
                         and r.get('delivery_proof')}
            view['required_delivery_ids'] = list(dict.fromkeys(r['source_message_id'] for r in derived
                                                   if r.get('source_message_id') in delivered))
        if any(r['scope'] == 'background' for r in context['history']):
            view['omissions'].append('background_excluded_from_reply')
        return bounded_history(view, active, budget)
    background = [r for r in context['history'] if r['scope'] == 'background']
    for group, rows in [('history', active), ('background', background)]:
        for row in reversed(rows):
            entry = {key: deepcopy(row[key]) for key in ('message_id', 'text', 'subject', 'scope', 'direction',
                     'verification', 'email_time', 'delivery_proof', 'scope_proof') if key in row}
            view[group].insert(0, entry)
            if not fits():
                view[group].pop(0)
                view['omissions'].append(group + '_budget')
                return view
    return view
