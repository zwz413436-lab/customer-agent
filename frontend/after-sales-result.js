(function(root){
  const knownErrors={
    reshipment_no_inventory:'所选店铺的补发商品库存不足，请核对店铺与商品 MSKU。',
    replacement_msku_unresolved:'所选商品缺少可用 MSKU，请核对产品信息。',
    reshipment_mixed_shops:'一张补发单的商品必须属于同一店铺，请分开提交。',
    duplicate_reshipment_msku:'多行商品对应相同 MSKU，请合并后提交。',
    preview_shop_order_mismatch:'所选店铺与原订单店铺不一致。',
    preview_shop_product_mismatch:'商品关联店铺已变化，请重新核对。',
    lingxing_shop_not_resolved:'商品店铺未能唯一匹配领星店铺。',
    lingxing_order_lookup_failed:'领星订单或店铺查询失败，本次尚未提交创建订单。请检查领星连接后重试查询。',
    original_order_item_not_found:'未找到匹配的原订单商品，请核对原订单和 MSKU。',
    invalid_reshipment:'补发资料不完整或格式错误，请展开核对商品、数量和收货信息。',
    reshipment_rejected:'领星拒绝创建订单，请核对店铺、商品及收货资料。',
    reshipment_result_unconfirmed:'原订单已有发货结果待核对，请先核对原单，未再次下单。',
    retry_order_number_changed:'重试须沿用原补发编号，请核对后再提交。',
    lingxing_unreachable:'领星连接失败，订单创建结果待核对。请先查单，不要重复提交。',
    lingxing_timeout:'领星响应超时，订单可能已创建。请先查单，不要重复提交。',
    after_sales_connection_unconfirmed:'未收到本地服务的完整响应，提交结果待核对。请先刷新状态，不要重复提交。',
    refund_preparation_failed:'领星订单或退款历史查询失败，本次尚未提交退款。',
    refund_execution_unavailable:'退款执行尚未启用或专用凭据不完整，本次未提交。',
    refund_test_amount_only:'当前页面真实退款测试仅支持 USD 0.01。',
    refund_single_item_required:'该订单含多条商品，基础退款暂不支持，请在领星后台处理。',
    refund_request_archived:'原退款申请已停用，请重新打开邮件查看现有申请。',
    refund_already_in_progress:'该订单已有退款记录，请核对结果，勿重复退款。',
    refund_history_unverified:'退款历史或可退余额尚未核实，本次未提交。',
  };
  function failure(record){
    const details=record.submission?.error_details || record.upstream_error_details || [];
    const raw=typeof details==='string'?details:JSON.stringify(details);
    const code=record.error || details.find?.(item=>item?.code)?.code;
    if(knownErrors[code])return knownErrors[code];
    if(/no inventory available|库存不足|无可用库存/i.test(raw))return knownErrors.reshipment_no_inventory;
    const message=record.submission?.message || '';
    if(['401','403'].includes(String(record.upstream_code ?? record.submission?.code)) || /授权|权限/.test(raw+message))
      return '领星授权校验未通过：'+(message || (typeof details[0]==='string'?details[0]:'请核对当前业务使用的 AppID、授权及权限。'));
    if(message&&Array.isArray(details)&&details.length)return [message,...details.map(item=>typeof item==='string'?item:item?.message||item?.code||'')].filter(Boolean).join('；').slice(0,1000);
    if(message)return message;
    if(Array.isArray(details)&&details.length)return details.map(item=>typeof item==='string'?item:item?.message || item?.code || '').filter(Boolean).join('；').slice(0,1000);
    return knownErrors[record.error] || record.error || '';
  }
  function summarize(kind,record={}){
    const state=record.status,reason=failure(record);
    const output=(title,detail,tone='pending')=>({title,detail,tone});
    if(kind==='reship'){
      if(record.simulated===true){
        const result=summarize(kind,{...record,simulated:false});
        return {...result,title:'模拟：'+result.title,detail:'本次为模拟操作，未创建真实领星订单。'+
          (state==='created'?'模拟单号：'+(record.reshipment_order_id || record.order_id):result.detail)};
      }
      if(state==='created')return output('补发订单创建成功','补发单号：'+(record.reshipment_order_id || record.order_id)+'；已创建订单，实际发货以领星物流状态为准。','success');
      if(state==='rejected')return output('补发订单创建失败',reason || '领星拒绝创建，请核对订单资料。','error');
      if(state==='submitting')return output('补发订单提交中','请等待返回结果，不要重复提交。');
      return output(state==='unknown'?'订单创建结果待核对':'补发操作未完成',reason || '尚未确认订单是否创建，请先查单，不要重复提交。','warning');
    }
    if(kind==='refund'){
      const money=[record.currency,record.amount].filter(Boolean).join(' ');
      if(state==='succeeded'&&record.receipt_confirmed===true)return output('退款成功，已确认到账',money,'success');
      if(state==='succeeded')return output('平台退款成功，到账待核实',money+'；尚未确认客户实际到账。');
      if(state==='processing')return output('退款处理中',money+'；领星已受理，尚未核实实际退款结果。');
      if(state==='ready')return output('退款申请已确认，尚未提交',money+'；请展开核对商品和金额后提交。');
      if(state==='pending_confirmation')return output('退款申请待客服确认',money+'；尚未提交领星。');
      if(state==='failed')return output('退款失败',reason || '请核对领星退款操作记录及失败原因。','error');
      return output(state==='submitting'?'退款提交中':'退款结果待核对',reason || '尚未取得明确退款结果，请先核对，不要重复提交。','warning');
    }
    if(kind==='approval'){
      if(record.error||!state)return output('退换货审批未完成',reason || '尚未确认审批是否保存或批准，请先刷新状态。','warning');
      const title={awaiting_address:'待客户提供地址',awaiting_details:'待补全退换货信息',pending_approval:'退换货方案待审批',approved:'退换货方案已批准'}[state] || '退换货审批状态待核对';
      return output(title,state==='approved'?'仅完成客服审批，尚未代表领星工单创建、收货或退款完成。':'审批单已保存；后续执行结果将单独显示。');
    }
    const name=record.kind==='exchange'?'换货':'退货';
    if(state==='awaiting_receipt')return output(name+'工单已创建，待收货','领星工单号：'+(record.work_order_id || '待核对'));
    if(['completed','received','replacement_linked'].includes(state))return output(name+'已确认收货',
      (record.reshipment_order_id?'已关联补发单：'+record.reshipment_order_id+'；':'')+'收货完成不代表退款成功。','success');
    return output(name+'处理结果待核对',reason || '请核对审批和领星工单状态。','warning');
  }
  const api={summarize};
  if(typeof module==='object'&&module.exports)module.exports=api;
  else root.AfterSalesResult=api;
})(typeof window==='undefined'?globalThis:window);
