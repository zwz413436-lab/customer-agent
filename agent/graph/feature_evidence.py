"""Explicit, product-scoped feature facts. A missing feature is always unknown."""
import json
import re

_DIMMING=re.compile(r'\bdimm(?:able|ing|ers?|ed)\b|\b(?:can|cannot|can.t)\s+(?:be\s+)?dim\b|调光',re.I)
_SKU=re.compile(r'(?<![A-Z0-9])LVT[-_][A-Z0-9]+(?:[-_][A-Z0-9]+)*(?![A-Z0-9_-])',re.I)
_WATTS=re.compile(r'(?<![A-Z0-9])(\d+(?:\.\d+)?)\s*W(?![A-Z0-9])',re.I)
_NO=re.compile(r'\b(?:not|isn[\'’]t)\s+dimmable\b|\b(?:(?:does|do)\s+not|doesn[\'’]t|don[\'’]t)\s+support\s+dimming\b|\bno\s+dimming\b|'
               r'\b(?:cannot|can[\'’]t)\s+be\s+dimmed\b|\bdimm(?:able|ing)\s*[:|=]\s*(?:no|false|unsupported)\b|'
               r'不支持调光|不可调光|不能调光|无法调光|调光\s*[:：|]\s*否',re.I)
_YES=re.compile(r'\bdimm(?:able|ing)\s*[:|=]\s*(?:yes|true|supported)\b|\bsupports?\s+dimming\b|'
                r'\bis\s+dimmable\b|支持调光|可调光|调光\s*[:：|]\s*是',re.I)
_UNCERTAIN=re.compile(r'\b(?:whether|unknown|unconfirmed|not (?:yet )?(?:verified|confirmed|specified)|may|might)\b|'
                      r'待核实|尚未确认|无法确认|未知|未说明|是否',re.I)
_NEUTRAL_REPLY=re.compile(r'\b(?:need to|must|will)\s+(?:verify|confirm|check)\s+(?:whether|if)|'
                          r'\b(?:cannot|can.t|do not|don.t|does not|doesn.t)\s+(?:yet\s+)?(?:confirm|know|establish)|'
                          r'\b(?:does not|doesn.t)\s+(?:yet\s+)?confirm|\bnot (?:yet )?confirmed\b|'
                          r'\b(?:have|has)\s+no\s+(?:verified\s+)?(?:information|evidence|confirmation)\b|'
                          r'尚需核实|需要核实|无法确认|尚未确认|未能确认',re.I)
_CATALOG_CLAIM=re.compile(r'\bwe\s+(?:do not|don.t|don’t)\s+(?:offer|have|sell)|\bwe\s+(?:have|offer|sell)\s+no\b|\bnone of our\b|'
                        r'\b(?:all|any|every)\s+(?:of our\s+)?(?:models?|transformers?|products?)\b|'
                        r'\bour\s+(?:entire\s+)?(?:range|catalog|product line)\b|我们所有|全系列|全部产品',re.I)


def _identities(text):
    text=str(text or '')
    identities={re.sub(r'[^A-Z0-9]','',v.upper()) for v in _SKU.findall(text)}
    identities.update('W'+str(float(v)) for v in _WATTS.findall(text))
    return identities


def _facts(evidence):
    facts=[]
    for index,entry in enumerate(evidence,1):
        if (entry.get('source_available') is False or entry.get('current_version_valid') is False
                or entry.get('scope_status') not in (None,'verified','source_verified')
                or entry.get('authority') in ('historical_case','reference_material_unverified')
                or entry.get('source_type')=='email'):
            continue
        identity=entry.get('canonical_id') or ''
        scoped=_identities(identity)
        quote=entry.get('supported_quote') or ''
        if not scoped:
            named=set(_SKU.findall(quote))
            if len(named)==1:scoped=_identities(next(iter(named)))
        lines=re.split(r'[\n。]+',quote)
        try:
            parsed=json.loads(quote)
            if isinstance(parsed,dict):
                fields=[f'{key}: {value}' for key,value in parsed.items()
                        if str(key).strip().lower() in ('dimmable','dimming','调光')]
                if fields:lines=fields
        except (ValueError,TypeError):pass
        for line in lines:
            if not _DIMMING.search(line) or _UNCERTAIN.search(line):continue
            if re.match(r'\s*if\b',line,re.I):continue
            named_line=_identities(line)
            if named_line and scoped and not named_line<=scoped:continue
            value=False if _NO.search(line) else True if _YES.search(line) else None
            if value is None:continue
            condition=re.search(r'\b(?:only with|only when|only if|provided that|requires)\b.*|(?:仅在|仅限|必须|需要).*',line,re.I)
            facts.append({'value':value,'identities':sorted(scoped),'quote':line.strip(),
                'condition':condition[0].strip().rstrip('.。') if condition else '',
                'citation_number':entry.get('citation_number',index),
                'catalog_scope':entry.get('catalog_complete') is True
                    and entry.get('scope_status')=='verified' and entry.get('scope')=='entire_catalog'})
    return facts


def dimming_coverage(question,evidence):
    question=question or ''
    feature_question=re.search(r'\bdimmable\b|\bdimmers?\b|\bsupport\w*\b.{0,35}\bdimming\b|'
        r'\bdimming\b.{0,30}\b(?:support|function|capabil\w*|possible|available)\b|'
        r'\bcan\b.{0,25}\bdim\b|(?:是否|能否|可以|支持|可).{0,12}调光|调光功能',question,re.I)
    if not feature_question:
        return {'status':'not_applicable','facts':[],'requested_products':[],'missing_products':[]}
    requested=_identities(question)
    facts=_facts(evidence)
    covered={identity for fact in facts for identity in fact['identities']}
    missing=requested-covered
    ready=bool(facts) and not missing and (bool(requested) or any(f['catalog_scope'] for f in facts))
    return {'status':'supported' if ready else 'unknown','facts':facts,
            'requested_products':sorted(requested),'missing_products':sorted(missing)}


def validate_dimming_claims(draft,evidence):
    problems=[]
    all_identities=_identities(draft)
    facts=_facts(evidence)
    for clause in re.split(r'(?<=[.!?。！？])\s+|\n|\b(?:but|however)\b|,\s*yet\b|[;；]|但是|然而|不过',draft or '',flags=re.I):
        if not _DIMMING.search(clause):continue
        if _NEUTRAL_REPLY.search(clause) or clause.strip().endswith('?'):continue
        refs={int(v) for v in re.findall(r'\[(\d+)\]',clause)}
        # Unnumbered drafts retain the existing model grounding review. Still
        # reject absent, contradictory or out-of-scope feature facts here.
        supported=[f for f in facts if f['citation_number'] in refs] if refs else facts
        if not supported:
            problems.append({'claim':clause.strip(),'reason':'no_explicit_dimming_fact'});continue
        if _CATALOG_CLAIM.search(clause) and not any(f['catalog_scope'] for f in supported):
            problems.append({'claim':clause.strip(),'reason':'catalog_scope_unverified'});continue
        targets=_identities(clause) or all_identities
        covered={identity for fact in supported for identity in fact['identities']}
        if targets and not targets<=covered:
            problems.append({'claim':clause.strip(),'reason':'product_scope_not_covered'});continue
        negative=bool(_NO.search(clause) or re.search(r'do not (?:have|offer|sell)|don.t (?:have|offer|sell)|have no|都不',clause,re.I))
        desired=not negative
        relevant=[[f for f in supported if identity in f['identities']] for identity in targets] if targets else [supported]
        if any({f['value'] for f in group}!={desired} for group in relevant):
            problems.append({'claim':clause.strip(),'reason':'feature_value_contradiction'})
            continue
        normalized=lambda text:re.sub(r'\s+',' ',text.lower()).strip()
        if any(f['condition'] and normalized(f['condition']) not in normalized(clause)
               for group in relevant for f in group):
            problems.append({'claim':clause.strip(),'reason':'feature_condition_missing'})
    return {'status':'unsupported' if problems else 'ok','unsupported_claims':problems}
