"""Opt-in P0/P1 current-action gate. No database, model, network or fulfillment I/O."""
import json
import re
from pathlib import Path
from .service_flow import (current_customer_text, current_product_order_ids, is_public_request,
                           product_question_identity, product_question_stage)


RULES=json.loads((Path(__file__).parents[1]/'knowledge/business_rules_20261105_v1.json').read_text(encoding='utf-8'))
RULE_VERSION=RULES['version']


def enabled(state):
    return state.get('business_policy_enabled') is True


def known_orders(state):
    from .case_fact_projection import bound, canonical_present
    if canonical_present(state):
        if not bound(state):
            return []
        facts=state['case_progress']['facts']
        values=list((facts.get('order_ids') or {}).get('value') or [])
        context=state.get('service_order_context') or {}
        item=context.get('selected_item') or {}
        if (context.get('status')=='found' and all(item.get(k) for k in ('order_id','item_id','sku'))
                and (not values or item['order_id'] in values)):
            values.append(item['order_id'])
    else:
        from .order_identifiers import extract_order_ids
        source=current_customer_text(state.get('body_text') or '')+'\n'+(state.get('subject') or '')
        incoming=state.get('order_ids') or []
        values = (extract_order_ids(incoming) if isinstance(incoming,str) else [str(v).strip() for v in incoming if str(v).strip()]) + extract_order_ids(source)
    orders = {}
    for order in values:
        orders.setdefault(order.upper(), order)
    return list(orders.values())


def _trip(text):
    for clause in re.split(r'(?<=[.!?。！？])|\n',text):
        clause=re.sub(r'"[^"]*"|“[^”]*”','',clause)
        if re.search(r'\bif\b|假如|如果',clause,re.I):continue
        if re.search(r'\b(?:not|never|no|doesn.t|don.t|didn.t)\b.{0,18}\btrip|不(?:再|会)?跳闸|没有跳闸',clause,re.I):continue
        if re.search(r'\btrip(?:s|ped|ping)?\b.{0,50}\b(?:GFCI|breaker|circuit)\b|\b(?:GFCI|breaker|circuit)\b.{0,50}\btrip(?:s|ped|ping)?\b|跳闸',clause,re.I):return True
    return False


def _explicit_free(text):
    for clause in re.split(r'(?<=[.!?。！？])|\n',text):
        if re.search(r'\b(?:not|never|don.t|do not)\b.{0,20}\b(?:want|need|send|request)|不要|不需要',clause,re.I):continue
        if re.search(r'\bfree\s+(?:replacement|remote|part)|\b(?:refund|return|exchange)\s+(?:me|my)|免费(?:补发|更换)|请退款',clause,re.I):return True
        if re.search(r'\b(?:want|request|need|would like)\s+(?:a\s+)?(?:refund|return|exchange)\b|\b(?:please|can you|could you|would you)\s+(?:please\s+)?(?:refund|return|exchange)\b',clause,re.I):return True
    return False


def decide(state):
    if not enabled(state) or state.get('intent') in ('D','E'):return {}
    service=state.get('service_classification') or {}
    text=current_customer_text(state.get('body_text') or '')
    orders=known_orders(state)
    product=state.get('service_product_context') or {}
    context=state.get('service_order_context') or {}
    item=context.get('selected_item') or {}
    identified=(product.get('status')=='found' and bool(product.get('sku'))) or (
        context.get('status')=='found' and bool(item.get('sku')))
    purpose=service.get('request_purpose','unclear');kind=service.get('issue_kind','unclear')
    goal=service.get('customer_goal')
    if goal not in RULES['customer_goal_values']:
        goal=({'refund_money':'REFUND','return_item':'RETURN','replace':'REPLACEMENT',
            'resend_part':'MISSING_ITEMS','wrong_item':'WRONG_ITEM'}.get(state.get('sub_intent')) or
            {'purchase':'REPLACEMENT_PART_PURCHASE','order_shipping':'ORDER_STATUS','warranty':'WARRANTY',
             'troubleshooting':'PRODUCT_MALFUNCTION','product_question':'PRODUCT_USAGE'}.get(purpose,'UNCLEAR_REQUEST'))
    base={'status':'active','rule_version':RULE_VERSION,'customer_goal':goal,'order_need_now':False,
          'known_order_ids':orders,'step_completion':'UNKNOWN','sop_assessment':'UNKNOWN','allow_advisors':False,
          'product_sku':product.get('sku') or item.get('sku') or '',
          'selected_order_item_id':item.get('item_id') or '',
          'reported_checks':service.get('reported_checks') or [],'source_message_id':state.get('message_id'),
          'blocked_actions':['EXECUTE_REFUND','EXECUTE_SHIPMENT','INFER_SOP_COMPLETION'],
          'implementation_phase':'P0/P1','rules_applied':[]}
    def action(name,reason,stage='manual_review',node='service_response',rules=(),**extra):
        return {**base,'current_action':name,'reason':reason,'stage':stage,'allowed_next_node':node,
                'rules_applied':list(rules),**extra}
    def fault_review():
        review = state.get('sop_review') or {}
        service_item = context.get('selected_item') or {}
        if (not state.get('message_id') or review.get('message_id') != state['message_id']
                or review.get('conversation_id') != state.get('conversation_id')
                or (review.get('plan_id') and (
                    review.get('sku') != service_item.get('sku')
                    or review.get('order_item_id') != str(service_item.get('item_id'))
                    or review.get('record_id') != service.get('record_id')
                    or service.get('plan_version') not in (None, '', review.get('plan_version'))))):
            review = {}
        completion = review.get('step_completion', 'UNKNOWN')
        compliant = (completion == 'COMPLETED' and review.get('sop_assessment') == 'COMPLIANT'
                     and bool(review.get('plan_id') and review.get('plan_version'))
                     and review.get('basis') == 'approved_branch_verified')
        return action('HANDOFF_HUMAN',
                      'sop_compliant_remedy_review' if compliant else 'sop_evidence_requires_review',
                      rules=['R03','R05'], step_completion=completion,
                      sop_assessment='COMPLIANT' if compliant else 'UNKNOWN', sop_review=review)
    from .human_review import needs_manual_review
    if needs_manual_review(state):
        return action('HANDOFF_HUMAN','review_required')
    if _trip(text):
        return action('HANDOFF_HUMAN','review_required')
    if state.get('error') or service.get('status')!='ok':
        return action('HANDOFF_HUMAN','classification_requires_review',rules=['R01','R04'])
    from .smalltalk import is_smalltalk
    if is_smalltalk(state):
        return action('RESPOND_SMALLTALK','smalltalk_direct_llm','smalltalk','smalltalk_reply',
                      customer_goal='OTHER_CUSTOMER_REQUEST')
    if service.get('customer_feedback') in ('refused','unable'):
        return action('HANDOFF_HUMAN','customer_feedback_requires_review',rules=['R03'])
    paid_purchase = False
    if purpose == 'purchase':
        from .after_sales_request import purchase_request

        paid_purchase, transaction = purchase_request(state)
        if _explicit_free(text) or transaction:
            return action('HANDOFF_HUMAN','purchase_transaction_conflict',rules=['R12'])
    if state.get('history_required') is True and state.get('history_status') not in ('available','recovered'):
        return action('HANDOFF_HUMAN','required_history_unavailable',rules=['R01'])
    from .fault_intake import needs_symptom_clarification, review_reason, remedy_options_stage
    options=remedy_options_stage(state)
    if options:
        name={'awaiting_order':'REQUEST_ORDER','clarifying_product':'REQUEST_PRODUCT_SELECTION',
              'clarifying_issue':'REQUEST_PURCHASE_DETAILS','knowledge_reply':'LOOKUP_KNOWLEDGE',
              'evaluating_measures':'AFTER_SALES_REVIEW'}.get(options['stage'],'HANDOFF_HUMAN')
        return action(name,options['reason'],options['stage'],rules=['R02'],
                      order_need_now=name=='REQUEST_ORDER')
    fault_intake_reason = review_reason(state)
    if fault_intake_reason:
        return action('HANDOFF_HUMAN',fault_intake_reason,rules=['R02','R04'])
    if (needs_symptom_clarification(state)
            or (kind in ('fault','unclear') and 'issue_description' in service.get('missing_slots',[]))):
        return action('REQUEST_SYMPTOMS','current_symptom_missing','clarifying_issue',rules=['R02','R04','R10'])
    public=purpose in ('purchase','product_question','troubleshooting') and not _explicit_free(text)
    if public:
        question = product_question_stage(state) if is_public_request(state) else None
        if question:
            stage, reason = question['stage'], question['reason']
            if reason == 'general_public_knowledge':
                return action('LOOKUP_KNOWLEDGE', 'general_knowledge_request', stage, 'reply_drafter',
                              rules=['R06','R10'], legacy_intent='A', product_sku='', selected_order_item_id='')
            identity = product_question_identity(state)
            fields = {'product_sku': identity.get('sku', ''), 'selected_order_item_id': identity.get('item_id', '')}
            if stage == 'knowledge_reply':
                return action('LOOKUP_KNOWLEDGE', 'verified_identity_knowledge_request' if identity else reason,
                              stage, 'reply_drafter', rules=['R06','R12'], legacy_intent='A', **fields)
            name = {'product_identity_order_needed': 'REQUEST_ORDER',
                    'product_identity_order_lookup': 'CHECK_ORDER_STATUS',
                    'product_identity_order_selection': 'REQUEST_PRODUCT_SELECTION',
                    'product_identity_order_review': 'HANDOFF_HUMAN',
                    'public_product_details_needed': 'REQUEST_PRODUCT_DETAILS'}[reason]
            if name == 'HANDOFF_HUMAN':
                reason = 'provided_order_product_requires_internal_review'
            if name == 'CHECK_ORDER_STATUS':
                fields['known_order_ids'] = sorted(current_product_order_ids(state))
            return action(name, reason, stage, rules=['R02','R08'], order_need_now=name == 'REQUEST_ORDER', **fields)
        if paid_purchase and not (product.get('status') == 'found' and product.get('sku')
                                  and product.get('identity_source') != 'verified_order_item'):
            return action('REQUEST_PRODUCT_DETAILS','purchase_identity_needed','clarifying_product',
                          rules=['R02','R08'], product_sku='', selected_order_item_id='')
        if not identified:
            if orders:
                return action('HANDOFF_HUMAN','provided_order_product_requires_internal_review',rules=['R02','R08'])
            if goal=='PRE_PURCHASE_INQUIRY':
                return action('REQUEST_PRODUCT_DETAILS','pre_purchase_identity_needed','clarifying_product',rules=['R02','R08'])
            return action('REQUEST_ORDER','product_identity_required_now','awaiting_order',rules=['R02','R08'],order_need_now=True)
        return action('LOOKUP_KNOWLEDGE','verified_identity_knowledge_request','knowledge_reply','reply_drafter',rules=['R06','R12'],legacy_intent='A')
    if state.get('intent')=='F' or goal=='UNCLEAR_REQUEST' and kind=='unclear':
        return action('REQUEST_SYMPTOMS','request_unclear','clarifying_issue',rules=['R02','R04'])
    if kind=='fault' and identified:
        return fault_review()
    transactional=state.get('intent') in ('B','C') or purpose in ('warranty','return_refund','order_shipping')
    if transactional and not orders:
        return action('REQUEST_ORDER','transaction_order_required_now','awaiting_order',rules=['R02'],order_need_now=True)
    if transactional and context.get('status') in ('error','not_found','not_provided',None):
        return action('HANDOFF_HUMAN','provided_order_lookup_requires_review',rules=['R02'])
    if (state.get('intent')=='B' or purpose=='order_shipping') and len(orders)==1 and context.get('status') in ('found','ambiguous'):
        return action('CHECK_ORDER_STATUS','verified_order_status_request','order_status','order_status',rules=['R02'],legacy_intent='B')
    if transactional and (context.get('status')=='ambiguous' or not identified):
        return action('REQUEST_PRODUCT_SELECTION','affected_order_item_ambiguous','clarifying_product',rules=['R02','R08'])
    if state.get('intent')=='B' or purpose=='order_shipping':
        return action('CHECK_ORDER_STATUS','verified_order_status_request','order_status','order_status',rules=['R02'],legacy_intent='B')
    if kind=='fault':
        return fault_review()
    if kind == 'compatibility_mismatch':
        return action('HANDOFF_HUMAN','compatibility_requires_review',rules=['R02','R04'])
    if kind in ('missing_part','wrong_item'):
        return action('HANDOFF_HUMAN','parts_or_policy_mapping_requires_review',rules=['R03','R09'])
    if kind=='non_fault_return':
        return action('AFTER_SALES_REVIEW','non_fault_return_policy_review','evaluating_measures','service_response',rules=['R03'],legacy_intent='C')
    return action('REQUEST_SYMPTOMS','current_request_details_needed','clarifying_issue',rules=['R04','R10'])


def apply_decision(state):
    decision=decide(state)
    if not decision:return state
    update={'business_decision':decision,'order_ids':decision['known_order_ids'],
            'service_stage':decision['stage'],'service_review_reason':decision['reason'],
            'service_stage_proposal':{'stage':decision['stage'],'reason':decision['reason']}}
    if decision['reason'] == 'product_identity_order_lookup':
        # Preserve the identifiers used for the existing snapshot. Newly
        # reported identifiers are for the next lookup only.
        update.pop('order_ids')
    if decision.get('legacy_intent'):
        update.update(intent=decision['legacy_intent'],sub_intent=None)
    if not decision['allow_advisors']:update.update(refund_plan=None,return_plan=None)
    return {**state,**update}


def render_response(state):
    decision=state.get('business_decision') or {}
    if not enabled(state) or decision.get('status')!='active':return None
    action=decision['current_action']
    if action == 'HANDOFF_HUMAN':
        from .human_review import internal_review
        from .business_action_plan import align_presentation
        return align_presentation(internal_review(state))
    messages={
        'REQUEST_ORDER':'Could you please share your order number so we can verify the information needed for the next step?',
        'REQUEST_SYMPTOMS':'Could you please tell us more about the problem and what you would like us to help with?',
        'REQUEST_PRODUCT_SELECTION':'Could you please confirm which item in your order needs assistance?',
        'REQUEST_PRODUCT_DETAILS':'Could you please share the model or product link you are considering, or tell us what you need it for?'}
    if action not in messages:return None
    from .business_action_plan import align_presentation
    return align_presentation({**state,'reply_draft':f"Dear {state.get('customer_name') or 'Customer'},\n\n{messages[action]}\n\nBest regards,\nLinda\nSUNVIE Support Team",'refund_plan':None,'return_plan':None})


def has_current_business_action(state):
    mid = state.get('message_id')
    route = state.get('workflow_action') or {}
    decision = state.get('business_decision') or {}
    return (enabled(state) and bool(mid) and not state.get('error') and route.get('source') == 'service_gate'
            and route.get('source_message_id') == decision.get('source_message_id') == mid
            and decision.get('status') == 'active')


def save_boundary(state, *, record_progress=True, use_planned_action=False):
    if not enabled(state):return state
    planned = use_planned_action and has_current_business_action(state)
    updated=state if planned else apply_decision(state)
    decision=updated.get('business_decision') or {}
    if decision.get('status')!='active':return state
    from .business_action_plan import align_presentation
    # A stale mail/image/review version is not a valid basis for ANY new draft,
    # including a safety response. Revalidate internally before drafting again.
    if state.get('deferred') is True:
        reason=state.get('service_review_reason') or state.get('error') or 'image_order_context_changed'
        decision={**decision,'current_action':'HANDOFF_HUMAN','reason':reason,
                  'stage':'manual_review','allowed_next_node':'service_response','allow_advisors':False,
                  'step_completion':'UNKNOWN','sop_assessment':'UNKNOWN','sop_review':{}}
        return align_presentation({**updated,'business_decision':decision,'service_stage':'manual_review',
            'service_review_reason':reason,'service_stage_proposal':{'stage':'manual_review','reason':reason},
            'reply_draft':'','refund_plan':None,'return_plan':None})
    from .human_review import current_message_review, needs_manual_review
    if needs_manual_review(state):
        decision={**decision,'current_action':'HANDOFF_HUMAN','reason':'review_required',
                  'stage':'manual_review','allowed_next_node':'service_response','allow_advisors':False,
                  'step_completion':'UNKNOWN','sop_assessment':'UNKNOWN','sop_review':{}}
        return align_presentation(current_message_review({**updated,'business_decision':decision},
            record_progress=record_progress))
    if state.get('manual_reply'):
        return state
    from .human_review import is_timeout_acknowledgement
    if is_timeout_acknowledgement(state):
        return state
    from .return_intake import KIND as STANDARD_RETURN_KIND
    from .knowledge_gap_reply import REVIEW_KIND as SCENE_REVIEW_KIND
    kind = (state.get('service_followup') or {}).get('kind')
    if kind == 'replacement_shipping_details_received' and not state.get('error'):
        return {**state, 'business_decision':{**decision,'current_action':'AFTER_SALES_REVIEW',
                'reason':kind,'stage':state['service_stage'],'allowed_next_node':'service_response',
                'allow_advisors':False,'order_need_now':False}}
    from .light_out import KIND as LIGHT_OUT_KIND
    if kind == LIGHT_OUT_KIND and not state.get('error'):
        return state
    if kind == STANDARD_RETURN_KIND:
        return state
    if kind == SCENE_REVIEW_KIND and state.get('service_stage') == 'clarifying_issue':
        return align_presentation({**state, 'business_decision': {**decision, 'current_action': 'REQUEST_SYMPTOMS',
            'stage': 'clarifying_issue', 'reason': state['service_review_reason']}})
    original=state.get('business_decision') or {}
    if original.get('current_action')=='LOOKUP_KNOWLEDGE' and state.get('service_stage') in ('clarifying_product','awaiting_order'):
        return state
    if ((original.get('status')=='active' and state.get('service_stage')=='manual_review')
            or state.get('service_review_reason')=='deadline_exceeded'):
        # Retrieval found is not approval. Keep source, template and catalog holds.
        reason=state.get('service_review_reason') or 'knowledge_requires_review'
        decision={**decision,'current_action':'HANDOFF_HUMAN','reason':reason,
                  'stage':'manual_review','allowed_next_node':'service_response','allow_advisors':False}
        updated={**updated,'business_decision':decision,'service_stage':'manual_review',
                 'service_review_reason':reason,'service_stage_proposal':{'stage':'manual_review','reason':reason}}
    if decision.get('current_action')=='LOOKUP_KNOWLEDGE' and state.get('rag_status') in ('failed','disabled','not_found'):
        decision={**decision,'current_action':'HANDOFF_HUMAN','reason':'knowledge_requires_review',
                  'stage':'manual_review','allowed_next_node':'service_response'}
        updated={**updated,'business_decision':decision,'service_stage':'manual_review','service_review_reason':decision['reason']}
    from .return_policy_review import REVIEW_KIND as RETURN_REVIEW_KIND
    from .fault_intake import REVIEW_KIND as FAULT_REVIEW_KIND, needs_symptom_clarification
    if (kind == RETURN_REVIEW_KIND or (kind in (FAULT_REVIEW_KIND, SCENE_REVIEW_KIND)
            and state.get('service_review_reason') == decision.get('reason'))):
        return align_presentation(updated)
    if (decision.get('reason') == 'current_symptom_missing' and needs_symptom_clarification(state)
            and state.get('reply_draft')):
        return align_presentation(updated)
    if planned and updated.get('reply_draft') and updated.get('service_stage') == decision.get('stage'):
        return align_presentation(updated)
    return render_response(updated) or align_presentation(updated)
