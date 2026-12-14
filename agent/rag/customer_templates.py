"""Read-only approved-template recall, followed by original scene/product checks."""
import hashlib
import json
import re
from pathlib import Path


def _kind(row):
    return (row.get('scope_confirmation') or {}).get('kind','general_qa' if row.get('group')=='general_qa' else '')


def _fingerprint(payload):
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


class IndexBackend:
    def __init__(self,path):
        self.manifest=json.loads(Path(path).read_text(encoding='utf-8'))
        self.namespace=self.manifest['namespace']
        if (not re.fullmatch(r'customer_template_scope_\d{8}_\d{2}',self.namespace)
                or self.manifest.get('pg_schema')!=self.namespace
                or self.manifest.get('execution_eligible') is not False):
            raise ValueError('invalid_template_manifest')
        self.enabled = self.manifest.get('retrieval_enabled', True) is True
        self.client = None
        if not self.enabled:
            return
        from .pg_store import get_conn
        from agent.app.config import get_settings
        from pymilvus import MilvusClient
        settings=get_settings()
        self.get_conn=get_conn
        self.client=MilvusClient(uri=f'tcp://{settings.milvus_host}:{settings.milvus_port}')
        if self.client.describe_alias(self.manifest['milvus_alias'])['collection_name']!=self.namespace:
            raise ValueError('template_alias_version_changed')

    def approved_ids(self):
        if not self.enabled:return []
        with self.get_conn() as conn:
            cur=conn.cursor();cur.execute('SET default_transaction_read_only=on')
            cur.execute(f'''SELECT record_id FROM "{self.namespace}".records
                WHERE payload->>'review_status' IN ('approved','user_approved')
                  AND payload->>'enabled'='true' AND execution_eligible=false
                  AND scope_kind IN ('explicit_sku','keyword_candidate','general_technical','general_qa')
                ORDER BY record_id''')
            return [row[0] for row in cur.fetchall()]

    def clarification_ids(self):
        if not self.enabled:return []
        with self.get_conn() as conn:
            cur=conn.cursor();cur.execute('SET default_transaction_read_only=on')
            cur.execute(f'''SELECT record_id FROM "{self.namespace}".records
                WHERE scope_kind='general_qa'
                AND payload->'response_policy'->>'trigger'='fault_symptom_unclear'
                AND execution_eligible=false''')
            return [r[0] for r in cur.fetchall()]

    def policy_ids_for_sku(self, sku):
        """Restrict policy vector candidates to an approved, exact SKU scope."""
        if not self.enabled:return []
        with self.get_conn() as conn:
            cur=conn.cursor()
            cur.execute('SET default_transaction_read_only=on')
            cur.execute(f'''SELECT record_id FROM "{self.namespace}".records
                WHERE %s=ANY(sku_ids) AND scope_kind='product_issue_reference'
                  AND payload->>'review_status'='approved' AND execution_eligible=false
                ORDER BY record_id''',(sku,))
            return [r[0] for r in cur.fetchall()]

    def search(self,query,expression):
        if not self.enabled:return []
        from .embeddings import get_embedder
        hits=self.client.search(collection_name=self.namespace,data=get_embedder().embed(query,batch_size=1),
            limit=20,filter=expression,search_params={'metric_type':'IP','params':{}},output_fields=['record_id'])[0]
        return [{'record_id':r['entity']['record_id'],'score':float(r['distance'])} for r in hits]

    def parents(self,ids):
        if not self.enabled:return {}
        if not ids:return {}
        with self.get_conn() as conn:
            cur=conn.cursor();cur.execute('SET default_transaction_read_only=on')
            cur.execute(f'SELECT record_id,payload,payload_sha256,scope_kind,sku_ids,keywords,execution_eligible FROM "{self.namespace}".records WHERE record_id=ANY(%s)',(ids,))
            rows=cur.fetchall()
        result={}
        for rid,payload,digest,kind,skus,keywords,eligible in rows:
            if (eligible is not False or payload.get('execution_eligible') is not False
                    or _fingerprint(payload)!=digest or payload.get('record_id')!=rid
                    or _kind(payload)!=kind or payload.get('sku_ids',[])!=skus):
                raise ValueError('template_parent_integrity_failed')
            from .template_resolutions import apply_resolution
            # Validate immutable index text first, then apply the separately
            # versioned user-approved evidence correction without rewriting it.
            result[rid]={**apply_resolution(payload),'index_payload_sha256':digest,'index_keywords':keywords}
        return result

    def keyword_search(self,query,ids,limit=12):
        """Bounded PG full-text side channel over the same approved template pool."""
        if not self.enabled or not ids:return []
        tokens=list(dict.fromkeys(re.findall(r'[A-Za-z][A-Za-z0-9-]{1,40}',query[:2000])))[:40]
        if not tokens:return []
        with self.get_conn() as conn:
            cur=conn.cursor();cur.execute('SET default_transaction_read_only=on')
            cur.execute("SELECT plainto_tsquery('english',%s)::text",(' '.join(tokens),))
            value=cur.fetchone()[0]
            if not value:return []
            value=value.replace(' & ',' | ')
            cur.execute(f'''SELECT record_id,ts_rank_cd(document,to_tsquery('english',%s)) AS score
                FROM (SELECT record_id,to_tsvector('english',COALESCE(
                    payload->'retrieval_profile'->>'search_text',
                    concat_ws(' ',payload->>'title',payload->>'question',payload->>'technical_excerpt'))) AS document
                    FROM "{self.namespace}".records WHERE record_id=ANY(%s)) candidates
                WHERE document @@ to_tsquery('english',%s)
                ORDER BY score DESC,record_id LIMIT %s''',(value,ids,value,min(12,max(1,int(limit)))))
            return [{'record_id':r[0],'score':float(r[1])} for r in cur.fetchall()]

    def rerank(self,query,rows):
        if not self.enabled:return []
        from .reranker import get_reranker
        ranker=get_reranker()
        # Lighting excerpts can be only a photo request; rank against the
        # retained source context without exposing its policy promises as steps.
        from .template_retrieval_profile import build_profile
        texts=[build_profile(r)['search_text'] if r.get('record_family')=='mail_templates_v2' else r['title']+'\n'+r['question']+'\n'+(
            r.get('technical_excerpt') or r['reply'] if r.get('record_family')=='mail_templates_v2' else
            r.get('source_reply',r['reply']) if r.get('record_family') in ('light_templates_v1','user_light_failure_v1','frequent_templates_v1') else r['reply']) for r in rows]
        # Reranking truncation affects ranking only; retained source evidence stays complete.
        return ranker.rerank(query,texts,batch_size=4)


def single_zone_template_candidates(text, sku, manifest_path='', backend=None):
    """Look up the two scene-specific records without inventing a confirmed SKU."""
    from .template_applicability import assess_applicability, observed_facts

    facts = observed_facts(text)
    scene = facts.get('dual_one_zone_dark')
    if not scene:
        return {}
    result = {'status': 'index_disabled', 'selected': None, 'candidates': [],
              'execution_eligible': False, 'query': f'Dual-zone transformer, zone {scene["affected_zone"]} not lighting'}
    if backend is None and not manifest_path:
        return result
    try:
        backend = backend or IndexBackend(manifest_path)
        records = backend.parents(['s-058', 's-059'])
    except Exception as exc:
        return {**result, 'status': 'failed', 'error_type': type(exc).__name__}
    for rid in ('s-058', 's-059'):
        row = records.get(rid)
        if row is None or _kind(row) != 'explicit_sku' or (sku and sku not in row.get('sku_ids', [])):
            continue
        result['candidates'].append({
            'record_id': rid, 'sku_ids': row.get('sku_ids', []),
            'review_status': row.get('review_status'), 'execution_eligible': False,
            'applicability': assess_applicability(row, facts),
            'sku_confirmed': bool(sku),
        })
    result['status'] = 'reference_only' if result['candidates'] else 'not_found'
    return result


def _fixture_swap_template(source, sku, text):
    if (source.get('record_id') != 's-011' or sku != 'CLWS-12C-02C'
            or not re.search(r'(?:\b(?:some|one|two|\d+) of (?:my |the )?(?:\w+ )?lights?\b|部分灯|其中.{0,8}盏)', text, re.I)
            or not re.search(r'not work|stopped working|not turn on|不亮|不工作', text, re.I)
            or not re.search(r'(?:checked|inspected).{0,25}\bwiring\b|检查.{0,12}接线', text, re.I)):
        return None
    from agent.graph.service_flow import current_manual_review_quote
    if current_manual_review_quote(text):
        return None
    quote = '您也可以尝试改变这个灯的位置，看看是否还会出现你提到的问题。'
    if quote not in source['reply']:
        return None
    return {**source, 'record_id': 's-011-fixture-swap', 'source_record_id': 's-011',
            'title': 'Some lights stopped working after the wiring was checked',
            'question': 'Two of ten landscape lights stopped working. The customer has already checked the wiring.',
            'reply': ('If the fixtures can be safely moved without rewiring, switch off power and swap one affected light '
                      'with an identical working light. After restoring power, tell us whether the same '
                      'light stays off or the problem stays at the original location.'),
            'source_quote': quote, 'sku_ids': [sku], 'scope_confirmation': {'kind': 'explicit_sku'},
            'scope_status': 'user_confirmed_sku'}


def search_templates(request,manifest_path='',backend=None):
    owned=backend is None
    backend=backend or IndexBackend(manifest_path)
    try:
        if getattr(backend, 'enabled', True) is False:
            return {'status':'disabled','selected':None,'candidates':[],
                    'index_namespace':backend.namespace,'execution_eligible':False,
                    'selection_reason':'template_index_paused'}
        return _search_templates(request,backend)
    finally:
        if owned and backend.client is not None:
            backend.client.close()


def _scene_view(row, original, facts, product=None):
    if row.get('record_id')=='m2-000116' and row.get('clarification_excerpt'):
        product=product or {}
        known_low_voltage=bool(product.get('sku') and (
            product.get('product_family')=='low_voltage_light' or
            re.search(r'low.voltage|低压',str(product.get('product_name') or ''),re.I))
            and product.get('component_type')!='transformer')
        if not known_low_voltage:
            return {**row,'reply':row['clarification_excerpt'],
                'source_technical_excerpt':row.get('technical_excerpt'),
                'scene_view':'fixture_identity_clarification'}
    """A mixed record may expose an exact source excerpt for the reported scene."""
    quote='您也可以尝试改变这个灯的位置，看看是否还会出现你提到的问题。'
    if row.get('record_id')=='s-011' and 'partial_light_failure' in facts and quote in row.get('reply',''):
        return {**row,'source_reply':row['reply'],'source_question':row.get('question',''),
                'title':'部分灯具不工作：改变灯具位置排查',
                'question':'One of the lights does not work. 部分灯具不亮。',
                'reply':quote,'source_quote':quote,'scene_view':'partial_light_failure',
                'required_conditions':['Only if the fixture can be safely repositioned; do not assume rewiring is possible.']}
    quote='注意请盖上photocell感器或者断开，并给变压器上至少连接一灯。'
    if row.get('record_id')=='s-022' and 'reported_photocell_issue' in facts and quote in row.get('reply',''):
        return {**row,'source_reply':row['reply'],'source_question':row.get('question',''),
                'title':'光感功能异常：隔离光感检查变压器',
                'question':'Photocell PHOTOEYE feature stopped working. 光感功能不工作。',
                'reply':quote,'source_quote':quote,'scene_view':'reported_photocell_issue',
                'required_conditions':['Use only the product\'s documented removable sensor connection; do not alter wiring.',
                                       'If this check was already completed, use its reported result rather than repeat it.']}
    if row.get('record_family') in ('light_templates_v1','user_light_failure_v1','frequent_templates_v1') and row.get('technical_excerpt'):
        excerpt=row['technical_excerpt']
        if excerpt not in row.get('original_text',''):
            raise ValueError('light_template_excerpt_integrity_failed')
        return {**row,'source_reply':row['reply'],'reply':excerpt,'source_quote':excerpt,
                'scene_view':row['record_family']}
    return row


def _has_order_identifier(text):
    return bool(re.search(r'\b\d{3}-\d{7}-\d{7}\b|\bSV\d{4,}\b|'
        r'(?:order\s*(?:number|no\.?|id)?\s*[:#-]?\s*)(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{4,}',text,re.I))


def template_constraints_check(row,original,facts):
    constraints=row.get('template_constraints')
    if not constraints:return None
    if constraints.get('reference_only'):
        return {'status':'reference_only','reason':constraints.get('reason','source_reference_only')}
    from agent.graph.service_flow import current_customer_text
    text=current_customer_text(original or '')
    text=re.sub(r'"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’','',text)
    if constraints.get('missing_order_required'):
        provided=_has_order_identifier(text)
        unavailable=bool(re.search(r"(?:can.t|cannot|don.t|do not).{0,25}(?:find|have).{0,25}order|找不到.{0,10}订单",text,re.I))
        if provided or unavailable:
            return {'status':'scene_mismatch','reason':'order_already_provided_or_unavailable'}
    if constraints.get('provided_order_required') and not _has_order_identifier(text):
        return {'status':'missing_context','reason':'source_requires_provided_order_identifier'}
    for context in constraints.get('required_reported_context') or []:
        if not _reported_source_context(text,context):
            return {'status':'missing_context','reason':constraints.get('reason'),'required_reported_context':context}
    required=constraints.get('required_patterns') or []
    if any(not re.search(pattern,text,re.I|re.S) for pattern in required):
        return {'status':'missing_context','reason':constraints.get('reason'),'required_source_context':required}
    if any(re.search(pattern,text,re.I|re.S) for pattern in constraints.get('excluded_patterns') or []):
        return {'status':'scene_mismatch','reason':constraints.get('reason')}
    any_facts=constraints.get('any_facts') or []
    if any_facts and not set(any_facts).intersection(facts):
        return {'status':'missing_context','reason':constraints.get('reason'),'required_any_fact':any_facts}
    all_facts=constraints.get('all_facts') or []
    if not set(all_facts).issubset(facts):
        return {'status':'missing_context','reason':'required_symptoms_missing',
                'missing_facts':[name for name in all_facts if name not in facts]}
    if 'light_remedy_request' in constraints:
        from .user_light_templates import remedy_requested
        if remedy_requested(text)!=constraints['light_remedy_request']:
            return {'status':'scene_mismatch','reason':'current_light_remedy_request_does_not_match_template'}
    return {'status':'eligible','required_facts':[],'missing_facts':[],
            'specificity':len(required)+bool(any_facts)+len(all_facts)+len(constraints.get('required_reported_context') or [])
                          +2*('light_remedy_request' in constraints),
            'facts_basis':'original_customer_report'}


def _reported_source_context(text,context):
    if context=='amazon_purchase':
        if re.search(r'\b(?:not|never|didn.t|don.t)\b[^.!?\n]{0,45}\bAmazon\b',text,re.I):return False
        return bool(re.search(r'\b(?:bought|purchased|ordered|received|delivery|order)\b[^.!?\n]{0,70}\bAmazon\b|\bAmazon\s+(?:order|purchase|delivery)\b',text,re.I))
    if context=='order_identifier_issue':
        return any(re.search(r'order\s+(?:number|id)|订单号',c,re.I) and
            re.search(r'not found|cannot find|can.t find|incorrect|wrong|查不到|错误|找不到',c,re.I)
            for c in re.split(r'(?<=[.!?。！？])\s*|\n+',text))
    if context=='broken_pin_reported':
        for c in re.split(r'(?<=[.!?。！？])\s*|\n+',text):
            if re.search(r'\bif\b|\bnot\s+(?:broken|damaged)|\b(?:did|does)\s+not\s+break|'
                    r'\b(?:isn.t|wasn.t|aren.t|weren.t|hasn.t|haven.t|never)\b.{0,15}(?:broken|broke|damaged|snap|break)|'
                    r'\bintact\b|没有.{0,8}(?:断|坏)',c,re.I):continue
            if re.search(r'\b(?:pin|stake)s?\b|插针|地插',c,re.I) and re.search(r'\b(?:broke|broken|snapped|damaged)\b|断了|断裂|损坏',c,re.I):return True
        return False
    if context=='purchase_support':
        return (_reported_source_context(text,'reported_fault') or
            bool(re.search(r'\b(?:my|our|I|we)\b.{0,120}\b(?:warranty|refund|return)\b|我的.{0,20}(?:保修|退款|退货)',text,re.I|re.S)))
    if context in ('reported_fault','transformer_fault'):
        if context=='transformer_fault' and not re.search(
                r'transformer|变压器|\bLVT-(?:MT|MH)[A-Z0-9-]*\b',text,re.I):return False
        from .template_applicability import observed_facts
        facts=observed_facts(text)
        if set(facts)&{'lights_off','partial_light_failure','off_red_flash','no_output_voltage',
                'breaker_trip','dusk_failure','lights_stay_on','reported_photocell_issue','display_flashing',
                'display_blank','lights_flickering','no_power_to_lights'}:
            return True
        for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',text):
            if re.search(r'\bno\s+(?:problem|issue|fault)|\bnot\s+(?:broken|faulty)|'
                         r'\b(?:has|have)\s+not\s+failed|没有.{0,5}(?:问题|故障)|工作正常|'
                         r'^(?:\s*if\b|\s*如果)|manual (?:says|states)',clause,re.I):continue
            if re.search(r'\b(?:problem|issue|fault|faulty|failed|failure|broken|malfunction)\b|'
                         r'stopped working|\bnot\s+working\b|\bno\s+longer\s+works?\b|'
                         r'(?:does|do|will|can)(?:\s+not|n.t)\s+(?:work|turn on|power up)|'
                         r'故障|不工作|无法开机',clause,re.I):return True
        return False
    if context=='black_remote_range_issue':
        from .frequent_template_ingest import black_remote_range_reported
        return black_remote_range_reported(text)
    if context=='two_remote_controls':
        if re.search(r'\b(?:not|never|don.t|haven.t|no)\b.{0,30}(?:two|both|2|remote)'
                     r'|\bonly\s+(?:one|1)\s+remote|没有.{0,10}(?:两个|遥控器)|只有.{0,5}一[个只]遥控器',text,re.I):
            return False
        for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',text):
            if '?' in clause or '？' in clause or re.search(r'\bif\b|manual (?:says|states)|instructions? (?:say|state)|如果|说明书.{0,8}(?:说|要求)',clause,re.I):continue
            if re.search(r'\b(?:I|we)\s+(?:have|received|own|tried|tested|used).{0,25}(?:two|both|2)\s+(?:remote|controllers?)'
                         r'|\b(?:my|our)\s+(?:two|both|2)\s+remotes?'
                         r'|\b(?:I|we)\s+(?:have|received|own|tried|tested|used).{0,15}'
                         r'(?:white\s+(?:and|&)\s+black|black\s+(?:and|&)\s+white)\s+remotes?'
                         r'|(?:我|我们).{0,6}(?:有|收到|试过|使用).{0,8}(?:两个|两只|黑白).{0,4}遥控器',clause,re.I):
                return True
        return False
    if context=='type_a_b_labels':
        return (not re.search(r'\b(?:no|not|don.t)\b.{0,35}(?:type|label)|没有.{0,12}(?:标签|类型)',text,re.I)
                and bool(re.search(r'\b(?:I|we|my|our)\b.{0,60}type\s*A.{0,60}type\s*B|(?:我|我们).{0,25}A类.{0,25}B类',text,re.I)))
    return False


def _product_check(row, original, facts, product):
    text=' '.join(str(row.get(k) or '') for k in ('title','question','reply'))
    models={m for m in re.findall(r'\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b',text) if re.search(r'\d',m)}
    sku=product.get('sku') or ''
    if models and (re.search(r'\bonly\b|\bfor\b|仅限|专用|适用',text,re.I)
                   or any(model in (row.get('title') or '') for model in models)):
        if sku and sku not in models:
            return {'status':'product_mismatch','reason':'explicit_model_requirement_in_source','required_models':sorted(models)}
        if not sku:
            return {'status':'missing_context','reason':'source_requires_product_identity','required_models':sorted(models)}
    intro=(row.get('reply') or '').split('\n',1)[0]
    if (re.search(r'transformer|变压器',intro,re.I)
            and re.search(r'\b(?:functions?|only|for|rated)\b|讲述|适用|针对|仅限|专用',intro,re.I)):
        powers={int(power) for power in re.findall(r'(\d+)\s*(?:W\b|瓦)',intro,re.I)}
        if powers:
            match=re.search(r'(\d+)W\b',sku,re.I)
            if match and int(match[1]) not in powers:
                return {'status':'product_mismatch','reason':'explicit_power_variant_in_source','required_power_w':sorted(powers)}
            if not match:
                return {'status':'missing_context','reason':'source_requires_power_variant','required_power_w':sorted(powers)}
    if 'partial_light_failure' not in facts:
        return None
    if (row.get('record_family') == 'mail_templates_v2'
            and row.get('source_product_family') == 'low_voltage_light'):
        return None
    if row.get('scene_view') in ('partial_light_failure','user_light_failure_v1'):
        return None
    if re.search(r'\btransformer\b|变压器|\bLVT-',text,re.I):
        return {'status':'product_mismatch','reason':'failed_light_does_not_establish_transformer_fault'}
    return None


def _all_applicability_checks(row,original,facts,product):
    from .template_applicability import assess_applicability
    from .candidate_evaluation import specification_check
    extra=template_constraints_check(row,original,facts)
    if (row.get('template_constraints') or {}).get('missing_order_required') and product.get('order_id'):
        extra={'status':'scene_mismatch','reason':'order_already_known_in_context'}
    # Known equipment permits an initial investigation of a system-wide symptom,
    # never a claim that the transformer is confirmed faulty.
    contextual=False
    if (extra and extra.get('required_reported_context')=='transformer_fault'
            and product.get('product_family')=='transformer'
            and 'partial_light_failure' not in facts
            and set(facts)&{'lights_off','no_power_to_lights','display_blank','display_flashing'}):
        extra={'status':'eligible','specificity':1};contextual=True
    product_check=_product_check(row,original,facts,product)
    from .product_identity import resolve_identity
    specifications=specification_check(row,resolve_identity(original,product))
    scene=assess_applicability(row,facts)
    checks={'source':extra or {'status':'eligible'},'product':product_check or {'status':'eligible'},
            'specifications':specifications,'scene':scene}
    if extra and extra['status']!='eligible':return {**extra,'checks':checks}
    if product_check:return {**product_check,'checks':checks}
    if specifications['status']!='MATCHED':
        return {'status':'product_mismatch' if specifications['status'] in ('POWER_MISMATCH','PRODUCT_MISMATCH') else 'missing_context',
                'reason':specifications['reason'],'checks':checks}
    if extra and scene['status']=='eligible':
        scene={**scene,'specificity':scene.get('specificity',0)+extra.get('specificity',0)}
    if contextual:scene={**scene,'facts_basis':'reported_system_symptom_and_known_component_not_confirmed_cause'}
    return {**scene,'checks':checks}


def _complete_template_view(row):
    """Keep matching excerpts as metadata rather than replacing source prose."""
    body = (row.get('reply') if row.get('source_record_id') or row.get('resolution') else
            row.get('source_reply') or row.get('original_text') or row.get('reply'))
    if not isinstance(body, str):
        return row
    return {**row, 'reply': body, 'source_reply': body,
            'applicable_excerpt': row.get('reply') or '', 'preserve_source_text': True}


def _search_templates(request,backend):
    sku=request.get('product_context',{}).get('sku') or ''
    query=request.get('problem',{}).get('description') or ''
    clarify=request.get('template_context',{}).get('reply_kind')=='symptom_clarification'
    original=request.get('template_context',{}).get('customer_question') or ''
    # Do not let an inferred query invent "no output" or a reset requirement
    # when this turn only says the product is broken/not working.
    vague=bool(re.search(r'not working|doesn.t work|does not work|broken|stopped working|坏了|不工作|不能用',original,re.I))
    # Modes and attempted resets are conditions/actions, not a fault symptom.
    observations=re.sub(r'\b(?:pressed|held|pushed)\b.{0,20}\b(?:reset button|enter key)\b','',original,flags=re.I)
    specific=bool(re.search(r'\b(?:lights?|spotlights?|fixtures?|lamps?|bulbs?|display|screen|buttons?|output|voltage|flashing|flicker\w*|trips?|photocell|photoeye|sensor)\b|stays? on|turn (?:on|off)|灯|显示|按钮|输出|电压|闪|跳闸|光感',observations,re.I))
    if vague and not specific:
        clarify=True
    result={'status':'not_found','selected':None,'candidates':[],
        'index_namespace':getattr(backend,'namespace','test_fixture'),
        'execution_eligible':False,'requires_human_review':True}
    if vague and not specific:result['selection_reason']='current_message_generic_fault'
    ids=backend.approved_ids()
    if not ids:return result
    expression='record_id in '+json.dumps(ids)
    result['filter']=expression
    result['candidate_pool']='all_approved_templates'
    result['approved_pool_size']=len(ids)
    queries=list(dict.fromkeys(request.get('retrieval_queries') or [query]))[:5]
    result['retrieval_queries']=queries
    dense=[];channels={};fusion={};attempts=[]
    query_ids={}
    for search_query in queries:
        hits=backend.search(search_query,expression)
        combined=[('vector',hits)]
        sparse=getattr(backend,'keyword_search',None)
        if callable(sparse):
            try:combined.append(('keyword',sparse(search_query,ids,limit=12)))
            except Exception as exc:attempts.append({'channel':'keyword','status':'failed','error':type(exc).__name__})
        query_ids[search_query]=set()
        for channel,values in combined:
            attempts.append({'channel':channel,'query':search_query,'retrieved':len(values),'status':'ok'})
            for rank,hit in enumerate(values,1):
                rid=hit['record_id']
                if rid not in ids:continue
                dense.append(hit);query_ids[search_query].add(rid)
                channels.setdefault(rid,set()).add(channel)
                fusion[rid]=fusion.get(rid,0)+1/(60+rank)
    ordered=sorted(fusion,key=lambda rid:-fusion[rid]);kept=ordered[:60]
    result.update(retrieval_attempts=attempts,fallback_used=any('keyword' in v for v in channels.values()),
                  candidate_limit=60,candidates_discarded_by_limit=ordered[60:])
    parents=backend.parents(kept)
    from .template_applicability import observed_facts,assess_applicability
    facts=observed_facts(original or query)
    selected=[]
    for rid in kept:
        row=parents.get(rid)
        if (not row or row.get('review_status') not in ('approved','user_approved')
                or row.get('enabled') is not True or row['record_id'] not in ids):continue
        kind=_kind(row)
        if row.get('record_family') in ('light_templates_v1','frequent_templates_v1'):
            valid=True  # Includes auditable reference-only candidates; constraints decide selection.
        elif clarify:
            valid=(kind=='general_qa' and row['record_id'] in backend.clarification_ids()
                   or row.get('record_family')=='mail_templates_v2' and row.get('information_request') is True)
        else:
            valid=kind in ('general_technical','explicit_sku','keyword_candidate')
        if valid:
            selected.append(_scene_view(row,original or query,facts,request.get('product_context') or {}))
            if not clarify:
                split = _fixture_swap_template(row, sku, original)
                if split:
                    selected.append(split)
    if not selected:return result
    scores={}
    for search_query in queries:
        indices=[i for i,row in enumerate(selected)
                 if (row.get('source_record_id') or row['record_id']) in query_ids[search_query]]
        if not indices:continue
        for local_index,score in backend.rerank(search_query,[selected[i] for i in indices]):
            i=indices[local_index]
            scores[i]=max(scores.get(i,0),float(score))
    ranked=sorted(scores.items(),key=lambda pair:-pair[1])
    checks={r['record_id']:_all_applicability_checks(r,original or query,facts,request.get('product_context') or {}) for r in selected}
    result['observed_facts']=facts
    result['candidates']=[{'record_id':selected[i]['record_id'],'score':float(score),
        'recall_channels':sorted(channels.get(selected[i].get('source_record_id') or selected[i]['record_id'],set())),
        'scope_kind':_kind(selected[i]),'sku_ids':selected[i].get('sku_ids',[]),
        'scope_status':selected[i].get('scope_status'),'execution_eligible':False,
        'applicability':checks[selected[i]['record_id']],
        'rejection_reasons':list(dict.fromkeys((['LOW_RELEVANCE'] if float(score)<.5 else [])+
            ([checks[selected[i]['record_id']]['status']] if checks[selected[i]['record_id']]['status']!='eligible' else [])+
            [v['status'] for v in checks[selected[i]['record_id']].get('checks',{}).values() if v['status'] not in ('eligible','MATCHED')]))} for i,score in ranked]
    # Relevance is not a calibrated correctness probability. This conservative
    # cutoff only prevents an unrelated top candidate from winning by default.
    relevant=[(i,score) for i,score in ranked if float(score)>=.5]
    usable=[(i,score) for i,score in relevant if checks[selected[i]['record_id']]['status']=='eligible']
    if not usable:
        result['status']='reference_only'
        result['selection_reason']='low_relevance' if not relevant else 'scene_state_or_source_review_required'
        return result
    # Scope metadata is retained for audit, never used as a SKU prefilter.
    usable.sort(key=lambda pair:(checks[selected[pair[0]]['record_id']]['specificity'],pair[1]),reverse=True)
    top=selected[usable[0][0]]
    result['ranked_templates']=[{**_complete_template_view(selected[i]),'scope_kind':_kind(selected[i]),
        'selection_scope':'scene','scene_applicability':checks[selected[i]['record_id']],
        'retrieval_score':float(score)} for i,score in usable[:20]]
    result['selected']={**_complete_template_view(top),'scope_kind':_kind(top),'selection_scope':'scene',
                        'scene_applicability':checks[top['record_id']]}
    result['selected_score']=float(usable[0][1])
    result['score_meaning']='reranker_relevance_not_correctness_probability'
    result['status']='clarification' if clarify else 'draft_reference'
    return result
