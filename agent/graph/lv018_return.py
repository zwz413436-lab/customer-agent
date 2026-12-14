"""Approved LV-018 warranty options and fulfillment checks."""

from datetime import timedelta
import json
import re
import sqlite3

from .service_flow import current_customer_text


RECORD_ID = 'product-issue-lv-018'
_VERSION = '3536426bc8a3311a'
_FAILURE = re.compile(
    r"\b(?:light|lamp|unit|bulb|they|it)s?\b.{0,45}\b(?:no longer works?|"
    r"(?:does not|do not|won['’]t|failed to|stopped)\s+(?:work(?:ing)?|turn on|light up)|"
    r"burned out|burnt out|flicker(?:ed|ing)?|went out|(?:too|very) dim)\b|不亮|不工作|闪烁后熄灭|烧坏",
    re.I,
)
_COUNT = re.compile(
    r"\b(\d{1,3}|one|two|three|four|five|six|seven|eight)\s+(?:of (?:the |my )?)?"
    r"(?:affected )?(?:units?|lights?|lamps?|bulbs?)\b.{0,35}\b"
    r"(?:no longer works?|(?:do not|does not|failed to|stopped)\s+(?:work(?:ing)?|turn on|light up)|went out)\b",
    re.I,
)
_NUMBERS = {'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8}
_MOISTURE = re.compile(r'\b(?:moist|wet) inside\b|\bwater (?:inside|got in|entered)\b|进水|内部潮湿',re.I)
_BURN = re.compile(r"\b(?:smelt|smelled|smells) burnt\b|\bburning (?:smell|odor|odour)\b|烧焦味|焦味",re.I)
_SHIP_OFFER = re.compile(r'\bwill (?:send out|ship) the replacement\s*["“]?(\d{1,3})\s+(?:lights?|units?)',re.I)
_SHIP_FOLLOWUP = re.compile(r'\bis the new product working properly\b|\bdid you receive (?:the|your) replacement\b',re.I)
_OPTION_QUANTITY = re.compile(r'\bwe can offer you a replacement for the (\d{1,3}) affected lights?\b',re.I)


def replacement_shipping(quantity):
    if type(quantity) is not int or quantity <= 0:
        return ''
    if quantity in (2,4,8):
        return f'确认补发 {quantity} 只时，优先线上发货。'
    if quantity > 12:
        return f'确认补发 {quantity} 只时，走线下发货，并考虑海运。'
    return f'确认补发 {quantity} 只时，走线下发货。'


def order_facts(db, state, item, mail_time):
    """Use approved SKU bindings, recorded mail and the fulfillment ledger."""
    sku, order = item.get('sku'), item.get('order_id')
    if not sku or not order:
        return None
    try:
        rule = db.execute('''SELECT 1 FROM product_issue_reference r JOIN product_issue_sku s USING(record_id,version)
            WHERE r.record_id=? AND r.version=? AND r.active=1 AND r.review_status='approved'
            AND r.scope_status='source_verified' AND s.sku=?''',(RECORD_ID,_VERSION,sku)).fetchone()
        if not rule:
            return None
        rows = db.execute('''SELECT message_id,direction,order_ids,send_status,email_time,body_text FROM emails
            WHERE conversation_id=?''',(state['conversation_id'],)).fetchall()
        current = next((r for r in rows if r['message_id']==state.get('message_id')),None)
        latest = mail_time(current['email_time']) if current else None
        if not latest:
            return None
        related = [r for r in rows if order in re.split(r'[,，\s]+',r['order_ids'] or '')
                   and (stamp := mail_time(r['email_time'])) and abs(stamp-latest)<=timedelta(days=30)]
        customer = [current_customer_text(state.get('body_text') or ''), *(
            current_customer_text(r['body_text'] or '') for r in related
            if r['direction']=='收' and mail_time(r['email_time'])<=latest)]
        if not any(_FAILURE.search(body) or _BURN.search(body) for body in customer):
            return None
        staff = [current_customer_text(r['body_text'] or '') for r in related
                 if r['direction']=='发' and r['send_status'] in (None,'','已发送','sent')]
        offered = {int(m[1]) for body in staff for m in _SHIP_OFFER.finditer(body)}
        options = {int(m[1]) for body in staff for m in _OPTION_QUANTITY.finditer(body)}
        followed_up = any(_SHIP_FOLLOWUP.search(body) for body in staff)
        fulfillment = 'unverified' if offered or followed_up else 'none'
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='returns' AND type='table'").fetchone():
            statuses = {r[0] for r in db.execute('''SELECT status FROM returns
              WHERE conversation_id=? AND order_id=? AND product_sku=? AND action_type IN ('replace','resend')''',
              (state['conversation_id'],order,sku))}
            if statuses & {'shipped','received','completed'}:
                fulfillment = 'recorded'
            elif statuses & {'approved','suggested'}:
                fulfillment = 'unverified'
        product = db.execute('SELECT attributes_en FROM product WHERE sku=? AND active=1',(sku,)).fetchone()
        pack = json.loads(product[0] or '{}').get('Packaging Quantity (pcs/set)') if product else None
    except (sqlite3.Error,TypeError,ValueError,AttributeError):
        return None
    counts = {_NUMBERS.get(m[1].lower()) if not m[1].isdigit() else int(m[1])
              for body in customer for m in _COUNT.finditer(body)
              if not re.search(r'\d\s*(?:to|[-–—])\s*$', body[:m.start()], re.I)}
    quantity = next(iter(counts)) if len(counts)==1 else None
    packs = item.get('quantity')
    ordered = pack*packs if type(pack) is int and type(packs) is int and pack>0 and packs>0 else None
    return {
        'hazard':any(_MOISTURE.search(body) and _BURN.search(body) for body in customer),
        'fulfillment':fulfillment,'offered_quantity':next(iter(offered)) if len(offered)==1 else None,
        'confirmed_quantity':None,'option_quantity':next(iter(options)) if len(options)==1 else None,
        'quantity':quantity,'ordered':ordered,
    }


def lv018_outcome(facts, *, eligible, choice):
    """Draft choices or a fulfillment hold without creating a return or refund."""
    hazard = facts['hazard']
    fulfillment = facts['fulfillment']
    if hazard or fulfillment != 'none':
        text = ''
        actions = []
        if hazard:
            text = ('I’m sorry to hear that moisture got inside the light and that you noticed a burnt smell. '
                    'For your safety, please stop using the affected light and don’t turn it back on or test it again.\n\n')
            actions.append('记录进水和焦味，优先复核安全情况，不要求客户再次通电测试。')
        if fulfillment == 'unverified':
            text += ('We’ll check the status of the replacement we previously discussed. '
                     'Could you let us know whether the replacement lights arrived?')
            actions.append('先核对已有补发单、运单或客户收货反馈。未核实前不要重复补发或承诺退款。')
        elif fulfillment == 'recorded':
            text += 'We’ll check the existing replacement record and confirm the next step.'
            actions.append('已有补发履约记录，核对物流及客户收货反馈后再更新。')
        else:
            text += 'We’ll check the appropriate next step for the affected light.'
        shipping = replacement_shipping(facts['confirmed_quantity'])
        if shipping:
            actions.append(shipping)
        elif fulfillment == 'unverified' and facts['offered_quantity']:
            shipping = replacement_shipping(facts['offered_quantity'])
            actions.append('只有核实未发且仍需按原承诺补发时，才采用该数量。'+shipping)
        return {'stage':'verifying_return_policy','text':text,'actions':actions}
    if eligible and not choice:
        quantity = facts.get('quantity')
        item = f'the {quantity} affected light'+('' if quantity==1 else 's') if quantity else 'the affected lights'
        return {'stage':'awaiting_return_choice',
                'text':(f'We can offer you a replacement for {item} or a refund for the affected lights. '
                        'Please let us know which option you prefer, or if you’d rather not proceed.'),
                'actions':['等待客户选择补发或按故障数量退款；退款金额按已核实单价计算。',
                           '选补发后先确认应发数量：2、4、8只优先线上；其他数量线下；超过12只考虑海运。']}
    return None
