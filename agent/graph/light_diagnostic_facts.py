"""Carry reported power and completed checks into the next bounded question."""
import re

from .diagnostic_followup import _reported_actions
from .service_flow import current_customer_text


def isolated_light_fault_quote(body):
    """Customer reports both verified fixture supply and a working spare."""
    assertions = []
    for clause in re.split(r'(?<=[.!?。！？])\s+|\n+', current_customer_text(body)):
        if re.search(r"[?？]|\b(?:if|whether|will|suppose)\b|如果|假如|"
                     r"\b(?:not|never|haven't|didn't|have not|did not)\b", clause, re.I):
            continue
        assertions.append(clause)
    text = ' '.join(assertions)
    supply = re.search(
        r'\b(?:verified|checked|confirmed|tested)\b[^.!?]{0,50}\btransformer\b'
        r'[^.!?]{0,35}\bwiring\b[^.!?]{0,40}\bworking\b'
        r'[^.!?]{0,35}\b(?:delivering|providing|supplying)\s+(?:the\s+)?voltage\b'
        r'[^.!?]{0,25}\b(?:fixture|lights?|lamps?)\b', text, re.I)
    spare = re.search(
        r'\b(?:tested|tried|connected)\s+(?:a|the|my)\s+spare\s+light\b'
        r'[^.!?]{0,75}\b(?:confirm\s+(?:that\s+)?it\s+was\s+working|it\s+(?:works|worked|lights up|lit up))\b', text, re.I)
    return ' '.join([supply[0], spare[0]]) if supply and spare else ''


def facts(body, history):
    messages = [current_customer_text(body), *(text for direction,text in history if direction == '收')]
    power = None
    reset = None
    direct = None
    light_fault = None
    for message in messages:
        if light_fault is None and (quote := isolated_light_fault_quote(message)):
            light_fault = {'quote':quote, 'verification':'customer_reported', 'result':'light_fault_confirmed'}
        clauses = re.split(r'(?<=[.!?])\s+|\n+',message)
        for index, clause in enumerate(clauses):
            if re.search(r'[?？]|\bif\b|\b(?:will|going to)\b',clause,re.I):
                continue
            total = re.search(r'\b(?:total\s*(?:load|wattage|power)?|load|wattage)\s*(?:is|of)?\s*[:=( ]*\s*(\d+(?:\.\d+)?)\s*w(?:atts?)?\b',clause,re.I)
            if power is None and total:
                power = {'watts':float(total[1]),'quote':clause.strip()}
            load = re.search(r'(\d+(?:\.\d+)?)\s*w(?:att)?s?\b.{0,28}?\bx\s*(\d+)\b',clause,re.I)
            if power is None and load:
                power = {'watts':float(load[1])*int(load[2]),'quote':clause.strip(),'basis':'reported_watts_times_count'}
            if reset is None and re.search(r'\b(?:i|we) (?:have )?(?:already )?(?:tried|pressed|pushed) (?:the )?reset button\b',clause,re.I):
                reset = {'kind':'reset_unspecified','quote':clause.strip(),'verification':'customer_reported'}
            if direct is None and re.search(r'\b(?:tested|connected|tried)\b|when connected',clause,re.I) and re.search(
                    r'directly.{0,25}transformer|single light|known.working light',clause,re.I) and not re.search(
                    r"\b(?:not|never|haven't|didn't)\b.{0,12}(?:test|connect|try)",clause,re.I):
                result = clause
                following = clauses[index+1] if index+1 < len(clauses) else ''
                if re.match(r'(?:it|the light|the output)\b',following,re.I) and not re.search(r'[?？]|\bif\b',following,re.I):
                    result += ' ' + following
                if re.search(r"\b(?:still dark|still dead|did not (?:light|work)|doesn't (?:light|work)|won't (?:light|work))\b",result,re.I):
                    direct = {'result':'failed','quote':result.strip(),'known_working':bool(re.search(r'known.working',clause,re.I))}
                elif re.search(r'\b(?:works?|lights? up|turns? on)\b',result,re.I):
                    direct = {'result':'working','quote':result.strip()}
        if reset is None:
            reset = next((a for a in _reported_actions(message) if a['kind'] in ('factory_reset','reset_unspecified')),None)
    return {'power':power,'reset':reset,'direct':direct,'light_fault':light_fault}


def pending_slot(facts, transformer):
    if facts.get('light_fault'):
        return 'replacement'
    if facts['direct']:
        if facts['direct']['result'] == 'working':
            return 'wiring'
        return 'transformer_replacement' if facts['direct'].get('known_working') else 'single_test' if transformer else 'replacement'
    if transformer and not facts['power']:
        return 'power'
    return 'direct_result'
