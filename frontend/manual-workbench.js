(function(){
 const tabs=document.querySelector('.editor-tabs'),panels=document.querySelector('.editor-panels')||document.querySelector('.editor .editor-body')||document.getElementById('view-logs')?.parentElement;
 if(!tabs||!panels)return;
 const make=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
 const tab=make('button','说明书测试');tab.id='tab-manual';tab.dataset.tab='manual';tab.setAttribute('role','tab');tab.setAttribute('aria-selected','false');tab.setAttribute('aria-controls','view-manual');tab.tabIndex=-1;
 tabs.insertBefore(tab,document.getElementById('tab-logs'));
 const page=make('section',undefined,'tab-panel manual-page');page.id='view-manual';page.hidden=true;page.setAttribute('role','tabpanel');page.setAttribute('aria-labelledby','tab-manual');panels.appendChild(page);
 const css=make('link');css.rel='stylesheet';css.href='/assets/manual-workbench.css';document.head.appendChild(css);
 const heading=make('div',undefined,'page-heading');heading.append(make('h2','说明书测试'),make('span','不发送客户邮件','state-pill'));page.append(heading);
 page.append(make('p','独立测试已入库知识和附件准备，不写入当前工单，也不模拟送达。','hint'));
 const productBox=make('section',undefined,'surface manual-product');
 const skuLabel=make('label','内部 SKU');const sku=make('input');sku.id='manual-test-sku';sku.placeholder='输入或选择 SKU';sku.setAttribute('list','manual-test-products');skuLabel.append(sku);
 const list=make('datalist');list.id='manual-test-products';
 const name=make('p','正在读取产品和说明书目录…','hint');name.id='manual-test-product-name';
 const manualLabel=make('label','用于检索的说明书');const manual=make('select');manual.id='manual-test-manual';manualLabel.append(manual);
 productBox.append(skuLabel,list,name,manualLabel);page.append(productBox);
 const grid=make('div',undefined,'manual-test-grid'),knowledge=make('section',undefined,'surface'),attachment=make('section',undefined,'surface');
 knowledge.append(make('h3','1. 说明书检索问答'));
 const question=make('textarea');question.id='manual-test-question';question.rows=4;question.placeholder='例如：如何安装？电压和防水等级是多少？';question.maxLength=2000;
 const presets=make('div',undefined,'manual-presets');
 for(const [label,value] of [['安装步骤','How do I install this product?'],['规格参数','What are the voltage and waterproof rating?'],['故障排查','What should I check if none of the lights work?']]){
  const b=make('button',label);b.type='button';b.onclick=()=>{question.value=value;};presets.append(b);
 }
 const run=make('button','检索并生成测试回答','primary');run.id='manual-test-ask';run.disabled=true;
 const status=make('p','加载目录后即可测试；首次检索会加载本地模型。','hint');status.id='manual-test-status';status.setAttribute('role','status');
 const answer=make('div',undefined,'manual-answer');answer.id='manual-test-answer';const sources=make('div',undefined,'manual-sources');sources.id='manual-test-sources';
 knowledge.append(presets,question,run,status,answer,sources);
 attachment.append(make('h3','2. 说明书附件预览'),make('p','按英文产品名称命名；多份打包，超过30 MiB先压缩。只下载预览，不发信。','hint'));
 const attachmentPanel=make('div');attachmentPanel.id='manual-test-attachments';attachment.append(attachmentPanel);grid.append(knowledge,attachment);page.append(grid);
 let token='',products=[],version=0,pending=false;
 function reset(){version++;pending=false;run.textContent='检索并生成测试回答';answer.replaceChildren();sources.replaceChildren();run.disabled=!manual.value;}
 function selectProduct(){
  reset();manual.replaceChildren();const product=products.find(p=>p.sku===sku.value.trim());
  window.ManualAttachments?.setContext('manual-test:'+sku.value,[]);
  if(product){
   name.textContent=product.name_en+' · '+product.file_count+' 份原始文件 · '+product.manuals.length+' 份已入库说明书';
   if(product.manuals.length>1){const all=make('option','检索该 SKU 的全部已入库说明书');all.value='all';manual.append(all);}
   for(const asset of product.manuals){const option=make('option',asset.filename);option.value=asset.manual_id;option.dataset.language=asset.language;manual.append(option);}
   window.ManualAttachments?.setSku(product.sku);
   status.textContent=product.manuals.length?'输入问题后点击测试。也可限定到一本说明书。':'该 SKU 的文件可以预览，但尚无已发布知识可检索。';
  }else{name.textContent='请选择目录中的内部 SKU。';status.textContent='未选择有效产品。';}
  run.disabled=!manual.value;
 }
 sku.addEventListener('input',selectProduct);manual.addEventListener('change',()=>{reset();status.textContent='说明书已切换，可以重新提问。';});
 run.onclick=async()=>{
  const prompt=question.value.trim();if(!prompt){status.textContent='请先输入问题。';return;}
  const current=++version,selected=manual.selectedOptions[0];pending=true;run.disabled=true;answer.replaceChildren();sources.replaceChildren();
  run.textContent='正在检索…';status.textContent='正在检索并生成有原文依据的测试回答；首次运行可能较慢。';
  try{
   const response=await fetch('/api/sandbox/manuals/ask',{method:'POST',headers:{'Content-Type':'application/json','X-Sandbox-Token':token},body:JSON.stringify({sku:sku.value.trim(),manual_id:manual.value==='all'?null:manual.value,language:selected?.dataset.language||'en',question:prompt})});
   const value=await response.json();if(current!==version)return;if(!response.ok)throw Error(value.error||'测试失败');
   answer.textContent=value.answer||value.answer_error||'当前说明书没有检索到可回答该问题的依据。';
   for(const [i,evidence] of (value.evidence||[]).entries()){
    const detail=make('details');detail.open=i===0;detail.append(make('summary',`[${i+1}] ${evidence.filename ? evidence.filename+' · ' : ''}${evidence.section_title} · 第 ${evidence.page_start}–${evidence.page_end} 页`),make('pre',evidence.text));sources.append(detail);
   }
   status.textContent=value.status==='answered'?'测试回答已生成，未发送邮件。':value.status==='ambiguous'?'该 SKU 有多份说明书，请明确选择。':'已展示检索结果，未发送邮件。';
   if(value.complete===false&&value.evidence?.length)status.textContent+=' 当前展示的上下文不完整。';
  }catch(error){if(current===version)status.textContent='测试未完成：'+error.message;}
  finally{if(current===version){pending=false;run.disabled=!manual.value;run.textContent='检索并生成测试回答';}}
 };
 (async()=>{
  try{
   const config=await(await fetch('/api/sandbox/config')).json();token=config.csrf_token;
   window.ManualAttachments?.mount(attachmentPanel,{headers:()=>({'X-Sandbox-Token':token})});
   const response=await fetch('/api/sandbox/manuals/catalog');const value=await response.json();if(!response.ok)throw Error(value.error||'目录不可用');products=value.products||[];
   for(const p of products){const option=make('option',p.name_en);option.value=p.sku;list.append(option);}
   sku.value=products.some(p=>p.sku==='CLWS-03-04C')?'CLWS-03-04C':products[0]?.sku||'';selectProduct();
  }catch(error){name.textContent='目录加载失败：'+error.message;status.textContent='请稍后刷新页面重试。';}
 })();
})();
