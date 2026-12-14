"""One retrieval identity, without inferring a bill of materials from kit names."""
import re
from .candidate_evaluation import power_values


def reported_component(query):
    from .template_applicability import observed_facts
    if 'partial_light_failure' in observed_facts(query):return 'light'
    if re.search(r'transformer|变压器',query,re.I):return 'transformer'
    if re.search(r'\btimers?\b|控制器',query,re.I) and re.search(r'power|output|photo.?cell|电源|输出',query,re.I):return 'controller'
    if re.search(r'\blights?\b|灯具',query,re.I):return 'light'
    return None


def reported_power(query,subject='transformer'):
    if subject not in ('transformer','controller'):return None
    unit=r'(\d+(?:\.\d+)?)\s*(?:watts?\b|W\b|瓦)'
    patterns=[unit+r'\s*(?:[\w-]+\s+){0,2}(?:transformer|变压器)',
              r'(?:transformer|变压器)\s*(?:(?:is|rated|at|of|power|rated at)\s+)?'+unit]
    values=set()
    for clause in re.split(r'[.!?。！？\n]',query or ''):
        if re.search(r'\bif\b|not a|不是',clause,re.I):continue
        for pattern in patterns:values.update(float(v) for v in re.findall(pattern,clause,re.I))
    return next(iter(values)) if len(values)==1 else None


def kit_wide_outage(query):
    from .symptom_normalization import normalize_symptoms
    from .template_applicability import observed_facts

    symptoms = normalize_symptoms(query)
    if symptoms['resolved_observations'] or 'partial_light_failure' in observed_facts(query):
        return False
    explicit = re.search(
        r"\b(?:all|both)\b.{0,25}\b(?:lights?|lamps?)\b.{0,15}(?:do not|don.t|will not|won.t|not working|stopped working)"
        r"|\bnone of (?:them|(?:the |my )?(?:lights?|lamps?))\b.{0,15}(?:turn on|come on|work)"
        r"|\b(?:(?:entire|whole)\s+)?system\b\s+(?:has\s+)?(?:stopped working|failed)", query, re.I)
    described_system = ('lights_off' in symptoms['tags']
                        and re.search(r'\b(?:my|our|the) (?:lighting )?system\b', query, re.I)
                        and re.search(r"\bit\s+(?:now\s+)?(?:has\s+)?stopped working\b", query, re.I))
    return bool(explicit or described_system)


def resolve_identity(query,product=None):
    product=product or {}
    product={**(product.get('product') or {}),**product}
    result={'level':'GENERIC','sku':'','model':'','parent_sku':None,'child_skus':[],
        'components':[],'component_type':None,'product_family':None,'specs':dict(product.get('specs') or {}),
        'evidence':[],'missing_items':[],'fault_confirmed':False}
    component=reported_component(query)
    result['component_type']=component
    components=[c for c in product.get('components',[]) if c.get('verified') is True and c.get('sku')]
    result['components']=components
    result['child_skus']=[c['sku'] for c in components]
    bundle=bool(components or product.get('is_bundle') or re.match(r'^(?:KT|KIT)',product.get('sku',''),re.I))
    if bundle:
        result['parent_sku']=product.get('sku')
        result['parent_specs']=result['specs']
        result['parent_model']=product.get('model')
        result['specs']={}
        # A system-wide outage may include the verified supply as a candidate;
        # it does not confirm the supply is the root cause.
        if component in (None, 'light') and kit_wide_outage(query):
            if len([c for c in components if c.get('component_type')=='transformer'])==1:
                component='transformer';result['component_type']=component
        matched=[c for c in components if c.get('component_type')==component]
        if len(matched)==1:
            result.update(sku=matched[0]['sku'],specs=dict(matched[0].get('specs') or {}))
            result['model']=matched[0].get('model') or ''
            result['evidence'].append({'source':'verified_parent_component',
                                       'relationship':matched[0].get('relationship','contains'),
                                       'reference':matched[0].get('source')})
        else:result['missing_items'].append('component_sku')
    else:result['sku']=product.get('sku') or ''
    model=re.search(r'\bLVT[-‐‑–—]M[HT][A-Z0-9]*(?:[-‐‑–—][A-Z0-9]+)*\b',query,re.I)
    if model:result['model']=re.sub('[‐‑–—]','-',model[0]).upper()
    elif product.get('model') and not bundle:result['model']=str(product['model']).upper()
    if result['sku']:result['level']='EXACT_SKU'
    elif result['model']:result['level']='MODEL_MATCH'
    elif component:result['level']='PRODUCT_FAMILY'
    result['product_family']=product.get('product_family') or component
    powers=power_values(result['sku'])
    if len(powers)==1:result['specs'].setdefault('power_w',powers[0])
    if not result['sku'] and not bundle:
        power=reported_power(query)
        if power is not None:
            result['specs'].setdefault('power_w',power)
            result['evidence'].append({'source':'customer_reported_power','power_w':power})
    if not result['sku']:result['missing_items']=list(dict.fromkeys(result['missing_items']+['exact_sku']))
    return result
