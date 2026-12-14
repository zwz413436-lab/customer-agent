function selectReplyMessage(messageId) {
  if (!state.currentConvId || !confirmReviewDraftReplacement()) return;
  void openConversation(state.currentConvId, undefined, messageId);
}

const replyDraftFiles = new WeakMap();
let replyDraftContext = null;

function beginReplyDraft(conversationId, messageId) {
  const part = encodeURIComponent;
  replyDraftContext = messageId ? {
    path: '/api/conversations/' + part(conversationId) + '/messages/' + part(messageId) + '/reply-draft',
    version: 0,
    busy: true,
    restored: false,
    sourceFiles: new Map(),
    storedAttachmentIds: [],
  } : null;
  document.getElementById('btnSaveReplyDraft').disabled = true;
  const followUpNotice=document.getElementById('followUpNotice');
  const autosaveStatus=document.getElementById('replyDraftAutosaveStatus');
  if(autosaveStatus)autosaveStatus.textContent='';
  if(followUpNotice){followUpNotice.hidden=true;followUpNotice.textContent='';}
  replyDirectFiles = [];
  replyTemplateAttachments = [];
  document.getElementById('replyAttachments').value = '';
  document.getElementById('templateAttachmentHint').classList.add('hidden');
  renderReplyAttachments();
  return replyDraftContext;
}

async function draftAttachmentFile(url, filename) {
  const response = await fetch(url);
  if (!response.ok) throw new Error('无法读取附件：' + filename);
  return new File([await response.blob()], filename);
}

async function restoreReplyDraft(context) {
  if (!context) return false;
  const revision = state.reviewDraftRevision;
  try {
    await window.ReplyDraftAutosave?.settle(context);
    if(replyDraftContext!==context)return false;
    const response = await API.get(context.path);
    let {draft,follow_up_status} = response;
    if(replyDraftContext!==context)return false;
    draft=window.ReplyDraftAutosave?.recover(context,draft)??draft;
    const paused=follow_up_status?.find(item=>['paused','manual_review','delivery_unknown','sync_failed','failed','sending','generation_failed'].includes(item.state));
    const notice=document.getElementById('followUpNotice');
    if(notice&&(paused||draft?.follow_up)) {
      const reasons={new_customer_mail:'售后发起后有客户新来信，请先处理新邮件。',existing_manual_draft:'已有人工草稿，已保留。',
        replacement_product_unavailable:'无法确认实际补发产品英文名，请人工核对。',another_follow_up_active:'同一客户另有一份回访待处理。'};
      notice.hidden=false;
      notice.textContent=paused?'自动回访已暂停或需要核对：'+(reasons[paused.last_error]||'请核对回访任务，当前回访状态不会自动标为完成。'):
        '已生成回访模板邮件；确认没有客户新来信后自动发送，发送成功后同步为“已回访”。';
    }
    if (replyDraftContext !== context || !draft) return false;
    context.version = draft.version;
    context.followUpId=draft.follow_up?.record_id||null;
    context.updatedAt = draft.updated_at;
    context.storedAttachmentIds = draft.attachments.map(attachment=>attachment.id);
    const files = await Promise.all(draft.attachments.map(async attachment => {
      const file = await draftAttachmentFile(context.path + '/attachments/' + encodeURIComponent(attachment.id), attachment.filename);
      replyDraftFiles.set(file, {context, id: attachment.id});
      return file;
    }));
    if (replyDraftContext !== context) return false;
    if (state.reviewDraftRevision !== revision || document.getElementById('replySubject').value ||
        document.getElementById('replyTranslationText').value || replyDirectFiles.length ||
        replyTemplateAttachments.length) {
      context.restored = true;
      notify('当前编辑已保留，可重新打开来信加载已保存草稿', 'error');
      return true;
    }
    context.applyingDraft=true;
    const template=draft.editor_mode==='template';
    switchReplyTab(template?'template':'ai');
    if(template){document.getElementById('replyTextTemplate').value=draft.body_en;resetTemplateTranslation();}
    else writeReviewDraft(draft.body_en, true);
    document.getElementById(template?'templateSubject':'replySubject').value = draft.subject;
    // body_zh may belong to an older English revision; restore only the source-bound translation.
    state.agentSuggestionId = draft.suggestion_id;
    context.restored = true;
    replyDirectFiles = files;
    const transfer = new DataTransfer();
    for (const file of files) transfer.items.add(file);
    document.getElementById('replyAttachments').files = transfer.files;
    renderReplyAttachments();
    context.applyingDraft=false;
    window.ReplyDraftAutosave?.restored(context,draft);
    updateAgentSendButton();
    setAgentDraftStatus(context.followUpId?'已加载回访模板草稿，请留意自动回访任务状态':'已恢复人工草稿', 'ok');
    return true;
  } catch (error) {
    context.restoreFailed = true;
    if (replyDraftContext === context) notify('恢复草稿失败：' + error.message, 'error');
    return Boolean(context.version);
  } finally {
    context.applyingDraft=false;
    context.busy = false;
    if (replyDraftContext === context) document.getElementById('btnSaveReplyDraft').disabled = Boolean(context.restoreFailed);
  }
}

function resetSentReplyDraft(context) {
  if (!context) return;
  window.ReplyDraftAutosave?.clear(context);
  context.version = 0;
  context.followUpId=null;
  context.updatedAt = null;
  context.restored = false;
  context.sourceFiles.clear();
  context.storedAttachmentIds=[];
}

async function saveReplyDraft({automatic=false}={}) {
  if(window.ReviewTranslationSync?.isBlocking()){
    if(!automatic)notify('请等待英文同步完成，或手动核对修改英文稿后保存。','error');return false;
  }
  const context = replyDraftContext;
  if (!context || context.busy || context.restoreFailed) return false;
  const button = document.getElementById('btnSaveReplyDraft');
  context.busy = button.disabled = true;
  const template = state.replyTab === 'template';
  const value = id => document.getElementById(id).value;
  const input = {
    version: context.version,
    suggestion_id: template ? null : Number(state.agentSuggestionId) || null,
    subject: value(template ? 'templateSubject' : 'replySubject'),
    body_zh: value(template ? 'replyTemplateTranslationText' : 'replyTranslationText'),
    body_en: value(template ? 'replyTextTemplate' : 'replyText'),
    attachment_ids: automatic ? [...(context.storedAttachmentIds||[])] : [],
  };
  const files = [...replyDirectFiles];
  const templates = [...replyTemplateAttachments];
  const manual = new FormData();
  window.ManualAttachments?.appendToFormData(manual);
  const uploaded = [];
  let saved = false;
  try {
    for (const name of templates) {
      const key = 'template:' + name;
      const file = context.sourceFiles.get(key) || await draftAttachmentFile('/api/templates/attachments/' + encodeURIComponent(name), attachmentDisplayName(name));
      context.sourceFiles.set(key, file);
      files.push(file);
    }
    for (const id of manual.getAll('manual_attachment_preview_id')) {
      const key = 'manual:' + id;
      if (context.sourceFiles.has(key)) {
        files.push(context.sourceFiles.get(key));
        continue;
      }
      const response = await fetch('/api/manual-attachments/' + encodeURIComponent(id) + '/download');
      if (!response.ok) throw new Error('说明书附件无法下载，请重新生成预览');
      const disposition = response.headers.get('content-disposition') || '';
      const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      const plain = disposition.match(/filename="([^"]+)"/i);
      const file = new File([await response.blob()], encoded ? decodeURIComponent(encoded[1]) : plain?.[1] || '说明书.pdf');
      context.sourceFiles.set(key, file);
      files.push(file);
    }
    for (const file of files) {
      const known = replyDraftFiles.get(file);
      if (known?.context === context && context.storedAttachmentIds?.includes(known.id)) {
        if(!input.attachment_ids.includes(known.id))input.attachment_ids.push(known.id);
        continue;
      }
      const body = new FormData();
      body.append('file', file);
      const response = await fetch(context.path + '/attachments', {method: 'POST', body});
      if (!response.ok) throw new Error('附件上传失败：' + file.name + '（' + response.status + '）');
      const {id} = await response.json();
      uploaded.push({file, id});
      input.attachment_ids.push(id);
    }
    const {draft} = await API.put(context.path, input);
    saved = true;
    context.version = draft.version;
    context.updatedAt = draft.updated_at;
    context.storedAttachmentIds=draft.attachments.map(attachment=>attachment.id);
    context.restored = true;
    window.ReplyDraftAutosave?.ack(context,input);
    for (const item of uploaded) replyDraftFiles.set(item.file, {context, id: item.id});
    const retained = new Set(input.attachment_ids);
    for (const file of [...replyDirectFiles, ...context.sourceFiles.values()]) {
      const known = replyDraftFiles.get(file);
      if (known?.context === context && !retained.has(known.id)) replyDraftFiles.delete(file);
    }
    if (replyDraftContext === context) {
      if (!template && value('replyText') === input.body_en) state.reviewSavedDraft = input.body_en;
      if(!automatic)notify('草稿已保存');
    }
  } catch (error) {
    if(error.message==='draft_version_conflict'||error.message==='http_409')context.autosaveConflict=true;
    if (replyDraftContext === context) {
      if(!automatic)notify(error.message === 'draft_version_conflict' ? '草稿版本已变更，请重新打开来信后再保存' : '保存草稿失败：' + error.message, 'error');
    }
  } finally {
    if (!saved) await Promise.allSettled(uploaded.map(item =>
      fetch(context.path + '/attachments/' + encodeURIComponent(item.id), {method: 'DELETE'})));
    context.busy = false;
    if (replyDraftContext === context) button.disabled = false;
  }
  return saved;
}
