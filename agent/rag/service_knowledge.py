"""One knowledge contract for structured SKU plans and legacy hybrid retrieval."""

import hashlib
import json
import re
import time
from pathlib import Path

NEEDS={'product_specification','usage_guide','product_troubleshooting','warranty_policy',
       'return_refund_policy','order_shipping','other_or_unclear'}


def _identity_followup_query(state, question):
    """Carry a source-bound customer symptom through an identity-only reply."""
    from agent.graph.service_flow import current_manual_review_quote, current_transaction_request

    service = state.get('service_classification') or {}
    context = state.get('customer_statement_context') or {}
    inherited = service.get('inherited_customer_facts') or {}
    current_id, source_id = state.get('message_id'), context.get('source_message_id')
    if (service.get('status') != 'ok' or service.get('issue_kind') != 'fault'
            or service.get('request_purpose') != 'troubleshooting'
            or service.get('customer_feedback') in ('working', 'refused', 'unable')
            or context.get('request_purpose') != 'troubleshooting'
            or context.get('issue_kind') != 'fault'
            or not current_id or context.get('current_message_id') != current_id
            or not source_id or source_id == current_id
            or context.get('verification') != 'customer_reported'
            or inherited.get('source_message_id') != source_id
            or inherited.get('verification') != 'customer_reported'
            or current_manual_review_quote(question) or current_transaction_request(question)):
        return question
    supplements = [part for part in context.get('identity_supplements', []) if isinstance(part, dict)
        and part.get('source_message_id') == current_id and part.get('request_message_id')
        and part.get('kind') in ('order', 'order number', 'order id', 'sku', 'asin', 'model',
                                'model number', 'product_description')
        and isinstance(part.get('value'), str) and part['value'].strip()]
    if not supplements:
        return question
    # A retained context must not absorb a new transaction, product or observation.
    remainder = question
    for part in supplements:
        pattern = r'(?<![\w-])' + re.escape(part['value'].strip()) + r'(?![\w-])'
        if not re.search(pattern, remainder, re.I):
            return question
        remainder = re.sub(pattern, ' ', remainder, flags=re.I)
    remainder = re.sub(r'^\s*[A-Za-z]+,\s*', '', remainder)
    remainder = re.sub(r'\b(?:thanks?(?: for the quick reply)?|thank you(?: for your quick response)?)\b'
                       r'|\bthe order was through (?:amazon|walmart)\b', '', remainder, flags=re.I)
    allowed = {'my', 'the', 'yes', 'here', 'it', 'is', 'this', 'hello', 'hi', 'please',
               'amazon', 'walmart', 'order', 'number', 'id', 'sku', 'asin', 'model',
               'they', 'these', 'are', 'style', 'lights'}
    if any(word.casefold() not in allowed for word in re.findall(r'[\w]+', remainder)):
        return question
    source = context.get('customer_message') or ''
    if current_manual_review_quote(source) or current_transaction_request(source):
        return question
    quote = next((value.strip() for key in ('symptom_quote', 'issue_summary')
                  if isinstance(value := context.get(key), str) and value.strip()
                  and value.strip() in source), '')
    if not quote:
        return question
    selected = (state.get('service_order_context') or {}).get('selected_item') or {}
    for private in [*(state.get('order_ids') or []), *(selected.get(key) for key in (
            'purchase_at', 'received_at', 'item_paid_amount'))]:
        if private is not None and str(private):
            quote = re.sub(r'(?<!\w)' + re.escape(str(private)) + r'(?!\w)', ' ', quote)
    quote = re.sub(r'\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b|\b\d{3}-\d{7}-\d{7}\b|'
                   r'[\w.+-]+@[\w.-]+\.[A-Za-z]+|[$€£]\s*\d+(?:\.\d+)?', ' ', quote)
    return quote[:500] + '\n' + question


def build_request(state,deadline_ms=12000):
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    from agent.graph.service_flow import (current_catalog_identity_text, current_customer_text,
                                          is_general_knowledge_request, is_public_request, product_question_identity)
    general = is_general_knowledge_request(state)
    public = general or is_public_request(state)
    catalog = state.get('service_product_context') or {}
    service=state.get('service_classification') or {}
    product_question = public and service.get('request_purpose') == 'product_question' and service.get('issue_kind') == 'other'
    candidate = catalog if catalog.get('status') == 'found' else {}
    if product_question:
        candidate = {} if general else product_question_identity(state)
    product = ({k: candidate[k] for k in ('sku','name','model','specs','components','is_bundle','product_family')
                if candidate.get(k)} if public else selected)
    stage=state.get('service_stage') or (state.get('service_stage_proposal') or {}).get('stage') or 'knowledge_reply'
    needs=[v for v in service.get('knowledge_needs',[]) if v in NEEDS]
    if stage=='troubleshooting': needs=['product_troubleshooting']
    elif stage=='evaluating_measures': needs=['return_refund_policy']
    elif not needs: needs=['product_specification','usage_guide']
    current={} if public else (state.get('troubleshooting_progress') or {}).get('current') or {}
    if public and service.get('request_purpose')=='troubleshooting' and product.get('sku') and service.get('record_id'):
        current={'record_id':service['record_id']}
    if public and service.get('request_purpose')=='troubleshooting':
        needs=['product_troubleshooting']
    if general:
        needs=[need for need in needs if need!='product_troubleshooting'] or ['product_specification']
    issues=service.get('issue_items') or []
    description='; '.join(v['issue'] for v in issues if isinstance(v,dict) and isinstance(v.get('issue'),str))
    description=description or state.get('problem_label_en') or state.get('problem_label_zh') or state.get('subject') or ''
    question = current_customer_text(state.get('body_text') or '')
    scoped_question = current_catalog_identity_text(state) if product_question and not general else question
    description = scoped_question if general or scoped_question != question else service.get('knowledge_query') or description
    question = scoped_question
    private_values=[*(state.get('order_ids') or []),*(selected.get(k) for k in ('purchase_at','received_at','item_paid_amount'))]
    for private in private_values:
        if private is not None and str(private):
            description=re.sub(r'(?<!\w)'+re.escape(str(private))+r'(?!\w)',' ',description)
    description=re.sub(r'\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b|\b\d{3}-\d{7}-\d{7}\b|[\w.+-]+@[\w.-]+\.[A-Za-z]+|[$€£]\s*\d+(?:\.\d+)?',' ',description)
    purchase_context=None
    if public and service.get('request_purpose')=='purchase':
        purchase_query=question
        if service.get('connector_cap_purchase'):
            purchase_query += '\n' + current_customer_text((state.get('customer_statement_context') or {}).get('customer_message') or '')
        for private in [*(state.get('order_ids') or []),state.get('customer_email')]:
            if private:purchase_query=purchase_query.replace(str(private),' ')
        purchase_context={'query':purchase_query[:4000]}
        if service.get('connector_cap_purchase'):
            purchase_context['connector_caps']=True
    product_fields=[]
    for field,pattern in [('Product Name',r'product name|产品名称|产品叫什么'),
                          ('Packaging Quantity (pcs/set)',r'packaging quantity|包装数量')]:
        if re.search(pattern,question,re.I):product_fields.append(field)
    rag_question = _identity_followup_query(state, question)
    rag_question = re.sub(r'\[cid:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\]',
                          ' ', rag_question, flags=re.I)
    rag_question=re.sub(r'\b\d{3}-\d{7}-\d{7}\b|[\w.+-]+@[\w.-]+\.[A-Za-z]+',' ',rag_question)[:2000]
    routing = {}
    if service.get('status') == 'ok' and service.get('request_purpose'):
        # Public technical lookup has no tracked plan, but may still have a
        # valid order/component context. That context grants retrieval only.
        technical=service.get('request_purpose')=='troubleshooting' and service.get('issue_kind')=='fault'
        retrieval_order=(state.get('service_order_context') or {}) if technical or not public else {}
        retrieval_product=selected if technical and selected else product
        routing = {'routing_context': {
            'classified_query_sha256':hashlib.sha256((rag_question or description[:1000]).encode()).hexdigest(),
            'intent': state.get('intent', 'A'), 'conversation_mode': state.get('conversation_mode', 'service'),
            'service_classification': {**{k: service[k] for k in ('status','request_purpose','issue_kind',
                'customer_feedback','knowledge_needs') if k in service}, **({'knowledge_needs': needs} if general else {})},
            'service_stage': stage,
            'troubleshooting_decision': {} if general else {
                'stage': (state.get('troubleshooting_decision') or {}).get('stage')},
            'body_text':rag_question,
            'service_order_context': {
                **{k:retrieval_order[k] for k in ('status','items','reason') if k in retrieval_order},
                'selected_item': {k:retrieval_product[k] for k in ('sku','name','model','specs','components','is_bundle','product_family','product','order_id','item_id') if retrieval_product.get(k)}},
            **({'service_product_context':catalog} if catalog.get('status')=='found' and not general
                and (not public or product.get('sku') == catalog.get('sku')) else {}),
            **({'retrieval_order_context':state['retrieval_order_context']} if technical and state.get('retrieval_order_context') else {}),
        }}
    return {**routing,
            'request_id':str(state.get('message_id') or ''),'issue_id':current.get('id'),'service_stage':stage,
            'knowledge_scope':'general' if general else 'product_specific',
            'knowledge_needs':list(dict.fromkeys(needs)),
            'product_fields':product_fields,
            'template_context':{'is_fault':service.get('issue_kind')=='fault',
                'reply_kind':'symptom_clarification' if stage=='clarifying_issue' else 'technical',
                'customer_question':rag_question},
            **({'purchase_context':purchase_context} if purchase_context is not None else {}),
            'product_context':{k:product.get(k) for k in ('sku','name','item_id') if product.get(k)},
            'problem':{'description':description[:1000],'taxonomy_code':None if general else state.get('problem_category_code')},
            'plan_context':{k:current.get(k) for k in ('plan_id','plan_version','record_id') if current.get(k)},
            'language':'en','deadline_ms':max(0,deadline_ms)}


def _evidence(title,text,version,source_type,locator,scope,authority,identity):
    digest=hashlib.sha256((identity+'\0'+str(version)+'\0'+text).encode()).hexdigest()[:24]
    return {'evidence_id':'ev-'+digest,'canonical_id':identity,'version':version,'source_type':source_type,
            'document_title':title,'locator':locator,'supported_quote':text,'scope_status':scope,
            'authority':authority,'completeness':'complete','source_available':bool(text),
            'language':'en' if not re.search(r'[\u4e00-\u9fff]',text) else 'zh'}


def _generic_scope_exists(sku):
    """Read-only eligibility gate before loading expensive vector models."""
    from .pg_store import get_conn
    with get_conn() as conn:
        cursor=conn.cursor()
        cursor.execute('''SELECT 1 FROM rag_chunks WHERE is_active=TRUE
            AND quality_flag NOT IN ('bad','suspect')
            AND (metadata->>'scope'='general' OR (metadata->'sku_list') ? %s)
            LIMIT 1''',(sku or '',))
        return cursor.fetchone() is not None


def _retrieve_general(query,**kwargs):
    """Only explicitly general authoritative references, never another SKU."""
    from .pg_store import get_conn
    with get_conn() as conn:
        cur=conn.cursor();cur.execute('SET default_transaction_read_only=on')
        cur.execute('''SELECT milvus_id,doc_id,source,text,metadata FROM public.rag_chunks
            WHERE is_active=TRUE AND quality_flag NOT IN ('bad','suspect')
              AND source IN ('faq','xlsx') AND metadata->>'scope'='general'
              AND (metadata->'sku_list' IS NULL OR metadata->'sku_list' IN ('[]'::jsonb,'null'::jsonb))
            ORDER BY milvus_id LIMIT 129''')
        rows=[dict(zip(('milvus_id','doc_id','source','text','metadata'),r)) for r in cur.fetchall()]
    if not rows:return [],False
    if len(rows)>128:raise ValueError('general_candidate_pool_too_large')
    from .reranker import get_reranker
    ranked=get_reranker().rerank(query,[r['text'] for r in rows],top_k=3)
    return [{**rows[i],'score':float(score)} for i,score in ranked],bool(ranked and ranked[0][1]>=.5)


from .request_runtime import request_scoped

@request_scoped
def search_knowledge(request, db=None, generic_search=None, scope_manifest=None,
                     template_search=None, templates_only=False, *, rewrite_enabled=None):
    """All graph-built requests use the router; tracked plans retain version/step validation."""
    if 'routing_context' not in request or request.get('knowledge_scope')=='general':
        # External callers of the structured contract remain compatible.
        return _search_knowledge_legacy(request, db, generic_search, scope_manifest, template_search, templates_only)
    from .router import route_query, retrieve_routed
    context = request['routing_context']
    query = request.get('template_context', {}).get('customer_question') or request['problem']['description']
    route = route_query(query, context)
    if request.get('plan_context', {}).get('plan_id') or (
            route['routes'] == ['product_consultation'] and 'purchase_context' in request):
        result = _search_knowledge_legacy(request, db, generic_search, scope_manifest, template_search, templates_only)
        result['diagnostics']['rag_route'] = route
        return result
    result = {'status': 'not_found', 'actionable': False, 'evidence': [], 'plan': None,
              'diagnostics': {'rag_route': route}}
    if request.get('deadline_ms', 12000) <= 0:
        return {**result, 'status': 'deadline_exceeded'}
    start = time.monotonic()
    try:
        structured_search = None
        if db is not None and request.get('plan_context', {}).get('record_id'):
            # Preserve exact record/version checks after the template attempt.
            structured_search = lambda: _search_knowledge_legacy(request, db=db,
                template_search=lambda *a, **kw: {'status':'not_found','selected':None})
        hits = retrieve_routed(query, context, route=route, retrieve_fn=generic_search,
                               template_search=template_search, structured_search=structured_search,
                               record_usage=False, templates_only=templates_only, rewrite_enabled=rewrite_enabled)
        if hits.get('structured_result'):
            result = hits['structured_result']
            result['diagnostics']={**hits['diagnostics'],**result['diagnostics'],'rag_route':route}
            if hits.get('template_result'):
                result['template_result'] = hits['template_result']
                result['diagnostics']['template_fallback_used'] = True
            return result
        result['diagnostics'].update(hits['diagnostics'])
        if hits.get('policy_evidence'):
            result['policy_evidence'] = hits['policy_evidence']
            result['policy_status'] = 'found_for_review'
        if hits.get('intake_evidence'):
            result['intake_evidence'] = hits['intake_evidence']
        if hits.get('template_result'):
            result['template_result'] = hits['template_result']
            result['diagnostics']['template_fallback_used'] = bool(hits['chunks'] and not hits['template_result'].get('selected'))
        result['requires_product_identity'] = hits['requires_product_identity']
        for chunk in hits['chunks']:
            meta = chunk.get('metadata') or {}
            text = chunk.get('text') or ''
            if not text:
                continue
            version = meta.get('content_version') or meta.get('version') or hashlib.sha256(text.encode()).hexdigest()
            from .router import product_identity
            sku = (hits.get('diagnostics',{}).get('product_identity') or product_identity(context)).get('sku')
            scope = 'verified' if meta.get('scope') == 'general' or (sku and sku in (meta.get('sku_list') or [])) else 'unconfirmed'
            if chunk.get('source') == 'customer_template' and (meta.get('scope_kind') in ('general_technical','general_qa')
                    or meta.get('selection_scope')=='scene' and meta.get('scene_applicability',{}).get('status')=='eligible'):
                scope = 'verified'
            entry = _evidence(meta.get('title') or chunk.get('doc_id') or 'Knowledge', text, version,
                chunk.get('source', ''), {k:meta[k] for k in ('record_id','section_id','sheet','row','heading','page') if k in meta},
                scope, 'approved_reference' if chunk.get('source') == 'customer_template' else
                'product_issue_measures' if str(chunk.get('doc_id','')).startswith('issue:') else 'product_documentation',
                str(chunk.get('doc_id')) + ':' + str(chunk.get('milvus_id') or meta.get('section_id') or ''))
            entry['citation_number'] = len(result['evidence']) + 1
            result['evidence'].append(entry)
        found = bool(result['evidence'] or result.get('policy_evidence') or result.get('intake_evidence'))
        result['status'] = 'failed' if route['status'] == 'failed' else 'found' if found else 'not_found'
    except Exception as exc:
        result.update(status='failed')
        result['diagnostics']['backend_error'] = type(exc).__name__
    if (time.monotonic() - start) * 1000 >= request.get('deadline_ms', 12000):
        result.update(status='deadline_exceeded', evidence=[])
        if 'policy_evidence' in result:
            result.update(policy_status='deadline_exceeded', policy_evidence=[])
        if 'intake_evidence' in result:
            result['intake_evidence'] = []
    return result


def _search_knowledge_legacy(request,db=None,generic_search=None,scope_manifest=None,template_search=None,templates_only=False):
    start=time.monotonic();budget=request.get('deadline_ms',12000)/1000
    result={'status':'not_found','actionable':False,'evidence':[],'plan':None,'diagnostics':{}}
    def finish(status=None):
        if status: result['status']=status
        if result.get('template_result') and not result['template_result'].get('selected') and result['evidence']:
            result['diagnostics']['template_fallback_used']=True
        result['diagnostics']['latency_ms']=round((time.monotonic()-start)*1000)
        if time.monotonic()-start>=budget:
            result.update(status='deadline_exceeded',actionable=False,evidence=[],plan=None)
        for i,entry in enumerate(result['evidence'],1): entry['citation_number']=i
        return result
    if budget<=0:return finish('deadline_exceeded')
    needs=request['knowledge_needs'];sku=request.get('product_context',{}).get('sku')
    if 'purchase_context' in request:
        from .purchase_catalog import select_purchase,read_catalog
        try:
            purchase_context=request['purchase_context']
            purchase=select_purchase(purchase_context['query'],read_catalog(),
                                     connector_caps=purchase_context.get('connector_caps',False))
            result['purchase_result']=purchase
            result['diagnostics']['route']='purchase_catalog_two_step'
            for product in purchase['products']:
                row=product['source_row'];meta=row.get('metadata') or {}
                evidence=_evidence(row.get('doc_id') or 'Product catalog',row['text'],product['content_version'],
                    'catalog_index',{k:meta[k] for k in ('sheet','row') if k in meta},
                    'verified','product_documentation','purchase-product:'+product['sku'])
                evidence['product_sku']=product['sku']
                evidence['freshness_status']='retrieved_snapshot'
                result['evidence'].append(evidence)
            return finish('found' if result['evidence'] else 'not_found')
        except Exception as exc:
            result['purchase_result']={'status':'catalog_error','products':[]}
            result['diagnostics'].update(route='purchase_catalog_two_step',backend_error=type(exc).__name__)
            return finish('failed')
    try:
        # Pending template preview is deliberately opt-in and never replaces a
        # tracked step or transaction policy. Keep references non-actionable.
        from agent.app.config import get_settings
        template_path=getattr(get_settings(),'service_template_manifest_path','')
        template_stage=request.get('service_stage') in ('knowledge_reply','clarifying_issue') or (
            request.get('service_stage')=='troubleshooting' and request.get('template_context',{}).get('initial_fault'))
        if (template_path and template_stage
                and request.get('knowledge_scope')!='general'
                and ('product_troubleshooting' in needs or request.get('template_context',{}).get('is_fault'))
                and not set(needs)&{'warranty_policy','return_refund_policy','order_shipping'}):
            from .customer_templates import search_templates
            try:
                templates=(template_search or search_templates)(request,template_path)
            except Exception as exc:
                templates={'status':'failed','selected':None,'candidates':[],'selection_reason':'template_backend_failed'}
                result['diagnostics']['template_error']=type(exc).__name__
            result['template_result']=templates
            result['diagnostics'].update(route='customer_template_index_preview',
                index_namespace=templates.get('index_namespace',''))
            selected=templates.get('selected')
            # These original texts carry the superseded breaker attribution.
            # Only the separately reviewed rule may drive that diagnostic path.
            if selected and selected.get('record_id') in ('s-062','s-065'):
                templates={**templates,'selected':None,'status':'reference_only','selection_reason':'reviewed_breaker_rule_required'}
                result['template_result']=templates;selected=None
            if selected and selected.get('selection_scope')!='scene' and selected.get('scope_kind')=='explicit_sku' and sku not in selected.get('sku_ids',[]):
                templates={**templates,'selected':None,'status':'reference_only','selection_reason':'sku_scope_mismatch'}
                result['template_result']=templates;selected=None
            if selected:
                version=templates['index_namespace']+':'+selected.get('index_payload_sha256','')[:16]
                if selected.get('resolution'):
                    version+=':'+selected['resolution']['resolution_version'][:16]
                quote='Question: '+selected.get('question','')+'\nAnswer:\n'+selected['reply']
                result['evidence']=[_evidence(selected['title'],quote,version,'customer_template',
                    {'record_id':selected['record_id'],'scope_kind':selected['scope_kind'],
                     'confirmation':selected.get('scope_confirmation'),'sources':selected.get('sources',[]),
                     'resolution':selected.get('resolution')},
                    selected.get('scope_status','reference'),'pending_template_review',selected['record_id'])]
                result['diagnostics']['selected_source']='customer_template'
                return finish('found')
            result['diagnostics']['template_fallback_reason']=templates.get('selection_reason') or templates.get('status','not_found')
        if templates_only:return finish()
        if 'product_troubleshooting' in needs:
            if db is None or not sku:return finish()
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='troubleshooting_plan'").fetchone():return finish()
            context=request.get('plan_context') or {}
            rows=db.execute('''SELECT p.* FROM troubleshooting_plan p
                JOIN product_issue_reference r ON r.record_id=p.record_id AND r.version=p.record_version
                JOIN product_issue_sku s ON s.record_id=r.record_id AND s.version=r.version
                WHERE s.sku=? AND p.active=1 AND r.active=1 AND r.scope_status='source_verified'
                AND (p.review_status='approved' OR (p.review_status='source_verified' AND p.coverage='initial_check'))''',(sku,)).fetchall()
            plans=[dict(row) for row in rows if all(not context.get(k) or row[k]==context[k]
                for k in ('plan_id','record_id')) and (not context.get('plan_version') or row['version']==context['plan_version'])]
            if len(plans)!=1:
                if not plans and context.get('record_id') and context['record_id'] not in ('product-issue-power-018','product-issue-power-019'):
                    refs=db.execute('''SELECT r.* FROM product_issue_reference r JOIN product_issue_sku s
                        ON s.record_id=r.record_id AND s.version=r.version WHERE r.record_id=?
                        AND s.sku=? AND r.active=1 AND r.scope_status='source_verified' ''',(context['record_id'],sku)).fetchall()
                    if len(refs)==1:
                        from agent.graph.issue_taxonomy import _fields
                        ref=dict(refs[0]);fields=_fields(ref['full_text']);measures=fields.get('处理措施（完整原文）','').strip()
                        if measures:
                            result['evidence']=[_evidence(Path(ref['source_file']).name,ref['full_text'],ref['version'],
                                'product_issue_reference',{'record_id':ref['record_id'],'sheet':fields.get('原sheet'),'row':fields.get('原行号')},
                                'verified','pending_source_measures_review',ref['record_id'])]
                            result['summary_review_required']=True
                            result['diagnostics'].update(selected_source='product_issue_summary',route='summary_reference_fallback')
                            return finish('found')
                return finish('ambiguous' if plans else 'not_found')
            plan=plans[0];steps=json.loads(plan['steps_json'])
            if not steps or not any(s.get('required',True) for s in steps):return finish('failed')
            text=plan['source_quote']
            if not text or any(not step.get('text_en') or step['text_en'] not in text for step in steps):return finish('failed')
            result['evidence']=[_evidence(Path(plan['source_file']).name,text,plan['version'],'structured_plan',
                {'record_id':plan['record_id'],'plan_id':plan['plan_id']},'verified',plan['review_status'],plan['plan_id'])]
            result['plan']={'plan_id':plan['plan_id'],'version':plan['version'],'coverage':plan['coverage'],'steps':steps}
            result['actionable']=True
            result['diagnostics'].update(selected_source='product_issue_summary',route='structured_issue_fallback' if result.get('template_result') else 'structured_issue_plan')
            return finish('found')
        if db is not None and sku and 'product_specification' in needs:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='product'").fetchone():
                row=db.execute('SELECT * FROM product WHERE sku=? AND active=1',(sku,)).fetchone()
                if row:
                    row=dict(row);source=json.loads(row['source_en']);attributes=json.loads(row['attributes_en'])
                    # Warranty is evaluated separately; do not turn raw zero/blank/lifetime into a promise.
                    attributes.pop('Warranty Period',None)
                    result['evidence'].append(_evidence(Path(source['file']).name,json.dumps(attributes,ensure_ascii=False),
                        row['source_version'],'product_table',{'sheet':source['sheet'],'row':source['row']},
                        'verified','product_documentation',row['sku']))
                    # Exact catalog fields need no cold vector-model startup.
                    # Missing fields and mixed usage requests retain retrieval.
                    requested=request.get('product_fields') or []
                    if (set(needs)=={'product_specification'} and requested
                            and all(attributes.get(field) is not None and str(attributes[field]).strip() for field in requested)):
                        result['diagnostics']['route']='structured_product_fields'
                        return finish('found')
        if generic_search is None:
            if request.get('knowledge_scope')=='general':
                if not _generic_scope_exists(''):
                    result['diagnostics']['route']='no_general_knowledge'
                    return finish()
                generic_search=_retrieve_general
                result['diagnostics']['route']='general_knowledge_without_product'
        if generic_search is None:
            from .scoped_runtime import load_manifest,retrieve_scoped
            if scope_manifest is None:
                from agent.app.config import get_settings
                path=getattr(get_settings(),'service_scope_manifest_path','')
                if path:scope_manifest=load_manifest(path)
            if scope_manifest is not None:
                result['diagnostics'].update(route='scoped_pg_rerank',scope_mapping_version=scope_manifest['version'])
                generic_search=lambda query,**kw:retrieve_scoped(query,sku,scope_manifest)
            else:
                if not _generic_scope_exists(sku):
                    result['diagnostics']['route']='no_verified_scope'
                    return finish('found' if result['evidence'] else 'not_found')
                from .retriever import retrieve
                generic_search=retrieve
        query=' '.join(str(v) for v in (sku,request.get('product_context',{}).get('name'),request['problem']['description']) if v)
        hits=generic_search(query,knowledge_types=needs,record_usage=False,problem_category_code=None,
                            use_hybrid=True,return_relevance=True)
        if isinstance(hits,tuple):hits=hits[0] if hits[1] else []
        result['diagnostics']['generic_hits']=len(hits or [])
        for hit in hits or []:
            meta=hit.get('metadata') or {}
            if meta.get('is_active') is False or meta.get('quality_flag') in ('bad','suspect'):continue
            scoped=meta.get('sku_list') or []
            if scoped and sku not in scoped:continue
            scope='verified' if scoped or meta.get('scope')=='general' else 'unconfirmed'
            if scope!='verified':continue
            text=hit.get('text') or ''
            from .candidate_evaluation import evaluate_candidate
            from .product_identity import resolve_identity
            assessment=evaluate_candidate(hit,resolve_identity(query,request.get('product_context')),query,hit.get('score'),first_turn=False)
            text=assessment['technical_text'] or ''
            if not text:continue
            version=meta.get('content_version') or meta.get('version') or hashlib.sha256(text.encode()).hexdigest()
            entry=_evidence(meta.get('title') or hit.get('doc_id') or 'Unknown source',text,version,hit.get('source',''),
                {k:meta[k] for k in ('sheet','row','heading','page') if k in meta},scope,
                'approved_reference' if meta.get('approved') else 'reference',str(hit.get('milvus_id') or hit.get('doc_id')))
            if not any(e['evidence_id']==entry['evidence_id'] for e in result['evidence']):result['evidence'].append(entry)
        return finish('found' if result['evidence'] else 'not_found')
    except Exception as exc:
        # A structured product result remains usable when the optional legacy backend is down.
        result['diagnostics']['backend_error']=type(exc).__name__
        return finish('found' if result['evidence'] else 'failed')


def validate_citations(draft,evidence):
    cited=[int(v) for v in re.findall(r'\[(\d+)\]',draft or '')]
    allowed={e.get('citation_number',i) for i,e in enumerate(evidence,1)}
    invalid=sorted(set(cited)-allowed)
    unsupported=[]
    by_number={e.get('citation_number',i):e.get('supported_quote') or '' for i,e in enumerate(evidence,1)}
    # Pair a voltage with its polarity. Matching numbers alone would approve
    # 12 V DC against 12 V AC, which is an incompatible electrical instruction.
    number=r'\d+(?:\.\d+)?'
    mode=r'(?:AC|DC)(?:\s*(?:/|or|and)\s*(?:AC|DC))?'
    voltage=re.compile(rf'(?<![\w.])(?:(?P<before>{mode})\s+)?(?P<value>{number})'
                       rf'\s*V(?:olts?)?\b(?:\s*(?P<after>{mode})\b)?',re.I)
    voltage_range=re.compile(rf'(?<![\w.])(?:between\s+)?(?:(?P<before>{mode})\s+)?'
        rf'(?P<low>{number})(?:\s*V(?:olts?)?\b)?\s*(?P<separator>[-‐‑‒–—−]|to\b|and\b)\s*'
        rf'(?P<high>{number})\s*V(?:olts?)?\b(?:\s*(?P<after>{mode})\b)?',re.I)

    def modes(match):
        return re.findall(r'AC|DC',(match['before'] or match['after'] or '').upper()) or ['']

    def values(text):
        text=re.sub(r'(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*V\s*(AC|DC)?',
                    lambda m:f'{m[1]} V {m[3] or ""}, {m[2]} V {m[3] or ""}',text,flags=re.I)
        ranges=set()
        def collect(match):
            # A bare "12 V and 24 V" lists choices, not a continuous range.
            if match['separator'].lower()=='and' and not match[0].lower().startswith('between '):
                return match[0]
            low,high=float(match['low']),float(match['high'])
            ranges.update((low,high,kind) for kind in modes(match))
            return ' '
        remainder=voltage_range.sub(collect,text)
        return ranges | {(float(match['value']),float(match['value']),kind)
                         for match in voltage.finditer(remainder) for kind in modes(match)}
    for clause in re.split(r'(?<=[.!?。！？])\s+|\n',draft or ''):
        claims=values(clause)
        if not claims:continue
        # A narrowly phrased statement of uncertainty is not an electrical specification.
        if re.fullmatch(r"(?:we|i) (?:cannot|can['’]t|could not|couldn['’]t) (?:confirm|verify) compatibility with "
                        rf"{number}\s*V(?:olts?)?(?:\s*(?:AC|DC))?(?:\s+at\s+{number}\s*Hz)?[.!]?",
                        clause.strip(), re.I):continue
        refs=[int(n) for n in re.findall(r'\[(\d+)\]',clause)]
        source=values('\n'.join(by_number.get(n,'') for n in refs))
        for low,high,kind in sorted(claims):
            if not any(start<=low<=high<=end and (not kind or kind==sk) for start,end,sk in source):
                unsupported.append({'value':high,'kind':kind,'citation_numbers':refs,
                                    **({'range_start':low} if low!=high else {})})
    from agent.graph.feature_evidence import validate_dimming_claims
    features=validate_dimming_claims(draft,evidence)
    return {'status':'invalid' if invalid else 'unsupported' if unsupported or features['status']!='ok' else 'ok' if cited else 'missing',
            'cited_numbers':sorted(set(cited)),'invalid_numbers':invalid,
            'unsupported_electrical_claims':unsupported,
            'unsupported_feature_claims':features['unsupported_claims'],
            'validation_scope':'citation_numbers_electrical_values_and_explicit_feature_scope'}


def format_evidence(result):
    return '\n\n'.join(f"[{i}] {e['document_title']} | version={e['version']} | authority={e['authority']}\n{e['supported_quote']}"
                       for i,e in enumerate(result['evidence'],1))
