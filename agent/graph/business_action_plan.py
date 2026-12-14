"""Deterministic workcard advice from the final decision, never model authority."""

VERSION = 'business_action_plan_v1'

# Each action has exactly one current operation and one explicitly conditional
# continuation. These describe review/clarification, not new SOPs or approvals.
_STEPS = {
    'RESPOND_SMALLTALK': (
        '按当前闲聊内容准备简短答复，不检索产品资料或索要订单。',
        '客户提出产品或售后问题', '回到对应业务流程核对商品、适用资料和处理措施。'),
    'REQUEST_ORDER': (
        '向客户补充询问当前处理确实需要且尚未提供的订单号或含订单号的截图。',
        '客户提供订单信息', '先内部核验订单及相关商品，再依据核验结果重新判断当前动作；不直接承诺退款或补发。'),
    'REQUEST_SYMPTOMS': (
        '向客户澄清尚未明确的具体异常现象及希望获得的帮助，不为补齐字段而索单。',
        '收到影响当前判断的补充描述', '结合已有历史重新判断必要的身份核实或资料查询，不自动发送排障步骤。'),
    'REQUEST_PRODUCT_SELECTION': (
        '已有订单仍无法确定受影响商品时，请客户确认具体商品，不重复询问已有信息。',
        '受影响商品已明确', '匹配该商品型号及适用资料，再重新判断下一步，不据此直接批准退换补发。'),
    'REQUEST_PRODUCT_DETAILS': (
        '向尚未购买的客户补问选购所需的型号、商品链接或使用需求，不要求提供不存在的订单。',
        '选购对象或使用需求已明确', '查询适用产品资料和已核实的链接后再准备答复，不编造适配关系。'),
    'REQUEST_PURCHASE_DETAILS': (
        '仅向客户补问当前保修判断缺少的购买日期或购买凭证。',
        '收到缺失的购买日期或购买凭证', '核实该商品的保修及适用政策，再准备具体方案；不据此直接授权交易。'),
    'LOOKUP_KNOWLEDGE': (
        '核对当前问题的适用资料及待审答复；涉及购买链接时核实具体型号、零件适配和链接，再提交客服审核。',
        '资料、适配关系或答复依据仍无法确认', '转人工核实内部知识缺口，不编造技术步骤、链接或处理政策。'),
    'CHECK_ORDER_STATUS': (
        '核对已提供订单的实际查询结果和物流答复，仅使用已核实状态，不编造运单或送达时间。',
        '订单查询结果不可用或不足以答复', '先内部核查，仍无法确认则转人工，不重复要求客户提供同一订单号。'),
    'AFTER_SALES_REVIEW': (
        '核对当前商品和客户诉求对应的适用政策、资格及具体方案，不机械加入无关排障或等待核查的过渡答复。',
        '必要证据、资格及人工授权均已核实', '按既有审批流程决定是否办理；本建议本身不授权退款、补发或发货。'),
    'HANDOFF_HUMAN': (
        '将现有信息和未决事项提交内部人工核验，当前不自行生成技术或交易结论。',
        '人工已明确处理依据、下一步及必要授权', '依据确认结果重新决策；在此之前不自动排障、退款或补发。'),
}

_REVIEW = {
    'R07_pending_support_alignment': '将本次GFCI/跳闸问题提交人工核对客服口径，不由Agent自行发送通电排查步骤。',
    'sop_evidence_requires_review': '查阅适用方案和会话历史，将尚未核实的排障步骤、结果或观察证据提交人工核验。',
    'sop_compliant_remedy_review': '按已核验的适用 SOP 进入人工售后资格审核，核实订单、器件和办理条件。',
    'remedy_options_require_review': '沿用客户已提供的订单号核实购买记录，再人工核对适用的维修或换货选项。',
    'provided_order_lookup_requires_review': '使用已提供的订单信息交内部人工核查查询失败原因，不向客户重复索要同一号码。',
    'provided_order_product_requires_internal_review': '将已提供的订单及现有产品线索交内部人工核实产品身份，不重复向客户收集同一信息。',
    'required_history_unavailable': '将现有会话和缺失历史线索交内部人工核实，不推测历史承诺或已做步骤。',
    'deadline_exceeded': '将本轮超时和未核实事项交内部人工核验，不采用超时后返回的技术或交易方案。',
    'image_order_context_changed': '先内部核对最新邮件、附件及审核版本并重新决策；当前不发送已过期的客户草稿。',
    'parts_or_policy_mapping_requires_review': '提交人工核对具体产品、零件型号及对应政策；未确认适配及权限前不安排补发。',
}


def align_presentation(state):
    """Replace active advice; keep displaced text in a separate, stable audit.

    This does not semantically certify arbitrary model drafts. The caller must
    finalize safety/review/draft gates first. Unchanged supported answers survive.
    """
    decision = state.get('business_decision') or {}
    if state.get('business_policy_enabled') is not True or decision.get('status') != 'active':
        return state
    action = decision['current_action']
    current, condition, later = _STEPS[action]
    if action == 'CHECK_ORDER_STATUS' and decision.get('reason') == 'product_identity_order_lookup':
        current = '内部核查客户本次提供的订单，确认该问题对应的商品。'
        condition = '订单关联商品已查到，或本次查单结束仍无法识别'
        later = '已核实商品则查其适用资料，查单失败则提交人工核查。'
    if (action == 'REQUEST_PRODUCT_SELECTION' and state.get('service_stage') == 'clarifying_product'
            and (state.get('service_followup') or {}).get('kind') == 'standard_return_intake'
            and (state.get('service_classification') or {}).get('issue_kind') == 'non_fault_return'):
        current = '请客户确认这笔订单中要退的是哪一件商品。'
        condition = '客户已确认要退的商品'
        later = '将商品与订单明细匹配，再核对适用的退换货政策。'
    if action == 'HANDOFF_HUMAN':
        current = _REVIEW.get(decision.get('reason'), current)
    plan = {'version': VERSION,
            'current_step': {'action': action, 'instruction_zh': current, 'execution_status': 'PROPOSED'},
            'conditional_steps': [{'condition_zh': condition, 'instruction_zh': later,
                                   'execution_status': 'CONDITIONAL_NOT_AUTHORIZED'}]}
    suggestions = ['当前第一步：' + current,
                   '后续条件分支（未授权执行）：若' + condition + '，' + later]
    previous = state.get('business_action_alignment') or {}
    archived = list(previous.get('superseded_suggestions_zh') or [])
    old = state.get('suggested_actions_zh') or []
    # Generated suggestions from a previous decision are not model originals.
    if old != suggestions and old != previous.get('generated_suggestions_zh'):
        for value in old:
            if isinstance(value, str) and value not in archived:
                archived.append(value)
    audit = {'version': VERSION, 'final_action': action, 'final_reason': decision.get('reason'),
             'active_source': 'deterministic_final_decision',
             'superseded_suggestions_source': 'unverified_prior_state_not_active_instructions',
             'superseded_suggestions_zh': archived, 'generated_suggestions_zh': suggestions}
    return {**state, 'business_decision': {**decision, 'action_plan': plan},
            'suggested_actions_zh': suggestions, 'business_action_alignment': audit}
