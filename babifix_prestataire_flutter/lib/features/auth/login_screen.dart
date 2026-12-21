import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../babifix_api_config.dart';
import '../../babifix_design_system.dart';
import '../../shared/auth_utils.dart';
import '../../shared/error_utils.dart';
import '../../shared/services/babifix_user_store.dart';
import '../../shared/social_auth_service.dart';
import '../../shared/widgets/babifix_button.dart';
import '../../shared/widgets/babifix_page_route.dart';
import '../../shared/widgets/phone_otp_screen.dart';
import 'forgot_password_screen.dart';
import '../../shared/widgets/babifix_snackbar.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({
    super.key,
    required this.onBack,
    required this.onSuccess,
    this.onCreateAccount,
  });

  final VoidCallback onBack;
  final VoidCallback onSuccess;

  /// Aller DIRECTEMENT à l'inscription depuis le login (au lieu de revenir à
  /// l'écran d'accueil). Repli sur onBack si non fourni.
  final VoidCallback? onCreateAccount;

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen>
    with SingleTickerProviderStateMixin {
  final _formKey = GlobalKey<FormState>();
  final _user = TextEditingController();
  final _pass = TextEditingController();
  bool _loading = false;
  bool _loadingGoogle = false;
  bool _obscure = true;
  late final AnimationController _anim;
  late final Animation<double> _fadeIn;

  static const _navyDeep = Color(0xFF060E1C);
  static const _cyan = Color(0xFF4CC9F0);

  @override
  void initState() {
    super.initState();
    _anim = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 900),
    );
    _fadeIn = CurvedAnimation(parent: _anim, curve: Curves.easeOutCubic);
    _anim.forward();
  }

  @override
  void dispose() {
    _anim.dispose();
    _user.dispose();
    _pass.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_loading) return;
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final identifier = _user.text.trim();
    final pass = _pass.text;
    // L'identifiant peut être l'email OU le nom d'utilisateur (nom/prénom
    // choisi à l'inscription). Le backend cherche d'abord par email puis par
    // username : on route donc selon la présence d'un '@'.
    final isEmail = identifier.contains('@');
    setState(() => _loading = true);
    try {
      final res = await http.post(
        Uri.parse('${babifixApiBaseUrl()}/api/auth/login/'),
        headers: {'Content-Type': 'application/json'},
        body: jsonEncode({
          if (isEmail) 'email': identifier else 'username': identifier,
          'password': pass,
          'app_role': 'prestataire',
        }),
      );
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final role = (data['role'] ?? '').toString().toLowerCase();
        if (role.isNotEmpty && role != 'prestataire' && role != 'provider' && role != 'admin') {
          if (mounted) {
            _snack('Ce compte est un compte Client. Veuillez utiliser l\'application Babifix Client ou créer un profil prestataire.');
            setState(() => _loading = false);
          }
          return;
        }
        final tok = (data['token'] ?? data['access']) as String?;
        final refresh = data['refresh'] as String?;
        if (tok != null && tok.isNotEmpty) {
          await writeStoredApiToken(tok);
          if (refresh != null) await writeStoredRefreshToken(refresh);
          babifixRegisterFcm(tok);
          if (mounted) widget.onSuccess();
          return;
        }
      }
      if (mounted) {
        final parsed = apiErrorMessage(res.body);
        final msg = res.statusCode == 400 || res.statusCode == 401
            ? 'Identifiants incorrects. Vérifiez votre email et mot de passe.'
            : res.statusCode == 403
            ? (parsed != null && parsed.isNotEmpty
                ? parsed
                : 'Compte suspendu ou non autorisé. Contactez l\'administrateur.')
            : 'Erreur serveur (${res.statusCode}). Réessayez.';
        _snack(msg);
        setState(() => _loading = false);
      }
    } catch (_) {
      if (mounted) {
        _snack('Impossible de contacter le serveur.');
        setState(() => _loading = false);
      }
    }
  }

  Future<void> _submitGoogle() async {
    if (_loading || _loadingGoogle) return;
    setState(() => _loadingGoogle = true);
    try {
      final result = await SocialAuthService.signInWithGoogle();
      if (!mounted) return;
      if (!result.isSuccess) {
        _snack(result.error ?? 'Connexion Google impossible.');
        return;
      }
      final role = result.role.trim().toLowerCase();
      if (role.isNotEmpty && role != 'prestataire' && role != 'provider' && role != 'admin') {
        _snack('Ce compte Google est un compte Client. Utilisez l\'application BABIFIX Client.');
        return;
      }
      final tok = result.accessToken;
      if (tok != null && tok.isNotEmpty) {
        await writeStoredApiToken(tok);
        if (result.refreshToken != null && result.refreshToken!.isNotEmpty) {
          await writeStoredRefreshToken(result.refreshToken);
        }
        await babifixSaveProfile(
          name: result.name ?? '',
          email: result.email ?? '',
        );
        babifixRegisterFcm(tok);
        if (mounted) widget.onSuccess();
      } else {
        _snack('Session serveur non recue.');
      }
    } finally {
      if (mounted) setState(() => _loadingGoogle = false);
    }
  }

  Future<void> _submitPhoneOtp() async {
    if (_loading || _loadingGoogle) return;
    final res = await Navigator.of(context).push<PhoneOtpResult>(
      babifixRoute(
        (_) => const PhoneOtpScreen(
          appRole: 'prestataire',
          mode: 'auto',
          title: 'Connexion SMS / WhatsApp',
          subtitle: 'Entrez votre numero pour recevoir votre code d\'acces.',
        ),
      ),
    );
    if (!mounted || res == null) return;
    if (!res.existingAccount || res.accessToken == null || res.accessToken!.isEmpty) {
      _snack('Aucun compte artisan trouve pour ${res.phoneE164}. Finalisez votre inscription.');
      widget.onCreateAccount?.call();
      return;
    }
    final role = (res.role ?? '').trim().toLowerCase();
    if (role.isNotEmpty && role != 'prestataire' && role != 'provider' && role != 'admin') {
      _snack('Ce numero appartient a un compte Client. Utilisez l\'application BABIFIX Client.');
      return;
    }
    await writeStoredApiToken(res.accessToken!);
    if (res.refreshToken != null && res.refreshToken!.isNotEmpty) {
      await writeStoredRefreshToken(res.refreshToken);
    }
    await BabifixUserStore.saveProfile(
      phone: res.phoneE164,
      name: (res.username ?? '').trim().isNotEmpty ? res.username!.trim() : null,
    );
    babifixRegisterFcm(res.accessToken!);
    if (mounted) widget.onSuccess();
  }

  void _snack(String msg) {
    showBabifixToast(
        context,
        type: BabifixToastType.info,
        message: msg,
      );
  }

  @override
  Widget build(BuildContext context) {
    return Theme(
      data: ThemeData.dark().copyWith(
        colorScheme: const ColorScheme.dark(
          primary: Color(0xFF4CC9F0),
          secondary: Color(0xFF4CC9F0),
          surface: Color(0xFF0A1628),
        ),
        textSelectionTheme: const TextSelectionThemeData(
          cursorColor: Color(0xFF4CC9F0),
          selectionColor: Color(0x554CC9F0),
          selectionHandleColor: Color(0xFF4CC9F0),
        ),
        inputDecorationTheme: const InputDecorationTheme(
          border: InputBorder.none,
        ),
      ),
      child: Scaffold(
        backgroundColor: _navyDeep,
        body: Stack(
          fit: StackFit.expand,
          children: [
            // ── Fond sobre (plat) ──────────────────────────────────────────
            const Positioned.fill(
              child: ColoredBox(color: Color(0xFF060E1C)),
            ),

            // ── Contenu ────────────────────────────────────────────────────
            SafeArea(
              child: FadeTransition(
                opacity: _fadeIn,
                child: LayoutBuilder(
                  builder: (context, constraints) => SingleChildScrollView(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 20,
                      vertical: 16,
                    ),
                    child: ConstrainedBox(
                      constraints: BoxConstraints(
                        minHeight: constraints.maxHeight - 32,
                      ),
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                    // ── Logo + titre ─────────────────────────────────
                    Center(
                      child: Column(
                        children: [
                          Container(
                            width: 80,
                            height: 80,
                            decoration: const BoxDecoration(
                              shape: BoxShape.circle,
                            ),
                            child: ClipOval(
                              child: Image.asset(
                                'assets/images/logo_babifix.png',
                                fit: BoxFit.cover,
                                width: 80,
                                height: 80,
                              ),
                            ),
                          ),
                          const SizedBox(height: 16),
                          const Text(
                            'BABIFIX',
                            style: TextStyle(
                              fontSize: 28,
                              fontWeight: FontWeight.w900,
                              color: Colors.white,
                              letterSpacing: 4,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            'Espace Prestataire',
                            style: TextStyle(
                              fontSize: 13,
                              color: _cyan.withValues(alpha: 0.85),
                              fontWeight: FontWeight.w600,
                              letterSpacing: 1.5,
                            ),
                          ),
                        ],
                      ),
                    ),

                          const SizedBox(height: 36),

                          // Carte architecturale sobre
                          Container(
                            padding: const EdgeInsets.fromLTRB(22, 26, 22, 26),
                            decoration: BoxDecoration(
                              color: BabifixDesign.navySurface,
                              borderRadius: BorderRadius.circular(24),
                              border: Border.all(
                                color: Colors.white.withValues(alpha: 0.10),
                                width: 1,
                              ),
                            ),
                            child: Form(
                              key: _formKey,
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  const Text(
                                    'Connexion',
                                    style: TextStyle(
                                      fontSize: 23,
                                      fontWeight: FontWeight.w900,
                                      color: Colors.white,
                                      letterSpacing: -0.4,
                                    ),
                                  ),
                                  const SizedBox(height: 4),
                                  Text(
                                    'Accedez a votre espace professionnel',
                                    style: TextStyle(
                                      fontSize: 13.5,
                                      color: Colors.white.withValues(alpha: 0.60),
                                    ),
                                  ),
                                  const SizedBox(height: 22),

                                  _PremiumField(
                                    controller: _user,
                                    label: 'Email ou nom complet',
                                    icon: Icons.person_outline_rounded,
                                    inputType: TextInputType.emailAddress,
                                    textInputAction: TextInputAction.next,
                                    validator: (v) {
                                      if (v == null || v.trim().isEmpty) {
                                        return 'Email ou nom requis';
                                      }
                                      return null;
                                    },
                                  ),
                                  const SizedBox(height: 14),

                                  _PremiumField(
                                    controller: _pass,
                                    label: 'Mot de passe',
                                    icon: Icons.lock_outline_rounded,
                                    obscure: _obscure,
                                    onToggleObscure: () =>
                                        setState(() => _obscure = !_obscure),
                                    textInputAction: TextInputAction.done,
                                    onSubmitted: (_) => _submit(),
                                    validator: (v) {
                                      if (v == null || v.isEmpty) {
                                        return 'Mot de passe requis';
                                      }
                                      return null;
                                    },
                                  ),

                                  Align(
                                    alignment: Alignment.centerRight,
                                    child: TextButton(
                                      onPressed: () =>
                                          Navigator.of(context).push(
                                        babifixRoute(
                                          (_) => ForgotPasswordScreen(
                                            initialEmail: _user.text.contains('@')
                                                ? _user.text.trim()
                                                : null,
                                          ),
                                        ),
                                      ),
                                      style: TextButton.styleFrom(
                                        foregroundColor: _cyan,
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 4,
                                          vertical: 8,
                                        ),
                                      ),
                                      child: const Text(
                                        'Mot de passe oublie ?',
                                        style: TextStyle(fontSize: 13),
                                      ),
                                    ),
                                  ),

                                  const SizedBox(height: 8),

                                  BabifixButton(
                                    label: 'Se connecter',
                                    loadingLabel: 'Connexion...',
                                    isLoading: _loading,
                                    onPressed: _loadingGoogle ? null : _submit,
                                  ),
                                  const SizedBox(height: 16),
                                  Row(
                                    children: [
                                      Expanded(
                                        child: Divider(
                                          color: Colors.white.withValues(alpha: 0.14),
                                        ),
                                      ),
                                      Padding(
                                        padding: const EdgeInsets.symmetric(horizontal: 10),
                                        child: Text(
                                          'ou',
                                          style: TextStyle(
                                            color: Colors.white.withValues(alpha: 0.45),
                                            fontSize: 12,
                                          ),
                                        ),
                                      ),
                                      Expanded(
                                        child: Divider(
                                          color: Colors.white.withValues(alpha: 0.14),
                                        ),
                                      ),
                                    ],
                                  ),
                                  const SizedBox(height: 14),
                                  SizedBox(
                                    width: double.infinity,
                                    height: 48,
                                    child: OutlinedButton.icon(
                                      onPressed: (_loading || _loadingGoogle)
                                          ? null
                                          : _submitPhoneOtp,
                                      style: OutlinedButton.styleFrom(
                                        foregroundColor: Colors.white,
                                        backgroundColor: const Color(0xFFE87722)
                                            .withValues(alpha: 0.14),
                                        side: const BorderSide(
                                          color: Color(0xFFE87722),
                                        ),
                                        shape: RoundedRectangleBorder(
                                          borderRadius: BorderRadius.circular(14),
                                        ),
                                      ),
                                      icon: const Icon(
                                        Icons.sms_rounded,
                                        size: 20,
                                        color: Color(0xFFE87722),
                                      ),
                                      label: const Text(
                                        'Connexion par SMS / WhatsApp (OTP)',
                                        style: TextStyle(
                                          fontWeight: FontWeight.w700,
                                          fontSize: 13.5,
                                        ),
                                      ),
                                    ),
                                  ),
                                  const SizedBox(height: 10),
                                  SizedBox(
                                    width: double.infinity,
                                    height: 48,
                                    child: OutlinedButton.icon(
                                      onPressed: (_loading || _loadingGoogle)
                                          ? null
                                          : _submitGoogle,
                                      style: OutlinedButton.styleFrom(
                                        foregroundColor: Colors.white,
                                        backgroundColor:
                                            Colors.white.withValues(alpha: 0.06),
                                        side: BorderSide(
                                          color: Colors.white.withValues(alpha: 0.18),
                                        ),
                                        shape: RoundedRectangleBorder(
                                          borderRadius: BorderRadius.circular(14),
                                        ),
                                      ),
                                      icon: _loadingGoogle
                                          ? const SizedBox(
                                              width: 18,
                                              height: 18,
                                              child: CircularProgressIndicator(
                                                strokeWidth: 2,
                                                color: Color(0xFF4CC9F0),
                                              ),
                                            )
                                          : const Icon(
                                              Icons.g_mobiledata_rounded,
                                              size: 26,
                                              color: Color(0xFF4CC9F0),
                                            ),
                                      label: Text(
                                        _loadingGoogle
                                            ? 'Connexion Google...'
                                            : 'Continuer avec Google',
                                        style: const TextStyle(
                                          fontWeight: FontWeight.w700,
                                          fontSize: 14,
                                        ),
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),

                            const SizedBox(height: 28),

                          // ── Lien inscription ─────────────────────────────
                          Center(
                            child: RichText(
                              text: TextSpan(
                                style: TextStyle(
                                  color: Colors.white.withValues(alpha: 0.5),
                                  fontSize: 14,
                                ),
                                children: [
                                  const TextSpan(text: 'Pas encore inscrit ? '),
                                  WidgetSpan(
                                    child: GestureDetector(
                                      onTap:
                                          widget.onCreateAccount ?? widget.onBack,
                                      child: const Text(
                                        'Créer un compte',
                                        style: TextStyle(
                                          color: _cyan,
                                          fontWeight: FontWeight.w700,
                                          fontSize: 14,
                                          decoration: TextDecoration.underline,
                                          decorationColor: _cyan,
                                        ),
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ],
                      ),
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
        );
  }
}

// ─── Widgets réutilisables premium ────────────────────────────────────────────

class _PremiumField extends StatelessWidget {
  const _PremiumField({
    required this.controller,
    required this.label,
    required this.icon,
    this.obscure = false,
    this.onToggleObscure,
    this.inputType,
    this.textInputAction,
    this.onSubmitted,
    this.validator,
  });

  final TextEditingController controller;
  final String label;
  final IconData icon;
  final bool obscure;
  final VoidCallback? onToggleObscure;
  final TextInputType? inputType;
  final TextInputAction? textInputAction;
  final ValueChanged<String>? onSubmitted;
  final String? Function(String?)? validator;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.07),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.white.withValues(alpha: 0.10)),
      ),
      child: TextFormField(
        controller: controller,
        obscureText: obscure,
        keyboardType: inputType,
        textInputAction: textInputAction,
        onFieldSubmitted: onSubmitted,
        autovalidateMode: AutovalidateMode.onUserInteraction,
        validator: validator,
        style: const TextStyle(color: Colors.white, fontSize: 15),
        decoration: InputDecoration(
          labelText: label,
          labelStyle: TextStyle(
            color: Colors.white.withValues(alpha: 0.5),
            fontSize: 14,
          ),
          floatingLabelStyle: const TextStyle(
            color: Color(0xFF4CC9F0),
            fontSize: 12,
          ),
          errorStyle: const TextStyle(
            color: Color(0xFFFF8A80),
            fontSize: 11,
          ),
          prefixIcon: Icon(
            icon,
            color: Colors.white.withValues(alpha: 0.4),
            size: 20,
          ),
          suffixIcon: onToggleObscure != null
              ? IconButton(
                  onPressed: onToggleObscure,
                  icon: Icon(
                    obscure
                        ? Icons.visibility_outlined
                        : Icons.visibility_off_outlined,
                    color: Colors.white.withValues(alpha: 0.4),
                    size: 20,
                  ),
                )
              : null,
          filled: false,
          border: InputBorder.none,
          enabledBorder: InputBorder.none,
          focusedBorder: InputBorder.none,
          contentPadding: const EdgeInsets.symmetric(
            horizontal: 16,
            vertical: 16,
          ),
        ),
      ),
    );
  }
}
