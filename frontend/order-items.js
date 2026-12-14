(function(global){
 'use strict';
 function warrantyPeriod(policy){
  if(policy?.kind==='fixed_months'&&Number.isInteger(policy.months)&&policy.months>0)return policy.months%12===0?policy.months/12+'年':policy.months+'个月';
  if(policy?.kind==='limited_lifetime')return '有限终身保修';
  return '待确认';
 }
 function warrantyStatus(item,make){
  const styles={
   in_warranty:['在保','#dcfce7','#166534'],
   out_of_warranty:['已过保','#fee2e2','#991b1b'],
   unknown:['待核实','#fef3c7','#92400e']
  };
  const [label,background,color]=styles[item.warranty_status]||styles.unknown;
  const badge=make('span',label,'inline-block rounded px-1.5 py-0.5 font-medium'+(item.warranty_status==='out_of_warranty'?' review-warranty-expired':''));
  badge.style.backgroundColor=background;
  badge.style.color=color;
  return badge;
 }
 function render(root,items=[],sync=[],options={}){
  const doc=root.ownerDocument;
  const queryButton=options.summary?(options.queryButton||root.querySelector('#btnQueryOrder')):null;
  let queryPlaced=false;
  const make=(tag,text,css)=>{const n=doc.createElement(tag);if(text!==undefined)n.textContent=text;if(css)n.className=css;return n;};
  function appendProductName(parent,item) {
   const title=item.product_title || item.product_name;
   parent.appendChild(make('span',title||'商品标题未返回'));
   if(!item.product_title&&item.product_name&&'product_title' in item)parent.appendChild(make('small','（历史名称，标题待补齐）','text-gray-500'));
   if(!title || typeof options.copyProduct!=='function')return;
   const copy=make('button',undefined,'review-copy-product');
   copy.type='button';copy.title='复制商品标题';copy.ariaLabel='复制商品标题 '+title;
   copy.appendChild(make('i',undefined,'fa fa-copy'));
   copy.addEventListener('click',()=>options.copyProduct(title));
   parent.appendChild(copy);
  }
  function appendLocalProduct(parent,item){
   parent.appendChild(make('div',item.local_product_name||'品名未返回'));
   parent.appendChild(make('div','SKU：'+(item.sku||'SKU未返回'),'font-mono text-gray-500'));
   if(item.seller_sku&&item.seller_sku!==item.sku)parent.appendChild(make('div','MSKU：'+item.seller_sku,'font-mono text-gray-500'));
  }
  function appendLocalName(parent,item){
   const name=item.local_product_name||(!item.sku?item.mcf_display_name:null);
   const components=!item.local_product_name&&!item.sku&&Array.isArray(item.mcf_component_names)
    ?item.mcf_component_names.filter(value=>typeof value==='string'&&value.trim()):[];
   if(name&&components.length){for(const component of components)parent.appendChild(make('div',component));}
   else parent.appendChild(make('span',name||'品名未返回'));
   if(name&&!item.local_product_name)parent.title='来自本订单MCF发货明细的品名，仅用于展示。';
   if(!name||typeof options.copyProduct!=='function')return;
   const copy=make('button',undefined,'review-copy-product');
   copy.type='button';copy.title='复制品名';copy.ariaLabel='复制品名 '+name;
   copy.appendChild(make('i',undefined,'fa fa-copy'));
   copy.addEventListener('click',()=>options.copyProduct(name));parent.appendChild(copy);
  }
  function summaryEntries(item){
   const names=!item.local_product_name&&!item.sku&&item.mcf_display_name&&Array.isArray(item.mcf_component_names)
    ?[...new Set(item.mcf_component_names.filter(value=>typeof value==='string'&&value.trim()).map(value=>value.trim()))]:[];
   if(!names.length)return [{item}];
   // Virtual columns only; persisted sales rows and service bindings stay intact.
   return names.map((name,index)=>({item:{...item,mcf_component_names:null,mcf_display_name:name},
    componentIndex:index,componentCount:names.length}));
  }
  root.replaceChildren();
  const groups=new Map();
  const group=id=>{const key=id||'订单号未返回';if(!groups.has(key))groups.set(key,{items:[],sync:null});return groups.get(key);};
  for(const item of items)if(item.active!==0)group(item.order_id).items.push(item);
  for(const status of sync)group(status.order_id).sync=status;
  if(!groups.size){
   const empty=make('div',undefined,'review-order-empty');
   empty.appendChild(make('p','尚未取得订单商品明细，可点击查询订单。','text-xs text-gray-500'));
   if(queryButton)empty.appendChild(queryButton);
   root.appendChild(empty);return;
  }
  for(const [id,value] of groups){
   const section=make('div',undefined,options.summary?'review-order-card bg-white border border-gray-200 rounded overflow-hidden mb-2 text-xs':'border rounded p-2 mb-2 text-xs');
   const title = make('p', undefined, options.summary
    ? 'review-order-number px-2 py-1.5 bg-gray-50 border-b border-gray-100 font-mono text-blue-600'
    : 'font-mono font-semibold text-blue-700');

   if (id === '订单号未返回') {
    title.textContent = id;
   } else {
    const link = make('a', id, 'hover:underline');
    link.href = 'https://erp.lingxing.com/erp/orderList';
    if (/^(?:\d{3}-\d{7}-\d{7}|SV\d+|custom[a-z0-9_-]+)$/i.test(id)) {
     link.href += '#sunvie-order=' + encodeURIComponent(id);
    }
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    title.appendChild(link);
    if (options.summary && typeof options.copyOrder === 'function') {
     const copy = make('button',undefined,'review-copy-order');
     copy.type = 'button';
     copy.ariaLabel = '复制订单号 ' + id;
     copy.title = '复制订单号';
     copy.addEventListener('click',() => options.copyOrder(id));
     title.appendChild(copy);
    }
   }

   if(queryButton&&!queryPlaced){title.appendChild(queryButton);queryPlaced=true;}
   section.appendChild(title);
   const status = value.sync;
   let message='已保存的订单商品；同步状态待确认';
   if(status?.status==='error')message='同步失败'+(value.items.length?'，以下为上次保存的商品明细。':'，尚未取得商品明细。');
   else if(status?.status==='not_found')message=value.items.length?'本次未查到订单商品，以下为上次保存的商品明细。':'未查到订单商品，请核对订单后重试。';
   else if(status?.status==='ok')message=status.item_count!=null&&Number(status.item_count)!==value.items.length?'商品明细不完整，请重新查询。':'订单商品同步成功';
   if(!options.summary||status?.status==='error'||status?.status==='not_found')section.appendChild(make('p',message,status?.status==='error'?'text-amber-700':'text-gray-500'));
   if(value.items.length){
    const table=make('table',undefined,'w-full text-left'),head=make('tr');
    for(const title of ['品名/SKU','商品标题','数量','保修期','保修状态'])head.appendChild(make('th',title,'pr-3 py-1'));
    if(!options.summary)table.appendChild(head);
    const entries=options.summary?value.items.flatMap(summaryEntries):value.items.map(item=>({item}));
    for(const {item,componentIndex,componentCount} of entries){
     if(options.summary){
      const row=make('tr',undefined,'review-order-item border-t border-gray-50');
      const productName=make('td',undefined,'review-order-product px-2 py-1 text-gray-700');
      productName.appendChild(make('small','品名','review-order-column-label text-gray-500'));
      appendLocalName(productName,item);
      row.appendChild(productName);
      row.appendChild(make('td',item.purchase_at?String(item.purchase_at).slice(0,10):'--','review-order-date py-1 text-right text-gray-500 whitespace-nowrap'));
      const amount=make('td',undefined,'review-order-amount px-2 py-1 text-right font-medium whitespace-nowrap');
      const hasAmount=componentIndex!==undefined&&componentIndex>0?false:item.item_paid_amount!=null&&String(item.item_paid_amount)!=='';
      if(hasAmount&&componentCount>1)amount.appendChild(make('small','套餐合计','review-order-column-label text-gray-500'));
      amount.appendChild(make('span',hasAmount?item.item_paid_amount+(item.currency?' '+item.currency:''):'--'));
      row.appendChild(amount);
      const warranty=make('td',undefined,'review-order-warranty px-2 py-1 text-right whitespace-nowrap');
      warranty.appendChild(warrantyStatus(item,make));
      row.appendChild(warranty);
      table.appendChild(row);continue;
     }
     const row=make('tr'),identity=make('td',undefined,'pr-3 py-1 align-top');
     appendLocalProduct(identity,item);
     row.appendChild(identity);
     const description=make('td',undefined,'pr-3 py-1 align-top');
     const productName=make('div');
     appendProductName(productName,item);
     description.appendChild(productName);
     if(item.purchase_at)description.appendChild(make('div','购买时间：'+item.purchase_at,'text-gray-500'));
     if(item.item_paid_amount!=null&&String(item.item_paid_amount)!=='')description.appendChild(make('div','商品金额：'+item.item_paid_amount+(item.currency?' '+item.currency:''),'text-gray-500'));
     row.appendChild(description);
     row.appendChild(make('td','数量：'+(item.quantity==null?'待确认':item.quantity),'pr-3 py-1 align-top whitespace-nowrap'));
     row.appendChild(make('td',warrantyPeriod(item.warranty_policy),'pl-2 py-1 align-top whitespace-nowrap'));
     const warranty=make('td',undefined,'pl-2 py-1 align-top whitespace-nowrap');
     warranty.appendChild(warrantyStatus(item,make));
     row.appendChild(warranty);
     table.appendChild(row);
    }
    section.appendChild(table);
    if(options.summary){
     const names=[...new Set(value.items.flatMap(item=>Array.isArray(item.mcf_order_names)?item.mcf_order_names:[]))].filter(name=>typeof name==='string'&&name.trim());
     if(names.length){
      const panel=make('div',undefined,'review-mcf-order-names');
      panel.title='本订单的MCF发货品名；未绑定到某条销售商品。';
      panel.appendChild(make('small','发货品名（订单级）','review-order-column-label text-gray-500'));
      for(const name of names)panel.appendChild(make('div',name));section.appendChild(panel);
     }
    }
   }
   root.appendChild(section);
  }
 }
 const api={render};if(typeof module!=='undefined'&&module.exports)module.exports=api;else global.OrderItems=api;
})(typeof window!=='undefined'?window:globalThis);
