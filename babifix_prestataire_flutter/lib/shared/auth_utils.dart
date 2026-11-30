import 'dart:async';
import 'dart:convert';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

import '../babifix_api_config.dart';
import '../babifix_fcm.dart';
import 'widgets/error_reporter.dart';

const kBabifixApiToken = 'babifix_api_token';
const _kRefreshToken = 'babifix_refresh_token';
const _kProfileName = 'babifix_profile_name';
const _kProfileEmail = 'babifix_profile_email';
const _kProfileId = 'babifix_profile_id';

Future<void> babifixSaveProfile({
  required String name,
  required String email,
  int? id,
}) async {
  final p = await SharedPreferences.getInstance();
  await p.setString(_kProfileName, name);
  // PII sensibles : stockage chiffre via flutter_secure_storage
  await _secureStorage.write(key: _kProfileEmail, value: email);
  if (id != null) await _secureStorage.write(key: _kProfileId, value: id.toString());
  // Nettoyage des anciennes valeurs en clair
  await p.remove(_kProfileEmail);
  await p.remove(_kProfileId);
}

Future<Map<String, dynamic>> babifixLoadProfileFull() async {
  final p = await SharedPreferences.getInstance();
  // Migration : lire depuis secure storage, repli sur SharedPreferences
  final email = await _secureStorage.read(key: _kProfileEmail) ?? p.getString(_kProfileEmail) ?? '';
  final idStr = await _secureStorage.read(key: _kProfileId);
  final id = idStr != null ? int.tryParse(idStr) : p.getInt(_kProfileId);
  return {
    'name': p.getString(_kProfileName) ?? '',
    'email': email,
    'id': id,
  };
}

const FlutterSecureStorage _secureStorage = FlutterSecureStorage(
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

Future<String?> readStoredApiToken() async {
  return _readSecureAuth(kBabifixApiToken);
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
      await p.setBool('babifix_session_logged_in', false);
      await p.remove('babifix_pro_account_role');
    }
  } else {
    await _writeSecureAuth(kBabifixApiToken, t);
    await p.setBool('babifix_session_logged_in', true);
    final role = extractBabifixTokenRole(t);
    if (role.isNotEmpty) {
      await p.setString('babifix_pro_account_role', role);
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
  await p.setBool('babifix_session_logged_in', false);
  await p.remove('babifix_pro_account_role');
}

bool _proRefreshRejectedByServer = false;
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
  final refresh = await _readSecureAuth(_kRefreshToken);
  if (refresh == null || refresh.isEmpty) {
    _proRefreshRejectedByServer = true;
    return null;
  }
  _proRefreshRejectedByServer = false;
  try {
    final res = await http.post(
      Uri.parse('${babifixApiBaseUrl()}/api/auth/refresh/'),
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode({'refresh': refresh}),
    ).timeout(const Duration(seconds: 25));
    if (res.statusCode == 200) {
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      final newAccess = (data['access'] ?? data['token']) as String?;
      final newRefresh = data['refresh'] as String?;
      if (newAccess != null && newAccess.isNotEmpty) {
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

/// Makes an authenticated HTTP GET with auto-refresh on 401.
Future<http.Response> babifixAuthGet(
  String url, {
  Map<String, String> extraHeaders = const {},
}) async {
  var token = await readStoredApiToken();
  final sw = Stopwatch()..start();
  var res = await http.get(
    Uri.parse(url),
    headers: {
      if (token != null) 'Authorization': 'Bearer $token',
      ...extraHeaders,
    },
  );
  var refreshed = false;
  if (res.statusCode == 401) {
    refreshed = true;
    final fresh = await babifixRefreshAccessToken();
    if (fresh != null) {
      res = await http.get(
        Uri.parse(url),
        headers: {'Authorization': 'Bearer $fresh', ...extraHeaders},
      );
    }
  }
  await _purgeIfRejectedSession(res, afterRefreshFailure: refreshed);
  sw.stop();
  final bool rejectedAuth = res.statusCode == 401 || res.statusCode == 403;
  if (!rejectedAuth && (res.statusCode >= 500 || sw.elapsedMilliseconds >= 3000)) {
    unawaited(BabifixErrorReporter.reportHttpIssue(
      endpoint: Uri.tryParse(url)?.path ?? url,
      method: 'GET',
      statusCode: res.statusCode,
      durationMs: sw.elapsedMilliseconds,
    ));
  }
  return res;
}

/// Makes an authenticated HTTP POST with auto-refresh on 401.
Future<http.Response> babifixAuthPost(
  String url, {
  Map<String, String> extraHeaders = const {},
  Object? body,
}) async {
  var token = await readStoredApiToken();
  final headers = {
    if (token != null) 'Authorization': 'Bearer $token',
    'Content-Type': 'application/json',
    ...extraHeaders,
  };
  final sw = Stopwatch()..start();
  var res = await http.post(Uri.parse(url), headers: headers, body: body);
  var refreshed = false;
  if (res.statusCode == 401) {
    refreshed = true;
    final fresh = await babifixRefreshAccessToken();
    if (fresh != null) {
      final h2 = {
        'Authorization': 'Bearer $fresh',
        'Content-Type': 'application/json',
        ...extraHeaders,
      };
      res = await http.post(Uri.parse(url), headers: h2, body: body);
    }
  }
  await _purgeIfRejectedSession(res, afterRefreshFailure: refreshed);
  sw.stop();
  final bool rejectedAuth = res.statusCode == 401 || res.statusCode == 403;
  if (!rejectedAuth && (res.statusCode >= 500 || sw.elapsedMilliseconds >= 3000)) {
    unawaited(BabifixErrorReporter.reportHttpIssue(
      endpoint: Uri.tryParse(url)?.path ?? url,
      method: 'POST',
      statusCode: res.statusCode,
      durationMs: sw.elapsedMilliseconds,
    ));
  }
  return res;
}

void babifixRegisterFcm(String? token) {
  if (token != null && token.isNotEmpty) {
    BabifixFcm.registerTokenWithBackend(token);
  }
}

Future<Map<String, String>> babifixLoadProfile() async {
  final p = await SharedPreferences.getInstance();
  return {
    'name': p.getString(_kProfileName) ?? '',
    'email': p.getString(_kProfileEmail) ?? '',
  };
}
