# agent/graph/state.py
# LangGraph AgentState — 25+ 字段, 跨 10 节点流转

from typing import TypedDict, Literal, Optional, List, Dict, Any

# 五种一级意图。E 是旧数据的兼容编码，新分类统一写 D。
IntentType = Literal['A', 'B', 'C', 'D', 'E', 'F']

# C 类二级分流
SubIntentType = Literal[
    'refund_money',   # 客户要钱
    'return_item',    # 客户退物
    'replace',        # 客户换新
    'resend_part',    # 补发缺件
    'want_more',      # 想要更多
    'wrong_item',     # 发错货
    None              # 非 C 类
]

# 8 种 action_type
ActionType = Literal[
    'resend', 'partial_refund', 'full_refund', 'discount',
    'resend_plus_discount', 'pay_shipping', 'buy_more', 'extend_warranty',
    'replace'  # returns 表多一种
]

# 3 种 return_method
ReturnMethod = Literal['online', 'offline', 'sea_shipping']

# 4 种 product_condition
ProductCondition = Literal[
    'new_unopened', 'opened_unused', 'used_minor_damage', 'used_severe_damage'
]

# 保修状态
WarrantyStatus = Literal['in_warranty', 'out_of_warranty', 'extended']

# 紧急度
Urgency = Literal['normal', 'high']

# Handoff 原因
HandoffReason = Literal[
    'cooperation', 'test_product', 'no_order_id',
    'llm_error', 'low_confidence', 'follow_up_due'
]

# Taxonomy 来源
TaxonomySource = Literal['exact_zh', 'exact_en', 'keyword', 'fallback', 'issue_record', 'issue_record_unresolved', None]


class AgentState(TypedDict):
    # ============== 入参 ==============
    conversation_id: str
    message_id: str
    subject: str
    body_text: str
    order_ids: List[str]
    order_amount: Optional[float]
    order_currency: Optional[str]
    order_financial_context: Dict[str, Any]
    customer_name: str
    customer_email: str
    mail_context: Dict[str, Any]
    memory_thread_id: str
    memory_context: str
    memory_rag_hints: str

    # ============== 分类结果 (classify 节点) ==============
    intent: Optional[IntentType]
    sub_intent: SubIntentType  # C 类必填, 其他 null
    confidence: float
    urgency: Urgency
    problem_label_zh: str
    problem_label_en: str
    keywords: List[str]
    product_sku: str
    product_series: str
    service_flow_mode: str
    business_policy_enabled: bool
    business_decision: Dict[str, Any]
    business_action_alignment: Dict[str, Any]
    sop_review: Dict[str, Any]
    service_classification: Dict[str, Any]
    service_order_context: Dict[str, Any]
    retrieval_order_context: Dict[str, Any]  # Same-conversation cache for RAG only; never transaction authorization.
    service_product_context: Dict[str, Any]
    service_stage_proposal: Dict[str, Any]
    service_stage: str
    skipped: bool
    service_review_reason: str
    workflow_action: Dict[str, Any]
    prepared_response_turn: Optional[str]
    service_review_revision: int
    image_order_revision: int
    product_warranty: Dict[str, Any]
    troubleshooting_progress: Dict[str, Any]
    troubleshooting_decision: Dict[str, Any]
    knowledge_request: Dict[str, Any]
    knowledge_result: Dict[str, Any]
    citation_check: Dict[str, Any]
    reply_checks: Dict[str, Any]
    stage_timings: Dict[str, Any]
    customer_statement_context: Dict[str, Any]
    case_progress: Dict[str, Any]
    case_progress_action: Dict[str, Any]
    fault_slot_pilot: Dict[str, Any]
    order_intake: Dict[str, Any]

    # ============== 计算字段 (compute_fields 节点) ==============
    warranty_status: Optional[WarrantyStatus]
    is_repeat_case: bool
    damaged_qty: int
    damaged_pct: float
    photo_or_video_needed: bool

    # ============== Taxonomy (resolve_taxonomy 节点) ==============
    problem_category_code: str
    problem_subcategory_code: str
    taxonomy_source: TaxonomySource
    service_measures_context: Dict[str, Any]
    service_followup: Dict[str, Any]
    return_approval: Dict[str, Any]
    manual_reply: Dict[str, Any]
    service_followup_context: Dict[str, Any]

    # ============== Case 串联 (case_group 节点) ==============
    case_group_id: Optional[int]

    # ============== 处理结果 ==============
    refund_plan: Optional[Dict[str, Any]]
    return_plan: Optional[Dict[str, Any]]
    shipment_evidence: Optional[Dict[str, Any]]
    order_info: Optional[Dict[str, Any]]
    reply_draft: str
    internal_analysis: Dict[str, Any]
    suggested_actions_zh: List[str]
    internal_reply_labels: List[Dict[str, str]]
    handoff_reason: Optional[HandoffReason]
    feishu_response: str

    # ============== RAG (reply_drafter 注入, 阶段 1 新增) ==============
    rag_context: str  # 召回的 [Retrieved Context] 块, 由 maybe_rag_context() 写入; 空串表示未召回或 RAG 关闭
    conversation_mode: Literal['service', 'smalltalk']
    rag_status: Literal['not_run', 'disabled', 'found', 'not_found', 'failed']
    rag_route: Dict[str, Any]
    rag_route_diagnostics: Dict[str, Any]
    rag_requires_product_identity: bool
    rag_error: Optional[str]
    rag_latency_ms: int
    rag_evidence: List[Dict[str, Any]]
    knowledge_trace: Dict[str, Any]
    workflow_contract: Dict[str, Any]
    current_request_recovery: Dict[str, Any]
    _rag_not_found: bool

    # ============== 关联 id (save 节点) ==============
    agent_intent_id: Optional[int]
    suggestion_id: Optional[int]
    reused_suggestion: bool
    regenerate_reply: bool
    reviewed_fault_media: dict
    refund_id: Optional[int]
    return_id: Optional[int]
    handoff_id: Optional[int]

    # ============== 元数据 ==============
    tokens_used: int
    latency_ms: int
    error: Optional[str]  # 具体错误码: llm_timeout / amount_exceeds / json_parse / no_conversation ...
    model_diagnostics: Dict[str, Any]


def initial_state(
    conversation_id: str, message_id: str, subject: str, body_text: str,
    order_ids: List[str], order_amount: float, customer_name: str, customer_email: str,
    memory_thread_id: str = ''
) -> AgentState:
    """构造初始 state, 字段缺省值"""
    return AgentState(
        conversation_id=conversation_id,
        message_id=message_id,
        subject=subject,
        body_text=body_text,
        order_ids=order_ids or [],
        order_amount=order_amount,
        order_currency=None,
        order_financial_context={},
        customer_name=customer_name or '',
        customer_email=customer_email or '',
        memory_thread_id=memory_thread_id or conversation_id,
        mail_context={},
        memory_context='',
        memory_rag_hints='',

        intent=None,
        sub_intent=None,
        confidence=0.0,
        urgency='normal',
        problem_label_zh='',
        problem_label_en='',
        keywords=[],
        conversation_mode='service',
        product_sku='',
        product_series='',
        service_flow_mode='legacy',
        business_policy_enabled=False,
        business_decision={},
        business_action_alignment={},
        sop_review={},
        service_classification={},
        service_followup={},
        manual_reply={},
        service_followup_context={},
        service_order_context={},
        retrieval_order_context={},
        service_product_context={},
        service_stage_proposal={},
        service_stage='',
        skipped=False,
        service_review_reason='',
        service_review_revision=0,
        image_order_revision=0,
        product_warranty={},
        troubleshooting_progress={},
        troubleshooting_decision={},
        knowledge_request={},
        knowledge_result={},
        citation_check={},
        reply_checks={},
        workflow_action={},
        prepared_response_turn=None,
        stage_timings={},
        customer_statement_context={},
        case_progress={},
        case_progress_action={},
        fault_slot_pilot={},
        service_measures_context={},

        warranty_status=None,
        is_repeat_case=False,
        damaged_qty=0,
        damaged_pct=0.0,
        photo_or_video_needed=False,

        problem_category_code='',
        problem_subcategory_code='',
        taxonomy_source=None,

        case_group_id=None,

        refund_plan=None,
        return_plan=None,
        shipment_evidence=None,
        order_info=None,
        reply_draft='',
        internal_analysis={},
        suggested_actions_zh=[],
        internal_reply_labels=[],
        handoff_reason=None,
        feishu_response='',

        rag_context='',  # 阶段 1 新增, 初始空
        rag_route={},
        rag_route_diagnostics={},
        rag_requires_product_identity=False,
        rag_status='not_run',
        rag_error=None,
        rag_latency_ms=0,
        rag_evidence=[],
        _rag_not_found=False,

        agent_intent_id=None,
        suggestion_id=None,
        reused_suggestion=False,
        regenerate_reply=False,
        refund_id=None,
        return_id=None,
        handoff_id=None,

        tokens_used=0,
        latency_ms=0,
        error=None,
        model_diagnostics={},
    )
