"""Represent an internal handoff without a customer-facing draft."""

TIMEOUT_ACKNOWLEDGEMENT = 'timeout_acknowledgement'
TIMEOUT_OPENINGS = (
    'Thank you for contacting us.',
    'Thank you for sharing the details with us.',
)
TIMEOUT_REVIEW_SENTENCES = (
    'We need to review the details before we can advise on the next step.',
    'We need to check the details before we can provide a reliable answer.',
)


def timeout_draft(opening, review):
    return f'Dear Customer,\n\n{opening} {review}\n\nBest regards,\nLinda\nSUNVIE Support Team'


def is_timeout_acknowledgement(state):
    followup = state.get('service_followup') or {}
    return (
        state.get('service_stage') == 'manual_review'
        and state.get('service_review_reason') == 'deadline_exceeded'
        and not state.get('deferred')
        and followup.get('kind') == TIMEOUT_ACKNOWLEDGEMENT
        and followup.get('requires_human_review') is True
        and followup.get('customer_reply_required') is True
        and any(state.get('reply_draft') == timeout_draft(opening, review)
                for opening in TIMEOUT_OPENINGS for review in TIMEOUT_REVIEW_SENTENCES)
    )


def internal_review(state):
    from .legacy_review import has_legacy_review, read_review_snapshot
    legacy = has_legacy_review(state)
    state = read_review_snapshot(state)
    if legacy:
        state = {**state, 'service_review_reason': 'review_required',
                 'service_followup': {'kind': 'internal_review'}}
    proposal = state.get('service_stage_proposal') or {}
    reason = state.get('service_review_reason') or proposal.get('reason') or state.get('handoff_reason') or 'review_required'
    followup = state.get('service_followup') or {}
    return {
        **state, 'service_stage': 'manual_review', 'service_review_reason': reason,
        'service_stage_proposal': {'stage': 'manual_review', 'reason': reason},
        'service_followup': {**followup, 'kind': followup.get('kind') or 'internal_review',
                             'requires_human_review': True, 'customer_reply_required': False},
        'suggested_actions_zh': state.get('suggested_actions_zh') or ['人工核对当前来信及相关资料，确认后续处理动作。'],
        'reply_draft': '', 'return_plan': None, 'refund_plan': None,
    }


def apply_review_reply_policy(state):
    from .legacy_review import has_legacy_review
    if has_legacy_review(state):
        return internal_review(state)
    followup = state.get('service_followup') or {}
    replacement_acknowledgement = (
        state.get('intent') == 'C' and state.get('sub_intent') == 'replace'
        and state.get('regenerate_reply') is True and state.get('service_stage') == 'manual_review'
        and state.get('service_review_reason') == 'replacement_plan_pending_review'
        and followup.get('kind') == 'replacement_acknowledgement'
        and followup.get('requires_human_review') is True
        and followup.get('customer_reply_required') is True
        and (state.get('return_plan') or {}).get('action_type') == 'replace'
        and not state.get('error') and not state.get('deferred')
    )
    if (followup.get('kind') == 'verified_connector_resend' and
            followup.get('customer_reply_required') is True and
            (state.get('manual_reply') or {}).get('attachment_sku') and state.get('reply_draft')):
        return state
    if (state.get('service_stage') == 'manual_review'
            and followup.get('kind') == 'request_fault_media'
            and followup.get('attachment_status') == 'not_provided_to_agent'
            and followup.get('requires_human_review') is True
            and state.get('photo_or_video_needed') is True
            and state.get('reply_draft')
            and not state.get('error') and not state.get('deferred')):
        return {**state, 'service_review_reason': 'request_fault_media',
                'service_followup': {**followup, 'customer_reply_required': True}}
    if (state.get('service_stage') == 'manual_review'
            and state.get('service_review_reason') == 'template_draft_requires_review'
            and (state.get('citation_check') or {}).get('status') == 'ok'
            and state.get('reply_draft')
            and not state.get('error') and not state.get('deferred')):
        template = (state.get('knowledge_result') or {}).get('template_result') or {}
        if template.get('status') == 'clarification' and (template.get('selected') or {}).get('record_id') == 'g001':
            return {**state, 'return_plan': None, 'refund_plan': None,
                    'service_followup': {**followup, 'kind': 'template_draft_requires_review',
                                         'requires_human_review': True, 'customer_reply_required': True}}
    if replacement_acknowledgement:
        return {**internal_review(state), 'return_plan': state['return_plan']}
    if (state.get('service_stage') == 'manual_review'
            and state.get('service_review_reason') == followup.get('kind') == 'order_document_received'
            and followup.get('requires_human_review') is True and state.get('reply_draft')
            and not state.get('error') and not state.get('deferred')):
        return state
    if (state.get('service_stage') == 'manual_review'
            and state.get('service_review_reason') == followup.get('kind') == 'requested_case_photo_received'
            and followup.get('requires_human_review') is True and followup.get('customer_reply_required') is True
            and followup.get('attachment_status') == 'present_unreviewed' and state.get('reply_draft')
            and not state.get('error') and not state.get('deferred')):
        return {**state, 'return_plan': None, 'refund_plan': None}
    if is_timeout_acknowledgement(state):
        return state
    if state.get('service_stage') == 'manual_review' or (state.get('handoff_id') and not state.get('service_stage')):
        return internal_review(state)
    return state


def needs_manual_review(state):
    """Current equipment observations and unresolved historical holds require a person."""
    from .legacy_review import has_legacy_review
    from .service_flow import current_manual_review_quote
    return bool(current_manual_review_quote(state.get('body_text') or '') or has_legacy_review(state)
                or 'review_required' in ((state.get('service_classification') or {}).get('errors') or [])
                or state.get('service_review_reason') == 'review_required'
                or (state.get('service_followup_context') or {}).get('source_review_reason') == 'review_required')


def current_message_review(state, *, record_progress=True):
    if not needs_manual_review(state):
        return None
    from .service_flow import current_manual_review_quote
    quote = current_manual_review_quote(state.get('body_text') or '')
    updated = internal_review({**state, 'service_review_reason': 'review_required',
                              'service_followup': {'kind': 'internal_review'},
                              'suggested_actions_zh': [f'人工核对客户当前报告：{quote}，确认后续处理。'] if quote
                              else ['人工核对已有事项和原始记录，确认后续处理。']})
    progress = state.get('troubleshooting_progress') or {}
    if record_progress and state.get('conversation_id') and state.get('message_id'):
        try:
            from app.db import get_db
            from .troubleshooting import available, mark_manual_review, snapshot
            db = get_db()
            if available(db):
                progress = snapshot(db, state['conversation_id'])
                current = progress.get('current') or {}
                if current.get('id'):
                    mark_manual_review(db, current['id'], state['message_id'], 'review_required')
                    progress = snapshot(db, state['conversation_id'])
        except Exception:
            # Missing optional tracking storage never licenses a powered test.
            pass
    updated['troubleshooting_progress'] = progress
    updated['troubleshooting_decision'] = {'stage': 'manual_review', 'reason': 'review_required', 'progress': progress}
    from .business_policy import enabled, decide
    if enabled(updated):
        updated['business_decision'] = decide(updated)
    return updated
