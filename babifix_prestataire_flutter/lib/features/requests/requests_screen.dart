import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../shared/error_utils.dart';
import '../../shared/services/babifix_remote_config.dart';
import '../../shared/services/haptics_service.dart';
import '../../shared/services/offline_mission_queue.dart';

import '../../babifix_api_config.dart';
import '../../babifix_design_system.dart';
import '../../babifix_money.dart';
import '../../shared/auth_utils.dart';
import '../../shared/widgets/babifix_page_route.dart';
import '../../shared/widgets/babifix_skeleton.dart';
import '../../shared/widgets/babifix_slide_to_confirm.dart';
import '../../shared/widgets/babifix_prestation_timer.dart';
import '../../shared/widgets/payment_method_logo.dart';
import '../../shared/widgets/babifix_voice_note.dart';
import '../../shared/widgets/inline_problem_video_player.dart';
import '../../services/babifix_api.dart' show MediaApi, DevisApi;
import '../../services/lot2a_api.dart';
import '../dashboard/floating_nav_bar.dart'
    show babifixReservationsTick, babifixOpenReservationRef, babifixNewRequestsCount;
import 'devis_kanban_editor_screen.dart';
import 'lot2a_pro_widgets.dart';
import 'rate_client_screen.dart';
import 'request_detail_screen.dart';
import '../../shared/widgets/babifix_ring_loader.dart';
import '../../shared/widgets/babifix_snackbar.dart';

class RequestsScreen extends StatefulWidget {
  const RequestsScreen({super.key, required this.onBack});

  final VoidCallback onBack;

  @override
  State<RequestsScreen> createState() => _RequestsScreenState();
}

class _RequestsScreenState extends State<RequestsScreen> {
  bool loading = false;
  String? authToken;
  late List<_RequestItem> items;
  final TextEditingController _searchCtrl = TextEditingController();
  String _searchQuery = '';
  String? _selectedBucket;
  bool _expandCompleted = false;
  bool _expandRefused = false;
  bool _urgentOnline = false;
  List<String> _dynamicKanbanCols = const [];
  final Set<String> _expandedRefs = <String>{};
  final Set<String> _decidingRefs = <String>{};

  @override
  void initState() {
    super.initState();
    items = <_RequestItem>[];
    _initSession();
    _loadKanbanConfig();
    // Rafraichissement pilote par WebSocket + polling central (main.dart) via
    // babifixReservationsTick : evite le double polling simultane.
    babifixReservationsTick.addListener(_onReservationsTick);
    // Ouverture DIRECTE d'une reservation apres un tap sur une notification
    // (la reference est posee par main.dart).
    babifixOpenReservationRef.addListener(_onOpenReservationRef);
    // Cas ou la reference a ete posee AVANT que cet ecran ne s'ouvre.
    WidgetsBinding.instance
        .addPostFrameCallback((_) => _onOpenReservationRef());
  }

  void _onReservationsTick() {
    if (mounted && !loading) _loadRequests(silent: true);
  }

  Future<void> _loadKanbanConfig() async {
    try {
      final cfg = await Lot2aProApi.fetchKanbanConfig();
      final spec = cfg['spec'];
      if (spec is Map && mounted) {
        final cols = (spec['columns'] as List? ?? []).map((e) => '$e').toList();
        setState(() => _dynamicKanbanCols = cols);
      }
      final cal = await Lot2aProApi.fetchCalendar(view: 'day');
      if (mounted) {
        setState(() => _urgentOnline = cal['is_urgent_online'] == true);
      }
    } catch (_) {}
  }

  /// Ouvre le détail de la réservation dont la référence a été demandée via une
  /// notification. Si la liste n'est pas encore chargée, on la recharge d'abord.
  Future<void> _onOpenReservationRef() async {
    final ref = babifixOpenReservationRef.value;
    if (ref == null || ref.isEmpty || !mounted) return;
    _RequestItem? found;
    for (final it in items) {
      if (it.reference == ref) {
        found = it;
        break;
      }
    }
    if (found == null) {
      // Pas encore dans la liste → on recharge puis on réessaie.
      await _loadRequests(silent: true);
      if (!mounted) return;
      for (final it in items) {
        if (it.reference == ref) {
          found = it;
          break;
        }
      }
    }
    if (found != null && mounted) {
      babifixOpenReservationRef.value = null; // consommé
      _openRequestDetail(found);
    }
  }

  @override
  void dispose() {
    babifixReservationsTick.removeListener(_onReservationsTick);
    babifixOpenReservationRef.removeListener(_onOpenReservationRef);
    _searchCtrl.dispose();
    super.dispose();
  }

  List<_RequestItem> get _filteredItems {
    if (_searchQuery.isEmpty && _selectedBucket == null) return items;
    return items.where((item) {
      final matchesSearch = _searchQuery.isEmpty ||
          item.client.toLowerCase().contains(_searchQuery.toLowerCase()) ||
          item.service.toLowerCase().contains(_searchQuery.toLowerCase()) ||
          item.reference.toLowerCase().contains(_searchQuery.toLowerCase()) ||
          item.description.toLowerCase().contains(_searchQuery.toLowerCase());
      final matchesBucket =
          _selectedBucket == null ||
          (_selectedBucket == 'devis'
              ? (item.status == 'devis_pending' || item.status == 'devis_sent')
              : item.status == _selectedBucket);
      return matchesSearch && matchesBucket;
    }).toList();
  }

  /// True si la prestation est terminee cote travaux mais attend encore
  /// le reglement especes + la confirmation de reception par le prestataire.
  static bool isCashAwaitingConfirmation({
    required String apiStatus,
    required String paymentType,
    required String cashFlowStatus,
    bool soldeValide = false,
  }) {
    final t = apiStatus.trim();
    final isDone = t == 'Terminee' ||
        t == 'DONE' ||
        t.toLowerCase().contains('termin');
    if (!isDone) return false;
    if (paymentType.trim().toUpperCase() != 'ESPECES') return false;
    if (soldeValide) return false;
    return cashFlowStatus.trim().toLowerCase() != 'validated';
  }

  /// Aligne UML / API : nouveau flow devis
  /// pending (DEMANDE_ENVOYEE), devis_pending (DEVIS_EN_COURS), devis_sent (DEVIS_ENVOYE),
  /// active (DEVIS_ACCEPTE, INTERVENTION_EN_COURS, Confirmee, En cours, Terminee especes non confirmees),
  /// completed, refused.
  static String _bucketFromApi(
    String raw, {
    String paymentType = '',
    String cashFlowStatus = '',
    bool soldeValide = false,
  }) {
    final t = raw.trim();
    if (t == 'Annulee' || t.toLowerCase().contains('annul')) return 'refused';
    // « En attente client » = travaux termines, en attente de confirmation du
    // client. Doit rester dans le flux actif (PAS dans les nouvelles demandes).
    if (t == 'En attente client') return 'active';
    if (t == 'En attente' || t.toLowerCase().contains('attente')) {
      return 'pending';
    }
    if (isCashAwaitingConfirmation(
      apiStatus: t,
      paymentType: paymentType,
      cashFlowStatus: cashFlowStatus,
      soldeValide: soldeValide,
    )) {
      // Tant que le prestataire n'a pas confirme la reception des especes,
      // la carte reste dans « En cours » et NE bascule PAS dans l'historique replie.
      return 'active';
    }
    if (t == 'Terminee' || t.toLowerCase().contains('termin')) {
      return 'completed';
    }
    if (t == 'DEMANDE_ENVOYEE') return 'pending';
    if (t == 'DEVIS_EN_COURS' || t == 'VISITE_DIAGNOSTIC') return 'devis_pending';
    if (t == 'DEVIS_ENVOYE') return 'devis_sent';
    return 'active';
  }

  static String _labelStatut(String apiStatus) {
    switch (apiStatus) {
      case 'Confirmee':
        return 'Confirm\u00e9e';
      case 'Terminee':
        return 'Termin\u00e9e';
      case 'Annulee':
        return 'Annul\u00e9e';
      case 'En cours':
        return 'En cours';
      case 'DEMANDE_ENVOYEE':
        return 'Demande envoy\u00e9e';
      case 'VISITE_DIAGNOSTIC':
        return 'Visite demand\u00e9e';
      case 'DEVIS_EN_COURS':
        return 'Devis en cours';
      case 'DEVIS_ENVOYE':
        return 'Devis envoy\u00e9';
      case 'DEVIS_ACCEPTE':
        return 'Devis accept\u00e9';
      case 'INTERVENTION_EN_COURS':
        return 'Intervention en cours';
      default:
        return apiStatus;
    }
  }

  bool _canConfirmCash(_RequestItem it) {
    // HANDSHAKE : le presta confirme « j'ai reçu » SEULEMENT après que le client
    // a déclaré « j'ai remis » (cash_flow_status passe à pending_prestataire).
    return it.paymentType == 'ESPECES' &&
        it.cashFlowStatus == 'pending_prestataire' &&
        (it.apiStatus == 'Terminee' || it.apiStatus == 'DONE');
  }

  @override
  Widget build(BuildContext context) {
    final pending = items.where((e) => e.status == 'pending').toList();
    final devisPending = items
        .where((e) => e.status == 'devis_pending')
        .toList();
    final devisSent = items.where((e) => e.status == 'devis_sent').toList();
    final active = items.where((e) => e.status == 'active').toList();
    final completed = items.where((e) => e.status == 'completed').toList();
    final refused = items.where((e) => e.status == 'refused').toList();

    final total = items.length;
    final col0Label = _dynamicKanbanCols.isNotEmpty ? _dynamicKanbanCols[0] : 'Nouveau';
    final col1Label = _dynamicKanbanCols.length > 1 ? _dynamicKanbanCols[1] : 'Devis';
    final col2Label = _dynamicKanbanCols.length > 2 ? _dynamicKanbanCols[2] : 'En cours';
    final col3Label = _dynamicKanbanCols.isNotEmpty ? _dynamicKanbanCols.last : 'Terminé';
    final steps = [
      _KanbanStep(
        label: col0Label,
        count: pending.length,
        icon: Icons.notifications_active_rounded,
        color: pending.isNotEmpty ? const Color(0xFF38BDF8) : const Color(0xFF475569),
        bucket: 'pending',
      ),
      _KanbanStep(
        label: col1Label,
        count: devisPending.length + devisSent.length,
        icon: Icons.request_quote_rounded,
        color: (devisPending.isNotEmpty || devisSent.isNotEmpty) ? const Color(0xFF60A5FA) : const Color(0xFF475569),
        bucket: 'devis',
      ),
      _KanbanStep(
        label: col2Label,
        count: active.length,
        icon: Icons.build_rounded,
        color: active.isNotEmpty ? const Color(0xFF7C3AED) : const Color(0xFF475569),
        bucket: 'active',
      ),
      _KanbanStep(
        label: col3Label,
        count: completed.length,
        icon: Icons.task_alt_rounded,
        color: completed.isNotEmpty ? const Color(0xFF22C55E) : const Color(0xFF475569),
        bucket: 'completed',
      ),
    ];

    final isLight = Theme.of(context).brightness == Brightness.light;
    final pageBg = Theme.of(context).scaffoldBackgroundColor;
    final titleColor = isLight ? const Color(0xFF0F172A) : Colors.white;
    final subColor = isLight ? const Color(0xFF475569) : const Color(0xFF64748B);

    return Scaffold(
      backgroundColor: pageBg,
      body: loading
          ? _buildShimmer()
          : RefreshIndicator(
              onRefresh: _loadRequests,
              color: const Color(0xFF38BDF8),
              child: CustomScrollView(
                physics: const AlwaysScrollableScrollPhysics(),
                slivers: [
          SliverAppBar(
            backgroundColor: pageBg,
            elevation: 0,
            surfaceTintColor: Colors.transparent,
            leading: IconButton(
              onPressed: widget.onBack,
              icon: Icon(Icons.arrow_back, color: titleColor),
            ),
            title: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  'Demandes',
                  style: TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.w800,
                    color: titleColor,
                  ),
                ),
                const SizedBox(width: 10),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                  decoration: BoxDecoration(
                    color: const Color(0xFF38BDF8).withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(6),
                  ),
                  child: Text(
                    '$total mission${total > 1 ? "s" : ""}',
                    style: TextStyle(
                      fontSize: 10,
                      fontWeight: FontWeight.w700,
                      color: isLight ? const Color(0xFF0284C7) : const Color(0xFF38BDF8),
                    ),
                  ),
                ),
              ],
            ),
            centerTitle: true,
          ),
          SliverToBoxAdapter(
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 4, 16, 2),
              child: SwitchListTile.adaptive(
                contentPadding: const EdgeInsets.symmetric(horizontal: 12),
                dense: true,
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                tileColor: _urgentOnline
                    ? const Color(0xFF22C55E).withValues(alpha: 0.12)
                    : Colors.transparent,
                value: _urgentOnline,
                title: const Text(
                  'Disponible en Urgence (< 2h)',
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w800),
                ),
                onChanged: (v) async {
                  setState(() => _urgentOnline = v);
                  try {
                    final okVal = await Lot2aProApi.toggleUrgentOnline(v);
                    if (mounted) setState(() => _urgentOnline = okVal);
                  } catch (_) {}
                },
              ),
            ),
          ),
          const SliverToBoxAdapter(child: ProWarrantyClaimsBanner()),
          SliverToBoxAdapter(
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
              child: Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  for (int i = 0; i < steps.length; i++) ...[
                    Expanded(
                      child: GestureDetector(
                        onTap: () {
                          setState(() {
                            _selectedBucket = _selectedBucket == steps[i].bucket
                                ? null
                                : steps[i].bucket;
                          });
                        },
                        child: Column(
                          children: [
                            Container(
                              width: 40,
                              height: 40,
                              decoration: BoxDecoration(
                                color: steps[i].color.withValues(alpha: 0.1),
                                shape: BoxShape.circle,
                                border: Border.all(
                                  color: steps[i].color.withValues(alpha: steps[i].count > 0 ? 0.5 : 0.15),
                                  width: steps[i].count > 0 ? 2 : 1,
                                ),
                              ),
                              child: Icon(
                                steps[i].icon,
                                size: 18,
                                color: steps[i].color,
                              ),
                            ),
                            const SizedBox(height: 6),
                            Text(
                              '${steps[i].count}',
                              style: TextStyle(
                                fontSize: 15,
                                fontWeight: FontWeight.w800,
                                color: steps[i].color,
                              ),
                            ),
                            const SizedBox(height: 2),
                            Text(
                              steps[i].label,
                              style: TextStyle(
                                fontSize: 9,
                                fontWeight: FontWeight.w600,
                                color: steps[i].count > 0
                                    ? (isLight ? const Color(0xFF0F172A) : Colors.white.withValues(alpha: 0.6))
                                    : subColor,
                              ),
                            ),
                            if (_selectedBucket == steps[i].bucket)
                              Container(
                                height: 3,
                                margin: const EdgeInsets.only(top: 4),
                                decoration: BoxDecoration(
                                  color: steps[i].color,
                                  borderRadius: BorderRadius.circular(2),
                                ),
                              ),
                          ],
                        ),
                      ),
                    ),
                    if (i < steps.length - 1)
                      Expanded(
                        flex: 1,
                        child: Container(
                          height: 2,
                          margin: const EdgeInsets.symmetric(horizontal: 4),
                          decoration: BoxDecoration(
                            gradient: LinearGradient(
                              colors: [
                                steps[i].color.withValues(alpha: 0.3),
                                steps[i + 1].color.withValues(alpha: 0.3),
                              ],
                            ),
                            borderRadius: BorderRadius.circular(1),
                          ),
                        ),
                      ),
                  ],
                ],
              ),
            ),
          ),
          // Search bar
          SliverToBoxAdapter(
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
              child: TextField(
                controller: _searchCtrl,
                onChanged: (v) => setState(() => _searchQuery = v),
                style: TextStyle(color: titleColor, fontSize: 14),
                decoration: InputDecoration(
                  hintText: 'Rechercher client, service, reference…',
                  hintStyle: TextStyle(color: subColor.withValues(alpha: 0.8)),
                  prefixIcon: Icon(
                    Icons.search_rounded,
                    color: isLight ? BabifixDesign.iconOnLight : BabifixDesign.iconOnDark,
                    size: 20,
                  ),
                  suffixIcon: _searchQuery.isNotEmpty
                      ? IconButton(
                          icon: Icon(Icons.clear_rounded, color: subColor, size: 18),
                          onPressed: () {
                            _searchCtrl.clear();
                            setState(() => _searchQuery = '');
                          },
                        )
                      : null,
                  filled: true,
                  fillColor: isLight ? Colors.white : const Color(0xFF151D2E),
                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(14)),
                  enabledBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(14),
                    borderSide: BorderSide(color: BabifixDesign.cyan.withValues(alpha: isLight ? 0.45 : 0.25)),
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(14),
                    borderSide: const BorderSide(color: BabifixDesign.cyan, width: 1.5),
                  ),
                  contentPadding: const EdgeInsets.symmetric(vertical: 12),
                ),
              ),
            ),
          ),
                SliverPadding(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 120),
                  sliver: SliverList(
                    delegate: SliverChildListDelegate([
                      if (_filteredItems.isEmpty && (items.isNotEmpty))
                        Padding(
                          padding: const EdgeInsets.only(top: 40),
                          child: Center(
                            child: Text(
                              'Aucun résultat pour votre recherche.',
                              style: TextStyle(
                                fontSize: 14,
                                color: const Color(0xFF64748B),
                              ),
                            ),
                          ),
                        ),
                      if (_selectedBucket != null || _searchQuery.trim().isNotEmpty)
                        // Flat list when a bucket or global search query is active
                        ..._filteredItems.map((item) => _buildCardTappable(item)),
                      if (_selectedBucket == null && _searchQuery.trim().isEmpty)
                        // Full grouped view when no filter
                        ...[
                          if (pending.isNotEmpty) ...[
                            _buildKanbanSectionHeader(
                              title: 'Nouvelles demandes',
                              subtitle: 'Accepter ou refuser la demande',
                              count: pending.length,
                              color: const Color(0xFF38BDF8),
                              icon: Icons.notifications_active_rounded,
                              accentGradient: const LinearGradient(
                                colors: [Color(0xFF38BDF8), Color(0xFF0EA5E9)],
                              ),
                            ),
                            ...pending.map((item) => _buildCardTappable(item)),
                          ],
                          if (devisPending.isNotEmpty || devisSent.isNotEmpty) ...[
                            _buildKanbanSectionHeader(
                              title: 'Devis',
                              subtitle: devisPending.isNotEmpty && devisSent.isNotEmpty
                                  ? '${devisPending.length} à faire  •  ${devisSent.length} envoyés'
                                  : devisPending.isNotEmpty
                                      ? 'Devis à rédiger'
                                      : 'Devis envoyés en attente',
                              count: devisPending.length + devisSent.length,
                              color: const Color(0xFF60A5FA),
                              icon: Icons.request_quote_rounded,
                              accentGradient: const LinearGradient(
                                colors: [Color(0xFF60A5FA), Color(0xFF3B82F6)],
                              ),
                            ),
                            ...devisPending.map((item) => _buildCardTappable(item)),
                            ...devisSent.map((item) => _buildCardTappable(item)),
                          ],
                          if (active.isNotEmpty) ...[
                            _buildKanbanSectionHeader(
                              title: 'En cours',
                              subtitle: 'Interventions actives',
                              count: active.length,
                              color: const Color(0xFF7C3AED),
                              icon: Icons.build_rounded,
                              accentGradient: const LinearGradient(
                                colors: [Color(0xFF7C3AED), Color(0xFF7C3AED)],
                              ),
                            ),
                            ...active.map((item) => _buildCardTappable(item)),
                          ],
                          if (completed.isNotEmpty) ...[
                            InkWell(
                              onTap: () => setState(
                                () => _expandCompleted = !_expandCompleted,
                              ),
                              borderRadius: BorderRadius.circular(14),
                              child: _buildKanbanSectionHeader(
                                title: 'Historique · Terminées',
                                subtitle: _expandCompleted
                                    ? 'Appuyez pour replier'
                                    : 'Appuyez pour dérouler (${completed.length})',
                                count: completed.length,
                                color: const Color(0xFF22C55E),
                                icon: Icons.task_alt_rounded,
                                accentGradient: const LinearGradient(
                                  colors: [Color(0xFF22C55E), Color(0xFF16A34A)],
                                ),
                                expandIcon: _expandCompleted
                                    ? Icons.expand_less_rounded
                                    : Icons.expand_more_rounded,
                              ),
                            ),
                            if (_expandCompleted || _searchQuery.isNotEmpty)
                              ...completed.map((item) => _buildCardTappable(item)),
                          ],
                          if (refused.isNotEmpty) ...[
                            InkWell(
                              onTap: () => setState(
                                () => _expandRefused = !_expandRefused,
                              ),
                              borderRadius: BorderRadius.circular(14),
                              child: _buildKanbanSectionHeader(
                                title: 'Refusées / Annulées',
                                subtitle: _expandRefused
                                    ? 'Appuyez pour replier'
                                    : 'Appuyez pour dérouler (${refused.length})',
                                count: refused.length,
                                color: const Color(0xFFEF4444),
                                icon: Icons.cancel_rounded,
                                accentGradient: const LinearGradient(
                                  colors: [Color(0xFFEF4444), Color(0xFFDC2626)],
                                ),
                                muted: true,
                                expandIcon: _expandRefused
                                    ? Icons.expand_less_rounded
                                    : Icons.expand_more_rounded,
                              ),
                            ),
                            if (_expandRefused || _searchQuery.isNotEmpty)
                              ...refused.map((item) => _buildCardTappable(item)),
                          ],
                          if (_filteredItems.isEmpty && items.isNotEmpty)
                            Padding(
                              padding: const EdgeInsets.only(top: 40),
                              child: Center(
                                child: Text(
                                  'Aucun résultat pour votre recherche.',
                                  style: TextStyle(
                                    fontSize: 14,
                                    color: const Color(0xFF64748B),
                                  ),
                                ),
                              ),
                            ),
                        ],
                      // Empty state quand tout est vide
                      if (items.isEmpty)
                        Padding(
                          padding: const EdgeInsets.only(top: 60),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Container(
                                width: 80,
                                height: 80,
                                decoration: BoxDecoration(
                                  color: BabifixDesign.cyan.withValues(alpha: 0.1),
                                  shape: BoxShape.circle,
                                ),
                                child: Icon(
                                  Icons.assignment_outlined,
                                  size: 40,
                                  color: BabifixDesign.iconOnDark,
                                ),
                              ),
                              const SizedBox(height: 20),
                              Text(
                                'Aucune mission',
                                style: TextStyle(
                                  fontSize: 18,
                                  fontWeight: FontWeight.w800,
                                  color: titleColor,
                                ),
                              ),
                              const SizedBox(height: 8),
                              Text(
                                'Vos demandes de clients apparaîtront ici.',
                                textAlign: TextAlign.center,
                                style: TextStyle(
                                  fontSize: 14,
                                  color: subColor,
                                  height: 1.4,
                                ),
                              ),
                            ],
                          ),
                        ),
                    ]),
                  ),
                ),
              ],
            ),
          ),
    );
  }

  Widget _buildKanbanSectionHeader({
    required String title,
    required String subtitle,
    required int count,
    required Color color,
    required IconData icon,
    required Gradient accentGradient,
    bool muted = false,
    IconData? expandIcon,
  }) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final titleCol = isLight ? const Color(0xFF0F172A) : Colors.white;
    final subCol = isLight ? const Color(0xFF475569) : Colors.white.withValues(alpha: 0.5);
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [
            color.withValues(alpha: muted ? 0.05 : 0.10),
            color.withValues(alpha: muted ? 0.02 : 0.04),
          ],
        ),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(
          color: color.withValues(alpha: muted ? 0.1 : 0.25),
          width: 1,
        ),
      ),
      child: Row(
        children: [
          Container(
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              gradient: accentGradient,
              borderRadius: BorderRadius.circular(10),
            ),
            child: Icon(icon, size: 18, color: Colors.white),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.w800,
                    color: muted ? titleCol.withValues(alpha: 0.5) : titleCol,
                  ),
                ),
                Text(
                  subtitle,
                  style: TextStyle(
                    fontSize: 11,
                    color: muted ? subCol.withValues(alpha: 0.6) : subCol,
                  ),
                ),
              ],
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(
              gradient: accentGradient,
              borderRadius: BorderRadius.circular(10),
              boxShadow: muted
                  ? null
                  : [
                      BoxShadow(
                        color: color.withValues(alpha: 0.25),
                        blurRadius: 8,
                        offset: const Offset(0, 2),
                      ),
                    ],
            ),
            child: Text(
              '$count',
              style: TextStyle(
                fontSize: 14,
                fontWeight: FontWeight.w800,
                color: Colors.white,
              ),
            ),
          ),
          if (expandIcon != null) ...[
            const SizedBox(width: 8),
            Icon(expandIcon, size: 22, color: titleCol.withValues(alpha: 0.7)),
          ],
        ],
      ),
    );
  }

  Widget _buildShimmer() {
    return BabifixSkeletonScope(
      child: ListView.separated(
        padding: const EdgeInsets.all(16),
        itemCount: 5,
        separatorBuilder: (_, __) => const SizedBox(height: 12),
        itemBuilder: (_, __) => const BabifixSkeletonCard(),
      ),
    );
  }

  void _openRequestDetail(_RequestItem it) {
    Navigator.of(context).push<void>(
      babifixRoute(
        (_) => RequestDetailScreen(
          reference: it.reference,
          client: it.client,
          service: it.service,
          date: it.date,
          hour: it.hour,
          amount: formatFcfaFromString(it.amount),
          address: it.address,
          addressStreet: it.addressStreet,
          addressQuartier: it.addressQuartier,
          addressVille: it.addressVille,
          addressPays: it.addressPays,
          addressRepere: it.addressRepere,
          addressLat: it.addressLat,
          addressLon: it.addressLon,
          addressIsApproximate: it.addressIsApproximate,
          distanceKm: it.distanceKm,
          reponsesExigences: it.reponsesExigences,
          cautionMontant: it.cautionMontant,
          cautionPayee: it.cautionPayee,
          visiteEffectuee: it.visiteEffectuee,
          description: it.description,
          apiStatus: it.apiStatus,
          scheduledDate: it.scheduledDate,
          paymentType: it.paymentType,
          mobileMoneyOperator: it.mobileMoneyOperator,
          rating: it.rating,
          clientMessage: it.clientMessage,
          clientPhotos: it.clientPhotos,
          disponibilitesClient: it.disponibilitesClient,
          isUrgent: it.isUrgent,
          prixPropose: it.prixPropose,
          audioProbleme: it.audioProbleme,
          videoProbleme: it.videoProbleme,
          sosMode: it.sosMode,
          sosIsNight: it.sosIsNight,
          sosFeeFcfa: it.sosFeeFcfa,
          sosSector: it.sosSector,
          sosUnclaimed: it.sosUnclaimed,
          hardwarePickup: it.hardwarePickup,
        ),
      ),
    ).then((_) => _loadRequests());
  }

  Widget _buildCardTappable(_RequestItem it) {
    // RepaintBoundary : isole le repaint de CETTE carte (dégradé + ombre +
    // vignettes photo) du reste de la liste. Sans ça, Skia/Impeller peut
    // repeindre la totalité de la Sliver à chaque frame de scroll dès qu'une
    // seule image change de state (chargée, mise en cache…) — c'est ce genre
    // de repaint en cascade sur une liste à images qui produit l'écran noir
    // pendant le scroll.
    return RepaintBoundary(
      child: GestureDetector(
        onTap: () => _openRequestDetail(it),
        child: _buildCard(it),
      ),
    );
  }

  Widget _buildCard(_RequestItem it) {
    return _buildCardInner(it);
  }

  /// Message d'encouragement comparant la durée de CETTE prestation à la
  /// précédente terminée du prestataire. Null s'il n'y a pas d'historique.
  String? _encouragementFor(_RequestItem it) {
    final start = it.interventionStartedAt;
    final end = it.prestationTermineeAt;
    if (start == null || end == null) return null;
    final current = end.difference(start);
    if (current <= Duration.zero) return null;

    // Prestation terminée la plus récente AVANT celle-ci (avec chrono complet).
    Duration? prev;
    DateTime? prevEnd;
    for (final o in items) {
      if (identical(o, it)) continue;
      final s = o.interventionStartedAt;
      final e = o.prestationTermineeAt;
      if (s == null || e == null) continue;
      if (!e.isBefore(end)) continue; // seulement les antérieures
      final d = e.difference(s);
      if (d <= Duration.zero) continue;
      if (prevEnd == null || e.isAfter(prevEnd)) {
        prevEnd = e;
        prev = d;
      }
    }
    if (prev == null) return null;

    final deltaMin = (prev.inSeconds - current.inSeconds) ~/ 60;
    if (deltaMin >= 1) {
      return 'Excellent ! $deltaMin min de moins qu\'à votre dernière prestation.';
    }
    if (deltaMin <= -1) {
      return '${-deltaMin} min de plus qu\'à la dernière fois : chaque chantier est différent.';
    }
    return 'Rythme constant avec votre dernière prestation. 👌';
  }

  Widget _buildCardInner(_RequestItem it) {
    final tagText = _labelStatut(it.apiStatus);
    final hasClientMsg = it.clientMessage.isNotEmpty;
    final hasPhotos = it.clientPhotos.isNotEmpty;
    final isLight = Theme.of(context).brightness == Brightness.light;

    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: BabifixDesign.surfaceOf(context),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(
          color: it.sosMode
              ? const Color(0xFFC2410C)
              : it.isUrgent
                  ? const Color(0xFFEF4444)
                  : BabifixDesign.borderOf(context),
          width: (it.sosMode || it.isUrgent) ? 1.6 : 1,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // ── Bandeau SOS 24/7 / URGENT ─────────────────────────────────
          if (it.sosMode || it.isUrgent) ...[
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
              decoration: BoxDecoration(
                color: it.sosMode ? const Color(0xFFC2410C) : const Color(0xFFEF4444),
                borderRadius: BorderRadius.circular(8),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(
                    it.sosMode ? Icons.emergency_share_rounded : Icons.bolt_rounded,
                    color: Colors.white,
                    size: 15,
                  ),
                  const SizedBox(width: 4),
                  Text(
                    it.sosMode
                        ? 'SOS 24/7${it.sosFeeFcfa > 0 ? ' · ${it.sosFeeFcfa} FCFA' : ''}'
                        : 'INTERVENTION URGENTE',
                    style: const TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.w900,
                      fontSize: 11,
                      letterSpacing: 0.5,
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),
          ],
          // ── Bandeau « Devis refusé » + motif du client ────────────────
          if (it.devisRefusMotif.trim().isNotEmpty) ...[
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: const Color(0xFFEF4444).withValues(alpha: 0.10),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(
                    color: const Color(0xFFEF4444).withValues(alpha: 0.35)),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Row(
                    children: [
                      Icon(Icons.cancel_outlined,
                          color: Color(0xFFEF4444), size: 15),
                      SizedBox(width: 6),
                      Text(
                        'Devis refusé par le client',
                        style: TextStyle(
                          color: Color(0xFFEF4444),
                          fontWeight: FontWeight.w800,
                          fontSize: 12.5,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 4),
                  Text(
                    'Motif : ${it.devisRefusMotif}',
                    style: const TextStyle(
                        color: Colors.white70, fontSize: 12.5, height: 1.3),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),
          ],
          // ── En-tête client + tag ──────────────────────────────────────
          Row(
            children: [
              Container(
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: BabifixDesign.cyan.withValues(alpha: 0.14),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Icon(
                  Icons.person_outline_rounded,
                  color: isLight ? BabifixDesign.navy : BabifixDesign.iconOnDark,
                  size: 18,
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  it.client,
                  style: TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 15,
                    color: isLight ? const Color(0xFF0F172A) : Colors.white,
                  ),
                ),
              ),
              _TagPremium(text: tagText),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            it.service,
            style: TextStyle(
              color: isLight ? const Color(0xFF475569) : const Color(0xFF94A3B8),
              fontSize: 13,
            ),
          ),
          // Nature de la demande (panne, rénovation…) si le client l'a précisée.
          if (it.demandeTypeLabel.isNotEmpty) ...[
            const SizedBox(height: 6),
            Container(
              padding:
                  const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
              decoration: BoxDecoration(
                color: const Color(0xFF38BDF8).withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(20),
                border: Border.all(
                    color: const Color(0xFF38BDF8).withValues(alpha: 0.30)),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const Icon(Icons.label_important_rounded,
                      size: 12, color: Color(0xFF38BDF8)),
                  const SizedBox(width: 5),
                  Text(
                    it.demandeTypeLabel,
                    style: const TextStyle(
                        color: Color(0xFF38BDF8),
                        fontSize: 11.5,
                        fontWeight: FontWeight.w700),
                  ),
                ],
              ),
            ),
          ],
          const SizedBox(height: 8),
          InkWell(
            borderRadius: BorderRadius.circular(10),
            onTap: () {
              setState(() {
                if (_expandedRefs.contains(it.reference)) {
                  _expandedRefs.remove(it.reference);
                } else {
                  _expandedRefs.add(it.reference);
                }
              });
            },
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 6, horizontal: 2),
              child: Row(
                children: [
                  Icon(
                    _expandedRefs.contains(it.reference)
                        ? Icons.expand_less_rounded
                        : Icons.expand_more_rounded,
                    size: 18,
                    color: isLight ? BabifixDesign.cyanDeep : BabifixDesign.cyan,
                  ),
                  const SizedBox(width: 6),
                  Text(
                    _expandedRefs.contains(it.reference)
                        ? 'Masquer les details'
                        : 'Voir adresse, details & pieces jointes',
                    style: TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.w700,
                      color: isLight ? BabifixDesign.cyanDeep : BabifixDesign.cyan,
                    ),
                  ),
                ],
              ),
            ),
          ),
          if (_expandedRefs.contains(it.reference)) ...[
          if (it.audioProbleme.isNotEmpty) ...[
            const SizedBox(height: 8),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
              decoration: BoxDecoration(
                color: isLight
                    ? const Color(0xFFEFF6FF)
                    : const Color(0xFF0F223B),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                  color: isLight
                      ? const Color(0xFFBFDBFE)
                      : const Color(0xFF1E3A5F),
                ),
              ),
              child: BabifixVoiceNotePlayer(
                url: MediaApi.absolute(it.audioProbleme),
                durationSeconds: 0,
                isMe: !isLight,
                foregroundColor:
                    isLight ? const Color(0xFF0B1B34) : Colors.white,
                reservationReference: it.reference,
              ),
            ),
          ],
          if (it.videoProbleme.isNotEmpty) ...[
            const SizedBox(height: 8),
            InkWell(
              onTap: () => showDialog<void>(
                context: context,
                builder: (dlgCtx) => Dialog(
                  backgroundColor: BabifixDesign.surfaceOf(dlgCtx),
                  insetPadding: const EdgeInsets.all(16),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(16),
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Align(
                        alignment: Alignment.centerRight,
                        child: IconButton(
                          onPressed: () => Navigator.of(dlgCtx).pop(),
                          icon: Icon(
                            Icons.close_rounded,
                            color: BabifixDesign.textPrimaryOf(dlgCtx),
                          ),
                        ),
                      ),
                      Padding(
                        padding: const EdgeInsets.fromLTRB(12, 0, 12, 16),
                        child: InlineProblemVideoPlayer(
                          url: MediaApi.absolute(it.videoProbleme),
                          title: 'Vidéo du problème · ${it.reference}',
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              child: Row(
                children: [
                  Icon(
                    Icons.play_circle_filled_rounded,
                    size: 17,
                    color: isLight ? BabifixDesign.cyanDeep : const Color(0xFF38BDF8),
                  ),
                  const SizedBox(width: 6),
                  Text(
                    'Lire la vidéo du problème',
                    style: TextStyle(
                      color: isLight ? BabifixDesign.cyanDeep : const Color(0xFF38BDF8),
                      fontSize: 12.5,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ],
              ),
            ),
          ],
          const SizedBox(height: 8),
          Row(
            children: [
              const Icon(
                Icons.schedule_rounded,
                size: 14,
                color: Color(0xFF64748B),
              ),
              const SizedBox(width: 4),
              Text(
                '${it.date}  ${it.hour}',
                style: const TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
              ),
            ],
          ),
          const SizedBox(height: 4),
          if (it.addressIsApproximate)
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Icon(Icons.lock_outline_rounded, size: 14, color: Color(0xFF64748B)),
                const SizedBox(width: 4),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Flexible(
                            child: Text(
                              it.address,
                              style: const TextStyle(
                                  fontSize: 12, color: Color(0xFF94A3B8)),
                            ),
                          ),
                          if (it.distanceKm != null) ...[
                            const SizedBox(width: 6),
                            Container(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 6, vertical: 1),
                              decoration: BoxDecoration(
                                color: const Color(0xFF0EA5E9)
                                    .withValues(alpha: 0.12),
                                borderRadius: BorderRadius.circular(6),
                              ),
                              child: Text(
                                '~${it.distanceKm!.toStringAsFixed(it.distanceKm! < 10 ? 1 : 0)} km',
                                style: const TextStyle(
                                  fontSize: 10.5,
                                  fontWeight: FontWeight.w700,
                                  color: Color(0xFF0EA5E9),
                                ),
                              ),
                            ),
                          ],
                        ],
                      ),
                      const Padding(
                        padding: EdgeInsets.only(top: 2),
                        child: Text(
                          'Adresse exacte après acceptation du devis',
                          style: TextStyle(
                            fontSize: 10.5,
                            fontStyle: FontStyle.italic,
                            color: Color(0xFF64748B),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            )
          else if (it.addressQuartier.isNotEmpty ||
              it.addressStreet.isNotEmpty ||
              it.addressVille.isNotEmpty)
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: const Color(0xFF06B6D4).withValues(alpha: 0.08),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                  color: const Color(0xFF06B6D4).withValues(alpha: 0.2),
                ),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Row(
                    children: [
                      Icon(Icons.location_on_rounded, size: 14, color: Color(0xFF06B6D4)),
                      SizedBox(width: 6),
                      Text(
                        'Adresse d\'intervention',
                        style: TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF06B6D4),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  if (it.addressQuartier.isNotEmpty)
                    Text(
                      it.addressQuartier,
                      style: TextStyle(
                        fontSize: 15,
                        fontWeight: FontWeight.w800,
                        color: isLight ? const Color(0xFF0F172A) : Colors.white,
                        height: 1.3,
                      ),
                    ),
                  if (it.addressStreet.isNotEmpty) ...[
                    if (it.addressQuartier.isNotEmpty) const SizedBox(height: 2),
                    Text(
                      it.addressStreet,
                      style: TextStyle(
                        fontSize: 13,
                        fontWeight: FontWeight.w500,
                        color: isLight ? const Color(0xFF334155) : const Color(0xFFCBD5E1),
                      ),
                    ),
                  ],
                  if (it.addressVille.isNotEmpty) ...[
                    const SizedBox(height: 2),
                    Text(
                      it.addressVille,
                      style: TextStyle(
                        fontSize: 12,
                        color: isLight ? const Color(0xFF64748B) : const Color(0xFF94A3B8),
                      ),
                    ),
                  ],
                ],
              ),
            )
          else
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Icon(Icons.location_on_outlined, size: 14, color: Color(0xFF64748B)),
                const SizedBox(width: 4),
                Expanded(
                  child: Text(
                    it.address.isNotEmpty ? it.address : 'Non précisée',
                    style: const TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
                  ),
                ),
              ],
            ),

          // ── Exigences du client ───────────────────────────────────────
          if (it.isUrgent || it.disponibilitesClient.isNotEmpty || it.prixPropose != null) ...[
            const SizedBox(height: 12),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: it.isUrgent
                    ? const Color(0xFFEF4444).withValues(alpha: 0.1)
                    : const Color(0xFF7C3AED).withValues(alpha: 0.08),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                  color: it.isUrgent
                      ? const Color(0xFFEF4444).withValues(alpha: 0.2)
                      : const Color(0xFF7C3AED).withValues(alpha: 0.15),
                ),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Icon(
                        it.isUrgent ? Icons.priority_high_rounded : Icons.assignment_turned_in_outlined,
                        size: 14,
                        color: it.isUrgent ? const Color(0xFFEF4444) : const Color(0xFF7C3AED),
                      ),
                      const SizedBox(width: 6),
                      Text(
                        'Exigences du client',
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                          color: it.isUrgent ? const Color(0xFFEF4444) : const Color(0xFF7C3AED),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  if (it.isUrgent) ...[
                    Row(
                      children: [
                        Container(
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFEF4444).withValues(alpha: 0.15),
                            borderRadius: BorderRadius.circular(6),
                          ),
                          child: const Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.flash_on_rounded, size: 10, color: Color(0xFFEF4444)),
                              SizedBox(width: 3),
                              Text(
                                'URGENT',
                                style: TextStyle(
                                  fontSize: 10,
                                  fontWeight: FontWeight.w800,
                                  color: Color(0xFFEF4444),
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(width: 8),
                        const Text(
                          'Intervention rapide demandée',
                          style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8)),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),
                  ],
                  if (it.disponibilitesClient.isNotEmpty) ...[
                    Row(
                      children: [
                        const Icon(Icons.schedule_rounded, size: 12, color: Color(0xFF64748B)),
                        const SizedBox(width: 6),
                        const Text(
                          'Dispo :',
                          style: TextStyle(fontSize: 11, color: Color(0xFF64748B), fontWeight: FontWeight.w600),
                        ),
                        const SizedBox(width: 4),
                        Expanded(
                          child: Text(
                            it.disponibilitesClient,
                            style: TextStyle(
                              fontSize: 11,
                              color: isLight ? const Color(0xFF334155) : const Color(0xFFCBD5E1),
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 4),
                  ],
                  if (it.prixPropose != null && it.prixPropose! > 0) ...[
                    Row(
                      children: [
                        const Icon(Icons.monetization_on_outlined, size: 12, color: Color(0xFFF59E0B)),
                        const SizedBox(width: 6),
                        const Text(
                          'Budget :',
                          style: TextStyle(fontSize: 11, color: Color(0xFF94A3B8), fontWeight: FontWeight.w600),
                        ),
                        const SizedBox(width: 4),
                        Text(
                          '${it.prixPropose!.toStringAsFixed(0)} FCFA',
                          style: const TextStyle(fontSize: 12, color: Color(0xFFF59E0B), fontWeight: FontWeight.w700),
                        ),
                      ],
                    ),
                  ],
                ],
              ),
            ),
          ],

          // ── Message du client ─────────────────────────────────────────
          if (hasClientMsg) ...[
            const SizedBox(height: 12),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: const Color(0xFF4CC9F0).withValues(alpha: 0.1),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: const Color(0xFF4CC9F0).withValues(alpha: 0.2)),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Row(
                    children: [
                      Icon(
                        Icons.chat_bubble_outline_rounded,
                        size: 14,
                        color: Color(0xFF60A5FA),
                      ),
                      SizedBox(width: 6),
                      Text(
                        'Message du client',
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF60A5FA),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  Text(
                    it.clientMessage,
                    style: TextStyle(
                      fontSize: 13,
                      color: isLight ? const Color(0xFF334155) : const Color(0xFFCBD5E1),
                      height: 1.5,
                    ),
                  ),
                ],
              ),
            ),
          ],

          // ── Photos du client ──────────────────────────────────────────
          if (hasPhotos) ...[
            const SizedBox(height: 12),
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const Icon(
                      Icons.photo_library_outlined,
                      size: 14,
                      color: Color(0xFF64748B),
                    ),
                    const SizedBox(width: 6),
                    Text(
                      'Photos (${it.clientPhotos.length})',
                      style: const TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w600,
                        color: Color(0xFF64748B),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                SizedBox(
                  height: 80,
                  child: ListView.separated(
                    scrollDirection: Axis.horizontal,
                    itemCount: it.clientPhotos.length,
                    separatorBuilder: (_, __) => const SizedBox(width: 8),
                    itemBuilder: (ctx, i) => RepaintBoundary(
                      child: ClipRRect(
                        borderRadius: BorderRadius.circular(10),
                        child: _SafeImage(src: it.clientPhotos[i], size: 80),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ],

          // ── Description (si pas de message client dédié) ──────────────
          if (!hasClientMsg && it.description.isNotEmpty) ...[
            const SizedBox(height: 6),
            Text(
              it.description,
              style: const TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
            ),
          ],

          // ── Paiement ──────────────────────────────────────────────────
          if (it.paymentType.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.center,
                children: [
                  if (it.paymentType == 'MOBILE_MONEY' &&
                      it.mobileMoneyOperator.isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: BabifixPaymentMethodLogo(
                        methodId: it.mobileMoneyOperator,
                        height: 22,
                      ),
                    ),
                  Expanded(
                    child: Text(
                      'Paiement : ${_paymentLabel(it.paymentType, it.mobileMoneyOperator)}',
                      style: const TextStyle(
                        fontSize: 11,
                        color: Color(0xFF94A3B8),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ], // fin accordeon details client

          // ── Chrono de la prestation (preuve horodatée) ────────────────
          // Live pendant l'intervention, durée figée une fois terminé.
          if (it.interventionStartedAt != null) ...[
            const SizedBox(height: 10),
            BabifixPrestationTimer(
              startedAt: it.interventionStartedAt,
              endedAt: it.prestationTermineeAt,
              encouragement: _encouragementFor(it),
            ),
          ],

          const SizedBox(height: 10),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            decoration: BoxDecoration(
              color: BabifixDesign.ciOrange.withValues(alpha: 0.1),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Row(
              children: [
                const Icon(Icons.star_rounded, size: 16, color: Color(0xFFF59E0B)),
                const SizedBox(width: 6),
                Text(
                  it.rating.toStringAsFixed(1),
                  style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: Color(0xFFF59E0B),
                  ),
                ),
                const Spacer(),
                Text(
                  formatFcfaFromString(it.amount),
                  style: TextStyle(
                    fontWeight: FontWeight.w800,
                    fontSize: 15,
                    color: isLight ? const Color(0xFF0284C7) : BabifixDesign.cyan,
                  ),
                ),
              ],
            ),
          ),

          // ── Miroir caution / visite ───────────────────────────────────
          // Les mêmes infos/actions que la page détail, directement sur la
          // carte : dès que le client a réglé la caution, le presta voit qu'il
          // doit confirmer la visite, sans avoir à ouvrir le détail.
          if (it.cautionMontant > 0 && it.cautionPayee && !it.visiteEffectuee) ...[
            const SizedBox(height: 12),
            Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: const Color(0xFF06B6D4).withValues(alpha: 0.10),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(
                    color: const Color(0xFF06B6D4).withValues(alpha: 0.30)),
              ),
              child: const Row(
                children: [
                  Icon(Icons.home_repair_service_rounded,
                      size: 16, color: Color(0xFF06B6D4)),
                  SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      'Caution réglée : confirmez la visite de diagnostic.',
                      style: TextStyle(
                          fontSize: 12, fontWeight: FontWeight.w600,
                          color: Color(0xFF67E8F9)),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 8),
            // Hauteur 48 (au lieu de 44) : à 44 le libellé se faisait rogner sur
            // les petits écrans. FittedBox garantit qu'il ne sera jamais coupé,
            // quelle que soit la taille de police du téléphone.
            SizedBox(
              width: double.infinity,
              height: 48,
              child: FilledButton.icon(
                onPressed: () => _markVisitDoneFromList(it),
                style: FilledButton.styleFrom(
                  backgroundColor: const Color(0xFF06B6D4),
                  foregroundColor: Colors.white,
                  shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12)),
                ),
                icon: const Icon(Icons.fact_check_rounded, size: 20),
                label: const FittedBox(
                  fit: BoxFit.scaleDown,
                  child: Text('Visite effectuée',
                      maxLines: 1,
                      style: TextStyle(
                          fontWeight: FontWeight.w800, fontSize: 14)),
                ),
              ),
            ),
          ] else if (it.cautionMontant > 0 && it.visiteEffectuee) ...[
            const SizedBox(height: 12),
            Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: const Color(0xFF22C55E).withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(10),
              ),
              child: const Row(
                children: [
                  Icon(Icons.check_circle_rounded,
                      size: 16, color: Color(0xFF16A34A)),
                  SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      'Visite effectuée, caution acquise.',
                      style: TextStyle(
                          fontSize: 12, fontWeight: FontWeight.w700,
                          color: Color(0xFF4ADE80)),
                    ),
                  ),
                ],
              ),
            ),
          ],
          // ── Actions ───────────────────────────────────────────────────
          // Nouvelles demandes: Accepter / Refuser (pas de devis)
          if (it.status == 'pending') ...[
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton(
                    onPressed: () => _decide(it, 'refuse'),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: BabifixDesign.error,
                      side: BorderSide(color: BabifixDesign.error.withValues(alpha: 0.3)),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      padding: const EdgeInsets.symmetric(vertical: 12),
                    ),
                    child: const Text('Refuser', style: TextStyle(fontWeight: FontWeight.w700)),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: FilledButton(
                    onPressed: () => _decide(it, 'accept'),
                    style: FilledButton.styleFrom(
              foregroundColor: Colors.white,
                      backgroundColor: BabifixDesign.success,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                      padding: const EdgeInsets.symmetric(vertical: 12),
                    ),
                    child: const Text('Accepter', style: TextStyle(fontWeight: FontWeight.w700)),
                  ),
                ),
              ],
            ),
          ],
          // Devis à préparer: bouton créer devis
          if (it.status == 'devis_pending') ...[
            const SizedBox(height: 12),
            if (it.bookingId != null) ...[
              SizedBox(
                width: double.infinity,
                height: 48,
                child: FilledButton.icon(
                  onPressed: () => Navigator.of(context).push<void>(
                    babifixRoute(
                      (_) => DevisKanbanEditorScreen(
                        reservationReference: it.reference,
                        reservationTitle: it.service,
                        clientName: it.client,
                        clientProblem: it.clientMessage,
                        clientPhotos: it.clientPhotos,
                        reponsesExigences: it.reponsesExigences,
                      ),
                    ),
                  ).then((_) => _loadRequests()),
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFF4CC9F0),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                  icon: const Icon(Icons.request_quote_rounded, size: 20),
                  label: const Text(
                    'Créer un devis',
                    style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
                  ),
                ),
              ),
            ],
          ],
          // Devis envoyés: juste info, pas d'actions
          if (it.status == 'devis_sent') ...[
            const SizedBox(height: 10),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 12),
              decoration: BoxDecoration(
                color: BabifixDesign.warning.withValues(alpha: 0.1),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(Icons.hourglass_empty_rounded, size: 16, color: Color(0xFFF59E0B)),
                  SizedBox(width: 8),
                  Text(
                    'En attente de réponse du client',
                    style: TextStyle(
                      fontSize: 12,
                      color: Color(0xFFF59E0B),
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ],
              ),
            ),
          ],
          // Confirmées / en cours: Démarrer / Terminer
          if (it.status == 'active') ...[
            const SizedBox(height: 10),
            // Après paiement de l'acompte, le backend passe DEVIS_ACCEPTE → Confirmee.
            // Le bouton "Démarrer" doit rester disponible dans les deux statuts.
            if (it.apiStatus == 'DEVIS_ACCEPTE' || it.apiStatus == 'Confirmee')
              Builder(builder: (_) {
                final days = _daysUntilScheduled(it.scheduledDate);
                // Date prévue future → on n'affiche PAS « Démarrer » mais un
                // badge « Disponible dans X jour(s) ». Le bouton « Démarrer »
                // n'apparaît que le jour J (days <= 0).
                if (days > 0) {
                  final dt = DateTime.tryParse(it.scheduledDate);
                  final dateLabel = dt != null
                      ? '${dt.day.toString().padLeft(2, '0')}/${dt.month.toString().padLeft(2, '0')}/${dt.year}'
                      : '';
                  return Container(
                    width: double.infinity,
                    padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 14),
                    decoration: BoxDecoration(
                      color: BabifixDesign.ciBlue.withValues(alpha: 0.10),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(
                          color: BabifixDesign.ciBlue.withValues(alpha: 0.30)),
                    ),
                    child: Row(
                      children: [
                        Icon(Icons.event_available_rounded,
                            size: 18, color: BabifixDesign.ciBlue),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            days == 1
                                ? 'Disponible demain${dateLabel.isNotEmpty ? ' ($dateLabel)' : ''} : démarrage le jour J'
                                : 'Disponible dans $days jours${dateLabel.isNotEmpty ? ' ($dateLabel)' : ''} : démarrage le jour J',
                            style: TextStyle(
                                fontSize: 12.5,
                                fontWeight: FontWeight.w700,
                                color: BabifixDesign.ciBlue),
                          ),
                        ),
                      ],
                    ),
                  );
                }
                // Jour J (ou pas de date = aujourd'hui) → bouton Démarrer normal,
                // grisé tant que l'acompte n'est pas versé.
                return SizedBox(
                  width: double.infinity,
                  height: 48,
                  child: FilledButton.icon(
                    onPressed: it.acompteValide
                        ? () => _demarrerIntervention(it)
                        : () => _showAcompteEnAttente(it.paymentType == 'ESPECES'),
                    icon: Icon(
                      it.acompteValide
                          ? Icons.play_arrow_rounded
                          : Icons.lock_outline_rounded,
                      size: 20,
                    ),
                    label: Text(
                      it.acompteValide
                          ? 'Démarrer la prestation'
                          // ESPECES : le client règle la COMMISSION en ligne
                          // (pas un acompte au sens mobile money) avant que
                          // le presta puisse démarrer. Le mot « acompte » ne
                          // s'applique qu'au flux Mobile Money — le mélanger
                          // ici induit en erreur sur un job payé cash.
                          : (it.paymentType == 'ESPECES'
                              ? 'En attente du paiement de la commission'
                              : 'En attente de l\'acompte'),
                      style: const TextStyle(fontWeight: FontWeight.w700),
                    ),
                    style: FilledButton.styleFrom(
                      backgroundColor: it.acompteValide
                          ? BabifixDesign.ciOrange
                          : const Color(0xFFCBD5E1),
                      foregroundColor: it.acompteValide
                          ? Colors.white
                          : const Color(0xFF64748B),
                      disabledBackgroundColor: const Color(0xFFCBD5E1),
                      shape: RoundedRectangleBorder(
                          borderRadius: BorderRadius.circular(12)),
                    ),
                  ),
                );
              }),
            if (it.apiStatus == 'INTERVENTION_EN_COURS')
              SizedBox(
                width: double.infinity,
                height: 48,
                child: FilledButton.icon(
                  // On reste dans la liste après « terminé » : la réservation
                  // passe en « En attente de confirmation du client ». Plus de
                  // navigation vers l'écran d'attente de paiement (dead-end).
                  onPressed: () => _terminerIntervention(it),
                  icon: const Icon(Icons.check_circle_outline_rounded, size: 20),
                  label: const Text(
                    'Déclarer travaux terminés',
                    style: TextStyle(fontWeight: FontWeight.w700),
                  ),
                  style: FilledButton.styleFrom(
              foregroundColor: Colors.white,
                    backgroundColor: BabifixDesign.success,
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                  ),
                ),
              ),
            if (it.apiStatus == 'En attente client')
              Container(
                width: double.infinity,
                padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 12),
                decoration: BoxDecoration(
                  color: BabifixDesign.ciBlue.withValues(alpha: 0.10),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: const Row(
                  children: [
                    Icon(Icons.hourglass_bottom_rounded, size: 16, color: BabifixDesign.ciBlue),
                    SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        'Travaux terminés : en attente de confirmation du client.',
                        style: TextStyle(fontSize: 12.5, color: BabifixDesign.ciBlue, fontWeight: FontWeight.w600),
                      ),
                    ),
                  ],
                ),
              ),
          ],
          // Handshake especes : le client a confirme la prestation mais n'a pas
          // encore declare avoir remis l'argent -> la carte reste active.
          if ((it.apiStatus == 'Terminee' || it.apiStatus == 'DONE') &&
              it.paymentType == 'ESPECES' &&
              !it.soldeValide &&
              it.cashFlowStatus != 'pending_prestataire' &&
              it.cashFlowStatus != 'validated') ...[
            const SizedBox(height: 10),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 12),
              decoration: BoxDecoration(
                color: BabifixDesign.warning.withValues(alpha: 0.10),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(
                  color: const Color(0xFFF59E0B).withValues(alpha: 0.35),
                ),
              ),
              child: const Row(
                children: [
                  Icon(Icons.hourglass_top_rounded, size: 16, color: Color(0xFFD97706)),
                  SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      'Paiement especes en attente : le client doit confirmer la remise de l\'argent. Vous pourrez ensuite glisser pour confirmer la reception.',
                      style: TextStyle(fontSize: 12.5, color: Color(0xFF92400E), fontWeight: FontWeight.w600),
                    ),
                  ),
                ],
              ),
            ),
          ],
          if (_canConfirmCash(it)) ...[
            const SizedBox(height: 10),
            SizedBox(
              width: double.infinity,
              child: BabifixSlideToConfirm(
                key: ValueKey('pro_cash_slide_${it.reference}'),
                label: 'Glisser : j\'ai recu les especes',
                confirmingLabel: 'Validation en cours...',
                confirmedLabel: 'Paiement confirme',
                color: const Color(0xFF059669),
                icon: Icons.payments_rounded,
                onConfirmed: () => _confirmCashPayment(it),
              ),
            ),
          ],
          if (it.status == 'completed') ...[
            const SizedBox(height: 10),
            SizedBox(
              width: double.infinity,
              height: 44,
              child: FilledButton.icon(
                onPressed: () => _openRequestDetail(it),
                icon: const Icon(Icons.receipt_long_rounded, size: 18),
                label: const Text(
                  'Voir le détail',
                  style: TextStyle(fontWeight: FontWeight.w700),
                ),
                style: FilledButton.styleFrom(
                  backgroundColor: BabifixDesign.cyan,
                  foregroundColor: const Color(0xFF0B1B34),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                ),
              ),
            ),
            const SizedBox(height: 8),
            SizedBox(
              width: double.infinity,
              height: 44,
              child: it.clientRated
                  ? OutlinedButton.icon(
                      onPressed: null,
                      icon: const Icon(Icons.check_circle_rounded, size: 18),
                      label: const Text('Client déjà évalué',
                          style: TextStyle(fontWeight: FontWeight.w600)),
                      style: OutlinedButton.styleFrom(
                        disabledForegroundColor: BabifixDesign.ciGreen,
                        side: BorderSide(
                            color: BabifixDesign.ciGreen.withValues(alpha: 0.35)),
                        shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(12)),
                      ),
                    )
                  : OutlinedButton.icon(
                      onPressed: () async {
                        await Navigator.of(context).push<void>(
                          babifixRoute(
                            (_) => RateClientScreen(
                              reservationRef: it.reference,
                              clientName: it.client,
                            ),
                          ),
                        );
                        if (mounted) _loadRequests(); // rafraîchit le flag
                      },
                      icon: const Icon(Icons.star_border_rounded, size: 18),
                      label: const Text('Évaluer le client',
                          style: TextStyle(fontWeight: FontWeight.w600)),
                      style: OutlinedButton.styleFrom(
                        side: BorderSide(
                            color: BabifixDesign.warning.withValues(alpha: 0.3)),
                        foregroundColor: BabifixDesign.warning,
                        shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(12)),
                      ),
                    ),
            ),
          ],
        ],
      ),
    );
  }

  String _paymentLabel(String code, [String mobileOp = '']) {
    switch (code) {
      case 'ESPECES':
        return 'Esp\u00e8ces';
      case 'MOBILE_MONEY':
        final op = _mobileMoneyOpLabel(mobileOp);
        return op.isEmpty ? 'Mobile Money' : 'Mobile Money ($op)';
      case 'CARTE':
        return 'Carte';
      default:
        return code;
    }
  }

  String _mobileMoneyOpLabel(String op) {
    switch (op) {
      case 'ORANGE_MONEY':
        return 'Orange Money';
      case 'MTN_MOMO':
        return 'MTN MoMo';
      case 'WAVE':
        return 'Wave';
      case 'MOOV':
        return 'Moov';
      default:
        return '';
    }
  }

  Future<void> _initSession() async {
    authToken = await readStoredApiToken();
    babifixRegisterFcm(authToken);
    await _loadRequests();
  }

  /// Signature compacte de la liste → détecte si quelque chose a VRAIMENT
  /// changé (évite de reconstruire l'UI inutilement lors d'un refresh silencieux).
  String _sig(List<_RequestItem> list) => list
      .map((e) =>
          '${e.reference}|${e.apiStatus}|${e.cashFlowStatus}|${e.soldeValide}|${e.clientRated}')
      .join(';');

  Future<void> _loadRequests({bool silent = false}) async {
    if (authToken == null) return;
    // silent=true (auto-refresh 20 s) : pas de spinner, pas de clignotement,
    // pas d'écrasement de la liste en cas d'erreur réseau.
    if (!silent) setState(() => loading = true);
    try {
      final url = '${babifixApiBaseUrl()}/api/prestataire/requests';
      debugPrint('📥 PRESTATAIRE LOAD REQUESTS : URL: $url');
      // Serveur Render (offre gratuite) : après une période d'inactivité, le 1er
      // appel réveille le serveur → « cold start » d'environ 40-60 s. Sans
      // timeout, le spinner tournait à l'infini. On borne à 60 s et on réessaie
      // UNE fois (le 2e appel tombe sur un serveur déjà chaud → réponse rapide).
      // Le bloc finally coupe toujours le spinner et garde la dernière liste.
      http.Response? res;
      for (var attempt = 0; attempt < 2; attempt++) {
        try {
          res = await babifixAuthGet(url).timeout(const Duration(seconds: 60));
          final latestToken = await readStoredApiToken();
          if (latestToken != null && latestToken.isNotEmpty) {
            authToken = latestToken;
          }
          break;
        } catch (e) {
          debugPrint('⏱️ requests attempt ${attempt + 1} échec: $e');
          if (attempt == 1) rethrow;
          await Future.delayed(const Duration(seconds: 2));
        }
      }
      if (res == null) return;
      debugPrint('📥 RESPONSE : status: ${res.statusCode}, body: ${res.body}');
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final itemsList = data['items'] as List<dynamic>? ?? [];
        debugPrint('📥 ITEMS COUNT: ${itemsList.length}');
        final remote = itemsList.map((e) {
          final raw = '${e['status']}';
          final pay = '${e['payment_type'] ?? ''}';
          final mmOp = '${e['mobile_money_operator'] ?? ''}';
          final cash = '${e['cash_flow_status'] ?? ''}';
          final soldeValide = e['solde_valide'] == true;
          final bucket = _RequestsScreenState._bucketFromApi(
            raw,
            paymentType: pay,
            cashFlowStatus: cash,
            soldeValide: soldeValide,
          );
          final photos = (e['client_photos'] as List<dynamic>? ?? [])
              .map((p) => '$p'.trim())
              .where((p) => p.isNotEmpty)
              .toList();
          return _RequestItem(
            reference: '${e['reference'] ?? e['id'] ?? ''}',
            client: '${e['client']}',
            service: '${e['service']}',
            date: '${e['date']}',
            hour: '${e['hour']}',
            amount: '${e['amount']}',
            address: '${e['address']}',
            addressIsApproximate: e['address_is_approximate'] == true,
            distanceKm: (e['distance_km'] as num?)?.toDouble(),
            reponsesExigences: (e['reponses_exigences'] is Map)
                ? Map<String, dynamic>.from(e['reponses_exigences'] as Map)
                : const {},
            cautionMontant: (e['caution_montant'] as num?)?.toDouble() ?? 0,
            cautionPayee: e['caution_payee'] == true,
            visiteEffectuee: e['visite_effectuee'] == true,
            // Adresse structurée pro (rue/quartier/ville/pays/repère + GPS).
            addressStreet: '${e['address_street'] ?? ''}',
            addressQuartier: '${e['address_quartier'] ?? ''}',
            addressVille: '${e['address_ville'] ?? ''}',
            addressPays: '${e['address_pays'] ?? ''}',
            addressRepere: '${e['address_repere'] ?? ''}',
            addressLat: (e['address_lat'] as num?)?.toDouble(),
            addressLon: (e['address_lon'] as num?)?.toDouble(),
            description: '${e['description']}',
            rating: (e['rating'] as num?)?.toDouble() ?? 0,
            status: bucket,
            apiStatus: raw,
            paymentType: pay,
            mobileMoneyOperator: mmOp,
            cashFlowStatus: cash,
            acompteValide: e['acompte_valide'] == true,
            soldeValide: soldeValide,
            scheduledDate: '${e['scheduled_date'] ?? ''}',
            clientRated: e['client_rated'] == true,
            clientMessage: '${e['client_message'] ?? ''}',
            demandeTypeLabel: '${e['demande_type_label'] ?? ''}',
            audioProbleme: '${e['audio_probleme'] ?? ''}',
            videoProbleme: '${e['video_probleme'] ?? ''}',
            clientPhotos: photos,
            bookingId: (e['id'] as num?)?.toInt(),
            disponibilitesClient: '${e['disponibilites_client'] ?? ''}',
            isUrgent: e['is_urgent'] == true,
            sosMode: e['sos_mode'] == true,
            sosIsNight: e['sos_is_night'] == true,
            sosFeeFcfa: (e['sos_fee_fcfa'] as num?)?.toInt() ?? 0,
            sosSector: '${e['sos_sector'] ?? ''}',
            sosUnclaimed: e['sos_unclaimed'] == true,
            prixPropose: (e['prix_propose'] as num?)?.toDouble(),
            devisRefusMotif: '${e['devis_refus_motif'] ?? ''}',
            interventionStartedAt:
                DateTime.tryParse('${e['intervention_started_at'] ?? ''}')?.toLocal(),
            prestationTermineeAt:
                DateTime.tryParse('${e['prestation_terminee_at'] ?? ''}')?.toLocal(),
            hardwarePickup: (e['hardware_pickup'] is Map)
                ? Map<String, dynamic>.from(e['hardware_pickup'] as Map)
                : null,
          );
        }).toList();
        // SOS actifs tout en haut, puis recence
        DateTime? parseDate(_RequestItem it) {
          return DateTime.tryParse(it.date);
        }
        remote.sort((a, b) {
          if (a.sosMode != b.sosMode) return a.sosMode ? -1 : 1;
          final da = parseDate(a);
          final db = parseDate(b);
          if (da != null && db != null) {
            final cmp = db.compareTo(da);
            if (cmp != 0) return cmp;
          }
          return (b.bookingId ?? 0).compareTo(a.bookingId ?? 0);
        });
        final pendingActionCount = remote
            .where((it) =>
                it.apiStatus == 'En attente' ||
                it.apiStatus == 'DEMANDE_ENVOYEE' ||
                it.apiStatus == 'DEVIS_EN_COURS' ||
                it.apiStatus == 'DEVIS_ACCEPTE' ||
                it.apiStatus == 'Confirmee' ||
                it.apiStatus == 'Litige' ||
                _canConfirmCash(it))
            .length;
        babifixNewRequestsCount.value = pendingActionCount;
        // On ne reconstruit l'UI que si la liste a réellement changé →
        // l'auto-refresh ne fait plus « clignoter » l'écran sans raison.
        if (mounted && _sig(remote) != _sig(items)) {
          setState(() => items = remote);
        }
        debugPrint('✅ LOADED ${remote.length} requests');
      } else {
        debugPrint('❌ LOAD FAILED : status: ${res.statusCode}');
      }
    } catch (e) {
      debugPrint('❌ LOAD ERROR: $e');
      // On NE vide PLUS la liste sur erreur réseau (un cold start vidait tout) :
      // on garde les dernières données connues, sauf premier chargement explicite.
      if (!silent && items.isEmpty && mounted) setState(() => items = []);
    } finally {
      if (!silent && mounted) setState(() => loading = false);
    }
  }

  void _applyStatusFromApi(_RequestItem item, String newApiStatus) {
    item.apiStatus = newApiStatus;
    item.status = _RequestsScreenState._bucketFromApi(
      newApiStatus,
      paymentType: item.paymentType,
      cashFlowStatus: item.cashFlowStatus,
      soldeValide: item.soldeValide,
    );
  }

  // Confirmer la visite directement depuis la carte-liste (même effet que le
  // bouton « Visite effectuée » de la page détail : DevisApi.visiteDone).
  Future<void> _markVisitDoneFromList(_RequestItem item) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Confirmer la visite'),
        content: const Text(
          'Confirmez-vous avoir effectué la visite de diagnostic ? '
          'La caution vous sera acquise même en cas d’annulation.',
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Annuler')),
          FilledButton(
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Confirmer')),
        ],
      ),
    );
    if (ok != true || !mounted) return;

    // Retour visuel OBLIGATOIRE : l'appel peut durer jusqu'à ~60 s (réveil du
    // serveur). Sans lui, rien ne bougeait à l'écran et on recliquait
    // « Confirmer » en boucle en croyant le bouton cassé — or tant que la visite
    // n'est pas confirmée, le TRANSPORT n'est pas crédité au prestataire.
    showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => const AlertDialog(
        content: Row(
          children: [
            BabifixRingLoader.orange(size: 20),
            SizedBox(width: 16),
            Expanded(child: Text('Confirmation de la visite...')),
          ],
        ),
      ),
    );

    try {
      await DevisApi.visiteDone(item.reference);
      if (!mounted) return;
      Navigator.of(context).pop(); // ferme le loader
      showBabifixToast(context,
          type: BabifixToastType.success,
          message: 'Visite confirmée. Votre transport vous a été crédité.');
      _loadRequests();
    } catch (e) {
      if (!mounted) return;
      Navigator.of(context).pop(); // ferme le loader
      showBabifixToast(context,
          type: BabifixToastType.error,
          message: 'Échec : ${userFriendlyError(e)}');
    }
  }

  Future<void> _decide(_RequestItem item, String decision) async {
    if (_decidingRefs.contains(item.reference)) return;
    if (decision == 'accept' &&
        BabifixRemoteConfig.instance.current.maintenance) {
      if (mounted) {
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message:
              'Maintenance en cours : impossible d accepter de nouvelles demandes. Finalisez vos interventions en cours.',
        );
      }
      return;
    }

    final prevApiStatus = item.apiStatus;
    final prevStatus = item.status;
    final optimisticStatus = decision == 'accept' ? 'DEVIS_EN_COURS' : 'Annulee';
    HapticsService.medium();
    setState(() {
      _decidingRefs.add(item.reference);
      _applyStatusFromApi(item, optimisticStatus);
    });

    try {
      final res = await babifixAuthPost(
        '/api/prestataire/requests/${Uri.encodeComponent(item.reference)}/decision',
        body: jsonEncode({'decision': decision}),
      );
      if (res.statusCode == 200 && mounted) {
        final body = jsonDecode(res.body) as Map<String, dynamic>;
        final st = '${body['status'] ?? optimisticStatus}';
        setState(() => _applyStatusFromApi(item, st));

        // Si acceptation -> rediriger directement vers le nouvel editeur Kanban
        if (decision == 'accept') {
          if (!mounted) return;
          await Navigator.of(context).push<void>(
            babifixRoute(
              (_) => DevisKanbanEditorScreen(
                reservationReference: item.reference,
                reservationTitle: item.service,
                clientName: item.client,
                clientProblem: item.clientMessage,
                clientPhotos: item.clientPhotos,
                reponsesExigences: item.reponsesExigences,
              ),
            ),
          );
          if (mounted) _loadRequests();
        } else {
          showBabifixToast(
            context,
            type: BabifixToastType.info,
            message: 'Demande refusée.',
          );
        }
      } else if (mounted) {
        setState(() {
          item.apiStatus = prevApiStatus;
          item.status = prevStatus;
        });
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: 'Échec de validation (${res.statusCode}).',
        );
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          item.apiStatus = prevApiStatus;
          item.status = prevStatus;
        });
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: 'Action impossible hors connexion API',
        );
      }
    } finally {
      if (mounted) setState(() => _decidingRefs.remove(item.reference));
    }
  }

  /// Message affiché quand le presta tape sur « Démarrer » alors que le client
  /// n'a pas encore versé l'acompte (le bouton est grisé dans ce cas).
  /// Nombre de jours entre aujourd'hui et la date prévue (0 = aujourd'hui ou
  /// passé / pas de date → démarrage autorisé ; >0 = encore à attendre).
  int _daysUntilScheduled(String iso) {
    if (iso.isEmpty) return 0;
    final d = DateTime.tryParse(iso);
    if (d == null) return 0;
    final now = DateTime.now();
    final t0 = DateTime(now.year, now.month, now.day);
    final d0 = DateTime(d.year, d.month, d.day);
    return d0.difference(t0).inDays;
  }

  Future<void> _showAcompteEnAttente(bool isCash) async {
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        shape:
            RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
        icon: Icon(Icons.hourglass_top_rounded,
            color: BabifixDesign.ciOrange, size: 52),
        title: Text(isCash
            ? 'En attente du paiement de la commission'
            : 'En attente de l\'acompte'),
        content: Text(
          isCash
              ? "Le client n'a pas encore réglé la commission en ligne "
                  "(paiement cash : elle se règle avant l'intervention, le "
                  "reste étant remis en espèces à la fin).\n\n"
                  "Le bouton « Démarrer la prestation » s'activera "
                  "automatiquement dès qu'elle sera reçue."
              : "Le client n'a pas encore versé l'acompte.\n\n"
                  "Le bouton « Démarrer la prestation » s'activera "
                  "automatiquement dès que l'acompte sera reçu.",
          textAlign: TextAlign.center,
        ),
        actions: [
          FilledButton(
            onPressed: () => Navigator.of(ctx).pop(),
            style: FilledButton.styleFrom(
              foregroundColor: Colors.white,
                backgroundColor: BabifixDesign.ciOrange),
            child: const Text('Compris'),
          ),
        ],
      ),
    );
  }

  Future<void> _demarrerIntervention(_RequestItem item) async {
    try {
      final res = await babifixAuthPost(
        '/api/prestataire/requests/${Uri.encodeComponent(item.reference)}/demarrer',
        body: '{}',
      );
      if (res.statusCode == 200 && mounted) {
        setState(() {
          _applyStatusFromApi(item, 'INTERVENTION_EN_COURS');
          // Affiche le chrono immédiatement (sans attendre le rechargement).
          item.interventionStartedAt ??= DateTime.now();
        });
        showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Intervention démarrée',
      );
        _loadRequests();
      } else if (res.statusCode == 409 && mounted) {
        // 409 = action impossible : soit une autre prestation est déjà en
        // cours, soit ce n'est pas encore le jour prévu. Message du serveur.
        final body = jsonDecode(res.body);
        final msg = (body['message'] as String?) ??
            "Action impossible pour le moment.";
        final tooEarly = body['error'] == 'too_early';
        await showDialog(
          context: context,
          builder: (ctx) => AlertDialog(
            icon: Icon(
                tooEarly
                    ? Icons.event_busy_rounded
                    : Icons.warning_amber_rounded,
                color: BabifixDesign.ciOrange,
                size: 52),
            title: Text(tooEarly ? 'Trop tôt' : 'Action impossible'),
            content: Text(msg, textAlign: TextAlign.center),
            actions: [
              FilledButton(
                onPressed: () => Navigator.of(ctx).pop(),
                style: FilledButton.styleFrom(
              foregroundColor: Colors.white,
                    backgroundColor: BabifixDesign.ciOrange),
                child: const Text('Compris'),
              ),
            ],
          ),
        );
      } else if (mounted) {
        final msg = (jsonDecode(res.body)['message'] as String?) ?? 'Erreur ${res.statusCode}';
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: msg,
      );
      }
    } catch (_) {
      if (mounted) {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: 'Impossible de démarrer l\'intervention',
      );
      }
    }
  }

  Future<void> _terminerIntervention(_RequestItem item) async {
    try {
      final res = await babifixAuthPost(
        '/api/prestataire/requests/${Uri.encodeComponent(item.reference)}/terminer',
        body: '{}',
      );
      if (res.statusCode == 200 && mounted) {
        setState(() => _applyStatusFromApi(item, 'En attente client'));
        showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Travaux terminés : en attente de confirmation du client.',
      );
        _loadRequests(); // rafraîchit la liste (l'item passe au bon endroit)
      } else if (mounted) {
        final body = jsonDecode(res.body) as Map<String, dynamic>;
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: '${body['error'] ?? 'Erreur ${res.statusCode}'}',
      );
      }
    } catch (_) {
      if (mounted) {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: 'Impossible de terminer l\'intervention',
      );
      }
    }
  }

  Future<bool> _confirmCashPayment(_RequestItem item) async {
    try {
      int expected = int.tryParse(item.amount.replaceAll(RegExp(r'[^0-9]'), '')) ?? 0;
      try {
        final qResp = await babifixAuthGet(
          '/api/reservations/${Uri.encodeComponent(item.reference)}/payment/quote',
        );
        if (qResp.statusCode == 200) {
          final qData = jsonDecode(qResp.body) as Map<String, dynamic>;
          final rem = ((qData['cash_remainder'] ?? qData['solde_restant'] ?? qData['montant_restant']) as num?)?.round();
          if (rem != null && rem > 0) expected = rem;
        }
      } catch (_) {}
      if (!mounted) return false;
      final amtCtl = TextEditingController(text: expected > 0 ? '$expected' : '');
      final confirmedAmt = await showDialog<int>(
        context: context,
        builder: (ctx) => AlertDialog.adaptive(
          title: const Text('Confirmation montant espèces'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Montant exact attendu au devis : ${expected > 0 ? "$expected FCFA" : item.amount}.',
                style: const TextStyle(fontSize: 13),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: amtCtl,
                keyboardType: TextInputType.number,
                decoration: const InputDecoration(
                  labelText: 'Montant exact reçu (FCFA)',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: const Text('Annuler'),
            ),
            FilledButton(
              onPressed: () {
                final val = int.tryParse(amtCtl.text.replaceAll(RegExp(r'[^0-9]'), ''));
                Navigator.pop(ctx, val);
              },
              child: const Text('Confirmer exact'),
            ),
          ],
        ),
      );
      if (confirmedAmt == null || confirmedAmt <= 0) return false;
      try {
        final res = await babifixAuthPost(
          '/api/prestataire/requests/${Uri.encodeComponent(item.reference)}/cash-confirm',
          body: jsonEncode({'amount_fcfa': confirmedAmt}),
        );
        if (res.statusCode == 200) {
          if (mounted) {
            final body = jsonDecode(res.body) as Map<String, dynamic>;
            final cfs = '${body['cash_flow_status'] ?? 'validated'}';
            setState(() {
              item.cashFlowStatus = cfs;
              item.soldeValide = cfs == 'validated';
              item.status = _RequestsScreenState._bucketFromApi(
                item.apiStatus,
                paymentType: item.paymentType,
                cashFlowStatus: cfs,
                soldeValide: item.soldeValide,
              );
            });
            showBabifixToast(
              context,
              type: BabifixToastType.success,
              message: 'Especes confirmees : paiement valide et mission cloturee.',
            );
            babifixReservationsTick.value++;
            unawaited(_loadRequests(silent: true));
          }
          return true;
        }
        if (mounted) {
          final msg = apiErrorMessage(res.body) ?? 'Erreur ${res.statusCode}';
          showBabifixToast(
            context,
            type: BabifixToastType.error,
            message: msg,
          );
        }
        return false;
      } on SocketException {
        await OfflineMissionQueue.instance.enqueueCashConfirm(
          reference: item.reference,
          amountFcfa: confirmedAmt,
        );
        if (mounted) {
          showBabifixToast(
            context,
            type: BabifixToastType.info,
            message: 'Hors connexion : confirmation especes ($confirmedAmt FCFA) enregistree et mise en file d\'attente.',
          );
        }
        return true;
      } on TimeoutException {
        await OfflineMissionQueue.instance.enqueueCashConfirm(
          reference: item.reference,
          amountFcfa: confirmedAmt,
        );
        if (mounted) {
          showBabifixToast(
            context,
            type: BabifixToastType.info,
            message: 'Reseau lent : confirmation especes ($confirmedAmt FCFA) sauvegardee hors-ligne.',
          );
        }
        return true;
      }
    } catch (_) {
      if (mounted) {
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: 'Confirmation impossible. Verifiez votre saisie.',
        );
      }
      return false;
    }
  }
}

// ── Modèle de données pour une demande de réservation ───────────────────────
class _RequestItem {
  final String reference;
  final String client;
  final String service;
  final String date;
  final String hour;
  final String amount;
  final String address;

  /// True tant que le presta n'est pas engagé : l'adresse affichée est
  /// approximative (commune, ville) pour protéger le client.
  final bool addressIsApproximate;

  /// Distance estimée (km) entre le prestataire et le lieu de la demande.
  /// null si non calculable (coordonnées manquantes / hors zone).
  final double? distanceKm;

  /// Réponses du client aux questions dynamiques de la catégorie (Phase 2).
  /// Format auto-descriptif {key: {label, value, unit?}}. Vide si aucune.
  final Map<String, dynamic> reponsesExigences;

  /// Caution de visite (Phase 3). `cautionMontant` > 0 est la SEULE preuve
  /// qu'une visite a réellement été demandée pour cette réservation — les
  /// bannières caution/visite ne doivent jamais s'afficher sans ça, même si
  /// cautionPayee/visiteEffectuee valent true par erreur (données de test,
  /// incohérence) : on ne mélange pas cette option à un job qui ne l'a pas.
  final double cautionMontant;
  final bool cautionPayee;
  final bool visiteEffectuee;
  final String description;
  final double rating;

  /// pending | active | completed | refused
  late String status;

  /// Statut brut API (En attente, Confirmee, En cours, Terminee, Annulee)
  late String apiStatus;
  late String paymentType;
  late String mobileMoneyOperator;
  late String cashFlowStatus;

  /// Le prestataire a déjà noté le client pour cette réservation.
  final bool clientRated;

  /// Message du client décrivant le problème
  final String clientMessage;

  /// Nature de la demande, libellé prêt à afficher (« Rénovation », « Panne »…).
  /// Vide si le client ne l'a pas précisée.
  final String demandeTypeLabel;

  /// Note vocale du client décrivant le besoin (URL). Vide si absente.
  final String audioProbleme;

  /// Courte vidéo du client montrant le problème (URL). Vide si absente.
  final String videoProbleme;

  /// Photos envoyées par le client (base64 data URI ou URL HTTP)
  final List<String> clientPhotos;

  /// ID numérique pour les endpoints devis
  final int? bookingId;

  /// Exigences du client
  final String disponibilitesClient;
  final bool isUrgent;
  final bool sosMode;
  final bool sosIsNight;
  final int sosFeeFcfa;
  final String sosSector;
  final bool sosUnclaimed;
  final double? prixPropose;

  /// Motif fourni par le client s'il a refusé le devis précédent.
  final String devisRefusMotif;

  /// Acompte verse par le client ? Tant que c'est faux, le bouton
  /// « Demarrer la prestation » reste grise.
  final bool acompteValide;

  /// Solde / paiement especes integralement valide ?
  bool soldeValide;

  /// Date prévue (ISO yyyy-mm-dd) choisie par le client au créneau. Vide si le
  /// client n'a pas choisi de date → la prestation est pour « aujourd'hui ».
  final String scheduledDate;

  /// Chrono de la prestation : début (Démarrer) et fin (Terminé). Sert à
  /// afficher la durée — preuve horodatée. Mutable pour afficher le chrono
  /// instantanément dès que le presta démarre (sans attendre le rechargement).
  DateTime? interventionStartedAt;
  final DateTime? prestationTermineeAt;

  /// Adresse structurée pro (chacun affiché avec son icône colorée).
  final String addressStreet;
  final String addressQuartier;
  final String addressVille;
  final String addressPays;
  final String addressRepere;
  final double? addressLat;
  final double? addressLon;
  final Map<String, dynamic>? hardwarePickup;

  _RequestItem({
    required this.reference,
    required this.client,
    required this.service,
    required this.date,
    required this.hour,
    required this.amount,
    required this.address,
    this.addressIsApproximate = false,
    this.distanceKm,
    this.reponsesExigences = const {},
    this.cautionMontant = 0,
    this.cautionPayee = false,
    this.visiteEffectuee = false,
    required this.description,
    required this.rating,
    required this.status,
    this.apiStatus = 'En attente',
    this.paymentType = '',
    this.mobileMoneyOperator = '',
    this.cashFlowStatus = '',
    this.acompteValide = false,
    this.soldeValide = false,
    this.scheduledDate = '',
    this.clientRated = false,
    this.clientMessage = '',
    this.demandeTypeLabel = '',
    this.audioProbleme = '',
    this.videoProbleme = '',
    this.clientPhotos = const [],
    this.bookingId,
    this.disponibilitesClient = '',
    this.isUrgent = false,
    this.sosMode = false,
    this.sosIsNight = false,
    this.sosFeeFcfa = 0,
    this.sosSector = '',
    this.sosUnclaimed = false,
    this.prixPropose,
    this.devisRefusMotif = '',
    this.interventionStartedAt,
    this.prestationTermineeAt,
    this.addressStreet = '',
    this.addressQuartier = '',
    this.addressVille = '',
    this.addressPays = '',
    this.addressRepere = '',
    this.addressLat,
    this.addressLon,
    this.hardwarePickup,
  });
}

// ── Widget d'image sécurisé : gère base64, HTTP et fichier local ──────────────
class _SafeImage extends StatelessWidget {
  const _SafeImage({required this.src, this.size = 80});
  final String src;
  final double size;

  /// Bytes décodés, mis en cache par source.
  ///
  /// POURQUOI : `base64Decode` s'exécutait dans `build()`, donc à CHAQUE frame
  /// de scroll de la liste, et renvoyait un NOUVEAU Uint8List à chaque fois.
  /// `Image.memory` identifie une image par l'objet de bytes : un nouvel objet
  /// = cache Flutter inutile = re-décodage permanent de plusieurs Mo pendant le
  /// scroll → saturation mémoire → ÉCRAN NOIR. En réutilisant la MÊME instance,
  /// le cache image fait enfin son travail.
  /// (Dans un écran de détail, construit une seule fois, le bug ne se voyait
  /// pas : d'où un écran noir uniquement dans la liste.)
  static final Map<String, Uint8List> _bytesCache = <String, Uint8List>{};

  static Uint8List? _decodeCached(String src) {
    final hit = _bytesCache[src];
    if (hit != null) return hit;
    try {
      final bytes = base64Decode(src.split(',').last);
      // Borne mémoire : on ne garde pas indéfiniment les photos parcourues.
      if (_bytesCache.length > 60) _bytesCache.clear();
      _bytesCache[src] = bytes;
      return bytes;
    } catch (_) {
      return null;
    }
  }

  static Widget _placeholder(double sz) => Container(
    width: sz,
    height: sz,
    decoration: BoxDecoration(
      color: const Color(0xFF152A45),
      borderRadius: BorderRadius.circular(8),
    ),
    child: const Icon(Icons.photo_outlined, color: Color(0xFF64748B), size: 28),
  );

  @override
  Widget build(BuildContext context) {
    if (src.isEmpty) return _placeholder(size);

    // Décodage à la taille d'AFFICHAGE (×3 pour la densité écran) au lieu de la
    // pleine résolution : une CNI de plusieurs Mo décodée en entier sature la
    // mémoire GPU au scroll → écran noir. cacheWidth/Height corrige ça.
    final int decodePx = (size * 3).round();

    // Cas 1 : data URI base64 — bytes décodés UNE fois puis réutilisés.
    if (src.startsWith('data:image/')) {
      final bytes = _decodeCached(src.replaceAll(RegExp(r'\s+'), ''));
      if (bytes == null) return _placeholder(size);
      return Image.memory(
        bytes,
        width: size,
        height: size,
        fit: BoxFit.cover,
        cacheWidth: decodePx,
        cacheHeight: decodePx,
        gaplessPlayback: true,
        errorBuilder: (_, __, ___) => _placeholder(size),
      );
    }

    // Cas 2 : URL réseau absolue ou relative (/media/...)
    if (src.startsWith('http://') ||
        src.startsWith('https://') ||
        src.startsWith('/media/') ||
        src.startsWith('media/')) {
      final resolved = MediaApi.absolute(src);
      return Image.network(
        resolved,
        width: size,
        height: size,
        fit: BoxFit.cover,
        cacheWidth: decodePx,
        cacheHeight: decodePx,
        gaplessPlayback: true,
        loadingBuilder: (_, child, progress) => progress == null
            ? child
            : Container(
                width: size,
                height: size,
                decoration: BoxDecoration(
                  color: const Color(0xFFE2E8F0),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: const Center(
                  child: BabifixRingLoader.cyan(size: 28),
                ),
              ),
        errorBuilder: (_, __, ___) => _placeholder(size),
      );
    }

    // Cas 3 : chemin fichier local
    try {
      final file = File(src);
      if (file.existsSync()) {
        return Image.file(
          file,
          width: size,
          height: size,
          fit: BoxFit.cover,
          cacheWidth: decodePx,
          cacheHeight: decodePx,
          errorBuilder: (_, __, ___) => _placeholder(size),
        );
      }
    } catch (_) {}

    return _placeholder(size);
  }
}

class _TagPremium extends StatelessWidget {
  const _TagPremium({required this.text});
  final String text;

  @override
  Widget build(BuildContext context) {
    final t = text.toLowerCase();
    late Color bg;
    late Color fg;
    if (t.contains('attente')) {
      bg = const Color(0xFFF59E0B).withValues(alpha: 0.15);
      fg = const Color(0xFFF59E0B);
    } else if (t.contains('annul')) {
      bg = BabifixDesign.error.withValues(alpha: 0.15);
      fg = BabifixDesign.error;
    } else if (t.contains('termin')) {
      bg = BabifixDesign.success.withValues(alpha: 0.15);
      fg = BabifixDesign.success;
    } else if (t.contains('cours')) {
      bg = const Color(0xFF818CF8).withValues(alpha: 0.15);
      fg = const Color(0xFF818CF8);
    } else if (t.contains('confirm')) {
      bg = const Color(0xFF60A5FA).withValues(alpha: 0.15);
      fg = const Color(0xFF60A5FA);
    } else if (t.contains('devis')) {
      bg = BabifixDesign.cyan.withValues(alpha: 0.15);
      fg = BabifixDesign.cyan;
    } else if (t.contains('demande')) {
      bg = const Color(0xFF94A3B8).withValues(alpha: 0.15);
      fg = const Color(0xFF94A3B8);
    } else {
      bg = const Color(0x1AFFFFFF);
      fg = const Color(0xFF94A3B8);
    }
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(20),
      ),
      child: Text(
        text,
        style: TextStyle(fontSize: 11, color: fg, fontWeight: FontWeight.w700),
      ),
    );
  }
}

class _KanbanStep {
  final String label;
  final int count;
  final IconData icon;
  final Color color;
  final String? bucket;
  _KanbanStep({required this.label, required this.count, required this.icon, required this.color, this.bucket});
}
