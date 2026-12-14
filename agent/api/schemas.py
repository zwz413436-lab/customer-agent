# agent/api/schemas.py
# Pydantic v2 request/response models for 16 routes

from typing import Optional, Literal
from pydantic import BaseModel, Field


# ============ request models ============

class RunRequest(BaseModel):
    conversation_id: str


class BatchRunRequest(BaseModel):
    conversation_ids: list[str]


class AcceptSuggestionRequest(BaseModel):
    editor_text: str = ''
    reviewed_by: str = ''


class RejectSuggestionRequest(BaseModel):
    reason: str = ''
    reviewed_by: str = ''


class ApproveRefundRequest(BaseModel):
    approved_by: str = ''
    notes: str = ''


class RejectRefundRequest(BaseModel):
    approved_by: str = ''
    notes: str = ''


class ApproveReturnRequest(BaseModel):
    approved_by: str = ''
    notes: str = ''


class RejectReturnRequest(BaseModel):
    approved_by: str = ''
    notes: str = ''


class CompleteFollowUpRequest(BaseModel):
    notes: str = ''
    completed_by: str = ''


class MarkReviewedRequest(BaseModel):
    amazon_review_url: str = ''


class ConfigUpdateRequest(BaseModel):
    feishu_webhook_url: Optional[str] = None
    agent_confidence_threshold: Optional[float] = None
    agent_enabled: Optional[int] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    intent_prompt: Optional[str] = None
    refund_prompt: Optional[str] = None
    return_prompt: Optional[str] = None
    reply_prompt: Optional[str] = None


# ============ response models ============

class SuggestionItem(BaseModel):
    id: int
    conversation_id: str
    suggestion_type: str
    payload: str = ''
    editor_text: str = ''
    status: str
    case_group_id: Optional[int] = None
    created_at: str


class RefundItem(BaseModel):
    id: int
    conversation_id: str
    order_id: str = ''
    refund_method: str
    action_type: str
    refund_amount: float
    currency: str = 'USD'
    discount_pct: float = 0
    status: str
    warranty_status: str = ''


class ReturnItem(BaseModel):
    id: int
    conversation_id: str
    order_id: str = ''
    action_type: str
    return_method: str
    warehouse: str = ''
    product_condition: str = ''
    product_sku: str = ''
    product_name: str = ''
    status: str


class HandoffItem(BaseModel):
    id: int
    conversation_id: str
    handoff_reason: str
    urgency: str = 'normal'
    feishu_webhook_sent: int = 0
    feishu_response: str = ''


class IntentItem(BaseModel):
    id: int
    conversation_id: str
    intent: str
    confidence: float
    urgency: str = 'normal'
    problem_label_zh: str = ''
    tokens_used: int = 0
    error: str = ''


class CaseItem(BaseModel):
    id: int
    customer_email: str
    product_sku: str = ''
    product_series: str = ''
    status: str
    total_attempts: int
    root_cause: str = ''


class RunResponse(BaseModel):
    ok: bool = True
    conversation_id: str
    intent: Optional[str] = None
    confidence: float = 0
    problem_label_zh: str = ''
    problem_category_code: str = ''
    agent_intent_id: Optional[int] = None
    suggestion_id: Optional[int] = None
    refund_id: Optional[int] = None
    return_id: Optional[int] = None
    handoff_id: Optional[int] = None
    error: Optional[str] = None
    tokens_used: int = 0
    latency_ms: int = 0


class RefundsReturnsResponse(BaseModel):
    refunds: list[RefundItem]
    returns: list[ReturnItem]


class HealthResponse(BaseModel):
    ok: bool
    service: str
    version: str = '0.1.0'


class ConfigResponse(BaseModel):
    ai_config: dict
    env: dict


class SimpleOk(BaseModel):
    ok: bool = True
    updated: int = 0
