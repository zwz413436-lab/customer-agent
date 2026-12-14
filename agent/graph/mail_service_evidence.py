"""Bind lookup and progress evidence to the current mail projection."""
import json
import sqlite3

from .order_identifiers import extract_order_ids, subject_order_ids
from .service_flow import _align_source_quote


def current_lookup_ids(db, state, view):
    current = view['current']
    orders = extract_order_ids(current['text']) or subject_order_ids(current['subject'])
    record = view['facts'].get('order_ids', {})
    if (view.get('facts_status') == 'bound' and record.get('source_message_id') == current['message_id']
            and record.get('verification') == 'document_reported_not_order_verified'
            and record.get('attachment_id') and record.get('file_sha256')):
        orders.extend(record.get('value') or [])
    # The parser's emails.order_ids also includes text from historical quotations.
    # The OCR worker records the accepted candidate separately.
    try:
        batch = db.execute('SELECT version,actor FROM image_order_batch WHERE message_id=? AND conversation_id=? AND status=?',
                           (current['message_id'], state.get('conversation_id'), 'verified')).fetchone()
        if batch and batch['actor']:
            review = db.execute("""SELECT order_id FROM image_order_review WHERE message_id=? AND version=?
                AND actor=? AND action IN ('confirm','correct')""",
                (current['message_id'], batch['version']-1, batch['actor'])).fetchone()
            if review and review['order_id']:
                orders.append(review['order_id'])
        elif batch:
            tasks = db.execute("SELECT status,result_json FROM image_order_task WHERE message_id=?", (current['message_id'],)).fetchall()
            candidates = [candidate for task in tasks for candidate in json.loads(task['result_json'] or '{}').get('candidates', [])]
            if (candidates and all(task['status'] == 'done' for task in tasks)
                    and all(c.get('verification_status') == 'verified' and c.get('records') and c.get('order_id') for c in candidates)
                    and len({c['order_id'] for c in candidates}) == 1):
                orders.append(candidates[0]['order_id'])
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        pass
    return list(dict.fromkeys(orders))


def _confirmed_by_review(db, current, step, view):
    review_key = str(step.get('completed_message_id') or '')
    cutoff = (view.get('anchor') or {}).get('email_time')
    if not review_key.startswith('human-review:') or not cutoff:
        return False
    # service_review.created_at and service_issue_event.created_at are SQLite UTC.
    # The provider anchor is an offset-aware ISO timestamp. Exclude equal seconds.
    try:
        row = db.execute("""SELECT e.payload FROM service_review r JOIN service_issue_event e
            ON e.message_id='human-review:'||r.id AND e.issue_id=? AND e.event_key='human_review'
            WHERE r.conversation_id=? AND r.request_key=? AND r.action='confirm_step'
            AND julianday(r.created_at)<julianday(?) AND julianday(e.created_at)<julianday(?)""",
            (current.get('id'), current.get('conversation_id'), review_key[len('human-review:'):], cutoff, cutoff)).fetchone()
        event = json.loads(row['payload']) if row else {}
        return event.get('action') == 'confirm_step' and event.get('step_id') == step.get('step_id')
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return False


def _visible_step(db, current, step, view, customers, deliveries, sequence):
    status = step.get('status')
    draft = step.get('draft_source_message_id')
    sent = step.get('sent_message_id')
    completed = step.get('completed_message_id')
    drafted = bool(draft and draft in customers)
    delivered = drafted and sent in deliveries and sequence[draft] < sequence[sent]
    if status == 'pending':
        return step if not any((draft, sent, completed, step.get('result_quote'))) else None
    if status == 'drafted':
        return step if drafted and not any((sent, completed, step.get('result_quote'))) else None
    if status == 'completed':
        aligned = ''
        quote = step.get('result_quote')
        if completed in customers and isinstance(quote, str) and quote.strip():
            aligned, _ = _align_source_quote(quote.strip(), customers[completed])
        if aligned and delivered and sequence[sent] < sequence[completed]:
            return {**step, 'result_quote': aligned}
        if _confirmed_by_review(db, current, step, view):
            return {**step, 'sent_message_id': sent if delivered else None,
                    'draft_source_message_id': draft if drafted else None}
        if step.get('step_id') == 'approved_light_result' and aligned:
            try:
                row = db.execute("""SELECT payload FROM service_issue_event WHERE issue_id=?
                    AND message_id=? AND event_key='approved_light_result'""", (current.get('id'),completed)).fetchone()
                event = json.loads(row['payload']) if row else {}
                if event.get('source') == 'customer_report' and event.get('quote') == step.get('result_quote') and event.get('quote'):
                    return {**step, 'result_quote': aligned, 'sent_message_id': None, 'draft_source_message_id': None}
            except (sqlite3.Error, ValueError, TypeError, AttributeError):
                pass
    if status in ('sent', 'completed') and delivered:
        # The send is independently established even if a later result is not yet visible.
        if status == 'sent' and not completed and not step.get('result_quote'):
            return step
        return {**step, 'status': 'sent', 'completed_message_id': None, 'result_quote': None}
    return None


def visible_progress(db, progress, view, orders):
    current = progress.get('current') or {}
    customers = {r['message_id']: r.get('text') or '' for r in view['history']
                 if r.get('verification') == 'customer_reported'}
    customers[view['current']['message_id']] = view['current'].get('text') or ''
    deliveries = {r['message_id'] for r in view['history'] if r.get('verification') == 'delivered_support_message'
                  and r.get('delivery_proof')}
    if current.get('order_id') not in orders or not current.get('last_message_id') or current['last_message_id'] not in customers:
        return {}
    message_ids = [row['message_id'] for row in view['history']] + [view['current']['message_id']]
    sequence = {mid: index for index, mid in enumerate(message_ids)}
    steps = []
    changed = False
    for step in current.get('steps', []):
        checked = _visible_step(db, current, step, view, customers, deliveries, sequence)
        if checked is not None:
            steps.append(checked)
        if checked is None or checked.get('status') != step.get('status'):
            changed = True
    scoped = {**current, 'steps': steps}
    if changed:
        # Aggregate status can reflect one of the unavailable transitions.
        scoped.pop('status', None)
        scoped.pop('fault_status', None)
        scoped['progress_availability'] = 'step_source_unavailable'
    return {'current': scoped, 'issues': [scoped]}
