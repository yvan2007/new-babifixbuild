import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:babifix_prestataire_flutter/features/profile/contrat_screen.dart';
import 'package:babifix_prestataire_flutter/features/profile/team_management_screen.dart';
import 'package:babifix_prestataire_flutter/shared/app_palette_mode.dart';
import 'package:babifix_prestataire_flutter/shared/services/offline_mission_queue.dart';
import 'package:babifix_prestataire_flutter/shared/widgets/phone_otp_screen.dart';

void main() {
  test('OfflineMissionQueue enregistre et deduplique les preuves hors-ligne', () async {
    SharedPreferences.setMockInitialValues({});
    final q = OfflineMissionQueue.instance;
    await q.enqueueArrivalQr(reference: 'RES-OFF-1', qrCode: 'ARR-123456');
    await q.enqueueArrivalQr(reference: 'RES-OFF-1', qrCode: 'ARR-654321');
    await q.enqueueClosingVideo(
      reference: 'RES-OFF-1',
      videoPath: '/tmp/proof_10s.mp4',
      dureeSec: 10,
    );

    expect(await q.countForReference('RES-OFF-1'), 2);
    expect(q.pendingCount.value, 2);

    await q.enqueueCashConfirm(reference: 'RES-OFF-1', amountFcfa: 20500);
    await q.enqueueCashConfirm(reference: 'RES-OFF-1', amountFcfa: 20500);
    expect(await q.countForReference('RES-OFF-1'), 3);
    expect(q.pendingCount.value, 3);
  });

  testWidgets('TeamManagementScreen s affiche sans overflow a 320px', (tester) async {
    SharedPreferences.setMockInitialValues({});
    tester.view.physicalSize = const Size(320, 740);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() => tester.view.resetPhysicalSize());

    await tester.pumpWidget(
      const MaterialApp(
        home: TeamManagementScreen(
          paletteMode: AppPaletteMode.white,
          isTaskForceB2b: true,
        ),
      ),
    );
    await tester.pump(const Duration(milliseconds: 250));
    await tester.pump(const Duration(milliseconds: 250));

    expect(find.text('Mon Equipe & Apprentis'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('ContratScreen reste responsive a 320px avec mode OTP tactile', (tester) async {
    SharedPreferences.setMockInitialValues({});
    tester.view.physicalSize = const Size(320, 740);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() => tester.view.resetPhysicalSize());

    await tester.pumpWidget(
      MaterialApp(
        home: ContratScreen(
          onBack: () {},
          paletteMode: AppPaletteMode.white,
        ),
      ),
    );
    await tester.pump(const Duration(milliseconds: 250));

    expect(tester.takeException(), isNull);
  });

  testWidgets('PhoneOtpScreen Pro affiche canaux WhatsApp/SMS sans overflow a 360px', (tester) async {
    tester.view.physicalSize = const Size(360, 780);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(() => tester.view.resetPhysicalSize());

    await tester.pumpWidget(
      const MaterialApp(
        home: PhoneOtpScreen(
          appRole: 'prestataire',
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
