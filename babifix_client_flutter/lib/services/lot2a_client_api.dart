import 'dart:convert';
import '../user_store.dart';
import 'babifix_api.dart';

/// Client API Lot 2A cote application Client (Risque/Cash, Avenants, SAV Garantie, Check-out QR).
class Lot2aClientApi {
  static Future<Map<String, dynamic>> fetchRiskStatus() async {
    final r = await BabifixUserStore.authGet('/api/client/risk-status/');
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'risk_status_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<List<Map<String, dynamic>>> listAmendments(String reference) async {
    final r = await BabifixUserStore.authGet(
      '/api/client/reservations/${Uri.encodeComponent(reference)}/amendments/',
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'amendments_list_error', r.body);
    }
    final j = Map<String, dynamic>.from(jsonDecode(r.body) as Map);
    final raw = j['amendments'] as List? ?? [];
    return raw.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
  }

  static Future<Map<String, dynamic>> respondAmendment(
    int amendmentId,
    String decision,
  ) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/amendments/$amendmentId/respond/',
      body: jsonEncode({'decision': decision}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'amendment_respond_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> createWarrantyClaim({
    required String reference,
    required String proofVideoUrl,
    String description = '',
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/reservations/${Uri.encodeComponent(reference)}/warranty-claim/',
      body: jsonEncode({
        'proof_video_url': proofVideoUrl,
        'description': description,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'warranty_claim_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> checkoutQr(
    String reference, {
    double expectedHours = 8,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/reservations/${Uri.encodeComponent(reference)}/checkout-qr/',
      body: jsonEncode({'expected_hours': expectedHours}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'checkout_qr_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }
}
