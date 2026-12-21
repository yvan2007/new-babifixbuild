import 'package:babifix_prestataire_flutter/features/requests/lot2b_pro_widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets(
      'ProLot2bMissionPanel et ProSosPanicHoldButton sans overflow a 320px',
      (tester) async {
    final errors = <FlutterErrorDetails>[];
    final prev = FlutterError.onError;
    FlutterError.onError = (d) => errors.add(d);

    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1.0;

    await tester.pumpWidget(
      const MaterialApp(
        home: MediaQuery(
          data: MediaQueryData(textScaler: TextScaler.linear(1.25)),
          child: Scaffold(
            body: SingleChildScrollView(
              padding: EdgeInsets.all(12),
              child: ProLot2bMissionPanel(
                reservationReference: 'RES-2B-001',
                statut: 'INTERVENTION_EN_COURS',
                isRemoteOwner: true,
              ),
            ),
          ),
        ),
      ),
    );
    await tester.pump();

    expect(find.text('Code PIN Tiers'), findsOneWidget);
    expect(find.text('Photo Avant'), findsOneWidget);
    expect(find.text('Cles Diaspora'), findsOneWidget);
    expect(find.textContaining('SOS'), findsOneWidget);
    expect(errors, isEmpty);

    FlutterError.onError = prev;
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
}
