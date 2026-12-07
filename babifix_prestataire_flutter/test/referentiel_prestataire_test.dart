import 'package:babifix_prestataire_flutter/models/babifix_models.dart';
import 'package:babifix_prestataire_flutter/shared/widgets/babifix_page_route.dart';
import 'package:babifix_prestataire_flutter/shared/widgets/babifix_phase_widgets.dart';
import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('Devis.fromJson parse le split Ligne A 0% et Ligne B pro', () {
    final devis = Devis.fromJson({
      'id': 77,
      'reference': 'DEV-PRO-77',
      'diagnostic': 'Depannage electrique',
      'sous_total': 50000,
      'total_fournitures': 30000,
      'total_main_oeuvre': 20000,
      'frais_garantie_client_montant': 1200,
      'commission_pro_montant': 2400,
      'commission_rate': 18,
      'commission_montant': 3600,
      'total_ttc': 51200,
      'net_prestataire': 47600,
      'statut': 'ENVOYE',
      'lignes': [],
    });

    expect(devis.totalFournitures, 30000);
    expect(devis.totalMainOeuvre, 20000);
    expect(devis.commissionProMontant, 2400);
    expect(devis.netPrestataire, 47600);
  });

  testWidgets('MoneyBreakdownWidget pro rend sans overflow a 320px et scale 1.3', (tester) async {
    final errors = <FlutterErrorDetails>[];
    final prev = FlutterError.onError;
    FlutterError.onError = (d) => errors.add(d);
    try {
      await tester.pumpWidget(
        const MaterialApp(
          home: Scaffold(
            body: MediaQuery(
              data: MediaQueryData(
                size: Size(320, 568),
                textScaler: TextScaler.linear(1.3),
              ),
              child: SingleChildScrollView(
                padding: EdgeInsets.all(12),
                child: MoneyBreakdownWidget(
                  sousTotal: 250000,
                  totalFournitures: 150000,
                  totalMainOeuvre: 100000,
                  fraisGarantieClient: 6000,
                  commissionProMontant: 12000,
                  commissionRate: 18,
                  commissionMontant: 18000,
                  totalTtc: 256000,
                  netPrestataire: 238000,
                  showProviderNet: true,
                ),
              ),
            ),
          ),
        ),
      );
      expect(find.textContaining('Ligne A'), findsOneWidget);
      expect(find.textContaining('Vous toucherez'), findsOneWidget);
      expect(errors, isEmpty);
    } finally {
      FlutterError.onError = prev;
    }
  });

  test('babifixRoute utilise CupertinoPageRoute', () {
    final route = babifixRoute<void>((_) => const SizedBox.shrink());
    expect(route, isA<CupertinoPageRoute<void>>());
  });
}
