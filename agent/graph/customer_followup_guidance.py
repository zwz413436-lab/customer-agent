"""User-confirmed followup owners; history supplies facts, never new execution."""
from datetime import datetime
from email.utils import parseaddr
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from .service_flow import current_customer_text, current_manual_review_quote


RULES = json.loads((Path(__file__).parents[1] / 'knowledge/customer_followup_guidance.json').read_text(encoding='utf-8'))
_NEW = re.compile(r'\b(?:cancel|instead|(?:another|new) order|different (?:product|order)|new address|wrong address|chargeback)\b', re.I)
_SHIP = re.compile(r'\bwe (?:will|have)\b[^.!?]{0,75}\b(?:replacement|reshipment)\b', re.I)
_PROGRESS = re.compile(r'\b(?:tracking|where is|where are|status|update|when will|not received)\b'
                       r'|\b(?:please )?send\b[^.!?]{0,20}\b(?:asap|as soon as possible)\b', re.I)


def _row(db, query, args):
    cur = db.execute(query, args)
    row = cur.fetchone()
    return dict(zip((col[0] for col in cur.description), row)) if row else None


def _current(db, state):
    row = _row(db, 'SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=?',
               (state.get('conversation_id'),state.get('message_id')))
    if not row or row['direction'] != '收' or current_customer_text(row['body_text'] or '') != current_customer_text(state.get('body_text') or ''):
        return None
    return row


def _contact_request(db, current):
    from .sent_diagnostic_followup import _subject_key
    from .return_intake import _mail_time
    parent = _row(db, 'SELECT rowid AS position,* FROM emails WHERE conversation_id=? AND message_id=?',
                  (current['conversation_id'],current['in_reply_to']))
    if not parent or parent['direction'] != '发':
        return None
    before, after = _mail_time(parent['email_time']), _mail_time(current['email_time'])
    if (not before or not after or (before,parent['position']) >= (after,current['position'])
            or parseaddr(parent['to_email'] or '')[1].casefold() != parseaddr(current['from_email'] or '')[1].casefold()
            or _subject_key(parent['subject']) != _subject_key(current['subject'])):
        return None
    latest = _row(db, '''SELECT message_id FROM emails WHERE conversation_id=? AND direction='发'
        AND (julianday(email_time),rowid)<(julianday(?),?) ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 1''',
        (current['conversation_id'],current['email_time'],current['position']))
    text = current_customer_text(parent['body_text'] or '')
    if (not latest or latest['message_id'] != parent['message_id'] or not re.search(r'\breplacement\b',text,re.I)
            or not all(re.search(pattern,text,re.I) for pattern in ('recipient name','shipping address','phone number'))):
        return None
    return parent


def _reported_contacts(text):
    # A receipt acknowledgement does not validate a country's postal format.
    # Labels are often concatenated by imported mail clients.
    normalized=re.sub(r'(?i)(recipient name|shipping address|phone(?: number)?)\s*:',r'\n\1:',text)
    fields={m[1].lower():m[2].strip(' -\r\n') for m in re.finditer(
        r'(?ims)^\s*(recipient name|shipping address|phone(?: number)?)\s*:\s*(.*?)'
        r'(?=^\s*(?:recipient name|shipping address|phone(?: number)?)\s*:|\Z)',normalized)}
    phone=fields.get('phone number') or fields.get('phone') or ''
    return bool(fields.get('recipient name') and len(fields.get('shipping address',''))>=10
                and re.search(r'\+?[\d(). -]{7,30}',phone))


def match(state, db=None):
    from app.config import get_settings
    from .human_review import needs_manual_review
    from .current_request_recovery import _history
    from .sent_case_continuation import _contacts
    if (not getattr(get_settings(),'service_fault_slot_pilot_enabled',False)
            or state.get('service_flow_mode') not in ('shadow','enforce') or state.get('error') or state.get('deferred')
            or state.get('intent') in ('D','E')
            or state.get('business_policy_enabled') or state.get('return_plan') or state.get('refund_plan')
            or (state.get('troubleshooting_progress') or {}).get('current') or needs_manual_review(state)):
        return None
    text = current_customer_text(state.get('body_text') or '')
    if not text or _NEW.search(text) or current_manual_review_quote(text):
        return None
    plan = {'source_message_id':state.get('message_id'), 'body_sha256':hashlib.sha256(text.encode()).hexdigest(),
            'rule_version':RULES['version']}
    if (re.search(r'\b(?:contractor|wholesale)\b',text,re.I)
            and re.search(r'\b(?:pricing|program|minimum purchase|buying|purchasing)\b',text,re.I)
            and re.search(r'\b(?:do you|does sunvie|wanted to see)\b[^.!?]{0,100}\b(?:offer|pricing|program|minimum)\b'
                          r'|\b(?:i am|i.m|we are) starting\b[^.!?]{0,65}\b(?:installation|lighting) business\b',text,re.I)):
        volume = any(re.search(r'\b\d+\s+(?:lights?|fixtures?|units?|kits?)\b',clause,re.I)
                     and not re.search(r'\b(?:bought|purchased|last|already)\b',clause,re.I)
                     for clause in re.split(r'[.!?\n]',text))
        frequency = bool(re.search(r'\b(?:every|per|each)\s+(?:week|month|quarter|year)\b|\b(?:weekly|monthly|quarterly|annually)\b',text,re.I))
        return {**plan,'kind':'contractor_pricing','missing_fields':
                ([] if volume else ['expected purchase volume']) + ([] if frequency else ['buying frequency'])}
    try:
        if db is None:
            from app.db import get_db
            db = get_db()
        current = _current(db,state)
        if not current:
            return None
        # Receipt is safe to acknowledge even when the parent delivery marker
        # is missing. That does not establish a sent offer or approval.
        if '?' not in text and not re.search(r'\b(?:pay|refund|return|broken|fault|problem|tracking)\b',text,re.I):
            address,phone = _contacts(text)
            if ((address and phone) or _reported_contacts(text)) and (parent := _contact_request(db,current)):
                from .order_identifiers import extract_order_ids
                if len(set(state.get('order_ids') or []) | set(extract_order_ids(text))
                       | set(extract_order_ids(current_customer_text(parent['body_text'] or '')))) > 1:
                    return None
                return {**plan,'kind':'shipping_contact_receipt','parent_message_id':parent['message_id'],
                        'parent_verification':'sent' if parent['send_status'] in ('sent','已发送') else 'delivery_unverified'}
        history = _history(db,state)
        if not history:
            return None
        parent = history[0]
        prior = current_customer_text(parent['body_text'] or '')
        from .sent_case_continuation import _CONDITION, _MEDIA_REQUEST
        shipment_confirmed = bool(_SHIP.search(prior) and not _CONDITION.search(prior)
            and not _MEDIA_REQUEST.search(prior)
            and not re.search(r'\b(?:as soon as|once|when)\b[^.!?]{0,65}\b(?:address|shipping details|phone)\b',prior,re.I))
        from .order_identifiers import extract_order_ids
        if len(set(state.get('order_ids') or []) | set(extract_order_ids(text)) | set(extract_order_ids(prior))) > 1:
            return None
        plan['parent_message_id'] = parent['message_id']
        if (shipment_confirmed and _PROGRESS.search(text)
                and not re.search(r'\b(?:broken|faulty|flickering|not working|refund|return)\b',text,re.I)):
            return {**plan,'kind':'replacement_progress'}
        payment = re.search(r'\bpayment link\b[^.!?]{0,40}?\b(\d{1,2})\s*%',prior,re.I)
        discount = re.search(r'\b(\d{1,2})\s*%\s*(?:discount|off)\b',prior,re.I)
        if (re.search(r'\boriginal order\b[^.!?]{0,50}\brefunded\b',prior,re.I)
                and payment and discount and int(payment[1])+int(discount[1])==100
                and re.search(r'\b(?:take|accept|choose)\b',text,re.I)
                and re.search(r'\b(?:pay|payment|link)\b',text,re.I)):
            rates = set(re.findall(r'\b(\d{1,2})\s*%',text))
            if rates and rates != {discount[1]}:
                return None
            links=[]
            for url in re.findall(r'https?://[^\s<>]+',prior):
                parsed=urlsplit(url)
                if parsed.scheme=='https' and parsed.hostname in ('sunvie.com','www.sunvie.com') and not parsed.username and '/invoices/' in parsed.path:
                    links.append(url)
            return {**plan,'kind':'adjusted_payment','discount_percent':discount[1],'payment_percent':payment[1],
                    'verified_payment_link':links[0] if len(set(links))==1 else None}
        if (shipment_confirmed and re.search(r'\btransformer\b[^.!?]{0,35}\breceived\b|\breceived\b[^.!?]{0,35}\btransformer\b',text,re.I)
                and re.search(r'\bwhat\b[^.!?]{0,35}\bdo with (?:the |my )?(?:broken|old|original) (?:one|unit|transformer)\b',text,re.I)
                and not re.search(r'\b(?:return label|send back|return the original|return the old|refund|not working|failed)\b',prior+'\n'+text,re.I)):
            moment=datetime.fromisoformat(current['email_time'])
            effective=datetime.fromisoformat(RULES['rules']['old_item_after_replacement']['effective_at'])
            if moment.tzinfo and moment>=effective:
                return {**plan,'kind':'old_item_after_replacement','policy_effective_at':effective.isoformat()}
    except (sqlite3.Error,OSError,ValueError,TypeError,KeyError):
        return None
    return None


def render(state, plan, db=None):
    from .human_review import internal_review
    if match(state,db) != plan:
        return internal_review({**state,'service_review_reason':'customer_followup_context_changed'})
    kind=plan['kind']
    if kind=='replacement_progress':
        from .after_sales_followup import render as progress
        try:
            result=progress(state,'replacement_progress',db)
            return {**result,'service_followup':{**result['service_followup'],
                'source_message_id':plan['source_message_id'],'parent_message_id':plan['parent_message_id'],
                'rule_version':plan['rule_version']}}
        except sqlite3.Error:
            return internal_review({**state,'service_review_reason':'replacement_record_unavailable'})
    stage,purpose='knowledge_reply','order_shipping'
    review=False
    if kind=='contractor_pricing':
        purpose='purchase'
        missing=plan['missing_fields']
        text=('Thank you for your interest in our contractor pricing program. Could you please share your '
              + ' and '.join(missing) + ' so we can assess your purchasing needs?' if missing else
              'Thank you for sharing your expected purchase volume and buying frequency for contractor pricing review.')
        review=not missing
    elif kind=='shipping_contact_receipt':
        stage='verifying_replacement_fulfillment'
        text='Thank you for your reply. We have received your delivery details for the replacement request.'
        review=True
    elif kind=='old_item_after_replacement':
        text='You do not need to send back the damaged item. Is the new transformer working properly?'
        purpose='warranty'
    else:
        stage,purpose,review='verifying_return_policy','return_refund',True
        text=f'Thank you for confirming that you would like to keep the item under the {plan["discount_percent"]}% discount arrangement we discussed.'
        if plan.get('verified_payment_link'):
            text+=' Please use the payment link for the adjusted amount: '+plan['verified_payment_link']
        else:
            text+=f' The payment link for the remaining {plan["payment_percent"]}% of the original amount needs to be verified before payment.'
    followup={**plan,'requires_human_review':review,'customer_reply_required':
              kind=='old_item_after_replacement' or kind=='contractor_pricing' and bool(plan['missing_fields']),
              'execution_authorized':False}
    if kind=='adjusted_payment' and not plan.get('verified_payment_link'):
        followup['missing_slot']='verified_adjusted_payment_link'
    result = {**state,'intent':'A','sub_intent':None,'service_stage':stage,'service_review_reason':kind,
            'service_stage_proposal':{'stage':stage,'reason':kind},'service_followup':followup,
            'service_classification':{'status':'ok','request_purpose':purpose,'issue_kind':'other','knowledge_needs':[],
                                      'missing_slots':plan.get('missing_fields',[])},
            'reply_draft':f'Dear Customer,\n\n{text}\n\nBest regards,\nLinda',
            'return_plan':None,'refund_plan':None}
    if kind=='old_item_after_replacement':
        from agent.rag.service_knowledge import _evidence
        rule=RULES['rules'][kind]
        entry=_evidence('用户确认的换新后旧件处理规则',rule['action'],RULES['version'],
                        'user_confirmed_policy',{'rule':kind,'effective_at':rule['effective_at']},
                        'verified','user_confirmed_case_handling_policy',kind)
        result['knowledge_result']={'status':'found','policy_evidence':[entry],
                                    'diagnostics':{'route':'user_confirmed_followup_guidance'}}
        result['rag_status']='found'
    return result
