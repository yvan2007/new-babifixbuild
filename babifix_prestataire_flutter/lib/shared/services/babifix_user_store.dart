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

  static const _kSession = 'pro_babifix_session_logged_in';
  static const _kRole = 'pro_babifix_account_role';
  static const _kName = 'pro_babifix_profile_name';
  static const _kEmail = 'pro_babifix_profile_email';
  static const _kPhone = 'pro_babifix_profile_phone';
  static const _kAddress = 'pro_babifix_profile_address';
  static const _kAvatarB64 = 'pro_babifix_profile_avatar_b64';

  static final FlutterSecureStorage _secureStorage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
    iOptions: IOSOptions(
      accountName: 'babifix_pro_secure_v2',
      accessibility: KeychainAccessibility.first_unlock_this_device,
    ),
  );

  static Future<String?> getApiToken() async {
    return readStoredApiToken();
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

  static Future<void> _saveApiToken(String? token) async {
    await writeStoredApiToken(token);
  }

  static Future<void> _saveRefreshToken(String? token) async {
    await writeStoredRefreshToken(token);
  }

  static Future<String?> _getRefreshToken() async {
    return readStoredRefreshToken();
  }

  /// Delegue au verrou single-flight unique dans auth_utils.dart pour eviter
  /// toute concurrence de rotation de refresh token entre deux clients HTTP.
  static Future<String?> refreshAccessToken() {
    return babifixRefreshAccessToken();
  }

  /// Timeout de TOUS les appels authentifies (couvre le cold start Render).
  static const Duration _kTimeout = Duration(seconds: 60);

  static Future<http.Response> authGet(
    String url, {
    Map<String, String> extraHeaders = const {},
  }) {
    return babifixAuthGet(
      url,
      extraHeaders: extraHeaders,
      timeout: _kTimeout,
    );
  }

  static Future<http.Response> authPost(
    String url, {
    Map<String, String> extraHeaders = const {},
    Object? body,
  }) {
    return babifixAuthPost(
      url,
      extraHeaders: extraHeaders,
      body: body,
      timeout: _kTimeout,
    );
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
        final refreshToken = data['refresh'] as String?;
        if (token != null && token.isNotEmpty) {
          await _saveApiToken(token);
          if (refreshToken != null && refreshToken.isNotEmpty) {
            await _saveRefreshToken(refreshToken);
          }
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
    await clearStoredSessionTokens();
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_kSession, false);
    await prefs.remove(_kRole);
    await prefs.remove(_kName);
    await prefs.remove(_kEmail);
    await prefs.remove(_kPhone);
    await prefs.remove(_kAddress);
    await prefs.remove(_kAvatarB64);
    try {
      await _secureStorage.delete(key: _kName);
      await _secureStorage.delete(key: _kEmail);
      await _secureStorage.delete(key: _kPhone);
      await _secureStorage.delete(key: _kAvatarB64);
    } catch (_) {}
  }
}
