import 'package:flutter/material.dart';

import '../../babifix_design_system.dart';
import '../../services/babifix_api.dart';
import '../../shared/app_palette_mode.dart';
import '../../shared/error_utils.dart';
import '../../shared/widgets/babifix_button.dart';
import '../../shared/widgets/babifix_ring_loader.dart';
import '../../shared/widgets/babifix_snackbar.dart';

/// Gestion de l'equipe (Chef d'Equipe & Apprentis par palier) et preference de
/// decaissement hebdomadaire Task Force B2B (Option A libre / Option B vendredi).
class TeamManagementScreen extends StatefulWidget {
  const TeamManagementScreen({
    super.key,
    required this.paletteMode,
    this.isTaskForceB2b = false,
    this.initialPayoutMode = 'on_demand',
  });

  final AppPaletteMode paletteMode;
  final bool isTaskForceB2b;
  final String initialPayoutMode;

  @override
  State<TeamManagementScreen> createState() => _TeamManagementScreenState();
}

class _TeamManagementScreenState extends State<TeamManagementScreen> {
  bool _loading = true;
  bool _busyAction = false;
  String? _error;
  Map<String, dynamic> _policy = {};
  int _usedSlots = 0;
  List<Map<String, dynamic>> _assistants = [];
  late String _payoutMode;

  @override
  void initState() {
    super.initState();
    _payoutMode = widget.initialPayoutMode;
    _loadTeam();
  }

  Future<void> _loadTeam() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final res = await TeamApi.listTeam();
      if (!mounted) return;
      setState(() {
        _policy = Map<String, dynamic>.from((res['policy'] as Map?) ?? {});
        _usedSlots = (res['used_slots'] as num?)?.toInt() ?? 0;
        _assistants = ((res['assistants'] as List?) ?? [])
            .whereType<Map>()
            .map((e) => Map<String, dynamic>.from(e))
            .toList();
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = userFriendlyError(e);
        _loading = false;
      });
    }
  }

  Future<void> _openAddAssistantSheet() async {
    final nameCtl = TextEditingController();
    final cniCtl = TextEditingController();
    final photoCtl = TextEditingController();
    final phoneCtl = TextEditingController();
    final canDelegate = _policy['can_delegate_senior'] == true;
    String selectedRole = 'APPRENTI';
    bool submitting = false;

    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setS) => Padding(
          padding: EdgeInsets.fromLTRB(
            20,
            16,
            20,
            MediaQuery.viewInsetsOf(ctx).bottom + MediaQuery.paddingOf(ctx).bottom + 20,
          ),
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  'Ajouter un assistant ou apprenti',
                  style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800),
                ),
                const SizedBox(height: 6),
                const Text(
                  'Zero inconnu sur le chantier : toute personne intervenant avec vous doit etre validee par BABIFIX (CNI + photo).',
                  style: TextStyle(fontSize: 12.5, color: Color(0xFF475569)),
                ),
                const SizedBox(height: 14),
                TextField(
                  controller: nameCtl,
                  textCapitalization: TextCapitalization.words,
                  decoration: const InputDecoration(
                    labelText: 'Nom complet',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: cniCtl,
                  decoration: const InputDecoration(
                    labelText: 'Numero CNI / Attestation identite',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: photoCtl,
                  decoration: const InputDecoration(
                    labelText: 'URL Photo d\'identite',
                    hintText: 'Ex: /media/assistant_photo.jpg',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: phoneCtl,
                  keyboardType: TextInputType.phone,
                  decoration: const InputDecoration(
                    labelText: 'Telephone (optionnel)',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                ),
                const SizedBox(height: 12),
                DropdownButtonFormField<String>(
                  initialValue: selectedRole,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Habilitation chantier',
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                  items: [
                    const DropdownMenuItem(
                      value: 'APPRENTI',
                      child: Text('Apprenti (presence patron obligatoire)'),
                    ),
                    if (canDelegate)
                      const DropdownMenuItem(
                        value: 'DELEGUE_SENIOR',
                        child: Text('Technicien Senior Delegue (Pro Gold autonome)'),
                      ),
                  ],
                  onChanged: (v) {
                    if (v != null) setS(() => selectedRole = v);
                  },
                ),
                if (!canDelegate) ...[
                  const SizedBox(height: 6),
                  const Text(
                    'Astuce : passez au palier Pro Gold pour deleguer un technicien senior en autonomie avec son propre QR.',
                    style: TextStyle(fontSize: 11.5, color: Color(0xFFB45309)),
                  ),
                ],
                const SizedBox(height: 16),
                BabifixButton(
                  label: submitting ? 'Envoi...' : 'Soumettre pour validation Admin',
                  icon: Icons.verified_user_rounded,
                  isLoading: submitting,
                  onPressed: submitting
                      ? null
                      : () async {
                          setS(() => submitting = true);
                          try {
                            await TeamApi.addAssistant(
                              fullName: nameCtl.text,
                              cniNumber: cniCtl.text,
                              photoUrl: photoCtl.text.isEmpty ? '/media/default_avatar.png' : photoCtl.text,
                              phone: phoneCtl.text,
                              role: selectedRole,
                            );
                            if (!ctx.mounted) return;
                            Navigator.pop(ctx);
                            showBabifixToast(
                              context,
                              type: BabifixToastType.success,
                              message: 'Assistant enregistre. En attente de validation Admin.',
                            );
                            await _loadTeam();
                          } catch (e) {
                            if (ctx.mounted) {
                              setS(() => submitting = false);
                              showBabifixToast(
                                ctx,
                                type: BabifixToastType.error,
                                message: userFriendlyError(e),
                              );
                            }
                          }
                        },
                ),
              ],
            ),
          ),
        ),
      ),
    );
    nameCtl.dispose();
    cniCtl.dispose();
    photoCtl.dispose();
    phoneCtl.dispose();
  }

  Future<void> _deactivate(int id) async {
    if (_busyAction) return;
    setState(() => _busyAction = true);
    try {
      await TeamApi.deactivateAssistant(id);
      if (!mounted) return;
      showBabifixToast(
        context,
        type: BabifixToastType.info,
        message: 'Assistant retire de votre equipe active.',
      );
      await _loadTeam();
    } catch (e) {
      if (mounted) {
        showBabifixToast(context, type: BabifixToastType.error, message: userFriendlyError(e));
      }
    } finally {
      if (mounted) setState(() => _busyAction = false);
    }
  }

  Future<void> _updatePayoutMode(String mode) async {
    if (_busyAction || _payoutMode == mode) return;
    setState(() => _busyAction = true);
    try {
      await TeamApi.setPayoutMode(mode);
      if (!mounted) return;
      setState(() {
        _payoutMode = mode;
        _busyAction = false;
      });
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: mode == 'weekly_friday'
            ? 'Option B activee : virement groupe automatique chaque vendredi 16h.'
            : 'Option A activee : retrait libre a la demande.',
      );
    } catch (e) {
      if (mounted) {
        setState(() => _busyAction = false);
        showBabifixToast(context, type: BabifixToastType.error, message: userFriendlyError(e));
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final isDark = BabifixDesign.isDark(context);
    final surface = BabifixDesign.surfaceOf(context);
    final textPrimary = BabifixDesign.textPrimaryOf(context);
    final textMuted = BabifixDesign.textMutedOf(context);
    final border = BabifixDesign.borderOf(context);
    final maxSlots = (_policy['max_assistants'] as num?)?.toInt() ?? 1;
    final tier = (_policy['tier'] ?? 'standard').toString().toUpperCase();
    final canDelegate = _policy['can_delegate_senior'] == true;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Mon Equipe & Apprentis'),
      ),
      body: _loading
          ? const Center(child: BabifixRingLoader())
          : RefreshIndicator(
              onRefresh: _loadTeam,
              child: ListView(
                padding: const EdgeInsets.all(16),
                children: [
                  if (_error != null)
                    Container(
                      padding: const EdgeInsets.all(12),
                      margin: const EdgeInsets.only(bottom: 12),
                      decoration: BoxDecoration(
                        color: const Color(0xFFFEF2F2),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: const Color(0xFFFCA5A5)),
                      ),
                      child: Text(
                        _error!,
                        style: const TextStyle(color: Color(0xFF991B1B), fontSize: 13),
                      ),
                    ),
                  Container(
                    padding: const EdgeInsets.all(16),
                    decoration: BoxDecoration(
                      color: surface,
                      borderRadius: BorderRadius.circular(14),
                      border: Border.all(color: border),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                'Palier $tier : $_usedSlots / $maxSlots assistant(s)',
                                style: TextStyle(
                                  fontSize: 15,
                                  fontWeight: FontWeight.w800,
                                  color: textPrimary,
                                ),
                              ),
                            ),
                            Container(
                              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                              decoration: BoxDecoration(
                                color: canDelegate ? const Color(0xFFFEF3C7) : const Color(0xFFE0F2FE),
                                borderRadius: BorderRadius.circular(20),
                              ),
                              child: Text(
                                canDelegate ? 'Delegation Pro Gold' : 'Patron obligatoire',
                                style: TextStyle(
                                  fontSize: 11.5,
                                  fontWeight: FontWeight.w700,
                                  color: canDelegate ? const Color(0xFF92400E) : const Color(0xFF0369A1),
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 8),
                        Text(
                          'Standard : 1 apprenti max (presence patron obligatoire) · Pro Silver : 3 assistants max · Pro Gold : 5 assistants + delegation senior autonome.',
                          style: TextStyle(fontSize: 12.5, color: textMuted, height: 1.4),
                        ),
                        const SizedBox(height: 12),
                        BabifixButton(
                          label: 'Declarer un apprenti / assistant',
                          icon: Icons.person_add_alt_1_rounded,
                          onPressed: _usedSlots < maxSlots ? _openAddAssistantSheet : null,
                        ),
                      ],
                    ),
                  ),
                  if (widget.isTaskForceB2b) ...[
                    const SizedBox(height: 14),
                    Container(
                      padding: const EdgeInsets.all(16),
                      decoration: BoxDecoration(
                        color: surface,
                        borderRadius: BorderRadius.circular(14),
                        border: Border.all(color: border),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Decaissement Task Force B2B',
                            style: TextStyle(
                              fontSize: 14.5,
                              fontWeight: FontWeight.w800,
                              color: textPrimary,
                            ),
                          ),
                          const SizedBox(height: 6),
                          Text(
                            'Choisissez entre le retrait libre apres mission (Option A) ou le virement automatique du cumul chaque vendredi a 16h00 (Option B).',
                            style: TextStyle(fontSize: 12.5, color: textMuted),
                          ),
                          const SizedBox(height: 12),
                          Wrap(
                            spacing: 8,
                            runSpacing: 8,
                            children: [
                              ChoiceChip(
                                label: const Text('Option A : Retrait libre'),
                                selected: _payoutMode == 'on_demand',
                                onSelected: (_) => _updatePayoutMode('on_demand'),
                              ),
                              ChoiceChip(
                                label: const Text('Option B : Virement vendredi 16h'),
                                selected: _payoutMode == 'weekly_friday',
                                onSelected: (_) => _updatePayoutMode('weekly_friday'),
                              ),
                            ],
                          ),
                        ],
                      ),
                    ),
                  ],
                  const SizedBox(height: 18),
                  Text(
                    'Membres declares (${_assistants.length})',
                    style: TextStyle(
                      fontSize: 14,
                      fontWeight: FontWeight.w800,
                      color: textPrimary,
                    ),
                  ),
                  const SizedBox(height: 8),
                  if (_assistants.isEmpty)
                    Container(
                      padding: const EdgeInsets.all(18),
                      decoration: BoxDecoration(
                        color: surface,
                        borderRadius: BorderRadius.circular(14),
                        border: Border.all(color: border),
                      ),
                      child: Text(
                        'Aucun assistant declare pour le moment. Tout apprenti sur chantier doit etre prealablement valide ici.',
                        style: TextStyle(fontSize: 13, color: textMuted),
                      ),
                    )
                  else
                    ..._assistants.map((a) {
                      final st = (a['status'] ?? 'PENDING').toString();
                      final approved = st == 'APPROVED';
                      final rejected = st == 'REJECTED';
                      final badgeBg = approved
                          ? (isDark ? const Color(0xFF064E3B) : const Color(0xFFECFDF5))
                          : (rejected
                              ? const Color(0xFFFEF2F2)
                              : const Color(0xFFFFFBEB));
                      final badgeFg = approved
                          ? (isDark ? const Color(0xFF6EE7B7) : const Color(0xFF047857))
                          : (rejected ? const Color(0xFFB91C1C) : const Color(0xFFB45309));
                      return Container(
                        margin: const EdgeInsets.only(bottom: 10),
                        padding: const EdgeInsets.all(14),
                        decoration: BoxDecoration(
                          color: surface,
                          borderRadius: BorderRadius.circular(14),
                          border: Border.all(color: border),
                        ),
                        child: Row(
                          children: [
                            CircleAvatar(
                              radius: 20,
                              backgroundColor: badgeBg,
                              child: Icon(Icons.person_rounded, color: badgeFg, size: 20),
                            ),
                            const SizedBox(width: 12),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    '${a['full_name'] ?? a['public_name'] ?? 'Assistant'}',
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(
                                      fontWeight: FontWeight.w700,
                                      fontSize: 14,
                                      color: textPrimary,
                                    ),
                                  ),
                                  const SizedBox(height: 2),
                                  Text(
                                    '${a['role_label'] ?? a['role']} · CNI ${a['cni_masked'] ?? '***'}',
                                    maxLines: 2,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(fontSize: 12, color: textMuted),
                                  ),
                                  const SizedBox(height: 6),
                                  Container(
                                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                                    decoration: BoxDecoration(
                                      color: badgeBg,
                                      borderRadius: BorderRadius.circular(8),
                                    ),
                                    child: Text(
                                      '${a['status_label'] ?? st}',
                                      style: TextStyle(
                                        fontSize: 11,
                                        fontWeight: FontWeight.w700,
                                        color: badgeFg,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                            if (st != 'REVOKED')
                              IconButton(
                                tooltip: 'Retirer de l\'equipe',
                                onPressed: () => _deactivate((a['id'] as num).toInt()),
                                icon: const Icon(Icons.person_remove_outlined, color: Color(0xFFDC2626)),
                              ),
                          ],
                        ),
                      );
                    }),
                ],
              ),
            ),
    );
  }
}
