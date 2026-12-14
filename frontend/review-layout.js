(() => {
  const page = document.getElementById('page-review');
  const toggle = document.getElementById('reviewLayoutToggle');
  const detail = document.getElementById('detailContent');
  const translation = document.getElementById('replyTranslationDisclosure');
  let originalTranslationOpen;
  const orderMount = document.getElementById('reviewLayoutOrderMount');
  const orderCard = document.getElementById('productInfo');
  const orderOrigin = document.createComment('Original order card position');
  orderCard.before(orderOrigin);
  const actions = document.getElementById('reviewPreviewActions');
  const templateButton = document.getElementById('reviewPreviewTemplate');
  const generateButton = document.getElementById('btnRunAgent');
  const copyButton = document.getElementById('reviewCopyEnglish');
  const copyMount = document.getElementById('reviewPreviewCopyMount');
  const statusLabel = document.getElementById('reviewPreviewReshipmentStatus');
  const itemRow = document.getElementById('reviewPreviewReshipmentItemRow');
  const itemLabel = document.getElementById('reviewPreviewReshipmentItem');
  const generateOrigin = document.createComment('Original generate button position');
  const copyOrigin = document.createComment('Original copy button position');
  generateButton.before(generateOrigin);
  copyButton.before(copyOrigin);
  const preview = 'review-layout-preview';
  const desktop = window.matchMedia('(min-width: 1080px)');
  const key = 'mail-review-four-column-widths';
  const minimum = {queue: 225, conversation: 235, workbench: 360};
  const gap = 18;
  const panels = {
    queue: document.getElementById('reviewMailQueue'),
    conversation: document.getElementById('reviewMailConversation'),
  };
  const handles = [...page.querySelectorAll('[data-review-splitter]')];
  let preferred = {queue: 290, conversation: 290};
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    for (const name of Object.keys(panels)) {
      if (Number.isFinite(saved?.[name])) preferred[name] = saved[name];
    }
  } catch {
    // A blocked or invalid browser preference should not affect rendering.
  }

  const clamp = (value,min,max) => Math.max(min, Math.min(value,max));
  const available = () => page.clientWidth - gap - minimum.workbench;
  let widths = {...preferred};

  let currentCard = null;
  let cardConversationId = null;

  function showReshipment(conv) {
    const card = cardConversationId && cardConversationId === conv?.conversation_id ? currentCard : null;
    const outdated = card?.stale || card?.requires_regeneration;
    const followup = card?.diagnostic_followup || {};
    const plan = outdated ? null : card?.pending_replacement_plan;
    let status = '暂无已核实的补发状态';
    if (outdated) status = '工作卡已过期，请重新生成后核对';
    else if (followup.replacement_record_status === 'tracking_verified') status = '补发运单已核实';
    else if (followup.kind === 'replacement_received_working') status = '客户已确认收到换件';
    else if (followup.kind === 'wrong_replacement_photos_received') status = '错货照片已收到，待人工核对';
    else if (card?.stage === 'awaiting_return_address') status = followup.customer_choice === 'return' ? '等待客户提供退货取件地址' : '等待客户提供换货收件地址';
    else if (card?.stage === 'return_address_received' || card?.stage === 'verifying_replacement_fulfillment') status = followup.customer_choice === 'return' ? '已收到地址，继续办理退货' : '已收到地址，待核对补发履约';
    else if (followup.kind === 'replacement_progress') status = '补发运单待核实';
    else if (plan) status = plan.plan_only ? '更换方案待审核' : '补发方案待审核';
    statusLabel.textContent = status;
    itemRow.hidden = !plan;
    itemLabel.textContent = plan ? [plan.product_name || plan.sku || '商品待核对',
      plan.quantity == null ? '数量待确认' : '数量 ' + plan.quantity].join(' · ') : '';
  }

  window.ReviewLayout = {
    showWorkcard(card, conv) {
      cardConversationId = conv?.conversation_id || null;
      currentCard = card?.conversation_id === cardConversationId ? card : null;
      showReshipment(conv);
    },
    refreshOrders: showReshipment,
  };

  templateButton.addEventListener('click', event => {
    event.stopPropagation();
    document.getElementById('templateSearch').focus();
    filterTemplates();
  });

  function moveControl(control, destination, origin, expanded) {
    if (expanded && control.parentElement !== destination) destination.prepend(control);
    if (!expanded && control.parentElement === destination) origin.after(control);
  }

  function apply(priority = 'queue') {
    const expanded = desktop.matches && document.body.classList.contains(preview) && page.clientWidth > 0;
    window.ReviewAfterSales?.setActive(expanded);
    moveControl(generateButton, actions, generateOrigin, expanded);
    moveControl(copyButton, copyMount, copyOrigin, expanded);
    if (expanded && orderCard.parentElement !== orderMount) orderMount.append(orderCard);
    if (!expanded && orderCard.parentElement === orderMount) orderOrigin.after(orderCard);
    if (expanded && originalTranslationOpen === undefined) {
      originalTranslationOpen = translation.open;
      translation.open = true;
    } else if (!expanded && originalTranslationOpen !== undefined) {
      translation.open = originalTranslationOpen;
      originalTranslationOpen = undefined;
    }
    if (!expanded) return;
    const other = priority === 'queue' ? 'conversation' : 'queue';
    const room = available();
    widths[priority] = clamp(preferred[priority],minimum[priority],room - minimum[other]);
    widths[other] = clamp(preferred[other],minimum[other],room - widths[priority]);
    for (const handle of handles) {
      const name = handle.dataset.reviewSplitter;
      const sibling = name === 'queue' ? 'conversation' : 'queue';
      page.style.setProperty('--review-' + name + '-width',widths[name] + 'px');
      handle.setAttribute('aria-valuemin',minimum[name]);
      handle.setAttribute('aria-valuemax',Math.max(minimum[name],room - widths[sibling]));
      handle.setAttribute('aria-valuenow',widths[name]);
      handle.setAttribute('aria-valuetext',widths[name] + ' 像素');
    }
  }

  function setWidth(name,width) {
    const other = name === 'queue' ? 'conversation' : 'queue';
    preferred[name] = clamp(Math.round(width),minimum[name],available() - widths[other]);
    preferred[other] = widths[other];
    apply(name);
    try { localStorage.setItem(key,JSON.stringify(preferred)); } catch { /* optional persistence */ }
  }

  function setPreview(enabled) {
    document.body.classList.toggle(preview,enabled);
    toggle.setAttribute('aria-pressed',String(enabled));
    toggle.textContent = enabled ? '切回旧布局' : '切换四栏';
    apply();
  }

  function readPreview() {
    setPreview(new URL(location.href).searchParams.get('reviewLayout') !== 'old');
  }

  toggle.addEventListener('click',() => {
    const url = new URL(location.href);
    const enabled = toggle.getAttribute('aria-pressed') !== 'true';
    if (enabled) url.searchParams.set('reviewLayout','four');
    else url.searchParams.set('reviewLayout','old');
    history.replaceState(history.state,'',url);
    setPreview(enabled);
  });
  window.addEventListener('popstate',readPreview);
  new ResizeObserver(() => apply()).observe(page);

  for (const handle of handles) {
    const name = handle.dataset.reviewSplitter;
    let drag;
    handle.addEventListener('pointerdown',event => {
      if (event.button !== 0 || !desktop.matches || !document.body.classList.contains(preview)) return;
      drag = {id:event.pointerId,x:event.clientX,width:panels[name].getBoundingClientRect().width};
      handle.setPointerCapture(event.pointerId);
      handle.classList.add('is-dragging');
      document.body.classList.add('review-layout-dragging');
      event.preventDefault();
    });
    handle.addEventListener('pointermove',event => {
      if (drag?.id === event.pointerId) setWidth(name,drag.width + event.clientX - drag.x);
    });
    handle.addEventListener('lostpointercapture',() => {
      drag = null;
      handle.classList.remove('is-dragging');
      document.body.classList.remove('review-layout-dragging');
    });
    handle.addEventListener('keydown',event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      setWidth(name,widths[name] + (event.key === 'ArrowLeft' ? -16 : 16));
    });
  }

  // With no selected mail, only the queue divider is available.
  new ResizeObserver(() => apply()).observe(detail);
  readPreview();
})();
