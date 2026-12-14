"""Audited 使用高频 source coverage and customer-example sanitization."""
import hashlib
import re

TOP='ABCDEFGHIJKLMNOPQST'
MIDDLE='ABDEFGHIJKO'
HEADERS=tuple(c+'1' for c in TOP)+tuple(c+'3' for c in MIDDLE)+('A5','B5')
BODIES=tuple(c+'2' for c in TOP)+tuple(c+'4' for c in MIDDLE)+('A6','B6','J6')
EXCERPTS={
    'A2':'We would appreciate it if you could provide photos or videos of the specific situation of the damaged product at night.',
    'D2':'We would appreciate it if you could provide photos or videos of the specific situation of the damaged product at night.',
    'H2':'We recommend using the black remote control near the light.',
    'L2':'Was there anything obvious going on before the light stopped working?',
    'K4':'We hope to send the video to our technical department so they can investigate the product issue and help you resolve it.',
}
QUESTIONS=dict(zip(BODIES,[
    'Damaged lights at night; request photos or videos and replacement shipping information.',
    'Request the Amazon order number to identify the purchased product and purchase time.',
    'The supplied Amazon order number cannot be found; ask for a corrected number or screenshot.',
    'Request photos or videos of a damaged product at night.',
    'Replacement ordering and international delivery estimate, historical reference.',
    'Offer refund for a damaged product and repurchase link, conditional policy reference.',
    'Wrong item received, correct-item replacement and historical delivery estimate.',
    'Black remote only works at close range; use the black remote near the light.',
    'Order number not found; order screenshot request, missing image reference.',
    'Website personal-reason return, return photos and 20 percent keep-item offer reference.',
    'Used product return refusal and 20 percent goodwill refund reference.',
    'A light stopped working; ask whether anything obvious happened beforehand.',
    'Two return labels and two boxes of six lights, order-specific return instructions.',
    'Return reason and 20 percent keep-item refund reference.',
    'Exchange desired product not specified, request product links and conditional 50 percent offer.',
    'Specific MDWY-05-06C to MDD-12-10C exchange offer reference.',
    'Exchange indoor floor uplight offer and product link, conditional commercial reference.',
    'Return shipping versus keep item with 40 percent refund reference.',
    'Keep item with 50 percent refund or return, example recipient fields redacted.',
    'Refund already arranged, historical refund completion and timing reference.',
    'National Day holiday historical shipping delay reference.',
    'Polite cooperation acknowledgement.',
    'Request phone number for delivery only in a verified shipping context.',
    'Tracking number placeholder and in-transit status example, not live order status.',
    'Tracking number placeholder and delivered status example, ask if received.',
    'Logistics department follow-up and possible weekend update, historical reference.',
    'Incorrect order number and request for order screenshot, missing image reference.',
    'Delivered but not received, ask neighbors or family, tracking number placeholder.',
    'Why request a video? Technical team investigates the product issue using video evidence.',
    'Promotional price difference refund, historical amount and completion reference.',
    'Refund via PayPal or Amazon gift card, unfilled amount and conditional process reference.',
    'How can I download or print an invoice from my Amazon account? Your Orders, Order Details, View Print Invoice.',
    'Chinese New Year holiday and shipping from the 25th, historical date-sensitive reference.',
]))


def sanitize(cell,text):
    redactions=[]
    if cell=='T2':
        text,count=re.subn(r'(Please confirm your address information and we will send a return label:\s*\n).*?'
            r'(?=\n\s*\nWhich of the above)',r'\1[Recipient name]\n[Shipping address]\n[Phone number]',text,flags=re.S)
        if count!=1:raise ValueError('unrecognized_recipient_example_layout')
        redactions.append('example_recipient_name_address_phone')
    if cell in ('F4','G4','J4'):
        text,count=re.subn(r'(Tracking number:\s*)[A-Z0-9-]+',r'\1[Tracking number]',text)
        if count!=1:raise ValueError('unrecognized_tracking_example_layout')
        redactions.append('example_tracking_number')
    return text,redactions


def black_remote_range_reported(text):
    if re.search(r'\b(?:not|no|don.t|without)\b.{0,30}\bblack remote|没有.{0,12}黑色遥控器',text,re.I):
        return False
    failure=r'(?:not work|doesn.t work|does not work|won.t work|not respond)'
    proximity=r'(?:even close|even near|at close|near the|close to)'
    if re.search(failure+r'[^.?!;\n]{0,25}'+proximity+'|'+proximity+r'[^.?!;\n]{0,35}'+failure
                 +r'|近距离.{0,15}(?:仍|还是|也不|无法)|(?:靠近|放近).{0,10}(?:仍|还是|也不)',text,re.I):
        return False
    return bool(re.search(r'\b(?:my|our)\s+black remote|\b(?:I|we)\s+(?:have|own|use|received)\s+(?:(?:a|the)\s+)?black remote'
                          r'|(?:我的|我们的)黑色遥控器|(?:我|我们).{0,8}(?:有|使用|收到).{0,8}黑色遥控器',text,re.I))


def build_records(cells,source_file,source_sha256):
    by_cell={c['cell']:c['text'] for c in cells}
    if set(by_cell)!=set(HEADERS)|set(BODIES) or len(by_cell)!=len(cells):
        raise ValueError('unmapped_or_missing_frequent_source_cells')
    rows=[]
    for index,cell in enumerate(BODIES,1):
        raw=by_cell[cell];text,redactions=sanitize(cell,raw)
        header=cell[0]+str(int(cell[1])-1) if cell!='J6' else None
        heading=by_cell.get(header) if header else None
        title=heading or '春节期间发货延迟说明（历史时效）'
        excerpt=EXCERPTS.get(cell)
        if excerpt and excerpt not in text:raise ValueError('frequent_excerpt_not_in_source:'+cell)
        conditions=[]
        constraints={'reference_only':not bool(excerpt),
            'reason':'Source reference is not current order status, transaction eligibility or authoritative policy.'}
        if cell in ('A2','D2'):
            constraints.update(any_facts=['lights_off','partial_light_failure'],required_patterns=[r'at night|nighttime|after dark|夜间|晚上'])
            conditions=['Request only missing night-time evidence; do not ask the customer to repeat an already reported light count.']
        elif cell=='H2':
            constraints['required_patterns']=[r'black remote|黑色遥控器|黑遥控',r'near|close|distance|range|距离|近']
            constraints['required_reported_context']=['black_remote_range_issue']
            conditions=['Only for the actual compatible black remote and matching light; do not infer universal remote compatibility.']
        elif cell=='L2':
            constraints['any_facts']=['lights_off','partial_light_failure']
            conditions=['Ask only when preceding events were not already reported.']
        elif cell=='K4':
            constraints['required_patterns']=[r'video|视频',r'why|reason|purpose|为什么|原因|用途']
            conditions=['Explain the intended evidence purpose; do not claim the video has already been sent or diagnosed.']
        rid=f'f-{index:03}'
        evidence={'file':source_file,'sha256':source_sha256,'sheet':'使用高频','cell':cell,'heading_cell':header}
        rows.append({'record_id':rid,'record_family':'frequent_templates_v1','group':'frequent_templates',
            'title':title,'question':QUESTIONS[cell],'reply':text,'original_text':text,
            'source_text_sha256':hashlib.sha256(raw.encode()).hexdigest(),'redactions':redactions,
            'original_text_policy':'Sanitized source; untouched original remains in the workbook.',
            'source_heading':heading,'sources':[{'record_id':'frequent:'+cell,'source':evidence,'source_quote':text}],
            'source_record_ids':['frequent:'+cell],'source_quotes':[text],
            'technical_excerpt':excerpt,'template_constraints':constraints,'required_conditions':conditions,
            'review_status':'approved','enabled':True,'execution_eligible':False,'sku_ids':[],
            'scope_status':'source_reference_scene_conditions_required',
            'scope_confirmation':{'kind':'general_technical' if excerpt else 'general_qa','version':'frequent_templates_v1','source':evidence},
            'response_policy':{'trigger':'frequent_source_reference','transaction_execution':False,
                'policy_source':'product issue handling measures; verify current order state independently'},
            'content_review':{'date':'2026-11-22','authorization':'User requested ingestion of the 使用高频 sheet.',
                'scope':'source audit and retrieval reference, not automatic shipment/refund/status confirmation'}})
    return rows


def catalog(rows):
    lines=['# 使用高频模版编号与来源','',
        '33个正文全部入库；示例个人资料与物流单号已替换。原始Excel保持不变。5条有条件片段，28条参考正文。','']
    for row in rows:
        source=row['sources'][0]['source']
        lines.extend(['## '+row['record_id']+' '+row['title'],'',
            f"来源：使用高频!{source['cell']}；标题：{source['heading_cell'] or '无独立标题'}；仅参考：{row['template_constraints']['reference_only']}",'',
            '脱敏：'+(', '.join(row['redactions']) or '无'),'','完整正文（如有示例标识则已替换）：','',row['reply'],'',
            '技术/沟通片段：',row['technical_excerpt'] or '无；保留参考，不能自动认定政策或订单状态。',''])
    return '\n'.join(lines)
