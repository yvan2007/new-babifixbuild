import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:babifix_prestataire_flutter/babifix_design_system.dart';
import 'package:babifix_prestataire_flutter/features/requests/request_detail_screen.dart';
import 'package:babifix_prestataire_flutter/services/babifix_api.dart';
import 'package:babifix_prestataire_flutter/shared/widgets/inline_problem_video_player.dart';

void main() {
  test('MediaApi.absolute resout les chemins relatifs /media/ et garde HTTPS', () {
    expect(
      MediaApi.absolute('https://res.cloudinary.com/demo/image/upload/v1/a.jpg'),
      'https://res.cloudinary.com/demo/image/upload/v1/a.jpg',
    );
    final resolved = MediaApi.absolute('/media/babifix_uploads/test.jpg');
    expect(resolved, endsWith('/media/babifix_uploads/test.jpg'));
    expect(resolved.startsWith('http'), isTrue);
  });

  testWidgets(
      'RequestDetailScreen suit le theme blanc clair et affiche photos + lecteur video inline',
      (tester) async {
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
            child: const RequestDetailScreen(
              reference: 'RES-999',
              client: 'Moussa Diallo',
              service: 'Plomberie',
              date: '2026-12-01',
              hour: '10:00',
              amount: '25 000 FCFA',
              address: 'Cocody Riviera',
              description: 'Fuite sous evier',
              apiStatus: 'DEMANDE_ENVOYEE',
              paymentType: 'ESPECES',
              mobileMoneyOperator: '',
              rating: 4.8,
              clientMessage: 'Fuite importante depuis ce matin',
              clientPhotos: [
                'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7',
              ],
              disponibilitesClient: 'Matin',
              isUrgent: false,
              prixPropose: null,
              videoProbleme: 'https://res.cloudinary.com/demo/video/upload/v1/sample.mp4',
            ),
          ),
        ),
      );
      await tester.pump();

      final scaffold = tester.widget<Scaffold>(find.byType(Scaffold).first);
      expect(scaffold.backgroundColor, BabifixDesign.bgWhite);

      await tester.scrollUntilVisible(
        find.byType(InlineProblemVideoPlayer),
        250,
        scrollable: find.byType(Scrollable).first,
      );
      expect(find.byType(InlineProblemVideoPlayer), findsOneWidget);

      await tester.scrollUntilVisible(
        find.text('Photos du client'),
        250,
        scrollable: find.byType(Scrollable).first,
      );
      expect(find.text('Photos du client'), findsOneWidget);
      expect(find.text('1 photo(s)'), findsOneWidget);
      expect(errors, isEmpty);
    } finally {
      FlutterError.onError = prev;
    }
  });
}
