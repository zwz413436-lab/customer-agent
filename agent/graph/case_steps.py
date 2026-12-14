"""Case-local source steps. Review, sending and completion are separate proofs.

This never publishes a troubleshooting_plan or changes a source review flag.
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .service_flow import current_customer_text


def binding(step):
    try:return json.loads(step['completion_json']).get('source_binding') or {}
    except (ValueError,KeyError,TypeError):return {}


def _transaction_withdrawn(state):
    """Honor a present explicit withdrawal, never conditional or quoted promises."""
    from .service_flow import current_transaction_request
    text=re.sub(r'"[^"]*"|“[^”]*”','',current_customer_text(state.get('body_text') or ''))
    if current_transaction_request(text):return False
    # A stale refund label cannot prove absence of replacement/resend requests.
    # Keep these ambiguous mixed transaction messages with a human.
    if re.search(r'\b(?:replace|replacement|resend|exchange|ship|shipping|shipment)\b|换货|补发|发货',text,re.I):return False
    if state.get('sub_intent') not in (None,'refund_money','return_item'):return False
    for clause in re.split(r'(?<=[.!?。！？])|\n',text):
        if '?' in clause or '？' in clause:continue
        if re.search(r'\b(?:if|would|might|will)\b|如果|假如|将会',clause,re.I):continue
        if re.search(r"\bI\s+(?:no longer\s+(?:want|need)|(?:do not|don't)\s+(?:want|need))\s+(?:a\s+)?(?:refund|return)\b|(?:不再需要|不想|撤回|取消)(?:退款|退货)",clause,re.I):return True
    return False


def source_steps(db,issue_id):
    return [dict(r) for r in db.execute('SELECT * FROM service_step WHERE issue_id=? ORDER BY ordinal',(issue_id,)) if binding(r)]


def _reference(db,issue,source):
    from .issue_taxonomy import _fields
    ref=db.execute('''SELECT r.* FROM product_issue_reference r JOIN product_issue_sku s
        ON s.record_id=r.record_id AND s.version=r.version WHERE r.record_id=? AND r.version=?
        AND r.active=1 AND r.scope_status='source_verified' AND s.sku=?''',
        (issue['record_id'],issue['record_version'],issue['sku'])).fetchone()
    if not ref:return None
    measures=_fields(ref['full_text']).get('处理措施（完整原文）','').strip()
    rule=None
    if source.get('reviewed_rule_id'):
        from .builtin_breaker import effective_rule
        rule=effective_rule(dict(issue),source)
        if not rule:return None
        measures=rule['_measures']
    digest=hashlib.sha256((ref['record_id']+'\0'+ref['version']+'\0'+measures).encode()).hexdigest()[:24]
    if (source.get('record_id')!=ref['record_id'] or source.get('record_version')!=ref['version']
            or source.get('source_digest')!=digest or not source.get('source_quote')
            or source['source_quote'] not in measures):return None
    return {**dict(ref),**({'_reviewed_rule':rule} if rule else {})}


def completion_rule(quote):
    if re.search(r'确定.*原因|判断.*原因|查明.*原因',quote):return {'kind':'human_review'}
    if re.search(r'视频|照片|拍摄',quote):return {'kind':'human_media'}
    terms=[]
    if re.search(r'恢复|重置',quote):return {'kind':'explicit_action','case_action':'factory_reset','terms':['factory','reset','恢复出厂','重置']}
    elif re.search(r'移除|断开',quote):return {'kind':'explicit_action','case_action':'disconnect','all_parts':bool(re.search(r'所有|全部',quote)),'terms':['disconnected','removed','断开','移除']}
    elif re.search(r'单灯|一盏',quote):return {'kind':'explicit_action','case_action':'single_light','terms':['single light','one light','单灯','一盏']}
    elif re.search(r'移到|较远|远离',quote):
        return {'kind':'all_groups','groups':[['moved','移'],['farther','further','away','远']]}
    return {'kind':'explicit_action','terms':terms} if terms else {'kind':'human_review'}


def create_steps(db,issue,ref,digest,actions,translations,message_id):
    from .troubleshooting import _event
    existing=source_steps(db,issue['id'])
    if existing:return existing
    # No sent/finished published step may be replaced by a proposed case step.
    if db.execute("SELECT 1 FROM service_step WHERE issue_id=? AND status IN ('sent','completed')",(issue['id'],)).fetchone():return []
    db.execute("UPDATE service_step SET status='not_needed' WHERE issue_id=? AND status IN ('pending','drafted')",(issue['id'],))
    translated={s['source_quote']:s['text'].strip() for s in translations}
    for ordinal,action in enumerate(actions,1):
        source={'record_id':ref['record_id'],'record_version':ref['version'],'source_digest':digest,
                'source_quote':action['source_quote'],'scope':action['scope']}
        rule={**completion_rule(action['source_quote']),'source_binding':source}
        db.execute('''INSERT INTO service_step(issue_id,step_id,ordinal,instruction,required,completion_json)
                      VALUES(?,?,?,?,1,?)''',(issue['id'],'source-'+digest+'-'+str(ordinal),ordinal,
                      translated[action['source_quote']],json.dumps(rule,ensure_ascii=False)))
    _event(db,issue['id'],message_id,'case_source_steps_proposed',{'source_digest':digest,'steps':len(actions),'global_approval_changed':False})
    return source_steps(db,issue['id'])


def skip_reported_initial_reset(db,state,issue):
    """Avoid repeating a reported initial reset; never fabricate sent/completed proof."""
    from .diagnostic_followup import _reported_actions
    from .troubleshooting import _event
    steps=source_steps(db,issue['id'])
    if not steps or hard_hold(db,issue['id']) or any(s['sent_message_id'] or s['status']=='completed' for s in steps):return steps
    service=state.get('service_classification') or {}
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    catalog=state.get('service_product_context') or {}
    if (service.get('status')!='ok' or service.get('issue_kind')!='fault'
            or service.get('customer_feedback') in ('working','refused','unable')
            or len(service.get('issue_items') or [])>1
            or (state.get('service_order_context') or {}).get('status')!='found'
            or str(selected.get('item_id'))!=str(issue['order_item_id'])
            or selected.get('sku')!=issue.get('sku',selected.get('sku'))
            or catalog.get('status') in ('ambiguous','unconfirmed','not_found','error')
            or catalog.get('sku') and catalog['sku']!=selected.get('sku')
            or state.get('product_sku') and state['product_sku']!=selected.get('sku')
            or any(item.get('sku') and item['sku']!=selected.get('sku')
                   or item.get('order_id') and item['order_id']!=selected.get('order_id') for item in service.get('issue_items') or [])
            or selected.get('order_id') not in (state.get('order_ids') or [])):
        return steps
    current=next((s for s in steps if s['status'] not in ('completed','not_needed')),None)
    if not current or current!=steps[0] or binding(current).get('reviewed_rule_id'):return steps
    if (current['status'] not in ('pending','drafted') or binding(current).get('scope')!='general'
            or json.loads(current['completion_json']).get('case_action')!='factory_reset'):return steps
    body=current_customer_text(state.get('body_text') or '');source_id=state['message_id']
    context=state.get('customer_statement_context') or {}
    if context.get('source_message_id') and context.get('verification')=='customer_reported':
        from .customer_statements import _identity_parts
        if _identity_parts(body) is not None:
            body=current_customer_text(context.get('customer_message') or '');source_id=context['source_message_id']
    actions=[a for a in _reported_actions(body) if a['kind'] in ('factory_reset','reset_unspecified')]
    if not actions:return steps
    quote=actions[0]['quote']
    db.execute("UPDATE service_step SET status='not_needed',result_quote=? WHERE issue_id=? AND step_id=? AND status IN ('pending','drafted')",(quote,issue['id'],current['step_id']))
    _event(db,issue['id'],state['message_id'],'customer_reported_initial_reset_skipped',
           {'step_id':current['step_id'],'quote':quote,'source_message_id':source_id,'verification':'customer_reported',
            'reset_kind':actions[0]['kind'],'delivery_verified':False,'completion_verified':False})
    return source_steps(db,issue['id'])


def retain_untried_feedback_actions(db,state,issue):
    """Case-local partial application of the reviewed power-022 combined step."""
    if issue.get('plan_id')!='feedback-product-issue-power-022' or issue.get('record_id')!='product-issue-power-022':return
    if hard_hold(db,issue['id']):return
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    service=state.get('service_classification') or {};catalog=state.get('service_product_context') or {}
    if ((state.get('service_order_context') or {}).get('status')!='found'
            or str(selected.get('item_id'))!=str(issue['order_item_id']) or selected.get('order_id') not in (state.get('order_ids') or [])
            or service.get('status')!='ok' or service.get('issue_kind')!='fault'
            or service.get('customer_feedback') in ('working','refused','unable')
            or catalog.get('status') in ('ambiguous','unconfirmed','not_found','error')
            or catalog.get('sku') and catalog['sku']!=selected.get('sku')
            or state.get('product_sku') and state['product_sku']!=selected.get('sku')
            or len(service.get('issue_items') or [])>1
            or any(item.get('sku') and item['sku']!=selected.get('sku') or item.get('order_id') and item['order_id']!=selected.get('order_id') for item in service.get('issue_items') or [])):
        return
    steps=db.execute('SELECT * FROM service_step WHERE issue_id=? ORDER BY ordinal',(issue['id'],)).fetchall()
    if not steps or any(s['sent_message_id'] or s['status']=='completed' for s in steps):return
    step=steps[0]
    if step['step_id']!='basic_isolation' or step['status'] not in ('pending','drafted'):return
    rule=json.loads(step['completion_json']);groups=rule.get('groups')
    if rule.get('kind')!='all_groups' or not isinstance(groups,list) or len(groups)!=3 or not {'reset','factory'}.issubset(set(groups[0])):return
    body=current_customer_text(state.get('body_text') or '');source_id=state['message_id']
    context=state.get('customer_statement_context') or {}
    from .customer_statements import _identity_parts
    if context.get('source_message_id') and context.get('verification')=='customer_reported' and _identity_parts(body) is not None:
        body=current_customer_text(context.get('customer_message') or '');source_id=context['source_message_id']
    from .diagnostic_followup import _reported_actions
    checks=[{**a,'source_message_id':source_id} for a in _reported_actions(body) if a['kind'] in ('factory_reset','reset_unspecified')]
    if not checks:return
    instruction,count=re.subn(r'(?i)restore the transformer to its factory settings,\s*','',step['instruction'],count=1)
    if count!=1:return
    updated={**rule,'groups':groups[1:],'reported_pretests':checks,'original_groups':groups}
    db.execute('UPDATE service_step SET instruction=?,completion_json=? WHERE issue_id=? AND step_id=?',
               (instruction,json.dumps(updated,ensure_ascii=False),issue['id'],step['step_id']))
    from .troubleshooting import _event
    _event(db,issue['id'],state['message_id'],'reported_reset_remaining_actions',
           {'step_id':step['step_id'],'checks':checks,'delivery_verified':False,'completion_verified':False,'global_plan_changed':False})


def hard_hold(db,issue_id):
    from .legacy_review import LEGACY_REVIEW_REASONS
    blocked={'electrical_fault_requires_review','refused','unable','human_takeover','customer_media_requires_review',
             'builtin_single_light_still_trips','builtin_external_wiring_review','builtin_test_result_requires_review'}
    blocked.update(LEGACY_REVIEW_REASONS | {'review_required'})
    for row in db.execute('SELECT event_key,payload FROM service_issue_event WHERE issue_id=? ORDER BY id DESC',(issue_id,)):
        try:value=json.loads(row['payload'])
        except (ValueError,TypeError):continue
        if value.get('reason')=='electrical_fault_requires_review':
            from .builtin_breaker import legacy_hold_reviewable
            issue=db.execute('SELECT i.*,o.sku FROM service_issue i JOIN order_item o ON o.id=i.order_item_id WHERE i.id=?',(issue_id,)).fetchone()
            if issue and legacy_hold_reviewable(db,issue):continue
        if value.get('action')=='takeover' or value.get('reason') in blocked:return True
    return False


def approved_events(db,issue,step):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='service_review'").fetchone():return []
    source=binding(step);found=[]
    rows=db.execute('''SELECT e.payload,r.suggestion_id,i.message_id,s.editor_text FROM service_issue_event e
        JOIN service_review r ON e.message_id='human-review:'||r.id
        JOIN agent_suggestions s ON s.id=r.suggestion_id AND s.conversation_id=r.conversation_id
        JOIN agent_intents i ON i.id=s.agent_intent_id
        WHERE e.issue_id=? AND e.event_key='human_review' AND r.action='approve'
          AND r.conversation_id=? AND s.status='accepted'
          AND r.id=(SELECT max(r2.id) FROM service_review r2 WHERE r2.suggestion_id=r.suggestion_id AND r2.conversation_id=r.conversation_id)
          ORDER BY r.id DESC''',(issue['id'],issue['conversation_id'])).fetchall()
    for row in rows:
        try:
            event=json.loads(row['payload'])
            payload=json.loads(db.execute('SELECT payload FROM agent_suggestions WHERE id=?',(row['suggestion_id'],)).fetchone()[0])
            decision=(payload.get('service_snapshot') or {}).get('troubleshooting_decision') or {}
            selected=(payload.get('service_snapshot') or {}).get('service_order_context',{}).get('selected_item') or {}
            if (event.get('action')!='approve' or not event.get('resume_case_step')
                    or event.get('case_step_id')!=step['step_id'] or event.get('source_digest')!=source.get('source_digest')
                    or decision.get('issue_id')!=issue['id'] or not decision.get('case_source')
                    or (decision.get('step') or {}).get('step_id')!=step['step_id']
                    or decision.get('source_digest')!=source.get('source_digest')
                    or row['message_id']!=step['draft_source_message_id']
                    or ' '.join((row['editor_text'] or '').split())!=' '.join((event.get('approved_text') or '').split())
                    or str(selected.get('item_id'))!=str(issue['order_item_id'])
                    or selected.get('sku')!=issue['sku'] or selected.get('order_id')!=issue['order_id']
                    or step['instruction'] not in (event.get('approved_text') or '')):continue
            found.append(event)
        except (TypeError,ValueError,KeyError):continue
    return found


def reconcile(db,issue,inbound_id):
    from .troubleshooting import _as_time,_event
    incoming=db.execute("SELECT email_time FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'",(issue['conversation_id'],inbound_id)).fetchone()
    until=_as_time(incoming['email_time']) if incoming else None
    recipient=db.execute('SELECT email FROM conversations WHERE conversation_id=?',(issue['conversation_id'],)).fetchone()
    if not until or not recipient:return
    for step in source_steps(db,issue['id']):
        if step['status']!='drafted' or not _reference(db,issue,binding(step)):continue
        origin=db.execute('SELECT email_time FROM emails WHERE conversation_id=? AND message_id=?',(issue['conversation_id'],step['draft_source_message_id'])).fetchone()
        since=_as_time(origin['email_time']) if origin else None
        if not since:continue
        for approval in approved_events(db,issue,step):
            approved_at=_as_time(approval.get('approved_at'))
            if not approved_at or approved_at<since:continue
            expected=' '.join(approval['approved_text'].split())
            for sent in db.execute("SELECT * FROM emails WHERE conversation_id=? AND direction='发' AND send_status IN ('已发送','sent') AND lower(to_email)=lower(?)",(issue['conversation_id'],recipient['email'])):
                stamp=_as_time(sent['email_time'])
                coarse=not re.search(r'\d{2}:\d{2}:\d{2}\.\d',str(sent['email_time']))
                intervening=False
                if stamp:
                    for inbound in db.execute("SELECT message_id,email_time FROM emails WHERE conversation_id=? AND direction='收' AND message_id<>?",(issue['conversation_id'],step['draft_source_message_id'])):
                        t=_as_time(inbound['email_time'])
                        if t and since<t and (int(t.timestamp())<=int(stamp.timestamp()) if coarse else t<=stamp):
                            intervening=True;break
                after_source=(int(stamp.timestamp())>=int(since.timestamp()) if coarse and stamp else bool(stamp and stamp>since))
                after_approval=(int(stamp.timestamp())>=int(approved_at.timestamp()) if coarse and stamp else bool(stamp and stamp>=approved_at))
                if stamp and not intervening and after_source and stamp<until and after_approval and expected in ' '.join(current_customer_text(sent['body_text']).split()):
                    db.execute("UPDATE service_step SET status='sent',sent_message_id=? WHERE issue_id=? AND step_id=? AND status='drafted'",(sent['message_id'],issue['id'],step['step_id']))
                    if not hard_hold(db,issue['id']):
                        db.execute("UPDATE service_issue SET status='open' WHERE id=? AND status IN ('manual_review','awaiting_delivery')",(issue['id'],))
                    _event(db,issue['id'],sent['message_id'],'case_step_sent:'+step['step_id'],{'step_id':step['step_id']})
                    break


def assertion_clause(clause):
    return not re.search(r'\bif\b|\?|如果|假如|[“”"`]|(?<!\w)\x27[^\x27\n]+\x27|\b(?:manual|instructions?|guide|example|you|support)\s+(?:says?|reads?|states?|wrote|said|instructs?|tells?)\b',clause,re.I)


def _action_quote(step,service,body):
    from .troubleshooting import completion_supported
    def supported(quote):
        if re.search(r'\b(?:should|would|could|might|will|going to|plan to|intend to|need to)\b.{0,60}\b(?:disconnect(?:ed)?|remove(?:d)?|restore(?:d)?|connect(?:ed)?|reset|test(?:ed)?|move(?:d)?)\b|准备|将要|应该|本该',quote,re.I):return False
        action=json.loads(step['completion_json']).get('case_action')
        if action=='factory_reset':
            from .diagnostic_followup import _reported_actions
            return any(a['kind']=='factory_reset' for a in _reported_actions(quote))
        if action=='disconnect':
            rule=json.loads(step['completion_json'])
            reviewed=(rule.get('source_binding') or {}).get('reviewed_rule_id')=='builtin-breaker-reviewed-20261031-v1'
            targets=bool(reviewed and re.search(r'\b(?:wir(?:e|es|ing)|cables?)\b|低压线',quote,re.I)
                and re.search(r'\bphotocell\b|光感',quote,re.I))
            if re.search(r'\bonly (?:one|some)\b|\bexcept\b|not (?:all|the accessories)|仅|只移除|除了|部分',quote,re.I):return False
            if reviewed and re.search(r'\b(?:some|one of|part of)\b|\bnot\b.{0,20}\b(?:photocell|sensor|wiring|wire|cable)\b',quote,re.I):return False
            if rule.get('all_parts') and not targets and not re.search(r'\ball\b|\bevery\b|所有|全部',quote,re.I):return False
            if rule.get('all_parts') and re.search(r'\b(?:photocell|sensor|wire|cable|component|accessor\w*|part)\b.{0,35}\b(?:still|remains?|is)\s+connected\b|仍.{0,8}连接|还连着',quote,re.I):return False
            return (completion_supported(step,quote) and bool(re.search(r'\b(?:I|we)\b.{0,35}\b(?:disconnected|removed)\b|断开了|移除了',quote,re.I))
                    and (targets or bool(re.search(r'\b(?:accessor(?:y|ies)|components|parts)\b|零件|附件',quote,re.I))))
        if action=='single_light':
            return completion_supported(step,quote) and bool(re.search(r'\b(?:connected|tested|tried)\b.{0,35}\b(?:single|one) light\b|连接了?.{0,8}(?:单灯|一盏)',quote,re.I))
        if json.loads(step['completion_json']).get('kind')=='all_groups' and re.search(r'\bnot\s+(?:farther|further|away)\b|没有.{0,8}更远|没.{0,8}移动',quote,re.I):return False
        return completion_supported(step,quote)
    clauses=[c for c in re.split(r'(?<=[.!?。！？])\s*|\n+',current_customer_text(body)) if assertion_clause(c)]
    for item in service.get('step_feedback') or []:
        quote=item.get('quote') or ''
        if item.get('step_id')==step['step_id'] and item.get('status')=='completed' and quote in body and supported(quote):
            if assertion_clause(quote) and any(quote in c and supported(c) for c in clauses):return quote
    for clause in clauses:
        if supported(clause):return clause.strip()
    return ''


def advance_case(db,state,issue):
    from .troubleshooting import snapshot,_event
    steps=source_steps(db,issue['id'])
    if not steps:return None
    service=state.get('service_classification') or {}
    def result(stage,reason,step=None):
        value={'stage':stage,'reason':reason,'case_source':True,'issue_id':issue['id'],
               'source_digest':binding(steps[0]).get('source_digest'),'progress':snapshot(db,issue['conversation_id'])}
        if step:value['step']=dict(step)
        if binding(steps[0]).get('reviewed_rule_id'):value['breaker_kind']='builtin'
        return value
    if hard_hold(db,issue['id']):return result('manual_review','case_hard_hold')
    if not all(_reference(db,issue,binding(s)) for s in steps):return result('manual_review','case_source_changed')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='service_review'").fetchone():
        for row in db.execute('''SELECT e.payload,s.payload AS suggestion FROM service_issue_event e
            JOIN service_review r ON e.message_id='human-review:'||r.id
            JOIN agent_suggestions s ON s.id=r.suggestion_id WHERE e.issue_id=? AND r.action='approve'
            AND r.id=(SELECT max(r2.id) FROM service_review r2 WHERE r2.suggestion_id=r.suggestion_id)
            ORDER BY r.id DESC''',(issue['id'],)):
            try:
                event=json.loads(row['payload']);decision=json.loads(row['suggestion']).get('service_snapshot',{}).get('troubleshooting_decision',{})
                if decision.get('case_source') and event.get('resume_case_step') is False:
                    return result('manual_review','case_edited_instruction_requires_review')
            except (ValueError,TypeError):continue
    if issue['status'] in ('resolved','closed'):
        return result('manual_review','reported_recurrence_requires_review') if service.get('customer_feedback')=='still_broken' else result('resolved','issue_already_resolved')
    reconcile(db,issue,state['message_id']);steps=skip_reported_initial_reset(db,state,issue)
    delivered=[s for s in steps if s['sent_message_id']]
    from .diagnostic_followup import _claimed_media
    if _claimed_media(current_customer_text(state.get('body_text') or '')):
        return result('manual_review','customer_media_requires_review')
    current=next((s for s in steps if s['status'] not in ('completed','not_needed')),None)
    if binding(steps[0]).get('reviewed_rule_id') and current and current['status']=='sent':
        from .builtin_breaker import single_light_result
        outcome=single_light_result(state,current)
        if outcome:
            db.execute("UPDATE service_step SET status='completed',completed_message_id=?,result_quote=? WHERE issue_id=? AND step_id=? AND status='sent'",(state['message_id'],state.get('body_text'),issue['id'],current['step_id']))
            _event(db,issue['id'],state['message_id'],'builtin_single_light_result',{'outcome':outcome,'quote':state.get('body_text')})
            return result('manual_review','builtin_single_light_still_trips' if outcome=='still_trips' else 'builtin_external_wiring_review')
        if json.loads(current['completion_json']).get('case_action')=='single_light' and (service.get('customer_feedback')=='working' or re.search(r'single.light|one light|单灯|一盏',state.get('body_text') or '',re.I)):
            return result('manual_review','builtin_test_result_requires_review')
    if service.get('customer_feedback')=='working':
        status='manual_review' if state.get('intent')=='C' and not _transaction_withdrawn(state) else 'resolved'
        db.execute("UPDATE service_issue SET status=?,fault_status='resolved',last_message_id=? WHERE id=?",(status,state['message_id'],issue['id']))
        db.execute("UPDATE service_step SET status='not_needed' WHERE issue_id=? AND status<>'completed'",(issue['id'],))
        _event(db,issue['id'],state['message_id'],'resolved',{'quote':service.get('feedback_quote'),'source':'reviewed_case_step'})
        return result(status,'working_but_transaction_requested' if status=='manual_review' else 'customer_reports_working')
    current=next((s for s in steps if s['status'] not in ('completed','not_needed')),None)
    def exhausted():
        if service.get('customer_feedback') != 'still_broken' or not any(s['status'] == 'completed' for s in steps):
            return result('manual_review','case_steps_exhausted_requires_review')
        db.execute("UPDATE service_issue SET status='troubleshooting_failed',last_message_id=? WHERE id=?",
                   (state['message_id'],issue['id']))
        _event(db,issue['id'],state['message_id'],'troubleshooting_failed',{'quote':service.get('feedback_quote')})
        return result('evaluating_measures','verified_steps_completed_unsolved')

    if not current:return exhausted()
    if current['status']=='sent':
        quote=_action_quote(current,service,current_customer_text(state.get('body_text') or ''))
        if not quote:return result('troubleshooting','awaiting_step_feedback',current)
        db.execute("UPDATE service_step SET status='completed',completed_message_id=?,result_quote=? WHERE issue_id=? AND step_id=? AND status='sent'",(state['message_id'],quote,issue['id'],current['step_id']))
        _event(db,issue['id'],state['message_id'],'step_completed:'+current['step_id'],{'quote':quote,'source':'reviewed_case_step'})
        if service.get('customer_feedback')!='still_broken':return result('troubleshooting','awaiting_final_result')
        steps=source_steps(db,issue['id'])
        current=next((s for s in steps if s['status'] not in ('completed','not_needed')),None)
        if not current:return exhausted()
    if current['status']=='drafted' and _action_quote(current,service,current_customer_text(state.get('body_text') or '')):
        return result('manual_review','case_unrequested_action_requires_review',current)
    if current['status']=='drafted' and current['draft_source_message_id']==state['message_id'] and approved_events(db,issue,current):
        return result('awaiting_delivery','approved_step_awaiting_delivery',current)
    if json.loads(current['completion_json']).get('kind')=='human_review':
        return result('manual_review','source_step_requires_human_review',current)
    return result('manual_review','case_step_requires_review',current)


def render_case(db,state,decision=None):
    from .troubleshooting import snapshot,_event
    decision=decision or state.get('troubleshooting_decision') or {}
    if not decision.get('case_source'):return None
    issue=(snapshot(db,state['conversation_id']).get('current') or {})
    step=decision.get('step') or {}
    reason=decision['reason'];text='';evidence=[];followup={}
    if reason=='case_step_requires_review' and step:
        from .issue_taxonomy import _fields
        source=binding(step);ref=_reference(db,issue,source)
        if not ref:return {**state,'service_stage':'manual_review','service_review_reason':'case_source_changed','reply_draft':''}
        text=step['instruction'];scope=source.get('scope')
        warranty=(state.get('product_warranty') or {}).get('status')
        if scope=='in_warranty' and warranty!='in_warranty':text='This check applies only within the warranty period. '+text
        if scope=='out_of_warranty' and warranty!='out_of_warranty':text='This check applies only outside the warranty period. '+text
        evidence=[{'evidence_id':'ev-'+source['source_digest'],'canonical_id':ref['record_id'],'version':ref['version'],
                   'source_type':'product_issue_reference','document_title':Path(ref['source_file'].replace('\\','/')).name,
                   'supported_quote':_fields(ref['full_text']).get('处理措施（完整原文）','').strip(),
                   'locator':{'current_step_quote':source['source_quote'],'condition':source.get('scope')},
                   'scope_status':'verified','source_available':True,'citation_number':1}]
        if ref.get('_reviewed_rule'):
            rule=ref['_reviewed_rule']
            evidence=[{'evidence_id':'rule-'+rule['_version'][:24],'canonical_id':rule['id'],'version':rule['_version'],
                'source_type':'reviewed_business_rule','document_title':'变压器自带保护开关排障·业务修订版',
                'supported_quote':'\n'.join(s['source_quote']+'\n'+s['text'] for s in rule['steps']),'locator':{'rule_file':'agent/knowledge/builtin-breaker-reviewed.json',
                    'source_template_id':source.get('source_template_id'),'source_template_hash':source.get('source_template_hash'),
                    'current_step_quote':source['source_quote']},'scope_status':'verified','source_available':True,'citation_number':1}]
            origin=json.loads(source_steps(db,issue['id'])[0]['completion_json']).get('template_snapshot') or {}
            if origin:
                evidence.append({'evidence_id':'template-'+str(origin.get('version')),'canonical_id':origin['record_id'],'version':origin.get('version'),
                    'source_type':'customer_template_snapshot','document_title':'售后回复模板原文·归因分支已修订',
                    'supported_quote':'Question: '+origin['question']+'\nAnswer:\n'+origin['answer'],
                    'locator':{'record_id':origin['record_id'],'original_status':origin['status']},
                    'scope_status':'verified','source_available':True,'authority':'reference_only_superseded_diagnosis','citation_number':2})
        db.execute("UPDATE service_step SET status='drafted',draft_source_message_id=? WHERE issue_id=? AND step_id=? AND status IN ('pending','drafted')",(state['message_id'],issue['id'],step['step_id']))
        _event(db,issue['id'],state['message_id'],'case_step_drafted:'+step['step_id'],{'source_digest':source['source_digest']})
    elif reason=='awaiting_step_feedback':text='What was the result of the check we sent?'
    elif reason=='awaiting_final_result':text='After completing the check, is the product now working normally?'
    elif reason=='customer_reports_working':text='Thank you for confirming that the product is now working.'
    elif reason in ('builtin_single_light_still_trips','builtin_external_wiring_review'):
        from .builtin_breaker import load_rule
        rule=load_rule();text=rule['branches']['still_trips' if reason=='builtin_single_light_still_trips' else 'no_trip']
        evidence=[{'evidence_id':'rule-'+rule['_version'][:24],'canonical_id':rule['id'],'version':rule['_version'],
            'source_type':'reviewed_business_rule','document_title':'变压器保护开关·修订诊断分支',
            'supported_quote':text,'locator':{'rule_file':'agent/knowledge/builtin-breaker-reviewed.json','source_template_id':rule['source_template_id']},
            'scope_status':'verified','source_available':True,'citation_number':1}]
    elif reason=='customer_media_requires_review':
        followup={'kind':'review_customer_media','attachment_status':'customer_claimed_unverified','requires_human_review':True,
                  'source_issue_id':issue.get('id'),'review_instruction':'Verify attachment availability and review the fault evidence internally. Do not claim the video was inspected.'}
    progress=snapshot(db,state['conversation_id']);decision={**decision,'progress':progress}
    return {**state,'service_stage':decision['stage'],'service_review_reason':reason,
            'troubleshooting_decision':decision,'troubleshooting_progress':progress,
            'reply_draft':('Dear '+(state.get('customer_name') or 'Customer')+',\n\n'+text+'\n\nBest regards,\nSunvie Lighting After-Sales Team') if text else '',
            'knowledge_result':{'status':'found' if evidence else 'not_required','actionable':False,'evidence':evidence,'plan':None,
               'diagnostics':{'route':'reviewed_case_source_step','internal_warranty':state.get('product_warranty') or {},
                  'action_scopes':[binding(s) for s in source_steps(db,issue['id'])] if issue else [],
                  **({'source_template_id':binding(source_steps(db,issue['id'])[0]).get('source_template_id')} if issue and source_steps(db,issue['id']) and binding(source_steps(db,issue['id'])[0]).get('reviewed_rule_id') else {})}},
            'citation_check':{'status':'internal_only' if evidence else 'not_required'},
            'service_followup':followup,'refund_plan':None,'return_plan':None}
