"""Explicit source-accounted 灯 sheet records; no database or model side effects."""
HEADER_CELLS=('A1','B1','C1','D1','E1','F1','I1','J1','L1','P1','A3','B3','C3','G3','J5')
BODY_CELLS=('A2','B2','C2','D2','E2','F2','H2','I2','J2','L2','P2','A4','B4','C4','D4','G4','J4','L4','A6','J6')
HEADINGS={**{cell:cell[0]+'1' for cell in ('A2','B2','C2','D2','E2','F2','I2','J2','L2','P2')},
          'A4':'A3','B4':'B3','C4':'C3','G4':'G3','J6':'J5'}

DECISIONS={
 'A2':('超保不久、少量坏灯的例外处理','policy_reference','含XX/XXX占位和超保例外补发承诺，政策以问题汇总措施及订单核验为准。'),
 'B2':('超保较久、多量坏灯的处理','policy_reference','超保及拒绝免费更换是有条件政策，不作为通用承诺。'),
 'C2':('确认使用卤素灯还是LED灯','clarification','仅收集灯类型，不认定变压器故障。'),
 'D2':('区分灯具与遥控器故障：双遥控器测试','technical','原文四灯包装不可泛化，需客户确认实际拥有两只对应遥控器。'),
 'E2':('白色与黑色遥控器的控制范围区别','product_reference','功能说明需确认对应产品/遥控器版本。'),
 'F2':('确认需要处理的是A类还是B类灯','clarification','A/B指代须由当前客户上下文明确，不能发明类别或图片。'),
 'H2':('灯具异常现象照片收集','clarification','保留照片请求，排除替换、保修和收货地址承诺。'),
 'I2':('遥控器图示使用说明','attachment_reference','依赖未随源表提供的按钮图示；不自动补造图片或按键对应。'),
 'J2':('延长杆购买与尺寸询问','commercial_reference','不售卖延长杆属于来源中的商业信息，需核实当前产品与销售状态。'),
 'L2':('超保产品20%折扣说明','policy_reference','一年保修和折扣承诺不作为通用政策。'),
 'P2':('遥控器使用前取下底部塑料片','technical','只使用源文中的塑料片说明，不泛化16色/4模式或shape表述。'),
 'A4':('道路灯LED芯片理论寿命说明','product_reference','50000小时是特定来源中的理论芯片寿命，不是所有产品保修期限。'),
 'B4':('方形路径灯螺纹尺寸原始说明','source_conflict','source_thread_equivalence_conflict：M20×2与3/4-16 UNC尺寸/螺距不同，不能当作可互换规格。'),
 'C4':('30W高压射灯照旗杆距离与角度','product_reference','源文限30W高压射灯，25FT/30FT/180°不能泛化至其他灯具。'),
 'D4':('区分故障处理还是自费购买替换产品','clarification','只收集真实诉求，不把购买请求改成免费补发。'),
 'G4':('单头灯与地插安装说明','attachment_reference','依赖此前发送照片及具体安装结构，缺图不可独立执行。'),
 'J4':('遥控器购买链接','commercial_reference','源表商品链接仅作来源参考，未验证当前库存/兼容性/价格。'),
 'L4':('部分变色灯异常的照片收集','clarification','不沿用个别灯异常即判灯坏的过度归因，只保留照片请求。'),
 'A6':('120W变压器和12/14号线链接','commercial_reference','源表购买链接不自动证明适用功率、库存或套装兼容性。'),
 'J6':('收货缺少灯具的实物照片核对','clarification','不采纳仓库少发推断或直接补发承诺。'),
}

EXCERPTS={
 'C2':'We would be grateful if you could inform us whether you are using halogen or LED lights,',
 'D2':'Please use the two remote control to troubleshoot several times',
 'F2':'Are you referring to type A or type B?',
 'H2':'如果你能提供你提到情况的照片我们不胜感激。',
 'P2':'Note: Please remove the plastic piece from the bottom of the remote before use.',
 'D4':'您原本的是损坏了还是只是想购买替换产品。',
 'L4':'We would greatly appreciate it if you could provide photos.',
 'J6':'Please provide a photo of the product you received.',
}

CONSTRAINTS={
 'C2':{'required_patterns':[r'transformer|变压器|halogen|卤素|LED']},
 'D2':{'required_reported_context':['two_remote_controls'],
       'conditions':['Only for the actual matching two-remotes light set; do not assume a four-light package.']},
 'F2':{'required_patterns':[r'type\s*A.{0,60}type\s*B|A类.{0,30}B类'],'required_reported_context':['type_a_b_labels'],
       'conditions':['Use only customer-established A/B labels; no missing diagram may be invented.']},
 'H2':{'any_facts':['lights_off','partial_light_failure'],
       'conditions':['Use the affected count already reported; request only missing photo/symptom evidence.']},
 'P2':{'required_patterns':[r'remote|遥控器'],
       'conditions':['Only if the actual remote has the documented removable bottom plastic tab; do not remove structural parts.']},
 'D4':{'required_patterns':[r'replacement|replace|替换|更换'],
       'excluded_patterns':[r'don.t work|doesn.t work|not work|broken|坏了|不亮|损坏',
                            r'\b(?:buy|purchase|pay|spare|self.paid)\b|自费|购买|备用'],
       'conditions':['Ask only when the customer has not already stated whether the item is faulty or a self-paid purchase.']},
 'L4':{'required_patterns':[r'colou?r|颜色|变色',r'not|cannot|can.t|won.t|无法|不'],
       'conditions':['This is a photo-evidence request, not proof that the light or remote is defective.']},
 'J6':{'required_patterns':[r'missing|one less|short.{0,12}(?:light|item)|缺少|少发|漏发'],
       'conditions':['Confirm receipt contents from evidence; do not infer a warehouse error or authorize shipment.']},
}


def build_records(cells,source_file,source_sha256):
    by_cell={cell['cell']:cell['text'] for cell in cells}
    expected=set(HEADER_CELLS)|set(BODY_CELLS)
    if set(by_cell)!=expected or len(by_cell)!=len(cells):
        raise ValueError('unmapped_or_missing_light_source_cells')
    records=[]
    for number,coordinate in enumerate(BODY_CELLS,1):
        original=by_cell[coordinate]
        title,role,reason=DECISIONS[coordinate]
        excerpt=EXCERPTS.get(coordinate)
        if excerpt and excerpt not in original:
            raise ValueError('source_excerpt_not_found:'+coordinate)
        constraints={**CONSTRAINTS.get(coordinate,{})}
        reference_only=excerpt is None
        constraints.update(reference_only=reference_only,reason=reason)
        conditions=constraints.pop('conditions',[])
        kind='general_qa' if reference_only else 'general_technical'
        header=HEADINGS.get(coordinate)
        heading=by_cell.get(header)
        rid=f'l-{number:03}'
        source={'file':source_file,'sha256':source_sha256,'sheet':'灯','cell':coordinate,
                'heading_cell':header if heading else None}
        question=title
        if coordinate=='H2':
            question='One landscape light does not work and the customer requests a replacement. Ask for a photo of the reported problem.'
        if coordinate=='J6':
            question='One light is missing from the received order. Request a photo to verify the received contents.'
        records.append({'record_id':rid,'record_family':'light_templates_v1','group':'light_templates',
            'title':title,'question':question,'reply':original,'original_text':original,
            'source_record_ids':['light:'+coordinate],
            'sources':[{'record_id':'light:'+coordinate,'source':source,'source_quote':original}],
            'source_quotes':[original],'source_heading':heading,'content_role':role,
            'technical_excerpt':excerpt,'template_constraints':constraints,'required_conditions':conditions,
            'review_status':'approved','enabled':True,'execution_eligible':False,
            'scope_status':'source_trace_verified_scene_conditions_required','sku_ids':[],
            'scope_confirmation':{'kind':kind,'version':'light_templates_v1','source':source},
            'response_policy':{'trigger':'light_source_reference','transaction_execution':False},
            'content_review':{'date':'2026-11-22','basis':'exact source and conditional reference audit',
                'authorization':'User requested lighting template ingestion; prior template approval retained.',
                'scope':'indexing and reference retrieval, not product-policy or transaction eligibility'},
            'policy_source':'product_issue_reference handling measures; this source does not authorize remedies'})
    return records


def catalog(records):
    lines=['# 灯具模版编号与完整源文','',
           '20 个源正文单元格均保留。approved 表示来源核对及检索入库通过，不代表技术规格、交易资格或补发承诺自动成立。','']
    for row in records:
        src=row['sources'][0]['source']
        lines.extend([f"## {row['record_id']} {row['title']}",'',
            f"来源：模版.xlsx → {src['sheet']}!{src['cell']}；源标题：{row.get('source_heading') or '无独立标题'}",'',
            f"类型：{row['content_role']}；仅参考：{row['template_constraints']['reference_only']}。",'',
            '核对说明：'+row['template_constraints']['reason'],'',
            '当前可用技术/沟通片段：',row.get('technical_excerpt') or '无；保留完整来源，尚不作为技术步骤返回。','',
            '完整源文：','',row['original_text'],''])
    return '\n'.join(lines)
