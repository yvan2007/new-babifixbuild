import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../babifix_design_system.dart';
import '../../babifix_money.dart';
import '../../user_store.dart';
import '../../shared/services/geniuspay_service.dart';
import '../../shared/widgets/payment_method_logo.dart';
import '../../shared/widgets/babifix_button.dart';
import '../../shared/widgets/babifix_payment_error_banner.dart';
import '../../shared/services/pending_payment_store.dart';

const _kOperators = [
  _OpDef('ORANGE_MONEY', 'Orange Money', Color(0xFFFF6600)),
  _OpDef('MTN_MOMO', 'MTN MoMo', Color(0xFFFFCC00)),
  _OpDef('WAVE', 'Wave', Color(0xFF1A9BFC)),
  _OpDef('MOOV', 'Moov Africa', Color(0xFF007AC1)),
];

class _OpDef {
  const _OpDef(this.id, this.label, this.color);
  final String id;
  final String label;
  final Color color;
}

class PaiementAcompteScreen extends StatefulWidget {
  final String reservationReference;
  final double montantTotal;
  final VoidCallback onPaymentComplete;

  const PaiementAcompteScreen({
    super.key,
    required this.reservationReference,
    required this.montantTotal,
    required this.onPaymentComplete,
  });

  @override
  State<PaiementAcompteScreen> createState() => _PaiementAcompteScreenState();
}

class _PaiementAcompteScreenState extends State<PaiementAcompteScreen>
    with TickerProviderStateMixin {
  String _operator = 'ORANGE_MONEY';
  bool _loading = false;
  bool _done = false;
  bool _polling = false;
  int _pollCount = 0;
  String? _error;
  Timer? _pollTimer;
  final _phoneCtrl = TextEditingController();

  late final AnimationController _pulseCtrl;
  late final Animation<double> _pulseAnim;

  late final double _acompte;
  late final double _restant;

  @override
  void initState() {
    super.initState();
    final rawAcompte = (widget.montantTotal * 0.30).roundToDouble();
    _acompte = rawAcompte < 500 && widget.montantTotal >= 500
        ? 500
        : rawAcompte.clamp(0, widget.montantTotal);
    _restant = (widget.montantTotal - _acompte).clamp(0, widget.montantTotal);

    _pulseCtrl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 900),
    )..repeat(reverse: true);
    _pulseAnim = Tween<double>(
      begin: 0.85,
      end: 1.0,
    ).animate(CurvedAnimation(parent: _pulseCtrl, curve: Curves.easeInOut));
    _resumePendingPayment();
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    _pulseCtrl.dispose();
    _phoneCtrl.dispose();
    super.dispose();
  }

  // Reprise auto d'un acompte interrompu par une fermeture de l'app.
  Future<void> _resumePendingPayment() async {
    final pending = await PendingPaymentStore.readForReservation(
      widget.reservationReference,
    );
    if (pending == null || !mounted) return;
    setState(() {
      _operator = pending.operator.isNotEmpty ? pending.operator : _operator;
      _polling = true;
      _pollCount = 0;
      _error = null;
    });
    _startPolling(pending.reference);
  }

  _OpDef get _currentOp => _kOperators.firstWhere(
        (o) => o.id == _operator,
        orElse: () => _kOperators.first,
      );

  Future<void> _pay() async {
    final phone = _phoneCtrl.text.trim();
    if (phone.length != 10) {
      setState(() => _error = 'Entrez un numéro à 10 chiffres (ex. 0700000000).');
      return;
    }

    setState(() {
      _loading = true;
      _error = null;
    });

    final token = await BabifixUserStore.ensureValidApiToken();
    if (token == null || token.isEmpty) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = 'Session expiree. Veuillez vous reconnecter.';
        });
      }
      return;
    }

    try {
      final resp = await BabifixUserStore.authPost(
        '/api/client/reservations/${widget.reservationReference}/pay-acompte',
        body: jsonEncode({
          'payment_method': _operator,
          'phone': phone,
        }),
      );

      if (!mounted) return;

      final data = jsonDecode(resp.body) as Map<String, dynamic>;

      if (resp.statusCode == 200) {
        if (data['mode'] == 'simulated') {
          setState(() {
            _loading = false;
            _done = true;
          });
          return;
        }

        final txId = data['transaction_id'] as String? ?? '';
        if (txId.isNotEmpty) {
          setState(() {
            _loading = false;
            _polling = true;
            _pollCount = 0;
          });
          _startPolling(txId);
        } else {
          setState(() {
            _loading = false;
            _done = true;
          });
        }
      } else {
        setState(() {
          _loading = false;
          _error = data['message'] as String? ?? data['error'] as String? ?? 'Erreur de paiement.';
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = 'Erreur réseau. Vérifiez votre connexion.';
      });
    }
  }

  void _startPolling(String reference) {
    _pollTimer?.cancel();
    PendingPaymentStore.save(PendingPayment(
      reference: reference,
      reservationRef: widget.reservationReference,
      amount: _acompte,
      operator: _operator,
      kind: 'acompte',
      startedAtMs: DateTime.now().millisecondsSinceEpoch,
    ));
    _pollTimer = Timer.periodic(const Duration(seconds: 5), (t) async {
      if (!mounted) { t.cancel(); return; }
      if (_pollCount >= 24) {
        t.cancel();
        setState(() {
          _polling = false;
          _error = 'Délai dépassé. Vérifiez votre téléphone.';
        });
        return;
      }
      setState(() => _pollCount++);
      try {
        final status = await GeniusPayService.checkStatus(reference);
        if (!mounted) { t.cancel(); return; }
        if (status != null && status.isCompleted) {
          t.cancel();
          await PendingPaymentStore.clear();
          setState(() { _polling = false; _done = true; });
        } else if (status != null && status.isFailed) {
          t.cancel();
          await PendingPaymentStore.clear();
          setState(() {
            _polling = false;
            _error = 'Paiement échoué. Réessayez.';
          });
        }
      } catch (_) {}
    });
  }

  void _cancelPolling() {
    _pollTimer?.cancel();
    setState(() { _polling = false; _pollCount = 0; });
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final isLight = theme.brightness == Brightness.light;
    final bg = theme.scaffoldBackgroundColor;
    final cardBg = BabifixDesign.surfaceOf(context);
    final softBg = BabifixDesign.elevatedSurfaceOf(context);
    final border = BabifixDesign.borderOf(context);
    final text = BabifixDesign.textPrimaryOf(context);
    final sub = BabifixDesign.textMutedOf(context);

    if (_done) {
      return _buildSuccessScreen(bg, text, sub);
    }

    if (_polling) {
      return _buildPollingScreen(bg, text, sub);
    }

    return Scaffold(
      backgroundColor: bg,
      appBar: AppBar(
        backgroundColor: isLight ? cardBg : bg,
        foregroundColor: text,
        elevation: 0,
        leading: IconButton(
          icon: Icon(Icons.arrow_back, color: text),
          onPressed: () => Navigator.pop(context),
        ),
        title: Text(
          'Payer l\'acompte',
          style: TextStyle(color: text, fontWeight: FontWeight.w800),
        ),
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 16, 20, 40),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // Résumé acompte
            _buildSummaryCard(cardBg, border, text, sub, isLight),
            const SizedBox(height: 24),

            // Info escrow
            _buildEscrowInfo(isLight),
            const SizedBox(height: 24),

            // Opérateur
            Text(
              'Opérateur Mobile Money',
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 15, color: text),
            ),
            const SizedBox(height: 10),
            SizedBox(
              height: 68,
              child: ListView(
                scrollDirection: Axis.horizontal,
                children: _kOperators.map((op) {
                  final selected = _operator == op.id;
                  return GestureDetector(
                    onTap: () => setState(() => _operator = op.id),
                    child: AnimatedContainer(
                      duration: const Duration(milliseconds: 200),
                      margin: const EdgeInsets.only(right: 10),
                      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                      decoration: BoxDecoration(
                        color: selected ? op.color.withValues(alpha: 0.12) : cardBg,
                        borderRadius: BorderRadius.circular(14),
                        border: Border.all(
                          color: selected ? op.color : border,
                          width: selected ? 2 : 1,
                        ),
                      ),
                      child: Row(
                        children: [
                          BabifixPaymentMethodLogo(methodId: op.id, height: 28),
                          const SizedBox(width: 10),
                          Text(
                            op.label,
                            style: TextStyle(
                              fontWeight: FontWeight.w700,
                              fontSize: 13,
                              color: selected ? op.color : text,
                            ),
                          ),
                          if (selected) ...[
                            const SizedBox(width: 8),
                            Icon(Icons.check_circle_rounded, color: op.color, size: 16),
                          ],
                        ],
                      ),
                    ),
                  );
                }).toList(),
              ),
            ),
            const SizedBox(height: 16),

            // Téléphone
            Text(
              'Numéro ${_currentOp.label}',
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 15, color: text),
            ),
            const SizedBox(height: 8),
            TextFormField(
              controller: _phoneCtrl,
              keyboardType: TextInputType.number,
              inputFormatters: [
                FilteringTextInputFormatter.digitsOnly,
                LengthLimitingTextInputFormatter(10),
              ],
              style: TextStyle(fontWeight: FontWeight.w700, fontSize: 17, color: text),
              decoration: InputDecoration(
                counterText: '',
                hintText: 'Ex. : 0700000000 (10 chiffres)',
                hintStyle: TextStyle(color: sub.withValues(alpha: 0.72), fontSize: 14),
                filled: true,
                fillColor: softBg,
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(16),
                  borderSide: BorderSide(color: border),
                ),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(16),
                  borderSide: BorderSide(color: border),
                ),
                focusedBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(16),
                  borderSide: BorderSide(color: _currentOp.color, width: 2),
                ),
              ),
            ),
            const SizedBox(height: 6),
            Row(
              children: [
                Icon(Icons.info_outline_rounded, size: 13, color: sub),
                const SizedBox(width: 5),
                Expanded(
                  child: Text(
                    'Vous recevrez une notification USSD pour confirmer le paiement.',
                    style: TextStyle(fontSize: 11.5, color: sub),
                  ),
                ),
              ],
            ),

            if (_error != null) ...[
              const SizedBox(height: 16),
              _buildErrorBanner(),
            ],

            const SizedBox(height: 24),

            // Bouton payer
            BabifixButton(
              label: 'Payer l\'acompte ${formatFcfa(_acompte.toInt())}',
              icon: Icons.mobile_friendly_rounded,
              isLoading: _loading,
              width: double.infinity,
              height: 56,
              onPressed: _loading ? null : _pay,
            ),

            const SizedBox(height: 16),
            Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Icon(Icons.verified_user_outlined, size: 14, color: sub),
                const SizedBox(width: 6),
                Text(
                  'Paiement sécurisé · Fonds bloqués (escrow)',
                  style: TextStyle(fontSize: 11.5, color: sub),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSummaryCard(
    Color cardBg,
    Color border,
    Color text,
    Color sub,
    bool isLight,
  ) {
    final accent = isLight ? BabifixDesign.cyanDeep : BabifixDesign.cyan;
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        color: cardBg,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: border),
      ),
      child: Column(
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text('Montant total', style: TextStyle(color: sub, fontSize: 14)),
              Text(
                formatFcfa(widget.montantTotal.toInt()),
                style: TextStyle(color: text, fontWeight: FontWeight.w700, fontSize: 15),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text('Acompte (30%)', style: TextStyle(color: accent, fontWeight: FontWeight.w700)),
              Text(
                formatFcfa(_acompte.toInt()),
                style: TextStyle(color: accent, fontWeight: FontWeight.w900, fontSize: 22),
              ),
            ],
          ),
          Divider(color: border),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text('Reste à payer', style: TextStyle(color: sub, fontSize: 14)),
              Text(
                formatFcfa(_restant.toInt()),
                style: TextStyle(color: text, fontWeight: FontWeight.w600),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildEscrowInfo(bool isLight) {
    final fg = isLight ? const Color(0xFF15803D) : BabifixDesign.ciGreen;
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: BabifixDesign.ciGreen.withValues(alpha: 0.08),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: BabifixDesign.ciGreen.withValues(alpha: 0.25)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(Icons.lock_rounded, color: fg, size: 20),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              'Votre acompte est bloqué en toute sécurité. '
              'Le prestataire ne le recevra qu\'après validation de la prestation.',
              style: TextStyle(color: fg, fontSize: 12.5, height: 1.45, fontWeight: FontWeight.w600),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildErrorBanner() {
    return BabifixPaymentErrorBanner(
      message: _error!,
      onDismiss: () => setState(() => _error = null),
    );
  }

  Widget _buildPollingScreen(Color bg, Color text, Color sub) {
    final op = _currentOp;
    return Scaffold(
      backgroundColor: bg,
      appBar: AppBar(
        backgroundColor: bg,
        foregroundColor: text,
        elevation: 0,
        leading: IconButton(
          icon: Icon(Icons.close_rounded, color: text),
          onPressed: _cancelPolling,
        ),
        title: Text(
          'En attente...',
          style: TextStyle(color: text, fontWeight: FontWeight.w700),
        ),
      ),
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(28),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              AnimatedBuilder(
                animation: _pulseAnim,
                builder: (_, child) => Transform.scale(scale: _pulseAnim.value, child: child),
                child: Container(
                  width: 110, height: 110,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: op.color.withValues(alpha: 0.12),
                    border: Border.all(color: op.color.withValues(alpha: 0.3), width: 2),
                  ),
                  child: Center(
                    child: BabifixPaymentMethodLogo(methodId: op.id, height: 52),
                  ),
                ),
              ),
              const SizedBox(height: 28),
              Text(
                'Confirmation en cours…',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 22, fontWeight: FontWeight.w900, color: text),
              ),
              const SizedBox(height: 10),
              Text(
                'Acompte de ${formatFcfa(_acompte.toInt())} via ${op.label}',
                textAlign: TextAlign.center,
                style: TextStyle(color: sub, height: 1.5, fontSize: 14),
              ),
              const SizedBox(height: 32),
              ClipRRect(
                borderRadius: BorderRadius.circular(8),
                child: LinearProgressIndicator(
                  value: (_pollCount / 24).clamp(0.0, 1.0),
                  backgroundColor: op.color.withValues(alpha: 0.12),
                  valueColor: AlwaysStoppedAnimation<Color>(op.color),
                  minHeight: 6,
                ),
              ),
              const SizedBox(height: 8),
              Text('Vérification $_pollCount/24', style: TextStyle(fontSize: 12, color: sub)),
              const SizedBox(height: 24),
              OutlinedButton.icon(
                onPressed: _cancelPolling,
                icon: const Icon(Icons.cancel_outlined, size: 18),
                label: const Text('Annuler'),
                style: OutlinedButton.styleFrom(
                  foregroundColor: const Color(0xFFDC2626),
                  side: const BorderSide(color: Color(0xFFFCA5A5)),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildSuccessScreen(Color bg, Color text, Color sub) {
    final fgGreen = Theme.of(context).brightness == Brightness.light
        ? const Color(0xFF15803D)
        : BabifixDesign.ciGreen;
    return Scaffold(
      backgroundColor: bg,
      body: SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(32),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              TweenAnimationBuilder<double>(
                duration: const Duration(milliseconds: 800),
                tween: Tween(begin: 0, end: 1),
                curve: Curves.elasticOut,
                builder: (_, v, __) => Transform.scale(
                  scale: v,
                  child: Container(
                    width: 110, height: 110,
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      color: BabifixDesign.ciGreen.withValues(alpha: 0.14),
                    ),
                    child: const Icon(Icons.check_circle_rounded, size: 72, color: BabifixDesign.ciGreen),
                  ),
                ),
              ),
              const SizedBox(height: 28),
              Text(
                'Acompte payé !',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 28, fontWeight: FontWeight.w900, color: text),
              ),
              const SizedBox(height: 12),
              Text(
                '${formatFcfa(_acompte.toInt())} sont bloqués en sécurité.\n'
                'Le prestataire peut maintenant démarrer les travaux.',
                textAlign: TextAlign.center,
                style: TextStyle(color: sub, height: 1.55, fontSize: 15),
              ),
              const SizedBox(height: 14),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
                decoration: BoxDecoration(
                  color: BabifixDesign.ciGreen.withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(14),
                  border: Border.all(color: BabifixDesign.ciGreen.withValues(alpha: 0.25)),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(Icons.lock_rounded, size: 16, color: fgGreen),
                    const SizedBox(width: 8),
                    Text(
                      'Fonds sécurisés · Escrow BABIFIX',
                      style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700, color: fgGreen),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 40),
              BabifixButton(
                label: 'Retour à mes réservations',
                icon: Icons.calendar_today_rounded,
                backgroundColor: BabifixDesign.ciGreen,
                foregroundColor: Colors.white,
                width: double.infinity,
                height: 54,
                onPressed: () {
                  widget.onPaymentComplete();
                  Navigator.pop(context);
                },
              ),
            ],
          ),
        ),
      ),
    );
  }
}
