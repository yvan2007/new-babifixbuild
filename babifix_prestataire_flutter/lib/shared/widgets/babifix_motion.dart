import 'dart:ui' show ImageFilter;
import 'package:flutter/material.dart';
import '../../babifix_design_system.dart';
import '../services/haptics_service.dart';

/// Etats multi-phase d'une action critique (Bouton / Validation / Envoi).
enum BabifixActionState {
  idle,
  loading,
  success,
  error,
}

/// Morphing organique d'icone ou de label via flou transitoire + micro-scale + fade.
/// Evite tout changement sec qui donnerait une impression de bug visuel.
class BabifixBlurMorph extends StatelessWidget {
  const BabifixBlurMorph({
    super.key,
    required this.child,
    this.duration = BabifixDesign.durationFast,
    this.blurSigma = 2.6,
    this.minScale = 0.84,
  });

  final Widget child;
  final Duration duration;
  final double blurSigma;
  final double minScale;

  @override
  Widget build(BuildContext context) {
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    final effectiveDuration = reduce ? Duration.zero : duration;

    return AnimatedSwitcher(
      duration: effectiveDuration,
      switchInCurve: BabifixDesign.curveOut,
      switchOutCurve: BabifixDesign.curveOut,
      transitionBuilder: (widget, anim) {
        if (reduce) return widget;
        return AnimatedBuilder(
          animation: anim,
          builder: (ctx, inner) {
            final t = anim.value.clamp(0.0, 1.0);
            final sigma = blurSigma * (1.0 - t);
            final scale = minScale + (1.0 - minScale) * t;
            Widget result = Opacity(
              opacity: t,
              child: Transform.scale(scale: scale, child: inner),
            );
            if (sigma > 0.15) {
              result = ImageFiltered(
                imageFilter: ImageFilter.blur(sigmaX: sigma, sigmaY: sigma),
                child: result,
              );
            }
            return result;
          },
          child: widget,
        );
      },
      child: child,
    );
  }
}

/// Croissance fluide d'un conteneur lors du changement de contenu ou d'etat.
class BabifixGrowSwitch extends StatelessWidget {
  const BabifixGrowSwitch({
    super.key,
    required this.child,
    this.duration = BabifixDesign.durationStandard,
    this.alignment = Alignment.topCenter,
  });

  final Widget child;
  final Duration duration;
  final AlignmentGeometry alignment;

  @override
  Widget build(BuildContext context) {
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    final eff = reduce ? Duration.zero : duration;

    return AnimatedSize(
      duration: eff,
      curve: BabifixDesign.curveOut,
      alignment: alignment,
      clipBehavior: Clip.none,
      child: AnimatedSwitcher(
        duration: reduce ? Duration.zero : BabifixDesign.durationFast,
        switchInCurve: BabifixDesign.curveOut,
        switchOutCurve: BabifixDesign.curveOut,
        transitionBuilder: (widget, anim) {
          if (reduce) return widget;
          return FadeTransition(
            opacity: anim,
            child: ScaleTransition(
              scale: Tween<double>(begin: 0.965, end: 1.0).animate(anim),
              child: widget,
            ),
          );
        },
        child: child,
      ),
    );
  }
}

/// Entree directionnelle glissee + scale (0.95 -> 1.0), sans simple fondu mou ni scale(0).
/// Duree finie strictement respectueuse de MediaQuery.disableAnimations (UI-04 safe).
class BabifixSlideEntrance extends StatefulWidget {
  const BabifixSlideEntrance({
    super.key,
    required this.child,
    this.delay = Duration.zero,
    this.duration = const Duration(milliseconds: 220),
    this.offset = const Offset(0, 0.045),
    this.initialScale = 0.955,
  });

  final Widget child;
  final Duration delay;
  final Duration duration;
  final Offset offset;
  final double initialScale;

  @override
  State<BabifixSlideEntrance> createState() => _BabifixSlideEntranceState();
}

class _BabifixSlideEntranceState extends State<BabifixSlideEntrance>
    with SingleTickerProviderStateMixin {
  late final AnimationController _ctrl;
  late final Animation<double> _curved;
  bool _started = false;

  @override
  void initState() {
    super.initState();
    _ctrl = AnimationController(vsync: this, duration: widget.duration);
    _curved = CurvedAnimation(parent: _ctrl, curve: BabifixDesign.curveOut);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    if (reduce) {
      _ctrl.value = 1.0;
      return;
    }
    if (widget.delay == Duration.zero) {
      _ctrl.forward();
    } else {
      Future<void>.delayed(widget.delay, () {
        if (mounted) _ctrl.forward();
      });
    }
  }

  @override
  void dispose() {
    _ctrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    if (reduce) return widget.child;

    return FadeTransition(
      opacity: _curved,
      child: SlideTransition(
        position: Tween<Offset>(
          begin: widget.offset,
          end: Offset.zero,
        ).animate(_curved),
        child: ScaleTransition(
          scale: Tween<double>(
            begin: widget.initialScale,
            end: 1.0,
          ).animate(_curved),
          child: widget.child,
        ),
      ),
    );
  }
}

/// Met un seul element en avant en assombrissant doucement les elements secondaires.
class BabifixFocusDimmer extends StatelessWidget {
  const BabifixFocusDimmer({
    super.key,
    required this.isDimmed,
    required this.child,
    this.dimmedOpacity = 0.46,
  });

  final bool isDimmed;
  final Widget child;
  final double dimmedOpacity;

  @override
  Widget build(BuildContext context) {
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    return IgnorePointer(
      ignoring: isDimmed,
      child: AnimatedOpacity(
        opacity: isDimmed ? dimmedOpacity : 1.0,
        duration: reduce ? Duration.zero : BabifixDesign.durationFast,
        curve: BabifixDesign.curveOut,
        child: child,
      ),
    );
  }
}

/// Retour tactile et echelle legere (0.97) pour toute carte ou bouton custom.
class BabifixPressFeedback extends StatefulWidget {
  const BabifixPressFeedback({
    super.key,
    required this.child,
    this.onTap,
    this.hapticSelection = true,
    this.pressedScale = 0.97,
  });

  final Widget child;
  final VoidCallback? onTap;
  final bool hapticSelection;
  final double pressedScale;

  @override
  State<BabifixPressFeedback> createState() => _BabifixPressFeedbackState();
}

class _BabifixPressFeedbackState extends State<BabifixPressFeedback> {
  bool _pressed = false;

  @override
  Widget build(BuildContext context) {
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    final enabled = widget.onTap != null;

    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTapDown: enabled ? (_) => setState(() => _pressed = true) : null,
      onTapUp: enabled ? (_) => setState(() => _pressed = false) : null,
      onTapCancel: () {
        if (_pressed) setState(() => _pressed = false);
      },
      onTap: enabled
          ? () {
              if (widget.hapticSelection) {
                HapticsService.selection();
              } else {
                HapticsService.light();
              }
              widget.onTap!();
            }
          : null,
      child: AnimatedScale(
        scale: (_pressed && enabled && !reduce) ? widget.pressedScale : 1.0,
        duration: reduce ? Duration.zero : BabifixDesign.durationTap,
        curve: BabifixDesign.curveOut,
        child: widget.child,
      ),
    );
  }
}
