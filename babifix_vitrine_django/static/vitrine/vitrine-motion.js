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
    if (!section) return;

    var pinWrap = section.querySelector('.villa-3d-pin');
    var camera = section.querySelector('.villa-3d-camera');
    var portal = section.querySelector('.villa-portal-gate');
    var rooms = Array.prototype.slice.call(section.querySelectorAll('.villa-room'));
    var navBtns = Array.prototype.slice.call(section.querySelectorAll('.villa-step-btn'));
    var progFill = section.querySelector('.villa-prog-fill');
    var tunnelGrid = section.querySelector('.villa-tunnel-lines');

    if (!rooms.length || !pinWrap || !camera) return;

    /* Sur mobile / tablette tactile ou reduced-motion : mode galerie 3D tactile sans blocage scroll */
    if (reduced || !ScrollTrigger || window.innerWidth <= 900) {
      section.classList.add('villa-mobile-deck');
      rooms.forEach(function (rm, i) {
        rm.classList.toggle('is-active', i === 0);
      });
      navBtns.forEach(function (btn, idx) {
        btn.addEventListener('click', function () {
          rooms.forEach(function (rm, j) { rm.classList.toggle('is-active', j === idx); });
          navBtns.forEach(function (b, j) {
            b.classList.toggle('active', j === idx);
            b.setAttribute('aria-selected', j === idx ? 'true' : 'false');
          });
          if (progFill) progFill.style.width = (((idx + 1) / rooms.length) * 100) + '%';
          if (rooms[idx] && window.innerWidth <= 900) {
            rooms[idx].scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
          }
        });
      });
      return;
    }

    section.classList.add('villa-desktop-3d');

    /* Regard 5D souris dans la camera architecturale */
    if (finePointer) {
      var camRX = gsap.quickTo(camera, 'rotationX', { duration: 0.55, ease: 'power3.out' });
      var camRY = gsap.quickTo(camera, 'rotationY', { duration: 0.55, ease: 'power3.out' });
      var camX = gsap.quickTo(camera, 'x', { duration: 0.65, ease: 'power3.out' });
      var camY = gsap.quickTo(camera, 'y', { duration: 0.65, ease: 'power3.out' });

      pinWrap.addEventListener('mousemove', function (e) {
        var r = pinWrap.getBoundingClientRect();
        var nx = ((e.clientX - r.left) / r.width) - 0.5;
        var ny = ((e.clientY - r.top) / r.height) - 0.5;
        camRY(nx * 8.5);
        camRX(-ny * 6.5);
        camX(-nx * 18);
        camY(-ny * 12);
      }, { passive: true });

      pinWrap.addEventListener('mouseleave', function () {
        camRY(0);
        camRX(0);
        camX(0);
        camY(0);
      });
    }

    /* Calcul deterministe de la position Z de chaque piece en fonction du scroll [0..1] */
    var totalRooms = rooms.length;
    var activeIndex = -1;

    function renderDepth(p) {
      if (progFill) {
        progFill.style.width = Math.max(4, Math.min(100, p * 100)).toFixed(1) + '%';
      }

      /* Avancee optique dans le tunnel architectural */
      if (tunnelGrid) {
        var shiftZ = (p * 520) % 130;
        tunnelGrid.style.transform = 'translate3d(0, 0, ' + shiftZ.toFixed(1) + 'px)';
      }

      /* Phase d'ouverture du Portail Logo 3D (0.00 -> 0.19) */
      if (portal) {
        if (p < 0.19) {
          var gp = p / 0.19;
          var pScale = 1 + gp * 2.8;
          var pZ = gp * 680;
          var pOp = gp < 0.58 ? 1 : (1 - (gp - 0.58) / 0.42);
          portal.style.opacity = Math.max(0, pOp).toFixed(3);
          portal.style.transform = 'translate3d(0, 0, ' + pZ.toFixed(1) + 'px) scale(' + pScale.toFixed(3) + ')';
          portal.style.pointerEvents = gp > 0.35 ? 'none' : 'auto';
        } else {
          portal.style.opacity = '0';
          portal.style.pointerEvents = 'none';
          portal.style.transform = 'translate3d(0, 0, 720px) scale(3.8)';
        }
      }

      /* Progression Z à travers les 4 pieces (0.07 -> 1.00) */
      var rp = Math.max(0, (p - 0.07) / 0.93);
      /* roomCursor va de 0 (Jardin) a 3 (Salon Serenite) */
      var roomCursor = rp * (totalRooms - 1);
      var nearestIdx = Math.max(0, Math.min(totalRooms - 1, Math.round(roomCursor)));

      if (nearestIdx !== activeIndex) {
        activeIndex = nearestIdx;
        navBtns.forEach(function (b, idx) {
          var on = idx === activeIndex;
          b.classList.toggle('active', on);
          b.setAttribute('aria-selected', on ? 'true' : 'false');
        });
      }

      rooms.forEach(function (room, i) {
        /* delta = distance par rapport a la camera :
           delta > 0 : la piece est encore devant au loin (z negatif)
           delta = 0 : nous sommes au coeur de la piece (z = 0, netteté 100%)
           delta < 0 : nous avons traverse la piece, elle passe autour de nous (z positif) */
        var delta = i - roomCursor;
        var zPos = -delta * 860;
        var yPos = delta * 22;
        var opacity = 0;
        var scale = 1;

        if (delta > 1.35 || delta < -0.95) {
          opacity = 0;
          room.style.visibility = 'hidden';
          room.style.pointerEvents = 'none';
          return;
        }

        room.style.visibility = 'visible';

        if (delta >= 0) {
          /* Approche depuis le fond */
          opacity = Math.max(0, 1 - Math.pow(delta / 1.25, 1.35));
          scale = 1 - delta * 0.08;
        } else {
          /* Traversee vers l'avant (sauf derniere piece qui reste ancree en fin de course) */
          if (i === totalRooms - 1) {
            zPos = 0;
            yPos = 0;
            opacity = 1;
            scale = 1;
          } else {
            var pass = Math.abs(delta);
            opacity = Math.max(0, 1 - (pass / 0.82));
            scale = 1 + pass * 0.22;
          }
        }

        room.style.opacity = opacity.toFixed(3);
        room.style.transform = 'translate3d(0, ' + yPos.toFixed(1) + 'px, ' + zPos.toFixed(1) + 'px) scale(' + scale.toFixed(3) + ')';
        room.style.pointerEvents = Math.abs(delta) < 0.38 ? 'auto' : 'none';
        room.classList.toggle('is-focused', Math.abs(delta) < 0.42);
      });
    }

    var st = ScrollTrigger.create({
      trigger: section,
      pin: pinWrap,
      start: 'top top',
      end: '+=2700',
      scrub: 0.75,
      anticipatePin: 1,
      onUpdate: function (self) {
        renderDepth(self.progress);
      }
    });

    renderDepth(0);

    /* Clic sur un bouton d'etape 01..04 -> deplacement fluide de la camera vers la piece */
    navBtns.forEach(function (btn, idx) {
      btn.addEventListener('click', function () {
        var targetRoomP = totalRooms > 1 ? (idx / (totalRooms - 1)) : 0;
        var targetGlobalP = idx === 0 ? 0.14 : (0.07 + targetRoomP * 0.91);
        var targetScrollY = st.start + (st.end - st.start) * targetGlobalP;
        window.scrollTo({ top: targetScrollY, behavior: 'smooth' });
      });
    });

    /* Bouton "Entrer dans la villa" sur le portail */
    var enterBtn = section.querySelector('[data-villa-enter]');
    if (enterBtn) {
      enterBtn.addEventListener('click', function () {
        var targetScrollY = st.start + (st.end - st.start) * 0.16;
        window.scrollTo({ top: targetScrollY, behavior: 'smooth' });
      });
    }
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
