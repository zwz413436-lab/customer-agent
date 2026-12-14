(function(global){
 'use strict';
 const orderItems=typeof module!=='undefined'&&module.exports?require('./order-items'):global.OrderItems;
 const replyFormat=typeof module!=='undefined'&&module.exports?require('./reply-format'):global.ReplyFormat;
 const imageViewer=typeof module!=='undefined'&&module.exports?require('./image-viewer'):global.ImageViewer;
 const deliveryStage='已批准，待发送';
 const deliveryReason='当前步骤已通过人工审核，等待实际发送给客户；发送后等待客户反馈';
 const labels={awaiting_order:'等待订单号',clarifying_product:'待确认商品',clarifying_issue:'待补充问题',troubleshooting:'排障中',manual_review:'人工审核',evaluating_measures:'判断处理措施',resolved:'故障已解决',knowledge_reply:'知识咨询',order_status:'订单查询',verifying_replacement_fulfillment:'核对补发履约'};
 Object.assign(labels,{verifying_return_order:'核实退换货订单',verifying_return_policy:'核实退换货政策',
  marketing_closed:'已关闭',marketing_review:'营销分类待人工确认',marketing_no_action:'无后续操作',
  awaiting_return_choice:'等待客户选择退换货方案',return_not_continued:'客户选择不继续退换货',
  awaiting_return_address:'等待客户提供退换货地址',return_address_received:'已收到地址，核对履约状态'});
 const purposeLabels={purchase:'购买咨询',product_question:'产品使用咨询',troubleshooting:'故障排查',warranty:'保修咨询',return_refund:'退换货或退款',order_shipping:'订单与物流',unclear:'诉求待确认'};
 const intentLabels={A:'产品咨询',B:'订单状态查询',C:'产品故障',F:'缺少订单号'};
 const reviewReasons={citation_requires_review:'引用校验未通过或尚需核实，请对照来源审核回复',classification_error:'模型分类调用失败，请人工确认诉求和故障类型',classification_invalid:'模型分类字段未通过校验',knowledge_unavailable:'未取得可用知识依据',knowledge_missing_or_version_changed:'排障知识缺失或版本已变化',initial_check_requires_review:'初步排查已结束，后续步骤需要人工确认',reply_model_failed:'回复模型调用失败',policy_evaluator_not_connected:'后续处理措施尚需人工判断',sandbox_outbound_disabled:'测试环境关闭了外部操作，需要人工接管',step_ready:'已找到适用的排障步骤',awaiting_step_feedback:'等待客户反馈当前步骤结果'};
 labels.no_reply='无需回复';
 reviewReasons.replacement_thanks_no_reply='客户仅致谢，本轮无需回复，继续跟进原补发安排。';
 reviewReasons.fault_order_product_review='已提供订单号，待人工核对故障商品';
 reviewReasons.review_required='人工核对客户报告和已有资料，确认后续处理';
 reviewReasons.dimming_evidence_incomplete='调光能力或适用商品的资料不完整，需逐一核实后回复';
 reviewReasons.source_measures_draft_requires_review='已按汇总表处理办法生成草稿，请核对适用条件和步骤后发送';
 reviewReasons.source_measures_generation_failed='已找到原处理办法，但草稿生成或原文校验失败，需要人工编辑';
 reviewReasons.missing_part_policy_review='缺少配件免排障；已关联原处理办法，待核实保修与处理资格';
 reviewReasons.parts_resend_review='已识别在保商品缺件。请核对配件、库存和补发状态后处理。';
 reviewReasons.in_warranty_replacement_sku_review='订单内商品均在保，具体补发 SKU 待人工确认。';
 reviewReasons.replacement_plan_pending_review='请核对资料和内部换货方案。';
 reviewReasons.pond_light_compatibility_from_listing='已引用第三代双只装池塘灯的产品档案，核对电压兼容性和包装内容。';
 reviewReasons.original_question_missing='客户反馈上一封回复没答到原问题，同一会话未找到原信。';
 reviewReasons.verified_rgbw_definition='资料已核实 RGB 与 RGBW 的定义，可以直接回答。';
 const deadlineReason='本轮 Agent 运行超时，未完成核验，转入人工审核。';
 reviewReasons.marketing_closed='已识别为营销意图，无需回复。';
 reviewReasons.marketing_no_action='未满足自动关单条件，本次未执行后续操作。';
 reviewReasons.marketing_review='自动关单已暂停，请人工确认是否存在客户诉求。';
 reviewReasons.deadline_exceeded=deadlineReason;
 const returnRouting={
  awaiting_order:['尚未取得订单号，需要先确认购买记录。','向客户索取订单号。'],
  verifying_return_order:['已收到订单号，购买记录尚未核实。','用已有订单号重新查单。'],
  clarifying_product:['已进入商品确认，当前信息无法唯一确定故障商品。','请客户确认故障商品和实际受影响数量。'],
  verifying_return_policy:['已确认订单和商品，正在核对适用的退换货条件。','核对保修、故障数量和已有退款或补发记录，再确认适用方案。'],
  awaiting_return_choice:['已给出可选方案，需要等待客户选择。','等客户选择方案，再确认履约所需信息。'],
  return_not_continued:['客户已选择不继续本次退换货。','记录客户的选择。'],
  awaiting_return_address:['客户已选择补发，仍需确认收件地址。','先检查会话是否已有地址，仅补问缺失信息。'],
  return_address_received:['已取得收件地址，需要核对补发履约状态。','先核对已有补发单和运单，确认需要补发时再确定数量和渠道。']
 };
 function routeGuidance(card){
  if(card?.route_reason==='deadline_exceeded'){
   return [deadlineReason,'重新运行 Agent，或人工核对订单和故障商品；未核实前先暂缓退款或补发。'];
  }
  const followup=card?.diagnostic_followup;
  if(followup?.kind!=='standard_return_intake')return [];
  if(followup.customer_choice==='return'&&card.stage==='awaiting_return_address'){
   return ['已进入退货办理，等待客户确认取件资料。','核对已有地址和实际退货数量。'];
  }
  if(followup.customer_choice==='return'&&card.stage==='return_address_received'){
   return ['已收到取件地址，继续办理退货。','核对退货数量和办理状态，使用已确认的寄回指引。'];
  }
  if(card.route_reason==='detached_light_lead_replacement'&&Object.hasOwn(returnRouting,card.stage)){
   const [orderReason,action]=returnRouting[card.stage];
   return ['客户报告灯具本体引线脱出并要求补发。'+orderReason,action];
  }
  if(card.stage==='verifying_return_policy'&&followup.lv018?.fulfillment==='unverified'){
   return ['已匹配 LV-018，历史邮件有补发沟通，实际履约状态待核实。','先核对补发单、运单或客户收货反馈。'];
  }
  return Object.hasOwn(returnRouting,card.stage)?returnRouting[card.stage]:[];
 }
 function nextActionView(card){
  if(card?.stale||card?.requires_regeneration)return {source:'',items:[]};
  const saved=Array.isArray(card?.suggested_actions_zh)?
   card.suggested_actions_zh.filter(action=>typeof action==='string'&&action.trim()):[];
  if(saved.length)return {source:'agent',items:saved};
  const [,fallback]=routeGuidance(card);
  return fallback?{source:'route',items:[fallback]}:{source:'',items:[]};
 }
 Object.assign(reviewReasons,{
  manual_prepurchase_confirm_model:'客户在购买前咨询引线和接头，需确认看中的套装后核对兼容配件。',
  sensor_fault_check_first:'客户报告传感器失效，先核实商品并排查灯具的触发表现，再判断是否需要补发。',
  single_zone_fault_check_first:'客户只报告一个区域不亮，先按单区故障排查，并沿用已做的测试。',
  bulb_fault_check_first:'客户报告灯泡不工作，先排查具体表现，再核实灯具是否支持单独更换灯泡。',
  connector_purchase_needs_identity:'客户自行遗失接线器螺帽，需确认接线器型号后核对兼容配件。',
  connector_purchase_ambiguous:'目录有多个配件候选，需确认接线器型号。',
  connector_purchase_needs_version:'已识别接线器，需核实适用版本。',
  connector_purchase_connector_caps_unverified:'已识别接线器型号，螺帽或整套接线器的兼容性待核实。',
  connector_purchase_ready:'目录已核实兼容配件和在售链接。',
  connector_purchase_unavailable:'目录已定位配件，在售状态待核实。',
  connector_purchase_missing_link:'目录已定位配件，购买链接待核实。',
  connector_purchase_missing_pack:'目录已定位配件，包装数量待核实。',
  connector_purchase_needs_quantity:'需确认购买数量后核对对应包装。',
  connector_purchase_catalog_error:'本次未取得可用的配件目录信息，需核实兼容配件和购买链接。',
  transformer_power_check_first:'客户已说明变压器无法启动且指示灯不亮，先排查供电情况。',
  confirm_fault_after_light_comparison:'客户已在同位置、同接头换灯对比，新灯正常。需确认原灯是否仍有故障。',
  fault_resolved_after_light_comparison:'客户已确认原灯恢复正常，本次排障结束。',
  replacement_received_working:'客户确认换件已收到且工作正常，可结案。',
  replacement_progress:'核对同一订单的补发记录及运单。未确认的物流信息待核实。',
  replacement_shipping_details_received:'已收到客户提供的补发收件资料，沿用上封安排。',
  wrong_replacement_photos_received:'错货照片已收到，先人工核对附件，再判断是否缺少资料。',
  general_product_question:'客户咨询产品使用或规格。',
  public_product_request:'客户咨询产品选购或适用性。',
  general_public_knowledge:'可用公开产品知识回答客户。',
  case_step_requires_review:'当前一步草稿等待人工批准；后续步骤尚未放行',
  breaker_template_unavailable:'未能核验对应SKU的跳闸模板，等待人工确认来源',
  builtin_single_light_still_trips:'外部线路已隔离但单灯仍跳闸；停止测试，核查变压器和测试灯具，不能归因于已断开的线材',
  builtin_external_wiring_review:'单灯测试未跳闸，原系统尚未确认修复；下一步外部线材、接头隔离检查需人工复核',
  builtin_test_result_requires_review:'单灯测试结果或接线状态不足以判断，不能记为故障已解决',
  case_source_changed:'当前步骤的来源版本或SKU范围已变化，需要重新复核',
  case_hard_hold:'安全、影像检查或人工接管尚未处理，等待人工复核',
  case_edited_instruction_requires_review:'人工修改了步骤内容，需重新核对步骤与反馈的对应关系',
  case_unrequested_action_requires_review:'客户报告已操作，但没有对应成功投递记录，需人工确认后继续',
  source_step_requires_human_review:'当前环节需要人工判断故障原因',
  non_fault_return_policy_unverified:'非故障退货政策待核实，需人工确认购买渠道和适用条件。',
  case_steps_exhausted_requires_review:'当前已核对步骤结束，后续处理需要人工判断',
  customer_media_requires_review:'客户声明已提供影像，等待人工确认附件并检查内容'
 });
 function templatePair(e){
  if(!/模板|模版|template/i.test((e.document_title||e.doc_id||'')+' '+(e.source_type||'')))return null;
  const text=e.supported_quote||e.text||'';
  // Extract only one explicitly marked Q/A pair. Never infer a question from answer text.
  const pairs=[...text.matchAll(/(?:\*\*)?(?:问|Question|Q)[：:]\s*(?:\*\*)?\s*([^\n]+)\s*\n+\s*(?:\*\*)?(?:答|Answer|A)[：:]\s*(?:\*\*)?\s*([\s\S]*?)(?=\n\s*(?:<!--|#{1,3}\s|(?:\*\*)?(?:问|Question|Q)[：:])|$)/gi)];
  return pairs.length===1?{question:pairs[0][1].trim(),answer:pairs[0][2].trim()}:{question:'原问题未保留，需查看来源文档',answer:'未能唯一提取模板原答，请查看下方召回原文'};
 }
 function normalizeGreeting(text){
  return text.replace(/^Dear[ \t]+[^,\r\n，:：]+[,，:：]/i,'Dear Customer,');
 }
 function draftText(suggestion){
  return normalizeGreeting(replyFormat.splitReply(suggestion.editor_text||suggestion.payload||'').text);
 }
 function manualKnowledgeLabels(card){
  if(card?.stale||card?.requires_regeneration)return [];
  const manual=card?.manual_reply||{};
  const sources=(manual.sources||[]).filter(source=>source.filename);
  const citedFiles=new Set(sources.map(source=>source.filename));
  const references=sources.map(source=>{
   const end=source.page_end&&source.page_end!==source.page_start?'–'+source.page_end:'';
   const pages=source.page_start?'第 '+source.page_start+end+' 页':'';
   return [source.filename,source.section_title,pages].filter(Boolean).join(' · ');
  });
  for(const file of manual.attachment_files||[]){
   if(file.filename&&!citedFiles.has(file.filename)){
    references.push(file.filename+' · 整份说明书'+(file.page_count?'（'+file.page_count+' 页）':''));
   }
  }
  return [...new Set(references)];
 }
 function knowledgeSourceCount(card){return (card?.evidence?.length||0)+manualKnowledgeLabels(card).length;}
 function stageLabel(card){
  if(card?.stage==='clarifying_issue'&&card.route_reason==='original_question_missing')return '待补充原问题';
  const label=card?.stage==='awaiting_delivery'?deliveryStage:labels[card?.stage]||'';
  const followup=card?.diagnostic_followup;
  if(label&&card?.route_reason==='detached_light_lead_replacement'&&followup?.step===1)return '补发第 1 步 · '+label;
  return label&&followup?.kind==='standard_return_intake'&&[1,2,3,4].includes(followup.step)
   ?'第 '+followup.step+' 步 · '+label:label;
 }
 function viewModel(card,expectedSuggestionId){const images=card.image_orders||[];
  const imageStatus=images.some(b=>b.status==='needs_review')?'图片订单待人工核对':images.some(b=>b.status==='pending')?'图片订单识别、核验中':images.some(b=>b.status==='verified')?'图片订单已核验':images.some(b=>b.status==='body_fallback')?'图片未发现订单号，使用正文订单号':images.some(b=>b.status==='context_fallback')?'图片未发现订单号，按邮件上下文处理':'';
  return {canReview:!!card.suggestion_id&&!card.stale&&!card.image_order_hold&&(!expectedSuggestionId||Number(expectedSuggestionId)===Number(card.suggestion_id)),
  title:stageLabel(card)||card.stage||'暂无工单',
  parentCategory:card.taxonomy?.parent?.label?card.taxonomy.parent.label+'（'+card.taxonomy.parent.code+'）':'未匹配'+(card.taxonomy?.parent?.code?'（'+card.taxonomy.parent.code+'）':''),
  childCategory:card.taxonomy?.child?.label?card.taxonomy.child.label+'（'+card.taxonomy.child.code+'）':'未匹配'+(card.taxonomy?.child?.code?'（'+card.taxonomy.child.code+'）':''),
  skuStatus:card.identity?.sku?.present?'已识别：'+card.identity.sku.value:(card.order_items||[]).some(i=>i.sku)?'已取得订单商品SKU；当前处理商品待确认':'缺失，待确认',
  orderStatus:imageStatus||(card.manual_reply?.status&&!card.identity?.order?.present?'本次说明书咨询无需订单':card.order_required===false?(card.identity?.order?.present?'历史订单：'+card.identity.order.values.join('、')+'；未作为本次购买依据':'本次购买咨询无需订单'):(card.identity?.order?.present?'已识别：'+card.identity.order.values.join('、'):'缺失，待补充')),
  reviewReason:(card.route_reason==='approved_step_awaiting_delivery'?deliveryReason:reviewReasons[card.route_reason])||card.route_reason||'未记录具体原因',currentAnswer:normalizeGreeting(card.draft||''),
  sources:(card.evidence||[]).map((e,i)=>({title:e.document_title||e.doc_id||'未命名来源',
   text:e.supported_quote||e.text||'',version:e.version||'未知',locator:JSON.stringify(e.locator||{}),
   scope:e.scope_status||'未核实',valid:e.current_version_valid,number:i+1,template:templatePair(e),
   freshnessLabel:e.freshness_status==='retrieved_snapshot_unverified'?'目录索引快照，当前版本未核验':''}))};}
 function render(root,card,onAction,expectedSuggestionId,evidenceRoot=root,imageReviewRoot=null){
  if(imageReviewRoot)renderImageReview(imageReviewRoot,card,onAction);
  const doc=root.ownerDocument,previous=root.querySelector('[name="reviewed_by"]');
  const actor=previous?previous.value:'';root.replaceChildren();
  const make=(tag,text,css)=>{const el=doc.createElement(tag);if(text!==undefined)el.textContent=text;if(css)el.className=css;return el;};
  const view=viewModel(card,expectedSuggestionId);
  const compact=evidenceRoot!==root;
  const internal=compact?make('details',undefined,'review-internal-details'):root;
  if(compact)internal.appendChild(make('summary','Agent 内部详情'));
  if(!card.pending_replacement_plan?.plan_only)root.appendChild(make('h3','售后工单 · '+view.title,'font-semibold text-sm'));
  if(card.pending_replacement_plan){
   const plan=card.pending_replacement_plan;
   const basis=plan.quantity_basis;
   root.appendChild(make('h4',(plan.plan_only?'待审核更换方案':'待审核补发方案')+(plan.id?' #'+plan.id:''),'font-semibold text-xs mt-2'));
   const action=plan.plan_only?'更换':'补发';
   root.appendChild(make('p',action+'商品：'+(plan.product_name||'待核对')+' · SKU：'+(plan.sku||'待核对'),'text-xs'));
   const quantity=plan.quantity==null?'待客服确认':plan.quantity+(basis?.unit||'');
   if(plan.split_pack){
    root.appendChild(make('p','包装规格：'+plan.units_per_pack+' 支/包','text-xs'));
    root.appendChild(make('p','客户缺 '+plan.missing_quantity+' 支，拟拆包补发 '+plan.quantity+' 支，待人工确认。','text-xs'));
   }else{
    root.appendChild(make('p',action+'数量：'+quantity+(plan.plan_only?'':' · 保修：'+(plan.warranty_status==='in_warranty'?'保修期内':plan.warranty_status||'待核对')),'text-xs'));
   }
   if(plan.basis)root.appendChild(make('p','依据：'+plan.basis,'text-xs'));
   if(plan.order_sku)root.appendChild(make('p','订单商品 SKU：'+plan.order_sku,'text-xs'));
   if(basis?.source==='product_issue_summary'){
    const location=[basis.locator?.sheet,basis.locator?.row?'第 '+basis.locator.row+' 行':''].filter(Boolean);
    root.appendChild(make('p','数量依据：《产品问题汇总表》 · '+[...location,basis.measure].filter(Boolean).join(' · '),'text-xs'));
   }else if(basis && plan.plan_only){
    root.appendChild(make('p','数量依据：《'+basis.source_file+'》第 '+basis.source_page+' 页 · '+basis.pack_count+' 套 × 每套 '+basis.units_per_pack+' 盏 · '+basis.affected+' ÷ '+basis.ordered+' = '+(100*basis.affected/basis.ordered)+'%'+
     (basis.requires_evidence_review?'，先核对材料':'，按受影响数量更换'),'text-xs'));
   }else if(basis){
    const rule=basis.requires_evidence_review?'损坏超过订单数量的 50%，先核对原因和照片或视频':'损坏不超过订单数量的 50%，按损坏数量补发';
    root.appendChild(make('p','数量依据：《'+basis.source_file+'》第 '+basis.source_page+' 页 · 订单 '+basis.ordered+' 件 · 损坏 '+basis.affected+' 件 · '+rule,'text-xs'));
   }
   if(plan.plan_only){
    root.appendChild(make('p','待人工确认更换数量及单盏发货 SKU。','text-xs'));
    return;
   }
   root.appendChild(make('p','核对补发商品、数量、收件信息和是否已有补发记录，审核确认后再安排发货。','text-xs'));
  }
  if(card.draft_metadata)internal.appendChild(make('p',card.draft_metadata,'text-sm font-medium text-blue-700 whitespace-pre-wrap'));
  const analysis=card.internal_analysis||{};
  const fields={summary_zh:'内部摘要',issue_type_zh:'问题类型',customer_emotion_zh:'客户情绪',order_context_zh:'订单核实',product_context_zh:'商品归属',knowledge_basis_zh:'知识依据'};
  for(const [key,label] of Object.entries(fields))if(typeof analysis[key]==='string'&&analysis[key])internal.appendChild(make('p',label+'：'+analysis[key],'text-xs'));
  if(analysis.risk_level)root.appendChild(make('p','内部风险：'+(analysis.risk_level==='high'?'高风险，需人工核查':'常规')+(Array.isArray(analysis.risk_reasons_zh)&&analysis.risk_reasons_zh.length?'；'+analysis.risk_reasons_zh.join('；'):''),'text-xs text-amber-700'));
  if(Array.isArray(analysis.unverified_facts_zh)&&analysis.unverified_facts_zh.length)root.appendChild(make('p','待核实：'+analysis.unverified_facts_zh.join('；'),'text-xs text-amber-700'));
  if(!compact&&Array.isArray(card.suggested_actions_zh)&&card.suggested_actions_zh.length)root.appendChild(make('p','建议动作（未执行）：'+card.suggested_actions_zh.join('；'),'text-xs'));
  if(!compact&&(card.customer_images||[]).length){
   root.appendChild(make('h4','客户图片（点击放大）','font-semibold text-xs mt-2'));
   const photos=make('div');photos.style.display='flex';photos.style.flexWrap='wrap';photos.style.gap='8px';
   for(const attachment of card.customer_images){const img=make('img');img.src='/api/attachments/'+attachment.id+'?preview=1';img.alt=attachment.filename||'客户图片';img.style.width='96px';img.style.height='80px';img.style.objectFit='contain';photos.appendChild(img);imageViewer.bind(img);}
   root.appendChild(photos);
  }
  if((card.order_items||[]).length||(card.order_item_sync||[]).length){
   root.appendChild(make('h4','订单商品明细（当前处理商品需单独确认）','font-semibold text-xs mt-2'));
   const list=make('div');root.appendChild(list);
   orderItems.render(list,card.order_items||[],card.order_item_sync||[]);
  }
  if(card.measures_context?.record_id){
   const context=make('details');
   context.appendChild(make('summary',card.measures_context.mode==='shadow'?'退换退款试算（仅内部）':'后续处理上下文（仅内部）'));
   context.appendChild(make('pre',JSON.stringify(card.measures_context,null,2),'whitespace-pre-wrap break-words text-xs'));
   internal.appendChild(context);
  }
  if(!card.suggestion_id){
   if(card.status==='internal_review')root.appendChild(make('p','转人工原因：'+view.reviewReason));
   else if((card.image_orders||[]).length){
    root.appendChild(make('p',view.orderStatus));
    const name=make('input');name.name='reviewed_by';name.value=actor;name.placeholder='审核人';name.maxLength=100;
    if(!imageReviewRoot&&card.image_orders.some(b=>['pending','needs_review','verified'].includes(b.status)))root.appendChild(name);
    if(!imageReviewRoot)renderImageOrders(root,card,name,make,onAction);
   }else root.appendChild(make('p','运行 Agent 后展示阶段、证据和审核操作。'));
   if(compact&&internal.children.length>1)root.appendChild(internal);
   return;
  }
  if(card.stale)root.appendChild(make('p','已有新来信，当前草稿需要重新运行后审核。','text-red-600'));
  if(card.requires_regeneration)root.appendChild(make('p','处理事项或订单依据已变化，请重新运行 Agent 生成对应草稿后批准。','text-amber-700'));
  const manual=card.manual_reply||{};
  if(manual.status){
   root.appendChild(make('h4','说明书处理','font-semibold text-xs mt-2'));
   if(manual.status==='confirm_model')root.appendChild(make('p','待确认型号'+(manual.candidate_skus?.length?' · '+manual.candidate_skus.join('、'):''),'text-xs'));
   if(manual.attachment_sku)root.appendChild(make('p','附件仅供预览 · '+manual.attachment_sku,'text-xs'));
   for(const source of manual.sources||[])root.appendChild(make('p',[source.filename,source.section_title,'第 '+source.page_start+'–'+source.page_end+' 页'].filter(Boolean).join(' · '),'text-xs'));
  }
  if(expectedSuggestionId&&Number(expectedSuggestionId)!==Number(card.suggestion_id))root.appendChild(make('p','编辑器与工单草稿不同，请重新加载 Agent 草稿。','text-red-600'));
  if(card.product)root.appendChild(make('p','商品：'+(card.product.sku||'SKU待确认')+' · '+(card.product.product_name||card.product.name||'')));
  root.appendChild(make('p','故障父类：'+view.parentCategory+'；子类：'+view.childCategory));
  if(!(card.order_items||[]).length)root.appendChild(make('p','SKU：'+view.skuStatus+'；订单号：'+view.orderStatus+'（识别到不等于订单已核验）'));
  const reasonLabel=card.stage==='manual_review'?'待复核原因：':'处理依据：';
  const reasonText=compact&&view.reviewReason===card.route_reason&&/^[a-z0-9_]+$/i.test(view.reviewReason)?
   '请核对当前来信、订单和知识来源。':view.reviewReason;
  root.appendChild(make('p',reasonLabel+reasonText));
  if(card.citation_check?.status)root.appendChild(make('p','引用检查：'+({internal_only:'来源仅保留在内部工单，客户邮件不含引用编号',missing:'回复未附引用编号',invalid:'存在无效引用编号',ok:'引用编号校验通过（仍需核对内容）'}[card.citation_check.status]||card.citation_check.status)+'；无效编号：'+((card.citation_check.invalid_numbers||[]).join('、')||'无')));
  if(card.classification?.errors?.length)internal.appendChild(make('p','分类校验详情：'+card.classification.errors.join('、')));
  if(card.classification?.warnings?.length)root.appendChild(make('p','分类校验提示（已保留可验证的故障信息）：'+card.classification.warnings.join('、'),'text-amber-700'));
  const warranty='保修状态：'+({in_warranty:'保内',out_of_warranty:'已过保',unknown:'待核实'}[card.warranty?.status]||card.warranty?.status||'待核实');
  if(compact){
   root.appendChild(make('p',warranty));
   if(card.route_reason)internal.appendChild(make('p','路由原因：'+card.route_reason));
  }else root.appendChild(make('p','路由原因：'+(card.route_reason||'无')+'；'+warranty));
  if(card.missing_slots?.length)root.appendChild(make('p','待追问：'+card.missing_slots.join('、'),'text-amber-700'));
  root.appendChild(make('h4','产品问题汇总匹配'));
  for(const match of card.issue_matches||[]){
   const section=make('details');section.open=!!match.is_current;
   section.appendChild(make('summary',(match.is_current?'当前事项 · ':'事项 · ')+match.sku+' · '+match.issue_type+' · '+({matched:'已绑定（语义待核对）',inactive:'原记录已停用',scope_mismatch:'SKU不适用',scope_unverified:'SKU范围待核实',missing_reference:'原记录版本缺失'}[match.status]||match.status)));
   section.appendChild(make('p','记录：'+match.record_id+'；版本：'+match.record_version));
   section.appendChild(make('pre','客户原问题：\n'+(match.customer_text||'未保留对应来信原文'),'whitespace-pre-wrap break-words'));
   section.appendChild(make('p','已保存的问题摘要：'+(match.customer_summary||'无')));
   section.appendChild(make('pre','汇总表原问题：\n'+(match.original_question||'未保留问题详情'),'whitespace-pre-wrap break-words'));
   section.appendChild(make('p','来源：'+match.source.file+'；原 sheet：'+(match.source.sheet||'未知')+'；原行号：'+(match.source.row||'未知')));
   section.appendChild(make('p','匹配依据：'+match.basis));
   if(match.taxonomy.status==='mapped'){
    section.appendChild(make('p','来源问题对应父类：'+match.taxonomy.parent.label+'；子类：'+match.taxonomy.child.label));
    if(match.taxonomy.consistency==='different')section.appendChild(make('p','分类不一致：当前分类与该汇总问题对应的分类不同，请复核；系统未自动覆盖分类。','text-amber-700'));
   }else section.appendChild(make('p','尚未建立唯一可靠的父子类映射，请复核。','text-amber-700'));
   section.appendChild(make('p','问题原文审核状态：'+match.review_status+'；记录匹配不代表处理措施已获批准。'));
   root.appendChild(section);
  }
  for(const request of card.unmatched_requests||[])root.appendChild(make('p','尚未成功绑定的问题：'+request.description+'；SKU：'+(request.sku||'缺失')+'；模型建议记录：'+(request.record_id||'无')+'（不是有效匹配）','text-amber-700'));
  if(!(card.issue_matches||[]).length&&!(card.unmatched_requests||[]).length)root.appendChild(make('p','当前没有已保存的产品故障问题匹配记录。'));
  const progress=make('details');progress.appendChild(make('summary','事项与排障进度（'+(card.issues||[]).length+'项）'));
  for(const issue of card.issues||[]){progress.appendChild(make('p',(issue.is_current?'当前 · ':'待处理 · ')+issue.record_id+' · '+issue.status));
   for(const step of (card.steps||[]).filter(s=>s.issue_id===issue.id))progress.appendChild(make('p',step.step_id+'：'+step.status+' · '+step.instruction,'pl-3 text-gray-600'));}
  root.appendChild(progress);
  for(const source of view.sources){const item=make('details');item.appendChild(make('summary','['+source.number+'] '+source.title));
   if(source.template){item.open=!compact;item.appendChild(make('p','模板原问题：'+source.template.question));item.appendChild(make('pre','模板原答：\n'+source.template.answer,'whitespace-pre-wrap break-words'));item.appendChild(make('pre','本次回答（当前保存的草稿）：\n'+view.currentAnswer,'whitespace-pre-wrap break-words'));}
   item.appendChild(make('p','版本：'+source.version+(compact?'':'；位置：'+source.locator)+'；适用性：'+source.scope+(source.valid===false?'；已失效':'')+(source.freshnessLabel?'；'+source.freshnessLabel:''),'text-gray-600'));
   item.appendChild(make('pre',source.text,'whitespace-pre-wrap break-words text-xs bg-white p-2'));
   if(compact&&source.locator!=='{}'){
    const location=make('details');location.appendChild(make('summary','技术定位'));
    location.appendChild(make('pre',source.locator,'whitespace-pre-wrap break-words text-xs'));item.appendChild(location);
   }
   evidenceRoot.appendChild(item);}
  for(const label of manualKnowledgeLabels(card))evidenceRoot.appendChild(make('p',label));
  if(!knowledgeSourceCount(card)&&evidenceRoot===root)root.appendChild(make('p','本草稿没有知识引用；请检查其是否仅为追问或人工兜底。','text-gray-500'));
  root.appendChild(make('p','审核仅记录人工决定，不发送邮件。当前操作者身份为本地填写，不能用作生产资金审批。','text-gray-500'));
  const name=make('input');name.name='reviewed_by';name.value=actor;name.placeholder='审核人';name.maxLength=100;name.className='border rounded p-1 w-full';root.appendChild(name);
  if(!imageReviewRoot)renderImageOrders(root,card,name,make,onAction);
  const reason=make('textarea');reason.name='review_reason';reason.placeholder='审核/接管理由；确认步骤时填写客户反馈及依据';reason.className='border rounded p-1 w-full';root.appendChild(reason);
  const select=make('select');select.name='step_id';select.className='border rounded p-1 w-full';
  const current=(card.issues||[]).find(i=>i.is_current);
  for(const step of (card.steps||[]).filter(s=>s.issue_id===current?.id)){const option=make('option',step.step_id+' · '+step.status);option.value=step.step_id;select.appendChild(option);}
  if(select.options.length)root.appendChild(select);
  const issueSelect=make('select');issueSelect.name='issue_id';issueSelect.className='border rounded p-1 w-full';
  for(const issue of (card.issues||[]).filter(i=>!['closed','resolved'].includes(i.status))){const option=make('option',(issue.sku||'')+' · '+(issue.order_id||'')+' · '+issue.record_id);option.value=issue.id;option.selected=!!issue.is_current;issueSelect.appendChild(option);}
  if(issueSelect.options.length)root.appendChild(issueSelect);
  const actions=make('div',undefined,'flex flex-wrap gap-2 mt-2');
  for(const [action,label] of [['approve','批准草稿'],['reject','退回'],['takeover','人工接管'],['select_issue','切换处理事项'],['close_issue','关闭当前事项'],['confirm_step','核实步骤完成']]){
   const button=make('button',label,'border rounded px-2 py-1 bg-white hover:bg-blue-50');button.type='button';button.disabled=!view.canReview;
   if(action==='approve'&&card.requires_regeneration)button.disabled=true;
   if(action==='select_issue'&&!issueSelect.options.length)button.disabled=true;
   button.addEventListener('click',()=>onAction({action,reviewed_by:name.value,reason:reason.value,step_id:select.value,issue_id:issueSelect.value}));actions.appendChild(button);}
  root.appendChild(actions);
  if(compact&&internal.children.length>1)root.appendChild(internal);
  if(card.review)root.appendChild(make('p','最近审核：'+card.review.reviewed_by+' · '+card.review.action+' · '+card.review.reason));
 }
 function renderImageReview(root,card,onAction){
  root.replaceChildren();
  const batches=(card?.image_orders||[]).filter(batch=>batch.status==='needs_review');
  root.hidden=!batches.length;
  if(root.hidden)return;
  const make=(tag,text,css)=>{const el=root.ownerDocument.createElement(tag);if(text!==undefined)el.textContent=text;if(css)el.className=css;return el;};
  root.appendChild(make('h3','图片订单待确认','font-semibold text-sm'));
  // Record the manual UI origin without asking for an operator name.
  renderImageOrders(root,{...card,image_orders:batches},{value:'manual-image-order-ui'},make,onAction,true);
 }
 function renderImageOrders(root,card,actor,make,onAction,minimal=false){
  const reasons={text_order_conflict:'图片与正文或已关联订单不一致',multiple_orders:'出现多个订单，请确认当前订单',context_changed:'收到新邮件或人工选择已变化',body_order_available:'图片中未提取到订单号，继续使用正文信息核验',no_order_candidate:'图片中未提取到订单号，继续按邮件上下文判断',low_confidence:'OCR置信度低于0.8，请人工确认订单号',threshold_uncalibrated:'识别阈值尚未验收',buyer_identity_conflict:'订单买家信息存在冲突',not_found:'订单未查到',attachment_save_failed:'图片保存失败',ocr_timeout:'图片识别超时',image_content_changed:'图片文件已变化'};
  for(const batch of card.image_orders||[]){
   const verified=batch.status==='verified';
   const section=make(minimal?'div':'details');section.open=batch.status==='needs_review'||verified;
   if(!minimal)section.appendChild(make('summary','图片订单：'+({pending:'识别、核验中',verified:'已核验',needs_review:'待人工核对',ignored:'已忽略',body_fallback:'使用正文订单号',context_fallback:'按邮件上下文处理'}[batch.status]||batch.status)));
   if(!minimal&&batch.reason)section.appendChild(make('p',reasons[batch.reason]||'处理未完成，请核对原图和订单来源'));
   const choices=[];
   for(const task of batch.tasks||[]){
    const evidence=make(minimal?'div':'details');evidence.open=batch.status==='needs_review';if(!minimal)evidence.appendChild(make('summary','查看图片及识别证据'));
    if(task.attachment_id){
     const image=make('img');image.src='/api/attachments/'+task.attachment_id+'?preview=1';image.alt='客户提供的订单图片（点击放大）';image.style.maxWidth='100%';image.style.maxHeight='360px';image.style.objectFit='contain';evidence.appendChild(image);imageViewer.bind(image);
    }
    for(const c of task.result?.candidates||[]){
     if(minimal){choices.push(c.order_id);continue;}
     if(c.correction)evidence.appendChild(make('p','原读数：'+c.correction.original_order_id+'；区域复读：'+c.order_id));
     choices.push(c.order_id);evidence.appendChild(make('p',c.order_id+' · '+({verified:'订单核验通过',not_found:'未查到订单',conflict:'存在冲突',needs_review:'待核对'}[c.verification_status]||'待核验')));
     const selected=(c.boxes||[]).map(i=>task.result?.boxes?.[i]).filter(Boolean);
     evidence.appendChild(make('pre',selected.map(b=>b.text+' · '+JSON.stringify(b.box)).join('\n'),'whitespace-pre-wrap text-xs'));
    }
    section.appendChild(evidence);
   }
   if(batch.status==='needs_review'||batch.status==='pending'||verified){
    const order=make('input');order.placeholder='确认或修正订单号';order.value=!verified&&[...new Set(choices)].length===1?choices[0]:'';order.className='border rounded p-1 w-full';section.appendChild(order);
    const feedback=make('p',undefined,'text-sm font-medium text-blue-700 whitespace-pre-wrap');feedback.setAttribute('role','status');feedback.setAttribute('aria-live','polite');section.appendChild(feedback);
    for(const [action,label] of [['confirm','确认识别订单'],['correct','使用修正订单'],['ignore','忽略这些图片订单']]){
     if(minimal&&action==='confirm')continue;
     if(verified&&action!=='correct')continue;
     const button=make('button',label,'border rounded px-2 py-1');button.type='button';
     button.onclick=async()=>{
      if(!actor.value.trim()){feedback.textContent='请先填写上方审核人，再使用修正订单。';actor.focus();actor.scrollIntoView?.({block:'nearest'});return;}
      if(action!=='ignore'&&!order.value.trim()){feedback.textContent='请先填写需要核验的订单号。';order.focus();return;}
      for(const other of section.querySelectorAll('button'))other.disabled=true;
      feedback.textContent=action==='ignore'?'正在保存忽略结果…':'正在核验修正订单号，请稍候；核验通过后关联订单。';
      button.textContent=action==='ignore'?'保存中…':'正在核验…';
      let saved=false;
      try{
       const response=await global.fetch('/api/conversations/'+encodeURIComponent(card.conversation_id)+'/image-orders/resolve',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message_id:batch.message_id,version:batch.version,actor:actor.value.trim(),action,order_id:order.value.trim(),context_message_id:batch.context_message_id,context_revision:batch.context_revision})});
       const result=await response.json();
       if(!response.ok)throw Error(result.error);
       saved=true;feedback.textContent='订单处理结果已保存，正在刷新工单。';
       if(onAction)await onAction({action:'image_order_resolved',image_order:result});
      }catch(error){
       feedback.textContent=saved?'订单处理结果已保存，界面刷新未完成，请重新加载工单。':({version_changed:'状态已变化，请刷新后重试',review_context_changed:'新邮件或处理选择已变化，请刷新后核对',order_not_verified:'订单未通过核验，请检查订单号',invalid_order_candidate:'订单号格式不正确，请检查后重试',candidate_not_found:'请使用修正订单提交',newer_message_requires_review:'已有新邮件，请先核对最新来信',order_query_timeout:'订单查询超时，尚未关联订单，请稍后重试',image_order_verification_failed:'订单查询服务暂不可用，尚未关联订单，请稍后重试'}[error.message]||'处理失败，请检查连接后重试');
       if(!saved)for(const other of section.querySelectorAll('button'))other.disabled=false;
      }finally{button.textContent=label;}
     };section.appendChild(button);
    }
   }
   root.appendChild(section);
  }
 }
 function intentAssessment(card){
  const unknown={order:'待定',fault:'—',information:'—'};
  if(!card||card.stale||card.requires_regeneration)return unknown;
  const classification=card.classification||{};
  const {stage}=card;
  const purpose=classification.request_purpose;
  const orderRequired=stage==='awaiting_order'||stage==='order_status'||card.order_required===true||
   !!classification.order_request_guard||['warranty','return_refund','order_shipping'].includes(purpose);
  const orderNotRequired=card.order_required===false||
   (stage==='knowledge_reply'&&['purchase','product_question'].includes(purpose));
  const order=orderRequired?'需要':orderNotRequired?'不需要':'待定';
  const missingSlots=Array.isArray(card.missing_slots)?card.missing_slots:classification.missing_slots;
  const classificationUsable=!classification.status||classification.status==='ok';
  let fault='—';
  if(classificationUsable&&classification.issue_kind==='fault'&&Array.isArray(missingSlots)){
   fault=missingSlots.includes('issue_description')?'不完整':'完整';
  }else if(classificationUsable&&['other','non_fault_return','missing_part','wrong_item','compatibility_mismatch'].includes(classification.issue_kind)){
   fault='不适用';
  }

  const orderVerified=card.identity?.order?.verified===true||
   (stage==='order_status'&&card.identity?.order?.values?.length===1);
  const hasKnownFacts=orderVerified||card.identity?.sku?.present===true||fault==='完整';
  const hasBlocker=!!missingSlots?.length||card.image_order_hold||!classificationUsable||
   ['awaiting_order','clarifying_product','clarifying_issue','manual_review'].includes(stage)||
   (orderRequired&&!orderVerified);
  const canProceed=['knowledge_reply','order_status','troubleshooting','awaiting_delivery','resolved'].includes(stage);
  let information='—';
  if(hasBlocker)information=hasKnownFacts?'当前处理信息部分充分':'不充分';
  else if(canProceed)information='充分';
  else if(hasKnownFacts)information='当前处理信息部分充分';
  return {order,fault,information};
 }

 function intentRouteView(card){
  const assessment=intentAssessment(card);
  if(card?.stale||card?.requires_regeneration)return {empty:'识别结果已过期，请重新生成。',assessment};
  const issueType=card?.internal_analysis?.issue_type_zh;
  const request=card?.intent_summary?.trim()||(typeof issueType==='string'?issueType.trim():'')||
   purposeLabels[card?.classification?.request_purpose]||intentLabels[card?.intent]||'';
  const route=stageLabel(card);
  const confidence=card?.intent_confidence;
  const rawReason=card?.route_reason;
  const reason=routeGuidance(card)[0]||(rawReason==='approved_step_awaiting_delivery'?deliveryReason:
   Object.hasOwn(reviewReasons,rawReason)?reviewReasons[rawReason]:
    typeof rawReason==='string'&&/[\u3400-\u9fff]/.test(rawReason)?rawReason.trim():route?'本次运行未保存具体路由依据。':'');
  return {request,route,confidence:Number.isFinite(confidence)&&confidence>0&&confidence<=1?Math.round(confidence*100):null,
   reason,assessment,empty:request||route?'':'运行 Agent 后在这里查看识别结果。'};
 }
 function knowledgeEmptyText(card){
  if(card?.stale||card?.requires_regeneration)return '识别或草稿已过期，重新生成后可核对新的知识引用。';
  if(!card)return '暂无可显示的知识引用。';
  if(!card.suggestion_id)return '尚未生成 Agent 草稿。运行 Agent 后可查看引用的资料。';
  if(card.retrieval?.status==='failed')return '本次知识检索失败，未保存引用。可重新生成后查看。';
  if(card.retrieval?.status==='deadline_exceeded')return '本次知识检索超时，未保存引用。';
  if(card.retrieval?.status==='not_found')return '本次检索未找到匹配的知识资料。';
  if(card.retrieval?.status==='disabled')return '本次回复未启用知识检索。';
  return '本次回复没有保存知识引用。追问订单号等回复可能无需检索。';
 }
 const api={viewModel,render,renderImageReview,draftText,intentRouteView,nextActionView,knowledgeEmptyText,knowledgeSourceCount};if(typeof module!=='undefined'&&module.exports)module.exports=api;else global.ServiceWorkcard=api;
})(typeof window!=='undefined'?window:globalThis);
