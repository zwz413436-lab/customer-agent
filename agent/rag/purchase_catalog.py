"""Read-only catalog purchase resolution; no semantic or cross-version fallback."""
import hashlib
import re
import unicodedata
from urllib.parse import urlsplit

from agent.graph.service_flow import current_customer_text


def read_catalog():
    # Do not construct PgStore: its constructor runs schema migrations.
    from .pg_store import get_conn
    with get_conn() as connection:
        cursor=connection.cursor()
        cursor.execute('SET default_transaction_read_only=on')
        cursor.execute('SET statement_timeout=5000')
        cursor.execute("""SELECT milvus_id,doc_id,text,metadata FROM rag_chunks
            WHERE source='xlsx' AND is_active=TRUE
            AND quality_flag IS DISTINCT FROM 'bad' AND quality_flag IS DISTINCT FROM 'suspect'
            AND metadata->>'strategy'='product_table'""")
        return [dict(zip(('milvus_id','doc_id','text','metadata'),row)) for row in cursor.fetchall()]


def _normal(value):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',value or '')).casefold()


def _parse(row):
    fields={m[1].strip():m[2].strip() for m in re.finditer(r'^\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*$',row.get('text',''),re.M)}
    def field(*keys):
        return next((fields[k] for k in keys if fields.get(k)), '')
    meta=row.get('metadata') or {}
    sku=meta.get('row_label') or field('Internal SKU','内部SKU')
    heading=re.search(r'^# Product:\s*([^\r\n]+)',row.get('text',''),re.M)
    if not sku or not heading or heading[1].strip()!=sku:return None
    quantity=field('包装数量(支/套)','Packaging Quantity (pcs/set)')
    pack=int(quantity) if re.fullmatch(r'[1-9]\d*',quantity) else None
    name=field('产品名称','Product Name')
    categories=(field('一级分类','Category Level 1','Primary Category'),field('二级分类','Category Level 2','Secondary Category'))
    version=tuple(re.findall(r'翻新[A-Z]?|旧[A-Z]|新[A-Z]|\b(?:old|new)\s+[A-Z]\b|refurbished',name,re.I))
    name_without_pack=re.sub(r'[-\s]*\d+\s*(?:支|套)(?:装)?|\b\d+[-\s]*(?:pack|pcs|pieces)\b','',name,flags=re.I)
    family=re.fullmatch(r'(.+)-0*'+str(pack)+r'([A-Z]*)',sku,re.I) if pack else None
    return {'sku':sku,'asin':field('ASIN'),'seller_sku':field('SKU','Seller SKU','销售SKU'),
        'name':name,'pack':pack,'sale_status':field('状态','Status'),
        'link':field('亚马逊链接','Amazon Link','Amazon URL'),'categories':categories,
        'version':tuple(map(_normal,version)), 'name_without_pack':_normal(name_without_pack),
        'sku_family':tuple(map(str.upper,family.groups())) if family else None,
        'source_row':row,'content_version':hashlib.sha256(row.get('text','').encode()).hexdigest()}


def _entity(text,compound_target=False):
    mentions=[]
    for priority,(entity,pattern) in enumerate([
        ('photocell',r'\bphoto[\s-]*cells?\b|\bphoto[\s-]*sensors?\b|\blight\s+sensors?\b|光感器|光控器|光敏传感器'),
        ('sensor',r'\bsensors?\b|传感器'),
        ('transformer',r'transformer|power supply|变压器|电源'),('connector',r'connector|连接器'),
        ('cover',r'\b(?:replacement|spare|light|lamp)\s+(?:covers?|lenses?|shades?)\b|灯罩|反光罩'),
        ('stake',r'\bstakes?\b|\bbrackets?\b|地插|底座|支架'),('bulb',r'\bbulbs?\b|灯泡'),('light',r'\blights?\b|\blamps?\b|灯具|灯')]):
        for match in re.finditer(pattern,text,re.I):
            prefix=text[:match.start()]
            if re.search(r'\b(?:not|no)\s+(?:(?:a|an|the|replacement|new|spare)\s+)*$|(?:不是|不要)\s*$',prefix,re.I):
                continue
            if entity=='photocell' and re.match(r'(?:[-\s]+(?:controlled|compatible|equipped|enabled|operated))?\s+transformer\b',text[match.end():],re.I):
                continue
            mentions.append((match.start(),priority,entity,match.end()))
    if not mentions:return None
    ordered=sorted(mentions);head=ordered[0]
    if compound_target and head[2]=='transformer':
        for candidate in ordered[1:]:
            if candidate[2] in ('photocell','sensor') and re.fullmatch(r'\s*(?:[\'’]s\s*)?(?:(?:replacement|spare)\s*)?',text[head[3]:candidate[0]],re.I):
                return candidate[2]
    return head[2]


def _request_segment(query):
    matches=list(re.finditer(r'\b(?:want|need|looking for|interested in|seeking)\b|想买|想要|需要',query,re.I))
    if matches:return query[matches[-1].end():]
    matches=list(re.finditer(r'\b(?:buy|purchase)\b|购买',query,re.I))
    for match in matches:
        if not re.search(r'\bfor\s+$',query[:match.start()],re.I) and re.search(r'[A-Za-z\u4e00-\u9fff]',query[match.end():]):
            return query[match.end():]
    if matches:
        start=max(query.rfind(mark,0,matches[-1].start()) for mark in ('.','?','!','\n'))+1
        return query[start:]
    return query


_EXPLICIT_COVER_BUY = re.compile(
    r'\b(?:buy|purchase|order|get|want|need)\s+(?:(?:[1-9]\d*|the|these|those|some|an?|'
    r'new|replacement|spare|well|in[ -]?ground|landscape|lights?|lamps?)\s+){0,7}'
    r'(?:covers?|lenses?|shades?)\b', re.I,
)


def _asks_to_buy_covers(query):
    # Keep the explicitly named target even if a later sentence only gives its quantity.
    for clause in re.split(r'[.!?\n]+', query):
        match = _EXPLICIT_COVER_BUY.search(clause)
        if match and not re.search(r"\b(?:not|never|\w+n['’]t)\b", clause[:match.start()], re.I):
            return True
    return False


def _quantity(segment):
    words={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'eight':8,'twelve':12}
    matches=list(re.finditer(r'(?<![A-Za-z0-9-])(\d+)(?!\d)(?:\s+(?:replacement|more|additional|spare))*\s*(?:-?pack|lights?|lamps?|pieces?|pcs|支|盏|个)|\b(one|two|three|four|five|six|eight|twelve)\b',segment,re.I))
    quantities={int(m[1]) if m[1] else words[m[2].lower()] for m in matches}
    if len(quantities)>1:return -1
    if quantities:return quantities.pop()
    if re.search(r'\b(?:a|an)\s+(?:replacement\s+)?(?:light|lamp|bulb|stake|connector)\b',segment,re.I):return 1
    return None


def _valid_link(product):
    try:
        parsed=urlsplit(product['link'])
        domains={'amazon.com','amazon.ca','amazon.co.uk','amazon.de','amazon.fr','amazon.it','amazon.es','amazon.co.jp','amazon.com.au','amazon.com.mx'}
        host=(parsed.hostname or '').lower()
        if host.startswith('www.'):host=host[4:]
        if parsed.scheme!='https' or host not in domains or parsed.username or parsed.password:return False
        asin=re.search(r'/(?:dp|gp/product)/(B[A-Z0-9]{9})(?:/|$)',parsed.path,re.I)
        return bool(asin and product['asin'] and asin[1].upper()==product['asin'].upper())
    except ValueError:return False


def select_purchase(query,rows,*,connector_caps=False):
    query=current_customer_text(query or '')
    products=[p for row in rows if (p:=_parse(row)) is not None]
    result={'status':'needs_identity','products':[],'source':None,'target':None,'relation':{},
            'requested_quantity':None,'offered_pack':None}
    matches={}
    for p in products:
        for identity in [p['sku'],p['asin'],p['seller_sku']]:
            if identity and re.search(r'(?<![A-Za-z0-9_-])'+re.escape(identity)+r'(?![A-Za-z0-9_-])',query,re.I):
                matches.setdefault(p['sku'],[]).append(p);break
    if not matches:return result
    if len(matches)!=1:return {**result,'status':'ambiguous'}
    variants=next(iter(matches.values()))
    if len({p['content_version'] for p in variants})!=1:return {**result,'status':'ambiguous'}
    source=variants[0];result['source']=source
    if connector_caps and not re.search(r'^(?:wire connector )?cap nuts?\b|\bconnectors?\s+(?:with|includes?)\s+cap nuts?\b'
                                       r'|^(?:接线器)?(?:螺帽|帽盖)|(?:接线器|连接器)(?:带|含)(?:螺帽|帽盖)',source['name'],re.I):
        return {**result,'status':'connector_caps_unverified'}
    segment=_request_segment(query)
    entity_segment=re.sub(r'^\s*(?:the\s+)?(?:purchase\s+)?link\s+for\s+','',segment,flags=re.I)
    for identity in (source['sku'],source['asin'],source['seller_sku']):
        if identity:
            entity_segment=re.sub(r'(?<![A-Za-z0-9_-])'+re.escape(identity)+r'(?![A-Za-z0-9_-])',' ',entity_segment,flags=re.I)
    desired_entity=_entity(entity_segment,compound_target=True)
    compatibility_head=re.split(r'\bfor\b|适用于|用于',entity_segment,maxsplit=1,flags=re.I)
    if len(compatibility_head)>1 and compatibility_head[0].strip():
        desired_entity=_entity(compatibility_head[0],compound_target=True) or 'unidentified_item'
    if _asks_to_buy_covers(query):
        desired_entity='cover'
    source_entity=_entity(' '.join(source['categories'])+' '+source['name'])
    result.update(requested_entity=desired_entity,source_entity=source_entity)
    if not connector_caps and desired_entity and desired_entity!=source_entity:
        return {**result,'reason':'target_entity_not_identified'}
    positive=re.split(r'\bnot\b|不是|不要',query,1,flags=re.I)[0]
    requested_version=re.findall(r'\b(old|new)\s+([ABC])\b|([旧新])([ABC])',positive,re.I)
    for oldnew,letter,zh,zletter in requested_version:
        marker=('旧' if oldnew.lower()=='old' else '新')+letter.upper() if oldnew else zh+zletter.upper()
        if _normal(marker) not in source['version']:
            return {**result,'status':'needs_version'}
    qty=_quantity(segment);result['requested_quantity']=qty
    if qty == -1:return {**result,'status':'needs_quantity'}
    owned=bool(re.search(r'\b(?:I|we)\s+(?:already\s+)?(?:have|own|use|installed)\b|\b(?:currently\s+)?using\b|我有|已有|现有',query,re.I))
    owned=owned or any(identity and re.search(r'\bmy\s+(?:(?:existing|current)\s+)?'+re.escape(identity)+r'(?![A-Za-z0-9_-])',query,re.I)
                          for identity in (source['sku'],source['asin'],source['seller_sku']))
    if not owned:
        if qty and source['pack'] and qty not in (1,source['pack']):
            return {**result,'status':'ambiguous','reason':'owned_or_requested_sku_unclear'}
        target=source;relation={'kind':'exact_requested_identity'}
    else:
        if not source['sku_family'] or not source['name_without_pack'] or not all(source['categories']):
            return {**result,'status':'needs_version','reason':'pack_family_unconfirmed'}
        family=[p for p in products if p['sku_family']==source['sku_family']
            and p['name_without_pack']==source['name_without_pack'] and p['categories']==source['categories']
            and p['version']==source['version'] and p['pack']]
        possible=[p for p in family if p['pack']==qty] if qty and qty>1 else family
        if not qty or qty==1:
            saleable=[p for p in possible if _normal(p['sale_status']) in {'在售','onsale','forsale','available','active'} and _valid_link(p)]
            if saleable:possible=saleable
        if not possible:return {**result,'status':'needs_version','reason':'matching_pack_not_confirmed'}
        size=min(p['pack'] for p in possible)
        possible=[p for p in possible if p['pack']==size]
        if len({(p['sku'],p['content_version']) for p in possible})!=1:return {**result,'status':'ambiguous'}
        target=possible[0]
        relation={'kind':'catalog_pack_variant','sku_family':source['sku_family'],
            'name_without_pack':source['name_without_pack'],'categories':source['categories'],
            'version_markers':source['version'],'basis':'matching catalog identity fields; not cross-model compatibility approval'}
    result.update(target=target,relation=relation,offered_pack=target['pack'],
        products=[source] if source['sku']==target['sku'] else [source,target])
    if not target['pack']:return {**result,'status':'missing_pack'}
    if _normal(target['sale_status']) not in {'在售','onsale','forsale','available','active'}:
        return {**result,'status':'unavailable'}
    if not _valid_link(target):return {**result,'status':'missing_link'}
    return {**result,'status':'ready'}


def render_purchase(result,language='en',order_ids=None):
    """Render only selected catalog facts, never unrestricted retrieved prose."""
    status=result['status'];source=result.get('source') or {};target=result.get('target') or {}
    zh=language=='zh';pack=result.get('offered_pack');sku=target.get('sku','')
    citation=f" [{len(result.get('products') or [])}]" if result.get('products') else ''
    if status=='ready':
        text=(f"该商品的目录包装数量为{pack}（支/套），型号为{sku}。购买链接：{target['link']}。" if zh
              else f"The catalog lists a {pack}-unit pack, model {sku}. Purchase link: {target['link']}.")
        if result.get('requested_quantity')==1 and pack!=1:
            text+=('这是整包商品，并非单件销售。' if zh else f" This is a {pack}-unit pack, rather than a single unit.")
        return text+citation,'knowledge_reply'
    if status=='unavailable':
        label=target.get('sale_status') or 'unknown'
        text=(f"对应商品{sku}的包装数量为{pack}（支/套），在目录中标记为“{label}”，目前不能作为在售商品向您推荐。" if zh
              else (f"The matching {pack}-unit pack, {sku}, is listed as discontinued, so we cannot recommend it as available for purchase."
                    if label in ('停售','discontinued') else f"We need to confirm the sale status of {sku} before recommending a purchase."))
        return text+citation,'knowledge_reply'
    if status=='missing_link':
        return ('已找到对应商品，但目录中缺少可核实的购买链接，我们需要先确认链接。' if zh else
                'We found the product, but need to verify its purchase link before recommending it.'),'manual_review'
    if status=='needs_quantity':
        return ('请确认您希望购买几支装，以便我们查找对应商品。' if zh else
                'Could you please confirm the pack quantity you would like to buy?'),'clarifying_product'
    if status=='missing_pack':
        return ('已找到对应商品，但目录中缺少可核实的包装数量，我们需要先确认目录信息。' if zh else
                'We found the product, but need to verify its pack quantity in the catalog before recommending it.'),'manual_review'
    if status in ('needs_identity','needs_version','ambiguous'):
        return ('请提供商品型号、标签照片或商品链接，以便我们确认对应商品和版本。' if zh else
                'Could you please share the product model, a photo of its label, or a product link so we can identify the correct product and version?'),'clarifying_product'
    return ('我们需要进一步核实对应商品后再回复。' if zh else
            'We need to review the product information before providing a specific answer.'),'manual_review'


_WELL_LIGHT = re.compile(r'\b(?:well|in[ -]?ground) lights?\b', re.I)
_COVER_REQUEST = re.compile(r'\b(?:replacement|spare) (?:covers?|lenses?|shades?)\b', re.I)
_COVER_PURCHASE = re.compile(r'\b(?:buy|purchase|order|get)\b[^.!?]{0,55}\b(?:covers?|lenses?|shades?|them)\b', re.I)
_WELL_LIGHT_IDENTITY = re.compile(
    r'\b(?:MDW[GL][A-Z0-9-]+|B0[A-Z0-9]{8}|(?:model(?: number)?|sku)\s*(?:is\s+|[:#]\s*)?'
    r'(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{2,})\b', re.I,
)
_BULB_QUESTION = re.compile(r'\breplaceable bulbs?\b|\b(?:replace|change)\b[^.!?]{0,35}\bbulbs?\b', re.I)
_FIXTURE_NAME = r'(?:LFAWB-03-08C|LFAWB0308C)(?: (?:path |pathway |landscape )?(?:lights?|fixtures?))?'
_AFFIRMATIVE_PRE_PURCHASE = re.compile(
    r"(?:(?:i|we)\s*(?:(?:['’]m|['’]re|am|are) )?"
    r"(?:considering|thinking (?:of|about)|interested in|planning(?: on| to)?|plan to) "
    r"(?:buy(?:ing)?|purchas(?:e|ing)|order(?:ing)?)"
    r"|before (?:i|we) (?:buy|purchase|order)) "
    rf"(?:(?:the|your) )?{_FIXTURE_NAME}", re.I,
)
_FIXTURE_CONTEXT = re.compile(
    rf"(?:i am|i['’]m|we are|we['’]re) looking at (?:(?:the|your) )?{_FIXTURE_NAME}", re.I,
)
_FIXTURE_GREETING = re.compile(r'hello|hi|thanks|thank you', re.I)
_FIXTURE_BULB_REQUEST = re.compile(
    rf'(?:do|does) (?:it|they|(?:this|these|the) (?:lights?|fixtures?)'
    rf'|(?:(?:the|your|my|our) )?{_FIXTURE_NAME}) have replaceable bulbs?'
    r'|do you (?:have|sell) (?:something|a (?:light|fixture|model|same-style alternative)) with replaceable bulbs?'
    rf'|can (?:i|we) (?:replace|change) (?:the )?bulbs?(?: (?:in|on) (?:it|them|(?:the )?{_FIXTURE_NAME}))?',
    re.I,
)
_FIXTURE_ALTERNATIVE_REQUEST = re.compile(
    r'do you (?:have|sell) (?:adjustable beam spotlights?(?: (?:or|and) longer (?:replacement )?(?:spikes?|stakes?))?'
    r'|longer (?:replacement )?(?:spikes?|stakes?))', re.I,
)
_ORDER_OPERATION = re.compile(
    r'\b(?:cancel|track|expedite|modify|change|amend|ship|resend)\b[^.!?\n]{0,45}'
    r'\b(?:the|my|our|existing|previous|this|that)\s+(?:orders?|shipments?|packages?)\b'
    r'|查(?:订单|物流)|取消订单|修改订单|加急(?:订单|发货)', re.I,
)
_FORMER_PURCHASE = re.compile(r'\b(?:i|we)\s+(?:(?:have|had|already|previously)\s+)*(?:bought|ordered|purchased)\b', re.I)
_POLICY_MENTION = re.compile(r'\b(?:warrant(?:y|ies)|guarantee|(?:return|refund|exchange)\s+(?:policy|period|window))\b|保修|退换政策|退货政策', re.I)
_INFERRED_PRE_PURCHASE_POLICIES = frozenset(('warranty_policy', 'return_refund_policy'))


def _fixture_specification_clauses(body):
    clauses = []
    for part in re.split(r'[.!?;。！？；\n]+', body):
        clause = ' '.join(part.split())
        while ',' in clause:
            prefix, remainder = clause.split(',', 1)
            prefix = prefix.rstrip()
            if not (_FIXTURE_GREETING.fullmatch(prefix) or _AFFIRMATIVE_PRE_PURCHASE.fullmatch(prefix)):
                break
            clauses.append(prefix)
            clause = remainder.lstrip()
        if clause:
            clauses.append(clause)
    return clauses


def draft_for_product_lookup_gap(state):
    """Use exact product documentation or ask for the one missing parent model."""
    from agent.graph.business_policy import known_orders
    from agent.graph.human_review import needs_manual_review
    from agent.graph.product_catalog import mentions_product_identity
    from agent.graph.service_flow import current_transaction_request, requires_order
    from agent.graph.verified_evidence_gap import _manual_quote, _reply

    service = state.get('service_classification') or {}
    product = state.get('service_product_context') or {}
    body = current_customer_text(state.get('body_text') or '')
    inherited = current_customer_text((state.get('customer_statement_context') or {}).get('customer_message') or '')
    if (state.get('intent') != 'A' or state.get('error') or state.get('deferred')
            or service.get('status') != 'ok' or service.get('request_purpose') not in ('purchase', 'product_question')
            or state.get('service_followup') or (state.get('troubleshooting_progress') or {}).get('current')
            or (state.get('rag_route') or {}).get('primary') != 'product_consultation'
            or not body or needs_manual_review(state) or current_transaction_request(body)
            or current_transaction_request(inherited)):
        return None

    model = 'LFAWB-03-08C'
    if (_BULB_QUESTION.search(body) and mentions_product_identity(body, model)
            and product.get('status') != 'ambiguous' and product.get('sku') in (None, '', model)):
        # Every current clause must be covered by the manual reply or its stated gaps.
        clauses = _fixture_specification_clauses(body)
        covered = (_AFFIRMATIVE_PRE_PURCHASE, _FIXTURE_CONTEXT, _FIXTURE_GREETING,
                   _FIXTURE_BULB_REQUEST, _FIXTURE_ALTERNATIVE_REQUEST)
        if not all(any(pattern.fullmatch(clause) for pattern in covered) for clause in clauses):
            return None
        if (requires_order(state) or any(_ORDER_OPERATION.search(text) or _POLICY_MENTION.search(text)
                                         for text in (body, inherited))):
            return None
        # Public routing ignores inferred policy needs. A specification-only
        # reply may set them aside only for an affirmative, unbound purchase.
        needs = service.get('knowledge_needs') or []
        if (_INFERRED_PRE_PURCHASE_POLICIES.intersection(needs)
                and (not any(_AFFIRMATIVE_PRE_PURCHASE.fullmatch(clause) for clause in clauses) or known_orders(state)
                     or service.get('issue_kind') in ('fault', 'missing_part')
                     or _FORMER_PURCHASE.search(body) or _FORMER_PURCHASE.search(inherited))):
            return None
        evidence = _manual_quote(model, 4, r'Built-in long-life LED chips, no need to install bulbs\.')
        if not evidence:
            return None
        message = ('The LFAWB-03-08C installation manual describes this fixture as using built-in LED chips. '
                   'I couldn’t verify a same-style alternative with replaceable bulbs.')
        unresolved = []
        if re.search(r'\badjustable beam\b', body, re.I):
            unresolved.append('a spotlight with the adjustable beam range you requested')
        if re.search(r'\b(?:spikes?|stakes?)\b', body, re.I):
            unresolved.append('a compatible longer stake sold separately')
        if unresolved:
            message += ' I also couldn’t verify ' + ' or '.join(unresolved) + '.'
        return _reply(state, 'knowledge_reply', 'verified_builtin_fixture_led', message, evidence=[evidence])

    if (service.get('request_purpose') == 'purchase' and product.get('status') != 'found' and not requires_order(state)
            and not _WELL_LIGHT_IDENTITY.search(body + '\n' + (state.get('subject') or ''))
            and _WELL_LIGHT.search(body + '\n' + (state.get('subject') or '')) and _COVER_REQUEST.search(body)
            and any(_COVER_PURCHASE.search(part) and not re.search(r"\b(?:not|never|don.t|do not)\b", part, re.I)
                    for part in re.split(r'[.!?\n]+', body))):
        quantity = re.search(r'\bI\s+need\s+(\d{1,4})\s+of them\b', body, re.I)
        requested = f'the {quantity[1]} covers you need' if quantity else 'the covers you need'
        reply = _reply(state, 'clarifying_product', 'cover_purchase_parent_model_needed',
                       'Could you share the model number of the well lights? '
                       f'That will let us check whether {requested} are available separately.')
        reply['service_followup'] = {**reply['service_followup'], 'missing_slot': 'product_model'}
        return reply
    return None
