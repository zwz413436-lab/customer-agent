"""Customer-visible formatting; source evidence stays in the internal workcard."""
import re


def internal_reply_labels(text):
    labels=[]
    for match in re.findall(r'\[\s*Problem\s*:[^\]\r\n]*\]',text or '',re.I):
        label={}
        for part in match[1:-1].split('|'):
            key,separator,value=part.partition(':')
            if separator and key.strip().lower() in ('problem','action','sku'):
                label[key.strip().lower()]=value.strip()[:200]
        labels.append(label)
    return labels


def customer_reply(text, *, preserve_template_format=False):
    text=re.sub(r'\[\s*Problem\s*:[^\]\r\n]*\]', '', text or '',flags=re.I)
    text=re.sub(r'\s*\[\d+\]', '', text)
    if preserve_template_format:
        return text
    text=re.sub(r'Best regards,\s*\n(?:Bob\s*\nSUNVIE Support Team|Sunvie Lighting After-Sales Team)\s*$', 'Best regards,\nLinda\nSUNVIE Support Team',text,flags=re.I)
    text=re.sub(r'[ \t]+\n','\n',text)
    text=re.sub(r'\n{3,}','\n\n',text).strip()
    return re.sub(r'^Dear[ \t]+[^,\r\n，:：]+[,，:：]', 'Dear Customer,', text, flags=re.I)
