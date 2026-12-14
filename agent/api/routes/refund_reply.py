import re
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

router = APIRouter()


class RefundPolicy(BaseModel):
    id: str = Field(min_length=1)
    version: str
    quote: str = Field(min_length=1, max_length=12000)

    @field_validator('quote')
    @classmethod
    def require_refund_policy(cls, quote: str) -> str:
        if not re.search(r'\brefund\w*\b|退款|退费|退赔', quote, re.IGNORECASE):
            raise ValueError('refund policy evidence required')
        return quote


class RefundReplyRequest(BaseModel):
    status: Literal['pending_confirmation', 'ready', 'submitting', 'processing', 'unknown', 'succeeded', 'failed']
    receipt_confirmed: bool = False
    amount: str = Field(pattern=r'^(?:0|[1-9]\d{0,8})(?:\.\d{1,3})?$')
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    policy: RefundPolicy


@router.post('/internal/refund-reply')
def refund_reply(request: RefundReplyRequest):
    if request.status == 'succeeded' and request.receipt_confirmed:
        message = f'We confirmed that the refund of {request.currency} {request.amount} has been credited.'
    elif request.status == 'pending_confirmation':
        message = 'We’re reviewing your request under the refund policy for this item.'
    elif request.status == 'ready':
        message = 'We’ve approved your refund request. The refund has not yet been issued.'
    elif request.status in ('submitting', 'processing'):
        message = 'Your refund is being processed. We have not yet confirmed that it has been credited.'
    elif request.status in ('succeeded', 'unknown'):
        message = 'We’re checking the outcome of your refund. We have not yet confirmed that it has been credited.'
    else:
        message = 'The refund did not go through. We’re reviewing what happened.'
    return {
        'subject': 'Update on your refund request',
        'body': f'Hello,\n\n{message}\n\nBest regards,\nCustomer Support',
    }
