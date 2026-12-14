"""Read-only compatibility for retired feedback snapshots; never migrate stored data."""

LEGACY_REVIEW_REASONS = frozenset({'safety_risk', 'current_message_safety_risk', 'product_safety_review_required'})
LEGACY_REVIEW_KIND = 'safety_hold'


def has_legacy_review(value):
    if isinstance(value, dict):
        return any((key in ('reason', 'service_review_reason', 'source_review_reason', 'customer_feedback', 'model_customer_feedback')
                    and isinstance(item, str) and item in LEGACY_REVIEW_REASONS)
                   or (key == 'kind' and item == LEGACY_REVIEW_KIND)
                   or has_legacy_review(item) for key, item in value.items())
    return isinstance(value, list) and any(has_legacy_review(item) for item in value)


def read_review_snapshot(value):
    """Project old JSON into existing generic values without mutating the source."""
    if isinstance(value, list):
        return [read_review_snapshot(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in ('safety_rule_override', 'safety_template'):
            continue
        if key == 'safety_quote':
            result.setdefault('feedback_quote', item)
            continue
        if key in ('customer_feedback', 'model_customer_feedback') and isinstance(item, str) and item in LEGACY_REVIEW_REASONS:
            item = 'none'
        elif key in ('reason', 'service_review_reason', 'source_review_reason', 'suggested_action') and isinstance(item, str) and item in LEGACY_REVIEW_REASONS:
            item = 'review_required'
        elif key == 'kind' and item == LEGACY_REVIEW_KIND:
            item = 'internal_review'
        result[key] = read_review_snapshot(item)
    return result
