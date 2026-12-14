"""Single writer for sourced case facts; all compatibility views derive from here."""
from copy import deepcopy
from hashlib import sha256
import json
import re
import sqlite3

from . import case_fact_extractors as extract
from .order_identifiers import extract_order_ids, subject_order_ids
from .service_flow import current_customer_text


def digest(facts):
    return sha256(json.dumps(facts,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()


def order_list(value):
    return extract_order_ids(value) if isinstance(value,str) else list(value or [])


def fact(value,row,quote=None,verification='customer_reported',**extra):
    return {'value':value,'source_message_id':row.get('message_id'),
            'quote':quote if quote is not None else current_customer_text(row.get('body_text') or ''),
            'verification':verification,**extra}


def _number(value):
    return int(value) if value.isdigit() else extract._NUMBER_WORDS.index(value.lower())


def _courtesy(text,customer_name=''):
    from .after_sales_followup import _MAIL_SIGNATURE
    text=_MAIL_SIGNATURE.sub('',text).strip()
    lines=[x.strip(' ,.!') for x in text.splitlines() if x.strip(' ,.!')]
    names={customer_name.strip(),customer_name.strip().split(' ',1)[0]}-{''}
    return bool(lines and all(re.fullmatch(r'(?:thank you|thanks)(?: so much| very much)?(?:,? (?:Linda|for (?:your|the) (?:help|reply)))?|'
                                          r'Linda',x,re.I) or x in names for x in lines)
                and re.search(r'\b(?:thank you|thanks)\b',text,re.I))


def _current_semantics(text,mid,goal,customer_name=''):
    compact=' '.join(text.split())
    positive_fixture=any(_positive_fixture_request(c) for c in extract._clauses(text))
    reject_bulbs=bool(goal=='replace' and positive_fixture and re.search(r'\b(?:wast\w* (?:time and money|money)|do not want|don.t want|instead)\b',compact,re.I)
                      and re.search(r'\b(?:new|replacement) bulbs\b',compact,re.I)
                      and re.search(r'\b(?:replacement (?:spotlight )?fixtures|replacement lights)\b',compact,re.I))
    return_question=bool(re.search(r'\b(?:do|would|will) (?:I|we) (?:need|have) to return\b|\b(?:must|should) (?:I|we) return\b',text,re.I))
    return {'kind':'courtesy' if not goal and _courtesy(text,customer_name) else 'replacement_requested_after_declined_trial' if reject_bulbs
            else 'return_question' if return_question else 'substantive',
            'source_message_id':mid,'return_question':return_question,'rejected_bulb_trial':reject_bulbs,
            'technical_request':bool(re.search(r'\b(?:instructions?|manual|diagram|programming|configuration)\b',compact,re.I)),
            'video_needed_question':bool(re.search(r'\b(?:do you need|should I (?:send|take))\b.{0,25}\b(?:a )?video\b',compact,re.I))}


def _asserted(clause):
    return bool('?' not in clause and '？' not in clause and extract.is_current_clause(clause))


def _assertions(clauses):
    result=[]
    for clause in clauses:
        observation=re.split(r'[,，]\s*(?:can|could|would) you (?:please )?help|\s+[-–—]\s*possible to replace',clause,maxsplit=1,flags=re.I)[0]
        if extract.customer_words(observation) == observation.strip() and _asserted(observation):
            result.append(observation)
    return result


def _positive_fixture_request(clause):
    clause=extract.customer_request_words(clause)
    return bool(_asserted(clause) and re.search(
        r'\b(?:please (?:send|replace)|I (?:would appreciate you sending|request|would like|want|need))\b[^.!?]{0,65}\b(?:replacement )?(?:spotlight )?(?:fixtures|lights)\b',clause,re.I))


def _requested_product(clauses):
    """Read the object of an affirmative customer replacement request."""
    prefix=re.compile(r'\b(?:please (?:send|replace)|(?:could|can|would) you (?:please )?(?:send|replace)|'
                      r'I (?:would appreciate you sending|request|would like|want|need))\b',re.I)
    found=[]
    for clause in clauses:
        clause=extract.customer_request_words(clause)
        if (extract._goal([clause])!='replace' and not _positive_fixture_request(clause)
                or not _asserted(clause.rstrip('?？'))):
            continue
        if request:=prefix.search(clause):
            if product:=extract._PRODUCT.search(clause,request.end()):
                found.append(product)
    return found[0] if len({p[0].lower().rstrip('s') for p in found})==1 else None


def _product_role(value):
    name=value.lower().rstrip('s')
    return 'fixture' if name in ('light','fixture','spotlight','lamp') else name


def _goal(clauses):
    per_clause=[extract._goal([c]) for c in clauses]
    if 'refund' in per_clause:
        return 'refund'
    if any(_positive_fixture_request(c) for c in clauses) and not any(
            re.search(r'\b(?:stop|pause|hold|cancel|do not ship|don.t ship|do not send)\b',c,re.I) for c in clauses):
        return 'replace'
    return extract._goal(clauses)


def _observations(row,db,*,prior_object=''):
    """One extraction pass per source; never inspect old agent/pilot snapshots."""
    text=current_customer_text(row.get('body_text') or '')
    clauses=extract._clauses(text,prior_object=prior_object)
    # Questions about a return are not affirmative requests to change the goal.
    goal_clauses=[c for c in clauses if not re.search(r'\b(?:do|would|will) (?:I|we) (?:need|have) to return\b',c,re.I)]
    goal=_goal(goal_clauses)
    affirmative=_assertions(clauses)
    symptom=extract._symptom(affirmative)
    if not symptom:
        symptom=next((c for c in affirmative if re.search(r'\b(?:lights?|fixtures?|transformers?|remotes?|connectors?)\b[^.!?]{0,30}\b(?:arrived (?:broken|damaged)|(?:is|are) damaged)\b',c,re.I)),'')
    if not symptom:
        symptom=next((c for c in affirmative if re.search(r'\b(?:dont work|doesnt work|wont turn on)\b',c,re.I)),'')
    requested_clauses=[]
    for clause in clauses:
        words=extract.customer_request_words(clause)
        choice=extract._goal([words])
        if choice in ('declined','on_hold'):
            continue
        if (choice in ('replace','return','refund') or _positive_fixture_request(words)
                or extract.requests_direct_action(words)):
            requested_clauses.append(words)
    counts=extract._counts(affirmative,row.get('message_id'),requested_clauses=requested_clauses)
    compact=' '.join(text.split())
    n=extract._NUMBER
    patterns={'purchased':rf'\b(?:set|box|pack) of\s+{n}\s+(?:lights?|lamps?|fixtures?)\b',
              'affected':rf'\b{n}\s+(?:of (?:the |my |our )?)?(?:defective |broken )?(?:lights?|lamps?|fixtures?)\s+(?:(?:are |is )?off(?: and (?:dont|don.t|do not) work)?|(?:did|do|does) not work)\b',
              'requested':rf'\b(?:send|sending) (?:me|us)\s+{n}\s+(?:replacement (?:spotlight )?)?(?:lights?|fixtures?)\b'}
    for name,pattern in patterns.items():
        if name=='requested':
            matches=[m for clause in requested_clauses for m in extract.requested_quantity_matches(pattern,clause)]
        else:
            matches=[m for clause in affirmative if (m:=re.search(pattern,clause,re.I))]
        if matches and len({_number(m[1]) for m in matches})==1:
            match=matches[0]
            # The original full current paragraph is the exact provenance;
            # folded-text matching is never presented as a literal source quote.
            counts[name]=fact(_number(match[1]),row,text,unit='piece')
    if defective:=next((m for c in affirmative if (m:=re.search(rf'\b{n}\s+(?:defective|broken)\s+(?:lights?|lamps?|fixtures?)\b',c,re.I))),None):
        counts['affected']=fact(_number(defective[1]),row,text,unit='piece')
    out={}
    for name,f in counts.items():
        if f.get('quote') and f['quote'] not in text:
            f={**f,'quote':text}
        out[name+'_quantity']={**f,'verification':'customer_reported'}
    if goal:
        out['customer_goal']=fact(goal,row)
    from .quantity_reports import analyze as quantity_report
    from .customer_statements import _reports_resolved
    relation=quantity_report(text,row.get('message_id'))
    # Appended requests for help do not turn the preceding fault assertion
    # into a hypothetical question. Preserve the original quote explicitly.
    if relation and relation.get('status')=='not_asserted' and affirmative:
        asserted_relation=quantity_report(' '.join(affirmative),row.get('message_id'))
        if asserted_relation and not asserted_relation.get('status'):
            relation={**asserted_relation,'quote':text}
    rejected=bool(relation and relation.get('status') in ('not_asserted','reported_resolved','conflicting'))
    persistent=bool(re.search(r'\b(?:still|second|another|other)\b[^.!?]{0,60}\b(?:not work|does not work|doesn.t work|broken|failed)\b',text,re.I))
    recovered=bool(not persistent and (_reports_resolved(text) or relation and _reports_resolved_quote(relation)))
    if relation:
        out['component_quantity_report']=fact(relation,row,relation.get('quote') or text,relation.get('verification') or 'customer_reported')
    if rejected or recovered:
        for key in ('affected_quantity','purchased_quantity'):
            out.pop(key,None)
    if recovered:
        out['resolution']=fact('reported_resolved',row)
    if symptom and not rejected and not recovered:
        out['issue']=fact(symptom,row,symptom)
    elif not recovered and any(extract._VAGUE_ONLY.fullmatch(c) for c in affirmative):
        out['issue']=fact(next(c for c in affirmative if extract._VAGUE_ONLY.fullmatch(c)),row,is_specific=False)
    requested_product=_requested_product(clauses)
    if requested_product:
        out['requested_product']=fact(requested_product[0],row,requested_product[0])
    # Only an actual fault description or an affirmative requested object can
    # identify the affected product. Normal checks and rejected suggestions
    # are not identity corrections just because they name a component first.
    product=extract._PRODUCT.search((out.get('issue') or {}).get('value') or '')
    if product and (re.match(r'light[- ]sensing',product.string[product.start():],re.I)
                    or extract._LOOSE_CLIP.search(text) and product[0].lower().rstrip('s')=='bulb'):
        product=None
    if product:
        out['reported_product']=fact(product[0],row,product[0],basis='reported_fault')
    elif requested_product:
        out['reported_product']=fact(requested_product[0],row,requested_product[0],basis='replacement_request')
    if spec:=re.search(r'\b(?:MR\s*16|GU\s*10)\b',text,re.I):
        out['product_specification']=fact(re.sub(r'\s+','',spec[0]).upper(),row,spec[0])
    body_ids=extract_order_ids(extract._without_media_links(text))
    subject_ids=subject_order_ids(row.get('subject') or '')
    ids=body_ids or subject_ids
    if ids:
        out['order_ids']=fact(ids,row,**({'source_field':'subject'} if not body_ids else {}))
    if len(ids)>1 or body_ids and subject_ids and set(body_ids)!=set(subject_ids) and not extract._NEW_ISSUE.search(text):
        out['identity_conflict']=fact(True,row)
    if db is not None:
        observation=extract._current_receipt_observation(db,{**row,'body_text':row.get('body_text') or ''})
        if observation:
            out['receipt_observation']=deepcopy(observation)
            out['order_ids']=fact([observation['order_id']],row,verification='document_reported_not_order_verified',
                                  attachment_id=observation['attachment_id'],file_sha256=observation['file_sha256'])
    links=re.findall(r'https?://[^\s<>]+',text)
    media_claims=[c for c in clauses if _asserted(re.sub(r'https?://\S+','',c)) and re.search(
        r'\b(?:(?:I|we)(?: have|[’\']ve)? attached|Attached (?:is|are)|Here (?:is|are)|Please see)\b[^.!?]{0,80}\b(?:photos?|pictures?|videos?)\b',c,re.I)]
    explicit_link=bool(extract._MEDIA_LINK_REPLY.search(text) or extract._EMBEDDED_VIDEO_LINK.search(text))
    media_kind=('video' if any(re.search(r'\bvideo',c,re.I) for c in media_claims)
                or extract._MEDIA_NOTE.fullmatch(text) and re.search(r'\bvideo',text,re.I) else 'image')
    if links and (media_claims or explicit_link):
        media_kind='video' if re.search(r'\bvideo\b',text,re.I) else media_kind
        out['media']=fact(True,row,state='claimed',kind=media_kind,channel='link',count=len(set(links)),content_reviewed=False)
    elif media_claims:
        out['media']=fact(True,row,state='claimed',kind=media_kind,content_reviewed=False)
    elif extract._MEDIA_NOTE.fullmatch(text):
        out['media']=fact(True,row,state='claimed',kind=media_kind,content_reviewed=False)
    elif any(extract._MEDIA_NOTE.fullmatch(c) for c in affirmative):
        out['media']=fact(True,row,state='claimed',kind='video' if re.search(r'\bvideo',text,re.I) else 'image',content_reviewed=False)
    if extract._MEDIA_UNABLE_REPLY.search(text):
        out['media']=fact(True,row,state='unable',content_reviewed=False)
    if db is not None:
        try:
            if extract._present_media(db,row['message_id']):
                types=[r[0].lower() for r in db.execute('SELECT mime_type FROM attachments WHERE email_id=?',(row['message_id'],))
                       if r[0] and r[0].lower().startswith(('video/','image/'))]
                media_kind='video' if types and all(t.startswith('video/') for t in types) else 'image' if types and all(t.startswith('image/') for t in types) else 'photo_or_video'
                out['media']=fact(True,row,state='received',kind=media_kind,verification='present_unreviewed',content_reviewed=False)
        except sqlite3.Error:
            pass
    checks=extract._checks(affirmative,row.get('message_id'))
    if checks:
        out['checks']=[{**c,'verification':'customer_reported'} for c in checks]
    if extract._LOOSE_CLIP.search(text):
        out['mechanical_clip_fault']=fact(True,row)
    sem=_current_semantics(text,row.get('message_id'),goal,row.get('customer_name') or '')
    if sem['rejected_bulb_trial']:
        out['rejected_trial']=fact('bulb_trial',row)
        out['customer_goal']=fact('replace',row)
    return out,sem


def enrich(state,db,current,customers,progress):
    """Write canonical facts once from scoped source observations and verified context."""
    facts={}
    extracted_checks=[]
    # Temporary observations are not persisted as a second intake state.
    base=progress['slots']
    for row in [*customers,current]:
        prior_object=facts.get('requested_product') or facts.get('reported_product') or {}
        observed,sem=_observations(row,db,prior_object=prior_object.get('value') or '')
        if row['message_id']==current['message_id']:
            current_values=deepcopy(observed)
        if observed.pop('identity_conflict',None):
            progress['conflicts'].append({'slot':'order_identity','reason':'body_and_subject_or_multiple_orders'})
        supplied=order_list(state.get('order_ids'))
        reported=(observed.get('order_ids') or {}).get('value') or []
        if row['message_id']==state.get('message_id') and supplied and reported and set(supplied)!=set(reported):
            receipt_only=bool(observed.get('receipt_observation') and not extract_order_ids(extract._without_media_links(current_customer_text(row.get('body_text') or ''))))
            if receipt_only:
                observed.pop('order_ids',None)
            else:
                progress['conflicts'].append({'slot':'order_identity','reason':'provided_and_source_orders_disagree'})
            observed.pop('receipt_observation',None)
        extracted_checks.extend(observed.pop('checks',[]))
        previous_product=(facts.get('reported_product') or {}).get('value')
        next_product=(observed.get('reported_product') or {}).get('value')
        if (previous_product and next_product and not observed.get('issue')
                and observed['reported_product'].get('basis')=='replacement_request'
                and _product_role(previous_product)!=_product_role(next_product)):
            # A new remedy object remains explicit in requested_product;
            # it does not retroactively change what the customer says failed.
            observed.pop('reported_product')
            next_product=None
        if previous_product and next_product and observed.get('issue') and not extract._same_product_type(previous_product,next_product):
            for key in ('issue','issue_key','media','affected_quantity','requested_quantity','component_quantity_report'):
                facts.pop(key,None)
            extracted_checks=[]
        if observed.get('issue'):
            facts.pop('resolution',None)
            facts.setdefault('issue_key',row['message_id'])
        relation=observed.get('component_quantity_report') or {}
        prior_relation=facts.get('component_quantity_report') or {}
        if ((relation.get('value') or {}).get('status')=='not_asserted'
                and prior_relation.get('verification')=='customer_reported'
                and not (prior_relation.get('value') or {}).get('status')):
            observed['component_quantity_observation']=observed.pop('component_quantity_report')
        facts.update(observed)
        if observed.get('resolution'):
            facts.pop('issue',None)
            facts.pop('affected_quantity',None)
    for name,value in base.items():
        if name=='issue' and not extract.is_current_clause(value.get('quote') or ''):
            continue
        if name=='order_ids' and set(value.get('value') or []) & set(extract.media_link_order_tokens(value.get('quote') or '')):
            continue
        if facts.get('resolution') and name in ('issue','affected_quantity','component_quantity_report'):
            continue
        if name not in ('sku','reported_count','affected_quantity','request_purpose') and name not in facts:
            facts[name]=deepcopy(value)
    if base.get('sku') and base['sku']['value'] not in ('MR16','GU10'):
        facts['reported_sku']=deepcopy(base['sku'])
    if base.get('customer_choice') and sem['rejected_bulb_trial']:
        # Rejecting one proposed bulb trial does not decline the whole remedy.
        facts.pop('customer_choice',None)
    else:
        choice=base.get('customer_choice')
        if choice and choice.get('source_message_id')==current.get('message_id') and not current_values.get('customer_goal') and sem['kind']!='return_question':
            facts['customer_goal']={**choice}
    if not facts.get('customer_goal') and progress['commitments']:
        offer=next((c for c in reversed(progress['commitments']) if c['kind']=='replacement_offer'),None)
        if offer:
            facts['customer_goal']=fact('replace',{'message_id':offer['source_message_id']},offer['quote'],'delivered_support_message')
    # Explicit quantities in the shared relation are the same canonical facts,
    # not a fallback parse performed later by a consumer.
    relation=facts.get('component_quantity_report') or {}
    report=relation.get('value') or {}
    if report and not report.get('status') and report.get('object',{}).get('role')=='light' and not _reports_resolved_quote(report):
        for field,key in (('affected','affected_quantity'),('total','purchased_quantity')):
            if key not in facts or facts[key].get('source_message_id')==relation.get('source_message_id'):
                facts[key]={**relation,'value':report[field]['value'],'unit':report[field]['unit']}
    if base.get('component_quantity_observation'):
        facts['component_quantity_observation']=deepcopy(base['component_quantity_observation'])
    context=state.get('service_order_context') or {}
    catalog=state.get('service_product_context') or {}
    selected=context.get('selected_item') or {}
    expected=(facts.get('order_ids') or {}).get('value') or []
    lookup_ids=order_list(state.get('order_ids'))
    receipt_item=None
    affected=(facts.get('affected_quantity') or {}).get('value') or 0
    purchased=(facts.get('purchased_quantity') or {}).get('value') or affected
    requested=(facts.get('requested_quantity') or {}).get('value') or affected
    if db is not None and facts.get('issue') and 0<affected<=purchased and 0<requested<=affected:
        receipt_item=extract._receipt_item(db,{**current,**state},set(expected)|set(lookup_ids))
    pending_component=bool(extract._SKU_ANSWER.fullmatch(current_customer_text(current.get('body_text') or ''))
                           and any(extract._TRANSFORMER_MODEL_QUESTION in h['quote'] for h in progress['sent_history']))
    identity_disagrees=bool(not pending_component and context.get('status')=='found' and selected.get('sku') and catalog.get('status')=='found'
                            and catalog.get('sku') and catalog['sku']!=selected['sku'])
    if identity_disagrees:
        progress['conflicts'].append({'slot':'verified_product_identity','reason':'order_item_and_catalog_disagree',
                                     'order_item_sku':selected['sku'],'catalog_sku':catalog['sku']})
    if context.get('status')=='found' and selected.get('order_id') and expected and selected['order_id'] not in expected:
        progress['conflicts'].append({'slot':'order_identity','reason':'verified_and_reported_orders_disagree'})
    if (context.get('status')=='found' and all(selected.get(k) for k in ('order_id','item_id','sku'))
            and (expected and selected['order_id'] in expected or not expected and set(lookup_ids)=={selected['order_id']})):
        source={'message_id':state.get('message_id')}
        if not identity_disagrees:
            facts['verified_item']=fact({'item_id':str(selected['item_id']),'sku':selected['sku'],'order_id':selected['order_id']},source,
                                        '', 'verified_order_context',selected_in_message_id=state.get('message_id'))
        receipt_reported=bool((facts.get('order_ids') or {}).get('attachment_id'))
        if expected and (not receipt_reported or receipt_item):
            facts['verified_order']=fact(selected['order_id'],{'message_id':facts['order_ids']['source_message_id']},'','verified_order_context',
                                         **({'source_field':facts['order_ids']['source_field']} if facts['order_ids'].get('source_field') else {}))
            if receipt_item:
                facts['verified_order'].update(verification_basis='purchase_receipt',attachment_id=receipt_item[0])
    if not identity_disagrees and not pending_component and catalog.get('status')=='found' and catalog.get('sku') and catalog['sku'] not in ('MR16','GU10'):
        facts['catalog_product']=fact(catalog['sku'],{'message_id':state.get('message_id')},'','verified_catalog')
    facts['current_semantics']=sem
    facts.setdefault('issue_key',(facts.get('issue') or {}).get('source_message_id') or state.get('message_id'))
    if not facts.get('issue') and customers:
        facts['issue_key']=customers[0]['message_id']
    check_map={}
    for check in progress['checks']:
        typed=deepcopy(check)
        typed['value']={'action':'direct_connection' if check['kind']=='isolated_light_test' else check['kind'],'result':'unknown'}
        check_map[(check['source_message_id'],typed['value']['action'])]=typed
    for check in extracted_checks:
        action=check['value']['action']
        key=(check['source_message_id'],action)
        old=check_map.get(key) or {}
        check_map[key]={**old,**check,'kind':old.get('kind') or ('isolated_light_test' if action=='direct_connection' else action),
                        'status':'reported_completed'}
    facts['checks']=list(check_map.values())
    facts.setdefault('media',None)
    facts['sent_history']=deepcopy(progress['sent_history'])
    facts['commitments']=deepcopy(progress['commitments'])
    facts['order_context']=deepcopy(context)
    facts['catalog_context']=deepcopy(catalog)
    facts['lookup_order_ids']=deepcopy(lookup_ids)
    facts['inbound_email_time']=current.get('email_time')
    facts['pending_request']=None
    pending_requests={}
    for delivered in progress['sent_history']:
        quote=delivered['quote']
        if re.search(r'\b(?:do not|don.t) need to return\b',quote,re.I):
            facts['return_not_required']=fact(True,{'message_id':delivered['source_message_id']},quote,'delivered_support_message')
        if re.search(r'\b(?:provide|send|receiv\w*)\b[^.!?]{0,90}\bvideo',quote,re.I):
            facts['pending_request']={'field':'media','source_message_id':delivered['source_message_id'],'quote':quote}
        for field,question in extract._QUESTIONS.items():
            if ' '.join(question.split()) in ' '.join(quote.split()):
                facts['pending_request']={'field':field,'source_message_id':delivered['source_message_id'],'quote':quote}
        if extract._TRANSFORMER_MODEL_QUESTION in quote:
            facts['pending_request']={'field':'product','source_message_id':delivered['source_message_id'],'quote':quote}
        field=('diagnostic_result' if extract._TEST_INSTRUCTION.search(quote) else 'order' if extract._ORDER_REQUEST.search(quote)
               else 'total_quantity' if extract._TOTAL_REQUEST.search(quote) and extract._SEPARATE_PHOTOS.search(quote) else None)
        if field and not extract._FINAL_ACTION.search(quote):
            facts['pending_request']={'field':field,'source_message_id':delivered['source_message_id'],'quote':quote}
        if facts['pending_request'] and facts['pending_request']['source_message_id']==delivered['source_message_id']:
            pending_requests[delivered['source_message_id']]=deepcopy(facts['pending_request'])
        promised=re.search(r'\breplacement\s+["“]?'+extract._NUMBER+r'\s+(?:lights?|fixtures?)\b',quote,re.I)
        if promised:
            facts['promised_quantity']=fact(_number(promised[1]),{'message_id':delivered['source_message_id']},quote,'delivered_support_message')
    if current.get('in_reply_to') in pending_requests:
        facts['pending_request']=pending_requests[current['in_reply_to']]
    pending=facts['pending_request'] or {}
    current_text=current_customer_text(current.get('body_text') or '')
    if pending.get('field')=='total_quantity' and (answer:=extract._TOTAL_ANSWER.fullmatch(current_text)):
        facts['total_reported_quantity']=fact(_number(answer[1]),current,answer[0],unit='piece')
        facts['collection_mode']='fault_followup'
    if pending.get('field')=='affected_quantity' and re.fullmatch(extract._NUMBER+r'(?:\s+(?:items?|lights?))?[.!]?',current_text,re.I):
        answer=re.search(extract._NUMBER,current_text,re.I)
        facts['affected_quantity']=fact(_number(answer[1]),current,unit='piece')
    if pending.get('field')=='product' and (model:=extract._SKU_ANSWER.fullmatch(current_text)):
        key='component_model' if pending['quote'].find(extract._TRANSFORMER_MODEL_QUESTION)>=0 else 'reported_sku'
        facts[key]=fact(model[1].upper(),current)
    if (pending.get('field')=='diagnostic_result' and extract._TEST_ANSWER.search(current_text)
            and extract._TEST_FAILURE.search(current_text) and not extract._TEST_BLOCKED.search(current_text)):
        facts['checks']=[fact({'action':'requested_diagnostic','result':'still_failing'},current,
                              request_message_id=pending['source_message_id'])]
    from .human_review import needs_manual_review
    facts['intake_blocked']=bool(not progress.get('intake_scope_valid',True) and not current_values.get('issue')
                               or any(needs_manual_review({'body_text':r.get('body_text') or ''}) for r in [*customers,current])
                               or re.search(r'\b(?:how|what|where|why)\b[^.!?]{0,80}\b(?:another|different) (?:product|item)\b',current_text,re.I))
    current_orders=(current_values.get('order_ids') or {}).get('value') or []
    current_has_issue=bool(current_values.get('issue'))
    supplement=bool(extract._order_only(current_text,current_orders) or current_values.get('media')
                    or current_orders and current_values.get('customer_goal') and current_values.get('reported_product')
                    or sem.get('kind') in ('courtesy','return_question','replacement_requested_after_declined_trial')
                    or pending.get('field') in ('symptom','affected_quantity','total_quantity','product')
                    or pending.get('field')=='diagnostic_result' and not extract._TEST_BLOCKED.search(current_text)
                    and extract._TEST_ANSWER.search(current_text)
                    or extract._CORRECTION.search(current_text) or extract._CHANGE_GOAL.search(current_text))
    delivered_parent=any(h['message_id']==current.get('in_reply_to') for h in progress['sent_history'])
    facts['current_new_case']=bool(current_has_issue and extract._NEW_ISSUE.search(current_text))
    facts['intake_eligible']=bool(not facts['intake_blocked'] and (current_has_issue and facts.get('customer_goal')
                                      or (pending or delivered_parent) and supplement or facts.get('collection_mode')))
    conflicts=deepcopy(progress['conflicts'])
    requested=facts.get('requested_quantity') or {}
    promised=facts.get('promised_quantity') or {}
    if requested and promised and requested['value']!=promised['value']:
        conflicts.append({'slot':'fulfillment_quantity','reason':'requested_and_communicated_quantities_differ',
                          'requested':requested,'promised':promised,'requires_confirmation':True})
    facts['conflicts']=deepcopy(conflicts)
    # The old slots dictionary is a deterministic compatibility projection only.
    compat=legacy_slots(facts)
    gaps=[g for g in progress['gaps'] if g!='order_identifier_missing'
          and not (g=='product_catalog_identity_unknown' and facts.get('product_specification') and not facts.get('reported_sku'))]
    if not facts.get('order_ids'):
        gaps.append('order_identifier_missing')
    if not facts.get('verified_item') and not facts.get('reported_sku'):
        gaps.append('product_identity_not_verified')
    return {**progress,'schema_version':2,'facts_schema_version':1,'facts':facts,
            'facts_sha256':digest(facts),'slots':compat,'slots_derived_from':'facts',
            **({'phase':'customer_reported_resolved'} if facts.get('resolution') else {}),
            'checks':deepcopy(facts['checks']),'conflicts':conflicts,'gaps':list(dict.fromkeys(gaps))}


def legacy_slots(facts):
    """A derived compatibility view; callers must never write it as facts."""
    compat={k:deepcopy(v) for k,v in facts.items() if isinstance(v,dict) and 'value' in v}
    if sku:=facts.get('verified_item'):
        compat['sku']={**sku,'value':sku['value']['sku']}
    elif sku:=facts.get('reported_sku'):
        compat['sku']=deepcopy(sku)
    if affected:=facts.get('affected_quantity'):
        compat['reported_count']=deepcopy(affected)
    elif purchased:=facts.get('purchased_quantity'):
        compat['reported_count']=deepcopy(purchased)
    if goal:=facts.get('customer_goal'):
        compat['request_purpose']={**goal,'value':'return_refund' if goal['value'] in ('replace','return','refund') else goal['value']}
    for key in ('component_quantity_report','component_quantity_observation','requested_detail'):
        if key in facts:
            compat[key]=deepcopy(facts[key])
    return compat


def compatibility_valid(record):
    facts=record.get('facts') or {}
    return bool(record.get('slots')==legacy_slots(facts) and record.get('checks')==facts.get('checks')
                and record.get('commitments')==facts.get('commitments')
                and record.get('sent_history')==facts.get('sent_history')
                and record.get('conflicts')==facts.get('conflicts'))


def _reports_resolved_quote(report):
    from .customer_statements import _reports_resolved
    text=report.get('quote') or ''
    return bool(_reports_resolved(text) or _asserted(text) and re.search(
        r'\b(?:both|all|they) (?:are )?(?:now )?working (?:again|now)\b',text,re.I)
        and not re.search(r'\b(?:still|but)\b[^.!?]{0,45}\b(?:not work|not working|broken|failed)\b',text,re.I))
