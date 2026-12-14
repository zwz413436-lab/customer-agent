"""Independent relevance, identity/specification, content and safety decisions."""
import re
from .content_processing import separate_content


def power_values(text):
    values=set()
    for match in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:/\s*(\d+(?:\.\d+)?))?\s*(?:W(?![A-Za-z])|瓦)',text or '',re.I):
        values.update(float(value) for value in match.groups() if value)
    return sorted(values)


def source_constraints(row):
    metadata=row.get('metadata') or {}
    constraints=dict(row.get('product_constraints') or metadata.get('product_constraints') or {})
    title=' '.join(str(row.get(k) or metadata.get(k) or '') for k in ('title','question','section_title'))
    intro=(row.get('reply') or row.get('text') or '').split('\n',1)[0]
    dedicated=title+'\n'+(intro if re.search(r'\bonly\b|\bfor\b|讲述|适用|仅限|专用',intro,re.I) else '')
    powers=power_values(dedicated)
    if powers:
        previous=constraints.get('power_w') or powers
        confirmation=row.get('power_scope_confirmation') or metadata.get('power_scope_confirmation') or {}
        reviewed_family=(row.get('record_family')=='mail_templates_v2'
            and confirmation.get('status')=='user_confirmed'
            and confirmation.get('record_id')==row.get('record_id')
            and bool(row.get('source_body_sha256'))
            and confirmation.get('source_body_sha256')==row.get('source_body_sha256')
            and confirmation.get('original_power_w')==powers
            and set(powers).issubset({60,100}) and 60 in powers
            and set(previous)==set(confirmation.get('applicable_power_w') or [])=={60,100})
        intersection=list(previous) if reviewed_family else [p for p in previous if p in powers]
        if not intersection:constraints['source_conflict']={'structured_power_w':previous,'source_power_w':powers}
        else:constraints['power_w']=intersection
    models=re.findall(r'\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b',dedicated)
    if models and (re.search(r'\bonly\b|\bfor\b|仅限|专用|适用',dedicated,re.I) or any(m in title for m in models)):
        constraints.setdefault('models',sorted(set(models)))
    return constraints


def specification_check(row,identity):
    constraints=source_constraints(row)
    if identity.get('conflicts') and constraints:
        return {'status':'SPECIFICATIONS_UNCONFIRMED','reason':'product_identity_conflict','constraints':constraints}
    if constraints.get('source_conflict'):
        return {'status':'SOURCE_CONFLICT','reason':'conflicting_source_specification_evidence','constraints':constraints}
    specs=identity.get('specs') or {}
    power=specs.get('power_w')
    if power is None:
        powers=power_values(identity.get('sku') or '')
        power=powers[0] if len(powers)==1 else None
    models=constraints.get('models') or []
    identifiers={str(identity.get(k) or '').upper() for k in ('sku','model','component_sku')}
    if models and not set(m.upper() for m in models)&identifiers:
        return {'status':'PRODUCT_MISMATCH' if any(identifiers-{''}) else 'SPECIFICATIONS_UNCONFIRMED',
            'reason':'explicit_source_model_requirement','constraints':constraints}
    allowed=constraints.get('power_w') or []
    if allowed and power is not None and float(power) not in [float(x) for x in allowed]:
        return {'status':'POWER_MISMATCH','reason':'explicit_source_power_conflict','constraints':constraints,'actual_power_w':power}
    if allowed and power is None:
        return {'status':'SPECIFICATIONS_UNCONFIRMED','reason':'source_power_requires_confirmation','constraints':constraints}
    for field in ('voltage_v','voltage_type'):
        if constraints.get(field) is not None:
            if specs.get(field) is None:
                return {'status':'SPECIFICATIONS_UNCONFIRMED','reason':f'source_{field}_requires_confirmation','constraints':constraints}
            allowed_values=constraints[field] if isinstance(constraints[field],list) else [constraints[field]]
            if specs[field] not in allowed_values:
                return {'status':'PRODUCT_MISMATCH','reason':f'explicit_source_{field}_conflict','constraints':constraints}
    if constraints.get('zones'):
        if specs.get('zones') is None:
            return {'status':'SPECIFICATIONS_UNCONFIRMED','reason':'source_zone_count_requires_confirmation','constraints':constraints}
        if specs['zones']!=constraints['zones']:
            return {'status':'PRODUCT_MISMATCH','reason':'explicit_source_zone_count_conflict','constraints':constraints}
    return {'status':'MATCHED','reason':'no_explicit_specification_conflict','constraints':constraints}


def evaluate_candidate(row,identity,query,score=None,threshold=.5,*,first_turn=True):
    from agent.graph.template_turn import first_turn_fragment
    text=row.get('reply',row.get('text','')) or ''
    separated=separate_content(text)
    specification=specification_check(row,identity)
    result={'status':'RETRIEVED','score':score,'threshold':threshold,
        'semantic_relevance':{'status':'MATCHED' if score is None or score>=threshold else 'LOW_RELEVANCE'},
        'product_compatibility':{'status':'MATCHED'},'specification_compatibility':specification,
        'technical_completeness':{'status':'NOT_CHECKED'},'technical_safety':{'status':'NOT_CHECKED'},
        'transactions':separated['transaction_statements'],'policy_statements':separated['policy_statements'],
        'technical_text':None,'reason':None}
    if score is not None and score<threshold:
        return {**result,'status':'LOW_RELEVANCE','reason':'below_source_threshold'}
    if specification['status']!='MATCHED':
        return {**result,'status':specification['status'],'reason':specification['reason']}
    fragment=first_turn_fragment(text,query) if first_turn else separated['technical_text']
    if not first_turn and fragment and not separated['transaction_statements'] and not separated['policy_statements']:
        fragment=text
    if not fragment:
        result['technical_completeness']={'status':'REJECTED','reason':'no_current_technical_step_or_already_completed'}
        return {**result,'status':'NO_USABLE_KNOWLEDGE','reason':'no_current_technical_step_or_already_completed'}
    if row.get('evaluation_source')=='manuals':
        prose=re.sub(r'<!-- Start of picture text -->.*?<!-- End of picture text -->','',fragment,flags=re.S)
        prose=re.sub(r'\*?\*?Models?:[^\n]*','',prose,flags=re.I)
        if (len(re.findall(r'[A-Za-z\u3400-\u9fff]',prose))<8
                and not re.search(r'\b(?:set|check|press|hold|turn|connect|inspect)\b|设置|检查|按住',prose,re.I)):
            result['technical_completeness']={'status':'REJECTED','reason':'cover_or_ocr_labels_without_technical_context'}
            return {**result,'status':'NO_USABLE_KNOWLEDGE','reason':'cover_or_ocr_labels_without_technical_context'}
    result['technical_completeness']={'status':'MATCHED','source_anchored':True}
    if re.search(r'\b(?:bypass|disable|bridge)\b.{0,30}\b(?:breaker|protection|fuse)\b'
            r'|\btouch\b.{0,20}\blive\s+wires?\b|带电.{0,8}(?:拆|接线)|短接.{0,10}(?:保护|断路)',fragment,re.I):
        result['technical_safety']={'status':'REQUIRES_REVIEW','reason':'explicit_unsafe_electrical_action'}
        return {**result,'status':'SAFETY_REVIEW_REQUIRED','reason':'explicit_unsafe_electrical_action'}
    result['technical_safety']={'status':'NO_EXPLICIT_UNSAFE_ACTION_DETECTED'}
    return {**result,'status':'PARTIALLY_ACCEPTED' if separated['transaction_statements'] or separated['policy_statements'] else 'ACCEPTED',
        'technical_text':fragment,'reason':'source_technical_content_retained'}
