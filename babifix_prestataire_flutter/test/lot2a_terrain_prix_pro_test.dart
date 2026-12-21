import 'package:babifix_prestataire_flutter/features/requests/lot2a_pro_widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets(
      'ProPriceGuardrailBanner affiche net garanti Wallet et alerte +60 % sans overflow a 320px',
      (tester) async {
    final errors = <FlutterErrorDetails>[];
    final prev = FlutterError.onError;
    FlutterError.onError = (d) => errors.add(d);

    final ctrl = TextEditingController();
    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1.0;

    await tester.pumpWidget(
      MaterialApp(
        home: MediaQuery(
          data: const MediaQueryData(textScaler: TextScaler.linear(1.3)),
          child: Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(12),
              child: ProPriceGuardrailBanner(
                lineA: 15000,
                lineB: 20000,
                commissionRatePct: 18,
                guardrail: const {
                  'exceeds_guardrail': true,
                  'min_ref_fcfa': 10000,
                  'max_ref_fcfa': 20000,
                },
                justificationController: ctrl,
              ),
            ),
          ),
        ),
      ),
    );
    await tester.pump();

    expect(find.text('Net garanti dans votre Wallet'), findsOneWidget);
    expect(find.text('17600 FCFA'), findsOneWidget);
    expect(find.textContaining('Garde-fou prix'), findsOneWidget);
    expect(find.byType(TextField), findsOneWidget);
    expect(errors, isEmpty);

    ctrl.dispose();
    FlutterError.onError = prev;
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
}
