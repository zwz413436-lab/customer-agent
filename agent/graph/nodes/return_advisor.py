# agent/graph/nodes/return_advisor.py
# T-2.6: return + Pydantic 校验 (3 method + 4 condition + 9 action_type)

from pydantic import BaseModel, Field, model_validator
from typing import Literal, Dict, Any
from ..state import AgentState
from ..parts_resend_review import prepare_replacement_sku_review
from ._llm import invoke_json


def _sha(value):
    import hashlib
    import json
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _proposal_binding(state):
    return _sha({key: state.get(key) for key in (
        'conversation_id', 'message_id', 'body_text', 'order_ids', 'product_sku', 'warranty_status',
        'service_order_context', 'product_warranty', 'service_classification', 'customer_statement_context',
        'image_order_revision', 'service_review_revision', 'damaged_qty', 'damaged_pct', 'return_plan')} | {
        'evidence': (state.get('knowledge_result') or {}).get('evidence') or []})


def _saved_customer_draft(state, db, seal):
    """Only a persisted reply of this generation may re-enter in customer form."""
    import json
    import sqlite3
    try:
        row = db.execute("""SELECT s.payload FROM agent_suggestions s JOIN agent_intents i ON i.id=s.agent_intent_id
            WHERE s.id=? AND s.agent_intent_id=? AND s.suggestion_type='reply'
            AND i.conversation_id=? AND i.message_id=?""", (state.get('suggestion_id'),state.get('agent_intent_id'),
            state.get('conversation_id'),state.get('message_id'))).fetchone()
        payload = json.loads(row['payload']) if row else {}
        stored = payload.get('service_snapshot', {}).get('service_followup', {}).get('replacement_proposal')
        return stored == seal and payload.get('draft') == state.get('reply_draft')
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return False


def _valid_proposal_seal(seal):
    import re
    fields = {'version','generation_id','binding_sha256','draft_sha256','customer_draft_sha256','proposal_id'}
    if not isinstance(seal, dict) or set(seal) != fields or type(seal['version']) is not int or seal['version'] != 1:
        return False
    for key in fields - {'version'}:
        size = 32 if key == 'generation_id' else 64
        if not isinstance(seal[key], str) or not re.fullmatch('[0-9a-f]{' + str(size) + '}', seal[key]):
            return False
    return seal['proposal_id'] == _sha({key:value for key,value in seal.items() if key != 'proposal_id'})


def _valid_proposal_snapshot(state, db, *, formatted=False):
    """Recheck a current internal proposal; this never grants advisor/execute authority."""
    from ..fault_intake import verified_remedy_warranty
    from ..return_intake import _product_policy_evidence
    from ..return_pdf_policy import matched_pdf_rule
    from ..customer_reply import customer_reply
    followup = state.get('service_followup') or {}
    seal = followup.get('replacement_proposal') or {}
    if not _valid_proposal_seal(seal) or not isinstance(state.get('return_plan'), dict):
        return False
    draft = state.get('reply_draft')
    if not isinstance(draft, str) or not customer_reply(draft).strip():
        return False
    if (state.get('regenerate_reply') is not True or state.get('intent') != 'C'
            or state.get('sub_intent') != 'replace' or state.get('error') or state.get('deferred')
            or state.get('service_review_reason') != 'replacement_plan_proposed'
            or followup.get('kind') != 'fault_intake_review' or followup.get('proposal_only') is not True
            or followup.get('execution_authorized') is not False or seal.get('version') != 1
            or (state.get('service_classification') or {}).get('status') != 'ok'
            or (state.get('service_classification') or {}).get('issue_kind') != 'fault'
            or not verified_remedy_warranty(state) or not state.get('return_plan')):
        return False
    item = state['service_order_context']['selected_item']
    plan = state['return_plan']
    digest = _sha(state.get('reply_draft'))
    draft_bound = digest == seal.get('customer_draft_sha256' if formatted else 'draft_sha256')
    if not formatted and not draft_bound and digest == seal.get('customer_draft_sha256'):
        draft_bound = _saved_customer_draft(state, db, seal)
    if (plan.get('product_sku') != item['sku'] or state.get('product_sku') != item['sku']
            or plan.get('warranty_status') != state.get('warranty_status')
            or state.get('warranty_status') != (state.get('product_warranty') or {}).get('status')
            or plan.get('action_type') not in ('replace', 'resend')
            or seal.get('binding_sha256') != _proposal_binding(state)
            or not draft_bound):
        return False
    current = _product_policy_evidence(state, item['sku'], db)
    if not current:
        rule = matched_pdf_rule(db, state)
        current = [rule['evidence']] if rule else []
    sources = [{key: value for key, value in row.items() if key != 'citation_number'}
               for row in (state.get('knowledge_result') or {}).get('evidence') or []
               if row.get('source_type') in ('product_issue_reference', 'return_pdf_policy_rule')]
    return bool(current and sources == current)


def _live_proposal_facts_gap(state, db):
    """Read the current local purchase and catalog; never sync or call an API."""
    import sqlite3
    from ..product_catalog import lookup_product, calculate_warranty
    item = state['service_order_context']['selected_item']
    cid, order_id, item_id = state.get('conversation_id'), item.get('order_id'), str(item.get('item_id') or '')
    if not cid or not item_id.isdigit() or int(item_id) <= 0:
        return 'selected_order_item_identity_unverified'
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'order_item' in tables:
            sync = db.execute('SELECT status,item_count FROM order_item_sync WHERE conversation_id=? AND order_id=?',
                              (cid,order_id)).fetchone()
            count = db.execute('SELECT count(*) FROM order_item WHERE conversation_id=? AND order_id=? AND active=1',
                               (cid,order_id)).fetchone()[0]
            if not sync or sync['status'] != 'ok' or sync['item_count'] != count or count == 0:
                return 'order_snapshot_not_current'
            row = db.execute('SELECT * FROM order_item WHERE id=? AND conversation_id=? AND order_id=? AND active=1',
                             (int(item_id),cid,order_id)).fetchone()
        else:
            if item.get('source') != 'legacy_orders' or 'orders' not in tables:
                return 'selected_order_item_source_missing'
            row = db.execute('SELECT * FROM orders WHERE id=? AND conversation_id=? AND order_id=?',
                             (int(item_id),cid,order_id)).fetchone()
        if row is None:
            return 'selected_order_item_unavailable'
        actual = dict(row)
        sku = str(actual.get('sku') or actual.get('product_sku') or '').strip()
        source = actual.get('source') or 'legacy_orders'
        if (sku != item.get('sku') or source != item.get('source')
                or source not in ('legacy_orders','lingxing_amazon','lingxing_mcf','lingxing_multi_platform')):
            return 'selected_order_item_identity_changed'
        for key in ('quantity','purchase_at','seller_sku','currency','item_paid_amount','unit_price',
                    'identity_kind','received_at','received_at_source'):
            if key in item and item[key] != actual.get(key):
                return 'selected_order_item_facts_changed'
        if 'name' in item and item['name'] != str(actual.get('product_name') or '')[:300]:
            return 'selected_order_item_facts_changed'
        product = lookup_product(db, sku)
        if not product:
            return 'current_product_source_unavailable'
        warranty = calculate_warranty({'sku':sku, 'purchase_at':actual.get('purchase_at')}, product)
        previous = state['product_warranty']
        if (warranty['status'] not in ('in_warranty','out_of_warranty')
                or any(warranty.get(key) != previous.get(key) for key in
                       ('sku','status','basis','source_version','expires_on'))
                or any(key in previous and warranty.get(key) != previous[key]
                       for key in ('purchased_on','warranty_months','warranty_kind'))):
            return 'current_product_warranty_changed'
        if item.get('product') and item['product'] != product:
            return 'current_product_source_changed'
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        return 'current_order_product_lookup_failed'
    return None


def replacement_proposal_gap(state, db, *, formatted=False):
    if not _valid_proposal_snapshot(state, db, formatted=formatted):
        return 'replacement_proposal_context_changed'
    return _live_proposal_facts_gap(state, db)


def valid_replacement_proposal(state, db, *, formatted=False):
    """Current input, policy, purchase and calculated warranty must all agree."""
    return replacement_proposal_gap(state, db, formatted=formatted) is None


class ReturnPlan(BaseModel):
    action_type: Literal['resend', 'replace', 'partial_refund', 'full_refund',
                         'discount', 'resend_plus_discount', 'pay_shipping', 'buy_more', 'extend_warranty']
    return_method: Literal['online', 'offline', 'sea_shipping']
    warehouse: Literal['', 'us_warehouse', 'cn_warehouse'] = ''
    product_condition: Literal['', 'new_unopened', 'opened_unused', 'used_minor_damage', 'used_severe_damage']
    product_sku: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    mcf_tracking_number: str = ''
    damaged_qty: int = 0
    damaged_pct: float = Field(default=0.0, ge=0, le=1)
    photo_provided: bool = False
    warranty_status: Literal['in_warranty', 'out_of_warranty', 'extended'] = 'in_warranty'
    reasoning: str = ''

    @model_validator(mode='after')
    def check_constraints(self):
        # new_unopened → warehouse=us_warehouse + return_method=online
        if self.product_condition == 'new_unopened':
            if self.warehouse != 'us_warehouse' or self.return_method != 'online':
                raise ValueError('new_unopened_must_be_us_online')
        # damaged_pct > 0.5 → photo_provided
        if self.damaged_pct > 0.5 and not self.photo_provided:
            raise ValueError('photo_required_for_damaged')
        return self


def run(state: AgentState) -> AgentState:
    regeneration = state.get('regenerate_reply') is True and state.get('sub_intent') == 'replace'
    if regeneration:
        # A failed current generation must never promote a prior proposal.
        state = {**state, 'return_plan': None, 'refund_plan': None, 'reply_draft': '',
                 'service_followup': {key: value for key, value in (state.get('service_followup') or {}).items()
                                      if key != 'replacement_proposal'}}
        service = state.get('service_classification') or {}
        if service.get('status') != 'ok' or service.get('issue_kind') != 'fault':
            from ..human_review import internal_review
            return internal_review({**state, 'service_review_reason':'replacement_issue_unverified'})
    from .. import transformer_resolution
    if transformer_resolution.matches(state):
        return transformer_resolution.render(state)
    review = prepare_replacement_sku_review(state)
    if review is not None:
        return review
    if (state.get('warranty_status') not in ('in_warranty','out_of_warranty','extended')
            or (state.get('product_warranty') or {}).get('reason') == 'order_items_all_in_warranty'):
        return {**state,'return_plan':None,'error':'warranty_unverified'}
    memory = state.get('memory_context') or ''
    followup = state.get('customer_statement_context') or {}
    photos = followup.get('attachment_count') or 0
    request = state.get('body_text') or ''
    if photos:
        request = (followup['customer_message'] + f'\n已收到后续邮件里的 {photos} 张图片，尚未审核内容。'
                   '\n这些图片不能单独证明故障或保修资格。')
    selected = (state.get('service_order_context') or {}).get('selected_item') or {}
    plan_order = selected.get('order_id') if regeneration else None
    user_prompt = f"""{memory}

订单号: {plan_order or (state.get('order_ids') or ['unknown'])[0]}
产品: {state.get('product_series') or 'unknown'} {state.get('product_sku') or ''}
客户诉求: {request}
损坏率: {state.get('damaged_pct') or 0}
已核实保修状态（不得改写）: {state['warranty_status']}

按系统提示输出严格 JSON.
- return_method 3 选 1: online | offline | sea_shipping
- product_condition 4 选 1: new_unopened | opened_unused | used_minor_damage | used_severe_damage
- action_type 9 选 1: resend | replace | partial_refund | full_refund | discount | resend_plus_discount | pay_shipping | buy_more | extend_warranty
- new_unopened → warehouse='us_warehouse' + return_method='online' 必须
- damaged_pct > 0.5 → photo_provided=true 必填
- product_sku + product_name 必填"""

    r = invoke_json('return', user_prompt, max_tokens=600)
    if not r.get('ok'):
        return {**state, 'error': r.get('error') or 'llm_error'}

    plan = r.get('data') or {}
    if regeneration and (not isinstance(plan, dict) or plan.get('action_type') not in ('replace', 'resend')
                         or not plan.get('product_sku') or not plan.get('product_name')):
        return {**state, 'error': 'replacement_plan_invalid'}

    # LLM 偶尔返奇怪 action_type, 兜底为 'resend'
    VALID_ACTIONS = {'resend', 'replace', 'partial_refund', 'full_refund',
                      'discount', 'resend_plus_discount', 'pay_shipping', 'buy_more', 'extend_warranty'}
    if plan.get('action_type') not in VALID_ACTIONS:
        plan['action_type'] = 'resend'

    # LLM 偶尔漏 product_sku / product_name, 兜底从 state 拿
    if not plan.get('product_sku'):
        plan['product_sku'] = state.get('product_sku') or 'UNKNOWN_SKU'
    if not plan.get('product_name'):
        plan['product_name'] = state.get('product_series') or 'UNKNOWN_PRODUCT'
    if photos:
        plan['photo_provided'] = True
        if regeneration:
            # Receipt establishes media availability, never the affected quantity.
            plan['damaged_qty'] = state.get('damaged_qty') or 0
            plan['damaged_pct'] = state.get('damaged_pct') or 0

    try:
        validated = ReturnPlan(**plan)
    except Exception as e:
        return {**state, 'error': f'validation_failed:{e}'[:200]}
    if validated.warranty_status != state['warranty_status']:
        return {**state,'return_plan':None,'error':'warranty_status_mismatch'}
    if ((state.get('service_order_context') or {}).get('selection_basis') == 'customer_exact_sku'
            and validated.product_sku != state['product_sku']):
        return {**state,'return_plan':None,'error':'return_product_mismatch'}

    result = {
        **state,
        'return_plan': validated.model_dump(),
        'tokens_used': state.get('tokens_used', 0) + r.get('tokens', 0)
    }
    if not regeneration:
        return result

    from ..fault_intake import verified_remedy_warranty, draft_verified_policy
    from ..human_review import internal_review
    from ..return_intake import _product_policy_evidence
    from ..return_pdf_policy import matched_pdf_rule
    from app.db import get_db
    if (not verified_remedy_warranty(state)
            or state['warranty_status'] != (state.get('product_warranty') or {}).get('status')):
        return internal_review({**result,'service_review_reason':'warranty_policy_unverified'})
    item=state['service_order_context']['selected_item']
    if validated.product_sku!=item['sku']:
        return {**result,'return_plan':None,'error':'return_product_mismatch'}
    db=get_db()
    executions = []
    evidence=_product_policy_evidence(state,item['sku'],db,execution_log=executions)
    if not evidence:
        from ..return_pdf_policy import _case_kind
        pdf_applicable = bool(_case_kind(state))
        rule=matched_pdf_rule(db,state)
        evidence=[rule['evidence']] if rule else []
        executions.append({'source':'return_pdf_policy_rule','executed':pdf_applicable,
                           'reason':'matched' if rule else 'not_found' if pdf_applicable else 'not_applicable'})
    drafted = draft_verified_policy(result,evidence,'replacement_plan_proposed')
    knowledge = drafted.get('knowledge_result') or {}
    drafted = {**drafted, 'knowledge_result': {**knowledge, 'diagnostics': {
        **(knowledge.get('diagnostics') or {}), 'source_executions': executions}}}
    if (drafted.get('error') or drafted.get('deferred') or not drafted.get('reply_draft')
            or drafted.get('service_review_reason') != 'replacement_plan_proposed'):
        return {**drafted, 'return_plan': None}
    from agent.rag.service_knowledge import validate_citations
    check = validate_citations(drafted['reply_draft'], (drafted.get('knowledge_result') or {}).get('evidence') or [])
    if check['status'] != 'ok':
        return internal_review({**drafted, 'citation_check': check, 'error': 'replacement_proposal_citation_unverified',
                                'service_review_reason': 'replacement_proposal_citation_unverified'})
    from ..customer_reply import customer_reply
    from uuid import uuid4
    customer_draft = customer_reply(drafted['reply_draft'])
    if not customer_draft.strip():
        return internal_review({**drafted, 'error':'empty_draft',
                                'service_review_reason':'replacement_proposal_customer_reply_empty'})
    proposed = {**drafted, 'citation_check': check, 'return_plan': validated.model_dump(),
                'rag_evidence': [{**row, 'used_in_context':True} for row in knowledge.get('evidence') or []]}
    seal = {'version': 1, 'generation_id': uuid4().hex, 'binding_sha256': _proposal_binding(proposed),
            'draft_sha256': _sha(proposed['reply_draft']),
            'customer_draft_sha256': _sha(customer_draft)}
    seal['proposal_id'] = _sha(seal)
    return {**proposed, 'service_followup': {**proposed['service_followup'], 'replacement_proposal': seal}}
