"""Build the mail system's template 2.0 index with traceable source spans."""
import hashlib
import re


# Exact source spans: retain all templates, but use technical/clarification
# fragments in troubleshooting without treating example transactions as facts.
EXCERPTS = {
    8: ('Please provide your order number', 'Please rest assured'),
    9: ('Please provide your Amazon order number', 'Please rest assured'),
    36: ('Kindly check if', 'Thanks and looking forward'),
    51: ('We would greatly appreciate it', 'Please provide your address'),
    52: ('We would greatly appreciate it', 'Please provide your address'),
    54: ('We recommend using the black remote', 'If you still have problems'),
    68: ('We recommend holding down', 'We would greatly appreciate it'),
    69: ('1.We suggest', 'Please inform us of your test results'),
    78: ('We would greatly appreciate it', 'Please rest assured'),
    79: ('We recommend holding down', 'If the problem persists'),
    82: ('Please provide a link', 'We will provide you'),
    90: ('Please provide a detailed description', 'If the light only fails'),
    98: ('Could you please share your order number', 'Please rest assured'),
    99: ('Please provide your order number', 'Please rest assured'),
    101: ('Step 1', 'Step 2'),
    107: ('Could you please share what happened', 'Please note that the product'),
    109: ('We would also greatly appreciate it', 'Please rest assured'),
    105: ('Please send us a screenshot', 'Once we verify'),
    110: ('Could you please share your order number', 'In addition,'),
    112: ('1. How many connectors', 'Your feedback is highly valuable'),
    115: ('2. A detailed description', 'Quick tip to help diagnose'),
    116: ('To help us identify', 'If it still fails to light up'),
    117: ('Please first follow', 'Kindly let me know'),
    119: ('A detailed description of the problem', '2. Related photos'),
    120: ('We recommend holding down', 'Please let us know your test results'),
    122: ('How to reset:', 'If you have any other questions'),
    125: ('Could you please provide', 'Kindly test:'),
    126: ('Could you kindly advise', 'Your cooperation'),
    130: ('If you have confirmed', 'Thank you for your patience'),
}


def sanitize_body(template_id, body):
    redactions=[]
    if template_id in (21,74):
        prefix=(r'(Please confirm the address information:\s*\n)' if template_id==21 else
                r'(Please confirm your address information and we will send a return label:\s*\n)')
        end=r'(?=We promise)' if template_id==21 else r'(?=Which of the above)'
        body,count=re.subn(prefix+r'.*?'+end,
            r'\1[Recipient name]\n[Shipping address]\n[Phone number]\n\n',body,flags=re.S)
        if count!=1:raise ValueError('unrecognized_recipient_example_layout')
        redactions.append('example_recipient_name_address_phone')
    if template_id in (70,71,96,123):
        matches=re.findall(r'Tracking [Nn]umber:\s*([A-Z0-9-]+)',body)
        if len(matches)!=1:raise ValueError('unrecognized_tracking_example_layout')
        body=body.replace(matches[0],'[Tracking number]')
        redactions.append('example_tracking_number')
    if template_id==92:
        body,count=re.subn(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[Video access account]',body)
        if count!=1:raise ValueError('unrecognized_video_account_layout')
        redactions.append('example_video_access_account')
    if template_id==128:
        body,count=re.subn(r'(discount code:\s*)[A-Z0-9-]+',r'\1[Discount code]',body)
        if count!=1:raise ValueError('unrecognized_discount_code_layout')
        redactions.append('example_discount_code')
    return body,redactions


def build_records(templates, source_sha256):
    result=[];seen=set()
    for source in templates:
        tid=source['id']
        if type(tid) is not int or tid<1:raise ValueError('invalid_template_id')
        if tid in seen:raise ValueError('duplicate_template_id')
        seen.add(tid)
        if not source['title'].strip() or not source['body'].strip():raise ValueError('empty_template')
        body,redactions=sanitize_body(tid,source['body'])
        excerpt=None
        if tid in EXCERPTS:
            start,end=EXCERPTS[tid]
            if body.count(start)!=1 or body.count(end)!=1:raise ValueError(f'excerpt_layout_changed:{tid}')
            excerpt=body[body.index(start):body.index(end)].strip()
            if not excerpt or excerpt not in body:raise ValueError('invalid_source_excerpt')
        constraints={'reference_only':not bool(excerpt)}
        family='general'
        if tid in (8,9,98,99,110):
            constraints.update(required_reported_context=['purchase_support'],missing_order_required=True)
            if tid==9:constraints['required_reported_context'].append('amazon_purchase')
        elif tid in (36,105):
            constraints['required_reported_context']=['order_identifier_issue']
            if tid==36:
                constraints['required_reported_context'].append('amazon_purchase')
                constraints['provided_order_required']=True
        elif tid==82:
            constraints['required_patterns']=[r'connector|接线器|连接器']
        elif tid==112:
            constraints['required_patterns']=[r'connector|接线器|连接器']
            constraints['required_reported_context']=['reported_fault']
        elif tid==126:
            constraints['required_reported_context']=['broken_pin_reported']
        elif tid in (54,):
            constraints.update(required_reported_context=['black_remote_range_issue'])
        elif tid in (68,79,117,120):
            constraints['required_reported_context']=['transformer_fault']
            family='transformer'
            if tid==120:
                constraints['any_facts']=['no_output_voltage']
        elif tid in (69,122,130):
            constraints['required_reported_context']=['transformer_fault']
            family='transformer'
            if tid==69:constraints['any_facts']=['auto_mode','reported_photocell_issue']
            if tid==130:
                constraints['all_facts']=['countdown_mode','lights_stay_on']
        elif tid in (90,115):
            constraints['required_patterns']=[r'photocell|photo[\s-]*eye|sensor|光感']
            constraints['required_reported_context']=['reported_fault']
        elif tid in (116,125):
            constraints['any_facts']=['partial_light_failure','lights_off']
            family='low_voltage_light'
        elif tid==101:
            constraints['required_reported_context']=['transformer_fault']
            family='transformer'
        elif excerpt:
            constraints['required_reported_context']=['reported_fault']
        from .content_processing import separate_content
        separated=separate_content(body)
        if excerpt:
            excerpt=separate_content(excerpt)['technical_text']
            if not excerpt:raise ValueError('empty_technical_excerpt_after_separation')
        source_evidence={'type':'mail_system_template','template_id':tid,'source_sha256':source_sha256,
                         'endpoint':'/api/templates'}
        row={'record_id':f'm2-{tid:06d}','record_family':'mail_templates_v2','group':'mail_templates_v2',
             'source_template_id':tid,'title':source['title'],'subject':source.get('subject',''),
             'question':source['title'],'reply':excerpt or body,'source_reply':body,'original_text':body,
             'technical_excerpt':excerpt,'source_product_family':family,
             'information_request':tid in (8,9,36,51,52,78,82,90,98,99,105,107,109,110,112,115,119,125,126),
             'isolated_transactions':separated['transaction_statements'],
             'isolated_policies':separated['policy_statements'],
             'mailbox_email':source.get('mailbox_email'),
             'attachments':[a.strip() for a in (source.get('attachment') or '').split(',') if a.strip()],
             'source_body_sha256':hashlib.sha256(source['body'].encode()).hexdigest(),
             'redactions':redactions,'sources':[{'record_id':str(tid),'source':source_evidence,'source_quote':body}],
             'source_record_ids':[str(tid)],'source_quotes':[body],
             'sku_ids':[],'enabled':True,'review_status':'user_approved','execution_eligible':False,
             'scope_status':'source_reference_scene_conditions_required',
             'scope_confirmation':{'kind':'general_technical','version':'mail_templates_v2','source':source_evidence},
             'template_constraints':constraints,
             'response_policy':{'transaction_execution':False,'trigger':'mail_template_v2_reference',
                                'policy_source':'Existing business policy and verified current order facts'},
             'content_review':{'date':'2026-11-23','authorization':'User requested enabling template 2.0 and keeping the old library disabled.',
                               'scope':'Source export and retrieval reference; existing business checks remain in force'}}
        if tid in (69,122,130):
            from .candidate_evaluation import power_values
            row['product_constraints']={'power_w':[60,100]}
            row['power_scope_confirmation']={
                'status':'user_confirmed','record_id':row['record_id'],
                'source_body_sha256':row['source_body_sha256'],
                'original_power_w':power_values(source['title']),
                'applicable_power_w':[60,100],'confirmed_at':'2026-11-24',
                'confirmation':'User confirmed all current templates mentioning 60W apply to both 60W and 100W.'}
        if tid==116:
            start=body.index('Also, could you share some photos')
            end=body.index('Thank you very much',start)
            row['clarification_excerpt']=body[start:end].strip()
        from .template_retrieval_profile import build_profile
        row['retrieval_profile']=build_profile(row)
        result.append(row)
    return result
