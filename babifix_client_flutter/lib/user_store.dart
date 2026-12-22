import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'babifix_api_config.dart';
import 'babifix_fcm.dart';
import 'json_utils.dart';
import 'shared/widgets/error_reporter.dart';
import 'social_auth_service.dart';

/// Profil local + session API Django BABIFIX.
/// Tokens JWT stockés de manière sécurisée via flutter_secure_storage.
class BabifixUserStore {
  BabifixUserStore._();

  static const _kSession = 'client_babifix_session_logged_in';
  static const _kLegacySession = 'babifix_session_logged_in';
  static const _kApiToken = 'client_babifix_api_token';
  static const _kRefreshToken = 'client_babifix_refresh_token';
  static const _kLegacyApiToken = 'babifix_api_token';
  static const _kLegacyRefreshToken = 'babifix_refresh_token';
  static const _kRole = 'client_babifix_account_role';
  static const _kName = 'client_babifix_profile_name';
  static const _kEmail = 'client_babifix_profile_email';
  static const _kPhone = 'client_babifix_profile_phone';
  static const _kAddress = 'client_babifix_profile_address';
  static const _kAddressLat = 'client_babifix_profile_address_lat';
  static const _kAddressLng = 'client_babifix_profile_address_lng';
  static const _kAvatarB64 = 'client_babifix_profile_avatar_b64';

  static const Duration _kAuthTimeout = Duration(seconds: 40);

  // Isolation stricte du Keychain iOS : accountName dedie a l'app Client
  // pour eviter toute collision avec Babifix Pro sous le meme groupe
  // de signature Sideloadly / Team ID.
  static final FlutterSecureStorage _secureStorage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
    iOptions: IOSOptions(
      accountName: 'babifix_client_secure_v2',
      accessibility: KeychainAccessibility.first_unlock_this_device,
    ),
  );

  // Lecture seule de migration securisee depuis l'ancien namespace partage.
  // On ne supprime JAMAIS l'ancien namespace pour ne pas impacter l'app Pro.
  static final FlutterSecureStorage _legacySecureStorage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
    iOptions: IOSOptions(
      accessibility: KeychainAccessibility.first_unlock_this_device,
    ),
  );

  static Future<String?> _readSecure(String key) async {
    try {
      return await _secureStorage.read(key: key);
    } catch (_) {
      return null;
    }
  }

  static Future<String?> _readLegacySecure(String key) async {
    try {
      return await _legacySecureStorage.read(key: key);
    } catch (_) {
      return null;
    }
  }

  static Future<void> _writeSecure(String key, String value) async {
    try {
      await _secureStorage.write(key: key, value: value);
    } catch (_) {}
  }

  static Future<void> _deleteSecure(String key) async {
    try {
      await _secureStorage.delete(key: key);
    } catch (_) {}
  }

  static bool _isAllowedClientRole(String role) =>
      role == 'client' || role == 'admin';

  static Future<String?> getApiToken() async {
    final v = await _readSecure(_kApiToken);
    if (v != null && v.isNotEmpty) return v;
    // Migration douce uniquement si le jeton herite appartient bien a un client.
    final legacy = await _readLegacySecure(_kLegacyApiToken);
    if (legacy != null && legacy.isNotEmpty) {
      final role = extractJwtRole(legacy);
      if (_isAllowedClientRole(role)) {
        await _writeSecure(_kApiToken, legacy);
        return legacy;
      }
    }
    return null;
  }

  /// Verifie que le client dispose d'un jeton exploitable (tente un refresh
  /// silencieux si l'access token manque mais qu'un refresh token existe).
  static Future<String?> ensureValidApiToken() async {
    final access = await getApiToken();
    if (access != null && access.isNotEmpty) return access;
    final refresh = await _getRefreshToken();
    if (refresh != null && refresh.isNotEmpty) {
      return refreshAccessToken();
    }
    return null;
  }

  /// Extrait le role depuis un JWT (a points `.`) ou un jeton Django signing (`:`).
  static String extractJwtRole(String? token) {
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

  static Future<void> _saveAccountRole(String? role) async {
    final prefs = await SharedPreferences.getInstance();
    final clean = (role ?? '').trim().toLowerCase();
    if (clean.isEmpty) {
      await prefs.remove(_kRole);
    } else {
      await prefs.setString(_kRole, clean);
    }
  }

  static bool _lastRefreshRejectedByServer = false;
  static Future<String?>? _refreshInFlight;

  static Future<void> _purgeIfSessionRejected(
    http.Response res, {
    bool afterRefreshFailure = false,
  }) async {
    if (res.statusCode == 401) {
      if (afterRefreshFailure && !_lastRefreshRejectedByServer) {
        // Ne pas supprimer la session locale sur timeout ou erreur reseau/5xx.
        return;
      }
      await socialDemoLogin();
      return;
    }
    if (res.statusCode != 403) return;
    try {
      final body = jsonDecode(res.body);
      if (body is Map) {
        final code = '${body['error'] ?? ''}'.trim().toLowerCase();
        if (code == 'forbidden_role' ||
            code == 'wrong_app_role' ||
            code == 'account_disabled' ||
            code == 'role_forbidden' ||
            code == 'user_role_not_found') {
          await socialDemoLogin();
        }
      }
    } catch (_) {}
  }

  static Future<void> saveApiToken(String? token) async {
    await _saveApiToken(token);
    if (token != null && token.isNotEmpty) {
      final role = extractJwtRole(token);
      if (role.isNotEmpty) await _saveAccountRole(role);
      await _setSession(true);
    }
  }

  static Future<void> _saveApiToken(String? token) async {
    if (token == null || token.isEmpty) {
      await _deleteSecure(_kApiToken);
    } else {
      await _writeSecure(_kApiToken, token);
    }
  }

  static Future<void> _saveRefreshToken(String? token) async {
    if (token == null || token.isEmpty) {
      await _deleteSecure(_kRefreshToken);
    } else {
      await _writeSecure(_kRefreshToken, token);
    }
  }

  static Future<String?> _getRefreshToken() async {
    final v = await _readSecure(_kRefreshToken);
    if (v != null && v.isNotEmpty) return v;
    final legacy = await _readLegacySecure(_kLegacyRefreshToken);
    if (legacy != null && legacy.isNotEmpty) {
      final role = extractJwtRole(legacy);
      if (_isAllowedClientRole(role)) {
        await _writeSecure(_kRefreshToken, legacy);
        return legacy;
      }
    }
    return null;
  }

  /// Tries to obtain a fresh access token using the stored refresh token.
  /// Single-flight lock prevents parallel 401 races when refresh tokens rotate.
  static Future<String?> refreshAccessToken() {
    final active = _refreshInFlight;
    if (active != null) return active;
    final future = _performRefreshAccessToken();
    _refreshInFlight = future;
    future.whenComplete(() {
      if (identical(_refreshInFlight, future)) {
        _refreshInFlight = null;
      }
    });
    return future;
  }

  static Future<String?> _performRefreshAccessToken() async {
    final refresh = await _getRefreshToken();
    if (refresh == null || refresh.isEmpty) {
      // Ne pas considerer une absence locale ou une erreur temporaire Keychain
      // comme un rejet explicite du serveur.
      _lastRefreshRejectedByServer = false;
      return null;
    }
    _lastRefreshRejectedByServer = false;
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
          final role = extractJwtRole(newAccess);
          if (role.isNotEmpty && !_isAllowedClientRole(role)) {
            _lastRefreshRejectedByServer = true;
            await socialDemoLogin();
            return null;
          }
          await _saveApiToken(newAccess);
          if (newRefresh != null && newRefresh.isNotEmpty) {
            await _saveRefreshToken(newRefresh);
          }
          await _setSession(true);
          return newAccess;
        }
      } else if (res.statusCode == 401 || res.statusCode == 403) {
        _lastRefreshRejectedByServer = true;
        await _saveApiToken(null);
        await _saveRefreshToken(null);
        await _setSession(false);
      }
    } catch (_) {
      _lastRefreshRejectedByServer = false;
    }
    return null;
  }

  static Future<http.Response> authGet(
    String url, {
    Map<String, String> extraHeaders = const {},
  }) async {
    var token = await ensureValidApiToken();
    final fullUrl = url.startsWith('http') ? url : '${babifixApiBaseUrl()}$url';
    final sw = Stopwatch()..start();
    var res = await http.get(
      Uri.parse(fullUrl),
      headers: {
        if (token != null) 'Authorization': 'Bearer $token',
        ...extraHeaders,
      },
    ).timeout(_kAuthTimeout);
    var refreshed = false;
    if (res.statusCode == 401 && token != null && token.isNotEmpty) {
      refreshed = true;
      final fresh = await refreshAccessToken();
      if (fresh != null) {
        res = await http.get(
          Uri.parse(fullUrl),
          headers: {'Authorization': 'Bearer $fresh', ...extraHeaders},
        ).timeout(_kAuthTimeout);
      }
    }
    await _purgeIfSessionRejected(res, afterRefreshFailure: refreshed);
    sw.stop();
    if (res.statusCode >= 500 || sw.elapsedMilliseconds >= 3000) {
      unawaited(BabifixErrorReporter.reportHttpIssue(
        endpoint: url,
        method: 'GET',
        statusCode: res.statusCode,
        durationMs: sw.elapsedMilliseconds,
      ));
    }
    return res;
  }

  /// Makes an authenticated HTTP POST, auto-refreshing the token on 401.
  static Future<http.Response> authPost(
    String url, {
    Map<String, String> extraHeaders = const {},
    Object? body,
  }) async {
    var token = await ensureValidApiToken();
    final fullUrl = url.startsWith('http') ? url : '${babifixApiBaseUrl()}$url';
    final headers = {
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
      ...extraHeaders,
    };
    final sw = Stopwatch()..start();
    var res = await http
        .post(Uri.parse(fullUrl), headers: headers, body: body)
        .timeout(_kAuthTimeout);
    var refreshed = false;
    if (res.statusCode == 401 && token != null && token.isNotEmpty) {
      refreshed = true;
      final fresh = await refreshAccessToken();
      if (fresh != null) {
        final h2 = {
          'Authorization': 'Bearer $fresh',
          'Content-Type': 'application/json',
          ...extraHeaders,
        };
        res = await http
            .post(Uri.parse(fullUrl), headers: h2, body: body)
            .timeout(_kAuthTimeout);
      }
    }
    await _purgeIfSessionRejected(res, afterRefreshFailure: refreshed);
    sw.stop();
    if (res.statusCode >= 500 || sw.elapsedMilliseconds >= 3000) {
      unawaited(BabifixErrorReporter.reportHttpIssue(
        endpoint: url,
        method: 'POST',
        statusCode: res.statusCode,
        durationMs: sw.elapsedMilliseconds,
      ));
    }
    return res;
  }

  static Future<http.Response> authPatch(
    String url, {
    Object? body,
  }) async {
    var token = await ensureValidApiToken();
    final fullUrl = url.startsWith('http') ? url : '${babifixApiBaseUrl()}$url';
    final headers = {
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
    };
    var res = await http
        .patch(Uri.parse(fullUrl), headers: headers, body: body)
        .timeout(_kAuthTimeout);
    var refreshed = false;
    if (res.statusCode == 401 && token != null && token.isNotEmpty) {
      refreshed = true;
      final fresh = await refreshAccessToken();
      if (fresh != null) {
        final h2 = {
          'Authorization': 'Bearer $fresh',
          'Content-Type': 'application/json',
        };
        res = await http
            .patch(Uri.parse(fullUrl), headers: h2, body: body)
            .timeout(_kAuthTimeout);
      }
    }
    await _purgeIfSessionRejected(res, afterRefreshFailure: refreshed);
    return res;
  }

  static Future<http.Response> authDelete(String url) async {
    var token = await ensureValidApiToken();
    final fullUrl = url.startsWith('http') ? url : '${babifixApiBaseUrl()}$url';
    final headers = {
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
    };
    var res = await http
        .delete(Uri.parse(fullUrl), headers: headers)
        .timeout(_kAuthTimeout);
    var refreshed = false;
    if (res.statusCode == 401 && token != null && token.isNotEmpty) {
      refreshed = true;
      final fresh = await refreshAccessToken();
      if (fresh != null) {
        final h2 = {
          'Authorization': 'Bearer $fresh',
          'Content-Type': 'application/json',
        };
        res = await http
            .delete(Uri.parse(fullUrl), headers: h2)
            .timeout(_kAuthTimeout);
      }
    }
    await _purgeIfSessionRejected(res, afterRefreshFailure: refreshed);
    return res;
  }

  static Future<bool> isLoggedIn() async {
    final p = await SharedPreferences.getInstance();
    var hasSessionKey = p.containsKey(_kSession);
    if (!hasSessionKey && p.containsKey(_kLegacySession)) {
      final legacyFlag = p.getBool(_kLegacySession) ?? false;
      await p.setBool(_kSession, legacyFlag);
      hasSessionKey = true;
    }
    final flagged = p.getBool(_kSession) ?? false;
    var access = await getApiToken();
    final refresh = await _getRefreshToken();
    if (!hasSessionKey) {
      // Sur iOS, le Keychain survit a une reinstallation alors que SharedPreferences
      // est vierge : purge uniquement le namespace client isole lors d'une reinstallation.
      if ((access != null && access.isNotEmpty) ||
          (refresh != null && refresh.isNotEmpty)) {
        await _saveApiToken(null);
        await _saveRefreshToken(null);
      }
      await p.setBool(_kSession, false);
      return false;
    }
    if (!flagged) {
      return false;
    }
    if ((access == null || access.isEmpty) &&
        refresh != null &&
        refresh.isNotEmpty) {
      access = await refreshAccessToken();
    }
    final extracted = extractJwtRole(access);
    final role = extracted.isNotEmpty
        ? extracted
        : (p.getString(_kRole) ?? '').trim().toLowerCase();
    if (role.isNotEmpty && !_isAllowedClientRole(role)) {
      await _saveApiToken(null);
      await _saveRefreshToken(null);
      await _saveAccountRole(null);
      await p.setBool(_kSession, false);
      return false;
    }
    final noAccess = access == null || access.isEmpty;
    final noRefresh = refresh == null || refresh.isEmpty;
    if (noAccess && noRefresh) {
      await p.setBool(_kSession, false);
      return false;
    }
    return true;
  }

  static Future<void> _setSession(bool v) async {
    final p = await SharedPreferences.getInstance();
    await p.setBool(_kSession, v);
  }

  static Future<Map<String, String>> loadProfile() async {
    final p = await SharedPreferences.getInstance();
    // Migration : lire depuis secure storage, repli sur SharedPreferences
    // pour les anciennes installations (migration transparente).
    final name = p.getString(_kName) ?? '';
    final email = await _secureStorage.read(key: _kEmail) ?? p.getString(_kEmail) ?? '';
    final phone = await _secureStorage.read(key: _kPhone) ?? p.getString(_kPhone) ?? '';
    final address = await _secureStorage.read(key: _kAddress) ?? p.getString(_kAddress) ?? '';
    final lat = await _secureStorage.read(key: _kAddressLat) ?? p.getString(_kAddressLat) ?? '';
    final lng = await _secureStorage.read(key: _kAddressLng) ?? p.getString(_kAddressLng) ?? '';
    return {
      'name': name,
      'email': email,
      'phone': phone,
      'address': address,
      'address_lat': lat,
      'address_lng': lng,
    };
  }

  /// Récupère le profil réel depuis le serveur (`/api/auth/me`) et le fusionne
  /// dans le stockage local : nom complet, email, téléphone saisis à
  /// l'inscription. Évite que le nom affiché soit l'email après reconnexion.
  /// Silencieux en cas d'échec réseau (on garde les valeurs locales).
  static Future<void> hydrateProfileFromServer() async {
    try {
      final token = await ensureValidApiToken();
      if (token == null || token.isEmpty) return;
      final res = await authGet('/api/auth/me');
      if (res.statusCode != 200) return;
      final d = jsonDecode(res.body) as Map<String, dynamic>;
      final serverName = (d['name'] ?? '').toString().trim();
      final serverEmail = (d['email'] ?? '').toString().trim();
      final serverPhone = (d['phone_e164'] ?? '').toString().trim();
      final local = await loadProfile();
      // On n'écrase un champ local que si le serveur a une valeur utile.
      await saveProfile(
        name: serverName.isNotEmpty ? serverName : null,
        email: serverEmail.isNotEmpty ? serverEmail : null,
        phone: serverPhone.isNotEmpty ? serverPhone : null,
      );
      // Si le serveur ne renvoie pas de nom mais que le local vaut l'email,
      // on évite d'afficher l'email comme nom.
      if (serverName.isEmpty) {
        final n = (local['name'] ?? '').trim();
        final em = (local['email'] ?? serverEmail).trim();
        if (n.isNotEmpty && n == em && n.contains('@')) {
          await saveProfile(name: n.split('@').first);
        }
      }
    } catch (_) {
      // Réseau indisponible : on conserve les valeurs locales.
    }
  }

  /// Pousse les modifications du profil vers le serveur (`/api/auth/me`) pour
  /// qu'elles persistent (visibles après reconnexion / sur un autre appareil).
  static Future<void> pushProfileToServer({
    String? name,
    String? email,
    String? phone,
    String? address,
    double? latitude,
    double? longitude,
  }) async {
    try {
      final token = await getApiToken();
      if (token == null || token.isEmpty) return;
      final body = <String, dynamic>{};
      if (name != null && name.trim().isNotEmpty) body['name'] = name.trim();
      if (email != null && email.trim().isNotEmpty) body['email'] = email.trim();
      if (phone != null && phone.trim().isNotEmpty) {
        body['phone_e164'] = phone.trim();
      }
      if (address != null && address.trim().isNotEmpty) {
        body['address'] = address.trim();
      }
      if (latitude != null) body['latitude'] = latitude;
      if (longitude != null) body['longitude'] = longitude;
      if (body.isEmpty) return;
      await authPost('/api/auth/me', body: jsonEncode(body));
    } catch (_) {
      // Silencieux : la valeur locale reste enregistrée.
    }
  }

  /// Coordonnées de l'adresse profil (lit le stockage chiffré puis repli prefs).
  static Future<({double lat, double lng})?> loadAddressCoords() async {
    var laStr = await _secureStorage.read(key: _kAddressLat);
    var loStr = await _secureStorage.read(key: _kAddressLng);
    if (laStr == null || loStr == null || laStr.isEmpty || loStr.isEmpty) {
      final p = await SharedPreferences.getInstance();
      laStr ??= p.getString(_kAddressLat);
      loStr ??= p.getString(_kAddressLng);
    }
    final la = double.tryParse(laStr ?? '');
    final lo = double.tryParse(loStr ?? '');
    if (la == null || lo == null) return null;
    return (lat: la, lng: lo);
  }

  static Future<Uint8List?> loadAvatarBytes() async {
    // Migration : lire depuis secure storage, repli sur SharedPreferences
    var s = await _secureStorage.read(key: _kAvatarB64);
    if (s == null || s.isEmpty) {
      final p = await SharedPreferences.getInstance();
      s = p.getString(_kAvatarB64);
    }
    if (s == null || s.isEmpty) return null;
    try {
      return base64Decode(s);
    } catch (_) {
      return null;
    }
  }

  static Future<void> saveProfile({
    String? name,
    String? email,
    String? phone,
    String? address,
    double? addressLat,
    double? addressLng,
  }) async {
    final prefs = await SharedPreferences.getInstance();
    if (name != null) await prefs.setString(_kName, name);
    // PII sensibles : stockage chiffre via flutter_secure_storage
    if (email != null) await _secureStorage.write(key: _kEmail, value: email);
    if (phone != null) await _secureStorage.write(key: _kPhone, value: phone);
    if (address != null) await _secureStorage.write(key: _kAddress, value: address);
    if (addressLat != null) {
      await _secureStorage.write(key: _kAddressLat, value: addressLat.toString());
    }
    if (addressLng != null) {
      await _secureStorage.write(key: _kAddressLng, value: addressLng.toString());
    }
    // Nettoyage des anciennes valeurs en clair dans SharedPreferences
    await prefs.remove(_kEmail);
    await prefs.remove(_kPhone);
    await prefs.remove(_kAddress);
    await prefs.remove(_kAddressLat);
    await prefs.remove(_kAddressLng);
  }

  static Future<void> saveAvatarBytes(Uint8List bytes) async {
    await _secureStorage.write(key: _kAvatarB64, value: base64Encode(bytes));
    // Nettoyage de l'ancienne valeur en clair
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_kAvatarB64);
  }

  static Future<void> clearAvatar() async {
    await _secureStorage.delete(key: _kAvatarB64);
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_kAvatarB64);
  }

  static Future<String?> register({
    required String email,
    required String password,
    required String name,
    required String phone,
    String countryCode = 'CI',
  }) async {
    final key = email.trim().toLowerCase();
    if (key.isEmpty || password.isEmpty) return 'Email et mot de passe requis.';
    final uri = Uri.parse('${babifixApiBaseUrl()}/api/auth/register');
    try {
      // Timeout borné (cold start serveur). Sans ça, l'inscription pouvait
      // « traîner » puis tomber en fallback local silencieux → compte jamais
      // créé en base (donc invisible dans l'admin) et reconnexion impossible.
      final res = await http
          .post(
            uri,
            headers: {'Content-Type': 'application/json'},
            body: jsonEncode({
              'username': key,
              'email': key, // Ajouter le champ email
              'name': name.trim(), // Nom complet → persiste côté serveur
              'password': password,
              'role': 'client',
              'phone_e164': phone.trim(),
              'country_code': countryCode,
            }),
          )
          .timeout(const Duration(seconds: 45));
      if (res.statusCode == 201) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final token = (data['token'] ?? data['access']) as String?;
        final refreshToken = data['refresh'] as String?;
        if (token != null) {
          await _saveApiToken(token);
          if (refreshToken != null && refreshToken.isNotEmpty) {
            await _saveRefreshToken(refreshToken);
          }
          await saveProfile(
            name: name.trim(),
            email: email.trim(),
            phone: phone.trim(),
          );
          await _saveAccountRole('client');
          await _setSession(true);
          BabifixFcm.registerTokenWithBackend(token).catchError((_) {});
          return null;
        }
      }
      // Messages serveur lisibles (compte déjà existant, etc.).
      try {
        final err = jsonDecode(res.body) as Map<String, dynamic>;
        final code = '${err['error'] ?? ''}';
        if (code == 'username_exists') {
          return 'Un compte existe déjà avec cet email. Connectez-vous.';
        }
        if (code == 'password_too_short') {
          return 'Mot de passe trop court (8 caractères minimum).';
        }
        return code.isNotEmpty ? code : 'Inscription impossible (HTTP ${res.statusCode}).';
      } catch (_) {
        return 'Inscription impossible (HTTP ${res.statusCode}).';
      }
    } catch (e) {
      // Réseau / serveur indisponible : on NE crée PAS un compte local trompeur
      // (il ne serait pas en base). On demande de réessayer — le 2e essai marche
      // une fois le serveur réveillé.
      return 'Connexion au serveur impossible. Vérifiez votre réseau et réessayez.';
    }
  }

  static Future<String?> login(String email, String password) async {
    final identifier = email.trim();
    final key = identifier.toLowerCase();
    final uri = Uri.parse('${babifixApiBaseUrl()}/api/auth/login');
    try {
      // Timeout borné : sans ça, un cold start Render (serveur endormi) faisait
      // « tourner » le login à l'infini. 45 s = marge pour le réveil serveur.
      final res = await http
          .post(
            uri,
            headers: {'Content-Type': 'application/json'},
            // Le backend accepte email, nom d'utilisateur ou nom complet
            // (adminpanel/views.py -> api_auth_login) : un seul champ suffit.
            body: jsonEncode({
              'username': key,
              'password': password,
              'app_role': 'client',
            }),
          )
          .timeout(const Duration(seconds: 45));
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        // Support both {"token": "..."} and {"access": "...", "refresh": "..."} formats
        final token = (data['token'] ?? data['access']) as String?;
        final refreshToken = data['refresh'] as String?;
        if (token != null && token.isNotEmpty) {
          final role = (data['role'] ?? extractJwtRole(token)).toString().trim().toLowerCase();
          if (role.isNotEmpty && role != 'client' && role != 'admin') {
            return 'Ce compte est enregistre comme Prestataire. Utilisez l\'application Babifix Pro.';
          }
          await _saveApiToken(token);
          if (refreshToken != null) await _saveRefreshToken(refreshToken);
          // Email d'abord, puis on récupère nom/téléphone réels du serveur
          // (ne PAS mettre name=username : ce serait l'email).
          await saveProfile(email: identifier);
          await _saveAccountRole(role.isNotEmpty ? role : 'client');
          await _setSession(true);
          // Hydratation du profil EN ARRIÈRE-PLAN : ne pas bloquer l'entrée dans
          // l'app (sinon ~12 s d'attente supplémentaires après l'auth réussie).
          hydrateProfileFromServer().catchError((_) {});
          // FCM en arrière-plan : ne JAMAIS bloquer le retour du login
          // (si l'enregistrement du token traîne, l'utilisateur entre quand même).
          BabifixFcm.registerTokenWithBackend(token).catchError((_) {});
          return null;
        }
        // 200 sans jeton : le serveur n'a pas réellement authentifié. Ne pas
        // ouvrir une session sans jeton, sinon tous les appels API échouent.
        return 'Réponse du serveur invalide. Réessayez.';
      }
      // Le serveur a RÉPONDU : une session locale sans jeton serait une fausse
      // connexion (l'app s'ouvre puis tous les appels API sont rejetés). On
      // renvoie donc un message explicite au lieu de basculer en local.
      if (res.statusCode == 400 || res.statusCode == 401) {
        return 'Identifiant ou mot de passe incorrect.';
      }
      if (res.statusCode == 403) {
        final formatted = babifixFormatApiErrorBody(res.body);
        if (formatted.isNotEmpty) return formatted;
        return 'Compte suspendu ou non autorisé. Contactez le support.';
      }
      if (res.statusCode == 429) {
        return 'Trop de tentatives. Patientez une minute puis réessayez.';
      }
      if (res.statusCode >= 500) {
        return 'Le serveur est indisponible (erreur ${res.statusCode}). '
            'Réessayez dans un instant.';
      }
      return 'Connexion impossible (erreur ${res.statusCode}).';
    } catch (_) {
      // Exception réseau (serveur injoignable, DNS, timeout) : c'est le SEUL cas
      // où l'on n'a aucune réponse. On ne crée plus de session sans jeton.
      return 'Serveur injoignable. Vérifiez votre connexion Internet, puis réessayez.';
    }
  }

  /// Enregistre une session complete obtenue via /api/auth/verify-phone-otp/.
  static Future<String?> completePhoneOtpSession({
    required String accessToken,
    String? refreshToken,
    String role = 'client',
    String? phoneE164,
    String? name,
  }) async {
    final normRole = role.trim().toLowerCase();
    if (normRole.isNotEmpty && normRole != 'client' && normRole != 'admin') {
      return 'Ce compte est un compte Prestataire. Utilisez Babifix Pro.';
    }
    if (accessToken.isEmpty) return 'Session serveur invalide.';
    await _saveApiToken(accessToken);
    if (refreshToken != null && refreshToken.isNotEmpty) {
      await _saveRefreshToken(refreshToken);
    }
    await _saveAccountRole(normRole.isNotEmpty ? normRole : 'client');
    await saveProfile(
      name: (name ?? '').trim().isNotEmpty ? name!.trim() : null,
      phone: (phoneE164 ?? '').trim().isNotEmpty ? phoneE164!.trim() : null,
    );
    await _setSession(true);
    hydrateProfileFromServer().catchError((_) {});
    BabifixFcm.registerTokenWithBackend(accessToken).catchError((_) {});
    return null;
  }

  /// Inscription Client zero friction : Telephone verifie + Nom/Prenom + Commune/GPS.
  static Future<String?> registerByPhone({
    required String name,
    required String phoneE164,
    required String phoneVerificationProof,
    String commune = '',
    double? latitude,
    double? longitude,
    String email = '',
    String password = '',
    String countryCode = 'CI',
  }) async {
    final cleanPhone = phoneE164.trim();
    if (name.trim().isEmpty) return 'Nom complet requis.';
    if (cleanPhone.isEmpty || phoneVerificationProof.trim().isEmpty) {
      return 'Verification telephone OTP requise.';
    }
    final uri = Uri.parse('${babifixApiBaseUrl()}/api/auth/register');
    try {
      final res = await http
          .post(
            uri,
            headers: const {'Content-Type': 'application/json'},
            body: jsonEncode({
              'role': 'client',
              'name': name.trim(),
              'phone_e164': cleanPhone,
              'phone_verification_proof': phoneVerificationProof.trim(),
              if (commune.trim().isNotEmpty) 'commune': commune.trim(),
              if (latitude != null) 'latitude': latitude,
              if (longitude != null) 'longitude': longitude,
              if (email.trim().isNotEmpty) 'email': email.trim().toLowerCase(),
              if (password.isNotEmpty) 'password': password,
              'country_code': countryCode,
            }),
          )
          .timeout(const Duration(seconds: 60));
      if (res.statusCode == 201 || res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final token = (data['token'] ?? data['access'])?.toString() ?? '';
        final refresh = data['refresh']?.toString();
        final err = await completePhoneOtpSession(
          accessToken: token,
          refreshToken: refresh,
          role: 'client',
          phoneE164: cleanPhone,
          name: name.trim(),
        );
        if (err == null && (commune.trim().isNotEmpty || (latitude != null && longitude != null))) {
          await saveProfile(
            address: commune.trim().isNotEmpty ? commune.trim() : null,
            addressLat: latitude,
            addressLng: longitude,
          );
        }
        return err;
      }
      final formatted = babifixFormatApiErrorBody(res.body);
      if (formatted.isNotEmpty) return formatted;
      return 'Inscription impossible (HTTP ${res.statusCode}).';
    } catch (_) {
      return 'Serveur injoignable. Verifiez votre connexion Internet.';
    }
  }

  /// Sign in with Google via google_sign_in + backend BABIFIX.
  /// Returns null on success, error string on failure.
  static Future<String?> tryGoogleAuth() async {
    final result = await SocialAuthService.signInWithGoogle();
    if (!result.isSuccess) return result.error;
    final token = result.accessToken;
    // Sans jeton serveur, inutile d'ouvrir une session : tous les appels
    // API seraient rejetés (même logique que login()).
    if (token == null || token.isEmpty) {
      return 'Connexion Google acceptée mais le serveur n\'a pas renvoyé de session. Réessayez.';
    }
    final role = (result.role.isNotEmpty ? result.role : extractJwtRole(token))
        .trim()
        .toLowerCase();
    if (role.isNotEmpty && role != 'client' && role != 'admin') {
      return 'Ce compte Google est enregistre comme Prestataire. Utilisez Babifix Pro.';
    }
    await saveProfile(name: result.name ?? '', email: result.email ?? '');
    await _saveApiToken(token);
    if (result.refreshToken != null && result.refreshToken!.isNotEmpty) {
      await _saveRefreshToken(result.refreshToken);
    }
    await _saveAccountRole(role.isNotEmpty ? role : 'client');
    await _setSession(true);
    hydrateProfileFromServer().catchError((_) {});
    BabifixFcm.registerTokenWithBackend(token).catchError((_) {});
    return null; // success
  }

  /// Sign in with Apple via sign_in_with_apple + backend BABIFIX.
  /// Returns null on success, error string on failure.
  static Future<String?> tryAppleAuth() async {
    final result = await SocialAuthService.signInWithApple();
    if (!result.isSuccess) return result.error;
    final token = result.accessToken;
    if (token == null || token.isEmpty) {
      return 'Connexion Apple acceptée mais le serveur n\'a pas renvoyé de session. Réessayez.';
    }
    final role = (result.role.isNotEmpty ? result.role : extractJwtRole(token))
        .trim()
        .toLowerCase();
    if (role.isNotEmpty && role != 'client' && role != 'admin') {
      return 'Ce compte Apple est enregistre comme Prestataire. Utilisez Babifix Pro.';
    }
    await saveProfile(name: result.name ?? '', email: result.email ?? '');
    await _saveApiToken(token);
    if (result.refreshToken != null && result.refreshToken!.isNotEmpty) {
      await _saveRefreshToken(result.refreshToken);
    }
    await _saveAccountRole(role.isNotEmpty ? role : 'client');
    await _setSession(true);
    hydrateProfileFromServer().catchError((_) {});
    BabifixFcm.registerTokenWithBackend(token).catchError((_) {});
    return null; // success
  }

  static Future<void> socialDemoLogin() async {
    await _saveApiToken(null);
    await _saveRefreshToken(null);
    await _saveAccountRole(null);
    await _deleteSecure(_kEmail);
    await _deleteSecure(_kPhone);
    await _deleteSecure(_kAvatarB64);
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_kName);
    await prefs.remove(_kEmail);
    await prefs.remove(_kPhone);
    await prefs.remove(_kAvatarB64);
    await _setSession(false);
  }

  static Future<void> logout() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_kSession, false);
    await prefs.remove(_kRole);
    await prefs.remove(_kApiToken);
    await prefs.remove(_kRefreshToken);
    await prefs.remove(_kName);
    await prefs.remove(_kEmail);
    await prefs.remove(_kPhone);
    await prefs.remove(_kAddress);
    await prefs.remove(_kAvatarB64);
    await _deleteSecure(_kApiToken);
    await _deleteSecure(_kRefreshToken);
    await _deleteSecure(_kEmail);
    await _deleteSecure(_kPhone);
    await _deleteSecure(_kAddress);
    await _deleteSecure(_kAddressLat);
    await _deleteSecure(_kAddressLng);
    await _deleteSecure(_kAvatarB64);
    await _deleteSecure(_kName);
  }
}
