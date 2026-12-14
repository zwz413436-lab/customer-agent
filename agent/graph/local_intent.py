"""Local-only intent transport; never forwards failed local requests to a cloud."""
import json
import time
from urllib.parse import urlsplit
from .run_budget import remaining_seconds


def use_local_intent(kind,system_override,settings):
    return getattr(settings,'intent_local_enabled',False) is True and kind=='intent'


def _object(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


def _compact_service_format():
    from .service_flow import FEEDBACK, ISSUE_KINDS

    def text(size):
        return {'type': 'string', 'maxLength': size}

    def choices(*values):
        return {'enum': list(values)}

    def array(items, size):
        return {'type': 'array', 'items': items, 'maxItems': size}

    service = _object({
        'issue_kind': choices(*sorted(ISSUE_KINDS)),
        'request_purpose': choices('purchase', 'product_question', 'troubleshooting', 'warranty', 'return_refund', 'order_shipping', 'unclear'),
        'customer_feedback': choices(*sorted(FEEDBACK)), 'feedback_quote': text(144),
        'knowledge_needs': array(choices('product_specification', 'usage_guide', 'product_troubleshooting',
                                       'warranty_policy', 'return_refund_policy', 'order_shipping', 'other_or_unclear'), 4),
        'missing_slots': array(choices('issue_description', 'product', 'quantity'), 3),
        'record_id': text(100),
        'issue_items': array(_object({'issue': text(90), 'record_id': text(100), 'sku': text(64)}, ('issue',)), 2),
        'damage': _object({'quantity': {'type': 'integer'}, 'unit': choices('piece', 'pack'), 'quote': text(100)},
                          ('quantity', 'unit', 'quote')),
    }, ('issue_kind', 'request_purpose', 'customer_feedback', 'feedback_quote', 'knowledge_needs'))
    selection = _object({'matching_item_ids': array(text(50), 1), 'quote': text(144),
                         'candidate_checks': array(_object({'item_id': text(50), 'match': choices('yes', 'no', 'unclear')},
                                                           ('item_id', 'match')), 8)},
                        ('matching_item_ids', 'quote', 'candidate_checks'))
    return _object({'intent': choices('A', 'B', 'C', 'D', 'F'),
                    'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1},
                    'sub_intent': choices(None, 'refund_money', 'return_item', 'replace', 'resend_part', 'want_more', 'wrong_item'),
                    'service': service, 'order_item_selection': selection, 'problem_summary_zh': text(90)},
                   ('intent', 'confidence', 'service'))


def output_format(system_prompt):
    if system_prompt.startswith('COMPACT_SERVICE_INTENT_V1\n'):
        return _compact_service_format()
    if system_prompt.startswith('COMPACT_FAULT_REPLY_V1\n'):
        return _object({'reply_text': {'type': 'string', 'maxLength': 530}}, ('reply_text',))
    if system_prompt.startswith('COMPACT_FAULT_REVIEW_V1\n'):
        return _object({'supported': {'type': 'boolean'},
                        'unsupported_claims': {'type': 'array', 'items': {'type': 'string', 'maxLength': 110}, 'maxItems': 3}},
                       ('supported', 'unsupported_claims'))
    if system_prompt.startswith(('RAG_QUERY_REWRITE_V1\n','RAG_QUERY_REWRITE_V2\n')):
        return {'type':'object','properties':{'questions':{'type':'array','minItems':1,'maxItems':2,
            'items':{'type':'object','properties':{
                'source_quote':{'type':'string','minLength':1},
                'query_en':{'type':'string','minLength':1,'maxLength':320},
                'query_zh':{'type':'string','minLength':1,'maxLength':320}},
                'required':['source_quote','query_en','query_zh'],'additionalProperties':False}}},
            'required':['questions'],'additionalProperties':False}
    if system_prompt.startswith('RAG_ROUTER_V1\n'):
        from agent.rag.router import POOLS
        from itertools import permutations
        service=[route for route in POOLS if route not in ('smalltalk','clarification')]
        allowed=[list(items) for size in range(1,len(service)+1) for items in permutations(service,size)]
        allowed.extend([['smalltalk'],['clarification']])
        return {'type':'object','properties':{'routes':{'type':'array','enum':allowed},
            'reason':{'type':'string'}},'required':['routes','reason'],'additionalProperties':False}
    if 'Decide the current sender\'s purpose.' in system_prompt or 'purpose=customer|marketing|uncertain' in system_prompt:
        return {'type':'object','properties':{'purpose':{'type':'string','enum':['customer','marketing','uncertain']},
            'intent':{'type':'string','enum':['A','B','C','F']},'quote':{'type':'string'}},
            'required':['purpose','intent','quote'],'additionalProperties':False}
    if 'request_purpose' in system_prompt and 'issue_kind' in system_prompt:
        from .service_flow import ISSUE_KINDS,FEEDBACK
        return {'type':'object','properties':{'intent':{'type':'string','enum':['A','B','C','D','F']},
            'confidence':{'type':'number','minimum':0,'maximum':1},
            'service':{'type':'object','properties':{
                'issue_kind':{'type':'string','enum':sorted(ISSUE_KINDS)},
                'request_purpose':{'type':'string','enum':['purchase','product_question','troubleshooting','warranty','return_refund','order_shipping','unclear']},
                'customer_feedback':{'type':'string','enum':sorted(FEEDBACK)},
                'knowledge_needs':{'type':'array','items':{'type':'string','enum':['product_specification','usage_guide','product_troubleshooting','warranty_policy','return_refund_policy','order_shipping','other_or_unclear']}}},
                'required':['issue_kind','request_purpose','customer_feedback','knowledge_needs'],'additionalProperties':True}},
            'required':['intent','confidence','service'],'additionalProperties':True}
    return 'json'


def invoke_local_intent(system_prompt,user_prompt,max_tokens,settings,*,post=None):
    started=time.perf_counter()
    diagnostic={'provider':'ollama_local','model':settings.intent_local_model,'thinking':False,
        'num_ctx':settings.intent_local_num_ctx,'keep_alive':settings.intent_local_keep_alive,
        'cloud_fallback':False}
    def result(**values):
        return {'tokens':0,'latency_ms':round((time.perf_counter()-started)*1000),
            'diagnostics':diagnostic,**values}
    base=settings.intent_local_base_url.rstrip('/')
    url=urlsplit(base)
    if (url.scheme!='http' or url.hostname not in ('127.0.0.1','localhost','::1')
            or url.username or url.password or url.path not in ('','/') or url.query or url.fragment):
        return result(ok=False,error='local_intent_requires_loopback')
    try:
        if post is None:
            import httpx
            post=httpx.post
        request_timeout=remaining_seconds(settings.intent_local_timeout_seconds)
        from agent.rag.request_runtime import lease_local_model,count
        keep_alive=lease_local_model(base,settings.intent_local_model,post,settings.intent_local_keep_alive)
        diagnostic.update(keep_alive=keep_alive,configured_keep_alive=settings.intent_local_keep_alive)
        response=post(base+'/api/chat',json={'model':settings.intent_local_model,
            'messages':[{'role':'system','content':system_prompt},{'role':'user','content':user_prompt}],
            'stream':False,'think':False,'format':output_format(system_prompt),'keep_alive':keep_alive,
            'options':{'temperature':0,'num_ctx':settings.intent_local_num_ctx,'num_predict':max_tokens}},
            timeout=request_timeout,trust_env=False)
        response.raise_for_status()
        body=response.json()
        diagnostic.update(prompt_tokens=body.get('prompt_eval_count',0),output_tokens=body.get('eval_count',0),
            load_duration_ms=body.get('load_duration',0)/1_000_000, done_reason=body.get('done_reason'),
            output_cap=max_tokens)
        count('local_model_generations');count('local_model_load_ms',diagnostic['load_duration_ms'])
        if body.get('done_reason')=='length':return result(ok=False,error='local_intent_output_truncated')
        content=(body.get('message') or {}).get('content') or ''
        try:data=json.loads(content)
        except (TypeError,ValueError):return result(ok=False,error='json_parse')
        if not isinstance(data,dict):return result(ok=False,error='invalid_local_intent_contract')
        return result(ok=True,data=data,raw=content,
            tokens=(body.get('prompt_eval_count') or 0)+(body.get('eval_count') or 0))
    except Exception as exc:
        return result(ok=False,error='local_intent_error:'+type(exc).__name__)
