window.OREVO = (() => {
  const csrfToken = () => {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
  };

  async function api(url, options = {}) {
    const headers = Object.assign(
      { 'Accept': 'application/json' },
      options.headers || {}
    );
    if (!(options.body instanceof FormData) && options.body && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    const method = (options.method || 'GET').toUpperCase();
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      headers['X-CSRFToken'] = csrfToken();
    }
    const res = await fetch(url, Object.assign({}, options, { headers, credentials: 'same-origin' }));
    const contentType = res.headers.get('content-type') || '';
    const data = contentType.includes('application/json') ? await res.json() : await res.text();
    if (!res.ok) {
      const msg = (data && data.error) ? data.error : `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return data;
  }

  function toast(message, isError = false) {
    const el = document.getElementById('orevoToast');
    if (!el) return;
    el.textContent = message;
    el.classList.toggle('error', isError);
    el.style.display = 'block';
    clearTimeout(window._orevoToastTimer);
    window._orevoToastTimer = setTimeout(() => {
      el.style.display = 'none';
    }, 3200);
  }

  function comingSoonHTML(compact = false, extraStyle = '') {
    const cls = compact ? 'orevo-coming-soon orevo-coming-soon--compact' : 'orevo-coming-soon';
    const topLabel = compact ? '' : '<span class="orevo-coming-soon__eyebrow">OREVO — FIRST DROP</span>';
    const bottomLabel = compact ? '<span class="orevo-coming-soon__eyebrow">OREVO</span>' : '';
    return `<div class="${cls}" ${extraStyle ? `style="${extraStyle}"` : ''} role="img" aria-label="OREVO First Drop — Coming Soon">
      <div class="orevo-coming-soon__frame">
        ${topLabel}
        <span class="orevo-coming-soon__title">COMING SOON</span>
        ${bottomLabel}
      </div>
    </div>`;
  }

  function mediaHTML(src, alt, imgClass = '', style = '', compact = false) {
    if (!src) {
      return comingSoonHTML(compact, style);
    }
    return `<img src="${src}" alt="${alt || ''}" class="${imgClass}" ${style ? `style="${style}"` : ''} onerror="OREVO.handleImgError(this, ${compact ? 'true' : 'false'})">`;
  }

  function handleImgError(imgEl, compact = false) {
    if (!imgEl || imgEl.dataset.fallbackApplied) return;
    imgEl.dataset.fallbackApplied = '1';
    const wrapper = document.createElement('div');
    wrapper.innerHTML = comingSoonHTML(compact, imgEl.getAttribute('style') || '');
    const placeholder = wrapper.firstElementChild;
    imgEl.replaceWith(placeholder);
  }

  function formatINR(num) {
    return '₹' + Number(num || 0).toLocaleString('en-IN', { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  }

  async function refreshBag() {
    try {
      const data = await api('/api/cart');
      const cart = data.cart;
      document.querySelectorAll('.js-bag-count').forEach(el => {
        el.textContent = cart.item_count || 0;
      });
      renderDrawer(cart);
      return cart;
    } catch (e) {
      return null;
    }
  }

  function renderDrawer(cart) {
    const body = document.getElementById('drawerCartItems');
    const summary = document.getElementById('drawerCartSummary');
    if (!body || !summary) return;

    if (!cart || !cart.items || cart.items.length === 0) {
      body.innerHTML = `<div class="text-center py-5 text-muted">
        <p class="eyebrow mb-2">YOUR BAG IS EMPTY</p>
        <p class="small mb-4">Explore heavyweight tees and street essentials.</p>
        <a href="/shop" class="btn btn-orevo btn-sm">SHOP COLLECTION</a>
      </div>`;
      summary.innerHTML = '';
      return;
    }

    body.innerHTML = cart.items.map(item => `
      <div class="d-flex gap-3 pb-3 mb-3 border-bottom">
        <div style="width:72px;height:90px;flex-shrink:0;border:1px solid var(--orevo-border);overflow:hidden;">
          ${mediaHTML(item.image_url, item.product_name, 'w-100 h-100', 'object-fit:cover;', true)}
        </div>
        <div class="flex-grow-1">
          <div class="fw-semibold small">${item.product_name}</div>
          <div class="text-muted small font-mono">SIZE: ${item.size} · ${formatINR(item.unit_price)}</div>
          <div class="d-flex align-items-center justify-content-between mt-2">
            <div class="btn-group btn-group-sm" role="group">
              <button class="btn btn-outline-dark rounded-0" onclick="OREVO.updateQty(${item.id}, ${item.quantity - 1})">-</button>
              <span class="btn btn-outline-dark rounded-0 disabled font-mono">${item.quantity}</span>
              <button class="btn btn-outline-dark rounded-0" onclick="OREVO.updateQty(${item.id}, ${item.quantity + 1})">+</button>
            </div>
            <button class="btn btn-link text-danger p-0 small" onclick="OREVO.removeItem(${item.id})">Remove</button>
          </div>
        </div>
      </div>
    `).join('');

    summary.innerHTML = `
      <div class="d-flex justify-content-between small mb-1"><span>Subtotal</span><span class="font-mono">${formatINR(cart.subtotal)}</span></div>
      ${cart.discount_amount > 0 ? `<div class="d-flex justify-content-between small text-success mb-1"><span>Discount</span><span class="font-mono">-${formatINR(cart.discount_amount)}</span></div>` : ''}
      <div class="d-flex justify-content-between small mb-2"><span>Shipping</span><span class="font-mono">${cart.shipping_charges === 0 ? 'FREE' : formatINR(cart.shipping_charges)}</span></div>
      <div class="d-flex justify-content-between fw-bold border-top pt-2 mb-3"><span>Total</span><span class="font-mono">${formatINR(cart.total_amount)}</span></div>
      <div class="d-grid gap-2">
        <a href="/checkout" class="btn btn-orevo">PROCEED TO CHECKOUT</a>
        <a href="/cart" class="btn btn-orevo-outline">VIEW FULL BAG</a>
      </div>
    `;
  }

  async function addToCart(productId, size, quantity = 1, openDrawer = true) {
    try {
      const data = await api('/api/cart/add', {
        method: 'POST',
        body: JSON.stringify({ product_id: productId, size, quantity })
      });
      toast(data.message || 'Added to bag.');
      await refreshBag();
      if (openDrawer) {
        const drawerEl = document.getElementById('bagDrawer');
        if (drawerEl && window.bootstrap) {
          bootstrap.Offcanvas.getOrCreateInstance(drawerEl).show();
        }
      }
      return data;
    } catch (err) {
      toast(err.message, true);
      throw err;
    }
  }

  async function updateQty(itemId, qty) {
    try {
      if (qty <= 0) return await removeItem(itemId);
      await api(`/api/cart/update/${itemId}`, { method: 'PUT', body: JSON.stringify({ quantity: qty }) });
      await refreshBag();
      if (typeof window.onCartUpdated === 'function') window.onCartUpdated();
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function removeItem(itemId) {
    try {
      await api(`/api/cart/remove/${itemId}`, { method: 'DELETE' });
      toast('Removed from bag.');
      await refreshBag();
      if (typeof window.onCartUpdated === 'function') window.onCartUpdated();
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function addToWishlist(productId) {
    try {
      const data = await api('/api/wishlist/add', {
        method: 'POST',
        body: JSON.stringify({ product_id: productId })
      });
      toast(data.message || 'Saved to wishlist.');
    } catch (err) {
      if (err.message.toLowerCase().includes('authentication')) {
        toast('Please sign in to save items to your wishlist.', true);
        setTimeout(() => { window.location.href = '/login'; }, 900);
        return;
      }
      toast(err.message, true);
    }
  }

  async function logout() {
    try {
      await api('/api/auth/logout', { method: 'POST' });
      window.location.href = '/';
    } catch (err) {
      toast(err.message, true);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    refreshBag();
    // Newsletter handler
    const nlForm = document.getElementById('footerNewsletterForm');
    if (nlForm) {
      nlForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const email = nlForm.querySelector('input[name="email"]').value;
        try {
          const res = await api('/api/newsletter/subscribe', { method: 'POST', body: JSON.stringify({ email }) });
          toast(res.message);
          nlForm.reset();
        } catch (err) {
          toast(err.message, true);
        }
      });
    }
    // Quick add size buttons on product cards + dynamic stock label
    document.addEventListener('click', (e) => {
      const pill = e.target.closest('.js-card-size-pill');
      if (!pill || pill.classList.contains('oos')) return;
      const card = pill.closest('.product-card');
      card.querySelectorAll('.js-card-size-pill').forEach(p => p.classList.remove('active'));
      pill.classList.add('active');
      card.dataset.selectedSize = pill.dataset.size;
      const stockLabel = card.querySelector('.js-card-stock-label');
      if (stockLabel && pill.dataset.stock !== undefined) {
        const qty = Number(pill.dataset.stock);
        if (qty <= 0) {
          stockLabel.textContent = `Size ${pill.dataset.size}: Out of Stock`;
          stockLabel.className = 'small font-mono text-danger mt-2 js-card-stock-label';
        } else if (qty <= 5) {
          stockLabel.textContent = `Size ${pill.dataset.size}: Low Stock (${qty} left)`;
          stockLabel.className = 'small font-mono text-warning-emphasis mt-2 js-card-stock-label';
        } else {
          stockLabel.textContent = `Size ${pill.dataset.size}: In Stock (${qty})`;
          stockLabel.className = 'small font-mono text-success mt-2 js-card-stock-label';
        }
      }
    });
    // Front / Back gallery switch on product cards
    document.addEventListener('click', (e) => {
      const viewBtn = e.target.closest('.js-view-toggle');
      if (!viewBtn) return;
      e.preventDefault();
      e.stopPropagation();
      const media = viewBtn.closest('.product-media');
      const img = media ? media.querySelector('img.js-card-img') : null;
      if (!img) return;
      img.src = viewBtn.dataset.imgSrc;
      media.querySelectorAll('.js-view-toggle').forEach(b => b.classList.remove('bg-dark', 'text-white'));
      viewBtn.classList.add('bg-dark', 'text-white');
    });
    document.addEventListener('click', (e) => {
      const btn = e.target.closest('.js-quick-add');
      if (!btn) return;
      const card = btn.closest('.product-card');
      const pid = Number(btn.dataset.productId);
      let size = card ? card.dataset.selectedSize : '';
      if (!size && card) {
        const firstAvailable = card.querySelector('.js-card-size-pill:not(.oos)');
        if (firstAvailable) size = firstAvailable.dataset.size;
      }
      if (!size) {
        toast('All sizes out of stock.', true);
        return;
      }
      addToCart(pid, size, 1, true);
    });
  });

  return { api, toast, formatINR, comingSoonHTML, mediaHTML, handleImgError, refreshBag, addToCart, updateQty, removeItem, addToWishlist, logout };
})();
