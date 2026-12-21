/// Widget d'actions cycle exécution prestataire (Phase E, P3).
///
/// - Bouton "Démarrer" : appelle ReservationApi.demarrer, gère HTTP 409
///   acompte_required avec un dialogue clair.
/// - Bouton "Photos avant" / "Photos après" : ouvre l'uploader (P8).
/// - Bouton "Terminer" : exige au moins 1 photo après.
///
/// Le widget connaît l'état escrow via [EscrowQuote] et désactive les
/// actions impossibles.
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../../babifix_design_system.dart';
import '../../models/babifix_models.dart';
import '../../services/babifix_api.dart';
import '../../shared/services/offline_mission_queue.dart';
import '../../shared/widgets/babifix_button.dart';
import '../../shared/widgets/babifix_phase_widgets.dart';
import '../../shared/widgets/babifix_ring_loader.dart';
import '../../shared/widgets/babifix_snackbar.dart';
import 'lot2a_pro_widgets.dart';

class ExecutionActionsWidget extends StatefulWidget {
  final String reservationReference;
  final String statut;
  final List<String> photosAvant;
  final List<String> photosApres;
  final VoidCallback? onChanged;

  /// Date prévue (ISO yyyy-mm-dd) choisie par le client. Si elle est dans le
  /// futur, on n'affiche PAS « Démarrer » mais « Disponible dans X jours » : le
  /// démarrage n'est possible que le jour J. Vide = aujourd'hui.
  final String scheduledDate;

  const ExecutionActionsWidget({
    super.key,
    required this.reservationReference,
    required this.statut,
    this.photosAvant = const [],
    this.photosApres = const [],
    this.onChanged,
    this.scheduledDate = '',
  });

  @override
  State<ExecutionActionsWidget> createState() =>
      _ExecutionActionsWidgetState();
}

class _ExecutionActionsWidgetState extends State<ExecutionActionsWidget> {
  EscrowQuote? _quote;
  bool _loading = true;
  bool _busy = false;
  String? _closingVideoUrl;
  String? _closingLocalVideoPath;
  int _closingVideoSec = 0;
  bool _oldPartShownInVideo = false;

  @override
  void initState() {
    super.initState();
    _loadQuote();
  }

  Future<void> _loadQuote() async {
    try {
      _quote = await EscrowApi.quote(widget.reservationReference);
    } catch (_) {}
    if (mounted) setState(() => _loading = false);
  }

  Future<void> _demarrer() async {
    setState(() => _busy = true);
    try {
      final r = await ReservationApi.demarrer(widget.reservationReference);
      if (r['error'] == 'acompte_required') {
        if (!mounted) return;
        await showDialog(
          context: context,
          builder: (ctx) => AlertDialog(
            icon:
                Icon(Icons.lock_outline, color: BabifixDesign.error, size: 56),
            title: const Text('Acompte non versé'),
            content: Text(
              "Le client n'a pas encore versé l'acompte. "
              "Vous ne pouvez pas démarrer l'intervention.\n\n"
              "Montant attendu : ${(r['amount_due_online'] as num?)?.toInt() ?? 0} F CFA",
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(ctx),
                child: const Text('OK'),
              ),
            ],
          ),
        );
        return;
      }
      _snack('Intervention démarrée');
      widget.onChanged?.call();
      await _loadQuote();
    } on BabifixApiException catch (e) {
      _snack(e.message);
    } catch (_) {
      _snack('Impossible de demarrer : verifiez votre connexion puis reessayez.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _uploadPhotos(String type) async {
    final picker = ImagePicker();
    final files = await picker.pickMultiImage(imageQuality: 70);
    if (files.isEmpty) return;
    setState(() => _busy = true);
    try {
      // B7 — Upload chaque fichier via MediaApi → renvoie une URL
      // canonique (/media/babifix_uploads/...). Stockée dans
      // photos_avant/photos_apres pour affichage classique.
      final urls = <String>[];
      for (final f in files) {
        try {
          final url = await MediaApi.uploadFile(f.path);
          if (url.isNotEmpty) urls.add(url);
        } catch (e) {
          _snack('Échec upload d\'une photo : $e');
        }
      }
      if (urls.isEmpty) {
        _snack('Aucune photo uploadée.');
        return;
      }
      await ReservationApi.uploadPhotos(
        widget.reservationReference,
        type: type,
        photos: urls,
      );
      _snack('${urls.length} photo(s) envoyée(s)');
      widget.onChanged?.call();
    } catch (e) {
      _snack('Erreur upload : $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _uploadClosingVideo() async {
    final picker = ImagePicker();
    final x = await picker.pickVideo(
      source: ImageSource.camera,
      maxDuration: const Duration(seconds: 20),
    );
    if (x == null) return;
    setState(() => _busy = true);
    try {
      final url = await MediaApi.uploadFile(x.path);
      if (url.isEmpty) {
        _snack('Echec upload de la video de preuve.');
        return;
      }
      if (mounted) {
        setState(() {
          _closingVideoUrl = url;
          _closingLocalVideoPath = x.path;
          _closingVideoSec = 10;
        });
      }
      _snack('Video preuve 10s enregistree.');
    } catch (e) {
      await OfflineMissionQueue.instance.enqueueClosingVideo(
        reference: widget.reservationReference,
        videoPath: x.path,
        dureeSec: 10,
      );
      if (mounted) {
        setState(() {
          _closingLocalVideoPath = x.path;
          _closingVideoSec = 10;
        });
      }
      _snack(
        'Reseau indisponible : video 10s sauvegardee localement (envoi auto des reconnexion).',
      );
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _terminer() async {
    if (widget.photosApres.isEmpty &&
        (_closingVideoUrl == null || _closingVideoUrl!.isEmpty)) {
      if (_closingLocalVideoPath != null && _closingLocalVideoPath!.isNotEmpty) {
        await OfflineMissionQueue.instance.enqueueClosingVideo(
          reference: widget.reservationReference,
          videoPath: _closingLocalVideoPath!,
          dureeSec: _closingVideoSec > 0 ? _closingVideoSec : 10,
        );
        _snack('Cloture mise en file hors-ligne. Synchronisation automatique activee.');
        return;
      }
      await showModalBottomSheet<void>(
        context: context,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
        ),
        builder: (ctx) => SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  'Preuve de cloture obligatoire',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800),
                ),
                const SizedBox(height: 6),
                const Text(
                  'Ajoutez une video (10 secondes min.) ou des photos apres travaux avant de clore. L\'upload lance le compte a rebours client de 48h.',
                  style: TextStyle(fontSize: 12.5, height: 1.4),
                ),
                const SizedBox(height: 16),
                FilledButton.icon(
                  onPressed: () {
                    Navigator.pop(ctx);
                    _uploadClosingVideo();
                  },
                  icon: const Icon(Icons.videocam_rounded),
                  label: const Text('Filmer la preuve (10s)'),
                ),
                const SizedBox(height: 8),
                OutlinedButton.icon(
                  onPressed: () {
                    Navigator.pop(ctx);
                    _uploadPhotos('apres');
                  },
                  icon: const Icon(Icons.photo_camera_rounded),
                  label: const Text('Ajouter des photos apres'),
                ),
              ],
            ),
          ),
        ),
      );
      return;
    }
    setState(() => _busy = true);
    try {
      await ReservationApi.terminer(
        widget.reservationReference,
        preuveVideoUrl: _closingVideoUrl,
        dureeSec: _closingVideoSec > 0 ? _closingVideoSec : null,
        photosApres: widget.photosApres.isNotEmpty ? widget.photosApres : null,
        oldPartShownInVideo: _oldPartShownInVideo,
      );
      _snack('Travaux termines ! Compte a rebours de 48h lance pour le client.');
      widget.onChanged?.call();
    } on BabifixApiException catch (e) {
      _snack(e.message);
    } catch (_) {
      final hasVideo = (_closingLocalVideoPath ?? '').isNotEmpty || (_closingVideoUrl ?? '').isNotEmpty;
      if (hasVideo) {
        await OfflineMissionQueue.instance.enqueueClosingVideo(
          reference: widget.reservationReference,
          videoPath: _closingLocalVideoPath ?? '',
          videoUrlIfUploaded: _closingVideoUrl ?? '',
          dureeSec: _closingVideoSec > 0 ? _closingVideoSec : 10,
        );
        _snack('Hors-ligne : preuve video mise en file d\'attente automatique.');
      } else {
        _snack('Hors-ligne : ajoutez une video de fin de chantier puis reessayez.');
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// Jours entre aujourd'hui et la date prévue (0 = aujourd'hui/passé/sans date).
  int _daysUntilScheduled(String iso) {
    if (iso.isEmpty) return 0;
    final d = DateTime.tryParse(iso);
    if (d == null) return 0;
    final now = DateTime.now();
    return DateTime(d.year, d.month, d.day)
        .difference(DateTime(now.year, now.month, now.day))
        .inDays;
  }

  void _snack(String s) {
    if (!mounted) return;
    showBabifixToast(
        context,
        type: BabifixToastType.info,
        message: s,
      );
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return const Padding(
        padding: EdgeInsets.all(20),
        child: Center(child: BabifixRingLoader.dark(size: 80)),
      );
    }
    final s = widget.statut;
    // Après versement de l'acompte par le client, le backend fait passer la
    // réservation de DEVIS_ACCEPTE → Confirmee. Le prestataire doit pouvoir
    // démarrer l'intervention dans les DEUX cas (le backend autorise la
    // transition Confirmee → INTERVENTION_EN_COURS tant que l'acompte est validé).
    final canStart = (s == 'DEVIS_ACCEPTE' ||
            s == 'Confirmee' ||
            s == 'CONFIRMEE' ||
            s == 'PAID' ||
            s == 'ASSIGNED') &&
        (_quote?.acompteValide ?? false);
    final canFinish = s == 'INTERVENTION_EN_COURS';
    final acompteEnAttente = s == 'DEVIS_ACCEPTE' &&
        !(_quote?.acompteValide ?? false);
    // Date prévue future → on bloque l'affichage de « Démarrer » et on montre
    // « Disponible dans X jours ». Le démarrage n'est offert que le jour J.
    final waitDays = _daysUntilScheduled(widget.scheduledDate);
    final notYet = canStart && waitDays > 0;

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: BabifixDesign.surfaceOf(context),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: BabifixDesign.borderOf(context)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_quote != null)
            EscrowStatusBadge.fromQuote(_quote!),
          if (acompteEnAttente) ...[
            const SizedBox(height: 10),
            Container(
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: Colors.orange.withValues(alpha: 0.14),
                borderRadius: BorderRadius.circular(10),
                border:
                    Border.all(color: Colors.orange.withValues(alpha: 0.40)),
              ),
              child: Row(
                children: [
                  Icon(Icons.hourglass_top, color: Colors.orange.shade300),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      'En attente du versement de l\'acompte par le client.',
                      style: TextStyle(
                          color: Colors.orange.shade200, fontSize: 13),
                    ),
                  ),
                ],
              ),
            ),
          ],
          const SizedBox(height: 12),
          // Date prévue future → badge d'attente au lieu du bouton « Démarrer ».
          if (notYet)
            Container(
              padding:
                  const EdgeInsets.symmetric(vertical: 14, horizontal: 14),
              decoration: BoxDecoration(
                color: const Color(0xFF38BDF8).withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(
                    color: const Color(0xFF38BDF8).withValues(alpha: 0.35)),
              ),
              child: Row(
                children: [
                  const Icon(Icons.event_available_rounded,
                      size: 18, color: Color(0xFF38BDF8)),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      waitDays == 1
                          ? 'Disponible demain : le bouton « Démarrer » apparaîtra le jour J.'
                          : 'Disponible dans $waitDays jours : le bouton « Démarrer » apparaîtra le jour J.',
                      style: const TextStyle(
                          fontSize: 12.5,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF7DD3FC)),
                    ),
                  ),
                ],
              ),
            )
          else if (canStart)
            BabifixButton(
              label: 'Démarrer l\'intervention',
              icon: Icons.play_arrow_rounded,
              backgroundColor: BabifixDesign.ciGreen,
              isLoading: _busy,
              onPressed: _busy ? null : _demarrer,
            ),
          if (canFinish) ...[
            Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed:
                        _busy ? null : () => _uploadPhotos('avant'),
                    icon: const Icon(Icons.photo_camera_outlined, size: 18),
                    label: Text('Photos avant (${widget.photosAvant.length})'),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed:
                        _busy ? null : () => _uploadPhotos('apres'),
                    icon: const Icon(Icons.photo_camera, size: 18),
                    label: Text('Photos après (${widget.photosApres.length})'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            OutlinedButton.icon(
              onPressed: _busy ? null : _uploadClosingVideo,
              icon: Icon(
                _closingVideoUrl != null ? Icons.check_circle_rounded : Icons.videocam_rounded,
                size: 18,
              ),
              label: Text(
                _closingVideoUrl != null
                    ? 'Video preuve 10s prete'
                    : 'Filmer preuve cloture (10s min.)',
              ),
            ),
            const SizedBox(height: 6),
            CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              dense: true,
              value: _oldPartShownInVideo,
              onChanged: _busy
                  ? null
                  : (v) => setState(() => _oldPartShownInVideo = v == true),
              title: const Text(
                'Ancienne piece defectueuse montree et remise (si Ligne A > 0)',
                style: TextStyle(fontSize: 12),
              ),
            ),
            const SizedBox(height: 6),
            OutlinedButton.icon(
              onPressed: _busy
                  ? null
                  : () async {
                      final sent = await showProAmendmentSheet(
                        context,
                        reservationReference: widget.reservationReference,
                      );
                      if (sent && mounted) {
                        showBabifixToast(
                          context,
                          type: BabifixToastType.success,
                          message: 'Avenant envoye au client.',
                        );
                        widget.onChanged?.call();
                      }
                    },
              icon: const Icon(Icons.add_circle_outline_rounded, size: 18),
              label: const Text('Ajouter un avenant sur place'),
            ),
            const SizedBox(height: 10),
            BabifixButton(
              label: 'Marquer terminé (lancer 48h)',
              icon: Icons.check_circle_rounded,
              backgroundColor: BabifixDesign.ciBlue,
              isLoading: _busy,
              onPressed: _busy ? null : _terminer,
            ),
          ],
          if (!canStart && !canFinish && !acompteEnAttente)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 10),
              child: Center(
                child: Text(
                  s == 'En attente client'
                      ? 'Compte a rebours 48h actif : en attente de validation client.'
                      : s == 'Terminee'
                          ? 'Prestation terminee'
                          : s == 'Confirmee'
                              ? 'Travaux confirmes'
                              : 'Etape : $s',
                  style: const TextStyle(color: Color(0xFF94A3B8)),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

