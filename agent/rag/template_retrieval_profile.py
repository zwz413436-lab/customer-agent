"""Versioned search descriptions from approved source scope; never new instructions."""
import hashlib
import re

VERSION='template-applicability-profile-v1'


def build_profile(row):
    constraints=row.get('template_constraints') or {}
    excerpt=row.get('technical_excerpt') or row.get('reply') or ''
    source=row.get('source_reply') or row.get('original_text') or excerpt
    allowed=not constraints.get('reference_only') and bool(excerpt.strip())
    problems=[];basis=[]
    contexts=constraints.get('required_reported_context') or []
    family=row.get('source_product_family') or ''
    if allowed and (family=='transformer' or 'transformer_fault' in contexts):
        problems.append('Customer reports a transformer not working, stopped working, or malfunctioning. Technical transformer troubleshooting.')
        basis.append('source_product_family / approved required_reported_context')
    elif allowed and family=='low_voltage_light':
        problems.append('Customer reports low voltage landscape lights not working. Ask for the affected light and reported condition.')
        basis.append('source_product_family')
    if allowed and row.get('information_request'):
        if constraints.get('missing_order_required'):
            problems.append('Product problem or purchase support; order number is missing and purchase/product identification is needed.')
            basis.append('missing_order_required / information_request')
        elif re.search(r'photos?|pictures?|video',excerpt,re.I):
            problems.append('Need customer photos or video to understand the reported product problem.')
            basis.append('technical_excerpt information request')
    if allowed:
        from .symptom_normalization import normalize_symptoms,expanded_queries
        # Quoted source conditions supply indexing vocabulary, not customer facts.
        tags=normalize_symptoms(excerpt)['tags']
        if tags:problems.extend(expanded_queries(excerpt)[1:]);basis.append('technical_excerpt symptom wording')
    text='\n'.join([*dict.fromkeys(problems),str(row.get('title') or ''),excerpt if allowed else ''])
    return {'version':VERSION,'search_text':text[:8000],'problem_descriptions':list(dict.fromkeys(problems)),
            'source_basis':basis or ['source_title / source_excerpt'],
            'source_sha256':hashlib.sha256(source.encode()).hexdigest(),
            'technical_retrieval_eligible':allowed,'scope_expansion_authorized':False}
