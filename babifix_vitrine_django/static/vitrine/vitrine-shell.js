(function () {
  'use strict';

  var STORAGE_KEY = 'babifix_vitrine_theme';
  var VALID_THEMES = ['blanc', 'clair', 'sombre'];

  function applyTheme(theme, triggerBtn) {
    var safe = VALID_THEMES.indexOf(theme) !== -1 ? theme : 'blanc';
    var prev = document.documentElement.getAttribute('data-theme');
    document.documentElement.setAttribute('data-theme', safe);
    try {
      localStorage.setItem(STORAGE_KEY, safe);
    } catch (e) {
      /* stockage indisponible */
    }
    document.querySelectorAll('.bx-theme-btn[data-set-theme]').forEach(function (btn) {
      var active = btn.getAttribute('data-set-theme') === safe;
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      if (active && triggerBtn && prev !== safe) {
        btn.classList.add('is-morphing');
        setTimeout(function () { btn.classList.remove('is-morphing'); }, 170);
      }
    });
  }

  /* Synchroniser l'etat des boutons au chargement du DOM */
  var current = document.documentElement.getAttribute('data-theme') || 'blanc';
  applyTheme(current, null);

  document.querySelectorAll('.bx-theme-btn[data-set-theme]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      applyTheme(btn.getAttribute('data-set-theme'), btn);
    });
  });

  /* Barre de progression + navbar sticky + espion de section */
  var bar = document.getElementById('progress-bar');
  var nav = document.getElementById('bxTopNav');
  var navLinks = Array.from(document.querySelectorAll('.bx-nav-links a[data-section]'));
  var trackedSections = navLinks
    .map(function (a) { return document.getElementById(a.getAttribute('data-section')); })
    .filter(Boolean);

  var ticking = false;
  function onScrollFrame() {
    ticking = false;
    var st = window.scrollY || 0;
    var sh = document.documentElement.scrollHeight - window.innerHeight;
    if (bar) {
      bar.style.width = (sh > 0 ? Math.min(100, (st / sh) * 100) : 0) + '%';
    }
    if (nav) {
      nav.classList.toggle('scrolled', st > 24);
    }
    if (trackedSections.length) {
      var scrollMid = st + window.innerHeight * 0.35;
      var activeSec = trackedSections.reduce(function (acc, sec) {
        return sec.offsetTop <= scrollMid ? sec : acc;
      }, trackedSections[0]);
      if (activeSec) {
        navLinks.forEach(function (a) {
          a.classList.toggle('active', a.getAttribute('data-section') === activeSec.id);
        });
      }
    }
  }
  function onScroll() {
    if (!ticking) {
      ticking = true;
      window.requestAnimationFrame(onScrollFrame);
    }
  }
  window.addEventListener('scroll', onScroll, { passive: true });
  onScrollFrame();

  /* Tiroir navigation mobile */
  var burger = document.getElementById('bxBurgerBtn');
  var overlay = document.getElementById('bxNavOverlay');
  var drawer = document.getElementById('bxNavDrawer');
  var drawerClose = document.getElementById('bxDrawerClose');

  function openDrawer() {
    if (!drawer) return;
    if (burger) {
      burger.classList.add('open');
      burger.setAttribute('aria-expanded', 'true');
    }
    if (overlay) {
      overlay.classList.add('open');
      overlay.setAttribute('aria-hidden', 'false');
    }
    drawer.classList.add('open');
    document.body.style.overflow = 'hidden';
  }

  function closeDrawer() {
    if (!drawer) return;
    if (burger) {
      burger.classList.remove('open');
      burger.setAttribute('aria-expanded', 'false');
    }
    if (overlay) {
      overlay.classList.remove('open');
      overlay.setAttribute('aria-hidden', 'true');
    }
    drawer.classList.remove('open');
    document.body.style.overflow = '';
  }

  if (burger) burger.addEventListener('click', openDrawer);
  if (overlay) overlay.addEventListener('click', closeDrawer);
  if (drawerClose) drawerClose.addEventListener('click', closeDrawer);
  if (drawer) {
    drawer.querySelectorAll('a').forEach(function (a) {
      a.addEventListener('click', closeDrawer);
    });
  }
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && drawer && drawer.classList.contains('open')) {
      closeDrawer();
      if (burger) burger.focus();
    }
  });

  /* Ouverture rapide des preferences cookies depuis le footer ou la page Cookies */
  document.querySelectorAll('[data-open-cookie-prefs]').forEach(function (trigger) {
    trigger.addEventListener('click', function () {
      var openBtn = document.getElementById('cookieCustomize') || document.getElementById('cookie-customize');
      var modal = document.getElementById('cookieModal') || document.getElementById('cookie-modal');
      var banner = document.getElementById('cookieBanner') || document.getElementById('cookie-banner');
      if (openBtn) {
        openBtn.click();
      } else if (modal) {
        modal.classList.add('open');
        modal.style.display = 'flex';
      } else if (banner) {
        banner.classList.add('visible');
      }
    });
  });

  /* Moteur global BABIFIX Motion & Reactivite < 1s (Toast sensoriel, Action State, Morph, Prefetch, Rubber-band) */
  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var ICONS = {
    check: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
    error: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>',
    info: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
    spin: '<svg class="bx-spin" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>'
  };

  function getToastHub() {
    var hub = document.getElementById('bxVitrineToastHub');
    if (!hub) {
      hub = document.createElement('div');
      hub.id = 'bxVitrineToastHub';
      hub.className = 'bx-v-toast-hub';
      hub.setAttribute('aria-live', 'polite');
      document.body.appendChild(hub);
    }
    return hub;
  }

  function showToast(title, message, type) {
    var kind = (type === 'error' || type === 'info') ? type : 'success';
    var hub = getToastHub();
    while (hub.children.length >= 3) {
      hub.removeChild(hub.firstChild);
    }
    var card = document.createElement('div');
    card.className = 'bx-v-toast is-' + kind;
    var ico = document.createElement('span');
    ico.className = 'bx-v-toast-ico';
    ico.innerHTML = kind === 'success' ? ICONS.check : (kind === 'error' ? ICONS.error : ICONS.info);
    var body = document.createElement('div');
    var tEl = document.createElement('div');
    tEl.className = 'bx-v-toast-title';
    tEl.textContent = title || (kind === 'success' ? 'Confirmation' : 'Information');
    body.appendChild(tEl);
    if (message) {
      var mEl = document.createElement('div');
      mEl.className = 'bx-v-toast-msg';
      mEl.textContent = message;
      body.appendChild(mEl);
    }
    card.appendChild(ico);
    card.appendChild(body);
    hub.appendChild(card);
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        card.classList.add('is-visible');
      });
    });
    setTimeout(function () {
      card.classList.remove('is-visible');
      card.classList.add('is-leaving');
      setTimeout(function () {
        if (card.parentNode) card.parentNode.removeChild(card);
      }, 240);
    }, 3800);
  }

  function setButtonState(btn, state, labelText) {
    if (!btn) return;
    if (!btn.dataset.bxOrigHtml) {
      btn.dataset.bxOrigHtml = btn.innerHTML;
    }
    clearTimeout(btn._bxResetTimer);
    btn.classList.remove('is-loading', 'is-success', 'is-error');

    if (state === 'idle') {
      btn.disabled = false;
      btn.innerHTML = btn.dataset.bxOrigHtml;
      return;
    }

    var icoHtml = state === 'loading' ? ICONS.spin : (state === 'success' ? ICONS.check : ICONS.error);
    var txt = labelText || (state === 'loading' ? 'Traitement...' : (state === 'success' ? 'Confirme' : 'Reessayer'));
    btn.classList.add('is-' + state);
    btn.disabled = (state === 'loading');
    btn.innerHTML = '<span class="bx-btn-ico bx-icon-morph is-morphing">' + icoHtml + '</span><span></span>';
    btn.lastChild.textContent = txt;
    var icoNode = btn.firstChild;
    requestAnimationFrame(function () {
      if (icoNode) icoNode.classList.remove('is-morphing');
    });

    if (state === 'success' || state === 'error') {
      btn._bxResetTimer = setTimeout(function () {
        setButtonState(btn, 'idle');
      }, 2600);
    }
  }

  function morphSwap(el, updateFn) {
    if (!el || typeof updateFn !== 'function') return;
    if (reduced) {
      updateFn();
      return;
    }
    el.classList.add('bx-morph-stage', 'is-swapping');
    setTimeout(function () {
      updateFn();
      requestAnimationFrame(function () {
        el.classList.remove('is-swapping');
      });
    }, 115);
  }

  function blurSwapIcon(container, newSvgHtml) {
    if (!container) return;
    container.classList.add('bx-icon-morph', 'is-morphing');
    setTimeout(function () {
      if (typeof newSvgHtml === 'string') container.innerHTML = newSvgHtml;
      requestAnimationFrame(function () {
        container.classList.remove('is-morphing');
      });
    }, reduced ? 0 : 110);
  }

  window.BabifixMotionUI = {
    showToast: showToast,
    setButtonState: setButtonState,
    morphSwap: morphSwap,
    blurSwapIcon: blurSwapIcon
  };

  /* Amelioration progressive des formulaires synchrones (.c-form, .newsletter-row) */
  document.querySelectorAll('form.c-form, form.newsletter-row').forEach(function (formEl) {
    formEl.addEventListener('submit', function () {
      var btn = formEl.querySelector('button[type="submit"]');
      if (btn) setButtonState(btn, 'loading', 'Envoi en cours...');
    });
  });

  /* Prefetch intelligent au survol/touchstart pour navigation quasi-instantanee */
  var prefetched = Object.create(null);
  function prefetchUrl(href) {
    if (!href || href.charAt(0) !== '/' || href.indexOf('/admin') === 0 || prefetched[href]) return;
    prefetched[href] = true;
    var link = document.createElement('link');
    link.rel = 'prefetch';
    link.href = href;
    document.head.appendChild(link);
  }
  document.addEventListener('pointerenter', function (e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href^="/"]') : null;
    if (a && !a.hasAttribute('download') && a.target !== '_blank') {
      prefetchUrl(a.getAttribute('href').split('#')[0]);
    }
  }, true);

  /* Elasticite / rebond doux en limite haute/basse sans casser position:sticky */
  var mainEl = document.querySelector('main');
  if (mainEl && !reduced) {
    var rubberOffset = 0;
    var rubberTimer = null;
    var touchStartY = null;

    function releaseRubber() {
      if (rubberOffset === 0) return;
      rubberOffset = 0;
      mainEl.classList.add('bx-rubber-settling');
      mainEl.style.transform = '';
      clearTimeout(rubberTimer);
      rubberTimer = setTimeout(function () {
        mainEl.classList.remove('bx-rubber-settling');
      }, 290);
    }

    window.addEventListener('wheel', function (e) {
      var sy = window.scrollY || 0;
      var maxY = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      var atTop = sy <= 0 && e.deltaY < 0;
      var atBottom = sy >= maxY - 2 && e.deltaY > 0;
      if (!atTop && !atBottom) {
        if (rubberOffset !== 0) releaseRubber();
        return;
      }
      mainEl.classList.remove('bx-rubber-settling');
      var pull = Math.max(-16, Math.min(16, -e.deltaY * 0.14));
      rubberOffset = Math.max(-18, Math.min(18, rubberOffset * 0.55 + pull));
      mainEl.style.transform = 'translate3d(0,' + rubberOffset.toFixed(1) + 'px,0)';
      clearTimeout(rubberTimer);
      rubberTimer = setTimeout(releaseRubber, 110);
    }, { passive: true });

    window.addEventListener('touchstart', function (e) {
      if (e.touches && e.touches.length === 1) touchStartY = e.touches[0].clientY;
    }, { passive: true });

    window.addEventListener('touchmove', function (e) {
      if (touchStartY === null || !e.touches || !e.touches.length) return;
      var dy = e.touches[0].clientY - touchStartY;
      var sy = window.scrollY || 0;
      var maxY = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      var pullTop = sy <= 0 && dy > 8;
      var pullBottom = sy >= maxY - 2 && dy < -8;
      if (pullTop || pullBottom) {
        mainEl.classList.remove('bx-rubber-settling');
        var clamped = Math.max(-18, Math.min(18, dy * 0.16));
        rubberOffset = clamped;
        mainEl.style.transform = 'translate3d(0,' + clamped.toFixed(1) + 'px,0)';
      }
    }, { passive: true });

    window.addEventListener('touchend', function () {
      touchStartY = null;
      releaseRubber();
    }, { passive: true });
  }
})();
