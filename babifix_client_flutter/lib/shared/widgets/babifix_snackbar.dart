/// Notifications « toast » BABIFIX : remplacent les SnackBars Material par
/// défaut (jugées peu pro). Carte navy flottante, coins arrondis, liseré
/// coloré + icône dans une pastille, titre + message. Variantes
/// success / error / info / warning aux couleurs principales du projet.
import 'dart:async';

import 'package:flutter/material.dart';
import '../../babifix_design_system.dart';
import '../services/haptics_service.dart';

enum BabifixToastType { success, error, info, warning }

class _ToastConfig {
  const _ToastConfig(this.color, this.icon, this.defaultTitle);
  final Color color;
  final IconData icon;
  final String defaultTitle;
}

_ToastConfig _configFor(BabifixToastType type) {
  switch (type) {
    case BabifixToastType.success:
      return const _ToastConfig(
        Color(0xFF22C55E),
        Icons.check_circle_rounded,
        'Succès',
      );
    case BabifixToastType.error:
      return const _ToastConfig(
        Color(0xFFEF4444),
        Icons.error_rounded,
        'Erreur',
      );
    case BabifixToastType.warning:
      return const _ToastConfig(
        Color(0xFFF59E0B),
        Icons.warning_amber_rounded,
        'Attention',
      );
    case BabifixToastType.info:
      return const _ToastConfig(
        Color(0xFF4CC9F0),
        Icons.info_rounded,
        'Information',
      );
  }
}

OverlayEntry? _activeToastEntry;
Timer? _activeToastTimer;
VoidCallback? _activeReverseDismiss;

void _dismissTopToastImmediate() {
  _activeToastTimer?.cancel();
  _activeToastTimer = null;
  _activeReverseDismiss = null;
  try {
    _activeToastEntry?.remove();
  } catch (_) {}
  _activeToastEntry = null;
}

void _dismissTopToast() {
  _activeToastTimer?.cancel();
  _activeToastTimer = null;
  final rev = _activeReverseDismiss;
  if (rev != null) {
    _activeReverseDismiss = null;
    rev();
  } else {
    _dismissTopToastImmediate();
  }
}

/// Affiche une capsule discrete en HAUT de l'ecran avec retour haptique et entree glissee+scale.
void showBabifixToast(
  BuildContext context, {
  required String message,
  BabifixToastType type = BabifixToastType.info,
  String? title,
  Duration duration = const Duration(milliseconds: 2600),
}) {
  final overlay = Overlay.maybeOf(context, rootOverlay: true);
  if (overlay == null) return;
  final cfg = _configFor(type);
  _dismissTopToastImmediate();

  switch (type) {
    case BabifixToastType.success:
      HapticsService.medium();
    case BabifixToastType.error:
      HapticsService.heavy();
    case BabifixToastType.warning:
    case BabifixToastType.info:
      HapticsService.light();
  }

  final entry = OverlayEntry(
    builder: (ctx) => _BabifixTopToastWrapper(
      message: message,
      title: title ?? cfg.defaultTitle,
      cfg: cfg,
      onRegisterDismiss: (cb) => _activeReverseDismiss = cb,
      onDismissImmediate: _dismissTopToastImmediate,
    ),
  );
  _activeToastEntry = entry;
  overlay.insert(entry);
  _activeToastTimer = Timer(duration, _dismissTopToast);
}

class _BabifixTopToastWrapper extends StatefulWidget {
  const _BabifixTopToastWrapper({
    required this.message,
    required this.title,
    required this.cfg,
    required this.onRegisterDismiss,
    required this.onDismissImmediate,
  });

  final String message;
  final String title;
  final _ToastConfig cfg;
  final void Function(VoidCallback) onRegisterDismiss;
  final VoidCallback onDismissImmediate;

  @override
  State<_BabifixTopToastWrapper> createState() => _BabifixTopToastWrapperState();
}

class _BabifixTopToastWrapperState extends State<_BabifixTopToastWrapper>
    with SingleTickerProviderStateMixin {
  late final AnimationController _ctrl;
  late final Animation<Offset> _slide;
  late final Animation<double> _fade;
  late final Animation<double> _scale;
  bool _closing = false;

  @override
  void initState() {
    super.initState();
    _ctrl = AnimationController(
      vsync: this,
      duration: BabifixDesign.durationFast,
    );
    final curved = CurvedAnimation(parent: _ctrl, curve: BabifixDesign.curveOut);
    _slide = Tween<Offset>(begin: const Offset(0, -1.0), end: Offset.zero)
        .animate(curved);
    _fade = curved;
    _scale = Tween<double>(begin: 0.95, end: 1.0).animate(curved);
    widget.onRegisterDismiss(_animateOut);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    if (reduce) {
      _ctrl.value = 1.0;
    } else if (_ctrl.status == AnimationStatus.dismissed) {
      _ctrl.forward();
    }
  }

  Future<void> _animateOut() async {
    if (_closing || !mounted) return;
    _closing = true;
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    if (!reduce) {
      try {
        await _ctrl.reverse();
      } catch (_) {}
    }
    widget.onDismissImmediate();
  }

  @override
  void dispose() {
    _ctrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final top = MediaQuery.of(context).padding.top;
    return Positioned(
      top: top + 10,
      left: 16,
      right: 16,
      child: SlideTransition(
        position: _slide,
        child: ScaleTransition(
          scale: _scale,
          child: FadeTransition(
            opacity: _fade,
            child: Dismissible(
              key: ValueKey('bx-toast-${widget.title}-${widget.message}'),
              direction: DismissDirection.up,
              onDismissed: (_) => widget.onDismissImmediate(),
              child: Material(
                color: Colors.transparent,
                child: GestureDetector(
                  onTap: _animateOut,
                  child: _BabifixToastCard(
                    message: widget.message,
                    title: widget.title,
                    cfg: widget.cfg,
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _BabifixToastCard extends StatelessWidget {
  const _BabifixToastCard({
    required this.message,
    required this.title,
    required this.cfg,
  });

  final String message;
  final String title;
  final _ToastConfig cfg;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(16),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.35),
            blurRadius: 18,
            offset: const Offset(0, 8),
          ),
        ],
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(16),
        child: ColoredBox(
          color: const Color(0xFF0B1B34),
          child: IntrinsicHeight(
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                // Liseré coloré à gauche
                Container(width: 5, color: cfg.color),
                Expanded(
                  child: Padding(
                    padding: const EdgeInsets.fromLTRB(12, 12, 14, 12),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Container(
                          width: 38,
                          height: 38,
                          decoration: BoxDecoration(
                            color: cfg.color.withValues(alpha: 0.16),
                            shape: BoxShape.circle,
                          ),
                          child: Icon(cfg.icon, color: cfg.color, size: 21),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            mainAxisAlignment: MainAxisAlignment.center,
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                title,
                                style: const TextStyle(
                                  color: Colors.white,
                                  fontWeight: FontWeight.w700,
                                  fontSize: 13.5,
                                  height: 1.1,
                                ),
                              ),
                              const SizedBox(height: 3),
                              Text(
                                message,
                                style: const TextStyle(
                                  color: Colors.white70,
                                  fontSize: 12.5,
                                  height: 1.3,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
