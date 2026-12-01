import 'dart:async';
import 'dart:convert';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

import '../babifix_api_config.dart';
import '../babifix_fcm.dart';
import 'widgets/error_reporter.dart';

const kBabifixApiToken = 'pro_babifix_api_token';
const _kRefreshToken = 'pro_babifix_refresh_token';
const _kLegacyApiToken = 'babifix_api_token';
const _kLegacyRefreshToken = 'babifix_refresh_token';
const _kProfileName = 'pro_babifix_profile_name';
const _kProfileEmail = 'pro_babifix_profile_email';
const _kProfileId = 'pro_babifix_profile_id';
const _kLegacyProfileName = 'babifix_profile_name';
const _kLegacyProfileEmail = 'babifix_profile_email';
const _kLegacyProfileId = 'babifix_profile_id';
const _kProSessionFlag = 'pro_babifix_session_logged_in';
const _kProAccountRole = 'pro_babifix_account_role';

const Duration _kProAuthTimeout = Duration(seconds: 40);

Future<void> babifixSaveProfile({
  required String name,
  required String email,
  int? id,
}) async {
  final p = await SharedPreferences.getInstance();
  await p.setString(_kProfileName, name);
  // PII sensibles : stockage chiffre via flutter_secure_storage (namespace Pro isole)
  await _writeSecureAuth(_kProfileEmail, email);
  if (id != null) await _writeSecureAuth(_kProfileId, id.toString());
  // Nettoyage des anciennes valeurs en clair
  await p.remove(_kProfileEmail);
  await p.remove(_kProfileId);
}

Future<Map<String, dynamic>> babifixLoadProfileFull() async {
  final p = await SharedPreferences.getInstance();
  final email = await _readSecureAuth(_kProfileEmail) ??
      p.getString(_kProfileEmail) ??
      p.getString(_kLegacyProfileEmail) ??
      '';
  final idStr = await _readSecureAuth(_kProfileId);
  final id = idStr != null
      ? int.tryParse(idStr)
      : (p.getInt(_kProfileId) ?? p.getInt(_kLegacyProfileId));
  return {
    'name': p.getString(_kProfileName) ?? p.getString(_kLegacyProfileName) ?? '',
    'email': email,
    'id': id,
  };
}

// Isolation stricte du Keychain iOS : accountName dedie a l'app Prestataire
// pour empecher tout ecrasement mutuel avec Babifix Client sous Sideloadly / Team ID.
const FlutterSecureStorage _secureStorage = FlutterSecureStorage(
  aOptions: AndroidOptions(encryptedSharedPreferences: true),
  iOptions: IOSOptions(
    accountName: 'babifix_pro_secure_v2',
    accessibility: KeychainAccessibility.first_unlock_this_device,
  ),
);

const FlutterSecureStorage _legacySecureStorage = FlutterSecureStorage(
  aOptions: AndroidOptions(encryptedSharedPreferences: true),
  iOptions: IOSOptions(
    accessibility: KeychainAccessibility.first_unlock_this_device,
  ),
);

Future<String?> _readSecureAuth(String key) async {
  try {
    return await _secureStorage.read(key: key);
  } catch (_) {
    return null;
  }
}

Future<String?> _readLegacySecureAuth(String key) async {
  try {
    return await _legacySecureStorage.read(key: key);
  } catch (_) {
    return null;
  }
}

Future<void> _writeSecureAuth(String key, String value) async {
  try {
    await _secureStorage.write(key: key, value: value);
  } catch (_) {}
}

Future<void> _deleteSecureAuth(String key) async {
  try {
    await _secureStorage.delete(key: key);
  } catch (_) {}
}

bool isAllowedProRole(String role) =>
    role == 'prestataire' || role == 'provider' || role == 'admin';

Future<String?> readStoredApiToken() async {
  final v = await _readSecureAuth(kBabifixApiToken);
  if (v != null && v.isNotEmpty) return v;
  // Migration douce uniquement si l'ancien jeton partage appartient a un prestataire.
  final legacy = await _readLegacySecureAuth(_kLegacyApiToken);
  if (legacy != null && legacy.isNotEmpty) {
    final role = extractBabifixTokenRole(legacy);
    if (isAllowedProRole(role)) {
      await _writeSecureAuth(kBabifixApiToken, legacy);
      return legacy;
    }
  }
  return null;
}

Future<String?> readStoredRefreshToken() async {
  final v = await _readSecureAuth(_kRefreshToken);
  if (v != null && v.isNotEmpty) return v;
  final legacy = await _readLegacySecureAuth(_kLegacyRefreshToken);
  if (legacy != null && legacy.isNotEmpty) {
    final role = extractBabifixTokenRole(legacy);
    if (isAllowedProRole(role)) {
      await _writeSecureAuth(_kRefreshToken, legacy);
      return legacy;
    }
  }
  return null;
}

Future<String?> ensureValidProApiToken() async {
  final access = await readStoredApiToken();
  if (access != null && access.isNotEmpty) return access;
  final refresh = await readStoredRefreshToken();
  if (refresh != null && refresh.isNotEmpty) {
    return babifixRefreshAccessToken();
  }
  return null;
}

/// Extrait le role depuis un JWT (`.`) ou un jeton Django signing (`:`).
String extractBabifixTokenRole(String? token) {
  if (token == null || token.isEmpty) return '';
  final trimmed = token.trim();
  try {
    String? b64Payload;
    if (trimmed.contains('.')) {
      final parts = trimmed.split('.');
      if (parts.length >= 2 && parts[1].isNotEmpty) {
        b64Payload = parts[1];
      }
    }
    if (b64Payload == null && trimmed.contains(':')) {
      final parts = trimmed.split(':');
      if (parts.isNotEmpty && parts[0].isNotEmpty && !parts[0].startsWith('.')) {
        b64Payload = parts[0];
      }
    }
    if (b64Payload == null || b64Payload.isEmpty) return '';
    final normalized = base64Url.normalize(b64Payload);
    final jsonStr = utf8.decode(base64Url.decode(normalized));
    final payload = jsonDecode(jsonStr);
    if (payload is Map) {
      return (payload['role'] ?? '').toString().trim().toLowerCase();
    }
  } catch (_) {}
  return '';
}

Future<void> writeStoredApiToken(String? t) async {
  final p = await SharedPreferences.getInstance();
  if (t == null || t.isEmpty) {
    await _deleteSecureAuth(kBabifixApiToken);
    final refresh = await _readSecureAuth(_kRefreshToken);
    if (refresh == null || refresh.isEmpty) {
      await p.setBool(_kProSessionFlag, false);
      await p.remove(_kProAccountRole);
    }
  } else {
    await _writeSecureAuth(kBabifixApiToken, t);
    await p.setBool(_kProSessionFlag, true);
    final role = extractBabifixTokenRole(t);
    if (role.isNotEmpty) {
      await p.setString(_kProAccountRole, role);
    }
  }
}

Future<void> writeStoredRefreshToken(String? t) async {
  if (t == null || t.isEmpty) {
    await _deleteSecureAuth(_kRefreshToken);
  } else {
    await _writeSecureAuth(_kRefreshToken, t);
  }
}

Future<void> clearStoredSessionTokens() async {
  await _deleteSecureAuth(kBabifixApiToken);
  await _deleteSecureAuth(_kRefreshToken);
  final p = await SharedPreferences.getInstance();
  await p.setBool(_kProSessionFlag, false);
  await p.remove(_kProAccountRole);
}

bool _proRefreshRejectedByServer = false;
bool get babifixLastProRefreshRejected => _proRefreshRejectedByServer;
Future<String?>? _proRefreshInFlight;

/// Tries to obtain a fresh access token using the stored refresh token.
/// Single-flight lock prevents concurrent 401 calls from blacklisting rotated tokens.
Future<String?> babifixRefreshAccessToken() {
  final active = _proRefreshInFlight;
  if (active != null) return active;
  final future = _performBabifixRefreshAccessToken();
  _proRefreshInFlight = future;
  future.whenComplete(() {
    if (identical(_proRefreshInFlight, future)) {
      _proRefreshInFlight = null;
    }
  });
  return future;
}

Future<String?> _performBabifixRefreshAccessToken() async {
  final refresh = await readStoredRefreshToken();
  if (refresh == null || refresh.isEmpty) {
    // Ne pas considerer une lecture Keychain vide/transitoire comme un rejet serveur.
    _proRefreshRejectedByServer = false;
    return null;
  }
  _proRefreshRejectedByServer = false;
  try {
    final res = await http.post(
      Uri.parse('${babifixApiBaseUrl()}/api/auth/refresh/'),
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode({'refresh': refresh}),
    ).timeout(const Duration(seconds: 30));
    if (res.statusCode == 200) {
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      final newAccess = (data['access'] ?? data['token']) as String?;
      final newRefresh = data['refresh'] as String?;
      if (newAccess != null && newAccess.isNotEmpty) {
        final role = extractBabifixTokenRole(newAccess);
        if (role.isNotEmpty && !isAllowedProRole(role)) {
          _proRefreshRejectedByServer = true;
          await clearStoredSessionTokens();
          return null;
        }
        await writeStoredApiToken(newAccess);
        if (newRefresh != null && newRefresh.isNotEmpty) {
          await writeStoredRefreshToken(newRefresh);
        }
        return newAccess;
      }
    } else if (res.statusCode == 401 || res.statusCode == 403) {
      _proRefreshRejectedByServer = true;
      await clearStoredSessionTokens();
    }
  } catch (_) {
    _proRefreshRejectedByServer = false;
  }
  return null;
}

String _resolveProApiUrl(String url) {
  final trimmed = url.trim();
  if (trimmed.startsWith('http://') || trimmed.startsWith('https://')) {
    return trimmed;
  }
  final base = babifixApiBaseUrl().replaceAll(RegExp(r'/+$'), '');
  final path = trimmed.startsWith('/') ? trimmed : '/$trimmed';
  return '$base$path';
}

Future<void> _purgeIfRejectedSession(
  http.Response res, {
  bool afterRefreshFailure = false,
}) async {
  if (res.statusCode == 401) {
    if (afterRefreshFailure && !_proRefreshRejectedByServer) {
      // Conserver la session locale en cas de timeout ou indisponibilite serveur.
      return;
    }
    await clearStoredSessionTokens();
    return;
  }
  if (res.statusCode != 403) return;
  try {
    final decoded = jsonDecode(res.body);
    if (decoded is Map) {
      final code = '${decoded['error'] ?? ''}'.trim().toLowerCase();
      if (code == 'forbidden_role' ||
          code == 'wrong_app_role' ||
          code == 'account_disabled' ||
          code == 'role_forbidden' ||
          code == 'user_role_not_found') {
        await clearStoredSessionTokens();
      }
    }
  } catch (_) {}
}

/// Makes an authenticated HTTP GET with auto-refresh on 401 and URL resolution.
Future<http.Response> babifixAuthGet(
  String url, {
  Map<String, String> extraHeaders = const {},
  Duration timeout = _kProAuthTimeout,
}) async {
  final fullUrl = _resolveProApiUrl(url);
  var token = await ensureValidProApiToken();
  final sw = Stopwatch()..start();
  var res = await http.get(
    Uri.parse(fullUrl),
    headers: {
      if (token != null) 'Authorization': 'Bearer $token',
      ...extraHeaders,
    },
  ).timeout(timeout);
  var refreshed = false;
  if (res.statusCode == 401 && token != null && token.isNotEmpty) {
    refreshed = true;
    final fresh = await babifixRefreshAccessToken();
    if (fresh != null) {
      res = await http.get(
        Uri.parse(fullUrl),
        headers: {'Authorization': 'Bearer $fresh', ...extraHeaders},
      ).timeout(timeout);
    }
  }
  await _purgeIfRejectedSession(res, afterRefreshFailure: refreshed);
  sw.stop();
  final bool rejectedAuth = res.statusCode == 401 || res.statusCode == 403;
  if (!rejectedAuth && (res.statusCode >= 500 || sw.elapsedMilliseconds >= 3000)) {
    unawaited(BabifixErrorReporter.reportHttpIssue(
      endpoint: Uri.tryParse(fullUrl)?.path ?? url,
      method: 'GET',
      statusCode: res.statusCode,
      durationMs: sw.elapsedMilliseconds,
    ));
  }
  return res;
}

/// Makes an authenticated HTTP POST with auto-refresh on 401 and URL resolution.
Future<http.Response> babifixAuthPost(
  String url, {
  Map<String, String> extraHeaders = const {},
  Object? body,
  Duration timeout = _kProAuthTimeout,
}) async {
  final fullUrl = _resolveProApiUrl(url);
  var token = await ensureValidProApiToken();
  final headers = {
    if (token != null) 'Authorization': 'Bearer $token',
    'Content-Type': 'application/json',
    ...extraHeaders,
  };
  final sw = Stopwatch()..start();
  var res = await http
      .post(Uri.parse(fullUrl), headers: headers, body: body)
      .timeout(timeout);
  var refreshed = false;
  if (res.statusCode == 401 && token != null && token.isNotEmpty) {
    refreshed = true;
    final fresh = await babifixRefreshAccessToken();
    if (fresh != null) {
      final h2 = {
        'Authorization': 'Bearer $fresh',
        'Content-Type': 'application/json',
        ...extraHeaders,
      };
      res = await http
          .post(Uri.parse(fullUrl), headers: h2, body: body)
          .timeout(timeout);
    }
  }
  await _purgeIfRejectedSession(res, afterRefreshFailure: refreshed);
  sw.stop();
  final bool rejectedAuth = res.statusCode == 401 || res.statusCode == 403;
  if (!rejectedAuth && (res.statusCode >= 500 || sw.elapsedMilliseconds >= 3000)) {
    unawaited(BabifixErrorReporter.reportHttpIssue(
      endpoint: Uri.tryParse(fullUrl)?.path ?? url,
      method: 'POST',
      statusCode: res.statusCode,
      durationMs: sw.elapsedMilliseconds,
    ));
  }
  return res;
}

/// Makes an authenticated HTTP PATCH with auto-refresh on 401 and URL resolution.
Future<http.Response> babifixAuthPatch(
  String url, {
  Map<String, String> extraHeaders = const {},
  Object? body,
  Duration timeout = _kProAuthTimeout,
}) async {
  final fullUrl = _resolveProApiUrl(url);
  var token = await ensureValidProApiToken();
  final headers = {
    if (token != null) 'Authorization': 'Bearer $token',
    'Content-Type': 'application/json',
    ...extraHeaders,
  };
  var res = await http
      .patch(Uri.parse(fullUrl), headers: headers, body: body)
      .timeout(timeout);
  var refreshed = false;
  if (res.statusCode == 401 && token != null && token.isNotEmpty) {
    refreshed = true;
    final fresh = await babifixRefreshAccessToken();
    if (fresh != null) {
      final h2 = {
        'Authorization': 'Bearer $fresh',
        'Content-Type': 'application/json',
        ...extraHeaders,
      };
      res = await http
          .patch(Uri.parse(fullUrl), headers: h2, body: body)
          .timeout(timeout);
    }
  }
  await _purgeIfRejectedSession(res, afterRefreshFailure: refreshed);
  return res;
}

void babifixRegisterFcm(String? token) {
  if (token != null && token.isNotEmpty) {
    BabifixFcm.registerTokenWithBackend(token);
  }
}

Future<Map<String, String>> babifixLoadProfile() async {
  final full = await babifixLoadProfileFull();
  return {
    'name': '${full['name'] ?? ''}',
    'email': '${full['email'] ?? ''}',
  };
}
