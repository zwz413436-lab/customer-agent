const {Router} = require('express');

const success = code => [0, '0', 200, '200'].includes(code);
function hasProducts(result) {
  return success(result?.code) && Array.isArray(result.data) && result.data.length > 0 &&
    result.data.every(order => Array.isArray(order.item_list) && order.item_list.length > 0);
}
function errorStatus(error) {
  return ['TimeoutError', 'AbortError'].includes(error?.name) ||
    ['ETIMEDOUT', 'UND_ERR_CONNECT_TIMEOUT'].includes(error?.code || error?.cause?.code) ? 504 : 502;
}
function orderAmount(order) {
  const value = order.order_total_amount;
  if (value === null || value === undefined || String(value).trim() === '') return '';
  return [order.icon || order.currency || '', String(value)].filter(Boolean).join(' ').trim();
}

function createOrderLookupRouter({queryOrder}) {
  const router = Router();
  // Existing Python consumers expect full order data, rather than UI summary rows.
  router.get('/lingxing/order/:orderId', async (req, res) => {
    try {
      const result = await queryOrder(req.params.orderId);
      if (result?.code === -1 && Array.isArray(result.data) && !result.data.length) {
        return res.status(404).json({success: false, error: 'order_not_found'});
      }
      if (!hasProducts(result)) return res.status(502).json({success: false, error: 'order_lookup_incomplete'});
      return res.json(result);
    } catch (error) {
      const status = errorStatus(error);
      return res.status(status).json({success: false, error: status === 504 ? 'order_lookup_timeout' : 'order_lookup_failed'});
    }
  });

  router.post('/orders/query', async (req, res) => {
    const input = req.body?.order_id;
    if (typeof input !== 'string' || !input.trim()) return res.status(400).json({error: '缺少有效 order_id'});
    const ids = [...new Set(input.split(/[,，\s]+/).filter(Boolean))];
    const rows = [];
    for (const id of ids) {
      try {
        const result = await queryOrder(id);
        if (!hasProducts(result)) {
          rows.push({order_id: id, product_name: '', purchase_date: '', order_amount: '',
            error: result?.code === -1 ? '未找到' : '订单信息暂不完整'});
          continue;
        }
        for (const order of result.data) {
          for (const item of order.item_list) rows.push({order_id: id,
            product_name: item.product_name || item.title || '',
            purchase_date: (order.purchase_date_local || '').substring(0, 10),
            order_amount: orderAmount(order)});
        }
      } catch (error) {
        rows.push({order_id: id, product_name: '', purchase_date: '', order_amount: '',
          error: errorStatus(error) === 504 ? '订单查询超时' : '订单查询失败，请稍后重试'});
      }
    }
    return res.json({success: true, data: rows});
  });
  return router;
}

module.exports = {createOrderLookupRouter};
