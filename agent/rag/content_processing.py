"""Source-anchored separation of knowledge and merchant transaction statements."""
import re


_COMMITMENT = re.compile(
    r"\b(?:we(?:'ll|\s+(?:will|can|shall|would|are\s+(?:happy|willing|ready)))|our team will)\b"
    r'.{0,100}\b(?:replace|send|ship|resend|refund|reimburse|offer|provide)\b'
    r'|\b(?:replace\s+it\s+for\s+you|free\s+replacement|offer\s+(?:you\s+)?(?:a\s+)?refund)\b'
    r'|(?:我们|我司).{0,35}(?:免费|退款|补发|更换|寄送|寄出|发货|发送.{0,15}(?:替换|新的?|感器|产品))', re.I)
_TRADE = re.compile(r'\b(?:refund|reimbursement|discount|resend)\b|退款|补发|折扣|退货运费', re.I)
_POLICY = re.compile(r'\bwarranty\b|保修|质保', re.I)
_DENIAL = re.compile(r"\bwe\s+(?:do\s+not|don.t|cannot|can.t|are\s+unable\s+to)\s+"
    r'(?:offer|provide|send|arrange).{0,50}\b(?:replacements?|refunds?|reimbursements?)\b|'
    r'(?:不提供|无法提供|不能提供).{0,15}(?:免费更换|补发|退款)',re.I)
_FULFILLMENT = re.compile(r'\b(?:shipping|delivery)\s+address\b|'
    r'\b(?:provide|share|confirm).{0,40}\b(?:address and phone|phone number for shipping)\b|收货地址',re.I)
_GREETING = re.compile(r'^(?:dear\b.*|(?:thanks?|thank you|greetings|good (?:day|morning)|best wishes|kind regards)\b.*|\d+[.)]?)$', re.I)


def separate_content(text):
    """Keep exact original spans. Never turn a merchant promise into an action."""
    text=text or ''
    cuts=[0,*[m.end() for m in re.finditer(r'\n+|(?<=[.!?。！？])\s+|(?=,\s*(?:and\s+)?(?:if\b|we\b))',text,re.I)],len(text)]
    segments=[]
    for start,end in zip(cuts,cuts[1:]):
        original=text[start:end]
        if not original.strip():continue
        kind=('policy' if _DENIAL.search(original) else
              'transaction' if _COMMITMENT.search(original) or _TRADE.search(original) or _FULFILLMENT.search(original)
              else 'policy' if _POLICY.search(original) else 'technical')
        segments.append({'kind':kind,'start':start,'end':end,'text':original})
    for index,segment in enumerate(segments[:-1]):
        if (segment['kind']=='technical' and re.match(r'^\s*(?:if\b|如果)',segment['text'],re.I)
                and segments[index+1]['kind']=='transaction'):
            segment['kind']='transaction'
    technical=''.join(s['text'] for s in segments if s['kind']=='technical').strip().rstrip(', ')
    meaningful=[s for s in segments if s['kind']=='technical' and
        not _GREETING.fullmatch(s['text'].strip()) and len(re.findall(r'[A-Za-z\u3400-\u9fff]',s['text']))>3]
    return {'technical_text':technical if meaningful else '',
        'transaction_statements':[s for s in segments if s['kind']=='transaction'],
        'policy_statements':[s for s in segments if s['kind']=='policy'],
        'segments':segments,'source_text':text}
