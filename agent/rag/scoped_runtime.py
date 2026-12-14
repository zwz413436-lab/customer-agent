"""Opt-in immutable mapping: exact SKU candidate pool, then existing reranker."""
import hashlib
import json
import math
from pathlib import Path
from .scope_mapping import overlay_scope


def load_manifest(path):
    path=Path(path)
    if path.stat().st_size>20*1024*1024:raise ValueError('scope_manifest_too_large')
    manifest=json.loads(path.read_text(encoding='utf-8'))
    entries=manifest['entries']
    digest=hashlib.sha256(json.dumps(entries,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    if digest!=manifest.get('version') or manifest.get('automatic_content_approval') is not False:
        raise ValueError('scope_manifest_invalid')
    for entry in entries:
        if entry['scope_status']!='source_verified':continue
        if (entry['source'] not in ('faq','xlsx') or not str(entry['milvus_id']).isdigit()
                or not 0<int(entry['milvus_id'])<2**63
                or not isinstance(entry.get('sku_list'),list) or not entry['sku_list']
                or any(not isinstance(s,str) or not s for s in entry['sku_list'])
                or any(len(entry.get(k,''))!=64 for k in ('content_sha256','identity_sha256'))):
            raise ValueError('scope_manifest_entry_invalid')
    return manifest


def _fetch(ids):
    from .pg_store import get_conn
    with get_conn() as conn:
        cur=conn.cursor()
        cur.execute('''SELECT milvus_id,doc_id,source,text,metadata,is_active,quality_flag
            FROM rag_chunks WHERE milvus_id=ANY(%s) AND is_active=TRUE
              AND quality_flag NOT IN ('bad','suspect') AND source IN ('faq','xlsx')''',([int(v) for v in ids],))
        return [dict(zip(('milvus_id','doc_id','source','text','metadata','is_active','quality_flag'),r)) for r in cur.fetchall()]


def _rank(query,hits):
    from .reranker import get_reranker
    return get_reranker().rerank(query,[h['text'] for h in hits],top_k=None)


def retrieve_scoped(query,sku,manifest,fetch=None,rank=None,top_k=3):
    ids=[e['milvus_id'] for e in manifest['entries'] if e['scope_status']=='source_verified' and sku in e['sku_list']]
    if not ids:return [],False
    if len(ids)>128:raise ValueError('scope_candidate_pool_too_large')
    raw=[];mapped=[]
    for hit in (fetch or _fetch)(ids):
        value=overlay_scope(hit,manifest,sku)
        if value is not None:raw.append(hit);mapped.append(value)
    if not raw:return [],False
    scores=(rank or _rank)(query,raw)
    out=[];per_doc={}
    for index,score in scores:
        if not isinstance(index,int) or index<0 or index>=len(mapped) or not math.isfinite(float(score)):continue
        hit=mapped[index];key=hit.get('doc_id') or str(hit['milvus_id'])
        if per_doc.get(key,0)>=2:continue
        per_doc[key]=per_doc.get(key,0)+1
        out.append({**hit,'score':float(score)})
        if len(out)>=top_k:break
    return out,bool(out and max(h['score'] for h in out)>=.5)
