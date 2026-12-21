import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../../babifix_design_system.dart';
import '../../services/babifix_api.dart' show MediaApi;
import '../../services/lot2a_client_api.dart';
import '../../shared/widgets/babifix_snackbar.dart';

/// Affiche les avenants sur place (MissionAmendment) avec accord ou refus en 1 clic.
class ClientAmendmentsSection extends StatefulWidget {
  const ClientAmendmentsSection({
    super.key,
    required this.reservationReference,
    this.onUpdated,
  });

  final String reservationReference;
  final VoidCallback? onUpdated;

  @override
  State<ClientAmendmentsSection> createState() => _ClientAmendmentsSectionState();
}

class _ClientAmendmentsSectionState extends State<ClientAmendmentsSection> {
  List<Map<String, dynamic>> _items = [];
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final rows = await Lot2aClientApi.listAmendments(widget.reservationReference);
      if (mounted) setState(() => _items = rows);
    } catch (_) {}
  }

  Future<void> _respond(int id, String decision) async {
    setState(() => _busy = true);
    try {
      await Lot2aClientApi.respondAmendment(id, decision);
      if (!mounted) return;
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: decision == 'approve' ? 'Avenant approuve et ajoute au devis.' : 'Avenant refuse.',
      );
      await _load();
      widget.onUpdated?.call();
    } catch (e) {
      if (mounted) showBabifixToast(context, type: BabifixToastType.error, message: '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_items.isEmpty) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: _items.map((am) {
        final id = (am['id'] as num?)?.toInt() ?? 0;
        final st = (am['status'] ?? 'PENDING').toString();
        final extra = (am['total_extra_fcfa'] as num?)?.toInt() ?? 0;
        final lineA = (am['line_a_parts_fcfa'] as num?)?.toInt() ?? 0;
        final lineB = (am['line_b_labor_fcfa'] as num?)?.toInt() ?? 0;
        final isPending = st == 'PENDING';
        return Container(
          margin: const EdgeInsets.only(bottom: 10),
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            color: isPending ? const Color(0xFFFFFBEB) : Colors.white,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(
              color: isPending ? const Color(0xFFF59E0B) : const Color(0xFFE2E8F0),
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Expanded(
                    child: Text(
                      'Avenant sur place · +$extra FCFA',
                      style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w800),
                    ),
                  ),
                  Text(
                    st,
                    style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFF475569)),
                  ),
                ],
              ),
              const SizedBox(height: 4),
              Text(
                '${am['description'] ?? 'Ajustement technique'} (Pieces: $lineA F · Prestation: $lineB F)',
                style: const TextStyle(fontSize: 12, color: Color(0xFF334155)),
              ),
              if (isPending) ...[
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton(
                        onPressed: _busy ? null : () => _respond(id, 'reject'),
                        child: const Text('Refuser'),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: FilledButton(
                        onPressed: _busy ? null : () => _respond(id, 'approve'),
                        child: const Text('Accepter'),
                      ),
                    ),
                  ],
                ),
              ],
            ],
          ),
        );
      }).toList(),
    );
  }
}

/// Feuille d'activation de la garantie 7-14 jours (SAV) avec preuve video.
Future<bool> showClientWarrantyClaimSheet(
  BuildContext context, {
  required String reservationReference,
}) async {
  final descCtrl = TextEditingController();
  String videoUrl = '';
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
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(
                'Activer la garantie reprise (0 FCFA)',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 6),
              const Text(
                'L\'artisan initial dispose de 4h en priorite pour revenir corriger la panne gratuitement.',
                style: TextStyle(fontSize: 12, color: Color(0xFF64748B)),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: descCtrl,
                maxLines: 2,
                decoration: const InputDecoration(
                  labelText: 'Decrivez la panne recurrente',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              const SizedBox(height: 10),
              OutlinedButton.icon(
                onPressed: uploading
                    ? null
                    : () async {
                        final picker = ImagePicker();
                        final x = await picker.pickVideo(
                          source: ImageSource.camera,
                          maxDuration: const Duration(seconds: 15),
                        );
                        if (x == null) return;
                        setModalState(() => uploading = true);
                        try {
                          final url = await MediaApi.uploadFile(x.path);
                          setModalState(() => videoUrl = url);
                        } catch (e) {
                          if (ctx.mounted) showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                        } finally {
                          setModalState(() => uploading = false);
                        }
                      },
                icon: Icon(
                  videoUrl.isNotEmpty ? Icons.check_circle_rounded : Icons.videocam_rounded,
                  size: 18,
                ),
                label: Text(
                  uploading
                      ? 'Envoi video...'
                      : videoUrl.isNotEmpty
                          ? 'Video de preuve prete'
                          : 'Filmer la panne (obligatoire)',
                ),
              ),
              const SizedBox(height: 12),
              FilledButton(
                style: FilledButton.styleFrom(backgroundColor: BabifixDesign.ciBlue),
                onPressed: (sending || videoUrl.isEmpty)
                    ? null
                    : () async {
                        setModalState(() => sending = true);
                        try {
                          await Lot2aClientApi.createWarrantyClaim(
                            reference: reservationReference,
                            proofVideoUrl: videoUrl,
                            description: descCtrl.text.trim(),
                          );
                          if (ctx.mounted) Navigator.pop(ctx, true);
                        } catch (e) {
                          if (ctx.mounted) showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                        } finally {
                          if (ctx.mounted) setModalState(() => sending = false);
                        }
                      },
                child: const Text('Ouvrir demande SAV sous garantie'),
              ),
            ],
          ),
        ),
      ),
    ),
  );
  descCtrl.dispose();
  return ok == true;
}
