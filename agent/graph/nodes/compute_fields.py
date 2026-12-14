# agent/graph/nodes/compute_fields.py
# T-2.3: warranty_status (单维度) + is_repeat_case (SQL) + damaged_*

from ..state import AgentState
from app.db import get_db
from ..product_catalog import calculate_warranty
from ..service_flow import is_public_request

def run(state: AgentState) -> AgentState:
    db = get_db()
    from ..order_facts import order_financials
    financials = order_financials(db,state.get('conversation_id'),state.get('order_ids'))
    context = state.get('service_order_context') or {}
    selected = context.get('selected_item') or {}
    product_warranty = calculate_warranty(selected, selected.get('product'))
    items = context.get('items') or []
    if (context.get('status') == 'ambiguous' and len(items) > 1
            and {item.get('order_id') for item in items} == set(state.get('order_ids') or [])):
        checks = [calculate_warranty(item, item.get('product')) for item in items]
        all_covered = all(check['status'] == 'in_warranty' for check in checks)
        product_warranty = {
            'status':'in_warranty' if all_covered else 'unknown',
            'reason':'order_items_all_in_warranty' if all_covered else 'order_items_warranty_unresolved',
            'basis':'purchase_at','items':checks,
        }
    warranty_status = product_warranty['status'] if product_warranty['status'] != 'unknown' else None

    is_repeat = False
    sku = (selected.get('sku') or '') if state.get('service_flow_mode') == 'enforce' else (state.get('product_sku') or '')
    if state.get('service_flow_mode') == 'enforce' and is_public_request(state):
        sku = (state.get('service_product_context') or {}).get('sku') or ''
    if context.get('selection_basis') in ('customer_exact_sku', 'customer_description'):
        sku = selected['sku']
    elif product_warranty['reason'] == 'order_items_all_in_warranty':
        sku = ''
    if state.get('customer_email') and sku:
        row = db.execute(
            """
            SELECT count(*) AS n FROM agent_intents ai
            JOIN conversations c ON ai.conversation_id = c.conversation_id
            WHERE c.email = ? AND json_extract(ai.intent_detail, '$.product_sku') = ?
            """,
            (state['customer_email'], sku)
        ).fetchone()
        is_repeat = (row['n'] or 0) > 0

    # damaged_*
    damaged_qty = int(state.get('damaged_qty') or 0)  # classify 节点没填, 默认 0
    damaged_pct = max(0.0, min(1.0, float(state.get('damaged_pct') or 0.0)))
    photo_needed = damaged_pct > 0.5

    return {
        **state,
        'order_amount': financials['amount'],
        'order_currency': financials['currency'],
        'order_financial_context': financials,
        'warranty_status': warranty_status,
        'product_warranty': product_warranty,
        'product_sku': sku,
        'is_repeat_case': is_repeat,
        'damaged_qty': damaged_qty,
        'damaged_pct': damaged_pct,
        'photo_or_video_needed': photo_needed,
    }
