import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:babifix_client_flutter/babifix_design_system.dart';
import 'package:babifix_client_flutter/features/payment/paiement_acompte_screen.dart';
import 'package:babifix_client_flutter/features/payment/paiement_solde_screen.dart';
import 'package:babifix_client_flutter/user_store.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('Persistance session client', () {
    test('saveApiToken marque la session active et isLoggedIn la conserve apres redemarrage', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});
      FlutterSecureStorage.setMockInitialValues(<String, String>{});

      // Jeton signing minimal contenant role=client en base64url.
      const clientPayload = 'eyJ1aWQiOjEsInJvbGUiOiJjbGllbnQifQ';
      const fakeToken = '$clientPayload:sig';

      await BabifixUserStore.saveApiToken(fakeToken);
      expect(await BabifixUserStore.isLoggedIn(), isTrue);
      expect(await BabifixUserStore.getApiToken(), fakeToken);
      expect(await BabifixUserStore.ensureValidApiToken(), fakeToken);
    });

    test('socialDemoLogin nettoie nom, email, telephone et jetons', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});
      FlutterSecureStorage.setMockInitialValues(<String, String>{});

      await BabifixUserStore.saveApiToken('eyJyb2xlIjoiY2xpZW50In0:sig');
      await BabifixUserStore.saveProfile(
        name: 'Awa Konan',
        email: 'awa@example.com',
        phone: '+2250700000000',
      );
      await BabifixUserStore.socialDemoLogin();

      expect(await BabifixUserStore.isLoggedIn(), isFalse);
      final profile = await BabifixUserStore.loadProfile();
      expect(profile['name'], '');
      expect(profile['email'], '');
      expect(profile['phone'], '');
    });
  });

  group('Ecrans paiement adaptatifs theme blanc', () {
    testWidgets('PaiementAcompteScreen suit le theme blanc clair sans overflow', (tester) async {
      final errors = <FlutterErrorDetails>[];
      final prev = FlutterError.onError;
      FlutterError.onError = errors.add;
      try {
        await tester.pumpWidget(
          MaterialApp(
            theme: ThemeData(
              useMaterial3: true,
              brightness: Brightness.light,
              scaffoldBackgroundColor: BabifixDesign.bgWhite,
            ),
            home: MediaQuery(
              data: const MediaQueryData(size: Size(375, 812)),
              child: PaiementAcompteScreen(
                reservationReference: 'RES-101',
                montantTotal: 25000,
                onPaymentComplete: () {},
              ),
            ),
          ),
        );
        await tester.pump();
        final scaffold = tester.widget<Scaffold>(find.byType(Scaffold));
        expect(scaffold.backgroundColor, BabifixDesign.bgWhite);
        expect(find.text("Payer l'acompte"), findsOneWidget);
        expect(find.text('Opérateur Mobile Money'), findsOneWidget);
        expect(errors, isEmpty);
      } finally {
        FlutterError.onError = prev;
      }
    });

    testWidgets('PaiementSoldeScreen suit le theme blanc clair sans overflow', (tester) async {
      final errors = <FlutterErrorDetails>[];
      final prev = FlutterError.onError;
      FlutterError.onError = errors.add;
      try {
        await tester.pumpWidget(
          MaterialApp(
            theme: ThemeData(
              useMaterial3: true,
              brightness: Brightness.light,
              scaffoldBackgroundColor: BabifixDesign.bgWhite,
            ),
            home: MediaQuery(
              data: const MediaQueryData(size: Size(375, 812)),
              child: PaiementSoldeScreen(
                reservationReference: 'RES-101',
                montantTotal: 25000,
                acompte: 7500,
                onPaymentComplete: () {},
              ),
            ),
          ),
        );
        await tester.pump();
        final scaffold = tester.widget<Scaffold>(find.byType(Scaffold));
        expect(scaffold.backgroundColor, BabifixDesign.bgWhite);
        expect(find.text('Payer le solde'), findsOneWidget);
        expect(errors, isEmpty);
      } finally {
        FlutterError.onError = prev;
      }
    });
  });
}
