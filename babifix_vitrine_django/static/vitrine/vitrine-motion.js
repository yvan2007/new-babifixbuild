/* ============================================================================
   BABIFIX VITRINE : MOTEUR CHOREGRAPHIQUE 3D / 5D GSAP + SCROLLTRIGGER
   Auto-heberge, fluide 60fps, respectueux de prefers-reduced-motion.
   Inclut : Portail Logo 3D, Traversee Villa Z-Axis, Relief 5D Smartphones.
   Zero tiret cadratin ou demi-cadratin.
   ============================================================================ */
(function () {
  'use strict';

  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var finePointer = window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches;

  /* Eclairage pointeur subtil sur les surfaces [data-spotlight] */
  if (finePointer && !reduced) {
    document.querySelectorAll('.bx-spotlight, [data-spotlight]').forEach(function (el) {
      el.addEventListener('mousemove', function (e) {
        var r = el.getBoundingClientRect();
        el.style.setProperty('--mx', (e.clientX - r.left) + 'px');
        el.style.setProperty('--my', (e.clientY - r.top) + 'px');
      }, { passive: true });
    });

    /* Magnetisme discret sur les CTA [data-magnetic] */
    document.querySelectorAll('[data-magnetic]').forEach(function (btn) {
      btn.addEventListener('mousemove', function (e) {
        var r = btn.getBoundingClientRect();
        var dx = (e.clientX - (r.left + r.width / 2)) * 0.14;
        var dy = (e.clientY - (r.top + r.height / 2)) * 0.18;
        btn.style.transform = 'translate3d(' + dx.toFixed(1) + 'px, ' + dy.toFixed(1) + 'px, 0)';
      });
      btn.addEventListener('mouseleave', function () {
        btn.style.transform = '';
      });
    });

    /* Relief 5D interactif sur les smartphones [data-phone-3d] */
    document.querySelectorAll('[data-phone-3d]').forEach(function (stage) {
      var rig = stage.querySelector('[data-phone-rig]');
      if (!rig) return;
      var targetRX = 0;
      var targetRY = 0;
      var curRX = 0;
      var curRY = 0;
      var rafId = null;

      function tickPhone() {
        curRX += (targetRX - curRX) * 0.14;
        curRY += (targetRY - curRY) * 0.14;
        rig.style.setProperty('--ph-rx', curRX.toFixed(2) + 'deg');
        rig.style.setProperty('--ph-ry', curRY.toFixed(2) + 'deg');
        if (Math.abs(targetRX - curRX) > 0.04 || Math.abs(targetRY - curRY) > 0.04) {
          rafId = requestAnimationFrame(tickPhone);
        } else {
          rafId = null;
        }
      }

      stage.addEventListener('mousemove', function (e) {
        var r = stage.getBoundingClientRect();
        var nx = ((e.clientX - r.left) / r.width) - 0.5;
        var ny = ((e.clientY - r.top) / r.height) - 0.5;
        targetRX = -ny * 13;
        targetRY = nx * 16;
        rig.style.setProperty('--glare-x', ((nx + 0.5) * 100).toFixed(1) + '%');
        rig.style.setProperty('--glare-y', ((ny + 0.5) * 100).toFixed(1) + '%');
        if (!rafId) rafId = requestAnimationFrame(tickPhone);
      }, { passive: true });

      stage.addEventListener('mouseleave', function () {
        targetRX = 0;
        targetRY = 0;
        rig.style.setProperty('--glare-x', '35%');
        rig.style.setProperty('--glare-y', '22%');
        if (!rafId) rafId = requestAnimationFrame(tickPhone);
      });
    });
  }

  /* ==========================================================================
     TRAVERSEE IMMERSIVE 3D / 5D DE LA VILLA BABIFIX (#immersion-villa)
     ========================================================================== */
  function initVillaWalkthrough(gsap, ScrollTrigger) {
    var section = document.getElementById('immersion-villa');
    var canvas = document.getElementById('villaCinemaCanvas');
    if (!section || !canvas) return;

    var ctx = canvas.getContext('2d');
    if (!ctx) return;

    var pinWrap = section.querySelector('.villa-3d-pin');
    var navBtns = Array.prototype.slice.call(section.querySelectorAll('.villa-step-btn'));
    var progFill = section.querySelector('.villa-prog-fill');
    var badgeEl = document.getElementById('villaChapterBadge');
    var subTitleEl = document.getElementById('villaSubtitleTitle');
    var subTextEl = document.getElementById('villaSubtitleText');
    var cueEl = document.getElementById('villaFrameCue');
    var playBtn = document.getElementById('villaPlayToggle');
    var playLabel = document.getElementById('villaPlayLabel');

    var frameBase = canvas.getAttribute('data-frame-base') || '/static/vitrine/media/villa_frames/';
    var totalFrames = parseInt(canvas.getAttribute('data-frame-count') || '192', 10);
    if (!totalFrames || totalFrames < 1) totalFrames = 192;

    var chapters = [
      {
        start: 1,
        end: 36,
        focus: 14,
        badge: '01 / 05 · PARVIS & ACCUEIL',
        title: 'Arrivée devant la Résidence KOUAKOU',
        text: 'Véhicules protégés et accueil sécurisé avant l\'ouverture du portail.'
      },
      {
        start: 37,
        end: 64,
        focus: 48,
        badge: '02 / 05 · ENTRÉE SUR MESURE',
        title: 'La porte principale s\'ouvre pour votre équipe',
        text: 'Accès contrôlé et intervention d\'artisans vérifiés CNI.'
      },
      {
        start: 65,
        end: 112,
        focus: 88,
        badge: '03 / 05 · GRAND SALON CLIM',
        title: 'Technicien frigoriste en intervention',
        text: 'Diagnostic et entretien du split mural sous séquestre BABIFIX.'
      },
      {
        start: 113,
        end: 145,
        focus: 130,
        badge: '04 / 05 · CUISINE & EAU',
        title: 'Précision autour de l\'îlot marbre',
        text: 'Vérification robinetterie et réseau d\'eau sans aucune dégradation.'
      },
      {
        start: 146,
        end: 192,
        focus: 180,
        badge: '05 / 05 · BAIE & PISCINE',
        title: 'Baie coulissante ouverte sur la piscine',
        text: 'Terrasse entretenue et fin de chantier validée par code OTP.'
      }
    ];

    var images = new Array(totalFrames + 1);
    var loaded = new Array(totalFrames + 1);
    var currentFrame = 1;
    var activeChapterIdx = -1;
    var isPlaying = false;
    var playRaf = null;
    var lastPlayTs = 0;
    var st = null;

    function pad3(n) {
      if (n < 10) return '00' + n;
      if (n < 100) return '0' + n;
      return String(n);
    }

    function frameUrl(idx) {
      return frameBase + 'f_' + pad3(idx) + '.webp';
    }

    function drawCoverImage(img) {
      var cw = canvas.width;
      var ch = canvas.height;
      var iw = img.naturalWidth || cw;
      var ih = img.naturalHeight || ch;
      var scale = Math.max(cw / iw, ch / ih);
      var dw = iw * scale;
      var dh = ih * scale;
      var dx = (cw - dw) * 0.5;
      var dy = (ch - dh) * 0.5;
      ctx.drawImage(img, dx, dy, dw, dh);
    }

    function findNearestLoaded(target) {
      if (loaded[target] && images[target]) return images[target];
      for (var d = 1; d < totalFrames; d++) {
        var lo = target - d;
        if (lo >= 1 && loaded[lo] && images[lo]) return images[lo];
        var hi = target + d;
        if (hi <= totalFrames && loaded[hi] && images[hi]) return images[hi];
      }
      return null;
    }

    function updateHud(frameIdx) {
      var pct = ((frameIdx - 1) / Math.max(1, totalFrames - 1)) * 100;
      if (progFill) {
        progFill.style.width = Math.max(2, Math.min(100, pct)).toFixed(1) + '%';
      }
      if (cueEl) {
        cueEl.textContent = 'Scrollez pour piloter la caméra · ' + pad3(frameIdx) + ' / ' + totalFrames;
      }

      var chIdx = 0;
      for (var i = 0; i < chapters.length; i++) {
        if (frameIdx >= chapters[i].start && frameIdx <= chapters[i].end) {
          chIdx = i;
          break;
        }
      }

      if (chIdx !== activeChapterIdx) {
        activeChapterIdx = chIdx;
        var ch = chapters[chIdx];
        if (badgeEl) badgeEl.innerHTML = '<i></i>' + ch.badge;
        if (subTitleEl) subTitleEl.textContent = ch.title;
        if (subTextEl) subTextEl.textContent = ch.text;
        navBtns.forEach(function (btn, idx) {
          var on = idx === chIdx;
          btn.classList.toggle('active', on);
          btn.setAttribute('aria-selected', on ? 'true' : 'false');
        });
      }
    }

    function renderFrame(frameIdx) {
      var clamped = Math.max(1, Math.min(totalFrames, Math.round(frameIdx)));
      currentFrame = clamped;
      var img = findNearestLoaded(clamped);
      if (img) {
        drawCoverImage(img);
      }
      updateHud(clamped);
    }

    /* Prechargement progressif : keyframes (pas de 6) en priorite, puis reste par vagues */
    var queue = [];
    for (var k = 1; k <= totalFrames; k += 6) {
      queue.push(k);
    }
    if (queue[queue.length - 1] !== totalFrames) queue.push(totalFrames);
    for (var m = 1; m <= totalFrames; m++) {
      if ((m - 1) % 6 !== 0 && m !== totalFrames) queue.push(m);
    }

    var cursor = 0;
    var inflight = 0;
    var MAX_CONCURRENT = 6;

    function pumpQueue() {
      while (inflight < MAX_CONCURRENT && cursor < queue.length) {
        (function (idx) {
          inflight++;
          var im = new Image();
          im.decoding = 'async';
          im.onload = function () {
            images[idx] = im;
            loaded[idx] = true;
            inflight--;
            if (idx === currentFrame || (idx === 1 && currentFrame === 1) || Math.abs(idx - currentFrame) <= 3) {
              renderFrame(currentFrame);
            }
            pumpQueue();
          };
          im.onerror = function () {
            inflight--;
            pumpQueue();
          };
          im.src = frameUrl(idx);
        })(queue[cursor++]);
      }
    }
    pumpQueue();

    function stopAutoPlay() {
      isPlaying = false;
      if (playRaf) {
        cancelAnimationFrame(playRaf);
        playRaf = null;
      }
      if (playBtn) playBtn.setAttribute('aria-pressed', 'false');
      if (playLabel) playLabel.textContent = 'Aperçu auto';
    }

    function startAutoPlay() {
      if (isPlaying) {
        stopAutoPlay();
        return;
      }
      isPlaying = true;
      lastPlayTs = 0;
      if (playBtn) playBtn.setAttribute('aria-pressed', 'true');
      if (playLabel) playLabel.textContent = 'Pause';

      function step(ts) {
        if (!isPlaying) return;
        if (!lastPlayTs) lastPlayTs = ts;
        if (ts - lastPlayTs >= 42) {
          lastPlayTs = ts;
          var next = currentFrame >= totalFrames ? 1 : currentFrame + 1;
          renderFrame(next);
        }
        playRaf = requestAnimationFrame(step);
      }
      playRaf = requestAnimationFrame(step);
    }

    if (playBtn) {
      playBtn.addEventListener('click', startAutoPlay);
    }

    if (!reduced && ScrollTrigger && pinWrap && window.innerWidth > 900) {
      st = ScrollTrigger.create({
        trigger: section,
        pin: pinWrap,
        start: 'top top',
        end: '+=2700',
        scrub: 0.45,
        anticipatePin: 1,
        onUpdate: function (self) {
          if (isPlaying) stopAutoPlay();
          var targetFrame = 1 + Math.round(self.progress * (totalFrames - 1));
          renderFrame(targetFrame);
        }
      });
    }

    renderFrame(1);

    navBtns.forEach(function (btn, idx) {
      btn.addEventListener('click', function () {
        var ch = chapters[idx];
        if (!ch) return;
        stopAutoPlay();
        if (st) {
          var p = (ch.focus - 1) / Math.max(1, totalFrames - 1);
          var targetScrollY = st.start + (st.end - st.start) * p;
          window.scrollTo({ top: targetScrollY, behavior: 'smooth' });
        } else {
          renderFrame(ch.focus);
        }
      });
    });
  }

  /* Initialisation globale GSAP + ScrollTrigger */
  function initMotion() {
    if (typeof window.gsap === 'undefined') {
      document.documentElement.classList.add('bx-motion-reduced');
      initVillaWalkthrough(null, null);
      return;
    }

    var gsap = window.gsap;
    var ScrollTrigger = window.ScrollTrigger;
    if (ScrollTrigger) {
      gsap.registerPlugin(ScrollTrigger);
    }

    if (reduced) {
      document.documentElement.classList.add('bx-motion-reduced');
      initVillaWalkthrough(gsap, null);
      return;
    }

    /* Entree immediate du hero */
    var heroTargets = document.querySelectorAll('[data-hero-enter]');
    if (heroTargets.length) {
      gsap.from(heroTargets, {
        y: 18,
        opacity: 0,
        duration: 0.72,
        stagger: 0.08,
        ease: 'power3.out',
        clearProps: 'transform,opacity'
      });
    }

    /* Traversee 3D/5D de la Villa BABIFIX */
    initVillaWalkthrough(gsap, ScrollTrigger);

    if (!ScrollTrigger) return;

    /* Masques clip-path photographiques au scroll */
    document.querySelectorAll('[data-reveal-clip]').forEach(function (el) {
      gsap.fromTo(el,
        { clipPath: 'inset(6% 0% 8% 0% round 22px)', opacity: 0.2 },
        {
          clipPath: 'inset(0% 0% 0% 0% round 22px)',
          opacity: 1,
          duration: 0.9,
          ease: 'power3.out',
          clearProps: 'clipPath,opacity',
          scrollTrigger: {
            trigger: el,
            start: 'top 86%',
            once: true
          }
        }
      );
    });

    /* Apparitions architecturales douces [data-reveal] */
    document.querySelectorAll('[data-reveal]').forEach(function (el) {
      gsap.from(el, {
        y: 22,
        opacity: 0,
        duration: 0.68,
        ease: 'power3.out',
        clearProps: 'transform,opacity',
        scrollTrigger: {
          trigger: el,
          start: 'top 88%',
          once: true
        }
      });
    });

    /* Cadencement en grappe [data-stagger] */
    document.querySelectorAll('[data-stagger]').forEach(function (group) {
      var children = group.querySelectorAll('[data-stagger-item]');
      if (!children.length) children = Array.from(group.children);
      if (!children.length) return;
      gsap.from(children, {
        y: 16,
        opacity: 0,
        duration: 0.52,
        stagger: 0.045,
        ease: 'power3.out',
        clearProps: 'transform,opacity',
        scrollTrigger: {
          trigger: group,
          start: 'top 86%',
          once: true
        }
      });
    });

    /* Parallaxe legere des calques visuels (desktop / tablette uniquement) */
    if (window.innerWidth > 768) {
      document.querySelectorAll('[data-parallax]').forEach(function (el) {
        var speed = parseFloat(el.getAttribute('data-parallax') || '28');
        gsap.fromTo(el,
          { y: -speed * 0.4 },
          {
            y: speed * 0.6,
            ease: 'none',
            scrollTrigger: {
              trigger: el.closest('section') || el,
              start: 'top bottom',
              end: 'bottom top',
              scrub: 0.6
            }
          }
        );
      });
    }

    /* Trace progressif SVG (processus 3 temps) */
    document.querySelectorAll('[data-draw-path]').forEach(function (pathEl) {
      if (typeof pathEl.getTotalLength !== 'function') return;
      var len = pathEl.getTotalLength();
      pathEl.style.strokeDasharray = len;
      pathEl.style.strokeDashoffset = len;
      gsap.to(pathEl, {
        strokeDashoffset: 0,
        ease: 'none',
        scrollTrigger: {
          trigger: pathEl.closest('section') || pathEl,
          start: 'top 75%',
          end: 'bottom 65%',
          scrub: 0.4
        }
      });
    });

    /* Compteur anime tabulaire [data-counter-target] */
    document.querySelectorAll('[data-counter-target]').forEach(function (el) {
      var target = parseFloat(el.getAttribute('data-counter-target'));
      if (!isFinite(target)) return;
      var prefix = el.getAttribute('data-counter-prefix') || '';
      var suffix = el.getAttribute('data-counter-suffix') || '';
      var obj = { val: 0 };
      gsap.to(obj, {
        val: target,
        duration: 1.15,
        ease: 'power2.out',
        scrollTrigger: {
          trigger: el,
          start: 'top 88%',
          once: true
        },
        onUpdate: function () {
          el.textContent = prefix + Math.round(obj.val).toLocaleString('fr-FR') + suffix;
        }
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initMotion);
  } else {
    initMotion();
  }
})();
