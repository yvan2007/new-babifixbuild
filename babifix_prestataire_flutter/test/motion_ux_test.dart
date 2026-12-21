import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:babifix_prestataire_flutter/babifix_design_system.dart';
import 'package:babifix_prestataire_flutter/shared/widgets/babifix_button.dart';
import 'package:babifix_prestataire_flutter/shared/widgets/babifix_motion.dart';

void main() {
  testWidgets(
      'BabifixButton Pro transitions multi-etats + BabifixIconButton Fitts >= 44dp',
      (tester) async {
    BabifixActionState current = BabifixActionState.idle;
    late StateSetter outerSetState;

    await tester.pumpWidget(
      MaterialApp(
        scrollBehavior: const BabifixScrollBehavior(),
        home: Scaffold(
          body: MediaQuery(
            data: const MediaQueryData(size: Size(320, 640)),
            child: StatefulBuilder(
              builder: (ctx, setState) {
                outerSetState = setState;
                return Column(
                  children: [
                    BabifixButton(
                      label: 'Accepter',
                      actionState: current,
                      loadingLabel: 'Validation...',
                      successLabel: 'Mission acceptee',
                      errorLabel: 'Erreur',
                      onPressed: () {},
                    ),
                    BabifixIconButton(
                      icon: Icons.visibility_rounded,
                      onPressed: () {},
                    ),
                  ],
                );
              },
            ),
          ),
        ),
      ),
    );

    final iconBox = tester.getSize(find.byType(BabifixIconButton));
    expect(iconBox.width, greaterThanOrEqualTo(44));
    expect(iconBox.height, greaterThanOrEqualTo(44));

    outerSetState(() => current = BabifixActionState.success);
    await tester.pumpAndSettle();
    expect(find.text('Mission acceptee'), findsOneWidget);

    outerSetState(() => current = BabifixActionState.error);
    await tester.pumpAndSettle();
    expect(find.text('Erreur'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('BabifixScrollBehavior applique BouncingScrollPhysics globalement et sans erreur a 320px',
      (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        scrollBehavior: const BabifixScrollBehavior(),
        home: Scaffold(
          body: MediaQuery(
            data: const MediaQueryData(size: Size(320, 640)),
            child: ListView(
              children: const [
                BabifixSlideEntrance(child: ListTile(title: Text('Mission Pro 1'))),
                BabifixFocusDimmer(
                  isDimmed: true,
                  child: ListTile(title: Text('Mission secondaire')),
                ),
              ],
            ),
          ),
        ),
      ),
    );

    await tester.pumpAndSettle();
    final physics = const BabifixScrollBehavior()
        .getScrollPhysics(tester.element(find.byType(ListView)));
    expect(physics, isA<BouncingScrollPhysics>());
    expect(tester.takeException(), isNull);
  });
}
