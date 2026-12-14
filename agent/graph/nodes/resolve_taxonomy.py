# agent/graph/nodes/resolve_taxonomy.py
# 4 级匹配: exact_zh → exact_en → keyword → fallback

from ..state import AgentState
from app.db import get_db
from ..issue_taxonomy import resolve_bound_issue


def run(state: AgentState) -> AgentState:
    db = get_db()
    bound=resolve_bound_issue(db,state)
    if bound is not None:
        return {**state,**bound}
    label_zh = state.get('problem_label_zh', '') or ''
    label_en = state.get('problem_label_en', '') or ''
    keywords = state.get('keywords') or []

    # 1. exact_zh
    if label_zh:
        row = db.execute(
            "SELECT code FROM problem_taxonomy WHERE label_zh=? AND active=1 LIMIT 1",
            (label_zh,)
        ).fetchone()
        if row:
            return {
                **state,
                'problem_category_code': _parent_code(row['code']),
                'problem_subcategory_code': row['code'],
                'taxonomy_source': 'exact_zh'
            }

    # 2. exact_en
    if label_en:
        row = db.execute(
            "SELECT code FROM problem_taxonomy WHERE label_en=? AND active=1 LIMIT 1",
            (label_en,)
        ).fetchone()
        if row:
            return {
                **state,
                'problem_category_code': _parent_code(row['code']),
                'problem_subcategory_code': row['code'],
                'taxonomy_source': 'exact_en'
            }

    # 3. keyword LIKE
    for kw in keywords:
        if not kw or len(kw) < 2:
            continue
        row = db.execute(
            "SELECT code FROM problem_taxonomy WHERE keywords LIKE ? AND active=1 LIMIT 1",
            (f'%{kw}%',)
        ).fetchone()
        if row:
            return {
                **state,
                'problem_category_code': _parent_code(row['code']),
                'problem_subcategory_code': row['code'],
                'taxonomy_source': 'keyword'
            }

    # 4. fallback
    return {
        **state,
        'problem_category_code': 'other.other',
        'problem_subcategory_code': 'other.other',
        'taxonomy_source': 'fallback'
    }


def _parent_code(code: str) -> str:
    """从 'high_voltage.waterproof.condensation' 取 'high_voltage.waterproof'"""
    parts = (code or '').split('.')
    if len(parts) >= 2:
        return '.'.join(parts[:2])
    return code or 'other.other'
