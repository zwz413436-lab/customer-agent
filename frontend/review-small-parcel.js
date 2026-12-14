(() => {
  const byId = id => document.getElementById(id);
  const form = byId('reviewSmallParcelForm');
  const orderSelect = byId('reviewAfterSalesOrder');
  const items = byId('reviewSmallParcelItems');
  const itemTemplate = byId('reviewSmallParcelItem');
  const add = byId('reviewSmallParcelAdd');
  const newParcel = byId('reviewSmallParcelNew');
  const preview = byId('reviewSmallParcelPreview');
  const submit = byId('reviewSmallParcelSubmit');
  const quote = byId('reviewSmallParcelQuote');
  const execution = byId('reviewSmallParcelExecution');
  const status = byId('reviewSmallParcelStatus');
  const issueType = form.elements.issue_type;
  const originalItem = byId('reviewSmallParcelOriginalItem');
  const caseFields = ['issue_type', 'issue_detail', 'resolution'];
  const executionUnavailable = '真实发货配置尚未就绪，目前可以查询报价。';
  const reasons = {
    missing_recipient: '请核对并确认收件地址和联系电话后重试。',
    recipient_required: '请核对并确认收件地址和联系电话后重试。',
    address_required: '请核对并确认收件地址和联系电话后重试。',
    invalid_shipment: '请核对收件人、完整地址、电话及包裹资料。',
    unknown_product: '有商品不在申报目录中，请重新选择。',
    no_eligible_channel: '未找到符合条件的渠道，请人工核对。',
    quote_api_unavailable: '暂时无法获取报价，请稍后重试。',
    quote_currencies_differ: '报价币种不一致，请人工核对。',
    selected_channel_unavailable: '所选渠道已不可用，请重新查询报价。',
    selected_quote_changed: '所选渠道的报价已上涨或币种变化，请重新查询报价。',
    shipment_execution_unavailable: '真实发货配置尚未就绪。',
    label_directory_unavailable: '面单目录暂不可用，请核对后再提交。',
    order_in_progress: '发货处理中，请先核对发货记录。',
    submission_unconfirmed: '提交结果待核对，请先查看发货记录。',
    carrier_rejected: '下单失败，递四方拒绝了下单请求。',
    label_pending: '已提交发货，面单待保存。',
    tracking_pending: '已提交发货，运单号待返回。',
    existing_order_unlinked: '已有下单记录，请核对关联的补发单。',
  };
  let active = false;
  let visible = false;
  let context;
  let submission;

  const sameContext = ctx => ctx === context && ctx.orderId === orderSelect.value;
  const endpoint = (ctx, action) =>
    '/api/conversations/' + encodeURIComponent(ctx.conversationId) + '/small-parcel/' + action;
  const rowList = () => Array.from(items.children);
  const itemChoices = () => context?.catalog?.items || [];

  function fillProduct(select) {
    const selection = select.value;
    select.replaceChildren(new Option('请选择申报商品', ''));
    for (const item of itemChoices()) select.add(new Option(item.nameZh || item.nameEn || item.code, item.code));
    select.value = itemChoices().some(item => item.code === selection) ? selection : '';
    select.disabled = itemChoices().length === 0;
  }

  function syncRemoveButtons() {
    const rows = rowList();
    rows.forEach(row => { row.querySelector('button').hidden = rows.length === 1; });
  }

  function addItem() {
    const row = itemTemplate.content.firstElementChild.cloneNode(true);
    fillProduct(row.querySelector('select'));
    items.append(row);
    syncRemoveButtons();
    return row;
  }

  function updateActions() {
    const enabled = active && visible && context?.orderId && itemChoices().length > 0 && !submission;
    form.inert = Boolean(submission && submission === context);
    originalItem.disabled = !active || !context?.orderId || Boolean(submission) || Boolean(context?.originalItemLocked);
    add.disabled = !enabled;
    newParcel.disabled = !enabled;
    preview.disabled = !enabled || Boolean(context?.previewRequest);
    submit.disabled = !enabled || context?.catalog.canSubmit !== true || context?.review?.canSubmit !== true
      || typeof context.review.token !== 'string' || !context.review.token;
  }

  function resetReview(ctx) {
    if (ctx) {
      ctx.previewRequest = null;
      ctx.review = null;
    }
    quote.replaceChildren();
    quote.hidden = true;
    execution.textContent = ctx?.catalog?.canSubmit === false
      ? ctx.catalog.executionMessage || executionUnavailable
      : '';
    status.textContent = '';
    updateActions();
  }

  async function request(url, payload) {
    const options = payload === undefined ? undefined : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    };
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok && typeof data?.status !== 'string') {
      const error = new Error(data?.error || data?.code || 'request_failed');
      error.code = data?.code;
      if ((response.status === 400 || response.status === 409) && typeof data?.error === 'string') {
        error.publicMessage = data.error;
      }
      throw error;
    }
    return data;
  }

  async function loadCatalog(ctx) {
    if (!active || !visible || !ctx || ctx.catalog || ctx.catalogLoading) return;
    ctx.catalogLoading = true;
    execution.textContent = '正在加载申报商品…';
    try {
      const catalog = await request(endpoint(ctx, 'catalog'));
      if (!sameContext(ctx)) return;
      if (!Array.isArray(catalog?.items)) throw new Error('catalog_unavailable');
      ctx.catalog = catalog;
      rowList().forEach(row => fillProduct(row.querySelector('select')));
      execution.textContent = catalog.canSubmit === true
        ? ''
        : catalog.executionMessage || executionUnavailable;
      status.textContent = catalog.items.length ? '' : '申报目录暂无可用商品。';
    } catch {
      if (sameContext(ctx)) execution.textContent = '申报目录加载失败，请切换标签后重试。';
    } finally {
      ctx.catalogLoading = false;
      if (sameContext(ctx)) updateActions();
    }
  }

  async function loadIssueTypes() {
    if (!issueType.disabled) return;
    issueType.options[0].textContent = '正在加载问题类型…';
    try {
      const types = await window.ReviewAfterSales.readIssueTypes();
      issueType.replaceChildren(new Option('请选择问题类型', ''), ...types.map(type => new Option(type, type)));
      issueType.disabled = false;
    } catch {
      issueType.options[0].textContent = '问题类型读取失败，请切换标签后重试';
    }
  }

  function displayPrice(amountMinor, currency) {
    if (!Number.isSafeInteger(amountMinor) || !/^[A-Z]{3}$/.test(currency || '')) return '';
    return new Intl.NumberFormat('zh-CN', { style: 'currency', currency }).format(amountMinor / 100);
  }

  function quoteText(entry) {
    return [
      entry.channelName ? entry.channelName + '（' + entry.channelCode + '）' : entry.channelCode,
      displayPrice(entry.amountMinor, entry.currency),
      Number.isFinite(entry.minDays) && entry.minDays < entry.maxDays
        ? entry.minDays + '–' + entry.maxDays + ' 天'
        : Number.isFinite(entry.maxDays) ? entry.maxDays + ' 天内' : '',
    ].filter(Boolean).join(' · ');
  }

  function quoteRow(label, text) {
    if (text === undefined || text === null || text === '') return;
    const row = document.createElement('div');
    const title = document.createElement('dt');
    const detail = document.createElement('dd');
    title.textContent = label;
    if (typeof text === 'string') detail.textContent = text;
    else detail.append(text);
    row.append(title, detail);
    quote.append(row);
    return detail;
  }

  function showChannels(review) {
    if (!review.selectedQuote) return;
    const choices = review.quoteChoices?.length ? review.quoteChoices : [{ ...review.selectedQuote, categories: ['cheapest'] }];
    const labels = { cheapest: '运费最低', fastest: '时效最快', popular: '热门' };
    const options = document.createElement('div');
    options.className = 'review-small-parcel-channels';
    options.setAttribute('role', 'radiogroup');
    options.setAttribute('aria-label', '选择递四方渠道');
    quoteRow('渠道选择', options);
    const price = quoteRow('预估运费', displayPrice(review.selectedQuote.amountMinor, review.selectedQuote.currency));
    for (const choice of choices) {
      const label = document.createElement('label');
      label.className = 'review-small-parcel-channel-choice';
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'smallParcelChannel';
      radio.value = choice.channelCode;
      radio.checked = choice.channelCode === review.selectedQuote.channelCode;
      const text = document.createElement('span');
      const category = document.createElement('strong');
      category.textContent = choice.categories.map(key => labels[key]).filter(Boolean).join(' · ');
      const detail = document.createElement('span');
      detail.textContent = quoteText(choice);
      text.append(category, detail);
      label.append(radio, text);
      options.append(label);
      radio.addEventListener('change', () => {
        if (!radio.checked || context?.review !== review) return;
        review.selectedQuote = choice;
        if (price) price.textContent = displayPrice(choice.amountMinor, choice.currency);
      });
    }
    if (!choices.some(choice => choice.categories.includes('popular'))) {
      const note = document.createElement('span');
      note.className = 'review-small-parcel-channel-note';
      note.textContent = '当前没有符合条件的热门渠道';
      options.append(note);
    }
  }

  function showQuote(review) {
    const { recipient, shipment } = review;
    quoteRow('收件人', recipient?.name);
    if (recipient) {
      const locality = [recipient.city, recipient.state, recipient.postalCode, recipient.countryCode]
        .filter(Boolean).join(' ');
      quoteRow('收件地址', [recipient.street, recipient.addressLine2, locality].filter(Boolean).join('\n'));
      quoteRow('联系电话', recipient.phone);
    }
    if (shipment?.destination) {
      const { countryCode, postalCode } = shipment.destination;
      quoteRow('筛选目的地', [countryCode, postalCode].filter(Boolean).join(' · '));
    }
    if (shipment?.parcel?.weightGrams) quoteRow('包裹重量', shipment.parcel.weightGrams + ' g');
    if (Array.isArray(shipment?.declarations)) {
      const lines = shipment.declarations.map(item => {
        const amount = displayPrice(item.destinationUnitPriceUsdCents, 'USD');
        return [item.nameZh || item.nameEn, '申报 ' + item.declaredQuantity + ' 件', amount && '进口单价 ' + amount]
          .filter(Boolean).join(' · ');
      });
      quoteRow('申报', lines.join('\n'));
    }
    showChannels(review);
    quote.hidden = quote.childElementCount === 0;
  }

  function syncOriginalItems(originalItems) {
    const available = (originalItems || []).filter(item => item.order_id === context?.orderId && item.active !== 0 &&
      Number.isSafeInteger(Number(item.id)) && Number(item.id) > 0);
    if (context) context.originalItems = available;
    if (context?.originalItemLocked) return;
    const signature = JSON.stringify(available.map(item => [item.id,item.product_name,item.sku,item.seller_sku]));
    if (context?.originalItemsSignature === signature) return;
    const selected = originalItem.value;
    originalItem.replaceChildren(new Option('请选择原订单商品', ''), ...available.map(item => new Option(
      [item.product_name || '商品待确认',item.sku || item.seller_sku].filter(Boolean).join(' · '), String(item.id))));
    originalItem.value = available.some(item => String(item.id) === selected) ? selected
      : available.length === 1 ? String(available[0].id) : '';
    if (context) context.originalItemsSignature = signature;
    resetReview(context);
  }

  function setContext(conversationId, messageId, originalItems = []) {
    messageId = messageId || null;
    if (context?.conversationId === conversationId && context?.messageId === messageId &&
      context?.orderId === orderSelect.value) {
      if (!submission) syncOriginalItems(originalItems);
      return;
    }
    context = conversationId ? { conversationId, messageId, orderId: orderSelect.value } : null;
    form.reset();
    syncOriginalItems(originalItems);
    items.replaceChildren();
    addItem();
    resetReview(context);
    void loadCatalog(context);
  }

  window.ReviewSmallParcel = {
    setActive(enabled) {
      active = enabled;
      updateActions();
      void loadCatalog(context);
    },
    setVisible(enabled) {
      visible = enabled;
      updateActions();
      void loadCatalog(context);
      if (enabled) void loadIssueTypes();
    },
    setContext,
    resumeFailed(reference){
      if(!context||!sameContext(context)||submission)return;
      context.retryReference=reference;context.newShipmentId=undefined;resetReview(context);
      status.textContent='正在准备原小件申请的重试，请核对商品、地址后重新查询报价；不会创建新编号。';
    },
    setAddress(candidateId, candidatesVersion) {
      if (!context || (context.addressCandidateId === candidateId && context.addressCandidatesVersion === candidatesVersion)) return;
      context.addressCandidateId = candidateId;
      context.addressCandidatesVersion = candidatesVersion;
      resetReview(context);
    },
  };

  form.addEventListener('input', event => {
    if (!caseFields.includes(event.target.name)) resetReview(context);
  });
  newParcel.addEventListener('click', () => {
    if (newParcel.disabled || !context || !sameContext(context)) return;
    context.newShipmentId = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, '0')).join('');
    context.retryReference=undefined;
    form.elements.weight.value = form.elements.weight.defaultValue;
    form.elements.urgent.checked = form.elements.urgent.defaultChecked;
    for (const name of caseFields) form.elements[name].value = '';
    context.originalItemLocked = false;
    context.originalItemsSignature = undefined;
    originalItem.value = '';
    syncOriginalItems(context.originalItems);
    items.replaceChildren();
    addItem().querySelector('select').focus();
    resetReview(context);
    status.textContent = '已开始新的一票，请选择商品后查询报价。';
  });
  add.addEventListener('click', () => {
    addItem().querySelector('select').focus();
    resetReview(context);
  });
  items.addEventListener('click', event => {
    const remove = event.target.closest('[data-small-parcel-remove]');
    if (!remove || rowList().length < 2) return;
    remove.parentElement.remove();
    syncRemoveButtons();
    add.focus();
    resetReview(context);
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (preview.disabled || !context || !sameContext(context)) return;
    const ctx = context;
    resetReview(ctx);
    if (!ctx.addressCandidateId || !ctx.addressCandidatesVersion) {
      status.textContent = '请先选用候选收货地址，或填写并手动确认地址。';
      return;
    }
    if (!originalItem.value) {
      status.textContent = '请选择本次售后对应的原订单商品。';
      return;
    }
    const requestId = {};
    ctx.previewRequest = requestId;
    const isCurrent = () => sameContext(ctx) && ctx.previewRequest === requestId;
    const payload = {
      orderId: ctx.orderId,
      messageId: ctx.messageId,
      originalItemId: Number(originalItem.value),
      ...(ctx.newShipmentId && {newShipmentId: ctx.newShipmentId}),
      ...(ctx.retryReference&&{retryReference:ctx.retryReference}),
      addressCandidateId: ctx.addressCandidateId,
      addressCandidatesVersion: ctx.addressCandidatesVersion,
      items: rowList().map(row => ({
        productName: row.querySelector('select').value,
        quantity: row.querySelector('input').valueAsNumber,
      })),
      urgent: form.elements.urgent.checked,
      weightGrams: Math.round(form.elements.weight.valueAsNumber * 1000),
    };
    status.textContent = '正在核对收件信息和报价…';
    updateActions();
    try {
      const review = await request(endpoint(ctx, 'preview'), payload);
      if (!isCurrent()) return;
      ctx.review = review.status === 'ready_to_submit' ? review : null;
      showQuote(review);
      if (review.executionMessage || ctx.catalog.canSubmit !== true || (ctx.review && review.canSubmit !== true)) {
        execution.textContent = review.executionMessage || ctx.catalog.executionMessage || executionUnavailable;
      }
      status.textContent = ctx.review ? '请核对收件信息、申报和选定渠道。'
        : reasons[review.reason] || '暂无法完成报价，请核对收件资料和包裹信息。';
    } catch (error) {
      if (isCurrent()) status.textContent = reasons[error.message] || error.publicMessage || '报价获取失败，请稍后重试。';
    } finally {
      if (isCurrent()) {
        ctx.previewRequest = null;
        updateActions();
      }
    }
  });

  submit.addEventListener('click', async () => {
    if (submit.disabled || !context || !sameContext(context)) return;
    const ctx = context;
    const review = ctx.review;
    const originalItemWasLocked = Boolean(ctx.originalItemLocked);
    const { token, selectedQuote } = review;
    const method = selectedQuote?.channelCode ? '，渠道 ' + quoteText(selectedQuote).replace(' · ', '，预估运费 ') : '';
    if (!window.confirm((review.recovery?.can_retry?'确认沿用原客户单号重试失败的小件申请，原订单 ':'确认针对原订单 ') + ctx.orderId + ' 提交真实的递四方发货' + method + '？')) return;
    if (!sameContext(ctx) || ctx.review?.token !== token || submission) return;
    const payload = { token, selectedChannelCode: selectedQuote.channelCode };
    for (const name of caseFields) {
      const value = form.elements[name].value.trim();
      if (value) payload[name] = value;
    }
    submission = ctx;
    ctx.originalItemLocked = true;
    ctx.review = null;
    status.textContent = '正在提交真实发货…';
    updateActions();
    try {
      const record = await request(endpoint(ctx, 'submit'), payload);
      if (!sameContext(ctx)) return;
      if (record.carrierOrderId || ['completed','submitted'].includes(record.status) ||
        record.reason === 'submission_unconfirmed') ctx.originalItemLocked = true;
      const result = record.status === 'completed' ? '小件发货已完成，面单已保存。'
        : reasons[record.reason] || '发货结果待核对，请查看发货记录。';
      status.textContent = [result, record.reference && '补发编号 ' + record.reference,
        record.trackingNumber && '运单号 ' + record.trackingNumber].filter(Boolean).join(' ');
      if (record.reference) {
        void window.ReviewAfterSales?.smallParcelCreated?.(ctx.conversationId,ctx.orderId,record.reference);
      }
    } catch (error) {
      if (sameContext(ctx)) {
        if (error.code === 'original_item_changed' && !originalItemWasLocked) ctx.originalItemLocked = false;
        if (!error.publicMessage) ctx.review = review;
        status.textContent = reasons[error.message] || error.publicMessage || '提交结果暂未确认，请先核对发货记录。';
      }
    } finally {
      submission = null;
      updateActions();
    }
  });
})();
