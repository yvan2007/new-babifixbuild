import 'dart:async';

import 'package:flutter/material.dart';

import '../../babifix_design_system.dart';
import '../../services/lot2b_client_api.dart';
import '../../shared/widgets/babifix_snackbar.dart';

/// Panneau Lot 2B integre au flow de reservation :
/// - Mode Haute Securite Diaspora (7 verrous, 0 Cash force, 72h sequestre)
/// - Mode Tiers sur place / Maison vide + Code Gardien d'immeuble
class BookingLot2bSecurityCard extends StatelessWidget {
  const BookingLot2bSecurityCard({
    super.key,
    required this.isRemoteOwner,
    required this.accessMode,
    required this.onsiteNameController,
    required this.onsitePhoneController,
    required this.affiliateCodeController,
    required this.onRemoteOwnerChanged,
    required this.onAccessModeChanged,
  });

  final bool isRemoteOwner;
  final String accessMode;
  final TextEditingController onsiteNameController;
  final TextEditingController onsitePhoneController;
  final TextEditingController affiliateCodeController;
  final ValueChanged<bool> onRemoteOwnerChanged;
  final ValueChanged<String> onAccessModeChanged;

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final cardBg = isLight ? Colors.white : BabifixDesign.navySurface;
    final border = isLight ? BabifixDesign.borderLight : BabifixDesign.borderDark;
    final fg = isLight ? BabifixDesign.textStrongLight : BabifixDesign.textStrongDark;
    final muted = isLight ? BabifixDesign.textMutedLight : BabifixDesign.textMutedDark;

    return Material(
      color: cardBg,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(color: isRemoteOwner ? BabifixDesign.ciBlue : border),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
          SwitchListTile(
            contentPadding: EdgeInsets.zero,
            value: isRemoteOwner,
            onChanged: onRemoteOwnerChanged,
            title: Text(
              'Mode Haute Securite Diaspora / A distance',
              style: TextStyle(fontSize: 13.5, fontWeight: FontWeight.w800, color: fg),
            ),
            subtitle: Text(
              'Artisans elites avec casier judiciaire, 0 especes, video 360 Avant/Apres et sequestre 72h.',
              style: TextStyle(fontSize: 11.5, color: muted),
            ),
          ),
          const Divider(height: 16),
          Text(
            'Accueil sur place ou code Gardien (optionnel)',
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w700, color: fg),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 6,
            children: [
              ChoiceChip(
                label: const Text('Moi-meme'),
                selected: accessMode.isEmpty,
                onSelected: (_) => onAccessModeChanged(''),
              ),
              ChoiceChip(
                label: const Text('Tiers sur place (PIN)'),
                selected: accessMode == 'ONSITE_PROXY',
                onSelected: (_) => onAccessModeChanged('ONSITE_PROXY'),
              ),
              ChoiceChip(
                label: const Text('Maison vide (cles)'),
                selected: accessMode == 'EMPTY_KEY_HANDOVER',
                onSelected: (_) => onAccessModeChanged('EMPTY_KEY_HANDOVER'),
              ),
            ],
          ),
          if (accessMode.isNotEmpty) ...[
            const SizedBox(height: 10),
            TextField(
              controller: onsiteNameController,
              decoration: const InputDecoration(
                labelText: 'Nom du tiers / gardien / parent',
                border: OutlineInputBorder(),
                isDense: true,
              ),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: onsitePhoneController,
              keyboardType: TextInputType.phone,
              decoration: const InputDecoration(
                labelText: 'Telephone WhatsApp / SMS (recoit le PIN 4 chiffres)',
                border: OutlineInputBorder(),
                isDense: true,
              ),
            ),
          ],
          const SizedBox(height: 10),
          TextField(
            controller: affiliateCodeController,
            textCapitalization: TextCapitalization.characters,
            decoration: const InputDecoration(
              labelText: 'Code Gardien / Concierge (ex: KOFFI01 pour -1 000 FCFA)',
              border: OutlineInputBorder(),
              isDense: true,
            ),
          ),
          ],
        ),
      ),
    );
  }
}

/// Bouton SOS 3 secondes cote Client pour interventions IN_PROGRESS.
class ClientSosPanicHoldButton extends StatefulWidget {
  const ClientSosPanicHoldButton({
    super.key,
    required this.reservationReference,
  });

  final String reservationReference;

  @override
  State<ClientSosPanicHoldButton> createState() => _ClientSosPanicHoldButtonState();
}

class _ClientSosPanicHoldButtonState extends State<ClientSosPanicHoldButton> {
  Timer? _timer;
  double _progress = 0.0;
  bool _sent = false;
  bool _sending = false;

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  void _startHold() {
    if (_sent || _sending) return;
    _timer?.cancel();
    var elapsed = 0;
    setState(() => _progress = 0.02);
    _timer = Timer.periodic(const Duration(milliseconds: 50), (t) {
      elapsed += 50;
      if (!mounted) {
        t.cancel();
        return;
      }
      setState(() => _progress = (elapsed / 3000).clamp(0.0, 1.0));
      if (elapsed >= 3000) {
        t.cancel();
        _fire();
      }
    });
  }

  void _cancelHold() {
    if (_progress >= 1.0 || _sending) return;
    _timer?.cancel();
    if (mounted && _progress > 0) setState(() => _progress = 0.0);
  }

  Future<void> _fire() async {
    setState(() => _sending = true);
    try {
      await Lot2bClientApi.triggerSosPanic(widget.reservationReference);
      if (!mounted) return;
      setState(() {
        _sending = false;
        _sent = true;
        _progress = 1.0;
      });
      showBabifixToast(
        context,
        type: BabifixToastType.error,
        title: 'SOS declenche',
        message: 'Centre Ops BABIFIX et contact d\'urgence alertes.',
      );
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _sending = false;
        _progress = 0.0;
      });
      showBabifixToast(context, type: BabifixToastType.error, message: '$e');
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final fg = isLight ? const Color(0xFF991B1B) : const Color(0xFFFCA5A5);
    final bg = isLight ? const Color(0xFFFFF1F2) : const Color(0xFF2D0A10);
    return GestureDetector(
      onLongPressStart: (_) => _startHold(),
      onLongPressEnd: (_) => _cancelHold(),
      onTapDown: (_) => _startHold(),
      onTapUp: (_) => _cancelHold(),
      onTapCancel: _cancelHold,
      child: Container(
        width: double.infinity,
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: fg.withValues(alpha: 0.45)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.shield_outlined, color: fg, size: 18),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    _sent ? 'Alerte SOS transmise' : 'Bouton urgence securite (maintenir 3s)',
                    style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w800, color: fg),
                  ),
                ),
              ],
            ),
            if (_progress > 0 && !_sent) ...[
              const SizedBox(height: 6),
              LinearProgressIndicator(value: _progress, minHeight: 4, valueColor: AlwaysStoppedAnimation(fg)),
            ],
          ],
        ),
      ),
    );
  }
}

/// Champ d'application d'un avoir WalletVoucher strictement sur Ligne B (Main-d'oeuvre).
class ClientVoucherApplyCard extends StatefulWidget {
  const ClientVoucherApplyCard({
    super.key,
    required this.reservationReference,
    this.onApplied,
  });

  final String reservationReference;
  final VoidCallback? onApplied;

  @override
  State<ClientVoucherApplyCard> createState() => _ClientVoucherApplyCardState();
}

class _ClientVoucherApplyCardState extends State<ClientVoucherApplyCard> {
  final _ctrl = TextEditingController();
  bool _busy = false;
  String? _statusMsg;

  @override
  void dispose() {
    _ctrl.dispose();
    super.dispose();
  }

  Future<void> _apply() async {
    if (_ctrl.text.trim().isEmpty) return;
    setState(() {
      _busy = true;
      _statusMsg = null;
    });
    try {
      final res = await Lot2bClientApi.applyVoucher(
        widget.reservationReference,
        code: _ctrl.text.trim(),
      );
      final disc = (res['discount_fcfa'] as num?)?.toInt() ?? 0;
      if (!mounted) return;
      setState(() => _statusMsg = 'Avoir applique : -$disc FCFA sur la main-d\'oeuvre.');
      widget.onApplied?.call();
    } catch (e) {
      if (mounted) {
        showBabifixToast(context, type: BabifixToastType.error, message: '$e');
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final bg = isLight ? const Color(0xFFF8FAFC) : BabifixDesign.navySurface;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: isLight ? const Color(0xFFE2E8F0) : BabifixDesign.borderDark),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Avoir commercial ou code promo (Ligne B uniquement)',
            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 8),
          Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _ctrl,
                  textCapitalization: TextCapitalization.characters,
                  decoration: const InputDecoration(
                    hintText: 'Ex: AVOIR-9F2A1C',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              FilledButton(
                onPressed: _busy ? null : _apply,
                style: FilledButton.styleFrom(backgroundColor: BabifixDesign.ciBlue),
                child: Text(_busy ? '...' : 'Appliquer'),
              ),
            ],
          ),
          if (_statusMsg != null) ...[
            const SizedBox(height: 6),
            Text(
              _statusMsg!,
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: Color(0xFF15803D)),
            ),
          ],
        ],
      ),
    );
  }
}

/// Carnet de Sante Logement & Packs Saisonniers / Pack Veille Diaspora.
class ClientPropertyHealthAndPacksCard extends StatefulWidget {
  const ClientPropertyHealthAndPacksCard({
    super.key,
    this.onQuickBook,
  });

  final void Function(String label)? onQuickBook;

  @override
  State<ClientPropertyHealthAndPacksCard> createState() =>
      _ClientPropertyHealthAndPacksCardState();
}

class _ClientPropertyHealthAndPacksCardState
    extends State<ClientPropertyHealthAndPacksCard> {
  List<Map<String, dynamic>> _equipments = [];
  List<Map<String, dynamic>> _bundles = [];
  List<Map<String, dynamic>> _subs = [];
  List<Map<String, dynamic>> _watches = [];
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _loadAll();
  }

  Future<void> _loadAll() async {
    try {
      final h = await Lot2bClientApi.fetchPropertyHealth();
      final b = await Lot2bClientApi.fetchSeasonalBundles();
      final w = await Lot2bClientApi.fetchDiasporaWatch();
      if (!mounted) return;
      setState(() {
        _equipments = (h['equipments'] as List? ?? []).whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
        _bundles = (b['bundles'] as List? ?? []).whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
        _subs = (b['subscriptions'] as List? ?? []).whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
        _watches = (w['subscriptions'] as List? ?? []).whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList();
        _loading = false;
      });
    } catch (_) {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final bg = isLight ? Colors.white : BabifixDesign.navySurface;
    final border = isLight ? BabifixDesign.borderLight : BabifixDesign.borderDark;

    if (_loading) {
      return const Padding(
        padding: EdgeInsets.all(12),
        child: Center(child: CircularProgressIndicator(strokeWidth: 2)),
      );
    }

    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Carnet de Sante Logement & Packs Prepayes',
            style: TextStyle(fontSize: 14, fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 8),
          if (_equipments.isEmpty)
            const Text(
              'Vos appareils entretenus apparaitront ici avec rappel preventif M+4/M+6.',
              style: TextStyle(fontSize: 12, color: Color(0xFF64748B)),
            )
          else
            ..._equipments.take(4).map(
              (eq) => Padding(
                padding: const EdgeInsets.only(bottom: 6),
                child: Row(
                  children: [
                    const Icon(Icons.home_repair_service_outlined, size: 16),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        '${eq['equipment_label'] ?? 'Equipement'} · ${eq['address_label'] ?? ''}',
                        style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600),
                      ),
                    ),
                    TextButton(
                      onPressed: () => widget.onQuickBook?.call('${eq['equipment_label'] ?? ''}'),
                      child: const Text('Controler'),
                    ),
                  ],
                ),
              ),
            ),
          if (_subs.isNotEmpty) ...[
            const Divider(height: 16),
            ..._subs.map(
              (s) => Text(
                'Pack actif : ${s['bundle_title']} (${s['remaining_coupons']} coupons, Mar-Jeu 09h-15h)',
                style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: Color(0xFF0369A1)),
              ),
            ),
          ] else if (_bundles.isNotEmpty) ...[
            const Divider(height: 16),
            Text(
              'Offre saisonniere : ${_bundles.first['title']} (${(_bundles.first['price_fcfa'] as num?)?.toInt() ?? 0} FCFA)',
              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
            ),
          ],
          if (_watches.isNotEmpty) ...[
            const Divider(height: 16),
            ..._watches.map(
              (w) => Text(
                'Veille Diaspora : ${w['property_label']} (${w['cadence']})',
                style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700),
              ),
            ),
          ],
        ],
      ),
    );
  }
}
