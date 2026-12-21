/// AnimatedListItem : entree directionnelle glissee + micro-scale respectant disableAnimations.
import 'dart:async';
import 'package:flutter/material.dart';
import '../../babifix_design_system.dart';

class AnimatedListItem extends StatefulWidget {
  final int index;
  final Widget child;
  final Duration duration;
  final Duration delayPerIndex;
  final int maxStagger;
  final Offset slideFrom;

  const AnimatedListItem({
    super.key,
    required this.index,
    required this.child,
    this.duration = const Duration(milliseconds: 220),
    this.delayPerIndex = const Duration(milliseconds: 35),
    this.maxStagger = 10,
    this.slideFrom = const Offset(0, 0.045),
  });

  @override
  State<AnimatedListItem> createState() => _AnimatedListItemState();
}

class _AnimatedListItemState extends State<AnimatedListItem>
    with SingleTickerProviderStateMixin {
  late AnimationController _ctrl;
  Timer? _delayTimer;
  bool _started = false;

  @override
  void initState() {
    super.initState();
    _ctrl = AnimationController(vsync: this, duration: widget.duration);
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
    final i = widget.index.clamp(0, widget.maxStagger);
    final delay = widget.delayPerIndex * i;
    if (delay == Duration.zero) {
      _ctrl.forward();
    } else {
      _delayTimer = Timer(delay, () {
        if (mounted) _ctrl.forward();
      });
    }
  }

  @override
  void dispose() {
    _delayTimer?.cancel();
    _ctrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    if (reduce) return widget.child;
    final curved = CurvedAnimation(parent: _ctrl, curve: BabifixDesign.curveOut);
    return FadeTransition(
      opacity: curved,
      child: SlideTransition(
        position: Tween<Offset>(
          begin: widget.slideFrom,
          end: Offset.zero,
        ).animate(curved),
        child: ScaleTransition(
          scale: Tween<double>(begin: 0.96, end: 1.0).animate(curved),
          child: widget.child,
        ),
      ),
    );
  }
}
