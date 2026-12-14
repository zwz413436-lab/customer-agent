const refundPolicySources = new Set(['product_issue_reference','return_pdf_policy_rule','reviewed_business_rule']);

function readRefundDraftPolicy(db,readCard,conversationId,refund) {
  const rows = db.prepare(`
    SELECT id,sku,currency FROM order_item
    WHERE conversation_id=? AND order_id=? AND platform_item_id=? AND active=1
  `).all(conversationId,refund.order_id,refund.order_item_id);
  if (rows.length !== 1) return null;
  const [item] = rows;
  const card = readCard(db,conversationId);
  const orderProduct = card?.order_product;
  const boundId = orderProduct?.id ?? orderProduct?.item_id;
  if (!orderProduct || card.stale || card.requires_regeneration || !item.sku ||
      orderProduct.order_id !== refund.order_id || orderProduct.sku !== item.sku ||
      (boundId == null || String(boundId) !== String(item.id)) || item.currency !== refund.currency) return null;

  const evidence = (card.evidence || []).find(entry =>
    entry.current_version_valid === true && refundPolicySources.has(entry.source_type) &&
    typeof entry.evidence_id === 'string' && /\brefund\w*\b|退款|退费|退赔/i.test(entry.supported_quote || entry.text || ''));
  if (!evidence) return null;
  return {id:evidence.evidence_id, version:String(evidence.version ?? ''), quote:evidence.supported_quote || evidence.text};
}

async function requestRefundReply(agentUrl,request) {
  const response = await fetch(new URL('/internal/refund-reply',agentUrl),{
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify(request),
    signal:AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error('refund_reply_agent_unavailable');
  return response.json();
}

module.exports = {readRefundDraftPolicy,requestRefundReply};
