"""Versioned, SKU-bound correction to the indexed builtin-breaker template."""
import hashlib
import json
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
RULE_PATH=ROOT/'agent/knowledge/builtin-breaker-reviewed.json'


def load_rule():
    raw=RULE_PATH.read_bytes();rule=json.loads(raw)
    rule['_version']=hashlib.sha256(raw).hexdigest()
    rule['_measures']='；'.join(s['source_quote'] for s in rule['steps'])
    return rule


def breaker_kind(state,current=None):
    from .service_flow import current_customer_text,current_manual_review_quote
    body=current_customer_text(state.get('body_text') or '')
    if current_manual_review_quote(re.sub(r'\bsmells? (?:of|like) burning\b','burning smell',body,flags=re.I)):return 'danger'
    if re.search(r'water (?:ingress|inside)|severe water|flooded|submerged|严重进水|浸水',body,re.I):return 'danger'
    if re.search(r'\b(?:house|home|mains|distribution panel|consumer unit|RCD|GFCI|main breaker)\b|配电箱|总闸|漏保|漏电保护',body,re.I):return 'mains'
    if re.search(r'\b(?:trip\w*|breaker|protection switch)\b|跳闸|保护开关',body,re.I) and re.search(r'\btransformer\b|built.in|变压器|机身|自带',body,re.I):return 'builtin'
    if current:
        for step in current.get('steps',[]):
            try:source=json.loads(step['completion_json']).get('source_binding') or {}
            except (ValueError,KeyError,TypeError):continue
            if source.get('reviewed_rule_id')==load_rule()['id']:return 'builtin'
    return 'unknown'


def effective_rule(issue,source=None):
    rule=load_rule()
    if not rule.get('enabled') or issue.get('record_id')!=rule['issue_record_id'] or issue.get('sku') not in rule['sku_ids']:return None
    if source is not None and (source.get('reviewed_rule_id')!=rule['id'] or source.get('reviewed_rule_hash')!=rule['_version']):return None
    return rule


def legacy_hold_reviewable(db,issue):
    if not effective_rule(dict(issue)):return False
    from .legacy_review import LEGACY_REVIEW_REASONS
    blocked={'refused','unable','human_takeover','customer_media_requires_review',
        'builtin_single_light_still_trips','builtin_external_wiring_review','builtin_test_result_requires_review'}
    blocked.update(LEGACY_REVIEW_REASONS | {'review_required'})
    for row in db.execute('SELECT payload FROM service_issue_event WHERE issue_id=?',(issue['id'],)):
        try:event=json.loads(row['payload'])
        except (ValueError,TypeError):continue
        if event.get('action')=='takeover' or event.get('reason') in blocked:return False
    for row in db.execute("SELECT body_text FROM emails WHERE conversation_id=? AND direction='收'",(issue['conversation_id'],)):
        if breaker_kind({'body_text':row['body_text']}) in ('mains','danger'):return False
    return True


def template_parent(sku):
    from agent.rag.customer_templates import IndexBackend
    rule=load_rule();row=IndexBackend(ROOT/rule['source_manifest']).parents([rule['source_template_id']]).get(rule['source_template_id'])
    if not row or sku not in row.get('sku_ids',[]):return None
    # A technical correction must not silently borrow another model's reset method.
    if not re.search(r'Enter.{0,35}3 to 5 seconds.{0,45}factory settings',row.get('reply',''),re.I|re.S):return None
    return row


def draft(db,state,issue,ref):
    from .case_steps import create_steps,render_case
    from .troubleshooting import snapshot,mark_manual_review
    rule=effective_rule(issue)
    if not rule:return None
    current=snapshot(db,state['conversation_id']).get('current')
    if breaker_kind(state,current)!='builtin':return None
    try:parent=template_parent(issue['sku'])
    except Exception:parent=None
    if not parent:
        mark_manual_review(db,issue['id'],state['message_id'],'breaker_template_unavailable')
        return {**state,'service_stage':'manual_review','service_review_reason':'breaker_template_unavailable',
            'reply_draft':'','refund_plan':None,'return_plan':None}
    digest=hashlib.sha256((ref['record_id']+'\0'+ref['version']+'\0'+rule['_measures']).encode()).hexdigest()[:24]
    actions=[{'source_quote':s['source_quote'],'scope':'general'} for s in rule['steps']]
    translations=[{'source_quote':s['source_quote'],'text':s['text']} for s in rule['steps']]
    steps=create_steps(db,issue,ref,digest,actions,translations,state['message_id'])
    for step,definition in zip(steps,rule['steps']):
        completion=json.loads(step['completion_json']);completion.update({k:v for k,v in definition.items() if k in ('kind','case_action','all_parts')})
        completion['source_binding'].update(reviewed_rule_id=rule['id'],reviewed_rule_hash=rule['_version'],source_template_id=parent['record_id'],source_template_hash=parent.get('index_payload_sha256'))
        if step['ordinal']==1:
            completion['template_snapshot']={'record_id':parent['record_id'],'version':parent.get('index_payload_sha256'),
                'question':parent.get('question') or parent.get('title') or '[原问题字段缺失]',
                'answer':parent.get('reply',''),'status':'original_pending_with_superseded_attribution'}
        db.execute('UPDATE service_step SET completion_json=? WHERE issue_id=? AND step_id=?',(json.dumps(completion,ensure_ascii=False),issue['id'],step['step_id']))
    first=dict(db.execute('SELECT * FROM service_step WHERE issue_id=? ORDER BY ordinal LIMIT 1',(issue['id'],)).fetchone())
    from .case_steps import _action_quote
    quote=_action_quote(first,state.get('service_classification') or {},state.get('body_text') or '')
    if first['status'] in ('pending','drafted') and quote:
        db.execute("UPDATE service_step SET status='not_needed',draft_source_message_id=NULL WHERE issue_id=? AND step_id=?",(issue['id'],first['step_id']))
        from .troubleshooting import _event
        _event(db,issue['id'],state['message_id'],'prior_reset_customer_reported',{'quote':quote,'verified_completion':False})
        first=dict(db.execute("SELECT * FROM service_step WHERE issue_id=? AND status NOT IN ('completed','not_needed') ORDER BY ordinal LIMIT 1",(issue['id'],)).fetchone())
    db.execute("UPDATE service_issue SET status='manual_review' WHERE id=?",(issue['id'],))
    decision={'stage':'manual_review','reason':'case_step_requires_review','case_source':True,'issue_id':issue['id'],
        'source_digest':digest,'step':first,'breaker_kind':'builtin'}
    return render_case(db,state,decision)


def single_light_result(state,step):
    if json.loads(step['completion_json']).get('case_action')!='single_light':return None
    from .service_flow import current_customer_text
    from .case_steps import assertion_clause
    body=current_customer_text(state.get('body_text') or '')
    if re.search(r'never (?:tested|tried|connected)|(?:could|can|did|have) not (?:connect|test|try)|(?:couldn.t|can.t|didn.t|haven.t) (?:connect|test|try)|not connected|not saying|not reporting|not true|not accurate|deny|没有连接|未连接|没有测试',body,re.I):return None
    if re.search(r'\b(?:photocell|sensor|original wiring|external wiring)\b.{0,30}\b(?:still connected|remains connected|is connected)\b|\b(?:reconnected|connected)\b.{0,40}\b(?:sensor|photocell|original|external)\b',body,re.I):return None
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n',body):
        if not assertion_clause(clause) or re.search(r'\b(?:will|should|would|might|intend|plan)\b|准备|将要',clause,re.I):continue
        if re.search(r'does not trip|doesn.t trip|did not trip|didn.t trip|no tripping|不跳闸|没有跳闸',clause,re.I):return 'no_trip'
        if re.search(r'(?:still|again|keeps?)\s+trip|仍.{0,5}跳闸|还是跳闸',clause,re.I):return 'still_trips'
    return None
