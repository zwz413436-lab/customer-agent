"""Separate the model's internal summary from the customer-facing body."""
import json


def parse_reply_output(value):
    result={'reply_text':value if isinstance(value,str) else '',
            'internal_analysis':{},'suggested_actions_zh':[]}
    try:
        parsed=json.loads(value)
    except (TypeError,ValueError):
        if isinstance(value,str) and value.lstrip().startswith(('{','[')):
            return {**result,'reply_text':''}
        return result
    if not isinstance(parsed,dict):
        return {**result,'reply_text':''}
    body=parsed.get('reply_text',parsed.get('draft'))
    result['reply_text']=body if isinstance(body,str) else ''
    analysis=parsed.get('internal_analysis')
    if isinstance(analysis,dict):
        for key in ['summary_zh','issue_type_zh','customer_emotion_zh','order_context_zh','product_context_zh','knowledge_basis_zh']:
            if isinstance(analysis.get(key),str):result['internal_analysis'][key]=analysis[key][:1500]
        for key in ['risk_reasons_zh','unverified_facts_zh']:
            if isinstance(analysis.get(key),list):result['internal_analysis'][key]=[v[:500] for v in analysis[key] if isinstance(v,str)][:10]
        if analysis.get('risk_level') in ('normal','high'):result['internal_analysis']['risk_level']=analysis['risk_level']
    actions=parsed.get('suggested_actions_zh')
    if isinstance(actions,list):result['suggested_actions_zh']=[v[:500] for v in actions if isinstance(v,str)][:10]
    return result
