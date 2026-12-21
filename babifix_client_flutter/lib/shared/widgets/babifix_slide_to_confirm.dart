import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../babifix_design_system.dart';
import 'babifix_ring_loader.dart';

/// Bouton glisser pour confirmer BABIFIX.
/// Pleine largeur explicite, double couche texte a fort contraste (WCAG AA),
/// suivi 1:1 sans latence sur iOS/Android, gestion de `onHorizontalDragCancel`
/// et remise a zero garantie en `try/finally`.
class BabifixSlideToConfirm extends StatefulWidget {
  const BabifixSlideToConfirm({
    super.key,
    required this.label,
    required this.onConfirmed,
    this.color = const Color(0xFF059669),
    this.icon = Icons.payments_rounded,
    this.confirmingLabel = 'Confirmation en cours...',
    this.confirmedLabel = 'Confirme',
    this.height = 56,
  });

  final String label;
  final String confirmingLabel;
  final String confirmedLabel;
  final FutureOr<dynamic> Function() onConfirmed;
  final Color color;
  final IconData icon;
  final double height;

  @override
  State<BabifixSlideToConfirm> createState() => _BabifixSlideToConfirmState();
}

class _BabifixSlideToConfirmState extends State<BabifixSlideToConfirm>
    with SingleTickerProviderStateMixin {
  static const double _kTriggerProgress = 0.78;

  double _dx = 0;
  bool _dragging = false;
  bool _busy = false;
  bool _done = false;
  bool _snappedThreshold = false;

  late final AnimationController _hintCtrl = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 1450),
  );

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    if (reduce) {
      if (_hintCtrl.isAnimating) _hintCtrl.stop();
      _hintCtrl.value = 0.0;
    } else if (!_hintCtrl.isAnimating) {
      _hintCtrl.repeat();
    }
  }

  @override
  void dispose() {
    _hintCtrl.dispose();
    super.dispose();
  }

  void _resetSlider() {
    if (!mounted) return;
    setState(() {
      _dragging = false;
      _dx = 0;
      _snappedThreshold = false;
    });
  }

  @override
  Widget build(BuildContext context) {
    final isDark = BabifixDesign.isDark(context);
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    final h = widget.height;
    final thumb = h - 8;

    final darkInk =
        Color.lerp(widget.color, const Color(0xFF052E16), 0.52) ?? widget.color;
    final trackBg = isDark
        ? widget.color.withValues(alpha: 0.20)
        : Color.alphaBlend(widget.color.withValues(alpha: 0.11), Colors.white);
    final borderCol = isDark
        ? widget.color.withValues(alpha: 0.55)
        : darkInk.withValues(alpha: 0.35);

    return SizedBox(
      width: double.infinity,
      height: h,
      child: LayoutBuilder(
        builder: (context, c) {
          final trackWidth = c.maxWidth.isFinite && c.maxWidth > 0
              ? c.maxWidth
              : (MediaQuery.sizeOf(context).width - 40).clamp(220.0, 640.0);
          final maxDx = (trackWidth - thumb - 8).clamp(0.0, double.infinity);
          final clampedDx = _dx.clamp(0.0, maxDx);
          final progress = maxDx > 0 ? (clampedDx / maxDx).clamp(0.0, 1.0) : 0.0;
          final fillWidth = (_done || _busy)
              ? trackWidth
              : (clampedDx + thumb + 4).clamp(thumb + 4, trackWidth);

          Future<void> finish() async {
            if (_busy || _done) return;
            HapticFeedback.mediumImpact();
            setState(() {
              _dragging = false;
              _busy = true;
              _dx = maxDx;
            });
            var confirmed = false;
            try {
              final res = await widget.onConfirmed();
              confirmed = res is bool ? res : true;
              if (confirmed && mounted) {
                HapticFeedback.heavyImpact();
                setState(() {
                  _done = true;
                  _busy = false;
                  _dx = maxDx;
                });
              }
            } catch (_) {
              confirmed = false;
            } finally {
              if (mounted && !confirmed) {
                setState(() {
                  _busy = false;
                  _dragging = false;
                  _dx = 0;
                  _snappedThreshold = false;
                });
              }
            }
          }

          final activeLabel = _busy
              ? widget.confirmingLabel
              : (_done ? widget.confirmedLabel : widget.label);

          Widget buildLabel(Color textColor) {
            return SizedBox(
              width: trackWidth,
              height: h,
              child: Padding(
                padding: EdgeInsets.only(left: thumb + 14, right: 38),
                child: Center(
                  child: FittedBox(
                    fit: BoxFit.scaleDown,
                    child: Text(
                      activeLabel,
                      maxLines: 1,
                      softWrap: false,
                      style: TextStyle(
                        color: textColor,
                        fontWeight: FontWeight.w800,
                        fontSize: 13.5,
                        letterSpacing: -0.1,
                      ),
                    ),
                  ),
                ),
              ),
            );
          }

          final animDur = (_dragging || reduce)
              ? Duration.zero
              : const Duration(milliseconds: 240);

          return Semantics(
            button: true,
            label: widget.label,
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onHorizontalDragStart: (_busy || _done)
                  ? null
                  : (details) {
                      HapticFeedback.selectionClick();
                      setState(() => _dragging = true);
                    },
              onHorizontalDragUpdate: (_busy || _done)
                  ? null
                  : (d) {
                      final next = (_dx + d.delta.dx).clamp(0.0, maxDx);
                      final p = maxDx > 0 ? next / maxDx : 0.0;
                      if (p >= _kTriggerProgress && !_snappedThreshold) {
                        _snappedThreshold = true;
                        HapticFeedback.selectionClick();
                      } else if (p < (_kTriggerProgress - 0.08) &&
                          _snappedThreshold) {
                        _snappedThreshold = false;
                      }
                      setState(() {
                        _dragging = true;
                        _dx = next;
                      });
                    },
              onHorizontalDragEnd: (_busy || _done)
                  ? null
                  : (details) {
                      final currentProgress =
                          maxDx > 0 ? (_dx / maxDx).clamp(0.0, 1.0) : 0.0;
                      final vx = details.velocity.pixelsPerSecond.dx;
                      if (currentProgress >= _kTriggerProgress ||
                          (vx > 480 && currentProgress >= 0.45)) {
                        finish();
                      } else {
                        _resetSlider();
                      }
                    },
              onHorizontalDragCancel: (_busy || _done) ? null : _resetSlider,
              child: Container(
                width: trackWidth,
                height: h,
                decoration: BoxDecoration(
                  color: trackBg,
                  borderRadius: BorderRadius.circular(h / 2),
                  border: Border.all(
                    color: progress > 0.08 ? widget.color : borderCol,
                    width: 1.4,
                  ),
                ),
                clipBehavior: Clip.antiAlias,
                child: Stack(
                  alignment: Alignment.centerLeft,
                  children: [
                    // Barre de progression solide sous le libelle
                    AnimatedContainer(
                      duration: animDur,
                      curve: Curves.easeOutCubic,
                      width: fillWidth,
                      height: h,
                      decoration: BoxDecoration(
                        color: widget.color,
                        borderRadius: BorderRadius.circular(h / 2),
                      ),
                    ),

                    // Libelle unique a fort contraste (WCAG AA sur fond clair, sombre ou rempli)
                    buildLabel(
                      (_done || _busy || isDark || progress > 0.35)
                          ? Colors.white
                          : darkInk,
                    ),

                    // Chevrons directionnels animes a droite
                    if (!_busy && !_done)
                      Positioned(
                        right: 12,
                        child: Opacity(
                          opacity: (1 - progress * 2.4).clamp(0.0, 1.0),
                          child: RepaintBoundary(
                            child: reduce
                                ? Icon(
                                    Icons.keyboard_double_arrow_right_rounded,
                                    color: isDark ? Colors.white70 : darkInk,
                                    size: 20,
                                  )
                                : AnimatedBuilder(
                                    animation: _hintCtrl,
                                    builder: (_, __) {
                                      final t = _hintCtrl.value;
                                      return Row(
                                        mainAxisSize: MainAxisSize.min,
                                        children: List.generate(2, (i) {
                                          final phase = ((t - i * 0.22) % 1.0);
                                          final op = (phase < 0.5
                                                  ? phase * 2
                                                  : (1 - phase) * 2)
                                              .clamp(0.28, 0.95);
                                          return Opacity(
                                            opacity: op,
                                            child: Icon(
                                              Icons.chevron_right_rounded,
                                              color: isDark
                                                  ? Colors.white
                                                  : darkInk,
                                              size: 18,
                                            ),
                                          );
                                        }),
                                      );
                                    },
                                  ),
                          ),
                        ),
                      ),

                    // Curseur circulaire blanc
                    AnimatedPositioned(
                      duration: animDur,
                      curve: Curves.easeOutCubic,
                      left: 4 + ((_done || _busy) ? maxDx : clampedDx),
                      top: 4,
                      child: Container(
                        width: thumb,
                        height: thumb,
                        decoration: BoxDecoration(
                          color: Colors.white,
                          shape: BoxShape.circle,
                          border: Border.all(
                            color: Colors.black.withValues(alpha: 0.08),
                          ),
                          boxShadow: [
                            BoxShadow(
                              color: Colors.black.withValues(alpha: 0.16),
                              blurRadius: 6,
                              offset: const Offset(0, 2),
                            ),
                          ],
                        ),
                        child: _busy
                            ? Center(
                                child: BabifixRingLoader.mono(
                                  size: 22,
                                  color: widget.color,
                                ),
                              )
                            : Icon(
                                _done ? Icons.check_rounded : widget.icon,
                                color: darkInk,
                                size: 22,
                              ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          );
        },
      ),
    );
  }
}
