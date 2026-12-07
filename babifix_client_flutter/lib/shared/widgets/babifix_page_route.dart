import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart';

/// Transition de page BABIFIX native iOS/Android avec retour par glissement lateral.
Route<T> babifixRoute<T>(WidgetBuilder builder) {
  return _AdaptiveCupertinoRoute<T>(builder: builder);
}

class _AdaptiveCupertinoRoute<T> extends CupertinoPageRoute<T> {
  _AdaptiveCupertinoRoute({required super.builder});

  @override
  Duration get transitionDuration {
    return const Duration(milliseconds: 280);
  }

  @override
  Widget buildTransitions(
    BuildContext context,
    Animation<double> animation,
    Animation<double> secondaryAnimation,
    Widget child,
  ) {
    if (MediaQuery.maybeDisableAnimationsOf(context) ?? false) {
      return child;
    }
    return super.buildTransitions(context, animation, secondaryAnimation, child);
  }
}
