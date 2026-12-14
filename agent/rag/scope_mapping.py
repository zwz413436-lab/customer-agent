"""Conservative, hash-bound scope proposals; no database writes or approvals."""
import copy
import hashlib
import json
import re
from collections import Counter,defaultdict
from pathlib import Path


def _name(value):
    value=re.sub(r'(?:[—_-]?(?:产品推广档案|产品档案))$','',value)
    return re.sub(r'[\W_]+','',value).lower()


def _identity_hash(chunk):
    meta=chunk.get('metadata') or {}
    identity={'source':chunk.get('source'),'doc_id':str(chunk.get('doc_id') or '').replace('\\','/'),
              'file':str(meta.get('file') or '').replace('\\','/'),
              **{key:str(meta.get(key) or '') for key in ('strategy','row_label','sheet','row')}}
    return hashlib.sha256(json.dumps(identity,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def build_manifest(chunks,products,confirmed_bindings=()):
    master={p['sku']:p for p in products}
    bindings={}
    for binding in confirmed_bindings:
        file=str(binding['file']).replace('\\','/')
        if (binding.get('sku') not in master or binding.get('confirmed_by')!='user'
                or not binding.get('confirmed_on') or file in bindings):
            raise ValueError('invalid_or_duplicate_confirmed_binding')
        bindings[file]=binding
    asins=defaultdict(set);names=defaultdict(set)
    for p in products:
        if p.get('asin'):asins[p['asin'].upper()].add(p['sku'])
        for key in ['name_zh','name_en']:
            if p.get(key):names[_name(p[key])].add(p['sku'])
    entries=[]
    for chunk in chunks:
        text=chunk.get('text') or '';meta=chunk.get('metadata') or {}
        file=str(meta.get('file') or chunk.get('doc_id') or '').replace('\\','/')
        stem=Path(file).stem
        row={'milvus_id':str(chunk['milvus_id']),'doc_id':chunk.get('doc_id'),
             'source':chunk.get('source'),'file':file,'scope_status':'unmapped','sku_list':[],
             'candidate_skus':[],'reasons':[],'proof':[],
             'identity_sha256':_identity_hash(chunk),
             'content_sha256':hashlib.sha256(text.encode()).hexdigest()}
        if chunk.get('source')=='email':row['scope_status']='historical_only'
        elif chunk.get('is_active') is False or meta.get('is_active') is False or meta.get('quality_flag') in ('bad','suspect') or chunk.get('quality_flag') in ('bad','suspect'):
            row['scope_status']='inactive'
        else:
            named=names.get(_name(stem),set())
            row['candidate_skus']=sorted(named)
            catalog=chunk.get('source')=='xlsx' and meta.get('strategy')=='product_table'
            product_doc=chunk.get('source')=='faq' and '/产品/产品档案/' in '/'+file
            declared=set();unknown=False
            if product_doc and file in bindings:
                binding=bindings[file];declared.add(binding['sku'])
                row['proof'].append({'kind':'user_confirmed_document_identity','value':binding['sku'],
                                     'confirmed_on':binding['confirmed_on'],'scope':'identity_only'})
            if catalog:
                label=str(meta.get('row_label') or '')
                heading=re.search(r'^# Product:\s*([^\r\n]+)',text,re.M)
                if label in master and heading and heading[1].strip()==label:
                    declared.add(label);row['proof'].append({'kind':'catalog_internal_sku','value':label,'row':meta.get('row')})
                elif label or heading:
                    unknown=True;row['reasons'].append('identity_conflict')
            if product_doc or catalog:
                labels=re.findall(r'^\s*\|\s*(?:Internal SKU|内部SKU)\s*\|\s*([^|\r\n]+)\s*\|',text,re.I|re.M)
                for label in labels:
                    label=label.strip()
                    if label in master:
                        declared.add(label);row['proof'].append({'kind':'explicit_internal_sku','value':label})
                    else:unknown=True
                for asin in re.findall(r'^\s*\|\s*ASIN\s*\|\s*(B[A-Z0-9]{9})\s*\|',text,re.I|re.M):
                    found=asins.get(asin.upper(),set())
                    if len(found)==1:
                        declared.update(found);row['proof'].append({'kind':'unique_explicit_asin','value':asin.upper()})
                    else:unknown=True;row['reasons'].append('unknown_or_ambiguous_asin')
            if len(declared)>1 or (named and declared and not declared.issubset(named)):
                unknown=True;row['reasons'].append('identity_conflict')
            if declared and not unknown:
                row.update(scope_status='source_verified',sku_list=sorted(declared))
            elif unknown or named:
                row['scope_status']='candidate'
                row['candidate_skus']=sorted(named|declared)
                if not unknown:row['reasons'].append('name_only')
            else:row['reasons'].append('no_explicit_product_scope')
        entries.append(row)
    entries.sort(key=lambda r:r['milvus_id'])
    version=hashlib.sha256(json.dumps(entries,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return {'version':version,'mode':'read_only_proposal','automatic_content_approval':False,
            'counts':dict(Counter(r['scope_status'] for r in entries)),'entries':entries}


def overlay_scope(hit,manifest,sku):
    """Explicit isolated overlay: reject changed text, wrong SKU or stale source."""
    entry=next((e for e in manifest['entries'] if e['milvus_id']==str(hit.get('milvus_id'))),None)
    meta=hit.get('metadata') or {}
    existing=meta.get('sku_list')
    conflict=bool(existing) and (not isinstance(existing,list) or set(existing)!=set(entry['sku_list'] if entry else []))
    if (not entry or entry['scope_status']!='source_verified' or sku not in entry['sku_list']
            or entry.get('identity_sha256')!=_identity_hash(hit)
            or conflict or meta.get('scope')=='general'
            or entry['source']!=hit.get('source')
            or entry['content_sha256']!=hashlib.sha256((hit.get('text') or '').encode()).hexdigest()
            or hit.get('is_active') is False or meta.get('is_active') is False
            or hit.get('quality_flag') in ('bad','suspect')
            or meta.get('quality_flag') in ('bad','suspect')):
        return None
    result=copy.deepcopy(hit)
    result['metadata']={**meta,'sku_list':entry['sku_list'],'scope':'sku',
                        'scope_mapping_version':manifest['version']}
    return result
