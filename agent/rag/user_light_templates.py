"""Exact user-supplied source replies and mutually exclusive light-fault scenes."""
import hashlib
import json
from pathlib import Path
import re


def remedy_requested(text):
    for clause in re.split(r'[;\n.!。；！]+',text):
        if re.search(r'^\s*(?:if\b|what if\b|suppose\b|如果|假如)|\b(?:if|unless)\s+(?:it|this|the (?:light|problem|issue))\b',clause,re.I):
            continue
        if re.search(r'\b(?:can|could|may)\s+(?:I|we)\s+(?:replace|change|repair|swap)\b.{0,30}'
                     r'\b(?:cable|wire|connector|battery|part)\b|(?:自己|自行).{0,8}(?:更换|替换|维修)',clause,re.I):
            continue
        if re.search(r"\b(?:do not|don.t|not|never)\s+(?:want|need|request|wish)|不想|不要|不需要|无需",clause,re.I):
            continue
        if re.search(r"\b(?:I|we)\s+(?:would like|want|need|request|wish|am requesting|are requesting).{0,70}"
                     r"\b(?:replace\w*|return\w*|refund\w*|exchang\w*)\b"
                     r"|\b(?:can|could|would|may)\b.{0,70}\b(?:replace\w*|return\w*|refund\w*|exchang\w*)\b"
                     r"|\bplease\b.{0,35}\b(?:replace\w*|return\w*|refund\w*|exchang\w*)\b"
                     r"|\b(?:replacement|return|refund|exchange)\b.{0,12}\bplease\b"
                     r"|(?:申请|希望|想|要|请).{0,15}(?:更换|补发|退货|换货|退款|退换货)",clause,re.I):
            return True
    return False


def build_records(source):
    source=Path(source)
    data=json.loads(source.read_text(encoding='utf-8'))
    if [r['record_id'] for r in data]!=['l-021','l-022']:
        raise ValueError('unexpected_user_light_source_ids')
    source_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    rows=[]
    for entry in data:
        original=entry['reply']
        start=original.index('To help us identify')
        end=original.index(' If it still fails')
        excerpt=original[start:end]
        has_remedy=entry['remedy_requested']
        evidence={'file':str(source.resolve()),'sha256':source_hash,'type':'user_provided_template',
            'date':'2026-11-22','record_id':entry['record_id']}
        question=('A low voltage light does not work and the customer requests replacement, return or refund. '
                  '灯不亮并申请更换、退换货。' if has_remedy else
                  'A low voltage light does not work. Customer needs troubleshooting without a return or replacement request. '
                  '灯不亮，需要排查，未申请退换货。')
        rows.append({'record_id':entry['record_id'],'title':entry['title'],'question':question,
            'reply':original,'original_text':original,'technical_excerpt':excerpt,
            'record_family':'user_light_failure_v1','group':'light_templates','sku_ids':[],
            'review_status':'user_approved','enabled':True,'execution_eligible':False,
            'scope_confirmation':{'kind':'general_technical','version':'user_light_failure_v1','source':evidence},
            'scope_status':'user_provided_scene_conditions_required',
            'sources':[{'record_id':entry['record_id'],'source':evidence,'source_quote':original}],
            'source_record_ids':[entry['record_id']],'source_quotes':[original],
            'template_constraints':{'reference_only':False,'any_facts':['lights_off','partial_light_failure'],
                'light_remedy_request':has_remedy,
                'excluded_patterns':[r'\b(?:photocell|photoeye|sensor|remote|transformer)\b(?:(?!\blights?\b)[^.?!;\n]){0,45}'
                                     r'(?:not working|doesn.t work|does not work|do not work|stopped working|failed|broken|no output voltage|no output|zero volts|0\s*V\b)',
                                     r'(?:光感|遥控器|变压器).{0,12}(?:失效|故障|不工作|损坏)'],
                'reason':'User-provided light failure scene; remedy request is not eligibility or fault confirmation.'},
            'required_conditions':['Only for a low-voltage light and a documented compatible transformer output; '
                'switch off power before connecting, do not connect a light to mains, and do not alter fixed wiring.',
                'Use already reported test results rather than repeating completed tests.'],
            'response_policy':{'transaction_execution':False,'full_original_retained':True,
                'technical_context':'exact technical excerpt only',
                'remedy_context':'Full source discusses replacement; it does not establish a refund/return policy or authorize shipment.'},
            'content_review':{'date':'2026-11-22','authorization':'User explicitly supplied and requested ingestion of both complete replies.'}})
    return rows
