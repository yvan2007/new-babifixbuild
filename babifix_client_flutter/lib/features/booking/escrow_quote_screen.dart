import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../babifix_design_system.dart';
import '../../models/babifix_models.dart';
import '../../services/babifix_api.dart';
import '../../shared/services/geniuspay_service.dart';
import '../../shared/widgets/babifix_phase_widgets.dart';
import '../../user_store.dart';
import '../../shared/widgets/babifix_button.dart';
import '../../shared/widgets/babifix_ring_loader.dart';
import '../../shared/widgets/babifix_payment_error_banner.dart';
import '../../shared/widgets/payment_method_logo.dart';
import '../../shared/services/pending_payment_store.dart';
import 'lot2b_client_widgets.dart';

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

class EscrowQuoteScreen extends StatefulWidget {
  final String reservationReference;
  const EscrowQuoteScreen({super.key, required this.reservationReference});

  @override
  State<EscrowQuoteScreen> createState() => _EscrowQuoteScreenState();
}

class _EscrowQuoteScreenState extends State<EscrowQuoteScreen>
    with TickerProviderStateMixin {
  EscrowQuote? _quote;
  bool _loading = true;
  bool _paying = false;
  bool _polling = false;
  bool _done = false;
  String? _error;
  int _pollCount = 0;
  Timer? _pollTimer;
  final _phoneCtl = TextEditingController();
  String _operator = 'ORANGE_MONEY';

  late final AnimationController _pulseCtrl;
  late final Animation<double> _pulseAnim;

  @override
  void initState() {
    super.initState();
    _load();
    _prefillPhone();
    _pulseCtrl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 900),
    )..repeat(reverse: true);
    _pulseAnim = Tween<double>(
      begin: 0.85,
      end: 1.0,
    ).animate(CurvedAnimation(parent: _pulseCtrl, curve: Curves.easeInOut));
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    _pulseCtrl.dispose();
    _phoneCtl.dispose();
    super.dispose();
  }

  Future<void> _prefillPhone() async {
    try {
      final profile = await BabifixUserStore.loadProfile();
      final raw = '${profile['phone'] ?? ''}';
      // Normaliser au format national ivoirien (10 chiffres) : on retire
      // l'indicatif +225 / 225 et tout caractère non numérique.
      var digits = raw.replaceAll(RegExp(r'[^0-9]'), '');
      if (digits.startsWith('225') && digits.length == 13) {
        digits = digits.substring(3);
      }
      if (digits.length > 10) digits = digits.substring(digits.length - 10);
      if (digits.isNotEmpty && mounted) {
        _phoneCtl.text = digits;
      }
    } catch (_) {}
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      _quote = await EscrowApi.quote(widget.reservationReference);
      // Opérateur choisi à la réservation → pré-sélectionné ici (pas de
      // double demande). Repli sur Orange Money si non renseigné.
      final op = _quote?.mobileMoneyOperator ?? '';
      if (op.isNotEmpty && _kOperators.any((o) => o.id == op)) {
        _operator = op;
      }
    } on BabifixApiException catch (e) {
      _error = e.message;
    } catch (e) {
      _error = e.toString();
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  _OpDef get _currentOp => _kOperators.firstWhere(
    (o) => o.id == _operator,
    orElse: () => _kOperators.first,
  );

  Future<void> _pay() async {
    final q = _quote;
    if (q == null) return;
    if (q.reservationId == null) {
      setState(() => _error = 'Réservation introuvable.');
      return;
    }
    final phone = _phoneCtl.text.trim();
    if (phone.length != 10) {
      setState(() => _error = 'Entrez un numéro à 10 chiffres (ex. 0700000000).');
      return;
    }

    setState(() {
      _paying = true;
      _error = null;
    });

    try {
      final profileName = (await BabifixUserStore.loadProfile())['name']?.trim() ?? '';
      final r = await BabifixUserStore.authPost(
        '/api/paiements/geniuspay/initiate/',
        body: jsonEncode({
          'reservation': q.reservationId,
          'montant': q.amountDueOnline.toInt(),
          'customer_name': profileName.isNotEmpty ? profileName : 'Client',
          'phone': phone,
          'payment_method': _operator,
        }),
      );

      if (!mounted) return;

      if (r.statusCode >= 400) {
        String errMsg = 'Erreur de paiement (${r.statusCode}).';
        try {
          final parsed = jsonDecode(r.body);
          if (parsed is Map) {
            final d = (parsed['detail'] ?? parsed['message'] ?? parsed['error'] ?? '').toString().trim();
            if (d.isNotEmpty) errMsg = d;
          }
        } catch (_) {}
        setState(() {
          _paying = false;
          _error = errMsg;
        });
        return;
      }

      final data = jsonDecode(r.body) as Map<String, dynamic>;
      final txId = data['transaction_id'] as String? ?? '';
      final status = data['status'] as String? ?? '';
      if (txId.isEmpty) {
        setState(() {
          _paying = false;
          _done = true;
        });
        return;
      }
      final statusLower = status.toLowerCase();
      if (statusLower == 'complete' || statusLower == 'valide') {
        setState(() {
          _paying = false;
          _done = true;
        });
        return;
      }
      setState(() {
        _paying = false;
        _polling = true;
        _pollCount = 0;
      });
      _startPolling(txId);
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _paying = false;
        _error = 'Erreur réseau. Vérifiez votre connexion.';
      });
    }
  }

  void _startPolling(String reference) {
    _pollTimer?.cancel();
    final q = _quote;
    final amount = q?.amountDueOnline ?? 0;
    PendingPaymentStore.save(PendingPayment(
      reference: reference,
      reservationRef: widget.reservationReference,
      amount: amount,
      operator: _operator,
      kind: (q?.isCash ?? false)
          ? 'cash_fee'
          : (((q?.isMobile ?? false) && (q?.acompteValide ?? false) && amount > 0)
              ? 'solde'
              : 'acompte'),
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
    final isDark = theme.brightness == Brightness.dark;
    final bg = theme.scaffoldBackgroundColor;
    final text = BabifixDesign.textPrimaryOf(context);
    final sub = BabifixDesign.textMutedOf(context);

    if (_done) {
      return _buildSuccessScreen(bg, text, sub);
    }

    if (_polling) {
      return _buildPollingScreen(bg, text, sub, isDark);
    }

    return Scaffold(
      backgroundColor: bg,
      appBar: AppBar(
        backgroundColor: isDark ? const Color(0xFF0A1628) : BabifixDesign.surfaceOf(context),
        foregroundColor: text,
        elevation: 0,
        leading: IconButton(
          icon: Icon(Icons.arrow_back, color: text),
          onPressed: () => Navigator.pop(context),
        ),
        title: Text(
          (_quote != null && _quote!.isMobile && _quote!.acompteValide)
              ? 'Paiement du solde'
              : 'Paiement de l\'acompte',
          style: TextStyle(color: text, fontWeight: FontWeight.w800),
        ),
      ),
      body: _loading
          ? Center(
              child: isDark
                  ? const BabifixRingLoader.dark(size: 80)
                  : const BabifixRingLoader.cyan(size: 80),
            )
          : _error != null && _quote == null
              ? _errorView(sub)
              : _content(_quote!),
    );
  }

  Widget _errorView(Color sub) => Padding(
    padding: const EdgeInsets.all(24),
    child: Center(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          const Icon(Icons.error_outline, color: BabifixDesign.error, size: 48),
          const SizedBox(height: 10),
          Text(_error ?? '', textAlign: TextAlign.center,
              style: TextStyle(color: sub)),
          const SizedBox(height: 12),
          BabifixButton(
            label: 'Reessayer',
            backgroundColor: BabifixDesign.ciBlue,
            width: 170,
            height: 46,
            onPressed: _load,
          ),
        ],
      ),
    ),
  );

  Widget _content(EscrowQuote q) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final surface = BabifixDesign.surfaceOf(context);
    final softBg = BabifixDesign.elevatedSurfaceOf(context);
    final border = BabifixDesign.borderOf(context);
    final text = BabifixDesign.textPrimaryOf(context);
    final sub = BabifixDesign.textMutedOf(context);
    final color = q.isCash ? Colors.orange.shade700 : BabifixDesign.ciBlue;
    // Phase de paiement :
    //  - cash : paye des que l'acompte (commission) est verse.
    //  - mobile : acompte 30 % puis solde 70 % ; "fini" quand plus rien n'est du.
    final alreadyPaid = q.isCash
        ? q.acompteValide
        : (q.acompteValide && q.amountDueOnline <= 0);
    final canPayNow = !alreadyPaid && q.amountDueOnline > 0;
    final isSoldePhase = q.isMobile && q.acompteValide && q.amountDueOnline > 0;
    return Column(
      children: [
        Expanded(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  padding: const EdgeInsets.all(16),
                  decoration: BoxDecoration(
                    color: isDark ? const Color(0xFF102241) : surface,
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(color: color.withValues(alpha: 0.42)),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Container(
                            width: 38,
                            height: 38,
                            decoration: BoxDecoration(
                              color: color.withValues(alpha: 0.16),
                              borderRadius: BorderRadius.circular(11),
                            ),
                            child: Icon(
                              q.isCash
                                  ? Icons.handshake_rounded
                                  : Icons.verified_user_rounded,
                              color: color,
                              size: 20,
                            ),
                          ),
                          const SizedBox(width: 11),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  q.isCash
                                      ? 'Paiement cash encadre'
                                      : 'Coffret Sequestre BABIFIX',
                                  style: TextStyle(
                                    fontSize: 15.5,
                                    fontWeight: FontWeight.w800,
                                    color: text,
                                  ),
                                ),
                                Text(
                                  q.isCash
                                      ? 'Frais de protection securises en ligne'
                                      : (isSoldePhase
                                          ? 'Phase 2 · Solde final protege'
                                          : 'Phase 1 · Acompte 30 % cantonne'),
                                  style: TextStyle(
                                    fontSize: 11.5,
                                    fontWeight: FontWeight.w700,
                                    color: color,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 11),
                      Text(
                        q.isCash
                            ? "Vous versez maintenant en ligne ${fmtMoney(q.amountDueOnline > 0 ? q.amountDueOnline : q.commissionMontant)}"
                                "${q.cashMinimumSurplus > 0 ? ' (dont minimum Mobile Money 500 FCFA, deduit du cash)' : ' (Frais de Protection & Garantie)'}. "
                                "Le reste (${fmtMoney(q.cashRemainderDueToProvider)}) "
                                "sera paye en especes directement au prestataire a la fin du chantier."
                            : isSoldePhase
                                ? "Vous payez maintenant le solde restant. L'argent "
                                    "reste securise chez BABIFIX ; le prestataire est "
                                    "paye apres votre confirmation des travaux."
                                : "Vous payez l'acompte (30 %) maintenant. Le solde "
                                    "(70 %) sera paye en ligne a la fin, avant votre "
                                    "confirmation. L'argent reste securise chez BABIFIX.",
                        style: TextStyle(
                            fontSize: 12.8, height: 1.45, color: sub),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 14),
                MoneyBreakdownWidget(
                  sousTotal: q.totalDevis,
                  commissionRate: q.commissionRate,
                  commissionMontant: q.commissionMontant,
                  totalTtc: q.totalDevis,
                  netPrestataire: q.netPrestataire,
                  totalLabel: 'Total du devis (reference)',
                ),
                if (q.cautionDeduiteMontant > 0 || q.remiseFidelite > 0) ...[
                  const SizedBox(height: 10),
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: BabifixDesign.ciGreen.withValues(alpha: isDark ? 0.12 : 0.07),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(
                        color: BabifixDesign.ciGreen.withValues(alpha: 0.30),
                      ),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        if (q.cautionDeduiteMontant > 0)
                          Row(
                            children: [
                              Expanded(
                                child: Text(
                                  'Caution de visite deja payee (deduite)',
                                  style: TextStyle(fontSize: 12.5, color: sub),
                                ),
                              ),
                              Text(
                                '-${fmtMoney(q.cautionDeduiteMontant)}',
                                style: const TextStyle(
                                  fontSize: 12.5,
                                  fontWeight: FontWeight.w800,
                                  color: BabifixDesign.ciGreen,
                                  fontFeatures: BabifixDesign.tabularFigures,
                                ),
                              ),
                            ],
                          ),
                        if (q.remiseFidelite > 0) ...[
                          if (q.cautionDeduiteMontant > 0) const SizedBox(height: 4),
                          Row(
                            children: [
                              Expanded(
                                child: Text(
                                  'Reduction fidelite / parrainage appliquee',
                                  style: TextStyle(fontSize: 12.5, color: sub),
                                ),
                              ),
                              Text(
                                '-${fmtMoney(q.remiseFidelite)}',
                                style: const TextStyle(
                                  fontSize: 12.5,
                                  fontWeight: FontWeight.w800,
                                  color: BabifixDesign.ciGreen,
                                  fontFeatures: BabifixDesign.tabularFigures,
                                ),
                              ),
                            ],
                          ),
                        ],
                      ],
                    ),
                  ),
                ],
                const SizedBox(height: 14),
                Container(
                  padding: const EdgeInsets.all(16),
                  decoration: BoxDecoration(
                    color: isDark ? const Color(0xFF0A241E) : const Color(0xFFECFDF5),
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(
                        color: BabifixDesign.ciGreen.withValues(alpha: 0.45)),
                  ),
                  child: Row(
                    children: [
                      Container(
                        width: 42,
                        height: 42,
                        decoration: BoxDecoration(
                          color: BabifixDesign.ciGreen.withValues(alpha: 0.16),
                          borderRadius: BorderRadius.circular(12),
                        ),
                        child: Icon(Icons.lock_rounded,
                            color: BabifixDesign.ciGreen, size: 22),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              q.isCash
                                  ? 'A payer maintenant en ligne'
                                  : (isSoldePhase
                                      ? 'A securiser maintenant (solde, 70 %)'
                                      : 'A securiser maintenant (acompte, 30 %)'),
                              style: TextStyle(
                                  fontSize: 12,
                                  color: sub,
                                  fontWeight: FontWeight.w600),
                            ),
                            const SizedBox(height: 3),
                            FittedBox(
                              fit: BoxFit.scaleDown,
                              alignment: Alignment.centerLeft,
                              child: Text(
                                fmtMoney(q.amountDueOnline),
                                style: TextStyle(
                                    fontSize: 24,
                                    fontWeight: FontWeight.w900,
                                    color: BabifixDesign.ciGreen,
                                    fontFeatures: BabifixDesign.tabularFigures),
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
                if (q.isCash) ...[
                  const SizedBox(height: 10),
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: isDark ? Colors.white.withValues(alpha: 0.06) : softBg,
                      borderRadius: BorderRadius.circular(10),
                      border: isDark ? null : Border.all(color: border),
                    ),
                    child: Row(
                      children: [
                        Icon(Icons.payments_outlined,
                            size: 18, color: sub),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            'Reste a payer en especes au prestataire : '
                            '${fmtMoney(q.cashRemainderDueToProvider)}',
                            style: TextStyle(
                                fontSize: 13,
                                color: text,
                                fontWeight: FontWeight.w600),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
                const SizedBox(height: 14),
                if (!alreadyPaid) ...[
                  ClientVoucherApplyCard(
                    reservationReference: widget.reservationReference,
                    onApplied: _load,
                  ),
                  const SizedBox(height: 12),
                ],
                if (alreadyPaid)
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: BabifixDesign.ciGreen.withValues(alpha: 0.10),
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(
                          color: BabifixDesign.ciGreen.withValues(alpha: 0.30)),
                    ),
                    child: Row(
                      children: [
                        Icon(Icons.check_circle,
                            color: BabifixDesign.ciGreen),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            q.isMobile
                                ? 'Paiement complet effectue (acompte + solde).'
                                : 'Acompte deja verse.',
                            style: TextStyle(
                                color: BabifixDesign.ciGreen,
                                fontWeight: FontWeight.w600),
                          ),
                        ),
                      ],
                    ),
                  ),
                if (isSoldePhase)
                  Padding(
                    padding: const EdgeInsets.only(top: 10),
                    child: Container(
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: BabifixDesign.ciGreen.withValues(alpha: 0.08),
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(
                            color: BabifixDesign.ciGreen.withValues(alpha: 0.25)),
                      ),
                      child: Row(
                        children: [
                          Icon(Icons.check_circle_outline,
                              color: BabifixDesign.ciGreen, size: 20),
                          const SizedBox(width: 8),
                          Expanded(
                            child: Text(
                              'Acompte (30 %) deja verse. Il reste le solde a regler.',
                              style: TextStyle(
                                  color: BabifixDesign.ciGreen,
                                  fontWeight: FontWeight.w600,
                                  fontSize: 13),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                if (canPayNow) ...[
                  const SizedBox(height: 14),
                  Text(
                    'Choisissez votre operateur Mobile Money',
                    style: TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 15,
                        color: text),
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
                            padding: const EdgeInsets.symmetric(
                                horizontal: 16, vertical: 10),
                            decoration: BoxDecoration(
                              color: selected
                                  ? op.color.withValues(alpha: 0.12)
                                  : (isDark ? const Color(0xFF0D1B2E) : surface),
                              borderRadius: BorderRadius.circular(14),
                              border: Border.all(
                                color: selected
                                    ? op.color
                                    : (isDark
                                        ? Colors.white.withValues(alpha: 0.10)
                                        : border),
                                width: selected ? 2 : 1,
                              ),
                            ),
                            child: Row(
                              children: [
                                BabifixPaymentMethodLogo(
                                    methodId: op.id, height: 28),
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
                                  Icon(Icons.check_circle_rounded,
                                      color: op.color, size: 16),
                                ],
                              ],
                            ),
                          ),
                        );
                      }).toList(),
                    ),
                  ),
                  const SizedBox(height: 16),
                  Text(
                    'Numero ${_currentOp.label}',
                    style: TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 15,
                        color: text),
                  ),
                  const SizedBox(height: 8),
                  TextFormField(
                    controller: _phoneCtl,
                    keyboardType: TextInputType.number,
                    inputFormatters: [
                      FilteringTextInputFormatter.digitsOnly,
                      LengthLimitingTextInputFormatter(10),
                    ],
                    style: TextStyle(
                        fontWeight: FontWeight.w700,
                        fontSize: 17,
                        color: text),
                    decoration: InputDecoration(
                      counterText: '',
                      hintText: 'Ex. : 0700000000 (10 chiffres)',
                      hintStyle: TextStyle(color: sub, fontSize: 14),
                      filled: true,
                      fillColor: isDark ? const Color(0xFF0D1B2E) : surface,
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
                        borderSide:
                            BorderSide(color: _currentOp.color, width: 2),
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
                          style: TextStyle(fontSize: 11, color: sub),
                        ),
                      ),
                    ],
                  ),
                ],
                const SizedBox(height: 10),
                Text(
                  'Operateurs supportes : Orange Money · MTN MoMo · Wave · Moov',
                  style: TextStyle(fontSize: 11, color: sub),
                  textAlign: TextAlign.center,
                ),
                if (_error != null && canPayNow) ...[
                  const SizedBox(height: 14),
                  BabifixPaymentErrorBanner(
                    message: _error!,
                    onDismiss: () => setState(() => _error = null),
                  ),
                ],
              ],
            ),
          ),
        ),
        SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(14, 8, 14, 14),
            child: BabifixButton(
              label: alreadyPaid
                  ? 'Deja paye'
                  : 'Payer ${fmtMoney(q.amountDueOnline)}',
              loadingLabel: 'Paiement en cours...',
              isLoading: _paying,
              icon: Icons.mobile_friendly_rounded,
              backgroundColor: BabifixDesign.ciGreen,
              foregroundColor: Colors.white,
              width: double.infinity,
              height: 56,
              onPressed: (!canPayNow || _paying) ? null : _pay,
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildPollingScreen(Color bg, Color text, Color sub, bool isDark) {
    final op = _currentOp;
    final cardBg = isDark ? const Color(0xFF112138) : BabifixDesign.surfaceOf(context);
    final border = BabifixDesign.borderOf(context);
    return Scaffold(
      backgroundColor: bg,
      appBar: AppBar(
        backgroundColor: Colors.transparent,
        elevation: 0,
        leading: IconButton(
          icon: Icon(Icons.close_rounded, color: text),
          onPressed: _cancelPolling,
        ),
        title: Text(
          'Paiement',
          style: TextStyle(color: text, fontWeight: FontWeight.w800),
        ),
        centerTitle: true,
      ),
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(24, 8, 24, 24),
          child: Column(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              const SizedBox(height: 16),
              SizedBox(
                width: 168,
                height: 168,
                child: Stack(
                  alignment: Alignment.center,
                  children: [
                    AnimatedBuilder(
                      animation: _pulseAnim,
                      builder: (_, __) => Container(
                        width: 168 * _pulseAnim.value,
                        height: 168 * _pulseAnim.value,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: op.color.withValues(alpha: 0.10),
                        ),
                      ),
                    ),
                    SizedBox(
                      width: 124,
                      height: 124,
                      child: CircularProgressIndicator(
                        value: (_pollCount / 24).clamp(0.02, 1.0),
                        strokeWidth: 5,
                        backgroundColor: isDark
                            ? Colors.white.withValues(alpha: 0.08)
                            : border,
                        valueColor: AlwaysStoppedAnimation<Color>(op.color),
                        strokeCap: StrokeCap.round,
                      ),
                    ),
                    Container(
                      width: 96,
                      height: 96,
                      padding: const EdgeInsets.all(20),
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: Colors.white,
                        boxShadow: [
                          BoxShadow(
                            color: op.color.withValues(alpha: 0.35),
                            blurRadius: 22,
                            offset: const Offset(0, 8),
                          ),
                        ],
                      ),
                      child: BabifixPaymentMethodLogo(
                        methodId: op.id,
                        height: 56,
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 24),
              Container(
                padding:
                    const EdgeInsets.symmetric(horizontal: 14, vertical: 7),
                decoration: BoxDecoration(
                  color: op.color.withValues(alpha: 0.14),
                  borderRadius: BorderRadius.circular(30),
                  border: Border.all(color: op.color.withValues(alpha: 0.4)),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Container(
                      width: 9, height: 9,
                      decoration:
                          BoxDecoration(color: op.color, shape: BoxShape.circle),
                    ),
                    const SizedBox(width: 8),
                    Text(op.label,
                        style: TextStyle(
                            color: op.color,
                            fontWeight: FontWeight.w800,
                            fontSize: 13)),
                  ],
                ),
              ),
              const SizedBox(height: 20),
              Text(
                'Confirmation du paiement',
                textAlign: TextAlign.center,
                style: TextStyle(
                    fontSize: 22, fontWeight: FontWeight.w900, color: text),
              ),
              const SizedBox(height: 10),
              Text(
                'Validez la demande recue sur votre telephone, puis patientez. '
                'Nous confirmons automatiquement le paiement.',
                textAlign: TextAlign.center,
                style: TextStyle(color: sub, height: 1.5, fontSize: 14),
              ),
              const SizedBox(height: 26),
              Container(
                padding: const EdgeInsets.all(16),
                decoration: BoxDecoration(
                  color: cardBg,
                  borderRadius: BorderRadius.circular(16),
                  border: Border.all(color: border),
                ),
                child: Column(
                  children: [
                    _pollStep(op.color, Icons.notifications_active_rounded,
                        'Validez la demande sur votre telephone', true, text, sub),
                    Divider(height: 18, color: border),
                    _pollStep(op.color, Icons.verified_rounded,
                        'Confirmation automatique par BABIFIX', false, text, sub),
                  ],
                ),
              ),
              const SizedBox(height: 18),
              Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  Icon(Icons.lock_rounded, size: 13, color: sub),
                  const SizedBox(width: 6),
                  Text('Paiement securise · verification en cours...',
                      style: TextStyle(fontSize: 11.5, color: sub)),
                ],
              ),
              const SizedBox(height: 22),
              TextButton.icon(
                onPressed: _cancelPolling,
                icon: const Icon(Icons.close_rounded, size: 18),
                label: const Text('Annuler le paiement'),
                style: TextButton.styleFrom(
                  foregroundColor: const Color(0xFFDC2626),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _pollStep(Color color, IconData icon, String label, bool active, Color text, Color sub) {
    return Row(
      children: [
        Container(
          width: 34,
          height: 34,
          decoration: BoxDecoration(
            color: color.withValues(alpha: active ? 0.18 : 0.08),
            shape: BoxShape.circle,
          ),
          child: Icon(icon, size: 18, color: active ? color : sub),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: Text(
            label,
            style: TextStyle(
              color: active ? text : sub,
              fontSize: 13.5,
              fontWeight: active ? FontWeight.w600 : FontWeight.w500,
            ),
          ),
        ),
        if (active)
          BabifixRingLoader.mono(size: 16, color: color),
      ],
    );
  }

  Widget _buildSuccessScreen(Color bg, Color text, Color sub) {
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
                      gradient: RadialGradient(
                        colors: [
                          BabifixDesign.ciGreen.withValues(alpha: 0.18),
                          Colors.transparent,
                        ],
                      ),
                    ),
                    child: const Icon(Icons.check_circle_rounded,
                        size: 72, color: BabifixDesign.ciGreen),
                  ),
                ),
              ),
              const SizedBox(height: 28),
              Text(
                (_quote != null && _quote!.isMobile && _quote!.acompteValide)
                    ? 'Solde payé !'
                    : 'Acompte payé !',
                textAlign: TextAlign.center,
                style: TextStyle(
                    fontSize: 28,
                    fontWeight: FontWeight.w900,
                    color: text),
              ),
              const SizedBox(height: 12),
              Text(
                (_quote != null && _quote!.isMobile && _quote!.acompteValide)
                    ? 'Le paiement a bien été reçu.\n'
                        'Confirmez les travaux pour libérer le paiement au prestataire.'
                    : 'Le paiement a bien été reçu.\n'
                        'Le prestataire peut maintenant démarrer les travaux.',
                textAlign: TextAlign.center,
                style: TextStyle(color: sub, height: 1.55, fontSize: 15),
              ),
              if (widget.reservationReference.isNotEmpty) ...[
                const SizedBox(height: 16),
                Container(
                  padding: const EdgeInsets.symmetric(
                      horizontal: 16, vertical: 10),
                  decoration: BoxDecoration(
                    color: BabifixDesign.cyan.withValues(alpha: 0.08),
                    borderRadius: BorderRadius.circular(14),
                    border: Border.all(
                        color: BabifixDesign.cyan.withValues(alpha: 0.25)),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(Icons.receipt_long_rounded,
                          size: 16, color: BabifixDesign.cyan),
                      const SizedBox(width: 8),
                      Text(
                        'Réservation N° ${widget.reservationReference}',
                        style: TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w800,
                            letterSpacing: 0.3,
                            color: BabifixDesign.cyan),
                      ),
                    ],
                  ),
                ),
              ],
              const SizedBox(height: 14),
              Container(
                padding: const EdgeInsets.symmetric(
                    horizontal: 16, vertical: 10),
                decoration: BoxDecoration(
                  color: BabifixDesign.ciGreen.withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(14),
                  border: Border.all(
                      color: BabifixDesign.ciGreen.withValues(alpha: 0.25)),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(Icons.lock_rounded,
                        size: 16, color: BabifixDesign.ciGreen),
                    const SizedBox(width: 8),
                    Text(
                      'Fonds sécurisés · Escrow BABIFIX',
                      style: TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w700,
                          color: BabifixDesign.ciGreen),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 40),
              BabifixButton(
                label: 'Terminé',
                icon: Icons.check_circle_outline_rounded,
                backgroundColor: BabifixDesign.ciGreen,
                foregroundColor: BabifixDesign.navy,
                width: double.infinity,
                height: 54,
                onPressed: () => Navigator.of(context).pop(true),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
