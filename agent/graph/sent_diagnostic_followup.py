"""Continue a bounded diagnostic question from an actual sent message."""

import re
import sqlite3

from .human_review import internal_review, needs_manual_review
from .order_identifiers import extract_order_ids
from .service_flow import current_customer_text, current_transaction_request


_NEW_CASE = re.compile(
    r'\b(?:another|different|second|new)\s+(?:(?:amazon|walmart|shopify)\s+)?'
    r'(?:issue|order|product|item|transformer|remote|sensor|unit)\b'
    r'|(?:另一笔|另一个|另一台|新的)(?:订单|设备|问题|变压器)', re.I,
)
_TIMING_REPORT = re.compile(r'\b(?:on\s*/\s*off (?:data|intervals)|observed durations|cycle intervals)\b', re.I)
_SWITCH_TEST = re.compile(r'\b(?:test\w*|check\w*)\b[^.!?]{0,130}\b(?:smart switch[^.!?]{0,35}disconnect\w*|without (?:the |a )?smart switch)\b', re.I)
_SWITCH_TESTED = re.compile(
    r'\b(?:with (?:the |my )?smart switch disconnected|without (?:the |a |my )?smart switch|'
    r'disconnected (?:the |my )?smart switch|(?:removed|bypassed) (?:the |my )?smart switch)\b', re.I,
)
_TEST_NOT_DONE = re.compile(r"\b(?:not|never|haven['’]t|didn['’]t|will|plan(?: to)?|going to|if|could|would)\b", re.I)
_MANUAL_WORKS = re.compile(r'\b(?:lights?|unit)\b[^.!?]{0,40}\b(?:only (?:work\w*|turn\w* on)|work\w* only|do work)\b[^.!?]{0,30}\bon\b', re.I)
_AUTO_FAILS = re.compile(r'\b(?:not|never|fail\w*|doesn.t|don.t|won.t)\b[^.!?]{0,45}\b(?:auto|automatic)\b', re.I)
_SENSOR_QUESTION = re.compile(r'\b(?:sensor|photocell)\b', re.I)
_COVER_SENSOR = re.compile(r'\bcover\w*\s+(?:the |a |your )?(?:sensor|photocell)\b', re.I)
_NEAR_REMOTE_TEST = re.compile(r'\b(?:held|tried|used|pointed)\b[^.!?]{0,55}\b(?:remote|it)\b[^.!?]{0,45}\b(?:inches|close|near)\b', re.I)
_REMOTE_FAILS = re.compile(r"\b(?:remote.{0,24}(?:not work|stopped working)|(?:not able to get|couldn['’]t get) the remote to work|doesn['’]t do anything)\b", re.I)
_REMOTE_FOLLOWUP = re.compile(r'\bremote works with the lights\b[^.!?]*[.!?]\s*(?:please )?let us know how it goes\b', re.I)
_TEST_MODE = re.compile(r'\btest (?:mode|button)\b', re.I)
_COLOR_CHANGE = re.compile(r'\b(?:changing|shifting|switching) (?:between )?colou?rs\b', re.I)
_REMOTE_MANUAL = re.compile(r'\b(?:remote control manual|manual for (?:the |your )?remote)\b', re.I)

_REPLIES = {
    'sent_smart_switch_test_followup': (
        'Thank you for recording the on and off intervals. If you haven’t already tested the setup without the '
        'smart switch, could you check that without changing any wiring and let us know whether the lights still cycle? '
        'If you have already tried it, please share what happened.'),
    'sent_photocell_mode_followup': (
        'Thank you for confirming that the lights work in manual ON but not in automatic mode. '
        'Could you confirm whether the automatic-mode result was from the test with the sensor covered?'),
    'sent_remote_near_result_followup': (
        'Thank you for testing the remote close to the light and checking its indicator. '
        'Did you see the same result on the other lights, or only on the one you tried?'),
    'sent_lighting_test_mode_followup': (
        'Thank you for describing what the lights did in test mode. Is the transformer now working in its normal mode? '
        'If so, could you check whether the lights that changed color respond to the remote?'),
}


def _subject_key(value):
    return re.sub(r'^(?:(?:re|fw|fwd|回复|转发)\s*[:：]\s*)+', '', (value or '').strip(), flags=re.I).casefold()


def _sent_parent(db, state):
    current = db.execute("SELECT rowid AS seq,* FROM emails WHERE conversation_id=? AND message_id=? AND direction='收'",
                         (state.get('conversation_id'), state.get('message_id'))).fetchone()
    if not current or not current['from_email'] or not current['in_reply_to']:
        return None
    sent = db.execute("""SELECT rowid AS seq,*,julianday(?) - julianday(email_time) AS age
        FROM emails WHERE conversation_id=? AND direction='发' AND lower(trim(to_email))=lower(trim(?))
          AND (julianday(email_time),rowid)<(julianday(?),?)
        ORDER BY julianday(email_time) DESC,rowid DESC LIMIT 1""",
        (current['email_time'], current['conversation_id'], current['from_email'], current['email_time'], current['seq'])).fetchone()
    if not sent or sent['send_status'] not in ('sent', '已发送'):
        return None
    key = _subject_key(current['subject'])
    if not key or key != _subject_key(sent['subject']):
        return None
    if current['in_reply_to'] == sent['message_id']:
        return sent
    # When the direct parent was never imported, use only the recent same-subject
    # sent message and only after a diagnostic result matches its exact subject matter.
    parent_available = db.execute('SELECT 1 FROM emails WHERE message_id=?', (current['in_reply_to'],)).fetchone()
    return sent if not parent_available and 0 <= sent['age'] <= 1 else None


def match(db, state):
    if (state.get('service_flow_mode') not in ('shadow', 'enforce') or state.get('business_policy_enabled')
            or state.get('error') or state.get('deferred') or needs_manual_review(state)
            or (state.get('troubleshooting_progress') or {}).get('current')):
        return None
    body = ' '.join(current_customer_text(state.get('body_text') or '').split())
    if not body or _NEW_CASE.search(body) or current_transaction_request(body):
        return None
    timings = _TIMING_REPORT.search(body) and len(re.findall(r'\b\d{1,2}:\d{2}\b', body)) >= 2
    mode = _MANUAL_WORKS.search(body) and _AUTO_FAILS.search(body)
    remote = (_NEAR_REMOTE_TEST.search(body) and _REMOTE_FAILS.search(body)
              and re.search(r'\b(?:indicator|red light)\b', body, re.I))
    test_mode = _TEST_MODE.search(body) and _COLOR_CHANGE.search(body)
    if not any((timings, mode, remote, test_mode)):
        return None
    try:
        if db is None:
            from app.db import get_db

            db = get_db()
        sent = _sent_parent(db, state)
    except sqlite3.OperationalError:
        return None
    if not sent:
        return None
    prior = ' '.join(current_customer_text(sent['body_text'] or '').split())
    if len(set(extract_order_ids(body)) | set(extract_order_ids(prior))) > 1:
        return None
    if timings and _SWITCH_TEST.search(prior):
        tested = any((observation := _SWITCH_TESTED.search(clause))
                     and not _TEST_NOT_DONE.search(clause[:observation.start()])
                     and not re.search(r'\b(?:would|could|might)\b', clause[observation.end():], re.I)
                     for clause in re.split(r'[.!?。！？;；]+', body))
        reason = 'sent_smart_switch_test_result' if tested else 'sent_smart_switch_test_followup'
    elif mode and _SENSOR_QUESTION.search(prior) and _COVER_SENSOR.search(prior):
        reason = 'sent_photocell_mode_followup'
    elif remote and _REMOTE_FOLLOWUP.search(prior):
        reason = 'sent_remote_near_result_followup'
    elif test_mode and _REMOTE_MANUAL.search(prior):
        reason = 'sent_lighting_test_mode_followup'
    else:
        return None
    return {'reason': reason, 'source_message_id': sent['message_id']}


def render(state, action):
    reason = action['reason']
    result = {**state, 'intent': 'A', 'sub_intent': None, 'service_review_reason': reason,
              'service_followup': {'kind': 'sent_diagnostic_followup', 'source_message_id': action['source_message_id'],
                                   'verification': 'customer_reported', 'customer_reply_required': True},
              'return_plan': None, 'refund_plan': None}
    if reason == 'sent_smart_switch_test_result':
        return internal_review({**result, 'suggested_actions_zh': ['沿用客户已经报告的智能开关隔离结果，核对后续适用排障。']})
    return {**result, 'service_stage': 'troubleshooting',
            'service_stage_proposal': {'stage': 'troubleshooting', 'reason': reason},
            'reply_draft': f"Dear Customer,\n\n{_REPLIES[reason]}\n\nBest regards,\nLinda"}
