import 'dart:convert';

import '../shared/services/babifix_user_store.dart';
import 'babifix_api.dart';

/// Client API Lot 2B cote Prestataire :
/// - Suivi GPS Live (EN_ROUTE -> QR arrivee)
/// - Verification Code PIN Tiers sur place + Selfie arrivee
/// - Photo Avant intervention (protection anti-fausse accusation)
/// - Bouton Urgence SOS 3 secondes
/// - Decharge numerique cles Diaspora (remise & restitution) + rapport Pack Veille
class Lot2bProApi {
  static Future<Map<String, dynamic>> startLiveTracking(String reference) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/requests/${Uri.encodeComponent(reference)}/tracking/start/',
      body: jsonEncode({}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'tracking_start_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> pushLiveGps(
    String reference, {
    required double latitude,
    required double longitude,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/requests/${Uri.encodeComponent(reference)}/tracking/gps/',
      body: jsonEncode({'latitude': latitude, 'longitude': longitude}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'tracking_gps_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> verifyOnsitePin(
    String reference, {
    required String pinCode,
    String selfieUrl = '',
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/requests/${Uri.encodeComponent(reference)}/verify-onsite-pin/',
      body: jsonEncode({
        'pin_code': pinCode.trim(),
        if (selfieUrl.trim().isNotEmpty) 'selfie_url': selfieUrl.trim(),
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'onsite_pin_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> submitBeforePhoto(
    String reference, {
    required String beforePhotoUrl,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/requests/${Uri.encodeComponent(reference)}/before-photo/',
      body: jsonEncode({'before_photo_url': beforePhotoUrl.trim()}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'before_photo_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> triggerSosPanic(
    String reference, {
    double? latitude,
    double? longitude,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/missions/${Uri.encodeComponent(reference)}/sos-panic/',
      body: jsonEncode({
        if (latitude != null) 'latitude': latitude,
        if (longitude != null) 'longitude': longitude,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'sos_panic_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> recordDiasporaKeyEvent(
    String reference, {
    required String eventType,
    required String photoUrl,
    required String signatureB64,
    bool ownerOtpVerified = false,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/requests/${Uri.encodeComponent(reference)}/diaspora-keys/',
      body: jsonEncode({
        'event_type': eventType,
        'photo_url': photoUrl,
        'signature_b64': signatureB64,
        'owner_otp_verified': ownerOtpVerified,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'diaspora_keys_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }
}
