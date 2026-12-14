(() => {
  const byId = id => document.getElementById(id);
  const returnForm = byId('reviewReturnForm');
  const refundForm = byId('reviewRefundForm');
  const approveReturn = byId('reviewReturnApprove');
  const kindSelect = byId('reviewAfterSalesKind');
  const confirmRefund = byId('reviewRefundConfirm');
  const submitRefund = byId('reviewRefundSubmit');
  const refundSave = byId('reviewRefundSave');
  const newRefund = byId('reviewRefundNew');
  const refundHistory = byId('reviewRefundHistory');
  const useRefundDraft = byId('reviewUseRefundDraft');
  const status = byId('reviewAfterSalesStatus');
  const orderSelect = byId('reviewAfterSalesOrder');
  const orderForm = byId('reviewAfterSalesOrderForm');
  const orderInput = byId('reviewAfterSalesOrderInput');
  const orderNotice = byId('reviewAfterSalesOrderNotice');
  const quantityInput = byId('reviewAfterSalesQuantity');
  const outboundForm = byId('reviewOutboundForm');
  const checkout = byId('reviewOutboundOrder');
  const realOutboundSubmit = byId('reviewOutboundRealSubmit');
  const outboundVerify = byId('reviewOutboundVerify');
  const outboundProduct = byId('reviewOutboundProduct');
  const outboundSearch = byId('reviewOutboundProductSearch');
  const outboundItems = byId('reviewOutboundItems');
  const addOutboundItem = byId('reviewAddOutboundItem');
  const itemRows = () => Array.from(outboundItems.querySelectorAll('[data-outbound-item]'));
  const issueTypeSelect=byId('reviewOutboundIssueType');
  const refundIssueTypeSelect=byId('reviewRefundIssueType');
  let issueTypesLoad;
  const addressChoices = byId('reviewOutboundAddressChoices');
  const shippingAddress = byId('reviewShippingAddress');
  const editorPanel=byId('reviewAfterSalesEditor');
  const togglePanel=byId('reviewAfterSalesToggle');
  const titleToggle=byId('reviewAfterSalesTitleToggle');
  const resultPanel=byId('reviewAfterSalesResult');
  const refreshResult=byId('reviewAfterSalesRefresh');
  const retryResult=byId('reviewAfterSalesRetry');
  const recentResults=new Map();
  let catalog = [];
  let catalogLoad;
  let shopLoad;

  const addressFields = ['source_message_id','receiver','phone','address1','city','region','postcode','country_code'];
  const tabs = [
    [byId('reviewReturnTab'),byId('reviewReturnPanel')],
    [byId('reviewRefundTab'),byId('reviewRefundPanel')],
    [byId('reviewSmallParcelTab'),byId('reviewSmallParcelPanel')],
  ];
  const value = (form,key) => form.elements.namedItem(key).value.trim();
  const set = (form,key,data) => { form.elements.namedItem(key).value = data ?? ''; };
  const caseNoteFields = ['issue_detail','resolution'];
  const readCaseNotes = form => Object.fromEntries(caseNoteFields.map(field=>[field,value(form,field)]));
  const refundCaseFields = () => ({
    ...(refundIssueTypeSelect.value ? {issue_type:refundIssueTypeSelect.value} : {}),
    ...readCaseNotes(refundForm),
  });
  let active = false;
  let context;

  const labels = {
    awaiting_address:'待客户提供地址',
    awaiting_details:'待补齐商品、数量或金额依据',
    pending_approval:'待客服审批',
    approved:'方案已批准',
    pending_confirmation:'退款申请待确认',
    ready:'退款申请已确认，待执行',
    submitting:'退款提交中',
    processing:'退款处理中',
    unknown:'退款结果待核对',
    succeeded:'平台退款成功，到账待核实',
    failed:'退款失败',
  };
  const errors = {
    address_selection_required:'存在多个地址或地址选择已失效，请先核对并选用地址。',
    address_candidates_changed:'地址资料已更新，请重新选择地址。',
    address_candidate_invalid:'这个地址目前不能使用，请核对其他候选地址。',
    customer_confirmation_required:'未找到当前来信，请重新打开邮件。',
    customer_address_evidence_required:'暂未自动找到可核对的客户地址，请核对来信和地址信息。',
    return_policy_evidence_invalid:'政策依据已过期或与商品不符，请重新核对。',
    return_approval_not_ready:'审批单资料未齐全，或版本已变化。',
    return_buyer_details_required:'退货前请补齐收件人、详细地址、城市和联系电话。',
    return_approval_version_or_execution_conflict:'审批单有新版本或已开始执行，请重新打开来信。',
    idempotency_conflict:'这封来信和商品已有申请，请重新打开来信查看。',
    refund_test_amount_only:'当前真实退款仅支持 USD 0.01 测试金额。',
    refund_single_item_required:'该订单有多条商品，请分别填写每行退款金额，合计须等于总额。',
    invalid_refund_allocation:'请核对各商品退款金额：每行须大于0，合计必须等于拟退款总额。',
    reshipment_result_unconfirmed:'原订单已有补发结果待核对，请先核对原申请，未再次下单。',
    retry_order_number_changed:'重试须沿用原补发编号，请核对后再提交。',
    refund_order_or_amount_unverified:'请核对原订单、商品实付及退款金额。',
    refund_history_unverified:'暂未核实已退金额，请稍后刷新或在领星核对后再提交。',
    refund_amount_exceeds_remaining:'本次金额超过商品剩余可退金额，请扣除以前已退的金额。',
    refund_request_archived:'原退款申请已停用，请重新打开邮件查看现有申请。',
    refund_already_in_progress:'此订单已有退款记录，请先核对结果。',
    refund_execution_unavailable:'真实退款尚未启用，请先核实领星金额单位。',
    refund_reply_policy_required:'请先核对该订单商品的退款政策。',
    invalid_refund:'请核对订单商品、币种、金额和原因。',
    invalid_proposed_refund:'请核对拟退款金额、商品币种及计算依据。',
  };

  const label = record => record.receipt_confirmed === true ? '\u9000\u6b3e\u5df2\u786e\u8ba4\u5230\u8d26' : labels[record.status] || record.status;

  function selectTab(index, focus = false) {
    tabs.forEach(([tab,panel],i) => {
      tab.setAttribute('aria-selected',String(i === index));
      tab.tabIndex = i === index ? 0 : -1;
      panel.hidden = i !== index;
    });
    const record = index === 0 ? context?.approval : index === 1
      ? context?.refund || (value(refundForm,'mode') === 'return' ? context?.approval : null)
      : null;
    status.hidden = index === 2;
    status.textContent = record ? label(record) : '';
    const addressSlot = byId(index === 2 ? 'reviewSmallParcelAddressSlot' : 'reviewOutboundAddressSlot');
    if (addressSlot.nextElementSibling !== shippingAddress) addressSlot.after(shippingAddress);
    syncShippingPhone();
    if (index === 2) prefillOutbound(context);
    window.ReviewSmallParcel?.setVisible(index === 2);
    if (focus) tabs[index][0].focus();
  }
  tabs.forEach(([tab],index) => {
    tab.addEventListener('click',() => selectTab(index));
    tab.addEventListener('keydown',event => {
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'ArrowLeft' ? index - 1 : index + 1;
      selectTab(event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
        : (next + tabs.length) % tabs.length,true);
    });
  });

  const current = ctx => active && ctx === context;
  const resultKey=ctx=>JSON.stringify([ctx.conv.conversation_id,ctx.messageId]);
  function collapsePanel(collapsed=true){
    editorPanel.hidden=collapsed;
    togglePanel.textContent=collapsed?'展开':'收起';
    togglePanel.setAttribute('aria-expanded',String(!collapsed));
    titleToggle.setAttribute('aria-expanded',String(!collapsed));
  }
  function renderResult(ctx){
    const saved=ctx?.lastResult;
    resultPanel.hidden=!saved;
    refreshResult.hidden=!saved?.key;
    retryResult.hidden=saved?.kind!=='reship'||!saved?.key||saved.record?.recovery?.can_retry!==true;
    retryResult.textContent='修改后重试';
    if(!saved)return;
    const result=window.AfterSalesResult.summarize(saved.kind,saved.record);
    resultPanel.dataset.tone=result.tone;
    byId('reviewAfterSalesResultTitle').textContent=result.title;
    byId('reviewAfterSalesResultOrder').textContent=saved.orderId?'原订单：'+saved.orderId:'';
    byId('reviewAfterSalesResultDetail').textContent=result.detail;
  }
  function showResult(ctx,kind,record,{collapse=false,key,orderId}={}){
    ctx.lastResult={kind,record,key:record.simulated ? null : key || record.request_key,
      orderId:orderId || record.original_order_id || (kind==='reship'?orderSelect.value:record.order_id || record.product?.order_id || orderSelect.value)};
    recentResults.set(resultKey(ctx),ctx.lastResult);
    if(recentResults.size>100)recentResults.delete(recentResults.keys().next().value);
    if(!current(ctx))return;
    renderResult(ctx);
    if(collapse){
      const editing=editorPanel.contains(document.activeElement);
      collapsePanel();
      if(editing){togglePanel.focus({preventScroll:true});resultPanel.scrollIntoView({block:'nearest'});}
    }
  }
  togglePanel.addEventListener('click',()=>collapsePanel(!editorPanel.hidden));
  titleToggle.addEventListener('click',()=>collapsePanel(!editorPanel.hidden));
  async function postOperation(url,body){
    let response;
    try{response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});}
    catch{throw new Error('after_sales_connection_unconfirmed');}
    let result;
    try{result=await response.json();}catch{throw new Error('after_sales_connection_unconfirmed');}
    if(!response.ok&&!result.status){const error=new Error(result.error || '操作结果暂无法读取。');error.result=result;throw error;}
    return result;
  }
  refreshResult.addEventListener('click',async()=>{
    const ctx=context,saved=ctx?.lastResult;
    if(!current(ctx)||!saved?.key||refreshResult.disabled)return;
    ctx.resultRefreshing=true;updateActions();
    try{
      const module={reship:'reshipments',refund:'refunds',approval:'return-approvals',return:'returns'}[saved.kind];
      const record=saved.kind==='reship'&&['unknown','submitting'].includes(saved.record?.status)
        ?await postOperation(recordUrl(ctx,module,saved.key)+'/reconcile',{}):await read(recordUrl(ctx,module,saved.key));
      if(!current(ctx)||ctx.lastResult!==saved)return;
      if(!record)throw new Error('尚未查到本地申请记录，请先核对，勿重复提交。');
      if(saved.kind==='approval'&&record.status==='approved'){
        const work=await read(recordUrl(ctx,'returns',saved.key));
        if(!current(ctx)||ctx.lastResult!==saved)return;
        if(work?.request_key===saved.key&&work.order_id===record.product?.order_id){
          showResult(ctx,'return',work,{key:saved.key,orderId:work.order_id});return;
        }
      }
      if(saved.kind==='reship'){
        const verified=await read(recordUrl(ctx,module,saved.key)+'/verify');
        if(!current(ctx)||ctx.lastResult!==saved)return;
        if(verified?.verified)record.status='created';
      }
      if(saved.kind==='refund'&&ctx.refund?.request_key===saved.key)populateRefund(ctx,record);
      else showResult(ctx,saved.kind,record,{key:saved.key,orderId:saved.orderId});
    }catch(error){
      if(current(ctx)&&ctx.lastResult===saved)byId('reviewAfterSalesResultDetail').textContent='状态刷新未确认：'+error.message+'；原结果保留，勿重复提交。';
    }finally{ctx.resultRefreshing=false;if(current(ctx))updateActions();}
  });
  function prepareReshipRetry(ctx,record){
    if(!current(ctx)||!record.recovery?.can_retry)return;
    ctx.outboundRetry={key:record.request_key,token:record.recovery.retry_token,orderId:record.original_order_id};
    showResult(ctx,'reship',record,{key:record.request_key,orderId:record.original_order_id});
    collapsePanel(false);selectTab(0);checkout.open=true;
    const input=record.retry_input;
    if(input){
      const originals=(ctx.conv._orderItems||[]).filter(item=>item.active!==0&&item.order_id===record.original_order_id&&item.seller_sku===input.original_msku);
      ctx.originalProductEdited=true;set(outboundForm,'original_item',originals.length===1?String(originals[0].id):'');
      for(const [name,field] of [['receiver','receiver'],['country_code','country_code'],['region','region'],['city','city'],['postcode','postcode'],['address1','address1'],['phone','phone_number']])
        set(outboundForm,name,input.address?.[field]);
      for(const name of ['delivery_operation','delivery_service'])set(outboundForm,name,input[name]);
      const preview=input.preview;
      if(preview){
        for(const [name,key] of [['shop','shopId'],['packing_date','packingDate'],['packing_number','packingNumber'],['packing_note','packingNote'],['buyer_email','buyerEmail']])set(outboundForm,name,preview[key]);
        set(outboundForm,'order_number',record.reshipment_order_id || record.order_id);
        for(const [name,key] of [['same_order','sameOrder'],['unbranded','unbranded'],['block_amazon','blockAmazon']])outboundForm.elements[name].checked=Boolean(preview[key]);
      }
      itemRows().slice(1).forEach(row=>row.remove());
      for(const [index,item] of input.items.entries()){
        let row=itemRows()[index];
        if(!row){row=itemRows()[0].cloneNode(true);row.querySelectorAll('[id]').forEach(node=>node.removeAttribute('id'));outboundItems.append(row);}
        row.querySelector('[data-item-search]').value='';setCatalogOptions(row.querySelector('[data-item-product]'),row.querySelector('[data-item-search]'));
        row.querySelector('[data-item-product]').value=item.replacement_sku||'';row.querySelector('[data-item-quantity]').value=item.quantity;
      }
      ctx.shipmentProductEdited=true;syncOutboundShop();syncPackingNumber();updateActions();
    }
    byId('reviewOutboundStatus').textContent='将沿用原补发编号重试，请核对商品、数量和地址，再点击创建补发单。';
  }
  retryResult.addEventListener('click',()=>{const ctx=context,saved=ctx?.lastResult;if(current(ctx)&&saved?.kind==='reship')prepareReshipRetry(ctx,saved.record);});
  const operator = '客服';
  const product = (ctx,id) => (ctx?.conv._orderItems || []).find(item => String(item.id) === id);
  const endpoint = (ctx,module) => '/api/conversations/' + encodeURIComponent(ctx.conv.conversation_id) + '/' + module;
  const recordUrl = (ctx,module,key) => endpoint(ctx,module) + '/' + encodeURIComponent(key);

  const logisticsPanel = byId('reviewReshipmentLogistics');
  const logisticsText = data => data == null || String(data).trim() === '' ? '暂未获取' : String(data);
  function logisticsNode(tag,text,className) {
    const node=document.createElement(tag);
    if(text!==undefined)node.textContent=text;
    if(className)node.className=className;
    return node;
  }
  function logisticsNumber(label,value,kind,showLabel=true) {
    const number=value==null?'':String(value).trim();
    const group=logisticsNode('span',undefined,'review-number-group review-reshipment-'+kind);
    const text=logisticsNode('span',(showLabel?label+'：':'')+logisticsText(number),'review-number-value');
    text.title=number;
    group.append(text);
    if(!number)return group;
    const button=logisticsNode('button',undefined,'review-number-copy');
    button.type='button';button.title='复制'+label;button.ariaLabel='复制'+label+' '+number;
    button.dataset.logisticsCopy=number;button.dataset.logisticsCopyKind=kind;
    button.addEventListener('click',async event=>{
      event.stopPropagation();
      if(typeof window.doCopy==='function'){window.doCopy(number,label+'已复制');return;}
      try{await navigator.clipboard.writeText(number);button.title='已复制';}
      catch{button.title='复制失败，请手动选择编号';}
    });
    group.append(button);return group;
  }
  function logisticsInstant(value,defaultZone='+08:00') {
    const text=String(value||'').trim().replace(' ','T');
    const day=text.slice(0,10),calendar=new Date(day+'T00:00:00Z');
    if(!/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/i.test(text)||
      !Number.isFinite(calendar.getTime())||calendar.toISOString().slice(0,10)!==day)return NaN;
    return Date.parse(text+(/(?:Z|[+-]\d{2}:\d{2})$/i.test(text)?'':defaultZone));
  }
  function logisticsCheckedTime(value) {
    const stamp=logisticsInstant(value,'Z');
    return Number.isFinite(stamp)?new Date(stamp+8*3600000).toISOString().slice(0,19).replace('T',' ')+'（北京时间）':'暂未获取';
  }
  function latestParcelTracking(parcel) {
    const latest=(Array.isArray(parcel.tracking_events)?parcel.tracking_events:[])
      .filter(event=>event&&Number.isFinite(logisticsInstant(event.eventDate)))
      .sort((a,b)=>logisticsInstant(b.eventDate)-logisticsInstant(a.eventDate))[0];
    const text=latest?[...new Set([latest.event,latest.eventDescription].map(value=>String(value||'').trim()).filter(Boolean))].join('，'):'';
    return text||logisticsText(parcel.status);
  }
  function renderReshipments(ctx) {
    logisticsPanel.replaceChildren();
    logisticsPanel.hidden=!current(ctx);
    if(!current(ctx))return;
    if(!orderSelect.value){logisticsPanel.append(logisticsNode('p','请选择原订单查看补发物流。'));return;}
    if(ctx.reshipmentLoading){logisticsPanel.append(logisticsNode('p','正在读取补发记录…'));return;}
    if(ctx.reshipmentError)logisticsPanel.append(logisticsNode('p','补发记录查询失败，请重新打开面板重试。'));
    if(!ctx.reshipments?.length){logisticsPanel.append(logisticsNode('p',ctx.reshipmentError?'暂未获取':'暂无已创建的补发单。'));return;}
    for(const record of ctx.reshipments){
      const card=logisticsNode('section',undefined,'review-reshipment-record');
      const data=record.logistics || {};
      const failed=record.logisticsFailed || data.query_status==='unavailable';
      const packages=Array.isArray(data.packages)?data.packages:[];
      const heading=logisticsNode('div',undefined,'review-reshipment-heading');
      const unsent=record.provider==='4px'?['failed','unconfirmed'].includes(record.status):['rejected','unknown','submitting'].includes(record.status);
      heading.append(logisticsNumber(unsent?'补发编号':'补发单',unsent?record.request_key:(record.reshipment_order_id || record.order_id),'order'));
      const tracking=[...new Set(packages.map(parcel=>String(parcel.tracking_number||'').trim()).filter(Boolean))];
      if(tracking.length)tracking.forEach((number,index)=>heading.append(logisticsNumber('物流单号',number,'tracking',index===0)));
      else heading.append(logisticsNumber('物流单号',null,'tracking'));
      card.append(heading);
      if(record.provider==='4px'){
        const products=Array.isArray(record.items)?record.items.map(item=>item.productName+' × '+item.quantity).join('；'):'';
        const fee=record.estimatedFee;
        const amount=Number.isSafeInteger(fee?.amountMinor)&&/^[A-Z]{3}$/.test(fee.currency||'')
          ? new Intl.NumberFormat('zh-CN',{style:'currency',currency:fee.currency}).format(fee.amountMinor/100):'';
        const summary=[products,record.channelCode&&'渠道 '+record.channelCode,amount&&'预估运费 '+amount].filter(Boolean).join(' · ');
        if(summary)card.append(logisticsNode('p',summary));
      }
      if(unsent){
        const parcel=record.provider==='4px';
        const message=parcel?(record.status==='failed'?'下单失败 · 递四方拒绝了下单请求。':'提交结果待核对 · 尚未取得递四方委托单号。')
          :window.AfterSalesResult.summarize('reship',record).detail||'补发结果待核对，请先查询原单。';
        card.append(logisticsNode('p',record.reconcileMessage||message,'review-reshipment-warning'));
        const reconcile=logisticsNode('button',record.logisticsRefreshing?'正在核对…':parcel?'核对递四方运单':'核对领星订单','review-secondary-button');
        reconcile.type='button';
        reconcile.disabled=Boolean(record.logisticsRefreshing);
        reconcile.addEventListener('click',async()=>{
          if(parcel)return void reconcileSmallParcel(ctx,record);
          record.logisticsRefreshing=true;renderReshipments(ctx);
          try{await postOperation(recordUrl(ctx,'reshipments',record.request_key)+'/reconcile',{});await loadReshipments(ctx,true);}
          catch{record.reconcileMessage='暂时无法核对原补发单，未再次下单。';}
          finally{record.logisticsRefreshing=false;if(current(ctx))renderReshipments(ctx);}
        });
        card.append(reconcile);
        if(record.recovery?.can_retry){
          const retry=logisticsNode('button','修改后重试','review-secondary-button');retry.type='button';
          retry.addEventListener('click',()=>{
            if(parcel){collapsePanel(false);selectTab(2);window.ReviewSmallParcel?.resumeFailed(record.request_key);}
            else prepareReshipRetry(ctx,record);
          });card.append(retry);
        }
        logisticsPanel.append(card);
        continue;
      }
      if(record.labelPending){
        card.append(logisticsNode('p','货件已创建，面单待保存。','review-reshipment-warning'));
        const retry=logisticsNode('button',record.logisticsRefreshing?'正在补取…':'补取面单','review-secondary-button');
        retry.type='button';
        retry.disabled=Boolean(record.logisticsRefreshing);
        retry.addEventListener('click',()=>void reconcileSmallParcel(ctx,record));
        card.append(retry);
        if(record.reconcileMessage)card.append(logisticsNode('p',record.reconcileMessage,'review-reshipment-warning'));
      }
      if(failed)card.append(logisticsNode('p',packages.length?'物流查询失败 · 以下为历史记录，当前状态待核实。':'物流查询失败 · 暂未获取。','review-reshipment-warning'));
      const latest=packages.map((parcel,index)=>(packages.length>1?'第'+(index+1)+'票：':'')+latestParcelTracking(parcel)).join('；')||'暂未获取';
      card.append(logisticsNode('p','最新轨迹：'+latest,'review-reshipment-latest'));
      if(data.checked_at)card.append(logisticsNode('p','最近查询：'+logisticsCheckedTime(data.checked_at)));
      const refresh=logisticsNode('button',record.logisticsRefreshing?'正在刷新物流…':'刷新物流','review-secondary-button');
      refresh.type='button';refresh.dataset.logisticsRefresh=record.request_key;
      refresh.disabled=Boolean(record.logisticsRefreshing);
      refresh.addEventListener('click',()=>void refreshReshipmentLogistics(ctx,record));
      card.append(refresh);logisticsPanel.append(card);
    }
  }
  async function loadReshipments(ctx,force=false) {
    if(!current(ctx))return;
    const orderId=orderSelect.value;
    if(!force&&ctx.reshipmentOrder===orderId)return;
    const request=Symbol();ctx.reshipmentRead=request;ctx.reshipmentOrder=orderId;
    ctx.reshipments=[];ctx.reshipmentError=false;ctx.reshipmentLoading=Boolean(orderId);
    renderReshipments(ctx);
    if(!orderId)return;
    const selected=()=>current(ctx)&&ctx.reshipmentRead===request&&orderSelect.value===orderId;
    try{
      const query='?original_order_id='+encodeURIComponent(orderId);
      const results=await Promise.allSettled([
        read(endpoint(ctx,'reshipments')+query+'&include_pending=1'),read(endpoint(ctx,'small-parcel/shipments')+query),
      ]);
      if(!selected())return;
      ctx.reshipmentError=results.some(result=>result.status==='rejected');
      if(ctx.reshipmentError)ctx.reshipmentOrder=null;
      ctx.reshipments=results.flatMap(result=>result.status==='fulfilled' && Array.isArray(result.value?.records)
        ? result.value.records : []).filter(record=>!record.simulated&&record.original_order_id===orderId&&(
          ['created','rejected','unknown','submitting'].includes(record.status)||(record.provider==='4px'&&['failed','unconfirmed'].includes(record.status))
        ));
    }catch{if(selected()){ctx.reshipmentError=true;ctx.reshipmentOrder=null;}}
    finally{if(selected()){ctx.reshipmentLoading=false;renderReshipments(ctx);}}
  }
  async function reconcileSmallParcel(ctx,record) {
    const orderId=orderSelect.value, request=ctx.reshipmentRead;
    if(!current(ctx)||record.logisticsRefreshing)return;
    const selected=()=>current(ctx)&&orderSelect.value===orderId&&ctx.reshipmentRead===request;
    record.logisticsRefreshing=true;
    renderReshipments(ctx);
    try {
      const result=await postOperation(recordUrl(ctx,'small-parcel/shipments',record.request_key)+'/reconcile',{orderId});
      if(!selected())return;
      if(result.found) await loadReshipments(ctx,true);
      else record.reconcileMessage='递四方暂未查到对应货件。';
    } catch(error) {
      if(selected())record.reconcileMessage=error.result?.error||'暂时无法核对递四方运单。';
    } finally {
      record.logisticsRefreshing=false;
      if(selected())renderReshipments(ctx);
    }
  }

  async function refreshReshipmentLogistics(ctx,record) {
    const orderId=orderSelect.value,request=ctx.reshipmentRead;
    if(!current(ctx)||record.logisticsRefreshing)return;
    const selected=()=>current(ctx)&&orderSelect.value===orderId&&ctx.reshipmentRead===request&&ctx.reshipments.includes(record);
    record.logisticsRefreshing=true;renderReshipments(ctx);
    try{
      const parcel=record.provider==='4px';
      const path=recordUrl(ctx,parcel?'small-parcel/shipments':'reshipments',record.request_key)+'/logistics';
      const data=await read(path+(parcel?'?original_order_id='+encodeURIComponent(orderId):''));
      if(!selected())return;
      if(!data)throw new Error('logistics_unavailable');
      record.logistics=data;record.logisticsFailed=false;
    }catch{if(selected())record.logisticsFailed=true;}
    finally{record.logisticsRefreshing=false;if(selected())renderReshipments(ctx);}
  }

  async function hashKey(prefix,value) {
    if (!globalThis.crypto?.subtle) {
      const response=await fetch('/api/after-sales/request-key',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({prefix,value})});
      if(!response.ok)throw new Error('请求标识生成失败，请刷新页面后重试。');
      return (await response.json()).key;
    }
    const digest = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value));
    return prefix + Array.from(new Uint8Array(digest),byte => byte.toString(16).padStart(2,'0')).join('');
  }

  async function read(url) {
    const response = await fetch(url);
    if (response.status === 404) return null;
    if (!response.ok) throw new Error('读取审批记录失败');
    return response.json();
  }

  function readIssueTypes() {
    issueTypesLoad ||= read('/api/after-sales/issue-types').then(data => {
      if (!Array.isArray(data?.options)) throw new Error('问题类型读取失败');
      return data.options;
    }).catch(error => {
      issueTypesLoad = null;
      throw error;
    });
    return issueTypesLoad;
  }

  function options(select, placeholder, entries, selected = select.value) {
    select.replaceChildren(new Option(placeholder,''),...entries.map(([id,title])=>new Option(title,id)));
    select.value = entries.some(([id]) => String(id) === String(selected)) ? selected : '';
  }

  function setCatalogOptions(select,search) {
    const term = search.value.trim().toLowerCase();
    const entries = catalog.filter(item => item.sku === select.value ||
      [item.sku,item.name_zh,item.name_en].some(field=>field?.toLowerCase().includes(term)));
    options(select,'请选择产品',entries.map(item=>[
      item.sku,[item.sku,item.name_zh,item.name_en,item.active === 0 ? '已停用' : ''].filter(Boolean).join(' · '),
    ]));
  }

  function loadCatalog() {
    if (catalogLoad) return;
    catalogLoad = read('/api/after-sales/products').then(data=>{
      if (!Array.isArray(data)) throw new Error('catalog');
      catalog = data;
      itemRows().forEach(row=>setCatalogOptions(row.querySelector('[data-item-product]'),row.querySelector('[data-item-search]')));
      syncShipmentSku(context);
      syncOutboundShop();
    }).catch(()=>{
      catalogLoad = null;
      if (checkout.open) byId('reviewOutboundStatus').textContent = '产品信息表暂时无法读取。';
    });
  }

  outboundItems.addEventListener('focusin',loadCatalog);
  outboundItems.addEventListener('input',event=>{
    const row=event.target.closest('[data-outbound-item]');
    if(event.target.matches('[data-item-search]'))setCatalogOptions(row.querySelector('[data-item-product]'),event.target);
    if(context)context.shipmentProductEdited=true;
  });
  outboundItems.addEventListener('change',()=>{
    if(context)context.shipmentProductEdited=true;
    syncOutboundShop();
  });
  addOutboundItem.addEventListener('click',()=>{
    if(itemRows().length>=50)return;
    const row=itemRows()[0].cloneNode(true);
    row.querySelectorAll('[id]').forEach(node=>node.removeAttribute('id'));
    row.querySelectorAll('input,select').forEach(node=>{node.value='';node.disabled=false;});
    setCatalogOptions(row.querySelector('[data-item-product]'),row.querySelector('[data-item-search]'));
    outboundItems.append(row);
    if(context)context.shipmentProductEdited=true;
    updateActions();syncOutboundShop();
  });
  outboundItems.addEventListener('click',event=>{
    if(!event.target.closest('[data-remove-item]')||itemRows().length<=1)return;
    const row=event.target.closest('[data-outbound-item]');
    // Keep the first row and its stable IDs for the suggested SKU.
    if(row===itemRows()[0])return;
    row.remove();
    if(context)context.shipmentProductEdited=true;
    updateActions();syncOutboundShop();
  });
  outboundForm.elements.original_item.addEventListener('change',()=>{
    if (!context) return;
    context.originalProductEdited = true;
    context.returnDirty = true;
    set(returnForm,'policy_evidence_id','');
    syncOriginalProduct(context);
    showPolicy(context);
    updateActions();
  });

  function prefillOutbound(ctx) {
    if (!ctx) return;
    if (!value(outboundForm,'buyer_email')) set(outboundForm,'buyer_email',ctx.conv.email || '');
    if (!value(outboundForm,'packing_date')) {
      set(outboundForm,'packing_date',new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',dateStyle:'short'}).format());
    }
  }

  checkout.addEventListener('toggle',()=>{
    if (!checkout.open || !active || !context) return;
    prefillOutbound(context);
    loadCatalog();
    if (shopLoad) return;
    shopLoad = read('/api/after-sales/shops').then(data=>{
      if (!Array.isArray(data)) throw new Error('shops');
      outboundShops = data;
      byId('reviewOutboundStatus').textContent = '';
      syncOutboundShop();
    }).catch(()=>{
      shopLoad = null;
      byId('reviewOutboundStatus').textContent = '领星店铺暂时无法读取，可关闭后重试。';
    });
  });
  let outboundShops = [];
  function syncOutboundShop() {
    const canonicalName=value=>value?.trim()==='URTOM'?'URTOM-US':value?.trim()||'';
    const selected=itemRows().map(row=>row.querySelector('[data-item-product]').value).filter(Boolean);
    const products=selected.map(sku=>catalog.find(entry=>entry.sku===sku&&entry.active!==0));
    const item = products[0];
    const name = canonicalName(item?.shop_name);
    const matches = name ? outboundShops.filter(shop => shop.name.trim() === name) : [];
    const shop = matches.length === 1 ? matches[0] : null;
    const select = outboundForm.elements.shop;
    options(select,'请选择补发产品',shop ? [[String(shop.sid),[shop.name,shop.country].join(' · ')]] : []);
    select.value = shop ? String(shop.sid) : '';
    const mixed=products.some(product=>canonicalName(product?.shop_name)!==name);
    select.setCustomValidity(mixed ? '一张补发单的商品必须属于同一店铺，请分开提交。' :
      products.some(product=>!product)||selected.length&&!shop ? '补发产品的店铺未能唯一匹配领星店铺。' : '');
  }
  function syncPackingNumber() {
    const same = outboundForm.elements.same_order.checked;
    outboundForm.elements.packing_number.disabled = same;
    if (same) set(outboundForm,'packing_number',value(outboundForm,'order_number'));
  }
  outboundForm.elements.same_order.addEventListener('change',syncPackingNumber);
  outboundForm.elements.order_number.addEventListener('input',syncPackingNumber);
  outboundForm.addEventListener('invalid',event=>{
    // Native validation runs before submit; hidden required fields cannot show a browser tooltip.
    const field=event.target;
    const name=field.name;
    const label=Array.from(field.closest('label')?.childNodes || []).filter(node=>node.nodeType===3)
      .map(node=>node.textContent).join('').trim();
    const detail=name==='shop' ? (field.validity.customError ? field.validationMessage : '请选择补发商品，并核对商品对应的领星店铺。')
      : name==='packing_date' ? '订单日期未能自动填入，请关闭订单信息后重新展开。'
      : field.validity.customError ? field.validationMessage
      : '请核对'+(label || '必填信息')+'。';
    byId('reviewOutboundStatus').textContent='尚未提交补发：'+detail;
    if(field.closest('[hidden]'))event.preventDefault();
  },true);
  outboundForm.addEventListener('submit',async event=>{
    event.preventDefault();
    const ctx = context;
    if (!current(ctx) || ctx.outboundBusy || !outboundForm.reportValidity()) return;
    const original = product(ctx,value(outboundForm,'original_item'));
    const notice = byId('reviewOutboundStatus');
    const items = itemRows().map(row=>({replacement_sku:row.querySelector('[data-item-product]').value,
      quantity:row.querySelector('[data-item-quantity]').valueAsNumber}));
    if(items.some(item=>!item.replacement_sku||!Number.isSafeInteger(item.quantity)||item.quantity<1)||
      new Set(items.map(item=>item.replacement_sku)).size!==items.length){
      notice.textContent='请逐项填写商品和正整数数量，同一商品请合并成一行。';
      return;
    }
    items.sort((a,b)=>a.replacement_sku.localeCompare(b.replacement_sku,'en'));
    if (!original?.seller_sku || original.order_id !== orderSelect.value) {
      notice.textContent = '请选择关联原订单中有 MSKU 的商品。';
      return;
    }
    if (kindSelect.value === 'return') return;
    if (!window.confirm('确认向领星创建真实补发单并立即配送？将使用标准配送，可能产生运费。')) return;
    const fields = Object.fromEntries(new FormData(outboundForm));
    const {receiver,country_code,region,city,postcode,phone} = fields;
    const {address1,address2} = readStreet(ctx,fields.address1);
    const notes = Object.fromEntries(Object.entries(readCaseNotes(outboundForm)).filter(([,note])=>note));
    const orderPayload = {
      order_id:orderSelect.value, original_msku:original.seller_sku, items,
      submission_source:'review_form',
      shop_id:fields.shop, order_number:fields.order_number, packing_number:fields.packing_number || '',
      same_order:fields.same_order === 'on', packing_date:fields.packing_date, packing_note:fields.packing_note,
      buyer_email:fields.buyer_email, unbranded:fields.unbranded === 'on', block_amazon:fields.block_amazon === 'on',
      delivery_operation:fields.delivery_operation,delivery_service:fields.delivery_service,
      address:{receiver,country_code,region,city,address1,address2,postcode,phone_number:phone},
      address_candidate_id:ctx.selectedAddress||null,
    };
    const payload = {...orderPayload,...notes,...(fields.issue_type ? {issue_type:fields.issue_type} : {})};
    ctx.outboundBusy = true;
    let submittedKey;
    updateActions();
    notice.textContent = '正在提交领星补发单…';
    try {
      // Preserve pre-upgrade single-product keys so reopening an old form cannot create a second order.
      const keyPayload=items.length===1 ? Object.fromEntries(Object.entries(orderPayload).flatMap(([name,val])=>
        name==='items' ? [['replacement_sku',items[0].replacement_sku]] :
        name==='delivery_operation' ? [['quantity',items[0].quantity],[name,val]] : [[name,val]])) : orderPayload;
      const retry=ctx.outboundRetry?.orderId===orderSelect.value?ctx.outboundRetry:null;
      const key = retry?.key||await hashKey('review-',JSON.stringify([ctx.messageId,keyPayload]));
      submittedKey=key;
      const result = await postOperation(endpoint(ctx,'reshipments'),{...payload,request_key:key,...(retry&&{retry_token:retry.token})});
      if (result.simulated === true) throw new Error('reshipment_mode_mismatch');
      showResult(ctx,'reship',result,{collapse:true,key,orderId:payload.order_id});
      if (!current(ctx)) return;
      void loadReshipments(ctx,true);
      ctx.outboundRecord = {key,orderId:result.reshipment_order_id || result.order_id};
      if(result.status==='created')ctx.outboundRetry=null;
      notice.textContent = result.status === 'created'
        ? '领星已受理立即配送订单 · ' + (result.reshipment_order_id || result.order_id)
        : result.status==='rejected' ? '补发订单创建失败 · '+(result.reshipment_order_id || result.order_id) : '领星创建结果待核对 · ' + (result.reshipment_order_id || result.order_id);
    } catch (error) {
      showResult(ctx,'reship',{...error.result,error:error.message,simulated:false},
        {collapse:true,key:submittedKey,orderId:payload.order_id});
      if (current(ctx)) notice.textContent = ({
        address_selection_required:'存在多个地址或地址选择已失效，请先核对并选用地址。',
        preview_shop_order_mismatch:'所选店铺与原订单店铺不一致。',
        replacement_msku_unresolved:'所选产品缺少可用的 MSKU，请在产品信息表核对。',
        reshipment_mixed_shops:'一张补发单的商品必须属于同一店铺，请分开提交。',
        duplicate_reshipment_msku:'多行商品对应相同 MSKU，请合并后提交。',
        reshipment_order_number_in_use:'这个订单号已被使用，请核对已有补发记录。',
        preview_shop_product_mismatch:'补发产品关联的店铺已变更，请刷新后重试。',
        lingxing_shop_not_resolved:'补发产品的店铺未能唯一匹配领星店铺。',
        reshipment_no_inventory:'领星已拒绝补发：所选店铺的补发商品无可用库存。请核对补发商品及店铺。',
        reshipment_rejected:'领星已拒绝补发，请核对订单资料和店铺。',
      })[error.message] || '补发提交未确认，请保留当前表单后核对。';
    } finally {
      ctx.outboundBusy = false;
      if (current(ctx)) updateActions();
    }
  });

  outboundVerify.addEventListener('click',async ()=>{
    const ctx = context;
    const record = ctx?.outboundRecord;
    if (!current(ctx) || !record || outboundVerify.disabled) return;
    ctx.outboundChecking = true;
    updateActions();
    const notice = byId('reviewOutboundStatus');
    try {
      const result = await read(recordUrl(ctx,'reshipments',record.key)+'/verify');
      if (current(ctx) && ctx.outboundRecord === record) {
        notice.textContent = result?.verified
          ? '已在领星查到 · ' + record.orderId : '领星暂未查到 · ' + record.orderId;
      }
    } catch {
      if (current(ctx) && ctx.outboundRecord === record) notice.textContent = '暂时无法在领星查询 · ' + record.orderId;
    } finally {
      ctx.outboundChecking = false;
      if (current(ctx)) updateActions();
    }
  });

  function matchedPolicy(ctx,item) {
    const card = ctx?.card;
    const bound = card?.order_product;
    if (!item || !bound || card.stale || card.requires_regeneration ||
        bound.order_id !== item.order_id || !item.sku || bound.sku !== item.sku) return [];
    const boundId = bound.id ?? bound.item_id;
    if (boundId != null && String(boundId) !== String(item.id)) return [];
    return (card.evidence || []).filter(evidence => evidence.current_version_valid === true &&
      ['product_issue_reference','return_pdf_policy_rule','reviewed_business_rule'].includes(evidence.source_type));
  }

  function showPolicy(ctx) {
    const item = product(ctx,value(returnForm,'order_item_id'));
    const relevant = matchedPolicy(ctx,item);
    const stored = ctx?.approval?.product?.id === item?.id ? ctx?.approval?.policy : null;
    const policyOptions = relevant.map(evidence=>[evidence.evidence_id,evidence.document_title || evidence.evidence_id]);
    if (stored && !policyOptions.some(([id])=>id === stored.id)) {
      policyOptions.push([stored.id,stored.title || '审批单已保存的政策']);
    }
    const selected = value(returnForm,'policy_evidence_id');
    const next = policyOptions.some(([id])=>id === selected) ? selected : stored?.id || (relevant.length === 1 ? relevant[0].evidence_id : '');
    options(returnForm.elements.policy_evidence_id,'可选政策依据',policyOptions,next);
    const id = value(returnForm,'policy_evidence_id');
    const evidence = relevant.find(entry=>entry.evidence_id === id);
    const quote = evidence?.supported_quote || evidence?.text || (stored?.id === id ? stored?.quote : '');
    byId('reviewReturnPolicy').textContent = quote || (item ? 'Agent 尚未提供适用于此订单商品的已核实政策。' : '选好原订单和商品后，可补充 Agent 政策依据。');
    byId('reviewReturnPolicy').hidden = true;

    const choice = ctx?.card?.diagnostic_followup?.customer_choice;
    if (!ctx?.approval && relevant.length && !value(returnForm,'kind')) {
      if (choice === 'return') set(returnForm,'kind','return');
      else if (choice === 'replacement' || ctx.card.pending_replacement_plan) set(returnForm,'kind','exchange');
    }
  }

  function orderItemLabel(item) {
    const money=item.item_paid_amount!=null&&item.item_paid_amount!==''
      ? item.item_paid_amount+' '+(item.currency || '') : '金额待核实';
    return [item.product_name || '商品待确认',item.sku || (item.seller_sku?'MSKU '+item.seller_sku:''),
      '数量 '+(item.quantity ?? '待核实'),money,'商品行 '+(item.platform_item_id || item.id)].filter(Boolean).join(' · ');
  }

  function refreshLists(ctx) {
    const items = (ctx.conv._orderItems || []).filter(item=>item.active !== 0 && item.id != null);
    const savedOrder = ctx.approval?.product?.order_id;
    const knownOrders = Array.isArray(ctx.conv.order_ids) ? ctx.conv.order_ids : String(ctx.conv.order_ids || '').split(/[,，\s]+/);
    const orders = [...new Set([...knownOrders,...items.map(item=>item.order_id),savedOrder].filter(Boolean))];
    const selected = orders.includes(orderSelect.value) ? orderSelect.value : savedOrder || (orders.length === 1 ? orders[0] : '');
    options(orderSelect,'请选择原订单',orders.map(id=>[id,id]),selected);
    const orderItems = items.filter(item=>item.order_id === orderSelect.value);
    const originalSelection = value(outboundForm,'original_item');
    const savedProduct = String(ctx.approval?.product?.id ?? '');
    const policyMatches = orderItems.filter(item=>matchedPolicy(ctx,item).length);
    const suggested = orderItems.find(item=>String(item.id) === savedProduct)?.id ??
      (policyMatches.length === 1 ? policyMatches[0].id : orderItems.length === 1 ? orderItems[0].id : '');
    options(outboundForm.elements.original_item,'请选择原订单商品',orderItems.map(item=>[
      String(item.id),orderItemLabel(item),
    ]),ctx.originalProductEdited ? originalSelection : String(suggested));
    options(refundForm.elements.order_item_id,'请选择',orderItems.filter(item=>item.platform_item_id && item.currency)
      .map(item=>[String(item.id),orderItemLabel(item)]));
    const inbound = (ctx.conv.emails || []).filter(email=> email.direction === '收');
    options(outboundForm.elements.source_message_id,'待提供',inbound.map(email=>[
      email.message_id,[email.email_time,email.subject || '无主题'].filter(Boolean).join(' · '),
    ]));
    syncOriginalProduct(ctx);
    showPolicy(ctx);
    void loadReshipments(ctx);
    window.ReviewSmallParcel?.setContext(ctx.conv.conversation_id, ctx.messageId, orderItems);
  }

  function syncOriginalProduct(ctx) {
    if (!ctx) return;
    const id = value(outboundForm,'original_item');
    void syncIssueType(ctx,id);
    set(returnForm,'order_item_id',id);
    syncShipmentSku(ctx);
    const refund = refundForm.elements.order_item_id;
    const refundDefault = Array.from(refund.options).some(option=>option.value === id) ? id : '';
    if (!ctx.refundProductEdited && refund.value !== refundDefault) {
      refund.value = refundDefault;
      resetRefundFields();
    }
  }

  async function syncIssueType(ctx,itemId,select=issueTypeSelect) {
    if(!ctx)return;
    const key=String(itemId||'');
    const request=Symbol();
    ctx.issueTypeReads ||= new Map();
    ctx.issueTypeReads.set(select.id,request);
    const form=select===refundIssueTypeSelect?refundForm:outboundForm;
    const field=select===refundIssueTypeSelect?'order_item_id':'original_item';
    ctx.issueTypesByItem ||= new Map();
    select.disabled=true;
    select.value='';
    try {
      const issueTypes=await readIssueTypes();
      let selected=ctx.issueTypesByItem.get(key);
      if(selected===undefined && key) {
        const data=await read('/api/after-sales/issue-types?'+new URLSearchParams({
          conversation_id:ctx.conv.conversation_id,order_item_id:key,
        }));
        selected=data?.value || '';
      }
      if(!current(ctx)||ctx.issueTypeReads.get(select.id)!==request||value(form,field)!==key)return;
      if(ctx.issueTypesByItem.has(key))selected=ctx.issueTypesByItem.get(key);
      ctx.issueTypesByItem.set(key,selected||'');
      options(select,'请选择问题类型',issueTypes.map(type=>[type,type]),selected||'');
    } catch {
      if(current(ctx)&&ctx.issueTypeReads.get(select.id)===request) {
        options(select,'问题类型读取失败，请重新选择原订单商品',[]);
      }
    } finally {
      if(current(ctx)&&ctx.issueTypeReads.get(select.id)===request)select.disabled=false;
    }
  }
  issueTypeSelect.addEventListener('change',()=>{
    if(!context)return;
    context.issueTypesByItem ||= new Map();
    context.issueTypesByItem.set(value(outboundForm,'original_item'),issueTypeSelect.value);
    context.issueTypeReads?.delete(issueTypeSelect.id);
  });
  refundIssueTypeSelect.addEventListener('change',()=>{
    if(!context)return;
    syncRefundCaseNotes(context).add('issue_type');
    context.issueTypesByItem ||= new Map();
    context.issueTypesByItem.set(value(refundForm,'order_item_id'),refundIssueTypeSelect.value);
    context.issueTypeReads?.delete(refundIssueTypeSelect.id);
  });

  function syncShipmentSku(ctx) {
    const status = byId('reviewShipmentSkuSuggestion');
    const card = ctx?.card;
    const suggestion = card?.diagnostic_followup?.shipment_sku_suggestion;
    const original = product(ctx,value(outboundForm,'original_item'));
    const plan = !card?.stale && !card?.requires_regeneration && original &&
      suggestion?.order_id === original.order_id && String(suggestion.order_item_id) === String(original.id) &&
      suggestion.original_sku === original.sku ? suggestion : null;
    const sku = plan?.status === 'matched' && catalog.some(item=>item.sku === plan.sku && item.active !== 0) ? plan.sku : '';
    status.hidden = !plan;
    status.textContent = plan ? '需要补发 ' + plan.requested_units + ' 支 · ' +
      (sku ? sku + '，' + plan.package_quantity + ' 套' : '待确认发货 SKU') : '';
    if (!ctx || ctx.shipmentProductEdited || (!sku && !ctx.suggestedShipmentSku)) return;
    if (sku) outboundSearch.value = '';
    setCatalogOptions(outboundProduct,outboundSearch);
    outboundProduct.value = sku;
    if(sku && Number.isSafeInteger(plan.package_quantity) && plan.package_quantity>0)
      itemRows()[0].querySelector('[data-item-quantity]').value=plan.package_quantity;
    ctx.suggestedShipmentSku = sku;
    syncOutboundShop();
  }

  function updateActions() {
    const kind = kindSelect.value;
    syncShippingPhone();
    returnForm.hidden = kind === 'reship';
    realOutboundSubmit.hidden = kind === 'return';
    byId('reviewReturnQuantityRow').hidden = kind === 'reship';
    itemRows().forEach(row=>row.querySelectorAll('[data-item-product],[data-item-quantity]').forEach(node=>node.required=kind!=='return'));
    realOutboundSubmit.textContent = kind === 'exchange' ? '创建换货补发单' : '提交补发';
    const ctx = context;
    togglePanel.disabled=Boolean(ctx?.busy||ctx?.outboundBusy);
    titleToggle.disabled=togglePanel.disabled;
    refreshResult.disabled=Boolean(!current(ctx)||ctx?.busy||ctx?.outboundBusy||ctx?.resultRefreshing);
    retryResult.disabled=Boolean(!current(ctx)||ctx?.busy||ctx?.outboundBusy||ctx?.recoveryBusy);
    const locked = !ctx || ctx.busy || ctx.loading || ctx.associatingOrder;
    const mailLocked = locked || !ctx?.messageId;
    const only = value(refundForm,'mode') === 'only';
    const refundLocked = locked || (!only && !ctx?.messageId);
    for (const option of kindSelect.options) option.disabled = option.value !== 'reship' && !ctx?.messageId;
    for (const option of refundForm.elements.mode.options) option.disabled = option.value === 'return' && !ctx?.messageId;
    orderSelect.disabled = Boolean(locked || ctx?.outboundBusy);
    orderForm.inert = orderSelect.disabled;
    quantityInput.disabled = orderSelect.disabled;
    realOutboundSubmit.disabled = Boolean(locked || ctx?.outboundBusy || ctx?.outboundChecking);
    outboundItems.inert=realOutboundSubmit.disabled;
    addOutboundItem.disabled=realOutboundSubmit.disabled||itemRows().length>=50;
    itemRows().forEach((row,index)=>row.querySelector('[data-remove-item]').disabled=index===0||realOutboundSubmit.disabled);
    outboundVerify.hidden = !ctx?.outboundRecord;
    outboundVerify.disabled = realOutboundSubmit.disabled;
    returnForm.inert = Boolean(mailLocked);
    refundForm.inert = Boolean(refundLocked);
    returnForm.querySelector('button[type=submit]').disabled = mailLocked;
    const linkedExecutionStarted = !only && ctx?.approval?.execution_started === true;
    const directNotesLocked = only && Boolean(ctx?.refund && !['pending_confirmation','ready'].includes(ctx.refund.status));
    for(const field of caseNoteFields) refundForm.elements[field].readOnly = directNotesLocked || linkedExecutionStarted;
    useRefundDraft.hidden = true;
    useRefundDraft.disabled = Boolean(locked || ctx?.refundRead || ctx?.refundDraftRead);
    refundSave.disabled = refundLocked || Boolean(ctx?.refundRead) || (only && Boolean(ctx?.refund)) || linkedExecutionStarted;
    newRefund.hidden=!only||!ctx?.refund;
    newRefund.disabled=Boolean(refundLocked||ctx?.refundRead||ctx?.resultRefreshing);
    refundHistory.disabled=Boolean(refundLocked||ctx?.refundRead||ctx?.resultRefreshing);
    byId('reviewRefundHistoryRow').hidden=!only||!ctx?.refundHistory?.length;
    refundForm.elements.amount.readOnly=Boolean(only&&ctx?.refund&&ctx.refund.status!=='pending_confirmation');
    submitRefund.hidden = !only;
    submitRefund.title=ctx?.refund?.execution_available===true?'':'真实退款尚未启用';
    const selectedItem=product(ctx,value(refundForm,'order_item_id'));
    submitRefund.disabled=Boolean(refundLocked||ctx?.refundRead||ctx?.refundDraftRead||ctx?.refund?.status!=='ready'||ctx?.refund?.execution_available!==true||!selectedItem?.platform_item_id);
    approveReturn.disabled = mailLocked || ctx?.returnDirty || ctx?.approval?.status !== 'pending_approval';
    confirmRefund.disabled = refundLocked || Boolean(ctx?.refundRead) || !only || ctx?.refund?.status !== 'pending_confirmation';
  }

  function syncShippingPhone() {
    const returnTab = tabs[0][0].getAttribute('aria-selected') === 'true';
    const refundTab = tabs[1][0].getAttribute('aria-selected') === 'true';
    const smallParcelTab = tabs[2][0].getAttribute('aria-selected') === 'true';
    const returning = returnTab && kindSelect.value === 'return' || refundTab && value(refundForm,'mode') === 'return';
    outboundForm.elements.phone.required = returning || smallParcelTab;
    byId('reviewShippingPhoneLabel').textContent = returning ? '电话号码（退货必填）'
      : smallParcelTab ? '电话号码' : '电话号码（选填）';
  }

  function fillCustomerAddress(ctx,address) {
    const sender = ctx.conv.emails?.find(email=>email.direction === '收' && email.message_id === address.source_message_id);
    const receiver = address.receiver || (address.contact_conflicts?.includes('name') ? '' : (sender?.customer_name ||
      (sender?.from_email && sender.from_email.toLowerCase() === ctx.conv.email?.toLowerCase() ? ctx.conv.customer_name : '')));
    for (const field of addressFields) {
      if (field !== 'address1') set(outboundForm,field,field === 'receiver' ? receiver : address[field]);
    }
    fillStreet(ctx,address);
  }

  function fillStreet(ctx,{address1,address2}) {
    const text = [address1,address2].filter(Boolean).join('\n');
    set(outboundForm,'address1',text);
    ctx.filledStreet = {text:value(outboundForm,'address1'),address1:address1 || '',address2:address2 || ''};
  }

  function readStreet(ctx,text) {
    const street = ctx.filledStreet;
    // Keep the original split for saved addresses and carrier request keys.
    if (text.trim() === street?.text) return {address1:street.address1,address2:street.address2};
    const [address1,...rest] = text.split('\n');
    return {address1,address2:rest.join('\n').trim()};
  }

  function readCustomerAddress(ctx) {
    const address = Object.fromEntries(addressFields.map(field=>[field,value(outboundForm,field)]));
    return {...address,...readStreet(ctx,address.address1)};
  }

  function syncSmallParcelAddress(ctx) {
    const data = ctx.addressData;
    const selected = !ctx.addressLoading && !ctx.addressSelecting && !ctx.addressError &&
      data?.order_id === orderSelect.value && ctx.selectedAddress === String(data.selected_id);
    window.ReviewSmallParcel?.setAddress(selected ? ctx.selectedAddress : null, selected ? data.candidates_version : null);
  }

  function addressSnapshot() {
    return JSON.stringify(addressFields.map(field=>value(outboundForm,field)));
  }

  function hasCompleteAddressDetails(address) {
    const required=['updated_at','receiver','address1','region','postcode','country_code'];
    if(String(address.country_code || '').trim().toUpperCase()!=='JP')required.push('city');
    return required.every(key=>String(address[key] || '').trim() &&
      !/\*|暂停显示|脱敏|redacted|masked/i.test(String(address[key]))) &&
      /^[A-Z]{2}$/i.test(String(address.country_code || '').trim());
  }

  function showCustomerAddresses(ctx) {
    syncSmallParcelAddress(ctx);
    const data = ctx.addressOrder === orderSelect.value ? ctx.addressData : null;
    const candidates = data?.candidates || ctx.conv.address_candidates || [];
    // Hide incomplete alternatives only in this form. Keep the original evidence
    // and candidate version intact for conflict and submission checks.
    const addresses = candidates.some(hasCompleteAddressDetails)
      ? candidates.filter(address=>address.incomplete || address.order_confirmation_required || address.contact_conflicts?.length || hasCompleteAddressDetails(address)) : candidates;
    options(addressChoices,'请选择地址并确认选用',addresses.map((address,index)=>[
      data ? String(address.id) : 'legacy-'+index,
      [address.source_label || ({customer_mail:'客户来信',service_form:'售后表单',order:'原订单地址'})[address.source] || '来信地址',
        address.updated_at || '日期待核实',address.confirmed && address.eligible !== false ? '已确认' : '待确认',
        address.receiver,address.phone,address.address1,address.address2,address.city,address.region,address.postcode,address.country_code].filter(Boolean).join(' · '),
    ]),ctx.addressEdited ? '' : String(data?.selected_id || ''));
    const cards=byId('reviewOutboundAddressCards');
    cards.replaceChildren();
    const cardNodes=[];
    addresses.forEach((address,index)=>{
      const id=data ? String(address.id) : 'legacy-'+index;
      const card=document.createElement('label');card.className='review-address-card';
      const radio=document.createElement('input');radio.type='radio';radio.name='reviewAddressCandidate';radio.value=id;
      radio.checked=addressChoices.value===id;radio.disabled=!data || address.eligible===false&&address.selectable!==true;
      card.setAttribute('data-disabled',String(radio.disabled));card.setAttribute('data-checked',String(radio.checked));
      const detail=document.createElement('div');detail.className='review-address-card-detail';
      const line=(label,text)=>{const row=document.createElement('p');row.textContent=label+'：'+(text || '未提供');detail.append(row);};
      const heading=document.createElement('strong');heading.textContent=(address.source_label || ({customer_mail:'客户来信',service_form:'售后表单',order:'原订单地址'})[address.source] || '来信地址')+(String(data?.selected_id)===id?' · 当前选用':'');detail.append(heading);
      line('时间',address.updated_at || '日期待核实');line('收件人',address.receiver);line('电话',address.phone);
      line('详细地址',[address.address1,address.address2].filter(Boolean).join('\n'));
      line('城市',address.city);line('地区',address.region);line('邮编',address.postcode);line('国家／地区',address.country_code);
      if(address.order_confirmation_required){
        line('订单归属待确认','请核对后明确确认此地址用于当前订单 '+orderSelect.value+'。');
        if(address.possible_order_ids?.length)line('关联订单',address.possible_order_ids.join('、'));
      }
      if(address.contact_conflicts?.length){
        line('联系信息待确认','存在不同的姓名或电话，请核对客户信息后在收货信息中填写。');
        for(const [key,label] of [['phones','候选电话'],['names','候选姓名']]){
          for(const [optionIndex,option] of (address.contact_options?.[key] || []).entries())line(label+' '+(optionIndex+1),option);
        }
      }
      if(radio.disabled)line('不可选',data ? '此地址存在冲突或资料不明，请先向客户核实。' : '候选地址尚未核实，请重新查询。');
      radio.addEventListener('change',()=>{
        if(radio.disabled || !current(ctx))return;
        addressChoices.value=id;
        for(const item of cardNodes){item.radio.checked=item.radio===radio;item.card.setAttribute('data-checked',String(item.radio.checked));}
        byId('reviewFillEmailAddress').hidden=false;
        const notice=byId('reviewFillEmailAddressStatus');notice.hidden=false;notice.textContent='请核对所选地址，然后点击“确认选用地址并填入”。';
      });
      cardNodes.push({card,radio});card.append(radio,detail);cards.append(card);
    });
    const contactConflict=addresses.some(address=>address.contact_conflicts?.length);
    const autoSelected=addresses.some(address=>String(address.id)===String(data?.selected_id))&&!ctx.addressEdited&&!contactConflict;
    byId('reviewOutboundAddressPicker').hidden = !addresses.length || autoSelected&&addresses.length===1;
    const retryAddress=Boolean(ctx.addressError)&&!ctx.addressLoading;
    const addressAction=byId('reviewFillEmailAddress');
    addressAction.hidden = !retryAddress&&(autoSelected || !addresses.length || data&&!addresses.some(address=>address.eligible!==false||address.selectable===true));
    addressAction.textContent=retryAddress?'重新查询地址':addresses.some(address=>address.order_confirmation_required)?'确认用于当前订单并填入':'确认选用地址并填入';
    const notice=byId('reviewFillEmailAddressStatus');
    notice.hidden=false;
    notice.textContent=ctx.addressError || (ctx.addressLoading ? '正在查询当前订单地址…' :
      !orderSelect.value ? '请先选择原订单。' : !data ? '候选地址尚未核实，请重新查询。' :
      contactConflict ? '联系信息待确认：请核对卡片中的全部候选姓名和电话，并在收货信息中填写确认结果。' :
      data.selected_id ? '已自动提取、关联并填入客户收货地址。' :
      addresses.some(address=>address.order_confirmation_required) ? data.reason || '客户地址已识别，订单归属待确认，请确认用于当前订单。' :
      ['未提供','资料不完整','暂未获取'].includes(data.status) ? data.reason || '尚未提供完整收货资料。' :
      !addresses.length ? data.reason || '尚未提供完整收货地址。' :
      addresses.length > 1 ? '存在多个地址，请客服核对后选择并确认选用。' : '地址待确认，请核对客户最新确认信息。');
  }

  async function loadCustomerAddresses(ctx,force=false,recheck=false) {
    if (!ctx || !current(ctx)) return;
    const orderId=orderSelect.value;
    if (ctx.addressOrder !== orderId) {
      if (ctx.addressOrder !== undefined) fillCustomerAddress(ctx,{});
      ctx.addressOrder=orderId;
      ctx.addressData=null;
      ctx.addressEdited=false;
      ctx.selectedAddress=undefined;
      ctx.addressDraftFields={};
      ctx.addressError='';
      ctx.addressRequest=null;
      ctx.addressLoading=false;
      ctx.addressSelecting=false;
      ctx.addressSelectionRequest=null;
    }
    if (!orderId || (!force && (ctx.addressLoading || ctx.addressData))) { showCustomerAddresses(ctx);return; }
    const request=Symbol(),snapshot=addressSnapshot();
    ctx.addressRequest=request;ctx.addressLoading=true;ctx.addressError='';showCustomerAddresses(ctx);
    const valid=()=>current(ctx) && ctx.addressRequest===request && orderSelect.value===orderId;
    try {
      const response=await fetch(recheck?endpoint(ctx,'addresses/recheck'):endpoint(ctx,'addresses')+'?'+new URLSearchParams({order_id:orderId}),
        recheck?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({order_id:orderId})}:undefined);
      if (!response.ok) throw new Error('address_unavailable');
      const data=await response.json();
      if (!valid()) return;
      if (data.order_id!==orderId || !Array.isArray(data.candidates)) throw new Error('address_mismatch');
      ctx.addressData=data;
      const selected=data.candidates.find(address=>String(address.id)===String(data.selected_id));
      if (selected && !ctx.addressEdited && snapshot===addressSnapshot()) {
        fillCustomerAddress(ctx,selected);ctx.selectedAddress=String(selected.id);ctx.addressDraftFields={};
      } else if(!selected && !ctx.addressEdited && snapshot===addressSnapshot()) {
        if(ctx.selectedAddress){fillCustomerAddress(ctx,{});ctx.selectedAddress=undefined;}
        for(const [field,previous] of Object.entries(ctx.addressDraftFields||{})){
          if(value(outboundForm,field)===previous)set(outboundForm,field,'');
        }
        ctx.addressDraftFields={};
        const partials=data.status==='资料不完整'&&!data.blocked
          ? data.candidates.filter(address=>address.incomplete) : [];
        if(partials.length===1){
          const partial=partials[0];
          for(const field of addressFields){
            if(field==='source_message_id')continue;
            if(field==='receiver'&&partial.contact_conflicts?.includes('name')||field==='phone'&&partial.contact_conflicts?.includes('phone'))continue;
            if(field==='address1'&&partial.address1&&!value(outboundForm,field)){
              fillStreet(ctx,partial);ctx.addressDraftFields[field]=value(outboundForm,field);
            }else if(field!=='address1'&&partial[field]&&!value(outboundForm,field)){
              set(outboundForm,field,partial[field]);ctx.addressDraftFields[field]=partial[field];
            }
          }
        }
        const contact=ctx.conv.mail_facts?.contact_by_order?.[orderId];
        for(const [field,conflict] of [['receiver','name'],['phone','phone']]){
          if(contact?.[field] && !contact.conflicts?.includes(conflict) && !String(value(outboundForm,field)).trim())set(outboundForm,field,contact[field]);
        }
      }
    } catch {
      if (valid()) ctx.addressError='地址查询未确认；以下旧候选仅供核对，不能直接选用。点击重新查询。';
    } finally {
      if (valid()) {ctx.addressLoading=false;showCustomerAddresses(ctx);}
    }
  }

  async function selectCustomerAddress(ctx) {
    if (!ctx || !current(ctx) || ctx.addressSelecting) return;
    if(ctx.addressError){await loadCustomerAddresses(ctx,true);return;}
    const orderId=orderSelect.value,data=ctx.addressData;
    if (!data || ctx.addressOrder!==orderId) { await loadCustomerAddresses(ctx,true);return; }
    const address=data.candidates.find(item=>String(item.id)===addressChoices.value);
    const notice=byId('reviewFillEmailAddressStatus');notice.hidden=false;
    if (!address) {notice.textContent='请先选择一项地址，再确认选用。';return;}
    if (address.eligible===false&&address.selectable!==true) {notice.textContent='此地址有冲突或资料不明，请先向客户核实。';return;}
    if(address.order_confirmation_required&&!window.confirm('请确认：此客户收货地址用于当前售后订单 '+orderId+'。确认后将保存本订单的地址选择。'))return;
    if (ctx.addressEdited && !window.confirm('用所选地址替换当前收货信息？')) return;
    const snapshot=addressSnapshot(),request=Symbol();
    ctx.addressSelectionRequest=request;ctx.addressSelecting=true;
    syncSmallParcelAddress(ctx);
    notice.textContent='正在保存地址选择…';
    const valid=()=>current(ctx) && ctx.addressSelectionRequest===request && orderSelect.value===orderId;
    try {
      const response=await fetch(endpoint(ctx,'addresses/select'),{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({order_id:orderId,candidate_id:address.id,candidates_version:data.candidates_version,
          ...(address.order_confirmation_required?{confirm_order_assignment:true}:{})})});
      if (!valid()) return;
      if (response.status===409) {
        await loadCustomerAddresses(ctx,true);
        if (valid()) {notice.hidden=false;notice.textContent='候选地址已变化，已重新查询，请再次核对选择。';}
        return;
      }
      if (!response.ok) throw new Error('address_selection_failed');
      const saved=await response.json();
      if (!valid()) return;
      const selected=saved.candidates?.find(item=>String(item.id)===String(saved.selected_id));
      if (saved.order_id!==orderId || !selected || String(selected.id)!==String(address.id)) throw new Error('address_selection_unconfirmed');
      ctx.addressData=saved;
      if (snapshot!==addressSnapshot()) {notice.textContent='选择已保存；编辑中的地址已保留，请核对后重新填入。';return;}
      fillCustomerAddress(ctx,selected);
      ctx.selectedAddress=String(selected.id);ctx.addressEdited=ctx.returnDirty=true;
      showCustomerAddresses(ctx);addressChoices.value=String(selected.id);
      notice.textContent='地址选择已保存并填入，请核对收件人和地址。';updateActions();
    } catch {
      if (valid()) notice.textContent='地址选择保存失败，当前表单已保留，请重试。';
    } finally {
      if (ctx.addressSelectionRequest===request) ctx.addressSelecting=false;
      if (valid()) syncSmallParcelAddress(ctx);
    }
  }

  kindSelect.addEventListener('change',()=>{
    if (context) context.returnDirty = true;
    updateActions();
  });

  byId('reviewFillEmailAddress').addEventListener('click',()=>{void selectCustomerAddress(context);});
  byId('reviewRecheckEmailAddress').addEventListener('click',async()=>{
    const ctx=context,button=byId('reviewRecheckEmailAddress');
    if(!ctx||!orderSelect.value||ctx.addressSelecting)return;
    button.disabled=true;button.textContent='正在重新识别…';
    try{await loadCustomerAddresses(ctx,true,true);}finally{button.disabled=false;button.textContent='重新识别邮件地址';}
  });
  byId('reviewConfirmManualAddress').addEventListener('click',async()=>{
    const ctx=context,orderId=orderSelect.value,button=byId('reviewConfirmManualAddress');
    const notice=byId('reviewFillEmailAddressStatus');notice.hidden=false;
    if(!ctx||!orderId){notice.textContent='请先选择原订单。';return;}
    if(ctx.addressSelecting||ctx.addressLoading)return;
    const address=readCustomerAddress(ctx);
    delete address.source_message_id;
    if(['receiver','address1','city','region','postcode','country_code'].some(k=>!address[k])){notice.textContent='请填写收件人、详细地址、城市、地区、邮编和国家，再手动确认。';return;}
    const snapshot=addressSnapshot(),request=Symbol();
    button.disabled=true;ctx.addressSelecting=true;ctx.addressSelectionRequest=request;
    const valid=()=>current(ctx)&&ctx.addressSelectionRequest===request&&orderSelect.value===orderId;
    syncSmallParcelAddress(ctx);
    notice.textContent='正在保存手动确认地址…';
    try{
      if(!ctx.addressData)await loadCustomerAddresses(ctx,true);
      if(!valid())return;
      if(!ctx.addressData||ctx.addressError)throw Error('候选地址尚未读取，请先重新识别。');
      const response=await fetch(endpoint(ctx,'addresses/manual'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({order_id:orderId,address,candidates_version:ctx.addressData.candidates_version})});
      const saved=await response.json();
      if(!valid())return;
      if(!response.ok)throw Error(saved.error==='address_candidates_changed'?'地址信息已变化，请重新识别后再确认。':'地址确认失败，请核对字段后重试。');
      ctx.addressData=saved;
      if(snapshot!==addressSnapshot()){ctx.selectedAddress=undefined;notice.textContent='地址已保存，但表单已修改，请再次手动确认。';return;}
      const selected=saved.candidates.find(a=>a.id===saved.selected_id);
      fillCustomerAddress(ctx,selected);ctx.selectedAddress=String(saved.selected_id);ctx.addressEdited=false;ctx.returnDirty=true;
      showCustomerAddresses(ctx);notice.textContent='手动地址已确认，可用于当前订单的售后处理。';updateActions();
    }catch(error){if(valid())notice.textContent=error.message;}
    finally{
      if(ctx.addressSelectionRequest===request)ctx.addressSelecting=false;
      if(valid())syncSmallParcelAddress(ctx);
      button.disabled=false;
    }
  });
  addressChoices.addEventListener('change',()=>{
    byId('reviewFillEmailAddress').hidden=false;
    const notice=byId('reviewFillEmailAddressStatus');notice.hidden=false;
    notice.textContent='请核对所选地址，然后点击“确认选用地址并填入”。';
  });

  function populateApproval(ctx,approval,{savedRefundNotes=false}={}) {
    ctx.approval = approval;
    ctx.returnDirty = false;
    refreshLists(ctx);
    if (approval) {
      set(returnForm,'kind',approval.kind);
      quantityInput.value = approval.quantity ?? '';
      set(returnForm,'policy_evidence_id',approval.policy?.id);
      if (!ctx.addressEdited && !ctx.addressData && !ctx.addressLoading && !approval.address && approval.address_candidate) {
        set(outboundForm,'source_message_id',approval.address_candidate.source_message_id);
      }
      if (approval.refund && !ctx.refund && !ctx.refundProductEdited && !ctx.refundModeEdited &&
          !ctx.refundNoteScope?.edited.size && approval.product?.id &&
          Array.from(refundForm.elements.order_item_id.options).some(option=>option.value === String(approval.product.id))) {
        set(refundForm,'mode','return');
        syncOriginalProduct(ctx);
        set(refundForm,'amount',approval.refund.amount);
        set(refundForm,'reason',approval.refund.basis);
      }
      if (savedRefundNotes) syncRefundCaseNotes(ctx).clear();
      if (linkedRefundApproval(ctx)) updateRefundProduct();
    }
    syncOriginalProduct(ctx);
    returnForm.elements.kind.disabled = Boolean(approval);
    byId('reviewReturnCustomerConfirmed').hidden = Boolean(approval);
    const quote = approval?.address_candidate?.quote;
    byId('reviewOutboundAddressCandidate').textContent = quote || '';
    byId('reviewOutboundAddressCandidate').hidden = !quote;
    void loadCustomerAddresses(ctx);
    byId('reviewApprovalDraft').hidden = !approval?.draft;
    byId('reviewApprovalDraftTitle').textContent = approval?.draft?.kind === 'request_address' ? '索址草稿' : '审批单回复草稿';
    byId('reviewApprovalDraftBody').textContent = [approval?.draft?.subject,approval?.draft?.body].filter(Boolean).join('\n\n');
    showPolicy(ctx);
    if (checkout.open) prefillOutbound(ctx);
    if(approval&&!ctx.lastResult)showResult(ctx,'approval',approval,{key:ctx.returnKey});
    updateActions();
  }

  async function loadApproval(ctx) {
    if (!ctx.messageId || ctx.loading || ctx.loaded || !current(ctx)) return;
    ctx.loading = true;
    updateActions();
    try {
      ctx.returnKey = await hashKey('agent-',ctx.messageId);
      const approval = await read(recordUrl(ctx,'return-approvals',ctx.returnKey));
      if (!current(ctx)) return;
      ctx.loaded = true;
      populateApproval(ctx,approval);
      if (approval) status.textContent = labels[approval.status] || approval.status;
      if(approval?.status==='approved'){
        const work=await read(recordUrl(ctx,'returns',ctx.returnKey));
        if(!current(ctx))return;
        if(work?.request_key===ctx.returnKey&&work.order_id===approval.product?.order_id&&
          (!ctx.lastResult||['approval','return'].includes(ctx.lastResult.kind))) {
          showResult(ctx,'return',work,{key:ctx.returnKey,orderId:work.order_id});
        }
      }
    } catch (error) {
      if (current(ctx)) status.textContent = errors[error.message] || error.message;
    } finally {
      ctx.loading = false;
      if (current(ctx)) updateActions();
    }
  }

  function resetForms() {
    logisticsPanel.hidden=true;
    logisticsPanel.replaceChildren();
    collapsePanel();
    resultPanel.hidden=true;
    returnForm.reset();
    refundForm.reset();
    outboundForm.reset();
    itemRows().slice(1).forEach(row=>row.remove());
    itemRows()[0].querySelector('[data-item-quantity]').value='';
    quantityInput.value = '';
    byId('reviewOutboundStatus').textContent = '';
    syncPackingNumber();
    checkout.open = false;
    outboundSearch.value = '';
    outboundProduct.value = '';
    byId('reviewShipmentSkuSuggestion').hidden = true;
    syncOutboundShop();
    setCatalogOptions(outboundProduct,outboundSearch);
    orderSelect.value = '';
    orderForm.reset();
    orderNotice.hidden = true;
    returnForm.elements.kind.disabled = false;
    kindSelect.value = 'reship';
    byId('reviewFillEmailAddressStatus').hidden = true;
    byId('reviewReturnCustomerConfirmed').hidden = false;
    byId('reviewOutboundAddressCandidate').hidden = true;
    byId('reviewOutboundAddressPicker').hidden = true;
    byId('reviewApprovalDraft').hidden = true;
    byId('reviewReturnPolicy').hidden = true;
    status.textContent = '';
    selectTab(0);
  }

  window.ReviewAfterSales = {
    readIssueTypes,
    async smallParcelCreated(conversationId,orderId,reference) {
      const ctx=context;
      if(!current(ctx)||ctx.conv.conversation_id!==conversationId||orderSelect.value!==orderId)return;
      collapsePanel();
      await loadReshipments(ctx,true);
      if(!current(ctx)||orderSelect.value!==orderId)return;
      const record=ctx.reshipments?.find(item=>item.provider==='4px'&&item.request_key===reference);
      if(record?.order_id)await refreshReshipmentLogistics(ctx,record);
    },
    setActive(enabled) {
      if (active === enabled) return;
      active = enabled;
      window.ReviewSmallParcel?.setActive(enabled);
      if (enabled) loadCatalog();
      if (enabled && context) {
        void loadReshipments(context,true);
        void loadCustomerAddresses(context,true);
        void loadApproval(context);
        void loadRefund(context);
      }
      if(!enabled)logisticsPanel.hidden=true;
    },
    setContext(conv,messageId,card) {
      messageId = messageId || null;
      if (!conv?.conversation_id) {
        if (context) resetForms();
        context = null;
        window.ReviewSmallParcel?.setContext(null, null);
        updateActions();
        return;
      }
      if (context?.conv.conversation_id !== conv.conversation_id || context.messageId !== messageId) {
        resetForms();
        context = {conv,messageId,card:null,approval:null,refund:null};
        context.lastResult=recentResults.get(resultKey(context));
        renderResult(context);
      }
      context.conv = conv;
      if (card !== undefined) context.card = card?.conversation_id === conv.conversation_id ? card : null;
      refreshLists(context);
      void loadCustomerAddresses(context);
      updateRefundProduct();
      updateActions();
      void loadApproval(context);
    },
  };

  function inferAddressSource(ctx,address,orderId) {
    const normalize=text=>String(text||'').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,'');
    const street=normalize(address.address1),postcode=normalize(address.postcode);
    if(!street||!postcode)return '';
    const split=value=>Array.isArray(value)?value:String(value||'').split(/[,，\s]+/).filter(Boolean);
    const known=split(ctx.conv.order_ids);
    const matches=(ctx.conv.emails||[]).filter(email=>{
      const ids=split(email.order_ids);
      const bound=ids.length?ids.length===1&&ids[0]===orderId:known.length===1&&known[0]===orderId;
      const current=String(email.body_text||'').split(/(?:^|\r?\n)[ \t]*(?:On .+ wrote:|From:|发件人[：:]|[- ]*(?:Original|Forwarded) Message\b)/i)[0]
        .split(/\r?\n/).filter(line=>!/^\s*>/.test(line)).join('\n');
      const body=normalize(current);
      return email.direction==='收'&&bound&&body.includes(street)&&body.includes(postcode);
    });
    return matches.at(-1)?.message_id||'';
  }

  function returnPayload(ctx,refund) {
    if (!ctx.approval && !returnForm.elements.customer_confirmed.checked) {
      throw new Error('请先核对当前来信，并确认客户已选择退货或换货。');
    }
    const address = readCustomerAddress(ctx);
    if(!ctx.selectedAddress)address.source_message_id=inferAddressSource(ctx,address,orderSelect.value);
    const hasAddress = addressFields.some(field=>field !== 'source_message_id' && address[field]);
    const candidate = ctx.approval?.address_candidate;
    const quantity = quantityInput.valueAsNumber;
    if (!quantityInput.validity.valid || (quantityInput.value && !Number.isSafeInteger(quantity))) {
      throw new Error('退换货／补发数量须为正整数。');
    }
    if (hasAddress) {
      if (!address.source_message_id && !ctx.selectedAddress) throw new Error('暂未自动找到可核对的客户地址，请核对来信或选择候选地址。');
      if (!address.receiver?.trim()) throw new Error('地址来源缺少可核对的收件人姓名，请先向客户核实。');
    }
    const payload = {
      kind:ctx.approval?.kind || value(returnForm,'kind'),
      order_item_id:Number(value(returnForm,'order_item_id')) || null,
      quantity:Number.isNaN(quantity) ? null : quantity,
      policy_evidence_id:'',
      address:hasAddress ? address : null,
      address_candidate_id:ctx.selectedAddress || null,
      refund,
      operator:operator,
    };
    if (!hasAddress && candidate) {
      payload.address_candidate_message_id = candidate.source_message_id;
      payload.address_candidate_quote = candidate.quote;
    }
    return payload;
  }

  async function saveReturn(ctx,refund,quantityProduct = '') {
    if (!ctx.messageId) throw new Error('请先打开客户来信，再办理退货或换货审批。');
    if (!ctx.loaded) throw new Error('审批状态未读取，请重新打开来信。');
    if (!orderSelect.value) throw new Error('请先选择关联原订单。');
    const payload = returnPayload(ctx,refund);
    if (!payload.kind) throw new Error('请先核对客户选择的售后方式。');
    if (quantityProduct) {
      const id = Number(quantityProduct);
      if (payload.order_item_id && payload.order_item_id !== id) {
        throw new Error('退款商品须与退换货审批单商品一致。');
      }
      payload.order_item_id = id;
      if (!ctx.approval) payload.kind = 'return';
      Object.assign(payload,refundCaseFields());
    }
    const selectedItem = product(ctx,String(payload.order_item_id));
    if (!selectedItem || selectedItem.order_id !== orderSelect.value) {
      throw new Error('请从当前原订单选择商品。');
    }
    return ctx.approval
      ? API.put(recordUrl(ctx,'return-approvals',ctx.returnKey),{...payload,version:ctx.approval.version})
      : API.post(endpoint(ctx,'return-approvals'),{...payload,request_key:ctx.returnKey,customer_confirmation_message_id:ctx.messageId});
  }

  async function perform(action, pendingMessage = '正在保存…', outcome) {
    const ctx=context;
    if (!current(ctx) || ctx.busy || ctx.loading) return;
    ctx.busy = true;
    const operationOrderId=outcome?.orderId || orderSelect.value;
    updateActions();
    status.textContent = pendingMessage;
    try {
      await action(ctx);
    } catch (error) {
      if (current(ctx)) status.textContent = errors[error.message] || error.message;
      if(outcome)showResult(ctx,outcome.kind,error.result || {error:errors[error.message] || error.message},
        {collapse:outcome.collapse,key:outcome.key || (outcome.kind==='approval'?ctx.returnKey:undefined),orderId:operationOrderId});
    } finally {
      ctx.busy = false;
      if (current(ctx)) updateActions();
    }
  }

  orderForm.addEventListener('submit',async event=>{
    event.preventDefault();
    const ctx = context;
    const orderId = orderInput.value.trim();
    if (!current(ctx) || orderForm.inert || !orderId) return;
    ctx.associatingOrder = true;
    orderNotice.hidden = false;
    orderNotice.textContent = '正在查询原订单…';
    updateActions();
    try {
      const result = await API.post(endpoint(ctx,'order-items/associate'),{order_id:orderId});
      if (!current(ctx)) return;
      const associatedOrderId = result.order_id || orderId;
      ctx.conv.order_ids = result.order_ids;
      ctx.conv._orderItems = [...(ctx.conv._orderItems || []).filter(item=>item.order_id!==associatedOrderId),...result.data];
      refreshLists(ctx);
      orderSelect.value = associatedOrderId;
      orderSelect.dispatchEvent(new Event('change'));
      orderForm.reset();
      orderNotice.textContent = '已关联原订单 ' + associatedOrderId;
      if (state.currentConversation === ctx.conv) {
        ctx.conv._orderItemsLoadError = false;
        updateProductInfoDisplay(ctx.conv);
        window.ManualAttachments?.setOrderItems(ctx.conv._orderItems);
      }
    } catch (error) {
      if (current(ctx)) orderNotice.textContent = ({
        invalid_order_id:'请输入有效的原订单号。',
        order_not_found:'领星未找到该原订单。',
      })[error.message] || '原订单查询失败，请稍后重试。';
    } finally {
      ctx.associatingOrder = false;
      if (current(ctx)) updateActions();
    }
  });

  orderSelect.addEventListener('change',() => {
    if (!context) return;
    context.returnDirty = true;
    set(returnForm,'order_item_id','');
    set(returnForm,'policy_evidence_id','');
    set(refundForm,'order_item_id','');
    for (const field of caseNoteFields) set(outboundForm,field,'');
    context.originalProductEdited = context.refundProductEdited = false;
    refreshLists(context);
    void loadCustomerAddresses(context);
    resetRefundFields();
    updateActions();
  });

  function loadReplyIntoComposer(draft) {
    if (!draft?.body) return;
    const subject = byId('replySubject');
    const editor = byId('replyText');
    const templateEdited = state.replyTab === 'template' && byId('replyTextTemplate').value.trim();
    if ((editor.value.trim() || subject.value.trim() || templateEdited) &&
        !window.confirm('载入会切到英文回复，并替换当前英文主题和正文。继续吗？')) return;
    switchReplyTab('ai');
    subject.value = draft.subject || '';
    editor.value = draft.body;
    state.agentSuggestionId = null;
    state.legacyAiDraftId = null;
    resetReviewTranslation();
    updateAgentSendButton();
    if (typeof scheduleReviewTranslation === 'function') scheduleReviewTranslation();
    focusReviewReply();
  }

  byId('reviewUseApprovalDraft').addEventListener('click',() => {
    if (current(context)) loadReplyIntoComposer(context.approval?.draft);
  });

  useRefundDraft.addEventListener('click',async () => {
    const ctx = context;
    const record = ctx?.refund;
    if (!current(ctx) || !record || useRefundDraft.disabled) return;
    const request = Symbol();
    const stillSelected = () => current(ctx) && ctx.refund === record && ctx.refundDraftRead === request &&
      value(refundForm,'mode') === 'only' && tabs[1][0].getAttribute('aria-selected') === 'true';
    ctx.refundDraftRead = request;
    updateActions();
    try {
      const response = await fetch(recordUrl(ctx,'refunds',record.request_key)+'/reply-draft');
      const data = await response.json();
      if (!stillSelected()) return;
      if (response.ok) {
        populateRefund(ctx,{...record,status:data.status,receipt_confirmed:data.receipt_confirmed});
        loadReplyIntoComposer(data);
      }
      else status.textContent = ({
        refund_reply_policy_required:'Agent 尚未为该订单商品核实退款政策，请先核对政策。',
        refund_reply_context_changed:'退款状态或政策已更新，请重新生成草稿。',
      })[data.error] || '暂时无法生成退款草稿，请稍后重试。';
    } catch {
      if (stillSelected()) status.textContent = '暂时无法生成退款草稿，请稍后重试。';
    } finally {
      if (ctx.refundDraftRead === request) ctx.refundDraftRead = null;
      if (current(ctx)) updateActions();
    }
  });

  shippingAddress.addEventListener('input',event => {
    if (!context || !addressFields.includes(event.target.name)) return;
    context.addressEdited = true;
    context.selectedAddress = undefined;
    syncSmallParcelAddress(context);
    addressChoices.value = '';
    context.returnDirty = true;
    updateActions();
  });
  returnForm.addEventListener('input',() => {
    if (!context) return;
    context.returnDirty = true;
    showPolicy(context);
    updateActions();
  });
  quantityInput.addEventListener('input',()=>{
    if (!context) return;
    context.returnDirty = true;
    updateActions();
  });
  returnForm.addEventListener('submit',event=>{
    event.preventDefault();
    void perform(async ctx=>{
      const record=await saveReturn(ctx,ctx.approval?.refund || null);
      if (context !== ctx) return;
      populateApproval(ctx,record);
      status.textContent=labels[record.status] || record.status;
      showResult(ctx,'approval',record,{key:ctx.returnKey});
    },'正在保存审批单…',{kind:'approval',collapse:false});
  });
  approveReturn.addEventListener('click',()=>void perform(async ctx=>{
    if (!ctx.approval || ctx.returnDirty) return;
    const record=await API.post(recordUrl(ctx,'return-approvals',ctx.returnKey)+'/approve',{version:ctx.approval.version,operator:operator});
    if (context !== ctx) return;
    populateApproval(ctx,record);
    status.textContent=labels[record.status] || record.status;
    showResult(ctx,'approval',record,{collapse:true,key:ctx.returnKey});
  },'正在批准方案…',{kind:'approval',collapse:true}));

  function linkedRefundApproval(ctx) {
    return value(refundForm,'mode')==='return' && ctx?.approval?.refund &&
      String(ctx.approval.product?.id)===value(refundForm,'order_item_id') ? ctx.approval : null;
  }

  function syncRefundCaseNotes(ctx,record) {
    const itemId=value(refundForm,'order_item_id');
    const key=JSON.stringify([orderSelect.value,itemId,value(refundForm,'mode')]);
    if(ctx.refundNoteScope?.key!==key) {
      ctx.refundNoteScope={key,edited:new Set()};
      for(const field of caseNoteFields) set(refundForm,field,'');
    }
    const edited=ctx.refundNoteScope.edited;
    if(record) {
      for(const field of caseNoteFields) {
        if(!edited.has(field)&&Object.hasOwn(record,field))set(refundForm,field,record[field]);
      }
      if(record.issue_type&&!edited.has('issue_type')) {
        ctx.issueTypesByItem ||= new Map();
        ctx.issueTypesByItem.set(itemId,record.issue_type || '');
      }
    }
    return edited;
  }

  function updateRefundProduct() {
    const item = product(context,value(refundForm,'order_item_id'));
    if(context)syncRefundCaseNotes(context,linkedRefundApproval(context));
    void syncIssueType(context,item?.id,refundIssueTypeSelect);
    byId('reviewRefundPaid').textContent = item?.item_paid_amount != null && item.item_paid_amount !== ''
      ? [item.item_paid_amount,item.currency].filter(Boolean).join(' ') : '待核实';
    set(refundForm,'currency',item?.currency);
    byId('reviewRefundLine').textContent=item?orderItemLabel(item):'请选择具体订单商品行。';
    const evidence = matchedPolicy(context,item);
    byId('reviewRefundPolicy').textContent = evidence.length
      ? evidence.map(entry=>[entry.document_title,entry.supported_quote || entry.text].filter(Boolean).join(' · ')).join('\n')
      : '政策依据可选，客服确认前请核对商品和拟退款金额。';
    const only = value(refundForm,'mode') === 'only';
    refundSave.textContent = only ? '保存退款申请' : '保存到退换货审批单';
    refundForm.elements.amount.placeholder = '请输入拟退款金额（USD）';
    confirmRefund.hidden = !only;
    const locked = only && Boolean(context?.refund);
    refundForm.elements.amount.readOnly = locked;
    refundForm.elements.reason.readOnly = locked;
    renderRefundAllocations(context);
  }

  function allocationFields(){return [...byId('reviewRefundAllocationFields').querySelectorAll('[data-refund-allocation-id]')];}
  function allocationValues(){return allocationFields().map(input=>({order_item_id:input.dataset.refundAllocationId,amount:input.value.trim()}));}
  function updateAllocationTotal(){
    const values=allocationValues(),sum=values.reduce((total,entry)=>total+Number(entry.amount),0);
    byId('reviewRefundAllocationTotal').textContent='商品行合计：'+(Number.isFinite(sum)?sum.toFixed(2):'待填写')+' USD；拟退款总额：'+value(refundForm,'amount')+' USD';
  }
  function renderRefundAllocations(ctx){
    const item=product(ctx,value(refundForm,'order_item_id'));
    const items=(ctx?.conv._orderItems||[]).filter(entry=>entry.active!==0&&entry.order_id===item?.order_id&&entry.platform_item_id&&entry.currency);
    const visible=value(refundForm,'mode')==='only'&&items.length>1;
    byId('reviewRefundAllocations').hidden=!visible;byId('reviewRefundAllocationFields').replaceChildren();
    if(!visible)return;
    const values=new Map((ctx.refundAllocationDraft||ctx.refund?.allocations||[]).map(entry=>[entry.order_item_id,entry.amount]));
    for(const entry of items){
      const label=document.createElement('label');label.textContent=orderItemLabel(entry)+' · 退款 USD ';
      const input=document.createElement('input');input.dataset.refundAllocationId=String(entry.platform_item_id);input.inputMode='decimal';input.maxLength=13;
      input.setAttribute('aria-label','商品行 '+entry.platform_item_id+' 退款金额');
      input.value=values.get(String(entry.platform_item_id))??(entry.id===item.id?value(refundForm,'amount'):'0.00');
      input.readOnly=Boolean(ctx.refund&&ctx.refund.status!=='pending_confirmation');
      input.addEventListener('input',()=>{ctx.refundAllocationDraft=allocationValues();updateAllocationTotal();});
      label.append(input);byId('reviewRefundAllocationFields').append(label);
    }
    updateAllocationTotal();
  }
  function allocationBody(){
    if(byId('reviewRefundAllocations').hidden)return {};
    const allocations=allocationValues(),total=Number(value(refundForm,'amount'));
    if(allocations.some(entry=>!/^\d{1,9}(?:\.\d{1,2})?$/.test(entry.amount)||!(Number(entry.amount)>0))||
      allocations.reduce((sum,entry)=>sum+Math.round(Number(entry.amount)*100),0)!==Math.round(total*100))throw Error('invalid_refund_allocation');
    return {allocations};
  }
  refundForm.elements.amount.addEventListener('input',()=>{
    if(byId('reviewRefundAllocations').hidden)return;
    const item=product(context,value(refundForm,'order_item_id')),fields=allocationFields(),selected=fields.find(input=>input.dataset.refundAllocationId===String(item?.platform_item_id));
    if(selected&&!selected.readOnly){
      const other=fields.filter(input=>input!==selected).reduce((sum,input)=>sum+Number(input.value||0),0);
      const remainder=Number(value(refundForm,'amount'))-other;selected.value=Number.isFinite(remainder)&&remainder>0?remainder.toFixed(2):'';
      context.refundAllocationDraft=allocationValues();updateAllocationTotal();
    }
  });

  function populateRefund(ctx,record,{collapse=false,saved=false}={}) {
    ctx.refund=record;
    ctx.refundAllocationDraft=record?.allocations?.length?record.allocations.map(entry=>({...entry})):null;
    if(record){
      const rows=ctx.refundHistory||[];
      ctx.refundHistory=rows.some(row=>row.request_key===record.request_key)
        ?rows.map(row=>row.request_key===record.request_key?record:row):[record,...rows];
      ctx.refundNewKey=null;
    }
    renderRefundHistory(ctx);
    if(saved)syncRefundCaseNotes(ctx).clear();
    syncRefundCaseNotes(ctx,record);
    if (record) {
      set(refundForm,'amount',record.amount);
      set(refundForm,'reason',record.reason);
      status.textContent=label(record);
      if (['unknown','failed'].includes(record.status) && record.submission?.message) {
        status.textContent += ' · 领星：'+record.submission.message;
      }
      if(collapse||tabs[1][0].getAttribute('aria-selected')==='true'||!ctx.lastResult||ctx.lastResult.kind==='refund') {
        showResult(ctx,'refund',record,{collapse});
      }
    }
    updateRefundProduct();
    updateActions();
  }

  async function refundKey(ctx,item) {
    const scope=ctx.messageId ? [ctx.messageId,item.order_id,item.platform_item_id]
      : ['manual-order',ctx.conv.conversation_id,item.order_id,item.platform_item_id];
    return hashKey('refund-',JSON.stringify(scope));
  }
  function renderRefundHistory(ctx){
    refundHistory.replaceChildren();
    for(const row of ctx.refundHistory||[]){
      const option=document.createElement('option');option.value=row.request_key;
      option.textContent=[row.created_at,row.currency,row.amount,labels[row.status]||row.status].filter(Boolean).join(' · ');
      refundHistory.append(option);
    }
    refundHistory.value=ctx.refund?.request_key||'';
  }
  newRefund.addEventListener('click',()=>{
    const ctx=context;if(!current(ctx)||newRefund.disabled||!ctx.refund)return;
    ctx.refund=null;ctx.refundAllocationDraft=null;ctx.refundNewKey='refund-'+crypto.randomUUID();
    set(refundForm,'amount','');set(refundForm,'reason','GeneralAdjustment');
    for(const field of caseNoteFields)set(refundForm,field,'');
    syncRefundCaseNotes(ctx).clear();renderRefundHistory(ctx);updateRefundProduct();updateActions();
    status.textContent='新退款：填写本次金额后，保存、确认并提交。';collapsePanel(false);
    refundForm.elements.amount.focus();
  });
  refundHistory.addEventListener('change',()=>{
    const ctx=context,key=refundHistory.value;
    if(!current(ctx)||ctx.busy||ctx.refundRead)return;
    const row=ctx.refundHistory?.find(row=>row.request_key===key);if(!row)return;
    populateRefund(ctx,row);
    void loadRefundRecord(ctx,key);
  });
  async function loadRefundRecord(ctx,key){
    const request=Symbol(),itemId=value(refundForm,'order_item_id');ctx.refundRead=request;updateActions();
    try{
      const record=await read(recordUrl(ctx,'refunds',key));
      if(current(ctx)&&ctx.refundRead===request&&value(refundForm,'order_item_id')===itemId&&value(refundForm,'mode')==='only')populateRefund(ctx,record);
    }catch(error){if(current(ctx)&&ctx.refundRead===request)status.textContent=error.message;}
    finally{if(ctx.refundRead===request)ctx.refundRead=null;if(current(ctx))updateActions();}
  }
  async function loadRefund(ctx) {
    if (!ctx) return;
    const id=value(refundForm,'order_item_id');
    const item=product(ctx,id);
    ctx.refund=null;
    ctx.refundAllocationDraft=null;
    ctx.refundNewKey=null;ctx.refundHistory=[];renderRefundHistory(ctx);
    updateRefundProduct();
    updateActions();
    if (!current(ctx) || !item || value(refundForm,'mode')!=='only') return;
    const request=Symbol();
    ctx.refundRead=request;
    updateActions();
    try {
      const listing=await read(endpoint(ctx,'refunds')+'?'+new URLSearchParams({order_id:item.order_id,order_item_id:String(item.platform_item_id)}));
      if(!current(ctx)||ctx.refundRead!==request||id!==value(refundForm,'order_item_id')||value(refundForm,'mode')!=='only')return;
      ctx.refundHistory=Array.isArray(listing?.records)?listing.records:[];renderRefundHistory(ctx);
      const key=ctx.refundHistory[0]?.request_key||await refundKey(ctx,item);
      const record=await read(recordUrl(ctx,'refunds',key));
      if (current(ctx) && ctx.refundRead===request && id===value(refundForm,'order_item_id') && value(refundForm,'mode')==='only') {
        populateRefund(ctx,record);
      }
    } catch (error) {
      if (current(ctx) && ctx.refundRead===request) status.textContent=error.message;
    } finally {
      if (ctx.refundRead===request) ctx.refundRead=null;
      if (context===ctx) updateActions();
    }
  }

  function resetRefundFields() {
    if (!context) return;
    context.refundRead = context.refundDraftRead = null;
    const linked = linkedRefundApproval(context)?.refund;
    set(refundForm,'amount',linked?.amount ?? '');
    set(refundForm,'reason',linked?.basis || 'GeneralAdjustment');
    void loadRefund(context);
  }
  refundForm.elements.order_item_id.addEventListener('change',()=>{
    if (context) context.refundProductEdited = true;
    resetRefundFields();
  });
  refundForm.elements.mode.addEventListener('change',()=>{
    if(context)context.refundModeEdited=true;
    resetRefundFields();
  });
  refundForm.addEventListener('input',event=>{
    if(context&&caseNoteFields.includes(event.target.name))syncRefundCaseNotes(context).add(event.target.name);
  });
  refundForm.addEventListener('submit',event=>{
    event.preventDefault();
    void perform(async ctx=>{
      const itemId=value(refundForm,'order_item_id');
      const item=product(ctx,itemId);
      if (!item?.currency || !item.platform_item_id) throw new Error('请先选择含平台商品行和币种的订单商品。');
      const amount=value(refundForm,'amount');
      const reason=value(refundForm,'reason');
      if (!/^(?:0|[1-9]\d{0,8})(?:\.\d{1,3})?$/.test(amount) || !/[1-9]/.test(amount) || !reason) {
        throw new Error('请填写有效的拟退款金额。');
      }
      if(value(refundForm,'mode')==='only'&&(!/^\d{1,9}(?:\.\d{1,2})?$/.test(amount)||!(Number(amount)>0)))throw new Error('请填写有效的拟退款金额，最多保留两位小数。');
      if (value(refundForm,'mode')==='return') {
        const record=await saveReturn(ctx,{amount,currency:item.currency,basis:reason,after_receipt:true},itemId);
        if (context !== ctx) return;
        populateApproval(ctx,record,{savedRefundNotes:true});
        selectTab(0,true);
        status.textContent=labels[record.status] || record.status;
        showResult(ctx,'approval',record,{key:ctx.returnKey});
      } else {
        ctx.refundRead=null;
        const key=ctx.refund?.request_key||ctx.refundNewKey||await refundKey(ctx,item);
        const record=await API.post(endpoint(ctx,'refunds'),{
          request_key:key,order_id:item.order_id,order_item_id:String(item.platform_item_id),amount,currency:item.currency,reason,
          ...allocationBody(),
          ...refundCaseFields(),
        });
        if (context === ctx && itemId===value(refundForm,'order_item_id')) populateRefund(ctx,record,{saved:true});
      }
    },'正在保存退款申请…',{kind:value(refundForm,'mode')==='return'?'approval':'refund',collapse:false});
  });
  submitRefund.addEventListener('click',() => {
    const refund = context?.refund;
    if (submitRefund.disabled || !refund ||
        !window.confirm('确认向该原订单提交真实退款 ' + refund.currency + ' ' + refund.amount + '？'+
          (refund.allocations?.length>1?'\n'+refund.allocations.map(entry=>'商品行 '+entry.order_item_id+'：'+refund.currency+' '+entry.amount).join('\n'):'')+'\n提交会真实扣款。')) return;
    void perform(async ctx => {
      const url = recordUrl(ctx,'refunds',refund.request_key)+'/submit';
      const result = await postOperation(url,refundCaseFields());
      if(result.request_key===refund.request_key&&result.status)showResult(ctx,'refund',result,
        {collapse:true,key:refund.request_key,orderId:refund.order_id});
      if (!current(ctx) || ctx.refund !== refund) return;
      if (result.request_key === refund.request_key && result.status) {
        populateRefund(ctx,result,{collapse:true,saved:true});
      } else {
        throw new Error(result.error || '退款提交结果暂无法读取。');
      }
    },'正在提交退款…',{kind:'refund',collapse:true,key:refund.request_key,orderId:refund.order_id});
  });

  confirmRefund.addEventListener('click',()=>void perform(async ctx=>{
    if (ctx.refund?.status!=='pending_confirmation' || value(refundForm,'mode')!=='only') return;
    const record=await API.post(recordUrl(ctx,'refunds',ctx.refund.request_key)+'/confirm',{
      amount:value(refundForm,'amount'),
      ...allocationBody(),
      operator:operator,...refundCaseFields(),
    });
    if (context === ctx && ctx.refund?.request_key===record.request_key) populateRefund(ctx,record,{saved:true});
  }));
})();
