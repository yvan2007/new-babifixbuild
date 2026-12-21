import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:babifix_client_flutter/models/client_models.dart';
import 'package:babifix_client_flutter/services/client_offline_queue.dart';
import 'package:babifix_client_flutter/shared/widgets/phone_otp_screen.dart';

void main() {
  test('ClientReservation porte missionStatus, clotureCountdownEndAt et hardwarePickup', () {
    final endAt = DateTime.utc(2026, 12, 10, 14, 0);
    final res = ClientReservation(
      title: 'Climatisation Split',
      whenLabel: 'Aujourd\'hui',
      amount: '50 000 FCFA',
      status: 'En attente client',
      reference: 'RES-WF-TEST',
      missionStatus: 'PENDING_VALIDATION',
      clotureCountdownEndAt: endAt,
      hardwarePickupRef: 'BC-WF001',
      hardwarePickupCode: 'BFX-998877',
      hardwarePartnerName: 'Quincaillerie Plateau',
    );

    expect(res.missionStatus, 'PENDING_VALIDATION');
    expect(res.clotureCountdownEndAt, endAt);
    expect(res.hardwarePickupRef, 'BC-WF001');
    expect(res.hardwarePickupCode, 'BFX-998877');
    expect(res.hardwarePartnerName, 'Quincaillerie Plateau');
  });

  test('ClientOfflineQueue enregistre cash et QR arrivee hors-ligne', () async {
    SharedPreferences.setMockInitialValues({});
    final q = ClientOfflineQueue.instance;
    await q.enqueueArrivalQr(reference: 'RES-CLI-OFF', qrCode: '12-a1b2c3d4e5');
    await q.enqueueCashDeclare(reference: 'RES-CLI-OFF', amountFcfa: 20500);
    await q.enqueueCashDeclare(reference: 'RES-CLI-OFF', amountFcfa: 20500);

    expect(await q.countForReference('RES-CLI-OFF'), 2);
    expect(q.pendingCount.value, 2);
  });

  testWidgets('PhoneOtpScreen Client affiche canaux WhatsApp/SMS sans overflow a 360px', (tester) async {
    tester.view.physicalSize = const Size(360, 780);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() => tester.view.resetPhysicalSize());

    await tester.pumpWidget(
      const MaterialApp(
        home: PhoneOtpScreen(
          appRole: 'client',
          mode: 'auto',
        ),
      ),
    );
    await tester.pump();

    expect(find.text('WhatsApp'), findsOneWidget);
    expect(find.text('SMS'), findsOneWidget);
    expect(find.text('Envoyer le code OTP'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
