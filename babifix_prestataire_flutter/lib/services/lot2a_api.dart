import 'dart:convert';
import 'package:http/http.dart' as http;
import '../babifix_api_config.dart';
import '../shared/services/babifix_user_store.dart';
import 'babifix_api.dart';

/// Client API dedie aux endpoints Lot 2A (Kanban, Garde-fou prix, Agenda iCal, Avenants, SAV).
class Lot2aProApi {
  static Future<Map<String, dynamic>> fetchKanbanConfig({bool b2b = false}) async {
    final r = await BabifixUserStore.authGet(
      '/api/prestataire/kanban-config/${b2b ? '?b2b=1' : ''}',
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'kanban_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> previewPrice({
    required double lineA,
    required double lineB,
    String description = '',
    String justification = '',
    String fournituresMode = 'QUINCAILLERIE',
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/price-preview/',
      body: jsonEncode({
        'line_a_parts': lineA,
        'line_b_labor': lineB,
        'description': description,
        'guardrail_justification': justification,
        'fournitures_mode': fournituresMode,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'price_preview_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> fetchCalendar({
    String view = 'week',
    String? dateIso,
  }) async {
    final qp = <String, String>{'view': view};
    if (dateIso != null && dateIso.isNotEmpty) qp['date'] = dateIso;
    final uri = Uri(path: '/api/prestataire/calendar/', queryParameters: qp);
    final r = await BabifixUserStore.authGet(uri.toString());
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'calendar_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<Map<String, dynamic>> createCalendarBlock({
    required DateTime startAt,
    required DateTime endAt,
    String title = 'Creneau personnel bloque',
    int bufferMinutes = 30,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/calendar/blocks/',
      body: jsonEncode({
        'start_at': startAt.toIso8601String(),
        'end_at': endAt.toIso8601String(),
        'title': title,
        'buffer_minutes': bufferMinutes,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'calendar_block_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<void> deleteCalendarBlock(int blockId) async {
    final token = await BabifixUserStore.getApiToken() ?? '';
    final r = await http.delete(
      Uri.parse('${babifixApiBaseUrl()}/api/prestataire/calendar/blocks/$blockId/'),
      headers: {'Authorization': 'Bearer $token'},
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'calendar_delete_error', r.body);
    }
  }

  static Future<bool> toggleUrgentOnline(bool enabled) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/urgent-online/',
      body: jsonEncode({'is_urgent_online': enabled}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'urgent_toggle_error', r.body);
    }
    final data = Map<String, dynamic>.from(jsonDecode(r.body) as Map);
    return data['is_urgent_online'] == true;
  }

  static Future<Map<String, dynamic>> createAmendment({
    required String reference,
    required double lineA,
    required double lineB,
    required String description,
    required String proofMediaUrl,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/requests/${Uri.encodeComponent(reference)}/amendment/',
      body: jsonEncode({
        'line_a_parts': lineA,
        'line_b_labor': lineB,
        'description': description,
        'proof_media_url': proofMediaUrl,
      }),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'amendment_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }

  static Future<List<Map<String, dynamic>>> listWarrantyClaims() async {
    final r = await BabifixUserStore.authGet('/api/prestataire/warranty-claims/');
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'warranty_list_error', r.body);
    }
    final j = Map<String, dynamic>.from(jsonDecode(r.body) as Map);
    final raw = j['claims'] as List? ?? [];
    return raw.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
  }

  static Future<Map<String, dynamic>> respondWarrantyClaim({
    required int claimId,
    required String decision,
  }) async {
    final r = await BabifixUserStore.authPost(
      '/api/prestataire/warranty-claims/$claimId/respond/',
      body: jsonEncode({'decision': decision}),
    );
    if (r.statusCode >= 400) {
      throw BabifixApiException(r.statusCode, 'warranty_respond_error', r.body);
    }
    return Map<String, dynamic>.from(jsonDecode(r.body) as Map);
  }
}
