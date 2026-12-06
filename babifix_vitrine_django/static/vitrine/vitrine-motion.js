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
    var frameBaseMob = canvas.getAttribute('data-frame-base') || '/static/vitrine/media/villa_frames/';
    var frameBaseHd = canvas.getAttribute('data-frame-base-hd') || '';
    var annotationsUrl = canvas.getAttribute('data-annotations-url') || '';
    var frameVer = canvas.getAttribute('data-frame-ver') || '20261206a';
    var totalFrames = parseInt(canvas.getAttribute('data-frame-count') || '360', 10);
    if (!totalFrames || totalFrames < 1) totalFrames = 360;

    var conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    var slowNet = !!(conn && (conn.saveData || /2g/i.test(conn.effectiveType || '')));
    var useHdTier = Boolean(frameBaseHd && window.innerWidth >= 920 && !slowNet);
    var frameBase = useHdTier ? frameBaseHd : frameBaseMob;

    var images = new Array(totalFrames + 1);
    var loaded = new Array(totalFrames + 1);
    var currentFrameFloat = 1;
    var lastDrawnExact = 1;
    var annotLabels = [];

    function pad3(n) {
      if (n < 10) return '00' + n;
      if (n < 100) return '0' + n;
      return String(n);
    }

    function frameUrl(idx) {
      return frameBase + 'f_' + pad3(idx) + '.webp?v=' + frameVer;
    }

    function syncCanvasResolution() {
      var host = pinWrap || canvas;
      var rect = host.getBoundingClientRect();
      var cssW = Math.max(320, Math.round(rect.width || window.innerWidth));
      var cssH = Math.max(240, Math.round(rect.height || window.innerHeight));
      var rawDpr = window.devicePixelRatio || 1;
      var dpr = useHdTier ? Math.min(rawDpr, 1.5) : Math.min(rawDpr, 2.0);
      var maxEdge = useHdTier ? 1920 : 1200;
      var scaleCap = Math.min(1, maxEdge / Math.max(cssW * dpr, cssH * dpr));
      var nextW = Math.max(320, Math.round(cssW * dpr * scaleCap));
      var nextH = Math.max(240, Math.round(cssH * dpr * scaleCap));
      if (canvas.width !== nextW || canvas.height !== nextH) {
        canvas.width = nextW;
        canvas.height = nextH;
      }
      return { cw: nextW, ch: nextH, cssW: cssW, cssH: cssH };
    }

    function drawCoverImage(img) {
      var dims = syncCanvasResolution();
      var cw = dims.cw;
      var ch = dims.ch;
      var iw = img.naturalWidth || cw;
      var ih = img.naturalHeight || ch;
      var scale = Math.max(cw / iw, ch / ih);
      var dw = iw * scale;
      var dh = ih * scale;
      var dx = (cw - dw) * 0.5;
      var dy = (ch - dh) * 0.5;
      ctx.drawImage(img, dx, dy, dw, dh);
      return { cw: cw, ch: ch, dx: dx, dy: dy, dw: dw, dh: dh };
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

    function drawRoundRectPath(c, x, y, w, h, r) {
      var rad = Math.min(r, w * 0.5, h * 0.5);
      c.beginPath();
      c.moveTo(x + rad, y);
      c.lineTo(x + w - rad, y);
      c.quadraticCurveTo(x + w, y, x + w, y + rad);
      c.lineTo(x + w, y + h - rad);
      c.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
      c.lineTo(x + rad, y + h);
      c.quadraticCurveTo(x, y + h, x, y + h - rad);
      c.lineTo(x, y + rad);
      c.quadraticCurveTo(x, y, x + rad, y);
      c.closePath();
    }

    function interpolateTrack(trackMap, frameFloat) {
      var fLo = Math.max(1, Math.min(totalFrames, Math.floor(frameFloat)));
      var fHi = Math.max(1, Math.min(totalFrames, Math.ceil(frameFloat)));
      var a = trackMap[fLo];
      var b = trackMap[fHi];
      if (!a && !b) return null;
      if (a && !b) {
        var tOnly = frameFloat - fLo;
        return tOnly > 0.5 ? null : a;
      }
      if (!a && b) {
        var tB = frameFloat - fLo;
        return tB < 0.5 ? null : b;
      }
      if (fLo === fHi) return a;
      var t = frameFloat - fLo;
      return [
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t
      ];
    }

    function drawSpatialAnnotations(metrics, frameFloat) {
      if (!annotLabels.length || !metrics) return;
      var cw = metrics.cw;
      var ch = metrics.ch;
      var isCompact = cw < 760;
      var titleSize = Math.round(Math.max(11, Math.min(14, cw * (isCompact ? 0.021 : 0.011))));
      var subSize = Math.round(Math.max(10, titleSize - 2));
      var padX = Math.round(titleSize * 0.85);
      var padY = Math.round(titleSize * 0.52);
      var lineGap = Math.round(titleSize * 0.35);
      var pillH = padY * 2 + titleSize + lineGap + subSize;
      var margin = Math.round(Math.max(10, cw * 0.015));

      ctx.save();
      ctx.textBaseline = 'top';

      for (var i = 0; i < annotLabels.length; i++) {
        var item = annotLabels[i];
        var pt = interpolateTrack(item.byFrame, frameFloat);
        if (!pt || pt[2] <= 0.02) continue;

        var ax = metrics.dx + pt[0] * metrics.dw;
        var ay = metrics.dy + pt[1] * metrics.dh;
        if (ax < -20 || ax > cw + 20 || ay < -20 || ay > ch + 20) continue;

        var dotX = Math.max(margin, Math.min(cw - margin, ax));
        var dotY = Math.max(margin, Math.min(ch - margin, ay));
        var alpha = Math.max(0, Math.min(1, pt[2]));

        ctx.font = '700 ' + titleSize + 'px "Plus Jakarta Sans", system-ui, sans-serif';
        var wTitle = ctx.measureText(item.role).width;
        ctx.font = '600 ' + subSize + 'px "Plus Jakarta Sans", system-ui, sans-serif';
        var wSub = ctx.measureText(item.action).width;
        var pillW = Math.ceil(Math.max(wTitle, wSub) + padX * 2);

        var placeRight = dotX < cw * 0.56;
        var placeBelow = dotY < ch * 0.24;
        var leadX = Math.round(Math.max(16, cw * 0.018)) * (placeRight ? 1 : -1);
        var leadY = Math.round(Math.max(18, ch * 0.028)) * (placeBelow ? 1 : -1);
        var elbowX = dotX + leadX;
        var elbowY = dotY + leadY;

        var boxX = placeRight ? elbowX : elbowX - pillW;
        var boxY = placeBelow ? elbowY : elbowY - pillH;
        boxX = Math.max(margin, Math.min(cw - margin - pillW, boxX));
        boxY = Math.max(margin, Math.min(ch - margin - pillH, boxY));

        var anchorBoxX = placeRight ? boxX : boxX + pillW;
        var anchorBoxY = boxY + pillH * 0.5;

        ctx.globalAlpha = alpha;

        // Ligne directrice fine (1px) vers le prestataire
        ctx.strokeStyle = 'rgba(186, 230, 253, 0.85)';
        ctx.lineWidth = Math.max(1, cw / 1400);
        ctx.beginPath();
        ctx.moveTo(dotX, dotY);
        ctx.lineTo(elbowX, elbowY);
        ctx.lineTo(anchorBoxX, anchorBoxY);
        ctx.stroke();

        // Point d ancrage 5D (halo + coeur lumineux)
        ctx.fillStyle = 'rgba(56, 189, 248, 0.32)';
        ctx.beginPath();
        ctx.arc(dotX, dotY, Math.max(5.5, titleSize * 0.45), 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = '#38bdf8';
        ctx.beginPath();
        ctx.arc(dotX, dotY, Math.max(2.6, titleSize * 0.22), 0, Math.PI * 2);
        ctx.fill();

        // Cartouche sobre Babifix (#0B1B34 haute lisibilite WCAG >= 8:1)
        drawRoundRectPath(ctx, boxX, boxY, pillW, pillH, Math.round(titleSize * 0.55));
        ctx.fillStyle = 'rgba(11, 27, 52, 0.90)';
        ctx.fill();
        ctx.lineWidth = 1;
        ctx.strokeStyle = 'rgba(125, 211, 252, 0.42)';
        ctx.stroke();

        ctx.fillStyle = '#f8fafc';
        ctx.font = '700 ' + titleSize + 'px "Plus Jakarta Sans", system-ui, sans-serif';
        ctx.fillText(item.role, boxX + padX, boxY + padY);

        ctx.fillStyle = '#7dd3fc';
        ctx.font = '600 ' + subSize + 'px "Plus Jakarta Sans", system-ui, sans-serif';
        ctx.fillText(item.action, boxX + padX, boxY + padY + titleSize + lineGap);
      }

      ctx.restore();
    }

    function renderFrame(frameFloat) {
      var clampedFloat = Math.max(1, Math.min(totalFrames, frameFloat));
      var clampedInt = Math.round(clampedFloat);
      currentFrameFloat = clampedFloat;
      lastDrawnExact = clampedInt;
      var img = findNearestLoaded(clampedInt);
      var metrics = null;
      if (img) {
        metrics = drawCoverImage(img);
      } else {
        var dims = syncCanvasResolution();
        metrics = { cw: dims.cw, ch: dims.ch, dx: 0, dy: 0, dw: dims.cw, dh: dims.ch };
      }
      drawSpatialAnnotations(metrics, clampedFloat);
    }

    if (annotationsUrl && typeof window.fetch === 'function') {
      window.fetch(annotationsUrl)
        .then(function (res) { return res.ok ? res.json() : null; })
        .then(function (payload) {
          if (!payload || !Array.isArray(payload.labels)) return;
          annotLabels = payload.labels.map(function (lbl) {
            var map = {};
            var frames = Array.isArray(lbl.frames) ? lbl.frames : [];
            for (var j = 0; j < frames.length; j++) {
              var entry = frames[j];
              map[entry[0]] = [entry[1], entry[2], entry[3]];
            }
            return {
              id: lbl.id || '',
              role: lbl.role || '',
              action: lbl.action || '',
              byFrame: map
            };
          });
          renderFrame(currentFrameFloat);
        })
        .catch(function () {});
    }

    /* Prechargement progressif : keyframes (pas de 8) en priorite, puis reste par vagues */
    var stepPriority = 8;
    var queue = [];
    for (var k = 1; k <= totalFrames; k += stepPriority) {
      queue.push(k);
    }
    if (queue[queue.length - 1] !== totalFrames) queue.push(totalFrames);
    for (var m = 1; m <= totalFrames; m++) {
      if ((m - 1) % stepPriority !== 0 && m !== totalFrames) queue.push(m);
    }

    var cursor = 0;
    var inflight = 0;
    var MAX_CONCURRENT = useHdTier ? 6 : 4;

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
            if (idx === lastDrawnExact || (idx === 1 && lastDrawnExact === 1) || Math.abs(idx - lastDrawnExact) <= 4) {
              renderFrame(currentFrameFloat);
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

    var scrollRaf = 0;
    function syncFromStickyScroll() {
      scrollRaf = 0;
      var rect = section.getBoundingClientRect();
      var travel = Math.max(1, section.offsetHeight - window.innerHeight);
      var p = Math.max(0, Math.min(1, -rect.top / travel));
      var targetFloat = 1 + p * (totalFrames - 1);
      if (Math.abs(targetFloat - currentFrameFloat) >= 0.05) {
        renderFrame(targetFloat);
      }
    }

    window.addEventListener('scroll', function () {
      if (!scrollRaf) {
        scrollRaf = requestAnimationFrame(syncFromStickyScroll);
      }
    }, { passive: true });
    window.addEventListener('resize', function () {
      useHdTier = Boolean(frameBaseHd && window.innerWidth >= 920 && !slowNet);
      syncCanvasResolution();
      renderFrame(currentFrameFloat);
    }, { passive: true });

    renderFrame(1);
    syncFromStickyScroll();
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
