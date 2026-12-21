import 'package:babifix_client_flutter/features/booking/lot2b_client_widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets(
      'BookingLot2bSecurityCard, ClientVoucherApplyCard et ClientSosPanicHoldButton sans overflow a 320px',
      (tester) async {
    final errors = <FlutterErrorDetails>[];
    final prev = FlutterError.onError;
    FlutterError.onError = (d) => errors.add(d);

    final c1 = TextEditingController();
    final c2 = TextEditingController();
    final c3 = TextEditingController();

    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1.0;

    await tester.pumpWidget(
      MaterialApp(
        home: MediaQuery(
          data: const MediaQueryData(textScaler: TextScaler.linear(1.25)),
          child: Scaffold(
            body: SingleChildScrollView(
              padding: const EdgeInsets.all(12),
              child: Column(
                children: [
                  BookingLot2bSecurityCard(
                    isRemoteOwner: true,
                    accessMode: 'ONSITE_PROXY',
                    onsiteNameController: c1,
                    onsitePhoneController: c2,
                    affiliateCodeController: c3,
                    onRemoteOwnerChanged: (_) {},
                    onAccessModeChanged: (_) {},
                  ),
                  const SizedBox(height: 12),
                  const ClientVoucherApplyCard(
                    reservationReference: 'RES-2B-001',
                  ),
                  const SizedBox(height: 12),
                  const ClientSosPanicHoldButton(
                    reservationReference: 'RES-2B-001',
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
    await tester.pump();

    FlutterError.onError = prev;
    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();

    expect(find.textContaining('Haute Securite Diaspora'), findsOneWidget);
    expect(find.textContaining('Avoir commercial'), findsOneWidget);
    expect(find.textContaining('maintenir 3s'), findsOneWidget);
    expect(errors, isEmpty);

    c1.dispose();
    c2.dispose();
    c3.dispose();
  });
}
