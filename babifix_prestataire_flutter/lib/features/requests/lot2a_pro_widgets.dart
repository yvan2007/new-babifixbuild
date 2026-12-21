import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';

import '../../babifix_design_system.dart';
import '../../services/babifix_api.dart' show MediaApi;
import '../../services/lot2a_api.dart';
import '../../shared/widgets/babifix_snackbar.dart';

/// Transparence prix artisan + alerte garde-fou +60 % avec justification obligatoire.
class ProPriceGuardrailBanner extends StatelessWidget {
  const ProPriceGuardrailBanner({
    super.key,
    required this.lineA,
    required this.lineB,
    required this.commissionRatePct,
    required this.guardrail,
    required this.justificationController,
  });

  final double lineA;
  final double lineB;
  final int commissionRatePct;
  final Map<String, dynamic>? guardrail;
  final TextEditingController justificationController;

  @override
  Widget build(BuildContext context) {
    final double clientPct = commissionRatePct >= 6 ? 6.0 : commissionRatePct.toDouble();
    final double proPct = (commissionRatePct - clientPct).clamp(0.0, 100.0);
    final double partPlateforme = (lineB * proPct / 100.0).roundToDouble();
    final double netWallet = (lineB - partPlateforme).clamp(0.0, double.infinity);

    final bool exceeds = guardrail?['exceeds_guardrail'] == true;
    final int minRef = (guardrail?['min_ref_fcfa'] as num?)?.toInt() ?? 0;
    final int maxRef = (guardrail?['max_ref_fcfa'] as num?)?.toInt() ?? 0;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Container(
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            color: const Color(0xFF0E223A),
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: const Color(0xFF1E3A5F)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Net garanti dans votre Wallet',
                style: TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w800,
                  color: Color(0xFF38BDF8),
                ),
              ),
              const SizedBox(height: 6),
              _line('Main-d\'oeuvre facturée (Ligne B)', '${lineB.round()} FCFA', Colors.white),
              _line(
                'Part plateforme (-${proPct.toStringAsFixed(0)} %)',
                '-${partPlateforme.round()} FCFA',
                const Color(0xFFCBD5E1),
              ),
              _line(
                'Net garanti Wallet',
                '${netWallet.round()} FCFA',
                const Color(0xFF4ADE80),
                bold: true,
              ),
              if (lineA > 0) ...[
                const SizedBox(height: 4),
                Text(
                  'Ligne A (${lineA.round()} FCFA) : payee directement a la quincaillerie : 0 FCFA deduit de votre Wallet.',
                  style: const TextStyle(fontSize: 11, color: Color(0xFF94A3B8)),
                ),
              ],
            ],
          ),
        ),
        if (exceeds) ...[
          const SizedBox(height: 10),
          Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(
              color: const Color(0xFFFFFBEB),
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: const Color(0xFFF59E0B)),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const Icon(Icons.warning_amber_rounded, color: Color(0xFFB45309), size: 18),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        'Garde-fou prix (+60 % au-dessus du reference $minRef - $maxRef FCFA)',
                        style: const TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w800,
                          color: Color(0xFF92400E),
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                TextField(
                  controller: justificationController,
                  maxLines: 2,
                  decoration: const InputDecoration(
                    labelText: 'Justification technique obligatoire (min. 15 car.)',
                    hintText: 'Ex. Remplacement compresseur complet + tuyauterie haute pression',
                    isDense: true,
                    border: OutlineInputBorder(),
                    filled: true,
                    fillColor: Colors.white,
                  ),
                ),
              ],
            ),
          ),
        ],
      ],
    );
  }

  Widget _line(String label, String val, Color col, {bool bold = false}) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Expanded(
            child: Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 11.5, color: Color(0xFFCBD5E1)),
            ),
          ),
          const SizedBox(width: 8),
          Text(
            val,
            style: TextStyle(
              fontSize: bold ? 13 : 12,
              fontWeight: bold ? FontWeight.w900 : FontWeight.w700,
              color: col,
            ),
          ),
        ],
      ),
    );
  }
}

/// Modale "Ajouter un avenant sur place" pendant INTERVENTION_EN_COURS.
Future<bool> showProAmendmentSheet(
  BuildContext context, {
  required String reservationReference,
}) async {
  final descCtrl = TextEditingController();
  final lineACtrl = TextEditingController(text: '0');
  final lineBCtrl = TextEditingController(text: '0');
  String proofUrl = '';
  bool uploading = false;
  bool sending = false;

  final ok = await showModalBottomSheet<bool>(
    context: context,
    isScrollControlled: true,
    shape: const RoundedRectangleBorder(
      borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
    ),
    builder: (ctx) => StatefulBuilder(
      builder: (ctx, setModalState) => SafeArea(
        child: Padding(
          padding: EdgeInsets.fromLTRB(
            18,
            18,
            18,
            18 + MediaQuery.of(ctx).viewInsets.bottom,
          ),
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  'Avenant sur place (panne cachee)',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800),
                ),
                const SizedBox(height: 6),
                const Text(
                  'Preuve photo/video obligatoire. Le client valide en 1 clic avant execution.',
                  style: TextStyle(fontSize: 12, color: Color(0xFF64748B)),
                ),
                const SizedBox(height: 12),
                TextField(
                  controller: descCtrl,
                  decoration: const InputDecoration(
                    labelText: 'Piece ou tache supplementaire',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 10),
                Row(
                  children: [
                    Expanded(
                      child: TextField(
                        controller: lineACtrl,
                        keyboardType: TextInputType.number,
                        decoration: const InputDecoration(
                          labelText: 'Ligne A Pieces (FCFA)',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: TextField(
                        controller: lineBCtrl,
                        keyboardType: TextInputType.number,
                        decoration: const InputDecoration(
                          labelText: 'Ligne B MO (FCFA)',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 10),
                OutlinedButton.icon(
                  onPressed: uploading
                      ? null
                      : () async {
                          final picker = ImagePicker();
                          final x = await picker.pickImage(
                            source: ImageSource.camera,
                            imageQuality: 70,
                          );
                          if (x == null) return;
                          setModalState(() => uploading = true);
                          try {
                            final url = await MediaApi.uploadFile(x.path);
                            setModalState(() => proofUrl = url);
                          } catch (e) {
                            if (ctx.mounted) {
                              showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                            }
                          } finally {
                            setModalState(() => uploading = false);
                          }
                        },
                  icon: Icon(
                    proofUrl.isNotEmpty ? Icons.check_circle_rounded : Icons.photo_camera_rounded,
                    size: 18,
                  ),
                  label: Text(
                    uploading
                        ? 'Envoi de la preuve...'
                        : proofUrl.isNotEmpty
                            ? 'Preuve photo jointe'
                            : 'Prendre photo preuve (obligatoire)',
                  ),
                ),
                const SizedBox(height: 12),
                FilledButton(
                  onPressed: (sending || proofUrl.isEmpty)
                      ? null
                      : () async {
                          final a = double.tryParse(lineACtrl.text.trim()) ?? 0;
                          final b = double.tryParse(lineBCtrl.text.trim()) ?? 0;
                          if (a + b <= 0) {
                            showBabifixToast(ctx, type: BabifixToastType.warning, message: 'Saisissez un montant > 0.');
                            return;
                          }
                          setModalState(() => sending = true);
                          try {
                            await Lot2aProApi.createAmendment(
                              reference: reservationReference,
                              lineA: a,
                              lineB: b,
                              description: descCtrl.text.trim(),
                              proofMediaUrl: proofUrl,
                            );
                            if (ctx.mounted) Navigator.pop(ctx, true);
                          } catch (e) {
                            if (ctx.mounted) {
                              showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                            }
                          } finally {
                            if (ctx.mounted) setModalState(() => sending = false);
                          }
                        },
                  child: const Text('Envoyer l\'avenant au client'),
                ),
              ],
            ),
          ),
        ),
      ),
    ),
  );
  descCtrl.dispose();
  lineACtrl.dispose();
  lineBCtrl.dispose();
  return ok == true;
}

/// Bandeau alertes SAV 4h en haut de la file artisan.
class ProWarrantyClaimsBanner extends StatefulWidget {
  const ProWarrantyClaimsBanner({super.key});

  @override
  State<ProWarrantyClaimsBanner> createState() => _ProWarrantyClaimsBannerState();
}

class _ProWarrantyClaimsBannerState extends State<ProWarrantyClaimsBanner> {
  List<Map<String, dynamic>> _claims = [];

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final rows = await Lot2aProApi.listWarrantyClaims();
      if (!mounted) return;
      setState(() {
        _claims = rows.where((c) => c['status'] == 'PENDING_ORIGINAL').toList();
      });
    } catch (_) {}
  }

  Future<void> _respond(int claimId, String decision) async {
    try {
      await Lot2aProApi.respondWarrantyClaim(claimId: claimId, decision: decision);
      if (!mounted) return;
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: decision == 'accept' ? 'Reprise SAV acceptee.' : 'SAV reassigne au pool.',
      );
      await _load();
    } catch (e) {
      if (mounted) {
        showBabifixToast(context, type: BabifixToastType.error, message: '$e');
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_claims.isEmpty) return const SizedBox.shrink();
    return Column(
      children: _claims.map((c) {
        final id = (c['id'] as num?)?.toInt() ?? 0;
        final ref = (c['parent_reference'] ?? '').toString();
        return Container(
          margin: const EdgeInsets.fromLTRB(16, 6, 16, 6),
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            color: const Color(0xFFFEF2F2),
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: const Color(0xFFFCA5A5)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Urgence SAV Garantie (4h) · $ref',
                style: const TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w800,
                  color: Color(0xFF991B1B),
                ),
              ),
              const SizedBox(height: 4),
              Text(
                '${c['description'] ?? 'Panne recurrente signalee sous garantie.'}',
                style: const TextStyle(fontSize: 12, color: Color(0xFF7F1D1D)),
              ),
              const SizedBox(height: 8),
              Row(
                children: [
                  Expanded(
                    child: OutlinedButton(
                      onPressed: () => _respond(id, 'refuse'),
                      child: const Text('Decliner'),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: FilledButton(
                      style: FilledButton.styleFrom(backgroundColor: const Color(0xFFB91C1C)),
                      onPressed: () => _respond(id, 'accept'),
                      child: const Text('Accepter reprise'),
                    ),
                  ),
                ],
              ),
            ],
          ),
        );
      }).toList(),
    );
  }
}

/// Onglet Agenda Jour / Semaine / Mois avec codes couleur, tampons 30-45 min et lien .ics.
class ProAgendaColoredTab extends StatefulWidget {
  const ProAgendaColoredTab({super.key});

  @override
  State<ProAgendaColoredTab> createState() => _ProAgendaColoredTabState();
}

class _ProAgendaColoredTabState extends State<ProAgendaColoredTab> {
  String _view = 'week';
  bool _loading = true;
  bool _urgentOnline = false;
  String _icalUrl = '';
  List<Map<String, dynamic>> _events = [];

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    setState(() => _loading = true);
    try {
      final res = await Lot2aProApi.fetchCalendar(view: _view);
      if (!mounted) return;
      final ev = (res['events'] as List? ?? [])
          .whereType<Map>()
          .map((e) => Map<String, dynamic>.from(e))
          .toList();
      setState(() {
        _urgentOnline = res['is_urgent_online'] == true;
        _icalUrl = (res['ical_url'] ?? '').toString();
        _events = ev;
        _loading = false;
      });
    } catch (_) {
      if (mounted) setState(() => _loading = false);
    }
  }

  Color _colorFor(String code) {
    switch (code) {
      case 'blue':
        return BabifixDesign.ciBlue;
      case 'purple_gold':
        return const Color(0xFF7C3AED);
      case 'orange':
        return const Color(0xFFEA580C);
      case 'red':
        return const Color(0xFFDC2626);
      case 'gray_buffer':
        return const Color(0xFF64748B);
      default:
        return BabifixDesign.ciGreen;
    }
  }

  Future<void> _quickBlock2h() async {
    final now = DateTime.now().add(const Duration(hours: 2));
    final start = DateTime(now.year, now.month, now.day, now.hour, 0);
    final end = start.add(const Duration(hours: 2));
    try {
      await Lot2aProApi.createCalendarBlock(startAt: start, endAt: end);
      if (mounted) {
        showBabifixToast(context, type: BabifixToastType.success, message: 'Creneau bloque (avec tampon 30 min).');
      }
      await _load();
    } catch (e) {
      if (mounted) showBabifixToast(context, type: BabifixToastType.error, message: '$e');
    }
  }

  @override
  Widget build(BuildContext context) {
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          SwitchListTile.adaptive(
            value: _urgentOnline,
            title: const Text('Disponible en Urgence (< 2h)', style: TextStyle(fontWeight: FontWeight.w800)),
            subtitle: const Text('Active la reception immediate des pannes autour de vous'),
            onChanged: (v) async {
              try {
                final val = await Lot2aProApi.toggleUrgentOnline(v);
                if (mounted) setState(() => _urgentOnline = val);
              } catch (_) {}
            },
          ),
          const SizedBox(height: 8),
          SegmentedButton<String>(
            segments: const [
              ButtonSegment(value: 'day', label: Text('Jour')),
              ButtonSegment(value: 'week', label: Text('Semaine')),
              ButtonSegment(value: 'month', label: Text('Mois')),
            ],
            selected: {_view},
            onSelectionChanged: (s) {
              setState(() => _view = s.first);
              _load();
            },
          ),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              FilledButton.icon(
                onPressed: _quickBlock2h,
                icon: const Icon(Icons.block_rounded, size: 16),
                label: const Text('Bloquer +2h perso'),
              ),
              if (_icalUrl.isNotEmpty)
                OutlinedButton.icon(
                  onPressed: () {
                    Clipboard.setData(ClipboardData(text: _icalUrl));
                    showBabifixToast(context, type: BabifixToastType.success, message: 'Lien iCal copie (.ics)');
                  },
                  icon: const Icon(Icons.calendar_today_rounded, size: 16),
                  label: const Text('Copier flux .ics'),
                ),
            ],
          ),
          const SizedBox(height: 14),
          if (_loading)
            const Center(child: Padding(padding: EdgeInsets.all(24), child: CircularProgressIndicator()))
          else if (_events.isEmpty)
            const Card(
              child: Padding(
                padding: EdgeInsets.all(16),
                child: Text('Aucun bloc ou intervention planifiee sur cette periode (Vert · Disponible).'),
              ),
            )
          else
            ..._events.map((e) {
              final col = _colorFor('${e['color_code'] ?? 'blue'}');
              final buf = (e['buffer_minutes'] as num?)?.toInt() ?? 0;
              return Container(
                margin: const EdgeInsets.only(bottom: 10),
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: col.withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(12),
                  border: Border.all(color: col.withValues(alpha: 0.4)),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Container(width: 10, height: 10, decoration: BoxDecoration(color: col, shape: BoxShape.circle)),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            '${e['title'] ?? e['block_type']}',
                            style: TextStyle(fontWeight: FontWeight.w800, color: col),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 4),
                    Text(
                      '${e['start_at']} -> ${e['end_at']} · Tampon trajet ${buf}min',
                      style: const TextStyle(fontSize: 11.5, color: Color(0xFF475569)),
                    ),
                  ],
                ),
              );
            }),
        ],
      ),
    );
  }
}
