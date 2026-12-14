"""Deterministic cross-node checks shared by runtime snapshots and replay gate."""
from . import knowledge_state


def current_failed_checks(state):
    slots = state.get('fault_slot_pilot') or {}
    return [row for row in slots.get('checks') or []
            if row.get('source_message_id') == state.get('message_id')
            and (row.get('value') or {}).get('result') == 'still_failing']


def verified_slot_handoff(state, item):
    """Accept reported checks only for the current, verified case and item."""
    from .fault_slot_warranty import _case_item

    slots = state.get('fault_slot_pilot') or {}
    facts = (state.get('service_followup') or {}).get('remedy_handoff') or {}
    verified = _case_item(state, slots)
    checks = current_failed_checks(state)
    return bool(verified and checks and facts.get('diagnostic_status') == 'customer_reported'
                and facts.get('diagnostic_result') == 'still_failing'
                and facts.get('observation_message_id') == state.get('message_id')
                and facts.get('order_id') == item.get('order_id') == verified.get('order_id')
                and str(facts.get('order_item_id')) == str(item.get('item_id')) == str(verified.get('item_id'))
                and facts.get('sku') == item.get('sku') == verified.get('sku')
                and facts.get('completed_checks') == checks)


def violations(state):
    errors = [{'node': 'knowledge_state', 'code': code} for code in knowledge_state.violations(state)]
    if current_failed_checks(state) and state.get('service_stage') == 'troubleshooting':
        errors.append({'node': 'draft_fault_slots', 'code': 'completed_diagnostics_repeated'})
    handoff = (state.get('service_followup') or {}).get('remedy_handoff') or {}
    if (handoff.get('diagnostic_result') == 'still_failing'
            and handoff.get('observation_message_id') == state.get('message_id')
            and handoff.get('intake_status') != 'completed'):
        errors.append({'node': 'draft_fault_slots', 'code': 'completed_diagnostics_intake_not_called'})
    return errors


def annotate(state):
    errors = violations(state)
    return {**state, 'workflow_contract': {'version': 1, 'status': 'failed' if errors else 'passed',
                                         'violations': errors}}
