"""Recover a previous customer question before asking for missing information."""

import json
import re

from .latest_inbound import latest_inbound
from .service_flow import current_customer_text, current_manual_review_quote, current_transaction_request


_MISSED = re.compile(
    r"\b(?:does not|doesn['’]t|did not|didn['’]t|never)\s+(?:answer|address)\s+"
    r"(?:my|the|our)\s+(?:original\s+)?(?:question|issue)\b"
    r"|(?:没有|没)(?:回答|解决|答到).{0,8}(?:问题|点)", re.I,
)
_RISK = re.compile(
    r'\b(?:fire|smoke|sparks?|shock|injur\w*|lawsuit|attorney|fraud|a-to-z)\b|'
    r'冒烟|焦味|触电|起火|受伤|律师|诉讼|欺诈', re.I,
)


def _subject_key(text):
    return re.sub(r'^(?:(?:re|fw|fwd|回复|转发)\s*[:：]\s*)+', '', text or '', flags=re.I).strip().casefold()


def original_question(state, *, mail_view=None):
    """None for other cases, an empty string for a checked but missing question."""
    service = state.get('service_classification') or {}
    body = current_customer_text(state.get('body_text') or '')
    if (
        state.get('intent') != 'A' or service.get('status') != 'ok'
        or service.get('request_purpose') != 'product_question'
        or service.get('issue_kind') not in ('unclear', 'other')
        or service.get('customer_feedback') not in (None, 'none')
        or 'issue_description' not in service.get('missing_slots', [])
        or not _MISSED.search(body) or _RISK.search(body) or current_manual_review_quote(body)
        or current_transaction_request(body)
        or (state.get('internal_analysis') or {}).get('risk_level') == 'high'
        or state.get('image_order_hold') or state.get('refund_plan') or state.get('return_plan')
        or not state.get('conversation_id') or not state.get('message_id')
    ):
        return None
    if mail_view is not None:
        parts = re.split(r'(?<=[.!?。！？])\s*|[;；,:，：\n]|\b(?:but|however)\b', body, flags=re.I)
        for part in parts:
            if _MISSED.search(part):
                continue
            if re.fullmatch(r'\s*(?:right|why|did you|does it|could you|can you)[?？]\s*', part, re.I):
                continue
            historical_only = re.fullmatch(
                r'\s*(?:(?:can|could|would|will) you\s+)?(?:please\s+)?(?:forward|answer|repeat|resend|address)'
                r' (?:my|our|the|that) (?:(?:original|previous|earlier|last) )?(?:question|message|issue)'
                r'(?: again| please)?[?？.!\s]*', part, re.I)
            if re.search(r'[?？]', part) and not historical_only:
                return None
        if re.search(r'\bcorrection\s*:\s*\S|更正\s*[：:]\s*\S', body, re.I):
            return None
        for row in reversed(mail_view['history']):
            previous = row.get('text') or ''
            if (row.get('verification') == 'customer_reported' and not _MISSED.search(previous)
                    and len(previous.split()) >= 4):
                return previous
        return ''
    from app.db import get_db

    db = get_db()
    latest = latest_inbound(db, state['conversation_id'])
    if not latest or latest['message_id'] != state['message_id']:
        return None
    subject = _subject_key(latest['subject'])
    for row in db.execute(
        """SELECT subject, body_text FROM emails
           WHERE conversation_id=? AND direction='收' AND message_id<>?
           ORDER BY rowid DESC LIMIT 40""",
        (state['conversation_id'], state['message_id']),
    ):
        previous = current_customer_text(row['body_text'] or '')
        if (
            subject and _subject_key(row['subject']) == subject and not _MISSED.search(previous)
            and len(previous.split()) >= 4
        ):
            return previous[:4000]
    return ''


def clarification(state):
    reason = 'original_question_missing'
    return {
        **state, 'error': None, 'handoff_id': None,
        'service_stage': 'clarifying_issue', 'service_review_reason': reason,
        'service_stage_proposal': {'stage': 'clarifying_issue', 'reason': reason},
        'service_followup': {'kind': reason, 'customer_reply_required': True,
                             'requires_human_review': False},
        'reply_draft': (
            'Dear Customer,\n\n'
            'I’m sorry my last reply didn’t address the question you asked. '
            'Could you forward your original message so I can answer it directly?\n\n'
            'Best regards,\nLinda\nSUNVIE Support Team'
        ),
        'suggested_actions_zh': ['同一会话未找到原始问题。请客户转发原信，收到后直接回答其中的问题。'],
        'refund_plan': None, 'return_plan': None,
    }


def saved_clarification(db, state):
    """Reuse classification only when retrying the same inbound after a timeout."""
    if state.get('regenerate_reply') is not True or state.get('business_policy_enabled'):
        return None
    from app.config import get_settings
    if getattr(get_settings(), 'mail_context_mode', 'off') == 'enforce':
        # Run the ordinary graph so classification, scope, and facts share a cutoff.
        return None
    row = db.execute(
        'SELECT intent, intent_detail FROM agent_intents WHERE conversation_id=? AND message_id=?',
        (state['conversation_id'], state['message_id']),
    ).fetchone()
    if not row:
        return None
    try:
        detail = json.loads(row['intent_detail'] or '{}')
    except (TypeError, ValueError):
        return None
    if not isinstance(detail, dict) or detail.get('service_review_reason') not in (
        'deadline_exceeded', 'original_question_missing',
    ):
        return None
    previous = {
        **state, 'intent': row['intent'],
        'service_classification': detail.get('service_classification') or {},
        'internal_analysis': detail.get('internal_analysis') or {},
        'service_review_revision': detail.get('service_review_revision') or 0,
    }
    return clarification(previous) if original_question(previous) == '' else None
