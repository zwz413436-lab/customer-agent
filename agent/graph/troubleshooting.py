"""SKU-scoped knowledge and durable, versioned troubleshooting progress.

Only enforce mode calls the mutation functions. Drafting, successful delivery
and customer completion are independent facts. No function sends a message.
"""

import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_step'").fetchone())


@contextmanager
def atomic(db):
    db.execute('SAVEPOINT troubleshooting_update')
    try:
        yield
        from .run_budget import check_budget
        check_budget()
        db.execute('RELEASE troubleshooting_update')
    except Exception:
        db.execute('ROLLBACK TO troubleshooting_update')
        db.execute('RELEASE troubleshooting_update')
        raise


def candidates(db, sku):
    if not available(db) or not sku:
        return []
    rows = db.execute('''SELECT r.record_id,r.version,r.issue_type,r.scope_status,r.full_text
                        FROM product_issue_reference r JOIN product_issue_sku s
                          ON s.record_id=r.record_id AND s.version=r.version
                        WHERE s.sku=? AND r.active=1 ORDER BY r.record_id LIMIT 30''', (sku,)).fetchall()
    result=[]
    for row in rows:
        value=dict(row)
        text=value.pop('full_text')
        value['issue_detail']=(text.split('问题详情: ',1)[-1].split('\n处理措施（完整原文）:',1)[0]
                               if '问题详情: ' in text else value['issue_type'])[:600]
        result.append(value)
    return result


def snapshot(db, conversation_id):
    if not available(db):
        return {}
    rows = db.execute('''SELECT i.*,o.sku,o.order_id,o.active AS item_active
                        FROM service_issue i JOIN order_item o ON o.id=i.order_item_id
                        WHERE i.conversation_id=? ORDER BY i.is_current DESC,i.id''', (conversation_id,)).fetchall()
    issues = [dict(row) for row in rows]
    current = next((i for i in issues if i['is_current']), None)
    if current:
        current['steps'] = [dict(row) for row in db.execute(
            'SELECT * FROM service_step WHERE issue_id=? ORDER BY ordinal', (current['id'],)).fetchall()]
    requests = db.execute('SELECT count(*) FROM service_issue_request WHERE conversation_id=? AND issue_id IS NULL',
                          (conversation_id,)).fetchone()[0]
    return {'current': current, 'issues': issues,
            'remaining_count': sum(i['status'] not in ('resolved','closed') and not i['is_current'] for i in issues),
            'unmapped_count': requests}


def _event(db, issue_id, message_id, key, payload):
    db.execute('''INSERT OR IGNORE INTO service_issue_event(issue_id,message_id,event_key,payload)
                  VALUES(?,?,?,?)''', (issue_id,message_id,key,json.dumps(payload,ensure_ascii=False)))


def hold_light_diagnostics(db, state, reason):
    """Stop automatic checks without marking an unconfirmed fault as confirmed."""
    if state.get('service_flow_mode') != 'enforce' or not available(db):
        return state.get('troubleshooting_progress') or {}
    selected = (state.get('service_order_context') or {}).get('selected_item') or {}
    issue = snapshot(db, state['conversation_id']).get('current')
    if (issue and issue.get('item_active') and str(issue['order_item_id']) == str(selected.get('item_id'))
            and issue['sku'] == selected.get('sku') and issue['order_id'] == selected.get('order_id')
            and issue['status'] not in ('resolved', 'closed')):
        mark_manual_review(db, issue['id'], state['message_id'], reason)
    return snapshot(db, state['conversation_id'])


def finish_light_diagnostics(db, state, result, next_action='replacement'):
    """Close the matching diagnostic case using the approved light-flow outcome."""
    if state.get('service_flow_mode') != 'enforce' or not available(db):
        return state.get('troubleshooting_progress') or {}
    selected = (state.get('service_order_context') or {}).get('selected_item') or {}
    if not selected.get('item_id'):
        return snapshot(db, state['conversation_id'])
    with atomic(db):
        issue = snapshot(db, state['conversation_id']).get('current')
        if not issue:
            item = db.execute("SELECT id FROM order_item WHERE id=? AND conversation_id=? AND order_id=? AND sku=? AND active=1",
                              (selected['item_id'],state['conversation_id'],selected.get('order_id'),selected.get('sku'))).fetchone()
            if item:
                db.execute("""INSERT INTO service_issue(conversation_id,order_item_id,record_id,record_version,is_current)
                              VALUES(?,?,'approved-light-out','2026-11-20',1)
                              ON CONFLICT(conversation_id,order_item_id,record_id) DO UPDATE SET is_current=1""",
                           (state['conversation_id'],selected['item_id']))
                issue = snapshot(db,state['conversation_id']).get('current')
        if (not issue or not issue['item_active']
                or str(issue['order_item_id']) != str(selected['item_id'])
                or issue['sku'] != selected.get('sku') or issue['order_id'] != selected.get('order_id')):
            return snapshot(db, state['conversation_id'])
        if db.execute("SELECT 1 FROM service_issue_event WHERE issue_id=? AND message_id=? AND event_key='approved_light_result'",
                      (issue['id'], state['message_id'])).fetchone():
            return snapshot(db, state['conversation_id'])
        from .service_flow import current_customer_text
        quote = current_customer_text(state.get('body_text') or '')
        db.execute("""INSERT INTO service_step(issue_id,step_id,ordinal,instruction,required,completion_json,
                      status,completed_message_id,result_quote) VALUES(?,'approved_light_result',999,
                      'Approved light diagnostic result',1,?,'completed',?,?)
                      ON CONFLICT(issue_id,step_id) DO UPDATE SET status='completed',
                      completed_message_id=excluded.completed_message_id,result_quote=excluded.result_quote""",
                   (issue['id'], json.dumps({'source':'approved_light_out','result':result}),
                    state['message_id'], quote))
        db.execute("UPDATE service_step SET status='not_needed' WHERE issue_id=? AND status NOT IN ('completed','not_needed')",
                   (issue['id'],))
        recovered = result == 'recovered'
        db.execute("UPDATE service_issue SET status=?,fault_status=?,last_message_id=? WHERE id=?",
                   ('resolved' if recovered else 'closed','resolved' if recovered else 'confirmed',
                    state['message_id'],issue['id']))
        _event(db,issue['id'],state['message_id'],'approved_light_result',
               {'result':result,'quote':quote,'source':'customer_report','next_action':'close' if recovered else next_action})
        return snapshot(db, state['conversation_id'])


def register_requests(db, state):
    """Bind all unambiguous requests; keep unresolved descriptions in a queue."""
    context = state.get('service_order_context') or {}
    items = context.get('items') or []
    if not items and context.get('selected_item'):
        items = [context['selected_item']]
    service = state.get('service_classification') or {}
    requests = service.get('issue_items') or []
    if not requests and service.get('record_id'):
        selected = context.get('selected_item') or {}
        requests = [{'sku':selected.get('sku',''),'record_id':service['record_id'],
                     'issue':state.get('problem_label_zh') or state.get('problem_label_en') or 'fault'}]
    current = snapshot(db,state['conversation_id']).get('current')
    # A feedback-only email resumes the existing issue; it must not manufacture
    # a new issue just because its wording differs from the original complaint.
    if current and service.get('customer_feedback') != 'none' and not requests:
        return
    for ordinal, request in enumerate(requests):
        matches = [i for i in items if (not request.get('sku') or i['sku'] == request['sku'])
                   and (not request.get('order_id') or i['order_id'] == request['order_id'])]
        issue_id = None
        record_id = request.get('record_id') or service.get('record_id')
        if not record_id and current and service.get('customer_feedback') != 'none' and request.get('sku') in ('',None,current['sku']):
            record_id = current['record_id']
        if len(matches) == 1 and matches[0].get('sku') and record_id:
            item = matches[0]
            # Multiple products require a current-message SKU/order reference.
            explicit = len(items) == 1 or (item['sku'] in state.get('body_text','') and
                (sum(i['sku'] == item['sku'] for i in items) == 1 or item['order_id'] in state.get('body_text','')))
            reference = next((r for r in candidates(db,item['sku']) if r['record_id'] == record_id), None)
            if reference and explicit:
                db.execute('''INSERT OR IGNORE INTO service_issue(conversation_id,order_item_id,record_id,record_version)
                              VALUES(?,?,?,?)''', (state['conversation_id'],item['item_id'],record_id,reference['version']))
                issue_id = db.execute('''SELECT id FROM service_issue WHERE conversation_id=? AND order_item_id=? AND record_id=?''',
                    (state['conversation_id'],item['item_id'],record_id)).fetchone()['id']
        db.execute('''INSERT OR IGNORE INTO service_issue_request(conversation_id,message_id,ordinal,sku,description,record_id,issue_id)
                      VALUES(?,?,?,?,?,?,?)''', (state['conversation_id'],state['message_id'],ordinal,
                      request.get('sku'),request['issue'],record_id,issue_id))
    # Continue the current item until explicitly resolved or reviewed. Sequential
    # selection happens on a later message, never silently closing other issues.
    if not current or (current['status'] in ('resolved','closed') and service.get('customer_feedback') == 'none'):
        next_issue = db.execute('''SELECT id FROM service_issue WHERE conversation_id=? AND status='open' ORDER BY id LIMIT 1''',
                                (state['conversation_id'],)).fetchone()
        if next_issue:
            db.execute('UPDATE service_issue SET is_current=0 WHERE conversation_id=?',(state['conversation_id'],))
            db.execute('UPDATE service_issue SET is_current=1 WHERE id=?',(next_issue['id'],))


def _as_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone(timedelta(hours=8)))
    except (ValueError, TypeError):
        return None


def _unquoted(text):
    from .service_flow import current_customer_text
    return current_customer_text(text)


def reconcile_delivery(db, issue, inbound_id):
    from .case_steps import reconcile
    reconcile(db,dict(issue),inbound_id)
    inbound = db.execute('SELECT email_time FROM emails WHERE message_id=? AND conversation_id=? AND direction=?',
                          (inbound_id,issue['conversation_id'],'收')).fetchone()
    until = _as_time(inbound['email_time']) if inbound else None
    if not until:
        return
    outbox = db.execute('''SELECT e.message_id,e.email_time,e.body_text FROM emails e
                          JOIN conversations c ON c.conversation_id=e.conversation_id
                          WHERE e.conversation_id=? AND e.direction='发' AND e.send_status='已发送'
                            AND lower(e.to_email)=lower(c.email) ORDER BY e.email_time DESC LIMIT 100''',
                          (issue['conversation_id'],)).fetchall()
    for step in db.execute("SELECT * FROM service_step WHERE issue_id=? AND status='drafted'",(issue['id'],)).fetchall():
        origin = db.execute('SELECT email_time FROM emails WHERE message_id=? AND conversation_id=?',
                             (step['draft_source_message_id'],issue['conversation_id'])).fetchone()
        since = _as_time(origin['email_time']) if origin else None
        if not since:
            continue
        for email in outbox:
            sent_at = _as_time(email['email_time'])
            if sent_at and since <= sent_at < until and step['instruction'] in _unquoted(email['body_text'] or ''):
                db.execute("UPDATE service_step SET status='sent',sent_message_id=? WHERE issue_id=? AND step_id=? AND status='drafted'",
                            (email['message_id'],issue['id'],step['step_id']))
                _event(db,issue['id'],email['message_id'],'step_sent:'+step['step_id'],{'step_id':step['step_id']})
                break


def completion_supported(step, quote):
    rule=json.loads(step['completion_json'])
    lower=quote.lower()
    if re.search(r"haven.t|didn.t|have not|has not|did not|never|not yet|not (?:checked|tested|tried|completed|connected|reset)|will (try|check|test)|unable to|还没|尚未|没有.*(?:检查|测试|试|做)|未(?:检查|测试|完成|重置)|无法",lower):
        return False
    if rule.get('kind')=='load_ratings':
        return len(re.findall(r'\d+(?:\.\d+)?\s*(?:w\b|瓦)',lower))>=2
    terms=rule.get('terms') or []
    action=bool(re.search(r'\b(?:i|we)\b.{0,100}\b(?:tried|checked|tested|completed|connected|disconnected|removed|restored|recorded|sent|provided|reset|did|moved)\b|(?:我|我们)?.*(?:检查了|测试了|试过|做过|已完成|已重置|断开了|移除了|拍摄了|发送了|移动了)',lower))
    if rule.get('kind')=='all_groups':
        return action and bool(rule.get('groups')) and all(any(term.lower() in lower for term in group) for group in rule['groups'])
    return action and bool(terms) and any(term.lower() in lower for term in terms)


def sensor_fault_confirmed(quote):
    text=(quote or '').lower()
    if re.search(r'turn(?:ed|s)? off|went off|not stay|not remain|didn.t stay|only in|except|flicker|熄灭|不亮|未常亮|仅.*亮',text):return False
    positive=r'stay(?:ed|s)? on|remain(?:ed|s)? on|stay(?:ed|s)? lit|一直亮|持续亮|常亮'
    all_modes=r'(?:all|every|each).{0,15}modes?|所有.*模式|每个.*模式|各.*模式|均.*亮|都.*亮'
    direct=r'(?:auto|automatic).{0,30}2h.{0,20}4h'
    return bool(re.search(positive,text) and (re.search(all_modes,text)
                or re.search('(?:'+positive+').{0,30}'+direct,text)
                or re.search(direct+'.{0,30}(?:'+positive+')',text)))


def _kit_component_clarification(state):
    """A purchased kit does not identify the transformer inside it."""
    from .service_flow import current_customer_text, current_manual_review_quote
    from .diagnostic_followup import _reported_actions

    context=state.get('service_order_context') or {}
    item=context.get('selected_item') or {}
    service=state.get('service_classification') or {}
    text=current_customer_text(state.get('body_text') or '')
    product=item.get('product') or {}
    name=' '.join(str(value or '') for value in (item.get('name'),product.get('name_zh'),product.get('name_en')))
    if (context.get('status')!='found' or not item.get('item_id') or not item.get('sku')
            or item.get('order_id') not in (state.get('order_ids') or [])
            or service.get('status')!='ok' or service.get('issue_kind')!='fault'
            or service.get('customer_feedback') in ('working','refused','unable')
            or state.get('error') or state.get('deferred') or current_manual_review_quote(text)
            or not (re.search(r'\bkit\b|套装',name,re.I) or str(item['sku']).upper().startswith('KT-'))
            or not re.search(r'\btransformer\b|变压器|电源',text,re.I)):
        return None
    return {'kind':'kit_component_identity','component':'transformer',
            'requested_fields':['component_model','operating_mode'],
            'reported_actions':_reported_actions(text),'source_message_id':state.get('message_id'),
            'order_item_id':str(item['item_id']),'sku':item['sku']}


def _issue_binding_mismatch(state, issue):
    context=state.get('service_order_context') or {}
    selected=context.get('selected_item') or {}
    return (issue['order_id'] not in (state.get('order_ids') or [])
            or context.get('status')=='found' and bool(selected) and (
                str(selected.get('item_id'))!=str(issue['order_item_id'])
                or selected.get('order_id')!=issue['order_id'] or selected.get('sku')!=issue['sku']))


def _advance(db, state):
    from .human_review import needs_manual_review
    if needs_manual_review(state):
        progress=snapshot(db,state['conversation_id'])
        current=progress.get('current') or {}
        if current.get('id'):mark_manual_review(db,current['id'],state['message_id'],'review_required')
        return {'stage':'manual_review','reason':'review_required','progress':snapshot(db,state['conversation_id'])}
    """Reconcile and consume one customer message exactly once for this issue."""
    if not available(db):
        return {'stage':'manual_review','reason':'troubleshooting_schema_missing'}
    with atomic(db):
        register_requests(db,state)
        progress = snapshot(db,state['conversation_id'])
        issue = progress.get('current')
        if not issue:
            clarification=_kit_component_clarification(state)
            if clarification:
                return {'stage':'clarifying_product','reason':'kit_component_identity_required',
                        'clarification':clarification,'progress':progress}
            return {'stage':'clarifying_issue','reason':'select_issue_record','progress':progress}
        if not issue['item_active']:
            return {'stage':'manual_review','reason':'order_item_changed','progress':progress}
        service = state.get('service_classification') or {}
        if service.get('status') != 'ok':
            return {'stage':'manual_review','reason':'classification_invalid','progress':progress}
        if _issue_binding_mismatch(state,issue):
            return {'stage':'clarifying_product','reason':'current_issue_order_not_selected','progress':progress}
        # Do not apply feedback about an explicit different SKU to the current case.
        explicit = {r['sku'] for r in service.get('issue_items',[]) if r.get('sku')}
        explicit_orders={r['order_id'] for r in service.get('issue_items',[]) if r.get('order_id')}
        if explicit_orders and (len(explicit_orders)!=1 or issue['order_id'] not in explicit_orders):
            return {'stage':'clarifying_product','reason':'different_order_feedback','progress':progress}
        if explicit and issue['sku'] not in explicit:
            return {'stage':'clarifying_product','reason':'different_issue_feedback','progress':progress}
        if service.get('record_id') and service['record_id']!=issue['record_id']:
            return {'stage':'clarifying_issue','reason':'different_issue_feedback','progress':progress}
        from .builtin_breaker import breaker_kind
        if issue['record_id']=='product-issue-power-019' or (issue['record_id']=='product-issue-power-018' and breaker_kind(state,issue)!='builtin'):
            return {'stage':'manual_review','reason':'electrical_fault_requires_review','progress':progress}
        if service.get('customer_feedback') in ('refused','unable'):
            db.execute("UPDATE service_issue SET status='manual_review' WHERE id=?",(issue['id'],))
            _event(db,issue['id'],state['message_id'],'manual_review',{'reason':service['customer_feedback']})
            return {'stage':'manual_review','reason':service['customer_feedback'],'progress':snapshot(db,state['conversation_id'])}
        from .case_steps import advance_case
        if issue['status']=='closed' and issue['fault_status']=='confirmed':
            return {'stage':'evaluating_measures','reason':'light_diagnostics_completed','progress':progress}
        case=advance_case(db,state,issue)
        if case is not None:return case
        if issue['status']=='manual_review':
            from .builtin_breaker import legacy_hold_reviewable
            if issue['record_id']=='product-issue-power-018' and breaker_kind(state,issue)=='builtin' and legacy_hold_reviewable(db,issue):
                return {'stage':'manual_review','reason':'knowledge_missing_or_version_changed','progress':progress}
            from .diagnostic_followup import delivered_followup
            delivered=delivered_followup(state,issue)
            if not (service.get('customer_feedback')=='working' and delivered.get('followup_kind') in ('request_factory_reset','confirm_reset_attempt')):
                return {'stage':'manual_review','reason':'issue_pending_manual_review','progress':progress}
        if service.get('customer_feedback') in ('refused','unable'):
            db.execute("UPDATE service_issue SET status='manual_review' WHERE id=?",(issue['id'],))
            _event(db,issue['id'],state['message_id'],'manual_review',{'reason':service['customer_feedback']})
            return {'stage':'manual_review','reason':service['customer_feedback'],'progress':snapshot(db,state['conversation_id'])}
        if service.get('customer_feedback') == 'working':
            db.execute("UPDATE service_issue SET status=?,fault_status='resolved',last_message_id=? WHERE id=?",
                       ('manual_review' if state.get('intent')=='C' else 'resolved',state['message_id'],issue['id']))
            db.execute("UPDATE service_step SET status='not_needed' WHERE issue_id=? AND status<>'completed'",(issue['id'],))
            _event(db,issue['id'],state['message_id'],'resolved',{'quote':service.get('feedback_quote')})
            return {'stage':'manual_review' if state.get('intent')=='C' else 'resolved',
                    'reason':'working_but_transaction_requested' if state.get('intent')=='C' else 'customer_reports_working',
                    'progress':snapshot(db,state['conversation_id'])}
        if issue['status']=='resolved':
            if service.get('customer_feedback')=='still_broken' or service.get('issue_items'):
                return {'stage':'manual_review','reason':'reported_recurrence_requires_review','progress':progress}
            return {'stage':'resolved','reason':'issue_already_resolved','progress':progress}
        plan = None
        if issue['plan_id']:
            plan = db.execute('''SELECT p.* FROM troubleshooting_plan p JOIN product_issue_reference r
                                  ON r.record_id=p.record_id AND r.version=p.record_version
                                  JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version
                                  WHERE p.plan_id=? AND p.version=? AND p.active=1 AND r.active=1
                                    AND r.scope_status='source_verified' AND s.sku=?''',
                              (issue['plan_id'],issue['plan_version'],issue['sku'])).fetchone()
        else:
            plans = db.execute('''SELECT p.* FROM troubleshooting_plan p JOIN product_issue_reference r
                                  ON r.record_id=p.record_id AND r.version=p.record_version
                                  WHERE p.record_id=? AND p.record_version=? AND p.active=1 AND r.active=1
                                    AND r.scope_status='source_verified'
                                    AND (p.review_status='approved' OR (p.review_status='source_verified' AND p.coverage='initial_check'))''',
                                  (issue['record_id'],issue['record_version'])).fetchall()
            if len(plans)==1:
                plan=plans[0]
                steps=json.loads(plan['steps_json'])
                if not steps or len(steps)>30 or not any(step.get('required',True) for step in steps):
                    return {'stage':'manual_review','reason':'invalid_plan','progress':progress}
                db.execute('UPDATE service_issue SET plan_id=?,plan_version=? WHERE id=?',(plan['plan_id'],plan['version'],issue['id']))
                for ordinal,step in enumerate(steps):
                    db.execute('INSERT INTO service_step(issue_id,step_id,ordinal,instruction,required,completion_json) VALUES(?,?,?,?,?,?)',
                                (issue['id'],step['id'],ordinal,step['text_en'],int(step.get('required',True)),json.dumps(step.get('completion',{}))))
                issue=dict(db.execute('SELECT * FROM service_issue WHERE id=?',(issue['id'],)).fetchone())
        if not plan:
            return {'stage':'manual_review','reason':'knowledge_missing_or_version_changed','progress':snapshot(db,state['conversation_id'])}
        # A revoked plan must also stop an already-running case.
        if plan['review_status'] != 'approved' and not (plan['review_status']=='source_verified' and plan['coverage']=='initial_check'):
            return {'stage':'manual_review','reason':'plan_review_revoked','progress':snapshot(db,state['conversation_id'])}
        reconcile_delivery(db,issue,state['message_id'])
        from .case_steps import retain_untried_feedback_actions
        retain_untried_feedback_actions(db,state,issue)
        if issue.get('last_message_id') != state['message_id']:
            if service.get('plan_version') == plan['version']:
                for feedback in service.get('step_feedback',[]):
                    if feedback['status']!='completed':
                        continue
                    step=db.execute("SELECT * FROM service_step WHERE issue_id=? AND step_id=? AND status='sent'",(issue['id'],feedback['step_id'])).fetchone()
                    if not step and (issue['plan_id'] or '').startswith('feedback-'):
                        sent_steps=db.execute("SELECT * FROM service_step WHERE issue_id=? AND status='sent'",(issue['id'],)).fetchall()
                        previous=db.execute("SELECT 1 FROM service_step WHERE issue_id=? AND step_id=? AND status='completed'",(issue['id'],feedback['step_id'])).fetchone()
                        if len(sent_steps)==1 and previous and json.loads(sent_steps[0]['completion_json']).get('kind')=='all_groups' and completion_supported(sent_steps[0],feedback['quote']):
                            step=sent_steps[0]
                            feedback={**feedback,'attributed_step_id':step['step_id'],'attribution':'unique_sent_step_all_groups'}
                    if step and completion_supported(step,feedback['quote']):
                        db.execute("UPDATE service_step SET status='completed',completed_message_id=?,result_quote=? WHERE issue_id=? AND step_id=? AND status='sent'",
                                   (state['message_id'],feedback['quote'],issue['id'],step['step_id']))
                        _event(db,issue['id'],state['message_id'],'step_completed:'+step['step_id'],feedback)
            db.execute('UPDATE service_issue SET last_message_id=? WHERE id=?',(state['message_id'],issue['id']))
        pending=db.execute("SELECT * FROM service_step WHERE issue_id=? AND required=1 AND status NOT IN ('completed','not_needed') ORDER BY ordinal LIMIT 1",(issue['id'],)).fetchone()
        progress=snapshot(db,state['conversation_id'])
        if pending:
            return {'stage':'troubleshooting','reason':'awaiting_step_feedback' if pending['status']=='sent' else 'step_ready',
                    'step':dict(pending),'issue_id':issue['id'],'plan_version':plan['version'],'progress':progress}
        if plan['coverage'] != 'complete_linear':
            return {'stage':'manual_review','reason':'initial_check_requires_review','progress':progress}
        if service.get('customer_feedback')=='still_broken':
            db.execute("UPDATE service_issue SET status='troubleshooting_failed' WHERE id=?",(issue['id'],))
            _event(db,issue['id'],state['message_id'],'troubleshooting_failed',{'quote':service.get('feedback_quote')})
            sensor=db.execute("SELECT result_quote FROM service_step WHERE issue_id=? AND step_id='sensor_isolation' AND status='completed'",(issue['id'],)).fetchone()
            reason=('sensor_isolation_confirms_sensor_fault' if sensor_fault_confirmed(sensor['result_quote']) else 'sensor_test_requires_review') if sensor else 'verified_steps_completed_unsolved'
            return {'stage':'evaluating_measures','reason':reason,'progress':snapshot(db,state['conversation_id'])}
        return {'stage':'troubleshooting','reason':'awaiting_final_result','progress':progress}


def mark_drafted(db, issue_id, step_id, message_id):
    with atomic(db):
        db.execute("UPDATE service_step SET status='drafted',draft_source_message_id=? WHERE issue_id=? AND step_id=? AND status='pending'",
                   (message_id,issue_id,step_id))
        _event(db,issue_id,message_id,'step_drafted:'+step_id,{'step_id':step_id})


def advance(db,state):
    if not available(db):
        return {'stage':'manual_review','reason':'troubleshooting_schema_missing'}
    from .human_review import needs_manual_review
    if needs_manual_review(state):
        return _advance(db,state)
    with atomic(db):
        revision=state.get('service_review_revision') or 0
        decision_key='decision' if not revision else 'decision:review-'+str(revision)
        previous=db.execute('''SELECT e.payload FROM service_issue_event e JOIN service_issue i ON i.id=e.issue_id
                               WHERE i.conversation_id=? AND e.message_id=? AND e.event_key=? LIMIT 1''',
                              (state['conversation_id'],state['message_id'],decision_key)).fetchone()
        if previous:
            progress=snapshot(db,state['conversation_id'])
            current=progress.get('current')
            if current and _issue_binding_mismatch(state,current):
                return {'stage':'clarifying_product','reason':'current_issue_order_not_selected','progress':progress}
            cached=json.loads(previous['payload'])
            from .builtin_breaker import breaker_kind,legacy_hold_reviewable,load_rule
            old=snapshot(db,state['conversation_id']).get('current')
            if cached.get('reason')=='electrical_fault_requires_review' and old and breaker_kind(state,old)=='builtin' and legacy_hold_reviewable(db,old):
                decision_key+=':builtin-rule-'+load_rule()['_version'][:12]
                updated=db.execute('SELECT payload FROM service_issue_event WHERE issue_id=? AND message_id=? AND event_key=?',(old['id'],state['message_id'],decision_key)).fetchone()
                if updated:return json.loads(updated['payload'])
            else:return cached
        current=snapshot(db,state['conversation_id']).get('current')
        if current and current.get('last_message_id'):
            times=db.execute('SELECT message_id,email_time FROM emails WHERE conversation_id=? AND message_id IN (?,?)',
                             (state['conversation_id'],current['last_message_id'],state['message_id'])).fetchall()
            time_map={r['message_id']:_as_time(r['email_time']) for r in times}
            older,newer=time_map.get(current['last_message_id']),time_map.get(state['message_id'])
            if older and newer and newer<older:
                return {'stage':'manual_review','reason':'stale_customer_message','progress':snapshot(db,state['conversation_id'])}
        decision=_advance(db,state)
        issue=(decision.get('progress') or {}).get('current')
        if issue:
            if decision['stage']=='manual_review':
                db.execute("UPDATE service_issue SET status='manual_review' WHERE id=? AND status<>'resolved'",(issue['id'],))
                decision['progress']=snapshot(db,state['conversation_id'])
            _event(db,issue['id'],state['message_id'],decision_key,decision)
        return decision


def mark_manual_review(db,issue_id,message_id,reason):
    with atomic(db):
        db.execute("UPDATE service_issue SET status='manual_review' WHERE id=?",(issue_id,))
        _event(db,issue_id,message_id,'manual_review_response',{'reason':reason})
