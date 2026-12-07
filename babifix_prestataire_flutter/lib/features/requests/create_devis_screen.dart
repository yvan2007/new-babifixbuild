import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:image_picker/image_picker.dart';
import '../../babifix_api_config.dart';
import '../../babifix_design_system.dart';
import '../../shared/auth_utils.dart';
import '../../shared/error_utils.dart';
import '../../shared/widgets/babifix_button.dart';

class CreateDevisScreen extends StatefulWidget {
  final String reservationReference;
  final Map<String, dynamic> reservationDetails;
  final VoidCallback onBack;
  final VoidCallback onDevisCreated;

  const CreateDevisScreen({
    super.key,
    required this.reservationReference,
    required this.reservationDetails,
    required this.onBack,
    required this.onDevisCreated,
  });

  @override
  State<CreateDevisScreen> createState() => _CreateDevisScreenState();
}

class _CreateDevisScreenState extends State<CreateDevisScreen> {
  final _diagnosticCtrl = TextEditingController();
  final _noteCtrl = TextEditingController();
  // Devis en 2 temps : estimation (fourchette indicative, non payable).
  bool _estEstimation = false;
  final _prixMinCtrl = TextEditingController();
  final _prixMaxCtrl = TextEditingController();
  DateTime? _dateProposee;
  TimeOfDay? _heureDebut;
  TimeOfDay? _heureFin;
  int _validiteJours = 7;
  bool _submitting = false;

  // Taux de commission EFFECTIF du prestataire (fraction, ex. 0.08 en GOLD).
  // Récupéré depuis /api/prestataire/me, sinon 18 % par défaut. Sert au calcul
  // ET à l'affichage du bon pourcentage (avant : 18 % figé, faux pour premium).
  double _commissionRate = 0.18;
  Map<String, dynamic>? _smartBenchmark;
  double _plafondInterventionFcfa = 0;

  @override
  void initState() {
    super.initState();
    _loadCommissionRate();
    _loadSmartAssist();
  }

  Future<void> _loadSmartAssist() async {
    try {
      final token = await readStoredApiToken();
      if (token == null || token.isEmpty) return;
      final desc = [
        widget.reservationDetails['title'] ?? '',
        widget.reservationDetails['description_probleme'] ?? '',
      ].where((s) => '$s'.trim().isNotEmpty).join(' ');
      final uri = Uri.parse(
        '${babifixApiBaseUrl()}/api/prestataire/smart/devis-assist/',
      ).replace(queryParameters: {'description': desc});
      final resp = await http.get(
        uri,
        headers: {'Authorization': 'Bearer $token'},
      ).timeout(const Duration(seconds: 6));
      if (resp.statusCode == 200 && mounted) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        final bench = data['benchmark'];
        if (bench is Map<String, dynamic>) {
          setState(() => _smartBenchmark = bench);
        }
      }
    } catch (_) {}
  }

  Future<void> _loadCommissionRate() async {
    try {
      final token = await readStoredApiToken();
      if (token == null || token.isEmpty) return;
      final resp = await http.get(
        Uri.parse('${babifixApiBaseUrl()}/api/prestataire/me'),
        headers: {'Authorization': 'Bearer $token'},
      );
      if (resp.statusCode != 200) return;
      final data = jsonDecode(resp.body) as Map<String, dynamic>;
      final prov = data['provider'] as Map<String, dynamic>? ?? data;
      final pct = prov['commission_rate_effective'] ??
          data['commission_rate_effective'];
      final v = (pct is num) ? pct.toDouble() : double.tryParse('$pct');
      final plafondRaw = prov['plafond_intervention_fcfa'] ??
          data['plafond_intervention_fcfa'];
      final plafondVal = (plafondRaw is num)
          ? plafondRaw.toDouble()
          : (double.tryParse('$plafondRaw') ?? 0.0);
      if (mounted) {
        setState(() {
          if (v != null && v > 0) _commissionRate = v / 100.0;
          if (plafondVal > 0) _plafondInterventionFcfa = plafondVal;
        });
      }
    } catch (_) {}
  }

  final List<_LigneDevis> _lignes = [];
  // Photos jointes au devis (data:image base64) — visibles par le client.
  final List<String> _photos = [];

  Future<void> _pickPhotos() async {
    try {
      final imgs = await ImagePicker()
          .pickMultiImage(imageQuality: 60, maxWidth: 1280);
      for (final x in imgs) {
        if (_photos.length >= 6) break;
        final bytes = await x.readAsBytes();
        _photos.add('data:image/jpeg;base64,${base64Encode(bytes)}');
      }
      if (mounted) setState(() {});
    } catch (_) {}
  }

  @override
  void dispose() {
    _diagnosticCtrl.dispose();
    _prixMinCtrl.dispose();
    _prixMaxCtrl.dispose();
    _noteCtrl.dispose();
    super.dispose();
  }

  void _addLigne(String type) {
    setState(() {
      _lignes.add(_LigneDevis(type: type));
    });
  }

  void _removeLigne(int index) {
    setState(() {
      _lignes.removeAt(index);
    });
  }

  double get _sousTotal => _lignes.fold(0, (sum, l) => sum + l.total);

  Future<void> _submit() async {
    if (_diagnosticCtrl.text.trim().isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Veuillez entrer un diagnostic')),
      );
      return;
    }

    final prixMin = double.tryParse(
            _prixMinCtrl.text.replaceAll(',', '.').trim()) ??
        0;
    final prixMax = double.tryParse(
            _prixMaxCtrl.text.replaceAll(',', '.').trim()) ??
        0;
    if (_estEstimation) {
      if (prixMin <= 0 || prixMax <= 0) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
              content: Text('Indiquez une fourchette (min et max).')),
        );
        return;
      }
    } else if (_lignes.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Ajoutez au moins une ligne de devis')),
      );
      return;
    }

    setState(() => _submitting = true);

    final token = await readStoredApiToken();
    if (token == null) {
      setState(() => _submitting = false);
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(const SnackBar(content: Text('Non connecté')));
      }
      return;
    }

    try {
      final uri = Uri.parse(
        '${babifixApiBaseUrl()}/api/prestataire/requests/${widget.reservationReference}/devis',
      );

      String fmtTime(TimeOfDay t) =>
          '${t.hour.toString().padLeft(2, '0')}:${t.minute.toString().padLeft(2, '0')}';

      final payload = {
        'diagnostic': _diagnosticCtrl.text.trim(),
        if (_dateProposee != null)
          'date_proposee': _dateProposee!.toIso8601String().split('T')[0],
        if (_heureDebut != null) 'heure_debut': fmtTime(_heureDebut!),
        if (_heureFin != null) 'heure_fin': fmtTime(_heureFin!),
        'validite_jours': _validiteJours,
        'note_prestataire': _noteCtrl.text.trim(),
        if (_photos.isNotEmpty) 'photos': _photos,
        if (_estEstimation) ...{
          'est_estimation': true,
          'prix_min': prixMin,
          'prix_max': prixMax,
          'lignes': const [],
        } else
          'lignes': _lignes
              .map(
                (l) => {
                  'type_ligne': l.type,
                  'description': l.description,
                  'quantite': l.quantite,
                  'prix_unitaire': l.prixUnitaire,
                },
              )
              .toList(),
      };

      final resp = await http.post(
        uri,
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
        body: jsonEncode(payload),
      );

      if (resp.statusCode == 200) {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text(_estEstimation
                  ? 'Estimation envoyée au client.'
                  : 'Devis envoyé avec succès!'),
            ),
          );
          widget.onDevisCreated();
        }
      } else {
        if (mounted) {
          ScaffoldMessenger.of(
            context,
          ).showSnackBar(SnackBar(content: Text(apiErrorMessage(resp.body) ?? userFriendlyError(null, resp.statusCode))));
        }
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(userFriendlyError(e))));
      }
    }

    if (mounted) setState(() => _submitting = false);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        leading: IconButton(
          icon: const Icon(Icons.arrow_back),
          onPressed: widget.onBack,
        ),
        title: const Text('Créer un devis'),
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildReservationInfo(),
            const SizedBox(height: 16),
            _buildModeSection(),
            const SizedBox(height: 16),
            _buildDiagnosticSection(),
            const SizedBox(height: 16),
            _buildDateTimeSection(),
            const SizedBox(height: 16),
            if (_estEstimation)
              _buildEstimationSection()
            else
              _buildLignesSection(),
            const SizedBox(height: 16),
            _buildValiditeSection(),
            const SizedBox(height: 24),
            if (!_estEstimation) ...[
              _buildTotalSection(),
              const SizedBox(height: 24),
            ],
            _buildSubmitButton(),
            const SizedBox(height: 40),
          ],
        ),
      ),
    );
  }

  Widget _buildReservationInfo() {
    final client = widget.reservationDetails['client'] ?? 'Client';
    final title = widget.reservationDetails['title'] ?? '';
    final description = widget.reservationDetails['description_probleme'] ?? '';

    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Demande de devis',
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
            ),
            const SizedBox(height: 8),
            Text('Client: $client', style: const TextStyle(fontSize: 14)),
            if (title.isNotEmpty)
              Text('Service: $title', style: const TextStyle(fontSize: 14)),
            if (description.isNotEmpty) ...[
              const SizedBox(height: 8),
              Text(
                'Problème: $description',
                style: TextStyle(fontSize: 13, color: Colors.grey[600]),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildModeSection() {
    return Card(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 4, 8, 4),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              value: _estEstimation,
              activeThumbColor: const Color(0xFF06B6D4),
              onChanged: (v) => setState(() => _estEstimation = v),
              title: const Text(
                'Envoyer une estimation',
                style: TextStyle(fontWeight: FontWeight.w800, fontSize: 15),
              ),
              subtitle: const Text(
                'Fourchette indicative (non payable). Vous enverrez ensuite '
                'un devis ferme.',
                style: TextStyle(fontSize: 12),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildEstimationSection() {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Fourchette estimée (FCFA)',
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
            ),
            const SizedBox(height: 4),
            const Text(
              'Le client verra « ~min - max FCFA » à titre indicatif. Aucun '
              'paiement ne sera demandé sur une estimation.',
              style: TextStyle(fontSize: 12, color: Color(0xFF64748B)),
            ),
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: TextField(
                    controller: _prixMinCtrl,
                    keyboardType:
                        const TextInputType.numberWithOptions(decimal: true),
                    decoration: const InputDecoration(
                      labelText: 'Minimum',
                      suffixText: 'FCFA',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ),
                const Padding(
                  padding: EdgeInsets.symmetric(horizontal: 10),
                  child: Text('-',
                      style: TextStyle(
                          fontSize: 18, fontWeight: FontWeight.w800)),
                ),
                Expanded(
                  child: TextField(
                    controller: _prixMaxCtrl,
                    keyboardType:
                        const TextInputType.numberWithOptions(decimal: true),
                    decoration: const InputDecoration(
                      labelText: 'Maximum',
                      suffixText: 'FCFA',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildDiagnosticSection() {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Diagnostic',
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: _diagnosticCtrl,
              maxLines: 4,
              decoration: const InputDecoration(
                hintText:
                    'Décrivez votre diagnostic et les travaux à effectuer...',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 16),
            const Text(
              'Note (optionnel)',
              style: TextStyle(fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: _noteCtrl,
              maxLines: 2,
              decoration: const InputDecoration(
                hintText: 'Informations complémentaires pour le client...',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 16),
            Row(
              children: [
                const Expanded(
                  child: Text(
                    'Photos (optionnel) : visibles par le client',
                    style: TextStyle(fontWeight: FontWeight.w600),
                  ),
                ),
                TextButton.icon(
                  onPressed: _photos.length >= 6 ? null : _pickPhotos,
                  icon: const Icon(Icons.add_a_photo_outlined, size: 18),
                  label: Text('Ajouter (${_photos.length}/6)'),
                ),
              ],
            ),
            if (_photos.isNotEmpty) ...[
              const SizedBox(height: 8),
              SizedBox(
                height: 76,
                child: ListView.separated(
                  scrollDirection: Axis.horizontal,
                  itemCount: _photos.length,
                  separatorBuilder: (_, __) => const SizedBox(width: 8),
                  itemBuilder: (_, i) {
                    final b64 = _photos[i].split(',').last;
                    return Stack(
                      children: [
                        ClipRRect(
                          borderRadius: BorderRadius.circular(8),
                          child: Image.memory(
                            base64Decode(b64),
                            width: 76, height: 76, fit: BoxFit.cover,
                          ),
                        ),
                        Positioned(
                          top: 0, right: 0,
                          child: GestureDetector(
                            onTap: () => setState(() => _photos.removeAt(i)),
                            child: Container(
                              decoration: const BoxDecoration(
                                color: Colors.black54, shape: BoxShape.circle),
                              child: const Icon(Icons.close,
                                  color: Colors.white, size: 16),
                            ),
                          ),
                        ),
                      ],
                    );
                  },
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildDateTimeSection() {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Date et heure proposées',
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
            ),
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    icon: const Icon(Icons.calendar_today),
                    label: Text(
                      _dateProposee != null
                          ? '${_dateProposee!.day}/${_dateProposee!.month}/${_dateProposee!.year}'
                          : 'Choisir une date',
                    ),
                    onPressed: () async {
                      final d = await showDatePicker(
                        context: context,
                        initialDate: DateTime.now().add(
                          const Duration(days: 1),
                        ),
                        firstDate: DateTime.now(),
                        lastDate: DateTime.now().add(const Duration(days: 90)),
                      );
                      if (d != null) setState(() => _dateProposee = d);
                    },
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    icon: const Icon(Icons.schedule),
                    label: Text(
                      _heureDebut != null
                          ? _heureDebut!.format(context)
                          : 'Heure début',
                    ),
                    onPressed: () async {
                      final t = await showTimePicker(
                        context: context,
                        initialTime: TimeOfDay.now(),
                      );
                      if (t != null) setState(() => _heureDebut = t);
                    },
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: OutlinedButton.icon(
                    icon: const Icon(Icons.schedule),
                    label: Text(
                      _heureFin != null
                          ? _heureFin!.format(context)
                          : 'Heure fin',
                    ),
                    onPressed: () async {
                      final t = await showTimePicker(
                        context: context,
                        initialTime: TimeOfDay.now(),
                      );
                      if (t != null) setState(() => _heureFin = t);
                    },
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  void _addSmartItem(Map<String, dynamic> item) {
    final nom = '${item['nom'] ?? ''}'.trim();
    if (nom.isEmpty) return;
    final prix = (item['prix'] is num)
        ? (item['prix'] as num).toDouble()
        : (double.tryParse('${item['prix'] ?? 0}') ?? 0.0);
    final rawType = '${item['type_ligne'] ?? 'FOURNITURE'}'.toUpperCase();
    final type = const ['FOURNITURE', 'MAIN_OEUVRE', 'DEPLACEMENT', 'AUTRE']
            .contains(rawType)
        ? rawType
        : 'FOURNITURE';
    setState(() {
      _lignes.add(
        _LigneDevis(
          type: type,
          description: nom,
          quantite: 1,
          prixUnitaire: prix,
        ),
      );
    });
  }

  String? _devisCoherenceWarning() {
    if (_estEstimation || _sousTotal <= 0) return null;
    if (_plafondInterventionFcfa > 0 && _sousTotal > _plafondInterventionFcfa) {
      return 'Ce total depasse votre plafond d intervention actuel '
          '(${_plafondInterventionFcfa.toStringAsFixed(0)} FCFA).';
    }
    final b = _smartBenchmark;
    if (b == null) return null;
    final minF = (b['min_fcfa'] is num) ? (b['min_fcfa'] as num).toDouble() : 0.0;
    final maxF = (b['max_fcfa'] is num) ? (b['max_fcfa'] as num).toDouble() : 0.0;
    if (minF > 0 && _sousTotal < minF * 0.45) {
      return 'Montant bas par rapport aux constats Abidjan '
          '(${minF.toStringAsFixed(0)} - ${maxF.toStringAsFixed(0)} FCFA) : '
          'verifiez main-d oeuvre et deplacement.';
    }
    if (maxF > 0 && _sousTotal > maxF * 2.4) {
      return 'Montant superieur a la moyenne constatee : detaillez bien '
          'vos fournitures pour rassurer le client.';
    }
    return null;
  }

  Widget _buildLignesSection() {
    final suggested = (_smartBenchmark?['suggested_items'] as List<dynamic>? ??
            const [])
        .whereType<Map>()
        .map((e) => Map<String, dynamic>.from(e))
        .toList();
    final minF = _smartBenchmark?['min_fcfa'];
    final maxF = _smartBenchmark?['max_fcfa'];

    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                const Text(
                  'Lignes de devis',
                  style: TextStyle(fontWeight: FontWeight.w800, fontSize: 16),
                ),
                PopupMenuButton<String>(
                  child: Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 12,
                      vertical: 6,
                    ),
                    decoration: BoxDecoration(
                      color: const Color(0xFF2563EB),
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: const Text(
                      '+ Ajouter',
                      style: TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ),
                  onSelected: _addLigne,
                  itemBuilder: (_) => [
                    const PopupMenuItem(
                      value: 'FOURNITURE',
                      child: Text('Fourniture'),
                    ),
                    const PopupMenuItem(
                      value: 'MAIN_OEUVRE',
                      child: Text('Main d\'œuvre'),
                    ),
                    const PopupMenuItem(
                      value: 'DEPLACEMENT',
                      child: Text('Déplacement'),
                    ),
                    const PopupMenuItem(value: 'AUTRE', child: Text('Autre')),
                  ],
                ),
              ],
            ),
            if (minF != null && maxF != null) ...[
              const SizedBox(height: 8),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                decoration: BoxDecoration(
                  color: const Color(0xFF0284C7).withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(
                    color: const Color(0xFF0284C7).withValues(alpha: 0.25),
                  ),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Repere Abidjan : $minF - $maxF FCFA',
                      style: const TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                        color: Color(0xFF0369A1),
                        fontFeatures: BabifixDesign.tabularFigures,
                      ),
                    ),
                    if (suggested.isNotEmpty) ...[
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        runSpacing: 6,
                        children: [
                          for (final item in suggested.take(3))
                            ActionChip(
                              visualDensity: VisualDensity.compact,
                              label: Text(
                                '+ ${item['nom']} (${item['prix']} F)',
                                style: const TextStyle(fontSize: 11),
                              ),
                              onPressed: () => _addSmartItem(item),
                            ),
                        ],
                      ),
                    ],
                  ],
                ),
              ),
            ],
            const SizedBox(height: 12),
            if (_lignes.isEmpty)
              const Text(
                'Aucune ligne ajoutée',
                style: TextStyle(color: Colors.grey),
              )
            else
              ..._lignes.asMap().entries.map(
                (e) => _buildLigneItem(e.key, e.value),
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildLigneItem(int index, _LigneDevis ligne) {
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.grey[100],
        borderRadius: BorderRadius.circular(8),
      ),
      child: Column(
        children: [
          Row(
            children: [
              Expanded(
                child: DropdownButtonFormField<String>(
                  value: ligne.type,
                  decoration: const InputDecoration(
                    labelText: 'Type',
                    isDense: true,
                  ),
                  items: const [
                    DropdownMenuItem(
                      value: 'FOURNITURE',
                      child: Text('Fourniture'),
                    ),
                    DropdownMenuItem(
                      value: 'MAIN_OEUVRE',
                      child: Text('Main d\'œuvre'),
                    ),
                    DropdownMenuItem(
                      value: 'DEPLACEMENT',
                      child: Text('Déplacement'),
                    ),
                    DropdownMenuItem(value: 'AUTRE', child: Text('Autre')),
                  ],
                  onChanged: (v) => setState(() => ligne.type = v!),
                ),
              ),
              IconButton(
                icon: const Icon(Icons.delete, color: Colors.red),
                onPressed: () => _removeLigne(index),
              ),
            ],
          ),
          const SizedBox(height: 8),
          TextFormField(
            key: ObjectKey(ligne),
            initialValue: ligne.description,
            decoration: const InputDecoration(
              labelText: 'Description',
              isDense: true,
            ),
            onChanged: (v) => ligne.description = v,
          ),
          const SizedBox(height: 8),
          Row(
            children: [
              Expanded(
                child: TextFormField(
                  key: ValueKey('${identityHashCode(ligne)}-qty'),
                  initialValue: '${ligne.quantite}',
                  decoration: const InputDecoration(
                    labelText: 'Quantité',
                    isDense: true,
                  ),
                  keyboardType: TextInputType.number,
                  onChanged: (v) => setState(
                    () => ligne.quantite = int.tryParse(v) ?? 1,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: TextFormField(
                  key: ValueKey('${identityHashCode(ligne)}-pu'),
                  initialValue: ligne.prixUnitaire > 0
                      ? ligne.prixUnitaire.toStringAsFixed(0)
                      : '',
                  decoration: const InputDecoration(
                    labelText: 'Prix unitaire (francs CFA)',
                    isDense: true,
                  ),
                  keyboardType: TextInputType.number,
                  onChanged: (v) => setState(
                    () => ligne.prixUnitaire = double.tryParse(v) ?? 0,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: [
              Text(
                'Total: ${ligne.total.toStringAsFixed(0)} francs CFA',
                style: const TextStyle(fontWeight: FontWeight.w600),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildValiditeSection() {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            const Text(
              'Validité du devis (jours)',
              style: TextStyle(fontWeight: FontWeight.w600),
            ),
            DropdownButton<int>(
              value: _validiteJours,
              items: [3, 5, 7, 10, 14, 30]
                  .map(
                    (v) => DropdownMenuItem(value: v, child: Text('$v jours')),
                  )
                  .toList(),
              onChanged: (v) => setState(() => _validiteJours = v!),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildTotalSection() {
    // Regle d'or Devis Scinde : 0% commission sur FOURNITURE (Ligne A),
    // commission split sur MAIN_OEUVRE (Ligne B : 6% frais garantie client + reste part pro).
    final fournitures = _lignes
        .where((l) => l.type == 'FOURNITURE')
        .fold<double>(0, (s, l) => s + l.total);
    final mainOeuvre = (_sousTotal - fournitures).clamp(0.0, double.infinity);
    final commPct = (_commissionRate * 100).round();
    final clientPct = mainOeuvre > 0 ? 6 : 0;
    final proPct = (commPct > 6) ? (commPct - 6) : 0;
    final fraisGarantieClient = mainOeuvre * clientPct / 100.0;
    final commissionPro = mainOeuvre * proPct / 100.0;
    final net = fournitures + (mainOeuvre - commissionPro);
    final totalClient = fournitures + mainOeuvre + fraisGarantieClient;
    final advisory = _devisCoherenceWarning();

    return Container(
      decoration: BoxDecoration(
        color: BabifixDesign.navy,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: BabifixDesign.borderDark),
      ),
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Column(
          children: [
            if (advisory != null) ...[
              Container(
                width: double.infinity,
                margin: const EdgeInsets.only(bottom: 12),
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                decoration: BoxDecoration(
                  color: const Color(0xFFD97706).withValues(alpha: 0.16),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(
                    color: const Color(0xFFF59E0B).withValues(alpha: 0.5),
                  ),
                ),
                child: Row(
                  children: [
                    const Icon(
                      Icons.info_outline_rounded,
                      size: 16,
                      color: Color(0xFFFBBF24),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        advisory,
                        style: const TextStyle(
                          color: Color(0xFFFEF3C7),
                          fontSize: 11.5,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ],
            if (fournitures > 0) ...[
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const Flexible(
                    child: Text(
                      'Ligne A · Pièces & Fournitures (0%)',
                      style: TextStyle(color: BabifixDesign.textMutedDark),
                    ),
                  ),
                  Text(
                    '${fournitures.toStringAsFixed(0)} FCFA',
                    style: const TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.w600,
                      fontFeatures: BabifixDesign.tabularFigures,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 6),
            ],
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                const Flexible(
                  child: Text(
                    'Ligne B · Main d\'œuvre',
                    style: TextStyle(color: BabifixDesign.textMutedDark),
                  ),
                ),
                Text(
                  '${mainOeuvre.toStringAsFixed(0)} FCFA',
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.w600,
                    fontFeatures: BabifixDesign.tabularFigures,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Flexible(
                  child: Text(
                    'Part artisan ($proPct% sur M.O.)',
                    style: const TextStyle(color: BabifixDesign.textMutedDark),
                  ),
                ),
                Text(
                  '- ${commissionPro.toStringAsFixed(0)} FCFA',
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.w600,
                    fontFeatures: BabifixDesign.tabularFigures,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                const Flexible(
                  child: Text(
                    'Total TTC client (incl. 6% garantie)',
                    style: TextStyle(color: BabifixDesign.textMutedDark, fontSize: 12),
                  ),
                ),
                Text(
                  '${totalClient.toStringAsFixed(0)} FCFA',
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.w600,
                    fontFeatures: BabifixDesign.tabularFigures,
                  ),
                ),
              ],
            ),
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 12),
              child: Divider(color: BabifixDesign.borderDark, height: 1),
            ),
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                const Flexible(
                  child: Text(
                    'Vous recevrez (net)',
                    style: TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.w800,
                      fontSize: 16,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                Flexible(
                  child: FittedBox(
                    fit: BoxFit.scaleDown,
                    child: Text(
                      '${net.toStringAsFixed(0)} FCFA',
                      style: const TextStyle(
                        color: BabifixDesign.cyan,
                        fontWeight: FontWeight.w800,
                        fontSize: 19,
                        fontFeatures: BabifixDesign.tabularFigures,
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSubmitButton() {
    return BabifixButton(
      label: 'Envoyer le devis',
      loadingLabel: 'Envoi en cours...',
      isLoading: _submitting,
      onPressed: _submitting ? null : _submit,
    );
  }
}

class _LigneDevis {
  String type;
  String description;
  int quantite;
  double prixUnitaire;

  _LigneDevis({
    this.type = 'FOURNITURE',
    this.description = '',
    this.quantite = 1,
    this.prixUnitaire = 0,
  });

  double get total => quantite * prixUnitaire;
}
