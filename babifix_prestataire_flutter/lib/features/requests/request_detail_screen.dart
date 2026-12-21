import 'package:http/http.dart' as http;
import '../../babifix_api_config.dart';
import '../../shared/auth_utils.dart';
import '../../shared/widgets/babifix_page_route.dart';
import 'devis_kanban_editor_screen.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:qr_flutter/qr_flutter.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../babifix_design_system.dart';
import '../../shared/error_utils.dart';
import '../../shared/services/babifix_remote_config.dart';
import '../../shared/services/offline_mission_queue.dart';
import '../../services/call_service.dart';
import '../../services/babifix_api.dart';
import '../../shared/widgets/babifix_snackbar.dart';
import '../../shared/widgets/payment_method_logo.dart';
import '../../shared/widgets/babifix_mini_map.dart';
import '../../shared/widgets/babifix_voice_note.dart';
import '../../shared/widgets/inline_problem_video_player.dart';
import '../call/call_history_screen.dart';
import 'client_journal_viewer.dart';
import 'execution_actions_widget.dart';
import 'lot2b_pro_widgets.dart';
import '../../shared/widgets/babifix_ring_loader.dart';

class RequestDetailScreen extends StatefulWidget {
  const RequestDetailScreen({
    super.key,
    required this.reference,
    required this.client,
    required this.service,
    required this.date,
    required this.hour,
    required this.amount,
    required this.address,
    required this.description,
    required this.apiStatus,
    required this.paymentType,
    required this.mobileMoneyOperator,
    required this.rating,
    required this.clientMessage,
    required this.clientPhotos,
    required this.disponibilitesClient,
    required this.isUrgent,
    required this.prixPropose,
    this.addressStreet = '',
    this.addressQuartier = '',
    this.addressVille = '',
    this.addressPays = '',
    this.addressRepere = '',
    this.addressLat,
    this.addressLon,
    this.addressIsApproximate = true,
    this.distanceKm,
    this.reponsesExigences = const {},
    this.cautionMontant = 0,
    this.cautionPayee = false,
    this.visiteEffectuee = false,
    this.scheduledDate = '',
    this.audioProbleme = '',
    this.videoProbleme = '',
    this.sosMode = false,
    this.sosIsNight = false,
    this.sosFeeFcfa = 0,
    this.sosSector = '',
    this.sosUnclaimed = false,
    this.hardwarePickup,
  });

  final String reference;
  final String client;
  final String service;
  final String date;
  final String hour;
  final String amount;
  final String address;
  final String description;
  final String apiStatus;
  final String paymentType;
  final String mobileMoneyOperator;
  final double rating;
  final String clientMessage;
  final List<String> clientPhotos;
  final String disponibilitesClient;
  final bool isUrgent;
  final double? prixPropose;

  // Adresse structurée : affichée joliment avec une icône par champ.
  final String addressStreet;
  final String addressQuartier;
  final String addressVille;
  final String addressPays;
  final String addressRepere;
  final double? addressLat;
  final double? addressLon;
  final bool addressIsApproximate;

  /// Distance estimée (km) entre le prestataire et le lieu de la demande.
  final double? distanceKm;

  /// Réponses du client aux questions dynamiques de la catégorie (Phase 2).
  /// Format {key: {label, value, unit?}}.
  final Map<String, dynamic> reponsesExigences;

  /// Caution de visite (Phase 3). `cautionMontant` > 0 est la seule preuve
  /// qu'une visite a réellement été demandée (voir requests_screen.dart).
  final double cautionMontant;
  final bool cautionPayee;
  final bool visiteEffectuee;

  /// Date prévue (ISO yyyy-mm-dd) choisie par le client : pour bloquer le
  /// bouton « Démarrer » avant le jour J.
  final String scheduledDate;

  /// Note vocale du client décrivant le besoin (URL). Vide si absente.
  final String audioProbleme;

  /// Courte vidéo du client montrant le problème (URL). Vide si absente.
  final String videoProbleme;

  final bool sosMode;
  final bool sosIsNight;
  final int sosFeeFcfa;
  final String sosSector;
  final bool sosUnclaimed;
  final Map<String, dynamic>? hardwarePickup;

  @override
  State<RequestDetailScreen> createState() => _RequestDetailScreenState();
}

class _RequestDetailScreenState extends State<RequestDetailScreen> {
  bool _isSubmitting = false;
  late String _currentStatus;
  late bool _sosUnclaimed;
  Map<String, dynamic>? _hardwarePickup;
  bool _verifyingPickup = false;
  bool _syncingOffline = false;

  String get reference => widget.reference;
  String get client => widget.client;
  String get service => widget.service;
  String get date => widget.date;
  String get hour => widget.hour;
  String get amount => widget.amount;
  String get address => widget.address;
  String get description => widget.description;
  String get apiStatus => _currentStatus;
  String get paymentType => widget.paymentType;
  String get mobileMoneyOperator => widget.mobileMoneyOperator;
  double get rating => widget.rating;
  String get clientMessage => widget.clientMessage;
  List<String> get clientPhotos => widget.clientPhotos;
  String get disponibilitesClient => widget.disponibilitesClient;
  bool get isUrgent => widget.isUrgent;
  double? get prixPropose => widget.prixPropose;
  String get addressStreet => widget.addressStreet;
  String get addressQuartier => widget.addressQuartier;
  String get addressVille => widget.addressVille;
  String get addressPays => widget.addressPays;
  String get addressRepere => widget.addressRepere;
  double? get addressLat => widget.addressLat;
  double? get addressLon => widget.addressLon;
  bool get addressIsApproximate => widget.addressIsApproximate;
  double? get distanceKm => widget.distanceKm;
  Map<String, dynamic> get reponsesExigences => widget.reponsesExigences;
  double get cautionMontant => widget.cautionMontant;
  bool get cautionPayee => widget.cautionPayee;
  bool get visiteEffectuee => widget.visiteEffectuee;
  String get scheduledDate => widget.scheduledDate;
  String get audioProbleme => widget.audioProbleme;
  String get videoProbleme => widget.videoProbleme;

  @override
  void initState() {
    super.initState();
    _currentStatus = widget.apiStatus;
    _sosUnclaimed = widget.sosUnclaimed;
    _hardwarePickup = widget.hardwarePickup != null
        ? Map<String, dynamic>.from(widget.hardwarePickup!)
        : null;
    unawaited(OfflineMissionQueue.instance.init());
    if (_currentStatus == 'DEMANDE_ENVOYEE' || _currentStatus == 'En attente') {
      unawaited(
        ReservationApi.ackDispatch(widget.reference)
            .then((_) => null)
            .catchError((_) => null),
      );
    }
  }

  Future<void> _verifyHardwarePickup() async {
    final code = (_hardwarePickup?['pickup_code'] ?? '').toString().trim();
    if (code.isEmpty || _verifyingPickup) return;
    setState(() => _verifyingPickup = true);
    try {
      final partnerId = (_hardwarePickup?['partner_id'] as num?)?.toInt();
      final res = await HardwareApi.verifyPickup(
        pickupCode: code,
        partnerId: partnerId,
      );
      if (!mounted) return;
      setState(() {
        _verifyingPickup = false;
        _hardwarePickup = {
          ...?_hardwarePickup,
          'statut': res['statut'] ?? 'PENDING',
          'pickup_verified': true,
        };
      });
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Retrait quincaillerie valide ($code).',
      );
    } on BabifixApiException catch (e) {
      if (!mounted) return;
      setState(() => _verifyingPickup = false);
      showBabifixToast(context, type: BabifixToastType.error, message: e.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _verifyingPickup = false);
      showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: 'Erreur reseau lors de la verification retrait.',
      );
    }
  }

  Future<void> _syncOfflineQueueNow() async {
    if (_syncingOffline) return;
    setState(() => _syncingOffline = true);
    final n = await OfflineMissionQueue.instance.syncAll();
    if (!mounted) return;
    setState(() => _syncingOffline = false);
    showBabifixToast(
      context,
      type: n > 0 ? BabifixToastType.success : BabifixToastType.info,
      message: n > 0
          ? '$n preuve(s) hors-ligne synchronisee(s) avec succes.'
          : 'Connexion toujours indisponible : preuves conservees en attente.',
    );
  }

  Future<void> _openOfflineArrivalFallback() async {
    final ctrl = TextEditingController();
    final qr = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Arrivee sur site (mode hors-ligne)'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Scannez ou saisissez le code QR / code mission affiche sur le telephone du client. Il sera synchronise automatiquement des retour du reseau.',
              style: TextStyle(fontSize: 13),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: ctrl,
              decoration: const InputDecoration(
                labelText: 'Code QR ou reference mission',
                hintText: 'Ex : ARR-XXXX ou RES-XXXX',
                border: OutlineInputBorder(),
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
            onPressed: () => Navigator.pop(ctx, ctrl.text.trim()),
            child: const Text('Enregistrer localement'),
          ),
        ],
      ),
    );
    if (qr == null || qr.isEmpty) return;
    await OfflineMissionQueue.instance.enqueueArrivalQr(
      reference: widget.reference,
      qrCode: qr,
    );
    await OfflineMissionQueue.instance.syncAll();
    if (!mounted) return;
    showBabifixToast(
      context,
      type: BabifixToastType.success,
      message: 'Arrivee enregistree localement et en attente de synchronisation.',
    );
  }

  Future<void> _claimSos() async {
    if (_isSubmitting) return;
    setState(() => _isSubmitting = true);
    try {
      await DevisApi.claimSos(widget.reference);
      if (!mounted) return;
      setState(() {
        _isSubmitting = false;
        _sosUnclaimed = false;
        _currentStatus = 'DEVIS_EN_COURS';
      });
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Mission SOS attribuee ! Preparez votre devis pour le client.',
      );
    } on BabifixApiException catch (e) {
      if (!mounted) return;
      setState(() => _isSubmitting = false);
      showBabifixToast(
        context,
        type: BabifixToastType.warning,
        message: e.message,
      );
      if (e.statusCode == 409 || e.statusCode == 410) {
        Navigator.of(context).pop(true);
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isSubmitting = false);
        showBabifixToast(context, type: BabifixToastType.error, message: userFriendlyError(e));
      }
    }
  }

  bool get _isPending {
    final s = _currentStatus.trim().toLowerCase();
    return s == 'demande_envoyee' ||
        s == 'en attente' ||
        s == 'pending' ||
        s == 'nouveau';
  }

  bool get _isDevisPending {
    final s = _currentStatus.trim().toUpperCase();
    return s == 'DEVIS_EN_COURS';
  }

  bool get _canStartIntervention {
    final s = _currentStatus.trim().toUpperCase();
    return s == 'DEVIS_ACCEPTE' ||
        s == 'CONFIRMEE' ||
        s == 'PAID' ||
        s == 'ASSIGNED';
  }

  bool get _isInProgress {
    final s = _currentStatus.trim().toUpperCase();
    return s == 'INTERVENTION_EN_COURS' || s == 'IN_PROGRESS';
  }

  Future<void> _demarrerIntervention() async {
    if (_isSubmitting) return;
    setState(() => _isSubmitting = true);
    try {
      final res = await ReservationApi.demarrer(widget.reference);
      if (res['error'] == 'acompte_required') {
        if (!mounted) return;
        final due = (res['amount_due_online'] as num?)?.toInt() ?? 0;
        await showDialog(
          context: context,
          builder: (ctx) => AlertDialog(
            title: const Text('Acompte client en attente'),
            content: Text(
              "Le client n'a pas encore versé l'acompte sécurisé (" + due.toString() + " FCFA). "
              "L'intervention pourra demarrer des que la consignation sera validee.",
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(ctx),
                child: const Text('Compris'),
              ),
            ],
          ),
        );
        return;
      }
      setState(() => _currentStatus = 'INTERVENTION_EN_COURS');
      if (mounted) {
        showBabifixToast(
          context,
          type: BabifixToastType.success,
          message: 'En route ! Le client a ete notifie de votre depart.',
        );
      }
    } catch (e) {
      if (mounted) {
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: userFriendlyError(e),
        );
      }
    } finally {
      if (mounted) setState(() => _isSubmitting = false);
    }
  }

  Future<void> _decide(String decision) async {
    if (_isSubmitting) return;
    if (decision == 'refuse') {
      final confirm = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
          title: const Text('Refuser la demande ?'),
          content: const Text(
            'Souhaitez-vous refuser cette demande ? Le client sera notifié pour pouvoir solliciter un autre prestataire.',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Retour'),
            ),
            ElevatedButton(
              style: ElevatedButton.styleFrom(
                backgroundColor: const Color(0xFFEF4444),
                foregroundColor: Colors.white,
              ),
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Refuser la demande'),
            ),
          ],
        ),
      );
      if (confirm != true) return;
    }

    setState(() => _isSubmitting = true);
    try {
      final res = await babifixAuthPost(
        '/api/prestataire/requests/${Uri.encodeComponent(widget.reference)}/decision',
        body: jsonEncode({'decision': decision}),
      );

      if (!mounted) return;
      setState(() => _isSubmitting = false);

      if (res.statusCode == 200) {
        if (decision == 'accept') {
          setState(() => _currentStatus = 'DEVIS_EN_COURS');
          showBabifixToast(
            context,
            message: 'Demande acceptée ! Ouverture du devis...',
            type: BabifixToastType.success,
          );
          await Navigator.of(context).push<void>(
            babifixRoute(
              (_) => DevisKanbanEditorScreen(
                reservationReference: widget.reference,
                reservationTitle: service,
                clientName: client,
                clientProblem: clientMessage,
                clientPhotos: clientPhotos,
                reponsesExigences: reponsesExigences,
              ),
            ),
          );
          if (mounted) Navigator.of(context).pop(true);
        } else {
          showBabifixToast(
            context,
            message: 'Demande refusée.',
            type: BabifixToastType.info,
          );
          Navigator.of(context).pop(true);
        }
      } else {
        showBabifixToast(
          context,
          message: 'Erreur lors du traitement (${res.statusCode})',
          type: BabifixToastType.error,
        );
      }
    } catch (e) {
      if (mounted) {
        setState(() => _isSubmitting = false);
        showBabifixToast(
          context,
          message: 'Erreur réseau : $e',
          type: BabifixToastType.error,
        );
      }
    }
  }

  Widget? _buildBottomActions(BuildContext context) {
    final surfaceBg = BabifixDesign.surfaceOf(context);
    final borderColor = BabifixDesign.borderOf(context);
    final isLight = Theme.of(context).brightness == Brightness.light;
    if (_sosUnclaimed && _isPending) {
      return Container(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
        decoration: BoxDecoration(
          color: surfaceBg,
          border: const Border(top: BorderSide(color: Color(0xFFC2410C), width: 2)),
        ),
        child: SafeArea(
          top: false,
          child: SizedBox(
            width: double.infinity,
            child: FilledButton.icon(
              onPressed: _isSubmitting ? null : _claimSos,
              style: FilledButton.styleFrom(
                backgroundColor: const Color(0xFFC2410C),
                foregroundColor: Colors.white,
                padding: const EdgeInsets.symmetric(vertical: 15),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(12),
                ),
              ),
              icon: _isSubmitting
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        valueColor: AlwaysStoppedAnimation<Color>(Colors.white),
                      ),
                    )
                  : const Icon(Icons.emergency_share_rounded, size: 20),
              label: Text(
                _isSubmitting
                    ? 'Attribution en cours...'
                    : 'Prendre la mission SOS (${widget.sosFeeFcfa} FCFA)',
                style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15),
              ),
            ),
          ),
        ),
      );
    }
    if (_isPending) {
      return Container(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
        decoration: BoxDecoration(
          color: surfaceBg,
          border: Border(top: BorderSide(color: borderColor, width: 1.2)),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: isLight ? 0.06 : 0.22),
              offset: const Offset(0, -4),
              blurRadius: 16,
            ),
          ],
        ),
        child: SafeArea(
          top: false,
          child: Row(
            children: [
              Expanded(
                flex: 2,
                child: OutlinedButton.icon(
                  onPressed: _isSubmitting ? null : () => _decide('refuse'),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: const Color(0xFFDC2626),
                    side: const BorderSide(color: Color(0xFFDC2626), width: 1.2),
                    padding: const EdgeInsets.symmetric(vertical: 14),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                  icon: const Icon(Icons.close_rounded, size: 18),
                  label: const Text(
                    'Refuser',
                    style: TextStyle(fontWeight: FontWeight.w700),
                  ),
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                flex: 3,
                child: FilledButton.icon(
                  onPressed: _isSubmitting ? null : () => _decide('accept'),
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFF059669),
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(vertical: 14),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                    elevation: 0,
                  ),
                  icon: _isSubmitting
                      ? const SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(
                            strokeWidth: 2,
                            valueColor: AlwaysStoppedAnimation<Color>(Colors.white),
                          ),
                        )
                      : const Icon(Icons.check_circle_rounded, size: 18),
                  label: Text(
                    _isSubmitting ? 'Validation...' : 'Accepter la demande',
                    style: const TextStyle(fontWeight: FontWeight.w700),
                  ),
                ),
              ),
            ],
          ),
        ),
      );
    }

    if (_isDevisPending) {
      return Container(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
        decoration: BoxDecoration(
          color: surfaceBg,
          border: Border(top: BorderSide(color: borderColor, width: 1.2)),
        ),
        child: SafeArea(
          top: false,
          child: SizedBox(
            width: double.infinity,
            child: FilledButton.icon(
              onPressed: () => Navigator.of(context).push<void>(
                babifixRoute(
                  (_) => DevisKanbanEditorScreen(
                    reservationReference: widget.reference,
                    reservationTitle: service,
                    clientName: client,
                    clientProblem: clientMessage,
                    clientPhotos: clientPhotos,
                    reponsesExigences: reponsesExigences,
                  ),
                ),
              ),
              style: FilledButton.styleFrom(
                backgroundColor: const Color(0xFF0284C7),
                foregroundColor: Colors.white,
                padding: const EdgeInsets.symmetric(vertical: 14),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(12),
                ),
              ),
              icon: const Icon(Icons.edit_note_rounded, size: 20),
              label: const Text(
                'Rédiger / Modifier le devis',
                style: TextStyle(fontWeight: FontWeight.w700),
              ),
            ),
          ),
        ),
      );
    }

    if (_canStartIntervention) {
      return Container(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
        decoration: BoxDecoration(
          color: surfaceBg,
          border: Border(top: BorderSide(color: borderColor, width: 1.2)),
          boxShadow: [
            BoxShadow(
              color: Colors.black.withValues(alpha: isLight ? 0.06 : 0.22),
              offset: const Offset(0, -4),
              blurRadius: 16,
            ),
          ],
        ),
        child: SafeArea(
          top: false,
          child: SizedBox(
            width: double.infinity,
            child: FilledButton.icon(
              onPressed: _isSubmitting ? null : _demarrerIntervention,
              style: FilledButton.styleFrom(
                backgroundColor: const Color(0xFFE87722),
                foregroundColor: Colors.white,
                padding: const EdgeInsets.symmetric(vertical: 14),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(12),
                ),
                elevation: 0,
              ),
              icon: _isSubmitting
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        valueColor: AlwaysStoppedAnimation<Color>(Colors.white),
                      ),
                    )
                  : const Icon(Icons.directions_car_rounded, size: 20),
              label: Text(
                _isSubmitting
                    ? 'Notification en cours...'
                    : 'Je pars en intervention (En route)',
                style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15),
              ),
            ),
          ),
        ),
      );
    }

    if (_isInProgress) {
      final greenFg = isLight ? const Color(0xFF15803D) : const Color(0xFF34D399);
      return Container(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 20),
        decoration: BoxDecoration(
          color: surfaceBg,
          border: Border(top: BorderSide(color: borderColor, width: 1.2)),
        ),
        child: SafeArea(
          top: false,
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
            decoration: BoxDecoration(
              color: const Color(0xFF059669).withValues(alpha: 0.12),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(
                color: const Color(0xFF059669).withValues(alpha: 0.35),
              ),
            ),
            child: Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Icon(Icons.build_circle_rounded, color: greenFg, size: 20),
                const SizedBox(width: 8),
                Text(
                  'Intervention en cours chez le client',
                  style: TextStyle(
                    color: greenFg,
                    fontWeight: FontWeight.w700,
                    fontSize: 14,
                  ),
                ),
              ],
            ),
          ),
        ),
      );
    }

    return null;
  }

  @override
  Widget build(BuildContext context) {
    final bottomActions = _buildBottomActions(context);
    final theme = Theme.of(context);
    final isLight = theme.brightness == Brightness.light;
    final scaffoldBg = theme.scaffoldBackgroundColor;
    final textPrimary = BabifixDesign.textPrimaryOf(context);
    final textMuted = BabifixDesign.textMutedOf(context);
    final surfaceBg = BabifixDesign.surfaceOf(context);
    final borderColor = BabifixDesign.borderOf(context);
    return Scaffold(
      backgroundColor: scaffoldBg,
      bottomNavigationBar: bottomActions == null
          ? null
          : SafeArea(
              top: false,
              bottom: true,
              child: bottomActions,
            ),
      body: CustomScrollView(
        slivers: [
          SliverAppBar(
            pinned: true,
            backgroundColor: isLight ? surfaceBg : scaffoldBg,
            foregroundColor: textPrimary,
            elevation: 0,
            scrolledUnderElevation: 0,
            leading: IconButton(
              onPressed: () => Navigator.pop(context),
              icon: Icon(Icons.arrow_back, color: textPrimary),
            ),
            title: Text(
              'Demande $reference',
              style: TextStyle(
                fontSize: 17,
                fontWeight: FontWeight.w800,
                color: textPrimary,
              ),
            ),
          ),
          SliverPadding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 40),
            sliver: SliverList(
              delegate: SliverChildListDelegate([
                // Status badge
                _StatusBadge(status: apiStatus),
                ValueListenableBuilder<int>(
                  valueListenable: OfflineMissionQueue.instance.pendingCount,
                  builder: (_, pendingCount, __) {
                    if (pendingCount <= 0) return const SizedBox.shrink();
                    return Container(
                      margin: const EdgeInsets.only(top: 12),
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: const Color(0xFFF59E0B).withValues(alpha: 0.14),
                        borderRadius: BorderRadius.circular(14),
                        border: Border.all(
                          color: const Color(0xFFF59E0B).withValues(alpha: 0.45),
                        ),
                      ),
                      child: Row(
                        children: [
                          const Icon(
                            Icons.cloud_off_rounded,
                            color: Color(0xFFF59E0B),
                            size: 20,
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: Text(
                              'Mode hors-ligne : $pendingCount preuve(s) en attente d\'envoi auto.',
                              style: const TextStyle(
                                fontSize: 12.5,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                          const SizedBox(width: 8),
                          TextButton(
                            onPressed: _syncingOffline ? null : _syncOfflineQueueNow,
                            child: Text(_syncingOffline ? '...' : 'Sync'),
                          ),
                        ],
                      ),
                    );
                  },
                ),
                if (_hardwarePickup != null &&
                    '${_hardwarePickup!['pickup_code'] ?? ''}'.isNotEmpty) ...[
                  const SizedBox(height: 14),
                  _SectionCard(
                    icon: Icons.store_mall_directory_rounded,
                    title: 'Bon de Commande Quincaillerie',
                    gradient: const LinearGradient(
                      colors: [Color(0xFFE87722), Color(0xFFC2410C)],
                    ),
                    children: [
                      _InfoRow(
                        label: 'Bon N°',
                        value: '${_hardwarePickup!['bon_commande_ref'] ?? ''}',
                      ),
                      const SizedBox(height: 6),
                      _InfoRow(
                        label: 'Partenaire',
                        value: '${_hardwarePickup!['partner_name'] ?? 'Quincaillerie BABIFIX'}',
                      ),
                      const SizedBox(height: 6),
                      _InfoRow(
                        label: 'Pieces Ligne A',
                        value: '${_hardwarePickup!['montant_fcfa'] ?? 0} FCFA (0 % comm.)',
                      ),
                      const SizedBox(height: 10),
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                        decoration: BoxDecoration(
                          color: const Color(0xFFE87722).withValues(alpha: 0.12),
                          borderRadius: BorderRadius.circular(10),
                          border: Border.all(
                            color: const Color(0xFFE87722).withValues(alpha: 0.4),
                          ),
                        ),
                        child: Row(
                          children: [
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  const Text(
                                    'Code retrait quincaillerie',
                                    style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                                  ),
                                  Text(
                                    '${_hardwarePickup!['pickup_code'] ?? ''}',
                                    style: const TextStyle(
                                      fontSize: 18,
                                      fontWeight: FontWeight.w900,
                                      letterSpacing: 1.5,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                            IconButton(
                              tooltip: 'Copier le code',
                              onPressed: () {
                                Clipboard.setData(
                                  ClipboardData(
                                    text: '${_hardwarePickup!['pickup_code'] ?? ''}',
                                  ),
                                );
                                showBabifixToast(
                                  context,
                                  type: BabifixToastType.info,
                                  message: 'Code retrait copie.',
                                );
                              },
                              icon: const Icon(Icons.copy_rounded, size: 18),
                            ),
                          ],
                        ),
                      ),
                      if (_hardwarePickup!['pickup_verified'] != true) ...[
                        const SizedBox(height: 10),
                        SizedBox(
                          width: double.infinity,
                          child: OutlinedButton.icon(
                            onPressed: _verifyingPickup ? null : _verifyHardwarePickup,
                            icon: const Icon(Icons.qr_code_scanner_rounded, size: 18),
                            label: Text(
                              _verifyingPickup
                                  ? 'Validation en cours...'
                                  : 'Confirmer retrait du materiel',
                            ),
                          ),
                        ),
                      ] else ...[
                        const SizedBox(height: 8),
                        const Text(
                          'Materiel recupere en quincaillerie (verifie)',
                          style: TextStyle(
                            color: Color(0xFF16A34A),
                            fontWeight: FontWeight.w700,
                            fontSize: 12.5,
                          ),
                        ),
                      ],
                    ],
                  ),
                ],
                const SizedBox(height: 20),

                // Client info
                _SectionCard(
                  icon: Icons.person_rounded,
                  title: 'Client',
                  gradient: const LinearGradient(
                    colors: [Color(0xFF38BDF8), Color(0xFF0EA5E9)],
                  ),
                  children: [
                    _InfoRow(label: 'Nom', value: client),
                    const SizedBox(height: 8),
                    _InfoRow(
                      label: 'Note',
                      value: '⭐ ${rating.toStringAsFixed(1)}',
                    ),
                  ],
                ),
                const SizedBox(height: 16),

                // Service info
                _SectionCard(
                  icon: Icons.build_rounded,
                  title: 'Service',
                  gradient: const LinearGradient(
                    colors: [Color(0xFF7C3AED), Color(0xFF7C3AED)],
                  ),
                  children: [
                    _InfoRow(label: 'Type', value: service),
                    const SizedBox(height: 8),
                    if (date.isNotEmpty || hour.isNotEmpty)
                      _InfoRow(
                        label: 'Date / Heure',
                        value: '${date.isNotEmpty ? date : ''} ${hour.isNotEmpty ? 'à $hour' : ''}'.trim(),
                      ),
                  ],
                ),
                const SizedBox(height: 16),

                // ── Adresse d'intervention (affichage structuré pro) ──────
                _AddressCard(
                  street: addressStreet,
                  quartier: addressQuartier,
                  ville: addressVille,
                  pays: addressPays,
                  repere: addressRepere,
                  fallbackLabel: address,
                  lat: addressLat,
                  lon: addressLon,
                  isApproximate: addressIsApproximate,
                  distanceKm: distanceKm,
                ),
                _RequirementsAnswersCard(reponses: reponsesExigences),
                // Carte moderne : emplacement du client (zone cercle si approximative).
                if (addressLat != null && addressLon != null) ...[
                  const SizedBox(height: 12),
                  BabifixMiniMap(
                    lat: addressLat!,
                    lon: addressLon!,
                    height: 170,
                    pinColor: const Color(0xFF0B1B34),
                    pinIcon: Icons.person_pin_circle_rounded,
                    isApproximate: addressIsApproximate,
                  ),
                ],
                const SizedBox(height: 16),

                // Urgency & requirements
                if (isUrgent ||
                    disponibilitesClient.isNotEmpty ||
                    scheduledDate.isNotEmpty ||
                    prixPropose != null) ...[
                  _SectionCard(
                    icon: isUrgent ? Icons.flash_on_rounded : Icons.tune_rounded,
                    title: 'Exigences du client',
                    gradient: LinearGradient(
                      colors: isUrgent
                          ? const [Color(0xFFF87171), Color(0xFFEF4444)]
                          : const [Color(0xFF818CF8), Color(0xFF6366F1)],
                    ),
                    children: [
                      if (isUrgent) ...[
                        _UrgencyBadge(),
                        const SizedBox(height: 12),
                      ],
                      if (disponibilitesClient.isNotEmpty) ...[
                        _InfoRow(
                          label: 'Disponibilités',
                          value: disponibilitesClient,
                          icon: Icons.schedule_rounded,
                        ),
                        const SizedBox(height: 8),
                      ],
                      // Créneau/date choisi par le client (planning). Affiché même
                      // si le texte libre « disponibilités » est vide, sinon le
                      // planning du client n'apparaissait nulle part côté presta.
                      if (scheduledDate.isNotEmpty) ...[
                        _InfoRow(
                          label: 'Date souhaitée',
                          value: scheduledDate.length >= 10
                              ? scheduledDate.substring(0, 10)
                              : scheduledDate,
                          icon: Icons.event_available_rounded,
                        ),
                        const SizedBox(height: 8),
                      ],
                      if (prixPropose != null && prixPropose! > 0)
                        _InfoRow(
                          label: 'Budget proposé',
                          value: '${prixPropose!.toStringAsFixed(0)} FCFA',
                          icon: Icons.monetization_on_rounded,
                          valueColor: const Color(0xFFF59E0B),
                        ),
                    ],
                  ),
                  const SizedBox(height: 16),
                ],

                // Client message / description + note vocale + vidéo
                if (clientMessage.isNotEmpty ||
                    audioProbleme.isNotEmpty ||
                    videoProbleme.isNotEmpty) ...[
                  _SectionCard(
                    icon: Icons.chat_bubble_rounded,
                    title: 'Message du client',
                    gradient: const LinearGradient(
                      colors: [Color(0xFF60A5FA), Color(0xFF4CC9F0)],
                    ),
                    children: [
                      if (clientMessage.isNotEmpty)
                        Builder(
                          builder: (ctx) {
                            final isLight =
                                Theme.of(ctx).brightness == Brightness.light;
                            return Text(
                              clientMessage,
                              style: TextStyle(
                                fontSize: 14,
                                color: isLight
                                    ? const Color(0xFF0F172A)
                                    : const Color(0xFFCBD5E1),
                                height: 1.55,
                                fontWeight: FontWeight.w500,
                              ),
                            );
                          },
                        ),
                      // Note vocale enregistree par le client (lecteur adaptatif clair/sombre).
                      if (audioProbleme.isNotEmpty) ...[
                        if (clientMessage.isNotEmpty) const SizedBox(height: 12),
                        Builder(
                          builder: (ctx) {
                            final isLight =
                                Theme.of(ctx).brightness == Brightness.light;
                            return Container(
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 12, vertical: 10),
                              decoration: BoxDecoration(
                                color: isLight
                                    ? const Color(0xFFEFF6FF)
                                    : const Color(0xFF0F223B),
                                borderRadius: BorderRadius.circular(14),
                                border: Border.all(
                                  color: isLight
                                      ? const Color(0xFFBFDBFE)
                                      : const Color(0xFF1E3A5F),
                                ),
                              ),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Row(
                                    children: [
                                      Icon(
                                        Icons.mic_rounded,
                                        size: 15,
                                        color: isLight
                                            ? const Color(0xFF0284C7)
                                            : const Color(0xFF38BDF8),
                                      ),
                                      const SizedBox(width: 6),
                                      Text(
                                        'Note vocale du client',
                                        style: TextStyle(
                                          fontSize: 11.5,
                                          fontWeight: FontWeight.w700,
                                          color: isLight
                                              ? const Color(0xFF0369A1)
                                              : const Color(0xFF7DD3FC),
                                        ),
                                      ),
                                    ],
                                  ),
                                  const SizedBox(height: 8),
                                  BabifixVoiceNotePlayer(
                                    url: MediaApi.absolute(audioProbleme),
                                    durationSeconds: 0,
                                    isMe: !isLight,
                                    foregroundColor: isLight
                                        ? const Color(0xFF0B1B34)
                                        : Colors.white,
                                    reservationReference: reference,
                                  ),
                                ],
                              ),
                            );
                          },
                        ),
                      ],
                      // Vidéo du problème, filmée par le client (lecteur intégré directement visible).
                      if (videoProbleme.isNotEmpty) ...[
                        if (clientMessage.isNotEmpty || audioProbleme.isNotEmpty)
                          const SizedBox(height: 12),
                        InlineProblemVideoPlayer(
                          url: MediaApi.absolute(videoProbleme),
                          title: 'Vidéo du problème',
                        ),
                      ],
                    ],
                  ),
                  const SizedBox(height: 16),
                ],

                // Photos
                if (clientPhotos.isNotEmpty) ...[
                  _SectionCard(
                    icon: Icons.photo_library_rounded,
                    title: 'Photos du client',
                    subtitle: '${clientPhotos.length} photo(s)',
                    gradient: const LinearGradient(
                      colors: [Color(0xFF22C55E), Color(0xFF22C55E)],
                    ),
                    children: [
                      GridView.builder(
                        shrinkWrap: true,
                        physics: const NeverScrollableScrollPhysics(),
                        gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
                          crossAxisCount: 3,
                          crossAxisSpacing: 8,
                          mainAxisSpacing: 8,
                        ),
                        itemCount: clientPhotos.length,
                        itemBuilder: (ctx, i) => ClipRRect(
                          borderRadius: BorderRadius.circular(10),
                          child: GestureDetector(
                            onTap: () => _showPhotoFullscreen(context, clientPhotos[i]),
                            child: _SafeImage(src: clientPhotos[i], size: 100),
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),
                ],

                // Payment info
                if (paymentType.isNotEmpty) ...[
                  _SectionCard(
                    icon: Icons.payment_rounded,
                    title: 'Paiement',
                    gradient: const LinearGradient(
                      colors: [Color(0xFFF59E0B), Color(0xFFD97706)],
                    ),
                    children: [
                      Row(
                        children: [
                          if (paymentType == 'MOBILE_MONEY' && mobileMoneyOperator.isNotEmpty) ...[
                            BabifixPaymentMethodLogo(
                              methodId: mobileMoneyOperator,
                              height: 28,
                            ),
                            const SizedBox(width: 12),
                          ],
                          Expanded(
                            child: _InfoRow(
                              label: 'Mode',
                              value: _paymentLabel(paymentType, mobileMoneyOperator),
                            ),
                          ),
                        ],
                      ),
                    ],
                  ),
                  const SizedBox(height: 16),
                ],

                // Amount : masqué tant qu'aucun montant réel (évite « 0 FCFA »)
                if (amount.trim().isNotEmpty &&
                    !RegExp(r'^0+(\s|$)').hasMatch(amount.trim()))
                  Container(
                    padding: const EdgeInsets.all(20),
                    decoration: BoxDecoration(
                      color: surfaceBg,
                      borderRadius: BorderRadius.circular(16),
                      border: Border.all(color: borderColor),
                    ),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [
                        Text(
                          'Montant estimé',
                          style: TextStyle(
                            fontSize: 14,
                            color: textMuted,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                        Text(
                          amount,
                          style: TextStyle(
                            fontSize: 22,
                            fontWeight: FontWeight.w800,
                            color: isLight
                                ? BabifixDesign.cyanDeep
                                : const Color(0xFF38BDF8),
                          ),
                        ),
                      ],
                    ),
                  ),
                // Caution réglée : le presta confirme la visite (détermine qui
                // garde la caution en cas d'annulation).
                if (cautionMontant > 0 && cautionPayee && !visiteEffectuee) ...[
                  const SizedBox(height: 14),
                  SizedBox(
                    width: double.infinity,
                    child: FilledButton.icon(
                      onPressed: () => _markVisitDone(context),
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF06B6D4),
                        padding: const EdgeInsets.symmetric(vertical: 13),
                        shape: RoundedRectangleBorder(
                          borderRadius: BorderRadius.circular(13),
                        ),
                      ),
                      icon: const Icon(Icons.fact_check_rounded, size: 20),
                      label: const Text('Visite effectuée',
                          style: TextStyle(fontWeight: FontWeight.w800)),
                    ),
                  ),
                ] else if (cautionMontant > 0 && visiteEffectuee) ...[
                  const SizedBox(height: 14),
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: const Color(0xFF22C55E).withValues(alpha: 0.12),
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: const Row(
                      children: [
                        Icon(Icons.check_circle_rounded,
                            color: Color(0xFF16A34A), size: 20),
                        SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            'Visite effectuée, la caution vous est acquise.',
                            style: TextStyle(
                              fontSize: 12.5,
                              fontWeight: FontWeight.w700,
                              color: Color(0xFF166534),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
                // Actions cycle exécution (démarrer/photos/terminer + escrow status)
                const SizedBox(height: 14),
                ExecutionActionsWidget(
                  reservationReference: reference,
                  statut: apiStatus,
                  scheduledDate: scheduledDate,
                ),
                // Filet H-45 En Route + QR Code dynamique Anti-Apprenti
                if (apiStatus == 'Confirmee' ||
                    apiStatus == 'Confirmée' ||
                    apiStatus == 'DEVIS_ACCEPTE' ||
                    apiStatus == 'INTERVENTION_EN_COURS') ...[
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: () => _confirmEnRoute(context),
                          icon: const Icon(Icons.directions_run_rounded, size: 17),
                          label: const Text('Je suis en route', overflow: TextOverflow.ellipsis),
                        ),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: FilledButton.icon(
                          onPressed: () => _showArrivalQrSheet(context),
                          icon: const Icon(Icons.qr_code_2_rounded, size: 17),
                          label: const Text('QR d\'arrivée', overflow: TextOverflow.ellipsis),
                          style: FilledButton.styleFrom(backgroundColor: BabifixDesign.navy),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  ProLot2bMissionPanel(
                    reservationReference: reference,
                    statut: apiStatus,
                  ),
                ],
                // Bouton "Voir le journal client" : utile dès que la
                // prestation est terminée pour comparer ce que le presta a
                // déclaré et ce que le client en dit.
                if (apiStatus == 'Terminee' ||
                    apiStatus == 'Confirmee' ||
                    apiStatus.toLowerCase().contains('confirm')) ...[
                  const SizedBox(height: 8),
                  SizedBox(
                    width: double.infinity,
                    child: OutlinedButton.icon(
                      onPressed: () => Navigator.of(context).push<void>(
                        babifixRoute(
                          (_) => ClientJournalViewer(
                            reservationReference: reference,
                          ),
                        ),
                      ),
                      icon: const Icon(Icons.menu_book_outlined),
                      label: const Text('Voir le journal du client'),
                    ),
                  ),
                ],
                // Visio-diagnostic + demande d'estimation/visite : uniquement
                // AVANT tout engagement de visite. Dès que la caution est réglée
                // OU la visite effectuée, ces boutons de DEMANDE disparaissent
                // (inutile de re-demander une visite déjà en cours/faite).
                if (addressIsApproximate && !cautionPayee && !visiteEffectuee) ...[
                  if (BabifixRemoteConfig.instance.current.callsEnabled) ...[
                    const SizedBox(height: 12),
                    SizedBox(
                      width: double.infinity,
                      child: FilledButton.icon(
                        onPressed: () => CallService.startOutgoing(
                          context: context,
                          reservationReference: reference,
                          targetName: client,
                          isVideo: true,
                          diagnostic: true,
                        ),
                        style: FilledButton.styleFrom(
                          backgroundColor: const Color(0xFF0E3B2E),
                          padding: const EdgeInsets.symmetric(vertical: 13),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(13),
                          ),
                        ),
                        icon: const Icon(Icons.videocam_rounded, size: 20),
                        label: const Text(
                          'Visio-diagnostic (avant devis)',
                          style: TextStyle(fontWeight: FontWeight.w800),
                        ),
                      ),
                    ),
                    const Padding(
                      padding: EdgeInsets.only(top: 6, left: 4, right: 4),
                      child: Text(
                        'Evaluez le chantier en video avant de proposer un devis. '
                        'Le client recoit un appel et peut decliner.',
                        style: TextStyle(
                          fontSize: 11.5,
                          height: 1.4,
                          color: Color(0xFF94A3B8),
                        ),
                      ),
                    ),
                  ],
                  const SizedBox(height: 10),
                  SizedBox(
                    width: double.infinity,
                    child: OutlinedButton.icon(
                      onPressed: () => _showVisitDialog(context),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: BabifixDesign.textPrimaryOf(context),
                        side: BorderSide(color: BabifixDesign.borderOf(context)),
                        padding: const EdgeInsets.symmetric(vertical: 11),
                      ),
                      icon: const Icon(Icons.home_repair_service_rounded,
                          size: 18),
                      label: const Text('Proposer une visite de diagnostic',
                          style: TextStyle(fontSize: 12.5)),
                    ),
                  ),
                ],
                // Visite proposée mais caution pas encore payée → le presta peut
                // se rétracter (annuler la demande) ; la résa repart en cours.
                if (apiStatus == 'VISITE_DIAGNOSTIC' && !cautionPayee) ...[
                  const SizedBox(height: 8),
                  SizedBox(
                    width: double.infinity,
                    child: OutlinedButton.icon(
                      onPressed: () => _cancelVisit(context),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: const Color(0xFFEF4444),
                        side: const BorderSide(color: Color(0x55EF4444)),
                        padding: const EdgeInsets.symmetric(vertical: 11),
                      ),
                      icon: const Icon(Icons.cancel_outlined, size: 18),
                      label: const Text('Annuler la demande de visite'),
                    ),
                  ),
                ],
                // Appel direct au client + raccourci historique (masques si LiveKit non configure)
                if (BabifixRemoteConfig.instance.current.callsEnabled) ...[
                  const SizedBox(height: 8),
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: () => CallService.startOutgoing(
                            context: context,
                            reservationReference: reference,
                            targetName: client,
                            isVideo: false,
                          ),
                          style: OutlinedButton.styleFrom(
                            foregroundColor: textPrimary,
                            side: BorderSide(color: borderColor),
                          ),
                          icon: const Icon(Icons.call, size: 18),
                          label: const Text('Appeler le client'),
                        ),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: OutlinedButton.icon(
                          onPressed: () => Navigator.of(context).push<void>(
                            babifixRoute(
                              (_) => const CallHistoryScreen(),
                            ),
                          ),
                          style: OutlinedButton.styleFrom(
                            foregroundColor: textPrimary,
                            side: BorderSide(color: borderColor),
                          ),
                          icon: const Icon(Icons.history, size: 18),
                          label: const Text('Mes appels'),
                        ),
                      ),
                    ],
                  ),
                ],
              ]),
            ),
          ),
        ],
      ),
    );
  }

  // ── Demande de visite de diagnostic (3 paliers clairs) ───────────────────
  Future<void> _showVisitDialog(BuildContext context) async {
    int selectedCaution = 1500;
    final motifCtrl = TextEditingController();
    final presets = <({int amount, String title, String subtitle})>[
      (amount: 0, title: 'Visite gratuite (0 FCFA)', subtitle: 'Diagnostic offert sans frais de deplacement'),
      (amount: 1500, title: 'Meme commune (1 500 FCFA)', subtitle: 'Deplacement local · 100 % deductible du devis'),
      (amount: 2500, title: 'Commune voisine (2 500 FCFA)', subtitle: 'Secteur elargi · 100 % deductible du devis'),
    ];
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx2, setDlgState) => AlertDialog(
          title: const Text('Proposer une visite de diagnostic'),
          content: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  'Choisissez le forfait de deplacement (100 % reverse au prestataire et deductible du devis final).',
                  style: TextStyle(fontSize: 12, color: Color(0xFF64748B)),
                ),
                const SizedBox(height: 12),
                for (final p in presets) ...[
                  InkWell(
                    borderRadius: BorderRadius.circular(12),
                    onTap: () => setDlgState(() => selectedCaution = p.amount),
                    child: Container(
                      margin: const EdgeInsets.only(bottom: 8),
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: selectedCaution == p.amount
                            ? const Color(0xFF0E3B2E).withValues(alpha: 0.08)
                            : const Color(0xFFF8FAFC),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(
                          color: selectedCaution == p.amount
                              ? const Color(0xFF0E3B2E)
                              : const Color(0xFFCBD5E1),
                          width: selectedCaution == p.amount ? 1.8 : 1,
                        ),
                      ),
                      child: Row(
                        children: [
                          Icon(
                            selectedCaution == p.amount
                                ? Icons.radio_button_checked
                                : Icons.radio_button_off,
                            size: 20,
                            color: selectedCaution == p.amount
                                ? const Color(0xFF0E3B2E)
                                : const Color(0xFF64748B),
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  p.title,
                                  style: const TextStyle(
                                    fontWeight: FontWeight.w800,
                                    fontSize: 13.5,
                                    color: Color(0xFF0B1B34),
                                  ),
                                ),
                                const SizedBox(height: 2),
                                Text(
                                  p.subtitle,
                                  style: const TextStyle(
                                    fontSize: 11.5,
                                    color: Color(0xFF475569),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ],
                const SizedBox(height: 6),
                TextField(
                  controller: motifCtrl,
                  maxLines: 2,
                  decoration: const InputDecoration(
                    labelText: 'Precision / motif (optionnel)',
                    hintText: 'Ex. prise de cotes ou diagnostic tableau electrique',
                    border: OutlineInputBorder(),
                  ),
                ),
              ],
            ),
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(ctx, false),
                child: const Text('Annuler')),
            FilledButton(
                style: FilledButton.styleFrom(backgroundColor: const Color(0xFF0B1B34)),
                onPressed: () => Navigator.pop(ctx, true),
                child: const Text('Envoyer la proposition')),
          ],
        ),
      ),
    );
    if (ok != true) return;
    if (!context.mounted) return;
    try {
      await DevisApi.requestVisit(
        reference: reference,
        cautionMontant: selectedCaution.toDouble(),
        cautionMotif: motifCtrl.text.trim(),
      );
      if (!context.mounted) return;
      showBabifixToast(context,
          type: BabifixToastType.success,
          message: 'Visite proposee au client.');
      Navigator.of(context).pop(true);
    } catch (e) {
      if (!context.mounted) return;
      showBabifixToast(context,
          type: BabifixToastType.error, message: 'Echec : $e');
    }
  }

  Future<void> _cancelVisit(BuildContext context) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Annuler la visite'),
        content: const Text(
          'Annuler la demande de visite ? La réservation repart en cours : '
          'vous pourrez envoyer un devis direct.',
        ),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Non')),
          FilledButton(
              onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Annuler la visite')),
        ],
      ),
    );
    if (ok != true) return;
    try {
      await DevisApi.cancelVisit(reference);
      if (!context.mounted) return;
      showBabifixToast(context,
          type: BabifixToastType.success,
          message: 'Demande de visite annulée.');
      Navigator.of(context).pop(true);
    } catch (e) {
      if (!context.mounted) return;
      showBabifixToast(context,
          type: BabifixToastType.error, message: 'Échec : $e');
    }
  }

  /// Loader bloquant pendant un appel réseau.
  ///
  /// Indispensable : un appel peut prendre jusqu'à ~60 s (réveil du serveur).
  /// Sans retour visuel, l'écran semble figé et on reclique en boucle.
  void _showLoader(BuildContext context, String message) {
    showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (_) => AlertDialog(
        content: Row(
          children: [
            const SizedBox(
              width: 22,
              height: 22,
              child: CircularProgressIndicator(strokeWidth: 2.5),
            ),
            const SizedBox(width: 16),
            Expanded(child: Text(message)),
          ],
        ),
      ),
    );
  }

  Future<void> _markVisitDone(BuildContext context) async {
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
    if (ok != true) return;
    if (!context.mounted) return;

    _showLoader(context, 'Confirmation de la visite…');
    try {
      await DevisApi.visiteDone(reference);
      if (!context.mounted) return;
      Navigator.of(context).pop(); // ferme le loader
      showBabifixToast(context,
          type: BabifixToastType.success,
          message: 'Visite confirmée. Votre transport vous a été crédité.');
      Navigator.of(context).pop(true);
    } catch (e) {
      if (!context.mounted) return;
      Navigator.of(context).pop(); // ferme le loader
      showBabifixToast(context,
          type: BabifixToastType.error,
          message: 'Échec : ${userFriendlyError(e)}');
    }
  }

  Future<void> _confirmEnRoute(BuildContext context) async {
    try {
      await ReservationApi.confirmEnRoute(reference);
      if (!context.mounted) return;
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Départ confirmé ! Le client est notifié de votre arrivée.',
      );
    } catch (e) {
      if (!context.mounted) return;
      showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: userFriendlyError(e),
      );
    }
  }

  Future<void> _showArrivalQrSheet(BuildContext context) async {
    _showLoader(context, 'Chargement du QR d\'arrivée...');
    try {
      final qr = await ReservationApi.arrivalQr(reference);
      if (!context.mounted) return;
      Navigator.of(context).pop();
      final qrPayload = (qr['verify_url'] ?? qr['arrival_qr_token'] ?? '').toString();
      final tokenCode = (qr['pro_card_code'] ?? qr['arrival_qr_token'] ?? '').toString();
      final teamMode = (qr['team_mode'] ?? 'solo').toString();
      final assistants = ((qr['assistants'] as List?) ?? [])
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
      final squadMembers = ((qr['squad_members'] as List?) ?? [])
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
      final selectedIds = assistants
          .map((a) => (a['id'] as num?)?.toInt())
          .whereType<int>()
          .toSet();
      bool savingTeam = false;

      await showModalBottomSheet<void>(
        context: context,
        isScrollControlled: true,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
        ),
        builder: (ctx) => StatefulBuilder(
          builder: (ctx, setS) => SafeArea(
            top: false,
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(20),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text(
                    teamMode == 'escouade'
                        ? 'QR d\'arrivée Escouade Multi-Artisans'
                        : 'Protocole Anti-Apprenti : QR Groupe',
                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w800),
                    textAlign: TextAlign.center,
                  ),
                  const SizedBox(height: 6),
                  const Text(
                    'Faites scanner ce QR au client à votre arrivée pour activer la garantie 7-14 jours. Zero inconnu sur le chantier.',
                    textAlign: TextAlign.center,
                    style: TextStyle(fontSize: 12.5, color: Colors.black54),
                  ),
                  const SizedBox(height: 16),
                  QrImageView(
                    data: qrPayload,
                    version: QrVersions.auto,
                    size: 180,
                  ),
                  const SizedBox(height: 10),
                  SelectableText(
                    tokenCode,
                    style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 14),
                  ),
                  if (assistants.isNotEmpty) ...[
                    const SizedBox(height: 16),
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: const Color(0xFFF8FAFC),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: const Color(0xFFE2E8F0)),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text(
                            'Assistants declares autorises sur cette mission',
                            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w800),
                          ),
                          const SizedBox(height: 6),
                          ...assistants.map((a) {
                            final aid = (a['id'] as num?)?.toInt();
                            final reqPatron = a['requires_patron'] == true;
                            return CheckboxListTile(
                              dense: true,
                              contentPadding: EdgeInsets.zero,
                              value: aid != null && selectedIds.contains(aid),
                              title: Text(
                                '${a['public_name'] ?? 'Assistant'} · ${a['role_label'] ?? a['role']}',
                                style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600),
                              ),
                              subtitle: Text(
                                reqPatron
                                    ? 'Presence physique du patron obligatoire'
                                    : 'Delegation senior autonome Pro Gold',
                                style: const TextStyle(fontSize: 11),
                              ),
                              onChanged: aid == null
                                  ? null
                                  : (checked) {
                                      setS(() {
                                        if (checked == true) {
                                          selectedIds.add(aid);
                                        } else {
                                          selectedIds.remove(aid);
                                        }
                                      });
                                    },
                            );
                          }),
                          const SizedBox(height: 6),
                          SizedBox(
                            width: double.infinity,
                            child: OutlinedButton(
                              onPressed: savingTeam
                                  ? null
                                  : () async {
                                      setS(() => savingTeam = true);
                                      try {
                                        await ReservationApi.setMissionTeam(
                                          reference,
                                          selectedIds.toList(),
                                        );
                                        if (ctx.mounted) {
                                          showBabifixToast(
                                            ctx,
                                            type: BabifixToastType.success,
                                            message: 'Equipe autorisee mise a jour sur le QR Groupe.',
                                          );
                                        }
                                      } catch (err) {
                                        if (ctx.mounted) {
                                          showBabifixToast(
                                            ctx,
                                            type: BabifixToastType.error,
                                            message: userFriendlyError(err),
                                          );
                                        }
                                      } finally {
                                        if (ctx.mounted) setS(() => savingTeam = false);
                                      }
                                    },
                              child: Text(savingTeam ? 'Enregistrement...' : 'Confirmer les assistants presents'),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                  if (squadMembers.isNotEmpty) ...[
                    const SizedBox(height: 14),
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: const Color(0xFFF0FDF4),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: const Color(0xFFBBF7D0)),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text(
                            'Membres Escouade Babifix (scan individuel)',
                            style: TextStyle(fontSize: 12.5, fontWeight: FontWeight.w800),
                          ),
                          const SizedBox(height: 6),
                          ...squadMembers.map((m) {
                            final verified = m['arrival_qr_verified'] == true;
                            return Padding(
                              padding: const EdgeInsets.symmetric(vertical: 3),
                              child: Row(
                                children: [
                                  Icon(
                                    verified ? Icons.verified_rounded : Icons.qr_code_2_rounded,
                                    size: 16,
                                    color: verified ? const Color(0xFF15803D) : const Color(0xFF475569),
                                  ),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: Text(
                                      '${m['provider_nom']} (${m['role']}) · ${m['arrival_qr_token']}',
                                      style: const TextStyle(fontSize: 11.5),
                                    ),
                                  ),
                                ],
                              ),
                            );
                          }),
                        ],
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ),
        ),
      );
    } catch (e) {
      if (!context.mounted) return;
      Navigator.of(context).pop();
      if (e is! BabifixApiException) {
        await _openOfflineArrivalFallback();
        return;
      }
      showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: userFriendlyError(e),
      );
    }
  }

  void _showPhotoFullscreen(BuildContext context, String src) {
    showDialog(
      context: context,
      builder: (_) => Dialog(
        backgroundColor: Colors.transparent,
        child: Stack(
          children: [
            InteractiveViewer(
              child: _SafeImage(src: src, size: 400),
            ),
            Positioned(
              top: 8,
              right: 8,
              child: IconButton(
                onPressed: () => Navigator.pop(context),
                icon: const Icon(Icons.close, color: Colors.white, size: 28),
                style: IconButton.styleFrom(
                  backgroundColor: Colors.black.withValues(alpha: 0.5),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  String _paymentLabel(String code, [String mobileOp = '']) {
    switch (code) {
      case 'ESPECES':
        return 'Espèces';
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
}

// ── Status Badge ──────────────────────────────────────────────────────────────
class _StatusBadge extends StatelessWidget {
  const _StatusBadge({required this.status});
  final String status;

  Color _color() {
    final s = status.toLowerCase();
    if (s == 'visite_diagnostic') return const Color(0xFFB45309);
    if (s.contains('attente') || s.contains('demande')) return const Color(0xFFF59E0B);
    if (s.contains('devis')) return const Color(0xFF0E3B2E);
    if (s.contains('cours')) return const Color(0xFF7C3AED);
    if (s.contains('termin')) return const Color(0xFF22C55E);
    if (s.contains('annul')) return const Color(0xFFF87171);
    if (s.contains('confirm')) return const Color(0xFF22C55E);
    return const Color(0xFF94A3B8);
  }

  String _label() {
    final s = status;
    if (s == 'DEMANDE_ENVOYEE') return 'Nouvelle demande';
    if (s == 'VISITE_DIAGNOSTIC') return 'Visite de diagnostic demandée';
    if (s == 'DEVIS_EN_COURS') return 'Devis à préparer';
    if (s == 'DEVIS_ENVOYE') return 'Devis envoyé';
    if (s == 'DEVIS_ACCEPTE') return 'Devis accepté';
    if (s == 'INTERVENTION_EN_COURS') return 'Intervention en cours';
    if (s == 'En attente') return 'En attente';
    if (s == 'Confirmee') return 'Confirmée';
    if (s == 'En cours') return 'En cours';
    if (s == 'Terminee') return 'Terminée';
    if (s == 'Annulee') return 'Annulée';
    return s;
  }

  @override
  Widget build(BuildContext context) {
    final c = _color();
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(vertical: 16),
      decoration: BoxDecoration(
        color: c.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: c.withValues(alpha: 0.3)),
      ),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          Container(
            width: 10,
            height: 10,
            decoration: BoxDecoration(
              color: c,
              shape: BoxShape.circle,
            ),
          ),
          const SizedBox(width: 10),
          Text(
            _label(),
            style: TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w800,
              color: c,
            ),
          ),
        ],
      ),
    );
  }
}

// ── Section Card ──────────────────────────────────────────────────────────────
class _SectionCard extends StatelessWidget {
  const _SectionCard({
    required this.icon,
    required this.title,
    required this.gradient,
    required this.children,
    this.subtitle,
  });

  final IconData icon;
  final String title;
  final String? subtitle;
  final Gradient gradient;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final surfaceBg = BabifixDesign.surfaceOf(context);
    final borderColor = BabifixDesign.borderOf(context);
    final textPrimary = BabifixDesign.textPrimaryOf(context);
    final textMuted = BabifixDesign.textMutedOf(context);
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: surfaceBg,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: borderColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: gradient.colors.first,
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
                        color: textPrimary,
                      ),
                    ),
                    if (subtitle != null)
                      Text(
                        subtitle!,
                        style: TextStyle(
                          fontSize: 11,
                          color: textMuted,
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
          Divider(color: borderColor, height: 24),
          ...children,
        ],
      ),
    );
  }
}

// ── Info Row ──────────────────────────────────────────────────────────────────
class _InfoRow extends StatelessWidget {
  const _InfoRow({
    required this.label,
    required this.value,
    this.icon,
    this.valueColor,
  });

  final String label;
  final String value;
  final IconData? icon;
  final Color? valueColor;

  @override
  Widget build(BuildContext context) {
    final textPrimary = BabifixDesign.textPrimaryOf(context);
    final textMuted = BabifixDesign.textMutedOf(context);
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (icon != null) ...[
          Icon(icon, size: 16, color: textMuted),
          const SizedBox(width: 8),
        ],
        Text(
          '$label : ',
          style: TextStyle(
            fontSize: 13,
            color: textMuted,
            fontWeight: FontWeight.w600,
          ),
        ),
        Expanded(
          child: Text(
            value,
            style: TextStyle(
              fontSize: 13,
              color: valueColor ?? textPrimary,
              fontWeight: FontWeight.w600,
            ),
          ),
        ),
      ],
    );
  }
}

// ── Urgency Badge ─────────────────────────────────────────────────────────────
class _UrgencyBadge extends StatelessWidget {
  const _UrgencyBadge();

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 14),
      decoration: BoxDecoration(
        color: const Color(0x18EF4444),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: const Color(0xFFEF4444).withValues(alpha: 0.3)),
      ),
      child: Row(
        children: [
          Container(
            padding: const EdgeInsets.all(6),
            decoration: BoxDecoration(
              color: const Color(0xFFEF4444).withValues(alpha: 0.2),
              borderRadius: BorderRadius.circular(8),
            ),
            child: const Icon(Icons.flash_on_rounded, size: 18, color: Color(0xFFEF4444)),
          ),
          const SizedBox(width: 12),
          const Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Urgent',
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                    color: Color(0xFFEF4444),
                  ),
                ),
                Text(
                  'Intervention rapide demandée',
                  style: TextStyle(
                    fontSize: 11,
                    color: Color(0xFF94A3B8),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

// ── Safe Image ────────────────────────────────────────────────────────────────
class _SafeImage extends StatelessWidget {
  const _SafeImage({required this.src, this.size = 100});
  final String src;
  final double size;

  static Widget _placeholder(BuildContext context, double sz) => Container(
    width: sz,
    height: sz,
    decoration: BoxDecoration(
      color: BabifixDesign.elevatedSurfaceOf(context),
      borderRadius: BorderRadius.circular(8),
      border: Border.all(color: BabifixDesign.borderOf(context)),
    ),
    child: Icon(
      Icons.photo_outlined,
      color: BabifixDesign.textMutedOf(context),
      size: 24,
    ),
  );

  @override
  Widget build(BuildContext context) {
    if (src.isEmpty) return _placeholder(context, size);

    // Décodage borné : une photo plein format (plusieurs Mo) décodée à sa taille
    // réelle sature la mémoire GPU → l'écran devenait NOIR quand l'image passait
    // à l'écran (et redevenait normal une fois sortie). On borne la résolution de
    // décodage à ~3× la taille d'affichage : net à l'écran, sans surcharge.
    final int decodePx = (size * 3).ceil();

    if (src.startsWith('data:image/')) {
      try {
        final b64 = src.split(',').last.replaceAll(RegExp(r'\s+'), '');
        final bytes = base64Decode(b64);
        return Image.memory(
          bytes,
          width: size,
          height: size,
          fit: BoxFit.cover,
          cacheWidth: decodePx,
          filterQuality: FilterQuality.low,
          errorBuilder: (_, __, ___) => _placeholder(context, size),
        );
      } catch (_) {
        return _placeholder(context, size);
      }
    }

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
        filterQuality: FilterQuality.low,
        loadingBuilder: (_, child, progress) => progress == null
            ? child
            : Container(
                width: size,
                height: size,
                decoration: BoxDecoration(
                  color: BabifixDesign.elevatedSurfaceOf(context),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: const Center(
                  child: BabifixRingLoader.cyan(size: 28),
                ),
              ),
        errorBuilder: (_, __, ___) => _placeholder(context, size),
      );
    }

    try {
      final file = File(src);
      if (file.existsSync()) {
        return Image.file(
          file,
          width: size,
          height: size,
          fit: BoxFit.cover,
          cacheWidth: decodePx,
          filterQuality: FilterQuality.low,
          errorBuilder: (_, __, ___) => _placeholder(context, size),
        );
      }
    } catch (_) {}

    return _placeholder(context, size);
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// _RequirementsAnswersCard : réponses du client aux questions dynamiques de la
// catégorie (Phase 2). Format {key: {label, value, unit?}}. Rien si vide.
// ─────────────────────────────────────────────────────────────────────────────
class _RequirementsAnswersCard extends StatelessWidget {
  const _RequirementsAnswersCard({required this.reponses});

  final Map<String, dynamic> reponses;

  @override
  Widget build(BuildContext context) {
    // Ne garder que les entrées ayant une valeur non vide.
    final rows = <MapEntry<String, String>>[];
    for (final v in reponses.values) {
      if (v is! Map) continue;
      final label = (v['label'] ?? '').toString().trim();
      var value = (v['value'] ?? '').toString().trim();
      final unit = (v['unit'] ?? '').toString().trim();
      if (value.isEmpty) continue;
      if (unit.isNotEmpty) value = '$value $unit';
      rows.add(MapEntry(label.isEmpty ? ', ' : label, value));
    }
    if (rows.isEmpty) return const SizedBox.shrink();

    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Container(
        decoration: BoxDecoration(
          color: BabifixDesign.surfaceOf(context),
          borderRadius: BorderRadius.circular(16),
          border: BabifixDesign.isDark(context)
              ? Border.all(color: BabifixDesign.borderOf(context))
              : null,
          boxShadow: const [
            BoxShadow(
                color: Colors.black12, blurRadius: 12, offset: Offset(0, 4)),
          ],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              padding:
                  const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
              decoration: const BoxDecoration(
                color: Color(0xFF4F46E5),
                borderRadius:
                    BorderRadius.vertical(top: Radius.circular(16)),
              ),
              child: Row(
                children: const [
                  Icon(Icons.assignment_turned_in_rounded,
                      color: Colors.white, size: 20),
                  SizedBox(width: 10),
                  Text(
                    'Détails de la demande',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 15,
                      fontWeight: FontWeight.w800,
                      letterSpacing: 0.3,
                    ),
                  ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 14),
              child: Column(
                children: [
                  for (int i = 0; i < rows.length; i++) ...[
                    Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Expanded(
                          flex: 5,
                          child: Text(
                            rows[i].key,
                            style: TextStyle(
                              fontSize: 13,
                              color: BabifixDesign.textMutedOf(context),
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        ),
                        const SizedBox(width: 10),
                        Expanded(
                          flex: 6,
                          child: Text(
                            rows[i].value,
                            textAlign: TextAlign.right,
                            style: TextStyle(
                              fontSize: 13.5,
                              color: BabifixDesign.textPrimaryOf(context),
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                        ),
                      ],
                    ),
                    if (i != rows.length - 1)
                      Divider(
                          height: 18, color: BabifixDesign.borderOf(context)),
                  ],
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// _AddressCard : affichage pro de l'adresse d'intervention (rue / quartier /
// ville / pays / repère), chacun avec son icône colorée et un lien
// "Ouvrir dans Google Maps" en bas.
// ─────────────────────────────────────────────────────────────────────────────
class _AddressCard extends StatelessWidget {
  const _AddressCard({
    required this.street,
    required this.quartier,
    required this.ville,
    required this.pays,
    required this.repere,
    required this.fallbackLabel,
    required this.lat,
    required this.lon,
    required this.isApproximate,
    this.distanceKm,
  });

  final String street;
  final String quartier;
  final String ville;
  final String pays;
  final String repere;
  final String fallbackLabel;
  final double? lat;
  final double? lon;
  final bool isApproximate;
  final double? distanceKm;

  bool get _hasStructured =>
      street.isNotEmpty ||
      quartier.isNotEmpty ||
      ville.isNotEmpty ||
      pays.isNotEmpty ||
      repere.isNotEmpty;

  String get _formattedAddress {
    final parts = <String>[];
    if (street.isNotEmpty) parts.add(street);
    if (quartier.isNotEmpty) parts.add(quartier);
    if (ville.isNotEmpty) parts.add(ville);
    if (pays.isNotEmpty) parts.add(pays);
    return parts.isNotEmpty ? parts.join(', ') : fallbackLabel;
  }

  Future<void> _openInMaps() async {
    final String query;
    if (!isApproximate && lat != null && lon != null) {
      query = '${lat!},${lon!}';
    } else {
      query = Uri.encodeComponent(_formattedAddress);
    }
    final uri = Uri.parse('https://www.google.com/maps/search/?api=1&query=$query');
    if (await canLaunchUrl(uri)) {
      await launchUrl(uri, mode: LaunchMode.externalApplication);
    }
  }

  @override
  Widget build(BuildContext context) {
    final surfaceBg = BabifixDesign.surfaceOf(context);
    final softBg = BabifixDesign.elevatedSurfaceOf(context);
    final borderColor = BabifixDesign.borderOf(context);
    final isLight = Theme.of(context).brightness == Brightness.light;
    return Container(
      decoration: BoxDecoration(
        color: surfaceBg,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: borderColor),
        boxShadow: isLight
            ? const [
                BoxShadow(color: Colors.black12, blurRadius: 12, offset: Offset(0, 4)),
              ]
            : null,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // En‑tête : cyan si précise, orange/verrouillée si approximative
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            decoration: BoxDecoration(
              color: isApproximate ? const Color(0xFFD97706) : const Color(0xFF0891B2),
              borderRadius: const BorderRadius.vertical(top: Radius.circular(16)),
            ),
            child: Row(
              children: [
                Icon(
                  isApproximate ? Icons.lock_outline_rounded : Icons.location_on_rounded,
                  color: Colors.white,
                  size: 22,
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    isApproximate
                        ? "Adresse approximative"
                        : "Adresse d'intervention",
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 15,
                      fontWeight: FontWeight.w800,
                      letterSpacing: 0.3,
                    ),
                  ),
                ),
                if (distanceKm != null)
                  Container(
                    padding:
                        const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.22),
                      borderRadius: BorderRadius.circular(20),
                    ),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(Icons.directions_car_rounded,
                            color: Colors.white, size: 14),
                        const SizedBox(width: 4),
                        Text(
                          '~${distanceKm!.toStringAsFixed(distanceKm! < 10 ? 1 : 0)} km',
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 12.5,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                      ],
                    ),
                  ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(16),
            child: isApproximate
                ? _buildApproximateBody()
                : _buildPreciseBody(),
          ),
          // Bouton Google Maps toujours visible si adresse structurée
          if (_hasStructured && !isApproximate)
            InkWell(
              borderRadius: const BorderRadius.vertical(
                bottom: Radius.circular(16),
              ),
              onTap: _openInMaps,
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                decoration: BoxDecoration(
                  color: softBg,
                  borderRadius: const BorderRadius.vertical(
                    bottom: Radius.circular(16),
                  ),
                ),
                child: Row(
                  children: [
                    Icon(
                      Icons.map_rounded,
                      size: 18,
                      color: isLight ? const Color(0xFF0891B2) : BabifixDesign.cyan,
                    ),
                    const SizedBox(width: 8),
                    Text(
                      'Voir sur Google Maps',
                      style: TextStyle(
                        fontWeight: FontWeight.w700,
                        color: isLight ? const Color(0xFF0891B2) : BabifixDesign.cyan,
                        fontSize: 13,
                      ),
                    ),
                    const Spacer(),
                    Icon(
                      Icons.arrow_forward_ios_rounded,
                      size: 14,
                      color: isLight ? const Color(0xFF0891B2) : BabifixDesign.cyan,
                    ),
                  ],
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _buildApproximateBody() {
    // Quand c'est approximatif : juste la ville avec un message
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (ville.isNotEmpty)
          _AddressLine(
            icon: Icons.apartment_rounded,
            color: const Color(0xFFF59E0B),
            label: 'Ville',
            value: ville,
          ),
        if (!ville.isNotEmpty && fallbackLabel.isNotEmpty)
          Builder(
            builder: (ctx) => Text(
              fallbackLabel,
              style: TextStyle(fontSize: 14, color: BabifixDesign.textPrimaryOf(ctx)),
            ),
          ),
        const SizedBox(height: 8),
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
          decoration: BoxDecoration(
            color: const Color(0xFFF59E0B).withValues(alpha: 0.08),
            borderRadius: BorderRadius.circular(8),
            border: Border.all(
              color: const Color(0xFFF59E0B).withValues(alpha: 0.2),
            ),
          ),
          child: const Row(
            children: [
              Icon(Icons.lock_outline_rounded, size: 14, color: Color(0xFFD97706)),
              SizedBox(width: 6),
              Expanded(
                child: Text(
                  "Adresse exacte visible après acceptation du devis",
                  style: TextStyle(
                    fontSize: 12,
                    fontStyle: FontStyle.italic,
                    color: Color(0xFF92400E),
                    height: 1.3,
                  ),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildPreciseBody() {
    // Adresse précise : affichage premium/grand
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        // Quartier en grand : le plus important
        if (quartier.isNotEmpty) ...[
          Builder(
            builder: (ctx) => Text(
              quartier.toUpperCase(),
              style: TextStyle(
                fontSize: 18,
                fontWeight: FontWeight.w900,
                color: BabifixDesign.textPrimaryOf(ctx),
                letterSpacing: 1,
                height: 1.2,
              ),
            ),
          ),
          const SizedBox(height: 4),
        ],
        // Rue
        if (street.isNotEmpty) ...[
          Row(
            children: [
              const Icon(Icons.add_road_rounded, size: 16, color: Color(0xFF0EA5E9)),
              const SizedBox(width: 6),
              Expanded(
                child: Builder(
                  builder: (ctx) => Text(
                    street,
                    style: TextStyle(
                      fontSize: 15,
                      fontWeight: FontWeight.w600,
                      color: BabifixDesign.textPrimaryOf(ctx),
                    ),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
        ],
        // Ville
        if (ville.isNotEmpty) ...[
          Row(
            children: [
              const Icon(Icons.apartment_rounded, size: 16, color: Color(0xFFF59E0B)),
              const SizedBox(width: 6),
              Expanded(
                child: Builder(
                  builder: (ctx) => Text(
                    ville,
                    style: TextStyle(
                      fontSize: 14,
                      color: BabifixDesign.textMutedOf(ctx),
                    ),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
        ],
        // Point de repère
        if (repere.isNotEmpty) ...[
          const SizedBox(height: 4),
          Container(
            width: double.infinity,
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: const Color(0xFF22C55E).withValues(alpha: 0.08),
              borderRadius: BorderRadius.circular(10),
              border: Border.all(
                color: const Color(0xFF22C55E).withValues(alpha: 0.25),
              ),
            ),
            child: Row(
              children: [
                const Icon(Icons.pin_drop_rounded, size: 16, color: Color(0xFF22C55E)),
                const SizedBox(width: 8),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text(
                        'POINT DE REPÈRE',
                        style: TextStyle(
                          fontSize: 10,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF22C55E),
                          letterSpacing: 0.6,
                        ),
                      ),
                      const SizedBox(height: 2),
                      Builder(
                        builder: (ctx) => Text(
                          repere,
                          style: TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                            color: BabifixDesign.textPrimaryOf(ctx),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ],
        // Pays si présent
        if (pays.isNotEmpty) ...[
          const SizedBox(height: 6),
          Row(
            children: [
              const Icon(Icons.flag_rounded, size: 14, color: Color(0xFFEF4444)),
              const SizedBox(width: 6),
              Builder(
                builder: (ctx) => Text(
                  pays,
                  style: TextStyle(fontSize: 12, color: BabifixDesign.textMutedOf(ctx)),
                ),
              ),
            ],
          ),
        ],
      ],
    );
  }
}

class _AddressLine extends StatelessWidget {
  const _AddressLine({
    required this.icon,
    required this.color,
    required this.label,
    required this.value,
  });

  final IconData icon;
  final Color color;
  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 36,
            height: 36,
            decoration: BoxDecoration(
              color: color.withValues(alpha: 0.12),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Icon(icon, color: color, size: 18),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  label.toUpperCase(),
                  style: TextStyle(
                    fontSize: 11,
                    color: color,
                    fontWeight: FontWeight.w700,
                    letterSpacing: 0.6,
                  ),
                ),
                const SizedBox(height: 2),
                Text(
                  value,
                  style: TextStyle(
                    fontSize: 14,
                    color: BabifixDesign.textPrimaryOf(context),
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}
