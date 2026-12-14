"""Bounded evidence requests; customer reports never complete service steps.

This fallback does not diagnose faults or approve financial eligibility.
Customer media claims can route to internal review without a customer reply.
Quotes are customer assertions, not verified plan completion.
"""
import re
import json

from .service_flow import current_customer_text, current_manual_review_quote


def pending_followup_context(db,state):
    """Carry prior customer facts into an order-only reply, never prove delivery."""
    if not state.get('order_ids'):
        return {}
    tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'emails','agent_intents','agent_suggestions'}.issubset(tables):
        return {}
    current=db.execute('SELECT email_time FROM emails WHERE conversation_id=? AND message_id=? AND direction=?',
                       (state.get('conversation_id'),state.get('message_id'),'收')).fetchone()
    if not current:
        return {}
    previous=db.execute('''SELECT message_id,body_text,email_time FROM emails WHERE conversation_id=? AND direction='收'
        AND julianday(email_time)<julianday(?) ORDER BY julianday(email_time) DESC,message_id DESC LIMIT 1''',
        (state['conversation_id'],current['email_time'])).fetchone()
    if not previous:
        return {}
    row=db.execute('''SELECT s.payload FROM agent_suggestions s JOIN agent_intents i
        ON i.id=s.agent_intent_id AND i.conversation_id=s.conversation_id
        WHERE s.conversation_id=? AND i.message_id=? ORDER BY s.id DESC LIMIT 1''',
        (state['conversation_id'],previous['message_id'])).fetchone()
    if not row:
        return {}
    try:
        payload=json.loads(row['payload'])
        snapshot=payload.get('service_snapshot',{})
        pending=snapshot.get('service_followup',{})
        step=pending.get('pending_next_step')
        action_kind=pending.get('kind')
        # Ordinary product-identity order requests also need bounded history.
        # This restores a customer symptom, never delivery or completion proof.
        prior=snapshot.get('service_classification') or {}
        if (not action_kind and snapshot.get('service_stage')=='awaiting_order'
                and prior.get('status')=='ok' and prior.get('issue_kind')=='fault'
                and 'issue_description' not in (prior.get('missing_slots') or [])
                and any(isinstance(i,dict) and i.get('issue') for i in prior.get('issue_items',[]))):
            action_kind='request_order';step='review_fault_after_order_verification'
        is_order=action_kind=='request_order' and step in {
                'clarify_auto_timing','factory_reset_after_order_verification','review_fault_after_order_verification'}
        if not is_order and action_kind not in {'request_factory_reset','request_fault_media','clarify_auto_timing','confirm_reset_attempt'}:
            return {}
    except (ValueError,AttributeError,TypeError):
        return {}
    classification=snapshot.get('service_classification') or {}
    claimed=[item.get('sku') for item in classification.get('issue_items',[]) if isinstance(item,dict) and item.get('sku')]
    if snapshot.get('product_sku'):
        claimed.append(snapshot['product_sku'])
    context={'pending_next_step':step,'source_message_id':previous['message_id'],'claimed_skus':list(dict.fromkeys(claimed)),
            'previous_customer_message':current_customer_text(previous['body_text'] or '')[:4000],
            'delivery_verified':False,'plan_completion_verified':False}
    if is_order:return context
    selected=(snapshot.get('service_order_context') or {}).get('selected_item') or {}
    issue=(snapshot.get('troubleshooting_progress') or {}).get('current') or {}
    context.update(followup_kind=action_kind,previous_instruction=payload.get('draft') or '',
                   source_order_item_id=str(selected.get('item_id') or ''),source_order_id=selected.get('order_id'),
                   source_sku=selected.get('sku'),source_issue_id=issue.get('id'),
                   source_record_id=issue.get('record_id'),
                   source_review_reason=snapshot.get('service_review_reason') or '')
    columns={r[1] for r in db.execute('PRAGMA table_info(emails)')}
    if not {'send_status','to_email'}.issubset(columns) or 'conversations' not in tables:return context
    recipient=db.execute('SELECT email FROM conversations WHERE conversation_id=?',(state['conversation_id'],)).fetchone()
    instruction=' '.join(context['previous_instruction'].split())
    if not recipient or not recipient['email'] or not instruction:return context
    outgoing=db.execute('''SELECT message_id,body_text FROM emails WHERE conversation_id=? AND direction='发'
        AND send_status IN ('已发送','sent') AND lower(to_email)=lower(?)
        AND julianday(email_time)>julianday(?) AND julianday(email_time)<julianday(?)''',
        (state['conversation_id'],recipient['email'],previous['email_time'],current['email_time'])).fetchall()
    for email in outgoing:
        if instruction in ' '.join(current_customer_text(email['body_text'] or '').split()):
            context.update(delivery_verified=True,sent_message_id=email['message_id'])
            break
    return context


def delivered_followup(state,issue=None):
    """Only an actually delivered, same-item question may unlock its feedback."""
    from .legacy_review import read_review_snapshot
    context=read_review_snapshot(state.get('service_followup_context') or {})
    if issue is None:
        issue=(state.get('troubleshooting_progress') or {}).get('current')
    if context.get('source_issue_id') is not None and issue is None:return {}
    if context.get('source_issue_id') is None and issue is not None:return {}
    service=state.get('service_classification') or {}
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    normal=lambda value:re.sub(r'[^A-Z0-9]','',str(value or '').upper())
    if (state.get('service_flow_mode')!='enforce' or state.get('error') or service.get('status')!='ok'
            or not context.get('delivery_verified') or not context.get('sent_message_id')
            or context.get('followup_kind') not in {'request_factory_reset','request_fault_media','clarify_auto_timing','confirm_reset_attempt'}
            or (state.get('service_order_context') or {}).get('status')!='found'
            or not selected.get('item_id') or not selected.get('sku')
            or str(selected['item_id'])!=context.get('source_order_item_id')
            or selected.get('order_id')!=context.get('source_order_id')
            or selected.get('order_id') not in (state.get('order_ids') or [])
            or normal(selected['sku'])!=normal(context.get('source_sku'))
            or service.get('customer_feedback') in ('refused','unable')
            or context.get('source_review_reason') in ('review_required','electrical_fault_requires_review')
            or current_manual_review_quote(current_customer_text(state.get('body_text') or '').replace('?','.').replace('？','。'))):
        return {}
    items=service.get('issue_items') or []
    if len(items)>1:return {}
    if any(item.get('sku') and normal(item['sku'])!=normal(selected['sku']) or item.get('order_id') and item['order_id']!=selected['order_id'] for item in items):return {}
    if state.get('product_sku') and normal(state['product_sku'])!=normal(selected['sku']):return {}
    if issue is not None and (context.get('source_issue_id')!=issue['id'] or str(issue['order_item_id'])!=str(selected['item_id'])):
        return {}
    if issue is not None and context.get('source_record_id') and issue['record_id']!=context['source_record_id']:
        return {}
    if issue is not None and issue['record_id'] in ('product-issue-power-018','product-issue-power-019'):
        return {}
    return context


def _reported_actions(body):
    actions=[]
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',body):
        assertion=re.sub(r'"[^"]*"|“[^”]*”|‘[^’]*’','',clause)
        if (not clause or '?' in clause or '？' in clause
                or re.search(r'\bif\b|如果|(?:your|support.s?) (?:previous )?(?:message|email|instructions?)|you (?:said|wrote)',assertion,re.I)
                or re.search(r'\b(?:not|never|cannot|can.t|unable|haven.t|didn.t|couldn.t|will|should|would|could|might|need to|plan to|going to)\b.{0,20}\b(?:reset|restor|unplug|replug|power.cycl|push|press|tried|try|changed|change|switch)|(?:没有|未曾|尚未|无法|不能|准备|将要).{0,10}(?:复位|重置|断电|拔插|恢复|更换)',assertion,re.I)):
            continue
        asserted=bool(re.search(r'\b(?:I|we)\b|\bafter (?:restoring|resetting)\b|previously|已经|试过|已尝试',assertion,re.I))
        if not asserted:
            continue
        patterns={
            'factory_reset':r'\b(?:reset|restored|restoring|resetting)\b.{0,35}\bfactory\b|\b(?:tried|done|did|performed|completed)\b.{0,20}\bfactory reset\b|恢复出厂|重置出厂',
            'breaker_reset':r'\b(?:push|pushed|press|pressed|reset)\b.{0,45}\b(?:reset button|circuit breaker)\b|断路器复位|按.{0,8}复位按钮',
            'power_cycle':r'\b(?:unplug(?:ged)?|replug(?:ged)?|power.cycl(?:ed|ing))\b|\b(?:tried|done|did)\b.{0,25}\bpower cycle\b|断电|拔插|拔掉电源',
            'outlet_change':r'\b(?:try|tried|changed?|switched?)\b.{0,35}\b(?:different|other|another|multiple)\b.{0,15}\b(?:outlets?|sockets?)\b|换.{0,5}插座',
        }
        for kind,pattern in patterns.items():
            if re.search(pattern,assertion,re.I) and not any(a['kind']==kind for a in actions):
                actions.append({'kind':kind,'quote':clause.strip(),'verification':'customer_reported'})
        if (not any(a['kind'] in ('factory_reset','breaker_reset','reset_unspecified') for a in actions)
                and re.search(r'\b(?:I|we)\s+(?:(?:have|had|already|also|just|previously)\s+)*(?:(?:tried|attempted)\s+(?:to\s+|a\s+)?)?(?:reset|resetting)\b|\bafter resetting\b|已经重置|重置过',assertion,re.I)
                and re.search(r'\b(?:reset|resetting)\b(?=\s*(?:[.!?,;]|$)|\s+(?:it|(?:the|my|our)\s+(?:unit|transformer|device))\b)|已经重置|重置过',assertion,re.I)):
            actions.append({'kind':'reset_unspecified','quote':clause.strip(),'verification':'customer_reported'})
    return actions


def _order_only_reply(body,order_ids):
    remaining=body
    for order in order_ids:
        remaining=remaining.replace(order,'')
    words=re.findall(r'[A-Za-z]+|[\u4e00-\u9fff]+',remaining.lower())
    allowed={'my','order','number','is','here','the','it','hello','hi','thanks','thank','you','amazon','please','订单号是','订单号','我的订单号是'}
    return bool(order_ids) and all(word in allowed for word in words)


def _claimed_media(body):
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',body):
        assertion=re.sub(r'"[^"]*"|“[^”]*”|‘[^’]*’','',clause)
        if ('?' in clause or '？' in clause or re.search(r'\bif\b|如果',assertion,re.I)
                or re.search(r'\b(?:not|never|haven.t|didn.t|will|would|should)\b.{0,25}\battach|\bno (?:video|photo|picture|attachment)\b|(?:没有|未|将要).{0,8}附',assertion,re.I)):
            continue
        if re.search(r'\battach(?:ed|ment)\b.{0,60}\b(?:video|photo|picture)\b|\b(?:video|photo|picture)\b.{0,35}\battach(?:ed|ment)\b|附.{0,10}(?:照片|视频)',assertion,re.I):
            return True
    return False


def _delivered_feedback_reply(state,context):
    """One action after a delivered reset/question; no plan completion inferred."""
    body=current_customer_text(state.get('body_text') or '')
    service=state.get('service_classification') or {}
    phase=context['followup_kind']
    followup={'source':'delivered_diagnostic_followup','source_message_id':context['source_message_id'],
              'sent_message_id':context['sent_message_id'],'delivery_verified':True,
              'plan_completion_unchanged':True,'requires_human_review':True}
    if _claimed_media(body):
        return {**state,'reply_draft':'','service_stage':'manual_review','service_review_reason':'customer_media_requires_review',
                'refund_plan':None,'return_plan':None,
                'service_followup':{**followup,'kind':'review_customer_media','attachment_status':'customer_claimed_unverified',
                    'review_instruction':'Review the customer-provided fault video/photo. Verify attachment availability internally; no customer reply until review.'}}
    if phase in ('request_factory_reset','confirm_reset_attempt') and service.get('customer_feedback')=='still_broken':
        confirmed=any(a['kind']=='factory_reset' for a in _reported_actions(body))
        for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',body):
            if ('?' in clause or '？' in clause or re.search(r'\bif\b|如果|\b(?:not|never|haven.t|didn.t)\b.{0,20}\breset\b',clause,re.I)):
                continue
            if re.search(r'\bafter (?:the|that) reset\b|恢复出厂后|重置后',clause,re.I):confirmed=True
        if confirmed:
            followup.update(kind='request_fault_media',reported_actions=[{'kind':'factory_reset','quote':body,'verification':'customer_reported'}])
            text='Please send a clear photo or a short video showing the transformer display and the affected lights.'
        else:
            followup.update(kind='confirm_reset_attempt',reported_actions=[])
            text='Were you able to restore the transformer to its factory settings?'
        customer=state.get('customer_name') or 'Customer'
        return {**state,'service_followup':followup,'photo_or_video_needed':confirmed,
                'reply_draft':f'Dear {customer},\n\n{text}\n\nBest regards,\nSunvie Lighting After-Sales Team'}
    if (phase=='clarify_auto_timing' and state.get('service_stage')=='manual_review'
            and state.get('service_review_reason') in ('product_identity_order_review','knowledge_unavailable','knowledge_missing_or_version_changed')
            and re.search(r'\bdusk\b|\bdawn\b|黄昏|黎明',body,re.I)):
        return {**state,'reply_draft':'','service_followup':{**followup,'kind':'review_product_knowledge',
                'customer_detail_quote':body,'review_instruction':'Review the confirmed timing fault for the exact order SKU; no applicable product knowledge is confirmed. Do not substitute another model.'}}
    return state


def finalize_followup(state):
    """Enrich only fault fallback drafts; never mutate plans or order eligibility."""
    from .human_review import needs_manual_review
    if needs_manual_review(state):return state
    if (state.get('service_stage')=='clarifying_product'
            and (state.get('service_stage_proposal') or {}).get('reason')=='product_identity_needed'):
        return state  # Product identity questions are not an order or media request.
    service=state.get('service_classification') or {}
    # A verified current issue supplies product context for spontaneous media,
    # including missing parts and physical damage; no product word is required.
    current=(state.get('troubleshooting_progress') or {}).get('current') or {}
    context=state.get('service_order_context') or {};selected=context.get('selected_item') or {}
    catalog=state.get('service_product_context') or {};claims=service.get('issue_items') or []
    normal=lambda v:re.sub(r'[^A-Z0-9]','',str(v or '').upper())
    media_identity_ok=(len(claims)<=1
        and state.get('service_stage')!='clarifying_product'
        and catalog.get('status') not in ('ambiguous','unconfirmed','not_found','error')
        and (not catalog.get('sku') or normal(catalog['sku'])==normal(selected.get('sku')))
        and (not state.get('product_sku') or normal(state['product_sku'])==normal(selected.get('sku')))
        and not any(item.get('sku') and normal(item['sku'])!=normal(selected.get('sku'))
                    or item.get('order_id') and item['order_id']!=selected.get('order_id') for item in claims))
    if (state.get('service_flow_mode')=='enforce' and not state.get('error')
            and media_identity_ok
            and state.get('intent') not in ('B','D','E') and service.get('status')=='ok'
            and service.get('request_purpose')!='purchase'
            and service.get('customer_feedback') not in ('working','refused')
            and current.get('status') not in ('resolved','closed')
            and current.get('record_id') not in ('product-issue-power-018','product-issue-power-019')
            and context.get('status')=='found' and current.get('id') and selected.get('sku')
            and str(current.get('order_item_id'))==str(selected.get('item_id'))
            and current.get('sku')==selected.get('sku')
            and current.get('order_id')==selected.get('order_id')
            and selected.get('order_id') in (state.get('order_ids') or [])
            and (not service.get('record_id') or service['record_id']==current.get('record_id'))
            and _claimed_media(current_customer_text(state.get('body_text') or ''))):
        return {**state,'service_stage':'manual_review','service_review_reason':'customer_media_requires_review',
            'reply_draft':'','refund_plan':None,'return_plan':None,
            'service_followup':{'kind':'review_customer_media','attachment_status':'customer_claimed_unverified',
                'requires_human_review':True,'source_issue_id':current['id'],
                'previous_review_reason':state.get('service_review_reason') or '',
                'review_instruction':'Verify attachment availability and inspect the customer evidence internally; do not claim the media has been reviewed.',
                'order_eligibility_unchanged':True,'plan_completion_unchanged':True}}
    if (state.get('troubleshooting_decision') or {}).get('case_source'):
        # Source ownership must not hide a newly attached video on the same
        # item. After that guard, keep its ordinary progress/draft unchanged.
        return state
    delivered=delivered_followup(state)
    if (not delivered and (state.get('service_followup_context') or {}).get('delivery_verified')
            and (state.get('service_followup_context') or {}).get('followup_kind')):
        return state
    if delivered and not state.get('service_followup'):
        revised=_delivered_feedback_reply(state,delivered)
        if revised is not state:return revised
    reset_preview_blocked=state.get('service_review_reason')=='template_step_requires_review'
    if ((state.get('knowledge_result') or {}).get('template_result') or {}).get('status') in ('clarification','draft_reference') and not reset_preview_blocked:
        # Preserve the indexed preview and its citation provenance. The source
        # remains pending; an older generic fallback must not replace its draft.
        return state
    if (state.get('service_flow_mode')!='enforce' or state.get('service_followup')
            or state.get('error') or state.get('intent') in ('D','E')
            or state.get('service_stage') in ('resolved','troubleshooting','evaluating_measures','order_status')
            or service.get('request_purpose')=='purchase'
            or service.get('customer_feedback') in ('working','refused')):
        return state
    body=current_customer_text(state.get('body_text') or '')
    history=state.get('service_followup_context') or {}
    order_context=state.get('service_order_context') or {}
    selected=order_context.get('selected_item') or {}
    statement=state.get('customer_statement_context') or {}
    statement_resumed=bool(statement.get('source_message_id') and statement.get('verification')=='customer_reported'
        and order_context.get('status')=='found' and selected.get('item_id') and selected.get('sku')
        and len(service.get('issue_items') or [])<=1
        and catalog.get('status') not in ('ambiguous','unconfirmed','not_found','error')
        and (not catalog.get('sku') or normal(catalog['sku'])==normal(selected['sku']))
        and (not state.get('product_sku') or normal(state['product_sku'])==normal(selected['sku']))
        and selected.get('order_id') in (state.get('order_ids') or [])
        and not any(item.get('sku') and item['sku']!=selected['sku']
                    or item.get('order_id') and item['order_id']!=selected['order_id'] for item in service.get('issue_items',[])))
    resumed=bool(history and service.get('status')=='ok' and order_context.get('status')=='found'
        and selected.get('sku') and selected.get('item_id') and selected.get('order_id') in (state.get('order_ids') or [])
        and _order_only_reply(body,state.get('order_ids') or []))
    normalize_sku=lambda value:re.sub(r'[^A-Z0-9]','',str(value).upper())
    claims={normalize_sku(sku) for sku in history.get('claimed_skus',[]) if sku}
    if claims and claims!={normalize_sku(selected.get('sku',''))}:
        resumed=False
    # An order number carries no fresh fault description. Only the bounded
    # pending order request may supply that context; keep current feedback
    # and classification intact rather than quoting history as this turn.
    items=service.get('issue_items') or []
    resume_unclear=bool(resumed and service.get('issue_kind')=='unclear'
        and history.get('source_message_id') and not history.get('followup_kind')
        and history.get('pending_next_step') in {'clarify_auto_timing',
            'factory_reset_after_order_verification','review_fault_after_order_verification'}
        and state.get('intent') not in ('B','C')
        and service.get('request_purpose') in (None,'unclear','troubleshooting','product_question')
        and service.get('customer_feedback')!='unable'
        and len(items)<=1
        and not any(item.get('sku') and normalize_sku(item['sku'])!=normalize_sku(selected.get('sku',''))
                    or item.get('order_id') and item['order_id']!=selected.get('order_id') for item in items)
        and (not state.get('product_sku') or normalize_sku(state['product_sku'])==normalize_sku(selected.get('sku',''))))
    if service.get('issue_kind')!='fault' and not resume_unclear:
        return state
    if resumed:
        body=current_customer_text(history.get('previous_customer_message') or '')
    elif statement_resumed:
        body=current_customer_text(statement.get('customer_message') or '')
    # First restore a validated order-only continuation. Otherwise a reset
    # claim alone does not explain the fault: preserve symptom questions
    # instead of replacing them with a generic media request.
    if (not resumed and state.get('service_stage')=='clarifying_issue'
            and 'issue_description' in service.get('missing_slots', [])
            and not _claimed_media(body)):
        return state
    if current_manual_review_quote(body.replace('?','.').replace('？','。')) or re.search(r'\bit (?:works|is working) (?:now|normally)\b|现在正常|已经解决',body,re.I):
        return state
    if not re.search(r'transformer|变压器',body,re.I):
        return state
    draft=state.get('reply_draft') or ''
    if not draft and not (state.get('service_stage')=='manual_review'
                          and state.get('service_review_reason') in ('knowledge_unavailable','template_step_requires_review')):
        return state
    actions=_reported_actions(body)
    ambiguous_timing=bool(re.search(r'dusk.to.dawn|黄昏.*黎明|自动模式',body,re.I)
        and re.search(r'(?:not|won.t|cannot|didn.t).{0,25}turn on or off|自动模式.{0,10}(?:异常|不工作)',body,re.I))
    broken_breaker=bool(re.search(r'breaker.{0,100}(?:loose|broken)|断路器.{0,15}(?:损坏|松动)',body,re.I))
    if broken_breaker and not state.get('order_ids'):
        return state  # Reviewed sequence: order first; never ask to repeat a broken switch test.
    claimed=_claimed_media(body)
    if not (actions or ambiguous_timing or broken_breaker or claimed):
        return state
    if not (ambiguous_timing or broken_breaker or claimed or service.get('customer_feedback')=='still_broken'
            or re.search(r'no longer|still|trip(?:s|ping)? again|flashes|stopped working|仍|还是|依然',body,re.I)):
        return state
    followup={'kind':'clarify_auto_timing' if ambiguous_timing else 'request_fault_media',
              'reported_actions':actions,'attachment_status':'customer_claimed_unverified' if claimed else 'not_provided_to_agent',
              'requires_human_review':True,'source':'reviewed_business_followup',
              'order_gate_unchanged':True,'plan_completion_unchanged':True}
    if resumed:
        followup['source_message_id']=history.get('source_message_id')
        followup['source']='previous_customer_message_after_order_verification'
        for action in followup['reported_actions']:
            action['source_message_id']=history.get('source_message_id')
    if state.get('service_stage')=='awaiting_order':
        pending=('clarify_auto_timing' if ambiguous_timing else
                 'factory_reset_after_order_verification' if any(a['kind']=='power_cycle' for a in actions)
                 and not any(a['kind']=='factory_reset' for a in actions) else 'review_fault_after_order_verification')
        followup={**followup,'kind':'request_order','pending_next_step':pending}
        message='Could you please share your order number?'
    elif claimed:
        return {**state,'service_stage':'manual_review','service_review_reason':'customer_media_requires_review',
                'reply_draft':'','refund_plan':None,'return_plan':None,
                'service_followup':{**followup,'kind':'review_customer_media',
                    'previous_stage':state.get('service_stage'),
                    'previous_review_reason':state.get('service_review_reason') or '',
                    'review_instruction':'Check the customer-provided fault video/photo; verify attachment availability internally. No customer reply until review.',
                    'order_gate_unchanged':False,'order_eligibility_unchanged':True}}
    elif ambiguous_timing:
        message=('In automatic dusk-to-dawn mode, do the lights fail to turn on at dusk, fail to turn off at dawn, '
                 'or both?')
    elif (resumed and history.get('pending_next_step')=='factory_reset_after_order_verification'
            and re.search(r'display.{0,35}flash|numbers.{0,30}off and on',body,re.I)
            and any(a['kind']=='power_cycle' for a in actions)
            and not any(a['kind']=='factory_reset' for a in actions) and not broken_breaker):
        followup={**followup,'kind':'request_factory_reset','source_business_review':'2026-10-31',
                  'execution_state':'draft_only','awaiting_customer_result':True}
        message='Please restore the transformer to its factory settings and let us know whether the display and lights work normally afterward.'
    else:
        message='Please send a clear photo or a short video showing the transformer display and the affected lights.'
    customer=state.get('customer_name') or 'Customer'
    revised=f'Dear {customer},\n\n{message}\n\nBest regards,\nSunvie Lighting After-Sales Team'
    return {**state,'service_followup':followup,'reply_draft':revised,
            'photo_or_video_needed':followup['kind']=='request_fault_media'}
