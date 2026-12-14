(function(global){
 function createController({prepare,onChange=()=>{}}){
  let revision=0;let selected=[];let state={contextId:null,sku:'',identityKind:'internal_sku',pending:false,preview:null,error:null};
  const snapshot=()=>({...state,selected:[...selected]});
  const emit=()=>onChange(snapshot());
  return {
   getState:snapshot,isActive:()=>!!(selected.length||state.sku||state.pending||state.preview),
   setContext(id){if(state.contextId!==id){revision++;selected=[];state={contextId:id,sku:'',identityKind:'internal_sku',pending:false,preview:null,error:null};emit();}},
   setSku(sku){revision++;state={...state,sku,pending:false,preview:null,error:null};emit();},
   setIdentityKind(identityKind){revision++;state={...state,identityKind,sku:'',pending:false,preview:null,error:null};emit();},
   clear(){revision++;state={...state,sku:'',pending:false,preview:null,error:null};emit();},
   async prepare(){
    const current=++revision,input={sku:state.sku,identity_kind:state.identityKind};
    state={...state,pending:true,preview:null,error:null};emit();
    try{const preview=await prepare(input);if(current!==revision)return;state={...state,pending:false,preview};}
    catch(error){if(current!==revision)return;state={...state,pending:false,error:error.message||'预览生成失败'};}
    emit();
   },
   addPreview(){
    if(!state.preview)return;
    const preview=state.preview;
    if(!selected.some(item=>item.id===preview.id))selected.push(preview);
    this.clear();
   },
   removePreview(id){selected=selected.filter(item=>item.id!==id);emit();},
   appendToFormData(fd){
    const ids=new Set([...selected,state.preview].filter(Boolean).map(item=>item.id));
    for(const id of ids)fd.append('manual_attachment_preview_id',id);
   }
  };
 }
 let controller=null,list=null,orderItems=[];
 function skuOptions(items,identityKind){
  const seen=new Set(),options=[];
  for(const item of items){const value=identityKind==='seller_sku'?item.seller_sku:item.sku;
   if(!value||seen.has(value))continue;seen.add(value);options.push({value,label:item.product_name||value});}
  return options;
 }
 function renderOptions(identityKind,target=list,items=orderItems){if(!target)return;target.replaceChildren();for(const item of skuOptions(items,identityKind)){
  const option=document.createElement('option');option.value=item.value;option.textContent=item.label;target.appendChild(option);
 }}
 const messages={no_manual:'该产品尚未配置说明书',unknown_sku:'未找到对应产品',ambiguous_sku:'SKU 对应多个产品，请确认内部 SKU',
  size_limit_unmet:'压缩后仍超过 30 MiB，暂不能生成附件',english_product_name_required:'缺少英文产品名称，请先补充产品信息',
  source_changed:'说明书原件已变化，请重新检查映射',manual_preparation_failed:'附件准备失败，请检查 Python 环境或文件'};
 function mount(root,{headers=()=>({}),isolated=false}={}){
  if(!root)return;
  const make=(tag,text,cls)=>{const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e;};
  const hint=make('p',isolated?'仅生成本地附件和邮件预览。':'选中说明书后，发送回复时会附上文件。','text-xs text-amber-700 mb-2');
  const row=make('div',null,'flex gap-2');
  const kind=make('select',null,'border rounded text-xs');
  for(const [value,text] of [['internal_sku','内部 SKU'],['seller_sku','销售 SKU']]){const o=make('option',text);o.value=value;kind.appendChild(o);}
  const input=make('input',null,'min-w-0 flex-1 border rounded px-2 py-1 text-xs');input.placeholder='输入 SKU 查找说明书';input.setAttribute('aria-label','说明书 SKU');
  const prefix=isolated?'draftManualAttachment':'manualAttachment';
  input.id=prefix+'Sku';input.setAttribute('list',prefix+'SkuOptions');
  const options=make('datalist');options.id=prefix+'SkuOptions';
  const button=make('button','生成预览','px-2 py-1 rounded bg-blue-50 text-blue-700 text-xs');button.type='button';button.id=prefix+'Prepare';
  const clear=make('button','移除预览','px-2 py-1 text-xs text-gray-500');clear.type='button';
  for(const control of [kind,button,clear]){control.style.whiteSpace='nowrap';control.style.flexShrink='0';}
  const result=make('div',null,'text-xs mt-2 space-y-1');result.id=prefix+'Result';
  root.replaceChildren(hint,row,options,result);row.append(kind,input,button,clear);
  const mounted=createController({
   prepare:async body=>{const response=await fetch('/api/manual-attachments/preview',{method:'POST',headers:{'Content-Type':'application/json',...headers()},body:JSON.stringify(body)});
    const payload=await response.json();if(!response.ok)throw Error(payload.error||'附件预览失败');return payload.data;},
   onChange:s=>{
    input.value=s.sku;kind.value=s.identityKind;renderOptions(s.identityKind,options,isolated?[]:orderItems);button.disabled=s.pending||!s.sku.trim();button.textContent=s.pending?'正在准备…':'生成预览';
    result.replaceChildren();
    if(s.error)result.appendChild(make('p',messages[s.error]||s.error,'text-red-600'));
    for(const p of [...s.selected, ...(s.preview ? [s.preview] : [])]){
     const mb=n=>(n/1024/1024).toFixed(2)+' MiB';
     if(!isolated){
      const selected=s.selected.includes(p);
      const action=make('button',selected?'移除':'添加说明书','text-blue-600 mr-3');action.type='button';
      action.addEventListener('click',()=>selected?mounted.removePreview(p.id):mounted.addPreview());
      result.appendChild(action);
     }
     result.appendChild(make('p',p.filename,'font-medium break-all'));
     result.appendChild(make('p',`${p.source_count} 份原件 · ${mb(p.size_bytes)}${p.original_size_bytes>p.size_bytes?'（原件合计 '+mb(p.original_size_bytes)+'）':''}`,'text-gray-500'));
     for(const [url,text] of [[p.download_url,'下载附件检查'],[p.email_preview_url,'下载邮件预览 (.eml)']]){
      if(typeof url!=='string'||!url.startsWith('/api/manual-attachments/'))continue;
      const link=make('a',text,'text-blue-600 mr-3');link.href=url;link.download='';
      link.style.display='inline-block';link.style.marginRight='12px';link.style.paddingTop='6px';result.appendChild(link);
     }
    }
   }
  });
  button.disabled=true;input.addEventListener('input',()=>mounted.setSku(input.value));
  kind.addEventListener('change',()=>mounted.setIdentityKind(kind.value));
  button.addEventListener('click',()=>mounted.prepare());clear.addEventListener('click',()=>mounted.clear());
  if(!isolated){controller=mounted;list=options;}
  return mounted;
 }
 const api={createController,skuOptions,mount,setContext(id,items=[]){controller?.setContext(id);api.setOrderItems(items);},
  useDraft(suggestionId,sku){
   if(!controller)return;
   const key='draft:'+suggestionId;
   if(controller.getState().contextId===key)return;
   controller.setContext(key);
   if(sku){controller.setSku(sku);return controller.prepare();}
  },
  getPreview:()=>controller?.getState().preview||null,
  async prepareForSend(){
   const selection=controller?.getState();
   if(!selection||selection.pending)return null;
   if(!selection.sku.trim())return selection.selected[0]||null;
   if(!selection.preview)await controller.prepare();
   const current=controller.getState();
   return current.contextId===selection.contextId&&current.sku===selection.sku&&
    current.identityKind===selection.identityKind ? current.preview : null;
  },
  setSku:sku=>controller?.setSku(sku),
  setOrderItems(items=[]){orderItems=items;renderOptions(controller?.getState().identityKind||'internal_sku');},
  isActive:()=>controller?.isActive()||false,appendToFormData:fd=>controller?.appendToFormData(fd)};
 if(typeof module!=='undefined'&&module.exports)module.exports=api;else global.ManualAttachments=api;
})(typeof window!=='undefined'?window:globalThis);
