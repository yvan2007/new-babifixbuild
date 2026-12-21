import 'package:babifix_client_flutter/models/babifix_models.dart';
import 'package:babifix_client_flutter/shared/widgets/babifix_phase_widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets(
      'Client MoneyBreakdownWidget & EscrowStatusBadge zero mot commission et aucun overflow a 320px',
      (tester) async {
    final errors = <FlutterErrorDetails>[];
    final prev = FlutterError.onError;
    FlutterError.onError = (d) => errors.add(d);

    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1.0;

    await tester.pumpWidget(
      MaterialApp(
        home: MediaQuery(
          data: const MediaQueryData(textScaler: TextScaler.linear(1.3)),
          child: const Scaffold(
            body: SingleChildScrollView(
              padding: EdgeInsets.all(12),
              child: Column(
                children: [
                  EscrowStatusBadge(
                    strategy: EscrowStrategy.cashCommissionOnly,
                    acompteValide: false,
                    fundsReleased: false,
                  ),
                  SizedBox(height: 12),
                  MoneyBreakdownWidget(
                    sousTotal: 35000,
                    remise: 0,
                    commissionRate: 18,
                    commissionMontant: 3600,
                    totalTtc: 36200,
                    netPrestataire: 32600,
                    totalFournitures: 15000,
                    totalMainOeuvre: 20000,
                    fraisGarantieClient: 1200,
                    showProviderNet: false,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
    await tester.pump();

    expect(find.textContaining('Frais de protection & garantie'), findsOneWidget);
    expect(find.textContaining('0 % frais'), findsOneWidget);
    expect(find.textContaining('commission', findRichText: true), findsNothing);
    expect(find.textContaining('Commission', findRichText: true), findsNothing);
    expect(errors, isEmpty);

    FlutterError.onError = prev;
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
  });
}
