"""Conservative scene/state guards, separate from SKU and relevance scoring.

Facts here are customer-reported observations, never verified diagnosis or plan
completion. Conflict IDs link to the retained manual-review source packet.
"""
import re

CONFLICT_GROUPS={
    **dict.fromkeys(['s-041','s-052','s-068','s-071'],'C01'),
    's-028':'C02',**dict.fromkeys(['s-062','s-065'],'C03'),'s-043':'C04',
    **dict.fromkeys(['s-056','s-070'],'C05'),'s-061':'C06'}

# Requirements follow the actual scenario/predecessor in source text, not the
# common reset/sensor words shared by otherwise unrelated procedures.
REQUIRES={
    's-022':('reported_photocell_issue',),
    **dict.fromkeys(['s-031','s-041','s-052','s-053','s-060','s-068','s-071','s-072'],('lights_stay_on',)),
    's-080':('lights_stay_on','four_hour_mode','dusk_on'),
    's-079':('lights_off','auto_mode'),
    's-021':('lights_off','countdown_mode'),
    **dict.fromkeys(['s-037','s-038','s-039'],('lights_off','all_modes_reported')),
    **dict.fromkeys(['s-014','s-047'],('off_red_flash',)),
    **dict.fromkeys(['s-062','s-063','s-065','s-066'],('breaker_trip',)),
    **dict.fromkeys(['s-004','s-018','s-040','s-056','s-070'],('no_output_voltage',)),
    's-032':('voltage_topic',),'s-033':('voltage_measured','no_output_voltage'),
    's-029':('prior_media_diagnosis_verified',),
    's-048':('single_light_off_not_flashing',),
    **dict.fromkeys(['s-036','s-042'],('twelve_lights_reported',)),
    's-028':('other_working_transformer_reported',),'s-045':('other_working_transformer_reported',),
    's-058':('dual_one_zone_dark',),
    's-059':('dual_one_zone_dark','transformer_fault_isolated'),
    **dict.fromkeys(['s-017','s-024','s-025','s-026','s-027','s-044','s-064','s-067','s-075'],('auto_mode',)),
    's-009':('countdown_mode',)}


def observed_facts(text):
    from agent.graph.service_flow import current_customer_text
    text=current_customer_text(text or '')
    assertions=re.sub(r'"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’','',text)
    clauses=[]
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n+',assertions):
        if (not clause or '?' in clause or '？' in clause
                or re.search(r'^\s*(?:if\b|如果|假如)|your (?:instructions?|email|message)|you (?:said|wrote)|(?:the|a) manual (?:says|states)',clause,re.I)):
            continue
        clauses.append(clause)
    facts={}
    def add(name,quote):
        # Retain a contiguous original excerpt even when quoted assertions were masked.
        facts.setdefault(name,{'quote':quote.strip() if quote.strip() in text else text,'verification':'customer_reported'})
    # Imported mail wraps a single observation onto several physical lines.
    # An exception to an otherwise working set reports a failed light, not a
    # completed isolation test or a confirmed cause.
    for clause in re.split(r'(?<=[.!?。！？])\s*|\n\s*\n+', assertions):
        match = re.search(r'\b(?:all|the rest)\s+(?:of\s+)?(?:the\s+|my\s+|our\s+)?lights?\s+'
            r'(?:(?:have\s+)?worked|work|are working)\s+(?:normally\s+|fine\s+)?except\s+(?:for\s+)?'
            r'(?:one|two|some|\d+)\s+(?:of\s+(?:the\s+|my\s+|our\s+))?'
            r'(?:(?:pathway|path|spot|landscape)\s+)?lights?\b', clause, re.I)
        if (match and '?' not in clause and '？' not in clause
                and not re.search(r'\b(?:if|unless|suppose|hypothetically|not|never)\b|'
                    r'manual (?:says|states)|you (?:said|wrote)|如果|假如', clause[:match.start()], re.I)):
            add('partial_light_failure', clause)
    for clause in clauses:
        def has(pattern):return bool(re.search(pattern,clause,re.I))
        if has(r'(?:photocell|photoeye|sensor|光感).{0,65}(?:stopped working|not working|isn.t working|doesn.t work|don.t work|失效|不工作|故障)'):
            add('reported_photocell_issue',clause)
        if (has(r'\b(?:one|two|some|single|\d+)\s+(?:of (?:my |the )?(?:\w+ )?|\w+ )?lights?\b.{0,65}'
               r'(?:don.t work|doesn.t work|not work|stopped working|do(?:es)? not (?:work|turn on))'
               r'|(?:其中|部分|一盏|一只).{0,12}(?:不亮|不工作)')
                and not has(r'\b(?:not|no|none)\s+(?:one|any|single)\b'
                            r'|\b(?:all|both|none)\b.{0,30}\blights?\b.{0,30}(?:not work|don.t work|do not work|stopped working)'
                            r'|所有灯.{0,10}(?:不亮|不工作)')):
            add('partial_light_failure',clause)
        if has(r'(?:display|screen|numbers).{0,45}(?:flash|blink)|(?:显示屏|数字).{0,20}(?:闪|乱跳)') and not has(r'not (?:flash|blink)|没有闪|不闪'):
            add('display_flashing',clause)
        if has(r'(?:lights?|lamps?).{0,55}(?:do(?:es)? not (?:work|turn on|light)|don.t (?:work|turn on|light)|doesn.t work|stay(?:s)? off|remain(?:s)? (?:off|dark)|not work|never (?:light|turn on))|(?:no|none of).{0,40}(?:lights?|lamps?).{0,25}turn on|(?:灯具?|灯泡).{0,15}(?:不亮|没亮|未亮)|zone\s*[12].{0,20}(?:dark|off)'):
            add('lights_off',clause)
        if has(r'\bstay(?:s)? on\b|\bstill on\b|\bremain(?:s)? (?:on|illuminated)\b|\b(?:will|does|do) not (?:turn|switch) off\b|不熄灭|不灭|一直亮|无法关闭') and not has(r'(?:not|never|don.t|doesn.t)\s+(?:stay|remain|keep)|不会一直亮|没有一直亮'):
            add('lights_stay_on',clause)
        if has(r'\b4H\b|four.hour|四小时|4小时'):add('four_hour_mode',clause)
        if has(r'\b[2468]H\b|countdown|倒计时'):add('countdown_mode',clause)
        if has(r'\bAUTO\b|automatic mode|自动模式'):add('auto_mode',clause)
        if has(r'(?:turn|come|switch).{0,15}on.{0,20}dusk|黄昏.{0,15}(?:亮|开启)'):add('dusk_on',clause)
        if has(r'any mode|all modes|every mode|任何模式|所有模式'):add('all_modes_reported',clause)
        if has(r'\bOFF\b.{0,70}(?:flash|blink).{0,15}red|\bOFF\b.{0,70}red.{0,15}(?:flash|blink)|OFF.{0,15}红.{0,10}闪') and not has(r'not flash|stopped flashing|不闪'):
            add('off_red_flash',clause)
        if has(r'\b(?:breaker|transformer)\b.{0,30}\btrip(?:s|ped|ping)?\b|跳闸') and not has(r'(?:not|never|doesn.t|didn.t)\s+trip|不跳闸|没有跳闸|从未跳闸'):
            add('breaker_trip',clause)
        if has(r'voltage|voltmeter|multimeter|\bvolts?\b|测压|电压|万用表'):
            add('voltage_topic',clause)
            if has(r'no output voltage|no voltage|zero volts?|\b0(?:\.0+)?\s*(?:v|volts?)\b|voltage.{0,20}(?:zero|\b0\b)|没有输出电压|无输出电压|电压.{0,10}(?:为?0|零)') and not has(r'(?:not|never|isn.t)\s+(?:zero|0)|voltage.{0,15}normal|不是0|电压正常'):
                add('no_output_voltage',clause)
            if has(r'\b(?:I|we)\b.{0,20}(?:measured|tested|checked).{0,30}(?:voltage|output)|(?:voltmeter|multimeter).{0,20}reads|我.{0,15}(?:测量|测过|测了).{0,10}(?:电压|输出)') and not has(r'(?:not|never|haven.t|didn.t).{0,20}(?:measur|test|check)|没有.{0,10}测|未.{0,5}测'):
                add('voltage_measured',clause)
        if has(r'(?:one|single) light') and has(r'\bOFF\b|indicator') and has(r'stopped flashing|not flash|doesn.t flash'):
            add('single_light_off_not_flashing',clause)
        if has(r'\b12 lights?\b|twelve lights|12盏|十二盏'):add('twelve_lights_reported',clause)
        if has(r'(?:other|another|second) (?:working )?transformer') and has(r'works|working|normal') and not has(r'(?:not|don.t|never)\s+have|no (?:other|another|second)|(?:other|another|second).{0,30}(?:not work|isn.t working)|没有.{0,12}(?:其他|另一|别的).{0,5}变压器'):
            add('other_working_transformer_reported',clause)
    combined=' '.join(clauses)
    if re.search(r'\bnow\b.{0,20}\b(?:all )?lights?\b.{0,15}\bwork(?:s|ing)?\s+(?:normally|again|now)\b'
                 r'|现在.{0,15}(?:灯|灯具).{0,10}(?:正常|恢复)',combined,re.I):
        facts.pop('partial_light_failure',None)
    failed_zones = {}
    for clause in clauses:
        for match in re.finditer(
            r'\bzon(?:e|ed)\s*([12])\b(?:(?!\bzone[d]?\s*[12]\b).){0,30}?'
            r'(?:\b(?:not work(?:ing)?|doesn.t work|stopped working|stays? (?:off|dark)|won.t (?:come|turn) on)\b'
            r'|\b(?:is|remains?|went)\s+(?:off|dark|dead)\b)', clause, re.I
        ):
            failed_zones.setdefault(int(match[1]), clause)
        for match in re.finditer(r'(?:第?([12一二])区|区域([12]))[^，。]{0,12}?(?:不亮|不工作)', clause):
            failed_zones.setdefault({'1':1,'一':1,'2':2,'二':2}[match[1] or match[2]], clause)
    system_fault = re.search(
        r'\b(?:both zones|all zones)\b[^.!?]{0,40}\b(?:not work|dark|off|dead|won.t)\b'
        r'|\bneither zone\b[^.!?]{0,30}\b(?:works?|lights? up|turns? on)\b'
        r'|\b(?:the )?(?:transformer|unit)\s+(?:has no power|won.t power on|is completely dead)\b'
        r'|(?:两区|两个区|两个区域|整机)[^。！？]{0,12}(?:不亮|不工作|没电)', combined, re.I)
    if not system_fault and len(failed_zones) == 1:
        zone, quote = next(iter(failed_zones.items()))
        add('dual_one_zone_dark', quote)
        facts['dual_one_zone_dark']['affected_zone'] = zone
    if 'dual_one_zone_dark' in facts and re.search(
            r'\b(?:after|when) (?:i |we )?(?:swapp(?:ed|ing)|switch(?:ed|ing))[^.!?]{0,85}'
            r'\b(?:fault|problem|failure)\s+(?:stayed|remained)\s+(?:on|with)\s+the same (?:transformer )?output\b',
            combined, re.I):
        add('transformer_fault_isolated', combined)
    from .symptom_normalization import normalize_symptoms
    normalized=normalize_symptoms(text)
    for resolved in normalized['resolved_observations']:facts.pop(resolved['tag'],None)
    if 'dusk_failure' in normalized['tags']:facts.pop('dusk_on',None)
    if re.search(r'no longer\s+stay|(?:not|never|doesn.t|don.t)\s+stay',text,re.I):facts.pop('lights_stay_on',None)
    for tag in normalized['tags']:
        observation=next((o for o in normalized['observations'] if o['tag']==tag),None)
        add(tag,observation['quote'] if observation else text)
    partial = facts.get('partial_light_failure')
    if partial and any(text.find(clause) > text.find(partial['quote']) and re.search(
            r'\b(?:now\s+)?(?:they|(?:all |the )?lights?)\s+(?:are\s+)?'
            r'(?:work(?:ing)?|lighting up|turning on)\s+(?:normally(?:\s+now)?|now)\b', clause, re.I)
            for clause in clauses):
        facts.pop('partial_light_failure', None)
    return facts


def assess_applicability(row,facts):
    rid=row['record_id'];required=list(REQUIRES.get(rid,()))
    result={'status':'eligible','required_facts':required,'missing_facts':[],
        'specificity':len(required),'facts_basis':'current_customer_report_not_verified_completion'}
    if rid in CONFLICT_GROUPS:
        from .template_resolutions import resolution_version
        decision=row.get('resolution') or {}
        if (decision.get('resolution_version')!=resolution_version
                or decision.get('decision_group')!=CONFLICT_GROUPS[rid]):
            return {**result,'status':'source_conflict','conflict_group':CONFLICT_GROUPS[rid]}
        result['resolved_source_group']=CONFLICT_GROUPS[rid]
    opposite=(('lights_stay_on' in required and 'lights_off' in facts and 'lights_stay_on' not in facts)
              or ('lights_off' in required and 'lights_stay_on' in facts and 'lights_off' not in facts))
    if opposite:return {**result,'status':'scene_mismatch'}
    missing=[name for name in required if name not in facts]
    if missing:return {**result,'status':'missing_context','missing_facts':missing}
    return result
