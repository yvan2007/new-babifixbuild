import 'dart:convert';

import '../user_store.dart';
import 'babifix_api.dart';

/// Client API Lot 2B cote Application Client :
/// - Carnet de Sante Logement (M+4/M+6)
/// - Diagnostic Vocal IA & fourchette indicative
/// - Packs Saisonniers B2C & reservation heures creuses
/// - Avoirs commerciaux (WalletVoucher sur Ligne B)
/// - Option Haute Securite Diaspora & Pack Veille
/// - Bouton Urgence SOS 3 secondes & anonymisation ARTCI
class Lot2bClientApi {
  static Future<Map<String, dynamic>> fetchPropertyHealth() async {
    final r = await BabifixUserStore.authGet('/api/client/property-health/');
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'property_health_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> runVoiceDiagnostic({
    String audioUrl = '',
    String transcript = '',
    int? categoryId,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/voice-diagnostic/',
      body: jsonEncode({
        if (audioUrl.isNotEmpty) 'audio_url': audioUrl,
        if (transcript.isNotEmpty) 'transcript': transcript,
        if (categoryId != null) 'category_id': categoryId,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'voice_diagnostic_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> fetchSeasonalBundles() async {
    final r = await BabifixUserStore.authGet('/api/client/seasonal-bundles/');
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'bundles_fetch_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> purchaseSeasonalBundle(int bundleId) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/seasonal-bundles/$bundleId/purchase/',
      body: jsonEncode({}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'bundle_purchase_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> applyVoucher(
    String reference, {
    required String code,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/reservations/${Uri.encodeComponent(reference)}/apply-voucher/',
      body: jsonEncode({'code': code.trim()}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'voucher_apply_error', r.body);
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

  static Future<Map<String, dynamic>> fetchDiasporaWatch() async {
    final r = await BabifixUserStore.authGet('/api/client/diaspora-watch/');
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'diaspora_watch_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> subscribeDiasporaWatch({
    required String propertyLabel,
    required String addressLabel,
    String onsiteProxyName = '',
    String onsiteProxyPhone = '',
    int monthlyFeeFcfa = 35000,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/client/diaspora-watch/',
      body: jsonEncode({
        'property_label': propertyLabel,
        'address_label': addressLabel,
        'onsite_proxy_name': onsiteProxyName,
        'onsite_proxy_phone': onsiteProxyPhone,
        'monthly_fee_fcfa': monthlyFeeFcfa,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'diaspora_watch_sub_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> requestArtciAnonymization() async {
    final r = await BabifixUserStore.authPost(
      '/api/client/account/anonymize-artci/',
      body: jsonEncode({}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'artci_anonymize_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }
}
