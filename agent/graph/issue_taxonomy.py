"""Resolve a persisted issue's taxonomy without repeating semantic matching."""

import re
import hashlib


def _digest(values):
    return hashlib.sha256('\0'.join(str(v) if v is not None else '' for v in values).encode()).hexdigest()


def reference_hash(ref):
    return _digest([ref['issue_type'],ref['full_text'],ref['source_file']])


def taxonomy_hash(parent,child):
    return _digest([parent['code'],parent['label_zh'],parent['source_sheet'],parent['source_row'],
                    child['code'],child['parent_code'],child['label_zh'],child['source_sheet'],child['source_row']])


def build_issue_taxonomy_map(db):
    """Explicit migration/seed step; never called by a customer request."""
    report={'mapped':0,'unmapped':[]}
    for ref in db.execute("SELECT * FROM product_issue_reference WHERE active=1 AND scope_status='source_verified'").fetchall():
        f=_fields(ref['full_text']);sheet=f.get('原sheet','');row=f.get('原行号','')
        candidates=[];method='source_coordinate_parent'
        if sheet and re.fullmatch(r'[1-9]\d*',row):
            children=db.execute('SELECT * FROM problem_taxonomy WHERE active=1 AND level=2 AND source_sheet=? AND source_row=?',(sheet,int(row))).fetchall()
            for child in children:
                parent=db.execute('SELECT * FROM problem_taxonomy WHERE active=1 AND level=1 AND code=? AND label_zh=?',
                    (child['parent_code'],sheet+'-'+ref['issue_type'])).fetchone()
                if parent and child['label_zh'].startswith(parent['label_zh']+'-'):candidates.append((parent,child))
            if not children:
                # The legacy seed deduplicated identical labels and truncated others.
                # Build identity from the authoritative source record, once, offline.
                parents=db.execute('SELECT * FROM problem_taxonomy WHERE active=1 AND level=1 AND label_zh=?',(sheet+'-'+ref['issue_type'],)).fetchall()
                if len(parents)==1 and f.get('问题详情'):
                    parent=parents[0];label=parent['label_zh']+'-'+f['问题详情']
                    matches=db.execute('SELECT * FROM problem_taxonomy WHERE active=1 AND level=2 AND parent_code=? AND label_zh=?',(parent['code'],label)).fetchall()
                    if len(matches)==1:
                        candidates=[(parent,matches[0])];method='source_exact_parent'
                    elif not matches:
                        code=parent['code']+'.record_'+hashlib.sha256(ref['record_id'].encode()).hexdigest()[:16]
                        old_child=db.execute('SELECT * FROM problem_taxonomy WHERE code=?',(code,)).fetchone()
                        if not old_child:
                            db.execute('''INSERT INTO problem_taxonomy(level,parent_code,code,label_zh,label_en,source_sheet,source_row,product_series)
                                VALUES(2,?,?,?,'',?,?,?)''',(parent['code'],code,label,sheet,int(row),f.get('所属系列','')))
                            old_child=db.execute('SELECT * FROM problem_taxonomy WHERE code=?',(code,)).fetchone()
                        if old_child['active'] and old_child['label_zh']==label:
                            candidates=[(parent,old_child)];method='source_record_created'
        if len(candidates)!=1:
            report['unmapped'].append(ref['record_id']);continue
        parent,child=candidates[0]
        values=(ref['record_id'],ref['version'],parent['code'],child['code'],reference_hash(ref),taxonomy_hash(parent,child),method)
        old=db.execute('SELECT * FROM product_issue_taxonomy WHERE record_id=? AND record_version=?',values[:2]).fetchone()
        if old and (old['reference_hash']!=values[4] or old['taxonomy_hash']!=values[5]):
            report['unmapped'].append(ref['record_id']);continue
        db.execute('INSERT OR IGNORE INTO product_issue_taxonomy VALUES(?,?,?,?,?,?,?)',values)
        report['mapped']+=1
    return report


def _fields(text):
    keys=('记录ID','产品域','一级分类','二级分类','所属系列','适用SKU列表','SKU范围原文',
          '问题类型','问题详情','处理措施（完整原文）','故障排除对应的回复','处理渠道','待确认事项','原sheet','原行号')
    result={}
    key=None
    for line in (text or '').splitlines():
        found=next((k for k in keys if line.startswith(k+': ') or line==k+':'),None)
        if found:
            key=found
            result[key]=line[len(key)+1:].strip()
        elif key:
            result[key]+='\n'+line
    return result


def resolve_bound_issue(db,state):
    """None means no applicable binding. A bound-but-invalid issue stays unresolved."""
    service=state.get('service_classification') or {}
    if (state.get('service_flow_mode')!='enforce' or state.get('error')
            or service.get('status')!='ok'
            or (service.get('issue_kind') not in ('fault','missing_part') and service.get('customer_feedback','none')=='none'
                and not service.get('step_feedback'))):
        return None
    needed={'service_issue','order_item','product_issue_reference','product_issue_sku','problem_taxonomy'}
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not needed.issubset(tables):
        return None
    issue=db.execute('''SELECT i.*,o.sku,o.order_id,o.active AS item_active FROM service_issue i
        JOIN order_item o ON o.id=i.order_item_id AND o.conversation_id=i.conversation_id
        WHERE i.conversation_id=? AND i.is_current=1''',(state.get('conversation_id'),)).fetchone()
    if not issue:
        return None
    unresolved={'problem_category_code':'other.other','problem_subcategory_code':'other.other',
                'taxonomy_source':'issue_record_unresolved'}
    selected=(state.get('service_order_context') or {}).get('selected_item') or {}
    if (not issue['item_active'] or str(selected.get('item_id'))!=str(issue['order_item_id'])
            or selected.get('sku')!=issue['sku'] or selected.get('order_id')!=issue['order_id']):
        return unresolved
    ref=db.execute('''SELECT r.* FROM product_issue_reference r JOIN product_issue_sku s
        ON s.record_id=r.record_id AND s.version=r.version
        WHERE r.record_id=? AND r.version=? AND s.sku=? AND r.active=1
        AND r.scope_status='source_verified' ''',(issue['record_id'],issue['record_version'],issue['sku'])).fetchone()
    if not ref:
        return unresolved
    if 'product_issue_taxonomy' in tables:
        mapping=db.execute('SELECT * FROM product_issue_taxonomy WHERE record_id=? AND record_version=?',
                           (ref['record_id'],ref['version'])).fetchone()
        if not mapping or mapping['reference_hash']!=reference_hash(ref):return unresolved
        child=db.execute('SELECT * FROM problem_taxonomy WHERE code=? AND level=2 AND active=1',(mapping['subcategory_code'],)).fetchone()
        parent=db.execute('SELECT * FROM problem_taxonomy WHERE code=? AND level=1 AND active=1',(mapping['category_code'],)).fetchone()
        if not child or not parent or child['parent_code']!=parent['code'] or mapping['taxonomy_hash']!=taxonomy_hash(parent,child):return unresolved
        return {'problem_category_code':parent['code'],'problem_subcategory_code':child['code'],'taxonomy_source':'issue_record'}
    fields=_fields(ref['full_text'])
    sheet=fields.get('原sheet','')
    row=fields.get('原行号','')
    question=fields.get('问题详情','')
    if not sheet or not re.fullmatch(r'[1-9]\d*',row) or not question:
        return unresolved
    children=db.execute('''SELECT code,parent_code FROM problem_taxonomy WHERE level=2
        AND active=1 AND source_sheet=? AND source_row=? AND label_zh=?''',
        (sheet,int(row),sheet+'-'+ref['issue_type']+'-'+question)).fetchall()
    if len(children)!=1:
        return unresolved
    child=children[0]
    parent=db.execute('''SELECT code FROM problem_taxonomy WHERE level=1 AND active=1
        AND code=? AND label_zh=?''',(child['parent_code'],sheet+'-'+ref['issue_type'])).fetchone()
    if not parent:
        return unresolved
    return {'problem_category_code':parent['code'],'problem_subcategory_code':child['code'],
            'taxonomy_source':'issue_record'}
