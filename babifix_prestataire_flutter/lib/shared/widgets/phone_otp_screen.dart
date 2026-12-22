import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../babifix_api_config.dart';
import '../widgets/babifix_snackbar.dart';

/// Resultat retourne par [PhoneOtpScreen] apres verification OTP SMS/WhatsApp.
class PhoneOtpResult {
  const PhoneOtpResult({
    required this.phoneE164,
    required this.channel,
    required this.existingAccount,
    this.phoneVerificationProof,
    this.accessToken,
    this.refreshToken,
    this.role,
    this.username,
    this.phoneVerified = true,
  });

  final String phoneE164;
  final String channel;
  final bool existingAccount;
  final String? phoneVerificationProof;
  final String? accessToken;
  final String? refreshToken;
  final String? role;
  final String? username;
  final bool phoneVerified;
}

/// Verification OTP telephone via SMS ou WhatsApp (/api/auth/send-phone-otp/
/// & /api/auth/verify-phone-otp/). Aucun Email OTP requis pour les artisans.
class PhoneOtpScreen extends StatefulWidget {
  const PhoneOtpScreen({
    super.key,
    this.appRole = 'prestataire',
    this.mode = 'auto',
    this.initialPhone = '',
    this.initialChannel = 'whatsapp',
    this.title = 'Verification par telephone',
    this.subtitle = 'Recevez votre code a 6 chiffres par WhatsApp ou SMS.',
    this.allowEditPhone = true,
  });

  final String appRole;
  final String mode;
  final String initialPhone;
  final String initialChannel;
  final String title;
  final String subtitle;
  final bool allowEditPhone;

  @override
  State<PhoneOtpScreen> createState() => _PhoneOtpScreenState();
}

class _PhoneOtpScreenState extends State<PhoneOtpScreen> {
  static const _kNavy = Color(0xFF0A1628);
  static const _kCard = Color(0xFF132238);
  static const _kOrange = Color(0xFFE87722);
  static const _kCyan = Color(0xFF4CC9F0);
  static const _kGreen = Color(0xFF22C55E);

  late final TextEditingController _phoneCtrl;
  final TextEditingController _codeCtrl = TextEditingController();

  late String _channel;
  String? _normalizedPhone;
  bool _codeSent = false;
  bool _sending = false;
  bool _verifying = false;
  int _resendSeconds = 0;
  Timer? _timer;
  String? _error;
  String? _infoBanner;

  @override
  void initState() {
    super.initState();
    _channel = widget.initialChannel == 'sms' ? 'sms' : 'whatsapp';
    _phoneCtrl = TextEditingController(text: widget.initialPhone.trim());
    if (widget.initialPhone.trim().length >= 8) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _sendOtp();
      });
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    _phoneCtrl.dispose();
    _codeCtrl.dispose();
    super.dispose();
  }

  String _formatPhoneInput(String raw) {
    final clean = raw.replaceAll(RegExp(r'[\s\-\.\(\)]'), '');
    if (clean.isEmpty) return '';
    if (clean.startsWith('+')) return clean;
    if (clean.startsWith('00') && clean.length > 4) {
      return '+${clean.substring(2)}';
    }
    if (clean.startsWith('225') && clean.length >= 11) {
      return '+$clean';
    }
    return '+225$clean';
  }

  void _startCooldown() {
    _timer?.cancel();
    setState(() => _resendSeconds = 60);
    _timer = Timer.periodic(const Duration(seconds: 1), (t) {
      if (!mounted) {
        t.cancel();
        return;
      }
      if (_resendSeconds <= 1) {
        t.cancel();
        setState(() => _resendSeconds = 0);
      } else {
        setState(() => _resendSeconds--);
      }
    });
  }

  Future<void> _sendOtp() async {
    final phoneE164 = _formatPhoneInput(_phoneCtrl.text);
    if (phoneE164.length < 10) {
      setState(() => _error = 'Numero invalide. Exemple : 0700000000 ou +2250700000000.');
      return;
    }
    setState(() {
      _sending = true;
      _error = null;
      _infoBanner = null;
    });
    try {
      final res = await http
          .post(
            Uri.parse('${babifixApiBaseUrl()}/api/auth/send-phone-otp/'),
            headers: const {'Content-Type': 'application/json'},
            body: jsonEncode({
              'phone_e164': phoneE164,
              'channel': _channel,
            }),
          )
          .timeout(const Duration(seconds: 30));
      if (!mounted) return;
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      if (res.statusCode == 200 && data['ok'] == true) {
        final isConsoleTest =
            data['is_console_test'] == true || data['channel'] == 'console';
        final canalLabel = _channel == 'whatsapp' ? 'WhatsApp' : 'SMS';
        setState(() {
          _normalizedPhone = (data['phone_e164'] ?? phoneE164).toString();
          _codeSent = true;
          _sending = false;
          _infoBanner = isConsoleTest
              ? 'Mode test serveur actif : consultez le code OTP a 6 chiffres dans les logs Render pour ${_normalizedPhone!}.'
              : 'Code a 6 chiffres envoye par $canalLabel au ${_normalizedPhone!}.';
        });
        _startCooldown();
      } else {
        setState(() {
          _sending = false;
          _error = (data['detail'] ?? data['error'] ?? 'Envoi impossible.')
              .toString();
        });
      }
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _sending = false;
        _error = 'Reseau indisponible. Verifiez votre connexion.';
      });
    }
  }

  Future<void> _verifyOtp() async {
    final otp = _codeCtrl.text.trim();
    if (otp.length != 6) {
      setState(() => _error = 'Entrez les 6 chiffres du code recu.');
      return;
    }
    final phoneE164 = _normalizedPhone ?? _formatPhoneInput(_phoneCtrl.text);
    setState(() {
      _verifying = true;
      _error = null;
    });
    try {
      final res = await http
          .post(
            Uri.parse('${babifixApiBaseUrl()}/api/auth/verify-phone-otp/'),
            headers: const {'Content-Type': 'application/json'},
            body: jsonEncode({
              'phone_e164': phoneE164,
              'otp': otp,
              'app_role': widget.appRole,
              'mode': widget.mode,
            }),
          )
          .timeout(const Duration(seconds: 30));
      if (!mounted) return;
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      if (res.statusCode == 200 && (data['ok'] == true || data['verified'] == true)) {
        final result = PhoneOtpResult(
          phoneE164: (data['phone_e164'] ?? phoneE164).toString(),
          channel: _channel,
          existingAccount: data['existing_account'] == true,
          phoneVerificationProof: data['phone_verification_proof']?.toString(),
          accessToken: (data['token'] ?? data['access'])?.toString(),
          refreshToken: data['refresh']?.toString(),
          role: data['role']?.toString(),
          username: data['username']?.toString(),
          phoneVerified: data['phone_verified'] != false,
        );
        Navigator.of(context).pop(result);
        return;
      }
      setState(() {
        _verifying = false;
        _error = (data['detail'] ?? data['error'] ?? 'Code incorrect ou expire.')
            .toString();
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _verifying = false;
        _error = 'Verification impossible pour le moment.';
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: _kNavy,
      appBar: AppBar(
        backgroundColor: Colors.transparent,
        elevation: 0,
        iconTheme: const IconThemeData(color: Colors.white),
        title: Text(
          widget.title,
          style: const TextStyle(
            color: Colors.white,
            fontSize: 17,
            fontWeight: FontWeight.w700,
          ),
        ),
      ),
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 28),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Container(
                padding: const EdgeInsets.all(18),
                decoration: BoxDecoration(
                  color: _kCard,
                  borderRadius: BorderRadius.circular(18),
                  border: Border.all(
                    color: Colors.white.withValues(alpha: 0.1),
                  ),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Container(
                          padding: const EdgeInsets.all(10),
                          decoration: BoxDecoration(
                            color: _kOrange.withValues(alpha: 0.18),
                            borderRadius: BorderRadius.circular(12),
                          ),
                          child: const Icon(
                            Icons.phonelink_lock_rounded,
                            color: _kOrange,
                            size: 24,
                          ),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Text(
                            widget.subtitle,
                            style: const TextStyle(
                              color: Colors.white70,
                              fontSize: 13.5,
                              height: 1.4,
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 18),
                    const Text(
                      'Canal de reception du code',
                      style: TextStyle(
                        color: Colors.white70,
                        fontSize: 12.5,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        Expanded(
                          child: _ChannelChip(
                            label: 'WhatsApp',
                            icon: Icons.chat_rounded,
                            selected: _channel == 'whatsapp',
                            accent: _kGreen,
                            onTap: _sending
                                ? null
                                : () => setState(() => _channel = 'whatsapp'),
                          ),
                        ),
                        const SizedBox(width: 10),
                        Expanded(
                          child: _ChannelChip(
                            label: 'SMS',
                            icon: Icons.sms_rounded,
                            selected: _channel == 'sms',
                            accent: _kCyan,
                            onTap: _sending
                                ? null
                                : () => setState(() => _channel = 'sms'),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 16),
                    TextField(
                      controller: _phoneCtrl,
                      enabled: widget.allowEditPhone && !_sending,
                      keyboardType: TextInputType.phone,
                      style: const TextStyle(
                        color: Colors.white,
                        fontSize: 16,
                        fontWeight: FontWeight.w600,
                      ),
                      decoration: InputDecoration(
                        labelText: 'Numero de telephone (Cote d\'Ivoire)',
                        labelStyle: const TextStyle(color: Colors.white60),
                        hintText: 'Ex: 0700000000',
                        hintStyle: const TextStyle(color: Colors.white30),
                        prefixIcon: const Icon(
                          Icons.phone_android_rounded,
                          color: _kOrange,
                        ),
                        filled: true,
                        fillColor: Colors.white.withValues(alpha: 0.05),
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(14),
                          borderSide: BorderSide(
                            color: Colors.white.withValues(alpha: 0.14),
                          ),
                        ),
                        enabledBorder: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(14),
                          borderSide: BorderSide(
                            color: Colors.white.withValues(alpha: 0.14),
                          ),
                        ),
                        focusedBorder: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(14),
                          borderSide: const BorderSide(color: _kOrange),
                        ),
                      ),
                    ),
                    const SizedBox(height: 14),
                    SizedBox(
                      width: double.infinity,
                      height: 48,
                      child: ElevatedButton.icon(
                        style: ElevatedButton.styleFrom(
                          backgroundColor: _kOrange,
                          foregroundColor: Colors.white,
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(14),
                          ),
                        ),
                        onPressed:
                            (_sending || (_codeSent && _resendSeconds > 0))
                                ? null
                                : _sendOtp,
                        icon: _sending
                            ? const SizedBox(
                                width: 18,
                                height: 18,
                                child: CircularProgressIndicator(
                                  strokeWidth: 2,
                                  color: Colors.white,
                                ),
                              )
                            : const Icon(Icons.send_rounded, size: 18),
                        label: Text(
                          _codeSent
                              ? (_resendSeconds > 0
                                  ? 'Renvoyer dans ${_resendSeconds}s'
                                  : 'Renvoyer le code')
                              : 'Envoyer le code OTP',
                          style: const TextStyle(
                            fontWeight: FontWeight.w700,
                            fontSize: 14,
                          ),
                        ),
                      ),
                    ),
                    if (_infoBanner != null) ...[
                      const SizedBox(height: 12),
                      Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: _kGreen.withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(
                            color: _kGreen.withValues(alpha: 0.35),
                          ),
                        ),
                        child: Row(
                          children: [
                            const Icon(
                              Icons.mark_chat_read_rounded,
                              color: _kGreen,
                              size: 18,
                            ),
                            const SizedBox(width: 10),
                            Expanded(
                              child: Text(
                                _infoBanner!,
                                style: const TextStyle(
                                  color: Colors.white,
                                  fontSize: 12.5,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                    if (_codeSent) ...[
                      const SizedBox(height: 20),
                      TextField(
                        controller: _codeCtrl,
                        keyboardType: TextInputType.number,
                        maxLength: 6,
                        autofillHints: const [AutofillHints.oneTimeCode],
                        textAlign: TextAlign.center,
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 24,
                          fontWeight: FontWeight.w800,
                          letterSpacing: 8,
                        ),
                        decoration: InputDecoration(
                          counterText: '',
                          labelText: 'Code OTP a 6 chiffres',
                          labelStyle: const TextStyle(color: Colors.white60),
                          hintText: '000000',
                          hintStyle: const TextStyle(color: Colors.white24),
                          filled: true,
                          fillColor: Colors.white.withValues(alpha: 0.06),
                          border: OutlineInputBorder(
                            borderRadius: BorderRadius.circular(14),
                            borderSide: BorderSide(
                              color: Colors.white.withValues(alpha: 0.14),
                            ),
                          ),
                          focusedBorder: OutlineInputBorder(
                            borderRadius: BorderRadius.circular(14),
                            borderSide: const BorderSide(color: _kCyan),
                          ),
                        ),
                        onSubmitted: (_) => _verifyOtp(),
                      ),
                      const SizedBox(height: 14),
                      SizedBox(
                        width: double.infinity,
                        height: 50,
                        child: ElevatedButton(
                          style: ElevatedButton.styleFrom(
                            backgroundColor: _kGreen,
                            foregroundColor: Colors.white,
                            shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(14),
                            ),
                          ),
                          onPressed: _verifying ? null : _verifyOtp,
                          child: _verifying
                              ? const SizedBox(
                                  width: 20,
                                  height: 20,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: Colors.white,
                                  ),
                                )
                              : const Text(
                                  'Valider le code',
                                  style: TextStyle(
                                    fontWeight: FontWeight.w800,
                                    fontSize: 15,
                                  ),
                                ),
                        ),
                      ),
                    ],
                    if (_error != null) ...[
                      const SizedBox(height: 12),
                      Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: Colors.redAccent.withValues(alpha: 0.14),
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(
                            color: Colors.redAccent.withValues(alpha: 0.4),
                          ),
                        ),
                        child: Row(
                          children: [
                            const Icon(
                              Icons.error_outline_rounded,
                              color: Colors.redAccent,
                              size: 18,
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                _error!,
                                style: const TextStyle(
                                  color: Colors.white,
                                  fontSize: 12.5,
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ],
                ),
              ),
              const SizedBox(height: 16),
              TextButton.icon(
                onPressed: () {
                  showBabifixToast(
                    context,
                    type: BabifixToastType.info,
                    message:
                        'Verifiez votre reseau ou essayez l\'autre canal (WhatsApp / SMS).',
                  );
                },
                icon: const Icon(Icons.help_outline_rounded, color: _kCyan),
                label: const Text(
                  'Vous ne recevez pas le code ?',
                  style: TextStyle(color: _kCyan),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _ChannelChip extends StatelessWidget {
  const _ChannelChip({
    required this.label,
    required this.icon,
    required this.selected,
    required this.accent,
    required this.onTap,
  });

  final String label;
  final IconData icon;
  final bool selected;
  final Color accent;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(12),
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 11, horizontal: 12),
        decoration: BoxDecoration(
          color: selected
              ? accent.withValues(alpha: 0.18)
              : Colors.white.withValues(alpha: 0.04),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(
            color: selected ? accent : Colors.white.withValues(alpha: 0.12),
            width: selected ? 1.5 : 1,
          ),
        ),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            Icon(icon, size: 17, color: selected ? accent : Colors.white60),
            const SizedBox(width: 6),
            Flexible(
              child: Text(
                label,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: selected ? Colors.white : Colors.white70,
                  fontWeight: FontWeight.w700,
                  fontSize: 13,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
