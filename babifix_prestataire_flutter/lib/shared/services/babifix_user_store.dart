import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../babifix_api_config.dart';
import '../../babifix_fcm.dart';
import '../auth_utils.dart';
import '../error_utils.dart';
import '../social_auth_service.dart';

/// Profil local + session API Django BABIFIX.
/// Tokens JWT stockés de manière sécurisée via flutter_secure_storage.
class BabifixUserStore {
  BabifixUserStore._();

  static const _kSession = 'babifix_session_logged_in';
  static const _kApiToken = 'babifix_api_token';
  static const _kRefreshToken = 'babifix_refresh_token';
  static const _kRole = 'babifix_pro_account_role';
  static const _kName = 'babifix_profile_name';
  static const _kEmail = 'babifix_profile_email';
  static const _kPhone = 'babifix_profile_phone';
  static const _kAddress = 'babifix_profile_address';
  static const _kAvatarB64 = 'babifix_profile_avatar_b64';

  static final FlutterSecureStorage _secureStorage = FlutterSecureStorage(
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

  static Future<String?> getApiToken() async {
    return _readSecure(_kApiToken);
  }

  /// Extrait le role depuis un JWT (`.`) ou un jeton Django signing (`:`).
  static String extractTokenRole(String? token) => extractBabifixTokenRole(token);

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

  static Future<void> _saveApiToken(String? token) async {
    await writeStoredApiToken(token);
  }

  static Future<void> _saveRefreshToken(String? token) async {
    await writeStoredRefreshToken(token);
  }

  static Future<String?> _getRefreshToken() async {
    return _readSecure(_kRefreshToken);
  }

  /// Tries to obtain a fresh access token using the stored refresh token.
  /// Single-flight lock avoids concurrent 401 calls blacklisting rotated tokens.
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
      _lastRefreshRejectedByServer = true;
      return null;
    }
    _lastRefreshRejectedByServer = false;
    try {
      final res = await http.post(
        Uri.parse('${babifixApiBaseUrl()}/api/auth/refresh/'),
        headers: {'Content-Type': 'application/json'},
        body: jsonEncode({'refresh': refresh}),
      ).timeout(_kTimeout);
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final newAccess = (data['access'] ?? data['token']) as String?;
        final newRefresh = data['refresh'] as String?;
        if (newAccess != null && newAccess.isNotEmpty) {
          await _saveApiToken(newAccess);
          if (newRefresh != null && newRefresh.isNotEmpty) {
            await _saveRefreshToken(newRefresh);
          }
          await _setSession(true);
          return newAccess;
        }
      } else if (res.statusCode == 401 || res.statusCode == 403) {
        _lastRefreshRejectedByServer = true;
        await clearStoredSessionTokens();
      }
    } catch (_) {
      _lastRefreshRejectedByServer = false;
    }
    return null;
  }

  /// Timeout de TOUS les appels authentifiés.
  ///
  /// Sans lui, une requête se figeait INDÉFINIMENT quand le serveur Render
  /// (offre gratuite) se réveille : l'utilisateur cliquait « Confirmer », rien
  /// ne se passait, aucune erreur — il recliquait en boucle. 60 s couvre le
  /// cold start (~50 s) tout en garantissant qu'on échoue TOUJOURS un jour.
  static const Duration _kTimeout = Duration(seconds: 60);

  static Future<http.Response> authGet(
    String url, {
    Map<String, String> extraHeaders = const {},
  }) async {
    var token = await getApiToken();
    final fullUrl = url.startsWith('http') ? url : '${babifixApiBaseUrl()}$url';
    var res = await http.get(
      Uri.parse(fullUrl),
      headers: {
        if (token != null) 'Authorization': 'Bearer $token',
        ...extraHeaders,
      },
    ).timeout(_kTimeout);
    var refreshed = false;
    if (res.statusCode == 401) {
      refreshed = true;
      final fresh = await refreshAccessToken();
      if (fresh != null) {
        res = await http.get(
          Uri.parse(fullUrl),
          headers: {'Authorization': 'Bearer $fresh', ...extraHeaders},
        ).timeout(_kTimeout);
      }
    }
    await _purgeIfSessionRejected(res, afterRefreshFailure: refreshed);
    return res;
  }

  static Future<http.Response> authPost(
    String url, {
    Map<String, String> extraHeaders = const {},
    Object? body,
  }) async {
    var token = await getApiToken();
    final fullUrl = url.startsWith('http') ? url : '${babifixApiBaseUrl()}$url';
    final headers = {
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
      ...extraHeaders,
    };
    var res = await http
        .post(Uri.parse(fullUrl), headers: headers, body: body)
        .timeout(_kTimeout);
    var refreshed = false;
    if (res.statusCode == 401) {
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
            .timeout(_kTimeout);
      }
    }
    await _purgeIfSessionRejected(res, afterRefreshFailure: refreshed);
    return res;
  }

  static Future<bool> isLoggedIn() async {
    final p = await SharedPreferences.getInstance();
    final hasSessionKey = p.containsKey(_kSession);
    var token = await getApiToken();
    final refresh = await _getRefreshToken();
    if (!hasSessionKey && (token == null || token.isEmpty)) {
      return false;
    }
    if (hasSessionKey && !(p.getBool(_kSession) ?? false)) {
      if (token != null && token.isNotEmpty) {
        // Si un jeton valide existe (ex. ecrits via login_screen legacy), ne pas l'effacer.
        await p.setBool(_kSession, true);
      } else {
        return false;
      }
    }
    if ((token == null || token.isEmpty) &&
        refresh != null &&
        refresh.isNotEmpty) {
      token = await refreshAccessToken();
    }
    if (token == null || token.isEmpty) return false;
    final extracted = extractTokenRole(token);
    final role = extracted.isNotEmpty
        ? extracted
        : (p.getString(_kRole) ?? '').trim().toLowerCase();
    if (role.isNotEmpty && role != 'prestataire' && role != 'provider' && role != 'admin') {
      await _saveApiToken(null);
      await _saveRefreshToken(null);
      await _saveAccountRole(null);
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
    return {
      'name': p.getString(_kName) ?? '',
      'email': p.getString(_kEmail) ?? '',
      'phone': p.getString(_kPhone) ?? '',
      'address': p.getString(_kAddress) ?? '',
    };
  }

  static Future<Uint8List?> loadAvatarBytes() async {
    final p = await SharedPreferences.getInstance();
    final s = p.getString(_kAvatarB64);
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
  }) async {
    final prefs = await SharedPreferences.getInstance();
    if (name != null) await prefs.setString(_kName, name);
    if (email != null) await prefs.setString(_kEmail, email);
    if (phone != null) await prefs.setString(_kPhone, phone);
    if (address != null) await prefs.setString(_kAddress, address);
  }

  static Future<void> saveAvatarBytes(Uint8List bytes) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_kAvatarB64, base64Encode(bytes));
  }

  static Future<void> clearAvatar() async {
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
      final res = await http.post(
        uri,
        headers: {'Content-Type': 'application/json'},
        body: jsonEncode({
          'username': key,
          'email': key,
          'password': password,
          'role': 'prestataire',
          'phone_e164': phone.trim(),
          'country_code': countryCode,
        }),
      ).timeout(_kTimeout);
      if (res.statusCode == 201) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final token = (data['token'] ?? data['access']) as String?;
        if (token != null && token.isNotEmpty) {
          await _saveApiToken(token);
          await _saveAccountRole('prestataire');
          await saveProfile(
            name: name.trim(),
            email: email.trim(),
            phone: phone.trim(),
          );
          await _setSession(true);
          await BabifixFcm.registerTokenWithBackend(token);
          return null;
        }
      }
      try {
        final parsed = apiErrorMessage(res.body);
        if (parsed != null && parsed.isNotEmpty) return parsed;
        final err = jsonDecode(res.body) as Map<String, dynamic>;
        return '${err['error'] ?? 'Erreur inscription'}';
      } catch (_) {
        return 'Inscription impossible (HTTP ${res.statusCode}).';
      }
    } catch (_) {
      return 'Serveur inaccessible. Vérifiez votre connexion réseau.';
    }
  }

  static Future<String?> login(String email, String password) async {
    final key = email.trim().toLowerCase();
    final uri = Uri.parse('${babifixApiBaseUrl()}/api/auth/login');
    try {
      final res = await http.post(
        uri,
        headers: {'Content-Type': 'application/json'},
        body: jsonEncode({
          'username': key,
          'password': password,
          'app_role': 'prestataire',
        }),
      ).timeout(_kTimeout);
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final token = (data['token'] ?? data['access']) as String?;
        final refreshToken = data['refresh'] as String?;
        final username = data['username'] as String? ?? key;
        if (token != null && token.isNotEmpty) {
          final role = (data['role'] ?? extractTokenRole(token)).toString().trim().toLowerCase();
          if (role.isNotEmpty &&
              role != 'prestataire' &&
              role != 'provider' &&
              role != 'admin') {
            return 'Ce compte est un compte Client. Utilisez l\'application BABIFIX Client.';
          }
          await _saveApiToken(token);
          if (refreshToken != null) await _saveRefreshToken(refreshToken);
          await _saveAccountRole(role.isNotEmpty ? role : 'prestataire');
          await saveProfile(name: username, email: email.trim());
          await _setSession(true);
          await BabifixFcm.registerTokenWithBackend(token);
          return null;
        }
        return 'Réponse serveur invalide (jeton manquant).';
      }
      if (res.statusCode == 400 || res.statusCode == 401) {
        return 'Identifiant ou mot de passe incorrect.';
      }
      if (res.statusCode == 403) {
        final parsed = apiErrorMessage(res.body);
        if (parsed != null && parsed.isNotEmpty) return parsed;
        return 'Compte suspendu ou non autorisé. Contactez l\'administrateur.';
      }
      if (res.statusCode == 429) {
        return 'Trop de tentatives. Réessayez dans quelques minutes.';
      }
      return 'Connexion refusée (HTTP ${res.statusCode}).';
    } catch (_) {
      return 'Serveur inaccessible. Vérifiez votre connexion réseau.';
    }
  }

  /// Sign in with Google via google_sign_in + backend BABIFIX.
  /// Returns null on success, error string on failure.
  static Future<String?> tryGoogleAuth() async {
    final result = await SocialAuthService.signInWithGoogle();
    if (!result.isSuccess) return result.error;
    final token = result.accessToken;
    if (token == null || token.isEmpty) {
      return 'Connexion Google acceptee mais session manquante.';
    }
    final role = (result.role.isNotEmpty ? result.role : extractTokenRole(token))
        .trim()
        .toLowerCase();
    if (role.isNotEmpty && role != 'prestataire' && role != 'provider' && role != 'admin') {
      return 'Ce compte Google est un compte Client. Utilisez l\'app Client.';
    }
    await _saveApiToken(token);
    if (result.refreshToken != null && result.refreshToken!.isNotEmpty) {
      await _saveRefreshToken(result.refreshToken);
    }
    await _saveAccountRole(role.isNotEmpty ? role : 'prestataire');
    await saveProfile(name: result.name ?? '', email: result.email ?? '');
    await _setSession(true);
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
      return 'Connexion Apple acceptee mais session manquante.';
    }
    final role = (result.role.isNotEmpty ? result.role : extractTokenRole(token))
        .trim()
        .toLowerCase();
    if (role.isNotEmpty && role != 'prestataire' && role != 'provider' && role != 'admin') {
      return 'Ce compte Apple est un compte Client. Utilisez l\'app Client.';
    }
    await _saveApiToken(token);
    if (result.refreshToken != null && result.refreshToken!.isNotEmpty) {
      await _saveRefreshToken(result.refreshToken);
    }
    await _saveAccountRole(role.isNotEmpty ? role : 'prestataire');
    await saveProfile(name: result.name ?? '', email: result.email ?? '');
    await _setSession(true);
    BabifixFcm.registerTokenWithBackend(token).catchError((_) {});
    return null; // success
  }

  static Future<void> socialDemoLogin() async {
    await _saveApiToken(null);
    await _saveRefreshToken(null);
    await _saveAccountRole(null);
    await saveProfile(name: '', email: '');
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
    await _secureStorage.delete(key: _kApiToken);
    await _secureStorage.delete(key: _kRefreshToken);
    await _secureStorage.delete(key: _kName);
    await _secureStorage.delete(key: _kEmail);
    await _secureStorage.delete(key: _kPhone);
    await _secureStorage.delete(key: _kAvatarB64);
  }
}
