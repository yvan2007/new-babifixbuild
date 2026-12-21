import 'dart:ui' show ImageFilter;
import 'package:flutter/material.dart';
import '../../babifix_design_system.dart';
import '../services/haptics_service.dart';

/// Fenetre modale inferieure unifiee BABIFIX (backdrop floute, poignee, croissance fluide, haptique).
Future<T?> showBabifixModalSheet<T>({
  required BuildContext context,
  required WidgetBuilder builder,
  bool isScrollControlled = true,
  bool useSafeArea = true,
  bool showHandle = true,
  Color? backgroundColor,
}) {
  HapticsService.light();
  final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;

  return showModalBottomSheet<T>(
    context: context,
    isScrollControlled: isScrollControlled,
    useSafeArea: useSafeArea,
    backgroundColor: Colors.transparent,
    barrierColor: Colors.black.withValues(alpha: 0.48),
    sheetAnimationStyle: AnimationStyle(
      duration: reduce ? Duration.zero : BabifixDesign.durationSheet,
      reverseDuration: reduce ? Duration.zero : BabifixDesign.durationFast,
      curve: BabifixDesign.curveOut,
      reverseCurve: BabifixDesign.curveOut,
    ),
    builder: (ctx) => BackdropFilter(
      filter: ImageFilter.blur(sigmaX: 4, sigmaY: 4),
      child: BabifixSheetFrame(
        backgroundColor: backgroundColor,
        showHandle: showHandle,
        child: builder(ctx),
      ),
    ),
  );
}

class BabifixSheetFrame extends StatelessWidget {
  const BabifixSheetFrame({
    super.key,
    required this.child,
    this.backgroundColor,
    this.padding,
    this.showHandle = true,
  });

  final Widget child;
  final Color? backgroundColor;
  final EdgeInsetsGeometry? padding;
  final bool showHandle;

  @override
  Widget build(BuildContext context) {
    final bg = backgroundColor ?? BabifixDesign.elevatedSurfaceOf(context);
    final border = BabifixDesign.borderOf(context);
    final bottomInset = MediaQuery.viewInsetsOf(context).bottom;
    final maxH = MediaQuery.sizeOf(context).height * 0.92;
    final reduce = MediaQuery.maybeDisableAnimationsOf(context) ?? false;

    return ConstrainedBox(
      constraints: BoxConstraints(maxHeight: maxH),
      child: Container(
        decoration: BoxDecoration(
          color: bg,
          borderRadius: const BorderRadius.vertical(top: Radius.circular(26)),
          border: Border(top: BorderSide(color: border, width: 1)),
        ),
        child: SafeArea(
          top: false,
          child: Padding(
            padding: EdgeInsets.only(bottom: bottomInset),
            child: AnimatedSize(
              duration: reduce ? Duration.zero : BabifixDesign.durationStandard,
              curve: BabifixDesign.curveOut,
              alignment: Alignment.topCenter,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (showHandle) ...[
                    const SizedBox(height: 10),
                    Container(
                      width: 40,
                      height: 4,
                      decoration: BoxDecoration(
                        color: BabifixDesign.textMutedOf(context)
                            .withValues(alpha: 0.35),
                        borderRadius: BorderRadius.circular(99),
                      ),
                    ),
                  ],
                  Flexible(
                    child: Padding(
                      padding: padding ?? EdgeInsets.zero,
                      child: child,
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
