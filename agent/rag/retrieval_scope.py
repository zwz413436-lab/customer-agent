"""Shared fail-closed constraints for dense and PostgreSQL recall."""

import json


_ARCHIVE_SQL = """(strpos(replace(coalesce(nullif(metadata->>'file',''),doc_id),chr(92),'/'),'/产品档案/')>0
    OR coalesce(metadata->>'strategy','')='product_table')"""


def product_archive_doc_ids():
    from .pg_store import get_conn

    with get_conn() as conn:
        with conn.cursor() as cursor:
            cursor.execute(f'SELECT DISTINCT doc_id FROM public.rag_chunks WHERE {_ARCHIVE_SQL}')
            return sorted(row[0] for row in cursor.fetchall())


def empty_scope(doc_ids, ids):
    return doc_ids == [] or ids == []


def milvus_scope(doc_ids=None, ids=None, knowledge_pool=None):
    expressions = []
    if doc_ids is None:
        expressions.append('not (doc_id like "manual:%")')
    else:
        expressions.extend(['doc_id in ' + json.dumps(list(doc_ids)), 'is_active == true'])
    if ids is not None:
        if any(not isinstance(i, int) or isinstance(i, bool) or i < 0 for i in ids):
            raise ValueError('physical Milvus IDs must be integers')
        expressions.append('id in ' + json.dumps(list(ids)))
    if knowledge_pool == 'products':
        expressions.append('(source == "faq" or (source == "xlsx" and not (doc_id like "issue:%")))')
        expressions.append('is_active == true')
    elif knowledge_pool == 'issues':
        expressions.extend(['source == "xlsx"', 'doc_id like "issue:%"', 'is_active == true'])
    elif knowledge_pool == 'general':
        expressions.extend(['(source == "faq" or source == "xlsx")','is_active == true'])
    elif knowledge_pool is not None:
        raise ValueError('unknown knowledge pool')
    return expressions


def sql_scope(args, doc_ids=None, ids=None, knowledge_pool=None):
    from agent.app.config import get_settings

    sql = ''
    if doc_ids is None:
        sql += " AND doc_id NOT LIKE 'manual:%%'"
    else:
        sql += ' AND doc_id = ANY(%s) AND is_active=TRUE'
        args.append(list(doc_ids))
    if ids is not None:
        sql += ' AND milvus_id = ANY(%s)'
        args.append(list(ids))
    if knowledge_pool == 'products':
        sql += " AND (source='faq' OR (source='xlsx' AND doc_id NOT LIKE 'issue:%%')) AND is_active=TRUE"
    elif knowledge_pool == 'issues':
        sql += " AND source='xlsx' AND doc_id LIKE 'issue:%%' AND is_active=TRUE"
    elif knowledge_pool == 'general':
        sql += " AND source IN ('faq','xlsx') AND is_active=TRUE AND metadata->>'scope'='general'"
        sql += " AND metadata->>'review_status' IN ('approved','user_approved')"
        sql += " AND COALESCE(metadata->'sku_list','[]'::jsonb) IN ('[]'::jsonb,'null'::jsonb)"
    elif knowledge_pool is not None:
        raise ValueError('unknown knowledge pool')
    if not get_settings().rag_product_archive_enabled:
        sql += f' AND NOT {_ARCHIVE_SQL}'
    return sql


def issue_ids_for_sku(sku):
    """Constrain BOTH recalls before Top-K using authoritative PostgreSQL SKU scopes."""
    if not sku:
        return []
    from .pg_store import get_conn
    with get_conn() as conn:
        cur = conn.cursor()
        cur.execute('''SELECT milvus_id FROM public.rag_chunks
            WHERE source='xlsx' AND doc_id LIKE 'issue:%%' AND is_active=TRUE
              AND quality_flag NOT IN ('bad','suspect')
              AND metadata->>'review_status'='approved'
              AND metadata->>'scope_status'='source_verified'
              AND (metadata->'sku_list') ? %s''', (sku,))
        return [int(row[0]) for row in cur.fetchall()]


def general_ids():
    """Authoritative physical scope; missing SKU never opens arbitrary product rows."""
    from .pg_store import get_conn
    with get_conn() as conn:
        cur=conn.cursor()
        cur.execute('''SELECT milvus_id FROM public.rag_chunks
            WHERE source IN ('faq','xlsx') AND is_active=TRUE
              AND COALESCE(quality_flag,'ok') NOT IN ('bad','suspect')
              AND metadata->>'scope'='general'
              AND metadata->>'review_status' IN ('approved','user_approved')
              AND COALESCE(metadata->'sku_list','[]'::jsonb) IN ('[]'::jsonb,'null'::jsonb)''')
        return [int(row[0]) for row in cur.fetchall()]
