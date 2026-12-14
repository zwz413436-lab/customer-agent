"""Read-only R05 assessment of the currently bound troubleshooting branch."""

import json

from .service_flow import current_customer_text
from .troubleshooting import _as_time, completion_supported


def assess_sop(db, state):
    conversation = state.get('conversation_id')
    message_id = state.get('message_id')
    review = {'conversation_id': conversation, 'message_id': message_id,
              'step_completion': 'UNKNOWN', 'sop_assessment': 'UNKNOWN',
              'basis': 'applicable_plan_missing', 'steps': []}
    context = state.get('service_order_context') or {}
    item = context.get('selected_item') or {}
    service = state.get('service_classification') or {}
    if context.get('status') != 'found' or not item.get('item_id') or not item.get('sku'):
        return review
    plan = db.execute('''
        SELECT i.id AS issue_id, i.record_id, i.record_version, p.plan_id, p.version,
               p.steps_json, p.coverage, p.review_status, p.source_file, p.source_quote
        FROM service_issue i
        JOIN order_item o ON o.id=i.order_item_id AND o.conversation_id=i.conversation_id
        JOIN troubleshooting_plan p ON p.plan_id=i.plan_id AND p.version=i.plan_version
           AND p.record_id=i.record_id AND p.record_version=i.record_version
        JOIN product_issue_reference r ON r.record_id=i.record_id AND r.version=i.record_version
        JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version AND s.sku=o.sku
        WHERE i.conversation_id=? AND i.is_current=1 AND i.order_item_id=? AND o.sku=?
          AND o.active=1 AND p.active=1 AND r.active=1 AND r.scope_status='source_verified'
    ''', (conversation, item['item_id'], item['sku'])).fetchone()
    if not plan:
        return review
    issue_items = service.get('issue_items') or []
    if (len(issue_items) > 1 or service.get('record_id') != plan['record_id']
            or service.get('plan_version') not in (None, '', plan['version'])
            or any((entry.get('sku') and entry['sku'] != item['sku'])
                   or (entry.get('record_id') and entry['record_id'] != plan['record_id'])
                   or (entry.get('order_id') and entry['order_id'] != item.get('order_id'))
                   for entry in issue_items)):
        return {**review, 'basis': 'current_issue_or_version_mismatch'}
    review.update(plan_id=plan['plan_id'], plan_version=plan['version'],
                  record_id=plan['record_id'], record_version=plan['record_version'],
                  order_item_id=str(item['item_id']), sku=item['sku'])
    current = db.execute("SELECT email_time,body_text FROM emails WHERE message_id=? AND conversation_id=? AND direction='收'",
                         (message_id, conversation)).fetchone()
    current_time = _as_time(current['email_time']) if current else None
    if (current_time is None or current_customer_text(current['body_text'])
            != current_customer_text(state.get('body_text'))):
        return {**review, 'basis': 'current_message_unverified'}
    steps = json.loads(plan['steps_json'])
    if not isinstance(steps, list) or not steps or len(steps) > 30 or any(
            not isinstance(step, dict) or not isinstance(step.get('id'), str)
            or not step['id'] or type(step.get('required', True)) is not bool for step in steps):
        return {**review, 'basis': 'invalid_plan_steps'}
    required = [step for step in steps if step.get('required', True)]
    if not required or len({step['id'] for step in steps}) != len(steps):
        return {**review, 'basis': 'invalid_plan_steps'}
    recorded = {row['step_id']: dict(row) for row in db.execute('''
        SELECT s.*, e.body_text AS evidence_body, e.email_time AS evidence_time,
               sent.email_time AS sent_time, sent.body_text AS sent_body
        FROM service_step s LEFT JOIN emails e ON e.message_id=s.completed_message_id
          AND e.conversation_id=? AND e.direction='收'
        LEFT JOIN emails sent ON sent.message_id=s.sent_message_id
          AND sent.conversation_id=? AND sent.direction='发' AND sent.send_status='已发送'
          AND lower(sent.to_email)=(SELECT lower(email) FROM conversations WHERE conversation_id=?)
        WHERE s.issue_id=?
    ''', (conversation, conversation, conversation, plan['issue_id']))}
    if service.get('plan_version') == plan['version']:
        for feedback in service.get('step_feedback', []):
            row = recorded.get(feedback.get('step_id'))
            if row and row['status'] == 'sent' and feedback.get('status') == 'completed':
                sent_time = _as_time(row['sent_time'])
                if sent_time is not None and sent_time < current_time:
                    row.update(status='completed', result_quote=feedback.get('quote'),
                               completed_message_id=message_id, evidence_body=current['body_text'],
                               evidence_time=current['email_time'])
    approved = (plan['review_status'] == 'approved' and plan['coverage'] == 'complete_linear'
                and bool((plan['source_file'] or '').strip()) and bool((plan['source_quote'] or '').strip()))
    for step in required:
        review['steps'].append(_assess_step(step, recorded.get(step['id']), current_time, approved))
    statuses = {entry['completion'] for entry in review['steps']}
    if statuses == {'COMPLETED'}:
        review['step_completion'] = 'COMPLETED'
    elif 'UNKNOWN' not in statuses:
        review['step_completion'] = 'INCOMPLETE'
    if approved and all(entry['basis'] == 'approved_criteria_met' for entry in review['steps']):
        review.update(sop_assessment='COMPLIANT', basis='approved_branch_verified')
    else:
        review['basis'] = 'evidence_requires_review' if approved else 'approved_full_branch_missing'
    return review


def _assess_step(step, recorded, current_time, approved):
    result = {'step_id': step['id'], 'completion': 'UNKNOWN', 'operation_quote': '',
              'result_quote': '', 'basis': 'completion_evidence_missing'}
    if not recorded or recorded['status'] in ('pending', 'drafted', 'sent'):
        return {**result, 'completion': 'INCOMPLETE', 'basis': 'step_not_recorded_as_completed'}
    if recorded['status'] != 'completed' or recorded['instruction'] != step.get('text_en'):
        return result
    body = current_customer_text(recorded['evidence_body'])
    operation = (recorded['result_quote'] or '').strip()
    evidence_time = _as_time(recorded['evidence_time'])
    completion_rule = step.get('completion')
    if (not operation or not (body == operation or body.startswith(operation + '\n'))
            or evidence_time is None or evidence_time > current_time
            or not isinstance(completion_rule, dict)
            or not completion_supported({'completion_json': json.dumps(completion_rule)}, operation)):
        return result
    result.update(completion='COMPLETED', operation_quote=operation,
                  evidence_message_id=recorded['completed_message_id'])
    criteria = step.get('r05')
    if not approved or not isinstance(criteria, dict):
        return {**result, 'basis': 'approved_result_criteria_missing'}
    sent_time = _as_time(recorded['sent_time'])
    if (sent_time is None or sent_time >= evidence_time
            or recorded['instruction'] not in current_customer_text(recorded['sent_body'])):
        return {**result, 'basis': 'approved_instruction_delivery_unverified'}
    seconds = criteria.get('observation_min_seconds')
    expected = criteria.get('accepted_results')
    if criteria.get('additional_preconditions') != []:
        return {**result, 'basis': 'additional_preconditions_unverified'}
    if (criteria.get('evidence_kind') != 'customer_text' or type(seconds) is not int or seconds < 0
            or not isinstance(expected, list) or not expected):
        return {**result, 'basis': 'unsupported_or_missing_evidence_requirements'}
    # Only exact source text is eligible. A quoted fragment inside a contradictory
    # reply is not enough. The approved rule names the result independently.
    for accepted in expected:
        if isinstance(accepted, str) and accepted.strip() and body == operation + '\n' + accepted.strip():
            result['result_quote'] = accepted.strip()
            break
    if not result['result_quote']:
        return {**result, 'basis': 'approved_result_not_verified'}
    if seconds:
        # A time gap between emails cannot prove continuous observation.
        return {**result, 'basis': 'observation_duration_not_verified',
                'required_observation_seconds': seconds}
    return {**result, 'basis': 'approved_criteria_met'}
