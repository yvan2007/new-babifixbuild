import 'package:babifix_client_flutter/models/babifix_models.dart';
import 'package:babifix_client_flutter/shared/widgets/babifix_page_route.dart';
import 'package:babifix_client_flutter/shared/widgets/babifix_phase_widgets.dart';
import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('Devis.fromJson parse correctement le split Ligne A (0%) et Ligne B', () {
    final devis = Devis.fromJson({
      'id': 42,
      'reference': 'DEV-SPLIT-01',
      'diagnostic': 'Remplacement compresseur',
      'sous_total': 60000,
      'total_fournitures': 40000,
      'total_main_oeuvre': 20000,
      'frais_garantie_client_montant': 1200,
      'commission_pro_montant': 2400,
      'commission_rate': 18,
      'commission_montant': 3600,
      'total_ttc': 61200,
      'net_prestataire': 57600,
      'statut': 'ENVOYE',
      'lignes': [],
    });

    expect(devis.totalFournitures, 40000);
    expect(devis.totalMainOeuvre, 20000);
    expect(devis.fraisGarantieClientMontant, 1200);
    expect(devis.commissionProMontant, 2400);
    expect(devis.totalTtc, 61200);
  });

  testWidgets('MoneyBreakdownWidget split rend sans overflow a 320px et scale 1.3', (tester) async {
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
                  sousTotal: 150000,
                  totalFournitures: 100000,
                  totalMainOeuvre: 50000,
                  fraisGarantieClient: 3000,
                  commissionProMontant: 6000,
                  commissionRate: 18,
                  commissionMontant: 9000,
                  totalTtc: 153000,
                  netPrestataire: 144000,
                  lightCard: true,
                ),
              ),
            ),
          ),
        ),
      );
      expect(find.textContaining('Fournitures'), findsOneWidget);
      expect(find.textContaining('garantie'), findsOneWidget);
      expect(errors, isEmpty);
    } finally {
      FlutterError.onError = prev;
    }
  });

  test('babifixRoute utilise une transition Cupertino native avec swipe-back', () {
    final route = babifixRoute<void>((_) => const SizedBox.shrink());
    expect(route, isA<CupertinoPageRoute<void>>());
  });
}
