import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_svg/flutter_svg.dart';
import 'package:intl_phone_field/intl_phone_field.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../user_store.dart';
import 'biometric_login_screen.dart';
import 'forgot_password_screen.dart';
import 'post_signup_onboarding.dart';
import '../../shared/widgets/phone_otp_screen.dart';
import '../../shared/widgets/babifix_button.dart';
import '../../shared/widgets/babifix_page_route.dart';
import '../../shared/widgets/babifix_ring_loader.dart';
import '../../shared/data/civ_locations.dart';
import '../../shared/phone_utils.dart';
import '../../shared/widgets/babifix_snackbar.dart';
import '../../shared/widgets/civ_commune_quartier_picker.dart';

class AuthScreen extends StatefulWidget {
  const AuthScreen({super.key, required this.onAuthSuccess});

  final VoidCallback onAuthSuccess;

  @override
  State<AuthScreen> createState() => _AuthScreenState();
}

class _AuthScreenState extends State<AuthScreen> with TickerProviderStateMixin {
  late TabController _tab;
  late final AnimationController _anim;
  late final Animation<double> _fadeIn;

  final _loginFormKey = GlobalKey<FormState>();
  final _registerFormKey = GlobalKey<FormState>();

  final emailCtrl = TextEditingController();
  final passCtrl = TextEditingController();
  final pass2Ctrl = TextEditingController();
  final nameCtrl = TextEditingController();
  final phoneCtrl = TextEditingController();
  final communeCtrl = TextEditingController();
  String _regPhoneE164 = '';
  String _regCountry = 'CI';
  String _preVerifiedPhone = '';
  String _preVerifiedProof = '';
  double? _regLat;
  double? _regLon;
  bool hidden = true;
  bool hidden2 = true;
  bool _loading = false;
  // Consentement obligatoire à l'inscription (CGU + politique de confidentialité).
  bool _acceptedTerms = false;
  // Pages légales du site vitrine (domaine canonique babifix.ci).
  static const String _cguUrl = 'https://babifix.ci/cgu/';
  static const String _privacyUrl = 'https://babifix.ci/confidentialite/';
  final TapGestureRecognizer _cguTap = TapGestureRecognizer();
  final TapGestureRecognizer _privacyTap = TapGestureRecognizer();

  bool _showBiometricLogin = false;
  bool _isLoading = true;

  static const _blue = Color(0xFF0284C7);

  @override
  void initState() {
    super.initState();
    _anim = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 800),
    );
    _fadeIn = CurvedAnimation(parent: _anim, curve: Curves.easeOutCubic);
    _anim.forward();
    _tab = TabController(length: 2, vsync: this);
    _tab.addListener(() {
      if (mounted) setState(() {});
    });
    _cguTap.onTap = () => _openLegal(_cguUrl);
    _privacyTap.onTap = () => _openLegal(_privacyUrl);
    _checkBiometricLogin();
  }

  Future<void> _openLegal(String url) async {
    try {
      final ok = await launchUrl(Uri.parse(url),
          mode: LaunchMode.externalApplication);
      if (!ok && mounted) _snack('Impossible d\'ouvrir la page.');
    } catch (_) {
      if (mounted) _snack('Impossible d\'ouvrir la page.');
    }
  }

  Future<void> _checkBiometricLogin() async {
    final prefs = await SharedPreferences.getInstance();
    final biometricEnabled = prefs.getBool('biometric_enabled') ?? false;
    final isLoggedIn = await BabifixUserStore.isLoggedIn();
    if (biometricEnabled && isLoggedIn) {
      final isAvailable = await BiometricHelper.isBiometricAvailable();
      if (isAvailable && mounted) {
        setState(() {
          _showBiometricLogin = true;
          _isLoading = false;
        });
        return;
      }
    }
    if (mounted)
      setState(() {
        _showBiometricLogin = false;
        _isLoading = false;
      });
  }

  @override
  void dispose() {
    _tab.dispose();
    _anim.dispose();
    emailCtrl.dispose();
    passCtrl.dispose();
    pass2Ctrl.dispose();
    nameCtrl.dispose();
    phoneCtrl.dispose();
    communeCtrl.dispose();
    _cguTap.dispose();
    _privacyTap.dispose();
    super.dispose();
  }

  Future<void> _doLogin() async {
    if (_loading) return;
    if (!(_loginFormKey.currentState?.validate() ?? false)) return;
    setState(() => _loading = true);
    final err = await BabifixUserStore.login(
      emailCtrl.text.trim(),
      passCtrl.text,
    );
    if (!mounted) return;
    setState(() => _loading = false);
    if (err != null) {
      _snack(err);
      return;
    }
    widget.onAuthSuccess();
  }

  Future<void> _loginWithPhoneOtp() async {
    if (_loading) return;
    final res = await Navigator.of(context).push<PhoneOtpResult>(
      babifixRoute(
        (_) => const PhoneOtpScreen(
          appRole: 'client',
          mode: 'auto',
          title: 'Connexion SMS / WhatsApp',
          subtitle: 'Recevez un code a 6 chiffres pour acceder a votre compte.',
        ),
      ),
    );
    if (!mounted || res == null) return;
    if (res.existingAccount &&
        res.accessToken != null &&
        res.accessToken!.isNotEmpty) {
      setState(() => _loading = true);
      final err = await BabifixUserStore.completePhoneOtpSession(
        accessToken: res.accessToken!,
        refreshToken: res.refreshToken,
        role: res.role ?? 'client',
        phoneE164: res.phoneE164,
        name: res.username,
      );
      if (!mounted) return;
      setState(() => _loading = false);
      if (err != null) {
        _snack(err);
        return;
      }
      widget.onAuthSuccess();
      return;
    }
    setState(() {
      _preVerifiedPhone = res.phoneE164;
      _preVerifiedProof = res.phoneVerificationProof ?? '';
      _regPhoneE164 = res.phoneE164;
      phoneCtrl.text = res.phoneE164;
    });
    _tab.animateTo(1);
    _snack('Numero verifie ! Renseignez votre nom et commune pour activer le compte.');
  }

  Future<void> _doRegister() async {
    if (_loading) return;
    if (!(_registerFormKey.currentState?.validate() ?? false)) return;
    // Consentement obligatoire : pas d'inscription sans acceptation.
    if (!_acceptedTerms) {
      _snack('Veuillez accepter les Conditions d\'utilisation et la Politique de confidentialité pour continuer.');
      return;
    }
    final phoneInput = _regPhoneE164.isNotEmpty
        ? _regPhoneE164
        : phoneCtrl.text.trim();
    if (phoneInput.isEmpty) {
      _snack('Numero de telephone requis.');
      return;
    }

    var verifiedPhone = _preVerifiedPhone;
    var proof = _preVerifiedProof;
    if (proof.isEmpty || verifiedPhone.isEmpty) {
      final otpRes = await Navigator.of(context).push<PhoneOtpResult>(
        babifixRoute(
          (_) => PhoneOtpScreen(
            appRole: 'client',
            mode: 'auto',
            initialPhone: phoneInput,
            title: 'Confirmer votre numero',
            subtitle: 'Activation immediate par WhatsApp ou SMS (aucun document requis).',
          ),
        ),
      );
      if (!mounted || otpRes == null) return;
      if (otpRes.existingAccount &&
          otpRes.accessToken != null &&
          otpRes.accessToken!.isNotEmpty) {
        setState(() => _loading = true);
        final err = await BabifixUserStore.completePhoneOtpSession(
          accessToken: otpRes.accessToken!,
          refreshToken: otpRes.refreshToken,
          role: otpRes.role ?? 'client',
          phoneE164: otpRes.phoneE164,
          name: otpRes.username,
        );
        if (!mounted) return;
        setState(() => _loading = false);
        if (err != null) {
          _snack(err);
          return;
        }
        widget.onAuthSuccess();
        return;
      }
      verifiedPhone = otpRes.phoneE164;
      proof = otpRes.phoneVerificationProof ?? '';
      _preVerifiedPhone = verifiedPhone;
      _preVerifiedProof = proof;
    }

    setState(() => _loading = true);
    final err = await BabifixUserStore.registerByPhone(
      name: nameCtrl.text.trim(),
      phoneE164: verifiedPhone,
      phoneVerificationProof: proof,
      commune: communeCtrl.text.trim(),
      latitude: _regLat,
      longitude: _regLon,
      email: emailCtrl.text.trim(),
      password: passCtrl.text,
      countryCode: _regCountry,
    );
    if (!mounted) return;
    setState(() => _loading = false);
    if (err != null) {
      _snack(err);
      return;
    }
    showPostSignupOnboardingIfNeeded(
      context,
      onDone: widget.onAuthSuccess,
    );
  }

  Future<void> _googleAuth() async {
    if (_loading) return;
    setState(() => _loading = true);
    try {
      final err = await BabifixUserStore.tryGoogleAuth();
      if (!mounted) return;
      if (err != null) {
        _snack(err);
        return;
      }
      widget.onAuthSuccess();
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _appleAuth() async {
    if (_loading) return;
    setState(() => _loading = true);
    try {
      final err = await BabifixUserStore.tryAppleAuth();
      if (!mounted) return;
      if (err != null) {
        _snack(err);
        return;
      }
      widget.onAuthSuccess();
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  void _showForgotPasswordDialog() {
    final prefill = emailCtrl.text.trim();
    Navigator.of(context).push(
      babifixRoute(
        (_) => ForgotPasswordScreen(
          initialEmail: prefill.contains('@') ? prefill : null,
        ),
      ),
    );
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
    if (_isLoading) {
      return const Scaffold(
        backgroundColor: Color(0xFF060E1C),
        body: Center(
          child: BabifixRingLoader.cyan(size: 28),
        ),
      );
    }
    if (_showBiometricLogin) {
      return BiometricLoginScreen(
        onSuccess: widget.onAuthSuccess,
        onUsePassword: () => setState(() => _showBiometricLogin = false),
      );
    }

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
      ),
      child: Scaffold(
        backgroundColor: const Color(0xFF060E1C),
        body: Stack(
          children: [
            // ── Fond sobre (plat) ──────────────────────────────────────────
            const Positioned.fill(
              child: ColoredBox(color: Color(0xFF060E1C)),
            ),

            // ── Contenu ────────────────────────────────────────────────────
            SafeArea(
              child: FadeTransition(
                opacity: _fadeIn,
                child: ListView(
                  padding: const EdgeInsets.fromLTRB(20, 20, 20, 40),
                  children: [
                    // ── Logo hero ─────────────────────────────────────────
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
                          const SizedBox(height: 14),
                          const Text(
                            'BABIFIX',
                            style: TextStyle(
                              fontSize: 28,
                              fontWeight: FontWeight.w900,
                              color: Colors.white,
                              letterSpacing: 5,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            'Services à domicile · Côte d\'Ivoire',
                            style: TextStyle(
                              fontSize: 12,
                              color: Colors.white.withValues(alpha: 0.45),
                              letterSpacing: 0.5,
                            ),
                          ),
                        ],
                      ),
                    ),

                    const SizedBox(height: 32),

                    // ── Card principale architecturée ─────────────────────
                    Container(
                      decoration: BoxDecoration(
                        color: const Color(0xFF0E1A2D),
                        borderRadius: BorderRadius.circular(24),
                        border: Border.all(
                          color: const Color(0xFF1E3250),
                          width: 1.2,
                        ),
                        boxShadow: [
                          BoxShadow(
                            color: Colors.black.withValues(alpha: 0.35),
                            blurRadius: 24,
                            offset: const Offset(0, 10),
                          ),
                        ],
                      ),
                      child: Column(
                        children: [
                              // Onglets personnalisés
                              Padding(
                                padding: const EdgeInsets.fromLTRB(
                                  16,
                                  16,
                                  16,
                                  0,
                                ),
                                child: Container(
                                  height: 48,
                                  padding: const EdgeInsets.all(4),
                                  decoration: BoxDecoration(
                                    color: const Color(0xFF081220),
                                    borderRadius: BorderRadius.circular(14),
                                    border: Border.all(
                                      color: const Color(0xFF1B2E47),
                                    ),
                                  ),
                                  child: TabBar(
                                    controller: _tab,
                                    dividerColor: Colors.transparent,
                                    indicatorSize: TabBarIndicatorSize.tab,
                                    indicator: BoxDecoration(
                                      color: const Color(0xFF0284C7),
                                      borderRadius: BorderRadius.circular(10),
                                    ),
                                    labelColor: Colors.white,
                                    unselectedLabelColor: const Color(0xFF94A3B8),
                                    labelStyle: const TextStyle(
                                      fontWeight: FontWeight.w700,
                                      fontSize: 14,
                                    ),
                                    tabs: const [
                                      Tab(text: 'Connexion'),
                                      Tab(text: 'Inscription'),
                                    ],
                                  ),
                                ),
                              ),
                              Padding(
                                padding: const EdgeInsets.fromLTRB(
                                  20,
                                  20,
                                  20,
                                  24,
                                ),
                                child: AnimatedBuilder(
                                  animation: _tab,
                                  builder: (_, __) => _tab.index == 0
                                      ? _buildLoginForm()
                                      : _buildRegisterForm(),
                                ),
                              ),
                            ],
                          ),
                        ),

                    const SizedBox(height: 24),

                    // ── Séparateur ─────────────────────────────────────────
                    Row(
                      children: [
                        Expanded(
                          child: Divider(
                            color: Colors.white.withValues(alpha: 0.12),
                          ),
                        ),
                        Padding(
                          padding: const EdgeInsets.symmetric(horizontal: 12),
                          child: Text(
                            'ou continuer avec',
                            style: TextStyle(
                              color: Colors.white.withValues(alpha: 0.35),
                              fontSize: 12,
                            ),
                          ),
                        ),
                        Expanded(
                          child: Divider(
                            color: Colors.white.withValues(alpha: 0.12),
                          ),
                        ),
                      ],
                    ),

                    const SizedBox(height: 14),

                    // ── Boutons sociaux ────────────────────────────────────
                    Row(
                      children: [
                        Expanded(
                          child: _SocialButton(
                            label: 'Google',
                            iconAsset:
                                'assets/illustrations/icons/brand_google.svg',
                            onPressed: _googleAuth,
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: _SocialButton(
                            label: 'Apple',
                            iconAsset:
                                'assets/illustrations/icons/brand_apple.svg',
                            onPressed: _appleAuth,
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildLoginForm() {
    return Form(
      key: _loginFormKey,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _PremiumField(
            controller: emailCtrl,
            // Le backend accepte l'email, le nom d'utilisateur ou le nom complet
            // (adminpanel/views.py -> api_auth_login). On n'impose donc plus un
            // format email ici : sinon les comptes sans email (ex. client_demo)
            // etaient bloques par la validation avant meme d'appeler l'API.
            label: 'Email ou identifiant',
            icon: Icons.person_outline_rounded,
            inputType: TextInputType.text,
            validator: (v) {
              if (v == null || v.trim().isEmpty) return 'Email ou identifiant requis';
              return null;
            },
          ),
          const SizedBox(height: 14),
          _PremiumField(
            controller: passCtrl,
            label: 'Mot de passe',
            icon: Icons.lock_outline_rounded,
            obscure: hidden,
            onToggleObscure: () => setState(() => hidden = !hidden),
            onSubmitted: (_) => _doLogin(),
            validator: (v) {
              if (v == null || v.isEmpty) return 'Mot de passe requis';
              return null;
            },
          ),
          Align(
            alignment: Alignment.centerRight,
            child: TextButton(
              onPressed: _showForgotPasswordDialog,
              style: TextButton.styleFrom(
                foregroundColor: _blue,
                padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 8),
              ),
              child: const Text(
                'Mot de passe oublié ?',
                style: TextStyle(fontSize: 13),
              ),
            ),
          ),
          const SizedBox(height: 6),
          _GradientButton(
            label: 'Se connecter',
            loading: _loading,
            onPressed: _doLogin,
          ),
          const SizedBox(height: 12),
          OutlinedButton.icon(
            onPressed: _loading ? null : _loginWithPhoneOtp,
            style: OutlinedButton.styleFrom(
              foregroundColor: Colors.white,
              backgroundColor: const Color(0xFFE87722).withValues(alpha: 0.14),
              side: const BorderSide(color: Color(0xFFE87722)),
              minimumSize: const Size.fromHeight(48),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(14),
              ),
            ),
            icon: const Icon(
              Icons.sms_rounded,
              color: Color(0xFFE87722),
              size: 19,
            ),
            label: const Text(
              'Connexion rapide par SMS / WhatsApp',
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13.5),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildRegisterForm() {
    return Form(
      key: _registerFormKey,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _PremiumField(
            controller: nameCtrl,
            label: 'Nom complet',
            icon: Icons.person_outline_rounded,
            capWords: true,
            validator: (v) {
              if (v == null || v.trim().isEmpty) return 'Nom requis';
              if (v.trim().length < 3) return 'Au moins 3 caractères';
              return null;
            },
          ),
          const SizedBox(height: 14),
          // Téléphone avec drapeau
          Container(
            decoration: BoxDecoration(
              color: const Color(0xFF081220),
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: const Color(0xFF1E3250)),
            ),
            padding: const EdgeInsets.symmetric(horizontal: 8),
            child: IntlPhoneField(
              key: ValueKey('reg_phone_$_preVerifiedPhone'),
              initialCountryCode: 'CI',
              initialValue: _preVerifiedPhone.isNotEmpty
                  ? babifixPhoneNational(_preVerifiedPhone)
                  : null,
              style: const TextStyle(color: Colors.white, fontSize: 15),
              dropdownTextStyle: const TextStyle(color: Colors.white),
              dropdownIconPosition: IconPosition.trailing,
              dropdownIcon: Icon(
                Icons.arrow_drop_down,
                color: Colors.white.withValues(alpha: 0.4),
              ),
              decoration: InputDecoration(
                labelText: 'Téléphone',
                labelStyle: TextStyle(
                  color: Colors.white.withValues(alpha: 0.5),
                  fontSize: 14,
                ),
                floatingLabelStyle: const TextStyle(color: _blue, fontSize: 12),
                border: InputBorder.none,
                contentPadding: const EdgeInsets.symmetric(vertical: 14),
              ),
              onChanged: (phone) {
                final next = phone.completeNumber;
                if (next != _preVerifiedPhone) {
                  _preVerifiedPhone = '';
                  _preVerifiedProof = '';
                }
                _regPhoneE164 = next;
                _regCountry = phone.countryISOCode;
              },
            ),
          ),
          const SizedBox(height: 14),
          CivCommuneQuartierField(
            commune: parseCivLocation(communeCtrl.text).commune,
            quartier: parseCivLocation(communeCtrl.text).quartier,
            label: 'Commune et quartier',
            hint: 'Choisir votre commune et quartier',
            darkSurface: true,
            onSelected: (sel) => setState(() {
              communeCtrl.text = sel.formatted;
              _regLat = sel.lat;
              _regLon = sel.lon;
            }),
          ),
          const SizedBox(height: 14),
          _PremiumField(
            controller: emailCtrl,
            label: 'Adresse email (optionnelle)',
            icon: Icons.email_outlined,
            inputType: TextInputType.emailAddress,
            validator: (v) {
              if (v == null || v.trim().isEmpty) return null;
              if (!RegExp(r'^[^@]+@[^@]+\.[^@]+').hasMatch(v.trim())) return 'Email invalide';
              return null;
            },
          ),
          const SizedBox(height: 14),
          _PremiumField(
            controller: passCtrl,
            label: 'Mot de passe (optionnel avec OTP)',
            icon: Icons.lock_outline_rounded,
            obscure: hidden,
            onToggleObscure: () => setState(() => hidden = !hidden),
            validator: (v) {
              if (v == null || v.isEmpty) return null;
              if (v.length < 8) return 'Au moins 8 caractères';
              return null;
            },
          ),
          const SizedBox(height: 14),
          _PremiumField(
            controller: pass2Ctrl,
            label: 'Confirmer le mot de passe (si saisi)',
            icon: Icons.lock_outline_rounded,
            obscure: hidden2,
            onToggleObscure: () => setState(() => hidden2 = !hidden2),
            onSubmitted: (_) => _doRegister(),
            validator: (v) {
              if (passCtrl.text.isEmpty) return null;
              if (v == null || v.isEmpty) return 'Confirmation requise';
              if (v != passCtrl.text) return 'Les mots de passe ne correspondent pas';
              return null;
            },
          ),
          const SizedBox(height: 16),
          // Consentement obligatoire (case à cocher) avant la création du compte.
          InkWell(
            onTap: () => setState(() => _acceptedTerms = !_acceptedTerms),
            borderRadius: BorderRadius.circular(10),
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SizedBox(
                    width: 24,
                    height: 24,
                    child: Checkbox(
                      value: _acceptedTerms,
                      onChanged: (v) =>
                          setState(() => _acceptedTerms = v ?? false),
                      activeColor: _blue,
                      checkColor: Colors.white,
                      side: BorderSide(
                          color: Colors.white.withValues(alpha: 0.4), width: 1.5),
                      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Padding(
                      padding: const EdgeInsets.only(top: 2),
                      child: Text.rich(
                        TextSpan(
                          style: TextStyle(
                            fontSize: 12,
                            color: Colors.white.withValues(alpha: 0.7),
                            height: 1.45,
                          ),
                          children: [
                            const TextSpan(text: 'J\'accepte les '),
                            TextSpan(
                              text: 'Conditions d\'utilisation',
                              recognizer: _cguTap,
                              style: const TextStyle(
                                color: _blue,
                                fontWeight: FontWeight.w700,
                                decoration: TextDecoration.underline,
                              ),
                            ),
                            const TextSpan(text: ' et la '),
                            TextSpan(
                              text: 'Politique de confidentialité',
                              recognizer: _privacyTap,
                              style: const TextStyle(
                                color: _blue,
                                fontWeight: FontWeight.w700,
                                decoration: TextDecoration.underline,
                              ),
                            ),
                            const TextSpan(text: ' de BABIFIX.'),
                          ],
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),
          _GradientButton(
            label: 'Créer mon compte',
            loading: _loading,
            onPressed: _doRegister,
          ),
        ],
      ),
    );
  }
}

// ─── Widgets communs ──────────────────────────────────────────────────────────

class _PremiumField extends StatelessWidget {
  const _PremiumField({
    required this.controller,
    required this.label,
    required this.icon,
    this.obscure = false,
    this.onToggleObscure,
    this.inputType,
    this.onSubmitted,
    this.capWords = false,
    this.validator,
  });

  final TextEditingController controller;
  final String label;
  final IconData icon;
  final bool obscure;
  final VoidCallback? onToggleObscure;
  final TextInputType? inputType;
  final ValueChanged<String>? onSubmitted;
  final bool capWords;
  final String? Function(String?)? validator;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        color: const Color(0xFF081220),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFF1E3250)),
      ),
      child: TextFormField(
        controller: controller,
        obscureText: obscure,
        keyboardType: inputType,
        onFieldSubmitted: onSubmitted,
        textCapitalization: capWords
            ? TextCapitalization.words
            : TextCapitalization.none,
        autovalidateMode: AutovalidateMode.onUserInteraction,
        validator: validator,
        style: const TextStyle(color: Colors.white, fontSize: 15),
        decoration: InputDecoration(
          labelText: label,
          labelStyle: TextStyle(
            color: Colors.white.withValues(alpha: 0.45),
            fontSize: 14,
          ),
          floatingLabelStyle: const TextStyle(
            color: Color(0xFF38BDF8),
            fontSize: 12,
          ),
          errorStyle: const TextStyle(
            color: Color(0xFFFF8A80),
            fontSize: 11,
          ),
          prefixIcon: Icon(
            icon,
            color: Colors.white.withValues(alpha: 0.35),
            size: 20,
          ),
          suffixIcon: onToggleObscure != null
              ? IconButton(
                  onPressed: onToggleObscure,
                  icon: Icon(
                    obscure
                        ? Icons.visibility_outlined
                        : Icons.visibility_off_outlined,
                    color: Colors.white.withValues(alpha: 0.35),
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

class _GradientButton extends StatelessWidget {
  const _GradientButton({
    required this.label,
    required this.loading,
    required this.onPressed,
  });

  final String label;
  final bool loading;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return BabifixButton(
      label: label,
      isLoading: loading,
      width: double.infinity,
      height: 52,
      onPressed: loading ? null : onPressed,
    );
  }
}

class _SocialButton extends StatelessWidget {
  const _SocialButton({
    required this.label,
    required this.iconAsset,
    required this.onPressed,
  });

  final String label;
  final String iconAsset;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: 48,
      child: OutlinedButton(
        onPressed: onPressed,
        style: OutlinedButton.styleFrom(
          backgroundColor: const Color(0xFF0E1A2D),
          foregroundColor: Colors.white,
          side: const BorderSide(color: Color(0xFF1E3250)),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(12),
          ),
          padding: const EdgeInsets.symmetric(horizontal: 16),
        ),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            SvgPicture.asset(iconAsset, width: 20, height: 20),
            const SizedBox(width: 8),
            Text(
              label,
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.w600,
                fontSize: 14,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
