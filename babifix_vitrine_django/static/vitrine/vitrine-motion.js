/* ============================================================================
   BABIFIX VITRINE : MOTEUR CHOREGRAPHIQUE GSAP + SCROLLTRIGGER
   Auto-heberge, respectueux de prefers-reduced-motion et performant en 4G mobile.
   Zero tiret cadratin.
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
  }

  /* Initialisation GSAP + ScrollTrigger */
  function initMotion() {
    if (reduced || typeof window.gsap === 'undefined') {
      document.documentElement.classList.add('bx-motion-reduced');
      return;
    }

    var gsap = window.gsap;
    var ScrollTrigger = window.ScrollTrigger;
    if (ScrollTrigger) {
      gsap.registerPlugin(ScrollTrigger);
    }

    /* Entree immediate du hero (sans bloquer l'affichage initial) */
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
        y: 20,
        opacity: 0,
        duration: 0.6,
        stagger: 0.075,
        ease: 'power3.out',
        clearProps: 'transform,opacity',
        scrollTrigger: {
          trigger: group,
          start: 'top 85%',
          once: true
        }
      });
    });

    /* Parallaxe legere des calques visuels (desktop / tablette uniquement pour fluidite mobile) */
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
