"""Evaluate SKU-bound product measures as internal shadow observations."""

import hashlib
import json
import re
import sqlite3
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from .issue_taxonomy import _fields
from .order_facts import _amount, _CURRENCIES
from .service_flow import current_customer_text, current_manual_review_quote


RECORD_ID = 'product-issue-hv-009'
ISSUE_TYPE = '点亮/发光异常'
# Lock the calculation to the reviewed wording, even if a later import reuses the record ID.
MEASURE_HASH = 'f810f101d975cd52567f3035295d5846814b2e928caba152401125303036dc22'
PACK_FIELD = 'Packaging Quantity (pcs/set)'
RULEBOOK = json.loads((Path(__file__).parents[1] / 'knowledge' / 'product-remedy-shadow-v1.json').read_text(encoding='utf-8'))
DISCONTINUED = frozenset(RULEBOOK['discontinued_skus'])
RATIO_RULES = frozenset(('R01', 'R02', 'R06', 'R09'))
# Cutoffs from the source text. Exact equality is left to review where the
# source leaves a gap. These rules require photos before a post-warranty action.
PHOTO_QUANTITY_RULES = {
    'R05': (6, 'shipping_cost_review'), 'R08': (8, 'discount_review'),
    'R16': (8, 'discount_review'), 'R18': (6, 'discount_review'),
    'R24': (6, 'discount_review'), 'R27': (None, None), 'R29': (None, 'shipping_cost_review'),
}
NUMBER_WORDS = ('', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten')
UNITS = {
    'piece': (r'lights?|lamps?|spotlights?|units?|pieces?|pcs', r'盏|支|个灯'),
    'pack': (r'(?:box(?:es)?|packs?|sets?)(?:\s+of\s+(?:lights|lamps|spotlights))?', r'盒|套|包'),
}


def _selected_record(service):
    issues = service.get('issue_items') or []
    return service.get('record_id') or (issues[0].get('record_id') if len(issues) == 1 else '')


def eligible(state):
    service = state.get('service_classification') or {}
    return (
        state.get('intent') == 'C' and not state.get('error') and not state.get('deferred')
        and service.get('status') == 'ok' and service.get('issue_kind') in ('fault', 'missing_part', 'wrong_item')
        and service.get('request_purpose') == 'return_refund' and bool(_selected_record(service))
        and service.get('customer_feedback') not in ('working')
        and not current_manual_review_quote(state.get('body_text') or '')
    )


def _positive_int(value):
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,8}', value.strip()):
        return int(value)
    return None


def _damage_quantity(service, body):
    damage = service.get('damage') or {}
    quantity, unit, quote = damage.get('quantity'), damage.get('unit'), damage.get('quote')
    if (type(quantity) is not int or not 0 < quantity < 10**9
            or not isinstance(unit, str) or unit not in UNITS or not quote):
        return None, None
    sentences = re.split(r'(?<=[.!?。！？])\s+|(?<=[。！？])|\n+', current_customer_text(body))
    contexts = [sentence for sentence in sentences if quote in sentence]
    if len(contexts) != 1 or re.search(
        r"[?？]|\b(?:if|maybe|might|not sure|not actually|no longer broken|for example|never said|not saying)\b"
        r"|如果|假如|假设|可能|不确定|并没有|没有说|并不是", contexts[0], re.I
    ):
        return None, None
    english, chinese = UNITS[unit]
    if unit == 'piece':
        english = r'(?:of\s+(?:the|my|our)\s+)?(?:' + english + ')'
    number = str(quantity)
    chinese_number = number
    if quantity < len(NUMBER_WORDS):
        number += '|' + NUMBER_WORDS[quantity]
        chinese_number += '|' + '零一二三四五六七八九十'[quantity]
        if quantity == 2:
            chinese_number += '|两'
    english_fault = (
        r"(?:\s+(?:that|of them))?\s+(?:are broken|are defective|(?:have )?failed|"
        r"(?:do not|does not|don['’]t|doesn['’]t|will not|won['’]t)\s+(?:work|turn on|light up)|"
        r"(?:is not|are not|isn['’]t|aren['’]t)\s+(?:working|turning on|lighting up)|is broken|is defective|"
        r"flickers?|(?:is|are)\s+flickering|(?:turns?|lights?)\s+on by itself)\b"
    )
    chinese_fault = r'\s*(?:灯)?(?:都|全|一直)?\s*(?:坏了|不亮|无法点亮|不能点亮|打不开|闪烁|自行亮起|自动亮起)'
    if service.get('issue_kind') == 'missing_part':
        english_fault = r'\s+(?:is|are)\s+missing\b'
        chinese_fault = r'\s*(?:灯)?\s*(?:缺失|没收到)'
    match = (re.search(rf'\b(?:{number})\s+(?:{english})\b{english_fault}', quote, re.I)
             or re.search(rf'(?<!\d)(?:{chinese_number})\s*(?:{chinese}){chinese_fault}', quote))
    if not match:
        return None, None
    sentence = contexts[0]
    prefix = sentence[:sentence.index(quote) + match.start()]
    if re.search(r'\bnot\s*$|不是\s*$', prefix, re.I):
        return None, None
    return quantity, unit


def _photo_quantity_result(result, rule_id, damaged, status, refund_requested):
    cutoff, above_action = PHOTO_QUANTITY_RULES[rule_id]
    if status == 'in_warranty':
        if damaged == 2 and rule_id != 'R24':
            return {**result, 'suggested_action': 'manual_review', 'reason': 'source_quantity_boundary_unconfirmed'}
        if damaged > 2 or rule_id == 'R24':
            return {**result, 'suggested_action': 'damage_evidence_review', 'requires_photo': True}
        if refund_requested:
            return {**result, 'suggested_action': 'manual_review', 'reason': 'source_refund_terms_unverified'}
        return {**result, 'suggested_action': 'replacement_review'}
    if cutoff is None and above_action is None:
        return {**result, 'suggested_action': 'manual_review', 'reason': 'source_out_of_warranty_terms_missing'}
    if damaged == cutoff:
        return {**result, 'suggested_action': 'manual_review', 'reason': 'source_quantity_boundary_unconfirmed'}
    after_evidence = 'replacement_review' if cutoff is not None and damaged < cutoff else above_action
    return {**result, 'suggested_action': 'damage_evidence_review', 'requires_photo': True,
            'after_evidence_action': after_evidence}


def evaluate(db, state):
    """Return the source and a recommendation; never create an advisor plan or approval."""
    service = state['service_classification']
    order = state.get('service_order_context') or {}
    item = order.get('selected_item') or {}
    sku = item.get('sku')
    record_id = _selected_record(service)
    result = {'mode': 'shadow', 'record_id': record_id,
              'sku': sku, 'financial_authorized': False, 'requires_human_review': True}

    def manual(reason):
        return {**result, 'suggested_action': 'manual_review', 'reason': reason}

    if order.get('status') != 'found' or not item.get('item_id') or not sku or item.get('order_id') not in (
            state.get('order_ids') or []):
        return manual('order_item_unverified')
    issues = service.get('issue_items') or []
    identities = {str(value).casefold() for value in (sku, item.get('seller_sku')) if value}
    if len(issues) > 1 or any(
        (issue.get('sku') and issue['sku'].casefold() not in identities)
        or (issue.get('order_id') and issue['order_id'] != item['order_id'])
        or (issue.get('record_id') and issue['record_id'] != record_id)
        for issue in issues
    ):
        return manual('affected_item_ambiguous')

    try:
        rows = db.execute("""
            SELECT r.version,r.issue_type,r.full_text,r.source_file,r.review_status
            FROM product_issue_reference r JOIN product_issue_sku s USING (record_id,version)
            WHERE r.record_id=? AND s.sku=? AND r.active=1
              AND r.scope_status='source_verified' AND r.review_status IN ('pending','unreviewed','approved')
            LIMIT 2
        """, (record_id, sku)).fetchall()
        if len(rows) != 1:
            if rows:
                return manual('product_measure_ambiguous')
            pending = db.execute("""SELECT 1 FROM product_issue_reference
                WHERE record_id=? AND active=1 AND scope_status='pending'""", (record_id,)).fetchone()
            return manual('product_measure_scope_unverified') if pending else {}
        ref = rows[0]
        product = db.execute('SELECT attributes_en FROM product WHERE sku=? AND active=1', (sku,)).fetchone()
    except sqlite3.Error:
        return manual('product_measure_lookup_unavailable')

    fields = _fields(ref['full_text'])
    measures = fields.get('处理措施（完整原文）', '')
    result.update(record_version=ref['version'], issue_type=ref['issue_type'], source_measures=measures,
                  source_file=(ref['source_file'] or '').replace('\\', '/').rsplit('/', 1)[-1],
                  source_sheet=fields.get('原sheet'), source_row=fields.get('原行号'),
                  source_handling_channel=fields.get('处理渠道'),
                  review_status=ref['review_status'], order_id=item['order_id'],
                  order_item_id=item['item_id'])
    rule = RULEBOOK['rules'].get(hashlib.sha256(re.sub(r'\s+', '', measures).encode()).hexdigest())
    if rule:
        result.update(rule_id=rule['id'], rule_version=RULEBOOK['version'],
                      rule_conditions={k: rule[k] for k in ('in_warranty', 'out_of_warranty', 'review_notes')})
    if sku in DISCONTINUED:
        return manual('discontinued_sku')
    if re.search(r'安全隐患|短路|漏电|烧坏|跳闸|进水', ref['issue_type'] or ''):
        return manual('review_required')
    if not measures:
        return manual('product_measure_missing')
    if not rule:
        return manual('product_measure_changed')
    if service.get('customer_feedback') in ('refused', 'unable'):
        return manual('troubleshooting_review_required')

    warranty = state.get('product_warranty') or {}
    status = warranty.get('status') if warranty.get('sku') == sku else 'unknown'
    result['warranty_status'] = status
    if status not in ('in_warranty', 'out_of_warranty'):
        return manual('warranty_unverified')
    rule_id = rule['id']
    if rule_id not in RATIO_RULES | PHOTO_QUANTITY_RULES.keys() | {'R03', 'R25'}:
        return manual('source_conditions_require_review')
    issue_kind = service.get('issue_kind')
    allowed_kinds = {'missing_part'} if rule_id == 'R03' else (
        {'fault', 'missing_part'} if rule_id == 'R25' else {'fault'})
    if issue_kind not in allowed_kinds:
        return manual('product_measure_issue_kind_mismatch')
    if rule_id in {'R03', 'R25'}:
        if status == 'out_of_warranty':
            return manual('source_out_of_warranty_terms_missing')
        return manual('missing_item_quantity_basis_unverified')
    if rule_id in PHOTO_QUANTITY_RULES and re.search(r'配件|支架|遥控|连接器|螺丝', ref['issue_type'] or ''):
        return manual('component_quantity_basis_unverified')

    try:
        attributes = json.loads(product['attributes_en'] or '{}') if product else {}
    except (TypeError, ValueError):
        attributes = {}
    pack = _positive_int(attributes.get(PACK_FIELD)) if isinstance(attributes, dict) else None
    packs_ordered = _positive_int(item.get('quantity'))
    if pack is None or packs_ordered is None:
        return manual('purchase_quantity_unverified')
    purchased = pack * packs_ordered
    result.update(packs_ordered=packs_ordered, pieces_per_pack=pack, purchased_pieces=purchased)
    quantity, unit = _damage_quantity(service, state.get('body_text') or '')
    if quantity is None:
        return manual('damage_quantity_or_unit_unverified')
    damaged = quantity * pack if unit == 'pack' else quantity
    if damaged > purchased:
        return manual('damage_quantity_exceeds_purchase')
    result.update(damaged_pieces=damaged, reported_damage_quantity=quantity, reported_damage_unit=unit,
                  damage_percentage=round(damaged * 100 / purchased, 2))

    majority = damaged * 2 > purchased
    sub_intent = state.get('sub_intent')
    refund_requested = sub_intent == 'refund_money'
    if rule_id in PHOTO_QUANTITY_RULES:
        return _photo_quantity_result(result, rule_id, damaged, status, sub_intent in ('return_item', 'refund_money'))
    if status == 'out_of_warranty':
        if damaged > 4 or majority:
            return {**result, 'suggested_action': 'discount_review', 'discount_pct': 20}
        return {**result, 'suggested_action': 'replacement_review'}
    if majority:
        if rule_id == 'R02' and refund_requested:
            return manual('source_refund_threshold_unverified')
        if rule_id == 'R06':
            return {**result, 'suggested_action': 'troubleshooting_and_evidence_review'}
        if rule_id == 'R09':
            return {**result, 'suggested_action': 'damage_evidence_review', 'photo_or_video_preferred': True}
        return {**result, 'suggested_action': 'damage_evidence_review',
                'requires_damage_reason_and_photo_or_video': True}
    if sub_intent in ('replace', 'resend_part'):
        return {**result, 'suggested_action': 'replacement_review'}
    if sub_intent != 'refund_money':
        return manual('refund_or_replacement_intent_unverified')

    try:
        payment = db.execute("""
            SELECT i.item_paid_amount,i.currency
            FROM order_item i JOIN order_item_sync s USING (conversation_id,order_id)
            WHERE i.conversation_id=? AND i.order_id=? AND i.id=? AND i.sku=?
              AND i.quantity=? AND i.active=1 AND i.source='lingxing_amazon' AND s.status='ok'
              AND s.item_count=(SELECT count(*) FROM order_item
                WHERE conversation_id=i.conversation_id AND order_id=i.order_id AND active=1)
        """, (state.get('conversation_id'), item['order_id'], item['item_id'], sku, packs_ordered)).fetchone()
    except sqlite3.Error:
        payment = None
    paid = _amount(payment['item_paid_amount']) if payment else None
    currency = payment['currency'] if payment else None
    if (paid is None or currency not in _CURRENCIES or currency != item.get('currency')
            or paid != _amount(item.get('item_paid_amount'))):
        return manual('item_payment_unverified')
    minor_unit = Decimal('1') if currency == 'JPY' else Decimal('0.01')
    try:
        refund = (paid * damaged / purchased).quantize(minor_unit, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return manual('item_payment_unverified')
    return {**result, 'suggested_action': 'refund_review', 'currency': currency,
            'item_paid_amount': str(paid), 'payment_source': 'order_item.item_paid_amount',
            'refund_amount': str(refund)}
