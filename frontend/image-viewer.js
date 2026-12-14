(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.ImageViewer = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  const bound = new WeakSet();
  const active = new WeakMap();

  function attachmentUrl(doc, src, allowShopify = false) {
    try {
      const location = doc.location || (doc.defaultView && doc.defaultView.location);
      const base = new URL(location.href);
      const url = new URL(src, base);
      if (allowShopify && url.protocol === 'https:' && url.hostname === 'cdn.shopify.com' &&
          !url.username && !url.password && !url.port &&
          /\.(?:jpe?g|png|gif|webp|avif|heic|heif)$/i.test(url.pathname)) return url.href;
      if (!/^https?:$/.test(url.protocol) || url.origin !== base.origin ||
          url.username || url.password || (url.search && url.search !== '?preview=1') || url.hash ||
          !/^\/api\/attachments\/\d+$/.test(url.pathname)) return null;
      url.search = '?preview=1';
      return url.href;
    } catch (_) { return null; }
  }

  function open(doc, src, alt, { fit = false, gallery = [], allowShopify = false } = {}) {
    const url = attachmentUrl(doc, src, allowShopify);
    if (!url || !doc.body) return null;
    const photos = gallery.map(photo => ({
      url: attachmentUrl(doc, photo.src, allowShopify),
      alt: photo.alt
    })).filter(photo => photo.url);
    let photoIndex = photos.findIndex(photo => photo.url === url);
    const previous = active.get(doc);
    if (previous) previous.close();
    const returnFocus = doc.activeElement;
    const dialog = doc.createElement('dialog');
    const native = typeof dialog.showModal === 'function';
    dialog.setAttribute('aria-label', fit ? '客户图片预览' : '图片原图预览');
    dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('role', 'dialog');
    Object.assign(dialog.style, {
      position: 'fixed', inset: '0', width: 'max-content', height: 'max-content',
      maxWidth: '96vw', maxHeight: '94vh', margin: 'auto', padding: '0',
      border: '1px solid #475569', borderRadius: '10px',
      background: '#111827', color: '#fff', zIndex: '2147483647'
    });
    const panel = doc.createElement('div');
    Object.assign(panel.style, { display: 'flex', flexDirection: 'column', maxHeight: '94vh', minHeight: '0' });
    const toolbar = doc.createElement('div');
    Object.assign(toolbar.style, { display: 'flex', gap: '12px', padding: '12px', flex: '0 0 auto' });
    const closeButton = doc.createElement('button');
    closeButton.type = 'button'; closeButton.textContent = '关闭';
    toolbar.appendChild(closeButton);
    const stage = doc.createElement('div');
    Object.assign(stage.style, { overflow: 'auto', flex: '1 1 auto', minHeight: '0', maxHeight: 'calc(94vh - 56px)', padding: '12px' });
    const image = doc.createElement('img');
    image.referrerPolicy = 'no-referrer';
    image.src = url; image.alt = String(alt || '附件图片');
    Object.assign(image.style, {
      display: 'block', margin: '0 auto', width: 'auto', height: 'auto',
      maxWidth: fit ? 'calc(94vw - 24px)' : 'none',
      maxHeight: fit ? 'calc(90vh - 72px)' : 'none',
      objectFit: 'contain'
    });
    stage.appendChild(image);
    panel.appendChild(toolbar); panel.appendChild(stage); dialog.appendChild(panel);
    let closed = false;
    function cleanup() {
      if (closed) return;
      closed = true;
      dialog.remove();
      active.delete(doc);
      if (returnFocus && returnFocus.isConnected && typeof returnFocus.focus === 'function') returnFocus.focus();
    }
    function close() {
      if (closed) return;
      if (native && dialog.open) dialog.close();
      cleanup();
    }
    const viewer = { close, dialog };
    closeButton.addEventListener('click', close);
    dialog.addEventListener('close', cleanup);
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (!native || event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) close();
    });
    dialog.addEventListener('keydown', event => {
      if (event.key === 'Escape') { event.preventDefault(); close(); }
      if (photoIndex >= 0 && photos.length > 1 &&
          (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        event.preventDefault();
        const direction = event.key === 'ArrowRight' ? 1 : -1;
        photoIndex = (photoIndex + direction + photos.length) % photos.length;
        image.src = photos[photoIndex].url;
        image.alt = photos[photoIndex].alt || '附件图片';
        stage.scrollTop = 0;
        stage.scrollLeft = 0;
      }
      if (event.key === 'Tab') {
        event.preventDefault(); closeButton.focus();
      }
    });
    doc.body.appendChild(dialog);
    if (native) dialog.showModal();
    else { dialog.setAttribute('open', ''); dialog.style.display = 'block'; }
    active.set(doc, viewer);
    closeButton.focus();
    return viewer;
  }

  function bind(image, options) {
    if (!image || bound.has(image) || !attachmentUrl(image.ownerDocument, image.src, options?.allowShopify)) return;
    bound.add(image);
    image.setAttribute('tabindex', '0');
    image.setAttribute('role', 'button');
    image.setAttribute('aria-label', '查看原图：' + (image.alt || '附件图片'));
    image.style.cursor = 'zoom-in';
    image.addEventListener('click', event => {
      event.preventDefault();
      open(image.ownerDocument, image.src, image.alt, options);
    });
    image.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(image.ownerDocument, image.src, image.alt, options); }
    });
  }
  return { bind, open };
});
