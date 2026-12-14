"""Source-anchored customer observations; never diagnoses or completed checks."""
import re


def _assertions(text):
    def quoted(match):
        return match[0] if re.fullmatch(r'["“‘](?:OFF|ON|AUTO|[2468]H)["”’]',match[0],re.I) else ' '*len(match[0])
    return re.sub(r'"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’',quoted,text)


def normalize_symptoms(query):
    observations=[]
    patterns={
        'lights_stay_on':r"(?:will not|won.t|cannot|can.t|does not|doesn.t)\s+(?:shut|turn|switch)\s+off|\bsta(?:y|ys)\s+on\b|无法关闭|一直亮",
        'countdown_mode':r'\b(?:[248]|eight|four|two)\s*(?:hours?|h)\s*(?:mode|setting|timer)?\b|倒计时',
        'no_output_voltage':r'\bno\s+(?:output(?:\s+voltage)?|voltage)\b|\b(?:reads?|measured)\s+0(?:\.0+)?\s*(?:V\b|volts?\b)|无输出(?:电压)?',
        'voltage_measurement_unavailable':r'(?:cannot|can.t|unable to)\s+measure\s+(?:the\s+)?voltage|无法测量电压',
        'off_red_flash':r'\bOFF\b.{0,45}(?:flash\w*.{0,15}red|red.{0,15}flash\w*)|OFF.{0,15}红.{0,10}闪',
        'dusk_failure':r'(?:did not|does not|didn.t|doesn.t|won.t|will not)\s+(?:come|turn|light|switch)(?:\s+on|\s+up)?.{0,20}\bdusk\b|黄昏.{0,10}不亮',
        'lights_off':r'\b(?:lights?|lamps?|fixtures?)\b.{0,55}\b(?:will not|won.t|would not|wouldn.t|do not|don.t|does not|doesn.t|did not|didn.t|cannot|can.t)\s+(?:come on|turn on|light up|work)'
            r'|\bnone of (?:them|the (?:lights?|lamps?)|my (?:lights?|lamps?))\s+(?:will\s+)?(?:turn on|come on|work)'
            r'|\b(?:lights?|lamps?)\b.{0,20}\b(?:stay|stayed|remain|remained)\s+(?:off|dark)\b|(?:所有灯|灯具?|灯泡).{0,12}(?:不亮|没亮|未亮|不工作)',
        'display_blank':r'\b(?:display|screen|control panel)\b.{0,25}\b(?:blank|dark|unlit|not lit|not lighting up)\b'
            r'|\bno lights?\s+(?:or anything showing\s+)?(?:in|on)\s+(?:the\s+)?(?:screen|display)\b|(?:显示屏|屏幕|面板).{0,12}(?:不亮|无显示|黑屏)',
        'no_power_to_lights':r'(?:does not|doesn.t|will not|won.t)\s+(?:transmit|send|supply|deliver)\s+power\s+to\s+(?:the\s+)?lights?'
            r'|\bno power\s+(?:gets?\s+)?to\s+(?:the\s+)?lights?\b|无法.{0,8}(?:向灯|给灯).{0,5}供电',
        'lights_flickering':r'\b(?:lights?|lamps?|fixtures?)\b.{0,50}\bflicker\w*\b|\bflicker\w*\b.{0,25}\b(?:lights?|lamps?)\b|灯.{0,12}闪烁',
        'display_flashing':r'\b(?:screen|display|panel)\b.{0,35}\b(?:flash|blink|flicker)\w*\b|(?:显示屏|屏幕|面板).{0,15}闪',
        'partial_light_failure':r'\b(?:one|two|some|single|\d+)\s+(?:of (?:my |the )?(?:\w+ )?|\w+ )?(?:lights?|lamps?|fixtures?)\b.{0,65}'
            r'(?:not work|doesn.t work|don.t work|stopped working|(?:do(?:es)?|will|can)(?:\s+not|n.t)\s+(?:work|turn on|come on))',
    }
    for clause in re.split(r'(?<=[.!?。！？])\s+|\n+',query or ''):
        evidence_clause=clause;clause=_assertions(clause)
        if not clause or '?' in clause or re.search(r'^\s*(?:if\b|如果)|you (?:said|wrote)|(?:manual|instructions?) (?:says?|states?)',clause,re.I):continue
        for tag,pattern in patterns.items():
            if not re.search(pattern,clause,re.I):continue
            if tag=='lights_stay_on' and re.search(r'no longer\s+stay|(?:not|never|doesn.t|don.t)\s+stay|不再一直亮',clause,re.I):continue
            if tag=='off_red_flash' and re.search(r'not\s+(?:flash|blink)|(?:doesn.t|isn.t|never)\s+(?:flash|blink)|stopped flashing|不闪',clause,re.I):continue
            if tag=='no_output_voltage' and re.search(r'not\s+(?:true|correct).{0,15}no output|no longer.{0,10}no output',clause,re.I):continue
            if tag=='display_blank' and re.search(r'(?:not|never|isn.t|wasn.t)\s+(?:blank|dark|unlit)|不是黑屏|屏幕.{0,6}正常',clause,re.I):continue
            if tag=='lights_flickering' and re.search(r'(?:not|never|aren.t|isn.t|no longer)\s+flicker|stopped flickering|不闪|不再闪',clause,re.I):continue
            if tag=='display_flashing' and re.search(r'(?:not|never|isn.t)\s+(?:flash|blink|flicker)|stopped (?:flashing|blinking|flickering)|不闪|不再闪',clause,re.I):continue
            if tag=='partial_light_failure':
                match=re.search(pattern,clause,re.I)
                if re.search(r'\b(?:all|both|none)\b.{0,30}$',clause[:match.start()],re.I) or re.search(r'\b(?:not|no|none)\s+(?:one|any|single)\b',clause,re.I):continue
            if tag=='lights_off' and re.search(r'not\s+(?:true|correct).{0,25}(?:lights?|lamps?)|(?:don.t|do not|never)\s+(?:stay|remain)\s+off',clause,re.I):continue
            if tag=='countdown_mode' and not re.search(r'mode|timer|setting|stuck|shut|turn|stay|模式|倒计时',clause,re.I):continue
            observations.append({'tag':tag,'quote':evidence_clause,'subject':'transformer' if re.search('transformer|变压器',clause,re.I) else 'reported_device',
                'action':tag,'state':'customer_reported','negation':bool(re.search(r'\bnot\b|n.t|cannot|\bno\b|不|无',clause,re.I)),
                'time_conditions':re.findall(r'\b\d+\s*(?:hours?|h)\b|\bdusk\b',clause,re.I)})
    recoveries=[]
    light_recovery=r'\b(?:now\s+)?(?:they|(?:all |the )?lights?)\s+(?:are\s+)?(?:work(?:ing)?|lighting up|turning on)\s+(?:normally(?:\s+now)?|now)\b|灯.{0,6}恢复正常'
    for pattern,tag in [(r'(?:stopped|no longer)\s+(?:flashing|blinking)|不再闪','off_red_flash'),
                        (r'(?:voltage|output)\s+(?:is\s+)?(?:normal|restored)|电压恢复正常','no_output_voltage'),
                        (light_recovery,'lights_off'),(light_recovery,'partial_light_failure'),
                        (light_recovery+'|不再闪','lights_flickering'),
                        (r'(?:screen|display)\s+(?:is\s+)?(?:working|lit)\s+(?:normally\s+)?now|显示屏恢复正常','display_flashing'),
                        (r'(?:screen|display)\s+(?:is\s+)?(?:working|lit)\s+(?:normally\s+)?now|显示屏恢复正常','display_blank')]:
        for recovery in re.finditer(pattern,_assertions(query or ''),re.I):
            removed=[o for o in observations if o['tag']==tag and (query or '').find(o['quote'])<recovery.start()]
            for observation in removed:observations.remove(observation)
            if removed:recoveries.append({'tag':tag,'state':'resolved','quote':recovery[0]})
    tags=list(dict.fromkeys(o['tag'] for o in observations))
    if 'dusk_failure' in tags:tags.append('lights_off')
    return {'original_query':query,'tags':tags,'observations':observations,'resolved_observations':recoveries}

def expanded_queries(query):
    normalized=normalize_symptoms(query)
    phrases={'lights_stay_on':'lights will not turn off','countdown_mode':'countdown mode',
        'no_output_voltage':'no output voltage','off_red_flash':'OFF indicator flashing red',
        'dusk_failure':'lights do not turn on at dusk','voltage_measurement_unavailable':'unable to measure voltage',
        'lights_off':'lights do not turn on','display_blank':'display screen is blank',
        'no_power_to_lights':'no power to the lights','lights_flickering':'lights flickering','display_flashing':'display flashing'}
    expansion='; '.join(phrases[t] for t in normalized['tags'] if t in phrases)
    if expansion and re.search(r'transformer|变压器',query,re.I):expansion='transformer; '+expansion
    if 'no_power_to_lights' in normalized['tags'] and re.search(r'\btimers?\b', query, re.I):
        context = []
        if re.search(r'\btimers?\b[^.!?]{0,80}\bstopped working\b|\bboth stopped working\b', query, re.I):
            context.append('timers stopped working')
        if re.search(r'\bhave power getting to the unit\b|\bpower reaches the unit\b', query, re.I):
            context.append('power reaches unit')
        if re.search(r"\bI(?:['’]ve| have) bypassed the photo\s*cell\b", query, re.I):
            context.append('bypassed photo cell')
        if re.search(r'\btried manual mode\b', query, re.I) and not re.search(r"\b(?:never|haven['’]t|didn['’]t|not) tried manual mode\b", query, re.I):
            context.append('tried manual mode')
        if context:
            expansion = ' '.join([*context, expansion])
    return [query]+([expansion] if expansion else [])
