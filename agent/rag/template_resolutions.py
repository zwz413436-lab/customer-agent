"""User-approved, copy-only evidence overlays; never enable template execution.

Call only after validating the retrieved original row against the source packet.
Source text, citations, index identifiers and runtime permission fields stay intact.
"""
from copy import deepcopy
import hashlib
import json


DECISION_DATE = '2026-10-31'
DECISIONS = {
    'C01': {
        'record_ids': ['s-041', 's-052', 's-068', 's-071'],
        'user_quote': '单曲低压 10分钟 双区4H/6H',
        'interpretation': '单区低压10分钟；双区4H/6H。当前四条经确认范围为单区，仅归一测试时间，不新增模式、按键或改写其他双区正文。',
        'rules': {'single_zone_test_minutes': 10, 'dual_zone_timer_modes': ['4H', '6H']},
    },
    'C02': {
        'record_ids': ['s-028'],
        'user_quote': '以中文为主',
        'interpretation': '保留原中文指引：将好的变压器上的photocell感器更换到坏的变压器上；移除方向相反的英文，不另编译文。',
    },
    'C03': {
        'record_ids': ['s-062', 's-065'],
        'user_quote': '没有问题',
        'interpretation': '用户接受现有诊断分支，原文保留；此确认不批准保修、过期判断、拒绝更换或免费补发承诺。',
    },
    'C04': {
        'record_ids': ['s-043'],
        'user_quote': '连接的灯具亮起',
        'interpretation': '模式中的亮起指连接的灯具亮起；原有白天、晚上、开盖、盖上、分区及故障判断条件不变。',
    },
    'C05': {
        'record_ids': ['s-056', 's-070'],
        'user_quote': '不会同时成立的',
        'interpretation': '用户确认两种观测分支不会同时成立；接受现有分支并保留原文or，不改为and。不批准更换交易。',
    },
    'C06': {
        'record_ids': ['s-061'],
        'user_quote': '包含on',
        'interpretation': '本条原文每一个模式的范围包含ON；保留盖上时除OFF、打开时每个模式的原条件，不扩展至其他型号或改写对照记录。',
    },
}
_RECORD_GROUP = {
    record_id: group
    for group, decision in DECISIONS.items()
    for record_id in decision['record_ids']
}
RESOLVED_RECORD_IDS = frozenset(_RECORD_GROUP)
_TRANSFORM_VERSION = 'customer-template-resolutions-20261031-01-v1'
resolution_version = hashlib.sha256(json.dumps(
    {'version': _TRANSFORM_VERSION, 'date': DECISION_DATE, 'decisions': DECISIONS},
    sort_keys=True, ensure_ascii=False, separators=(',', ':'),
).encode('utf-8')).hexdigest()


def apply_resolution(row: dict) -> dict:
    """Return an archived, auditable evidence copy without altering permissions."""
    result = deepcopy(row)
    group = _RECORD_GROUP.get(row.get('record_id'))
    if group is None:
        return result
    existing = row.get('resolution')
    if existing is not None:
        if existing.get('resolution_version') != resolution_version:
            raise ValueError('Template already carries a different resolution version')
        return result
    original = row['reply']
    reply = original
    if group == 'C01':
        reply = reply.replace(' (Recommended to schedule 1-2 hours)', '')
        reply = reply.replace(
            '3. We suggest you set the transformer to 2H/4H mode to check if the transformer goes out within the specified time.',
            '3. We suggest you check whether the connected low-voltage light goes out after the 10-minute test period.',
        )
    elif group == 'C02':
        reply = reply.split('\n\nYou have two sets of equipment.', 1)[0]
    elif group == 'C04':
        # Expand the referent in-place, retaining each original branch and condition.
        for before, after in (
            ('自动模式依然亮起', '自动模式下连接的灯具依然亮起'),
            ('on模式也亮起', 'on模式下连接的灯具也亮起'),
            ('off模式也亮起', 'off模式下连接的灯具也亮起'),
            ('off模式亮起', 'off模式下连接的灯具亮起'),
            ('on模式亮起', 'on模式下连接的灯具亮起'),
            ('4H依然亮起', '4H模式下连接的灯具依然亮起'),
        ):
            reply = reply.replace(before, after)
    decision = DECISIONS[group]
    result['original_reply'] = original
    result['reply'] = reply
    result['resolution'] = {
        'decision_group': group,
        'decision_date': DECISION_DATE,
        'user_quote': decision['user_quote'],
        'interpretation': decision['interpretation'],
        'resolution_version': resolution_version,
        'source_reply_sha256': hashlib.sha256(original.encode('utf-8')).hexdigest(),
        'approval_scope': 'source_conflict_evidence_only',
        'execution_approved': False,
        'transaction_approved': False,
    }
    return result
