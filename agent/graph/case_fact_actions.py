"""Choose bounded pending work from the canonical record, without extracting facts."""
from .case_fact_projection import bound


def plan(state):
    if not bound(state):
        return None
    progress=state['case_progress']
    facts=progress['facts']
    sem=facts.get('current_semantics') or {}
    goal=(facts.get('customer_goal') or {}).get('value')
    courtesy=sem.get('kind')=='courtesy'
    if (facts.get('resolution') or goal not in ('replace','refund','return','fault_followup')
            or goal in ('refund','return') and not courtesy or sem.get('technical_request')):
        return None
    if any(not c.get('resolved_by_scope') and c.get('slot')!='fulfillment_quantity' for c in facts['conflicts']):
        return None
    quantity_conflict=next((c for c in facts['conflicts'] if goal=='replace'
                            and c.get('slot')=='fulfillment_quantity' and not c.get('resolved_by_scope')),None)
    active=[c for c in facts['commitments'] if c.get('status')=='active']
    action=None
    if courtesy and active:
        action='acknowledge_pending_fulfillment'
    elif quantity_conflict:
        action='clarify_communicated_quantity'
    elif sem.get('kind')=='return_question' and goal=='replace':
        action='answer_return_question'
    elif (sem.get('kind')=='replacement_requested_after_declined_trial' and goal=='replace'
          and (facts.get('rejected_trial') or {}).get('value')=='bulb_trial'):
        action='review_fixture_request_after_declined_trial'
    elif (not courtesy and (facts.get('media') or {}).get('value')
          and facts.get('issue_key') and facts['issue_key']!=state.get('message_id')
          and facts['media'].get('state') in ('claimed','received')
          and not facts['media'].get('content_reviewed')
          and facts['media'].get('source_message_id')==state.get('message_id')
          and (facts.get('order_ids') or {}).get('value') and not facts.get('checks')):
        action='review_provided_media'
    if not action:
        return None
    return {'owner':'case_fact_actions','action':action,'source_message_id':state.get('message_id'),
            'progress_sha256':__import__(__package__+'.case_progress_action',fromlist=['_fingerprint'])._fingerprint(progress),
            'facts_sha256':progress['facts_sha256'],'financial_execution_authorized':False,
            'missing_fields':[],'remaining_data_gaps':['fulfillment_quantity_conflict'] if quantity_conflict else [],
            'remaining_authorization_gaps':['execution_not_authorized_by_this_adapter']}


def render(state,decision):
    if not decision or plan(state)!=decision:
        return {**state,'service_review_reason':'case_facts_action_context_changed',
                'reply_draft':'','return_plan':None,'refund_plan':None}
    facts=state['case_progress']['facts']
    goal=(facts.get('customer_goal') or {}).get('value')
    action=decision['action']
    if action=='acknowledge_pending_fulfillment':
        active=[c for c in facts['commitments'] if goal=='replace' and c.get('status')=='active' and c.get('kind')=='replacement_offer']
        contacts=all((facts.get(k) or {}).get('value') for k in ('recipient','shipping_address','delivery_phone'))
        text='You’re welcome.'
        if contacts:
            text+=' We have the delivery details you provided.'
        if active and active[-1].get('conditions'):
            text+=' The replacement option remains subject to the conditions already discussed; we will follow up after the remaining review.'
        elif active:
            text+=' We will follow up on the replacement arrangements already discussed.'
        else:
            text+=' We have recorded your reply and will follow up on the options discussed.'
        if active and any(c.get('slot')=='fulfillment_quantity' and not c.get('resolved_by_scope') for c in facts['conflicts']):
            text+=' We still need to reconcile the quantity stated in our earlier message before confirming fulfillment.'
        stage='awaiting_service_review'
    elif action=='clarify_communicated_quantity':
        requested=facts['requested_quantity']['value']
        promised=facts['promised_quantity']['value']
        text=(f'Thank you for the details. You requested {requested} replacement items, while our earlier message mentioned {promised}. '
              'We need to confirm the correct quantity before proceeding with the replacement arrangements.')
        stage='clarifying_issue'
    elif action=='answer_return_question':
        text='We have noted your replacement request and your question about returning the affected item.'
        if facts.get('pending_request') and not facts.get('media'):
            text+=' Please provide the evidence requested in our earlier message so we can confirm the next solution.'
        waiver=facts.get('return_not_required') or {}
        text+=(' As stated in our earlier message, you do not need to return the affected items.'
               if waiver.get('value') is True and waiver.get('verification')=='delivered_support_message' else
               ' We will also confirm whether a return is needed when we review the case; no shipment is being confirmed by this message.')
        stage='evaluating_measures'
    elif action=='review_fixture_request_after_declined_trial':
        text=('We have noted that you do not want to try replacement bulbs and are requesting replacement items instead. '
              'We will review that request alongside the evidence and issue you reported before confirming the next arrangement.')
        stage='verifying_return_policy'
    elif action=='review_provided_media':
        media=facts.get('media') or {}
        label='video' if media.get('kind')=='video' else 'photo' if media.get('kind')=='image' else 'photo or video'
        if media.get('channel')=='link':
            label+=' links'
        if media.get('channel')=='link':
            text=f'Thank you for providing the {label}. We still need to check access and review their content.'
        elif media.get('state')=='received':
            text=f'We received the {label}. Its content still needs to be reviewed.'
        else:
            text=f'You mentioned attaching a {label}. We still need to confirm access before reviewing its content.'
        text+=' We will review it alongside the issue and request you reported before confirming the next arrangement.'
        stage='verifying_return_policy'
    sub_intent={'replace':'replace','refund':'refund_money','return':'return_item'}.get(goal)
    return {**state,'intent':'C','sub_intent':sub_intent,'service_stage':stage,
            'service_review_reason':'case_facts_'+action,'service_stage_proposal':{'stage':stage,'reason':'case_facts_'+action},
            'service_classification':{'status':'ok','issue_kind':'fault',
                                      'request_purpose':'troubleshooting' if goal=='fault_followup' else 'return_refund',
                                      'knowledge_needs':[],'missing_slots':[]},
            'service_followup':{'kind':'case_fact_review',
                                'customer_reply_required':action not in ('acknowledge_pending_fulfillment','review_provided_media'),
                                'requires_human_review':True},
            'reply_draft':'Dear Customer,\n\n'+text+'\n\nBest regards,\nLinda\nSUNVIE Support Team',
            'return_plan':None,'refund_plan':None}
