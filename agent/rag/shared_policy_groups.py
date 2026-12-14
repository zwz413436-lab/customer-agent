"""Version-bound shared-policy experiment; never executes customer remedies."""
import hashlib
import json
from pathlib import Path


def load_catalog():
    return json.loads(Path(__file__).with_name('shared_policy_catalog.json').read_text(encoding='utf-8'))


def plan_shared_policy(group,facts):
    base={'diagnostics_complete':True,'repeat_diagnostics':False,'evaluation_only':True,
          'execution_eligible':False}
    def wait(fields):
        return {**base,'status':'awaiting_facts','action':'collect_missing_facts','missing_facts':fields}
    def review(reason):
        return {**base,'status':'policy_review_required','action':'policy_review','reason':reason}
    if facts.get('diagnostic_result') not in ('product_issue_confirmed','product_fault_confirmed'):
        return review('issue_not_confirmed')
    if facts.get('warranty_status') is None:
        return wait(['warranty_status'])
    if facts['warranty_status']!='in_warranty':
        return review('out_of_warranty_branch_requires_source_policy_review')
    if group['policy_kind']=='usable_complaint':
        if facts.get('product_usable') is True:
            return {**base,'status':'ready','action':'partial_refund_offer','amount_requires_confirmation':True}
        if facts.get('product_usable') is None:
            return wait(['product_usable'])
        return review('unusable_product_requires_resolution_selection')
    required=['purchased_quantity','affected_quantity']
    missing=[key for key in required if facts.get(key) is None]
    if missing: return wait(missing)
    purchased,affected=(facts[key] for key in required)
    if (type(purchased) is not int or type(affected) is not int or purchased<=0
            or affected<=0 or affected>purchased):
        return review('invalid_quantity')
    needs_evidence=(affected*2>purchased if group['policy_kind']=='fault_ratio' else affected>2)
    if needs_evidence and facts.get('photo_video_received') is not True:
        return {**base,'status':'awaiting_evidence','action':'collect_evidence',
                'missing_evidence':['photo_or_video']}
    component=facts.get('replacement_component')
    if not isinstance(component,str) or not component.strip():
        return wait(['replacement_component'])
    return {**base,'status':'ready','action':'replacement','replacement_component':component,
            'replacement_quantity':affected}


def reviewed_groups(result,candidates):
    facts=result.get('input_facts') or {}
    if (result.get('status')!='found'
            or facts.get('diagnostic_result') not in ('product_issue_confirmed','product_fault_confirmed')
            or facts.get('warranty_status')!='in_warranty'):
        return []
    by_id={r['record_id']:r for r in candidates}
    groups=[]
    for group in load_catalog():
        sku=result.get('sku')
        if sku not in group['sku_ids'] or facts.get('issue_type')!=group['issue_type']:
            continue
        members=[by_id.get(rid) for rid in group['member_versions']]
        if any(r is None or r.get('version')!=group['member_versions'][r['record_id']]
               or r.get('issue_type')!=group['issue_type'] or sku not in r.get('sku_ids',[])
               or r.get('review_status')!='approved'
               or hashlib.sha256(r.get('reply','').encode()).hexdigest()!=group['measures_sha256'] for r in members):
            continue
        plan=plan_shared_policy(group,facts)
        groups.append({'group_id':group['group_id'],'fault_family':group['issue_type'],
            'policy_record_ids':list(group['member_versions']),'action':plan['action'],'resolution':plan,
            'member_evidence':[{'record_id':r['record_id'],'version':r['version'],'measures':r['reply'],
                                'sources':r.get('sources',[])} for r in members]})
    return groups
