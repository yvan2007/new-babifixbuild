import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:babifix_client_flutter/babifix_design_system.dart';
import 'package:babifix_client_flutter/shared/widgets/babifix_button.dart';
import 'package:babifix_client_flutter/shared/widgets/babifix_motion.dart';

void main() {
  testWidgets(
      'BabifixButton transitions multi-etats idle -> loading -> success -> error sans fuite timer',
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
                return Padding(
                  padding: const EdgeInsets.all(16),
                  child: BabifixButton(
                    label: 'Valider',
                    actionState: current,
                    loadingLabel: 'Envoi...',
                    successLabel: 'Confirme',
                    errorLabel: 'Echec',
                    onPressed: () {},
                  ),
                );
              },
            ),
          ),
        ),
      ),
    );

    expect(find.text('Valider'), findsOneWidget);
    expect(tester.takeException(), isNull);

    outerSetState(() => current = BabifixActionState.loading);
    await tester.pump(const Duration(milliseconds: 220));
    expect(find.text('Envoi...'), findsOneWidget);

    outerSetState(() => current = BabifixActionState.success);
    await tester.pumpAndSettle();
    expect(find.text('Confirme'), findsOneWidget);

    outerSetState(() => current = BabifixActionState.error);
    await tester.pumpAndSettle();
    expect(find.text('Echec'), findsOneWidget);
  });

  testWidgets('BabifixBlurMorph, BabifixGrowSwitch, BabifixSlideEntrance & BabifixFocusDimmer',
      (tester) async {
    bool toggled = false;
    late StateSetter setSb;

    await tester.pumpWidget(
      MaterialApp(
        scrollBehavior: const BabifixScrollBehavior(),
        home: Scaffold(
          body: MediaQuery(
            data: const MediaQueryData(size: Size(320, 640)),
            child: StatefulBuilder(
              builder: (ctx, setState) {
                setSb = setState;
                return SingleChildScrollView(
                  child: Column(
                    children: [
                      BabifixSlideEntrance(
                        child: BabifixBlurMorph(
                          child: Icon(
                            toggled ? Icons.visibility : Icons.visibility_off,
                            key: ValueKey(toggled),
                          ),
                        ),
                      ),
                      BabifixGrowSwitch(
                        child: Container(
                          key: ValueKey(toggled),
                          height: toggled ? 140 : 60,
                          width: double.infinity,
                          color: Colors.blueGrey.shade100,
                        ),
                      ),
                      const BabifixFocusDimmer(
                        isDimmed: true,
                        child: Text('Arriere-plan attenue'),
                      ),
                    ],
                  ),
                );
              },
            ),
          ),
        ),
      ),
    );

    await tester.pumpAndSettle();
    expect(find.byIcon(Icons.visibility_off), findsOneWidget);

    final scrollPhysics = const BabifixScrollBehavior()
        .getScrollPhysics(tester.element(find.byType(SingleChildScrollView)));
    expect(scrollPhysics, isA<BouncingScrollPhysics>());

    setSb(() => toggled = true);
    await tester.pumpAndSettle();
    expect(find.byIcon(Icons.visibility), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
