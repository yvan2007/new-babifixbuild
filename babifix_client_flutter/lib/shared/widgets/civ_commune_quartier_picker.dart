import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:geolocator/geolocator.dart';
import 'package:http/http.dart' as http;

import '../data/civ_locations.dart';

class CivLocationSelection {
  final String commune;
  final String quartier;
  final double? lat;
  final double? lon;

  const CivLocationSelection({
    required this.commune,
    required this.quartier,
    this.lat,
    this.lon,
  });

  String get formatted => formatCivLocation(commune, quartier);
}

/// Trouve la commune CI la plus proche de (lat, lon) par distance geometrique.
CivCommune _nearestCivCommune(double lat, double lon) {
  var best = kCivCommunes.first;
  var bestD = double.infinity;
  for (final c in kCivCommunes) {
    final dLat = lat - c.lat;
    final dLon = (lon - c.lon) * math.cos(lat * math.pi / 180.0);
    final d2 = dLat * dLat + dLon * dLon;
    if (d2 < bestD) {
      bestD = d2;
      best = c;
    }
  }
  return best;
}

/// Detecte en temps reel la commune et le quartier via GPS + Nominatim (repli hors-ligne).
Future<CivLocationSelection?> detectCurrentCivLocation(BuildContext context) async {
  try {
    final serviceEnabled = await Geolocator.isLocationServiceEnabled();
    if (!serviceEnabled) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Activez le GPS de votre telephone pour vous localiser.')),
        );
      }
      return null;
    }
    var permission = await Geolocator.checkPermission();
    if (permission == LocationPermission.denied) {
      permission = await Geolocator.requestPermission();
    }
    if (permission == LocationPermission.denied ||
        permission == LocationPermission.deniedForever) {
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Autorisation de localisation refusee. Choisissez votre commune manuellement.')),
        );
      }
      return null;
    }

    final pos = await Geolocator.getCurrentPosition(
      locationSettings: const LocationSettings(
        accuracy: LocationAccuracy.medium,
        timeLimit: Duration(seconds: 12),
      ),
    );

    String communeName = '';
    String quartierName = '';
    try {
      final uri = Uri.parse(
        'https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${pos.latitude}&lon=${pos.longitude}&zoom=16&addressdetails=1&accept-language=fr',
      );
      final resp = await http
          .get(uri, headers: const {'User-Agent': 'BabifixClient/1.0 (babifix.ci)'})
          .timeout(const Duration(seconds: 8));
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        final addr = (data['address'] as Map<String, dynamic>?) ?? const {};
        final candidates = [
          addr['city_district'],
          addr['municipality'],
          addr['town'],
          addr['city'],
          addr['county'],
        ].whereType<String>().map((s) => s.trim()).where((s) => s.isNotEmpty);
        for (final cand in candidates) {
          final found = findCivCommune(cand);
          if (found != null) {
            communeName = found.name;
            break;
          }
        }
        final qRaw = [
          addr['neighbourhood'],
          addr['suburb'],
          addr['quarter'],
          addr['hamlet'],
        ].whereType<String>().map((s) => s.trim()).firstWhere(
              (s) => s.isNotEmpty && s.toLowerCase() != communeName.toLowerCase(),
              orElse: () => '',
            );
        quartierName = qRaw;
      }
    } catch (_) {
      // Hors-ligne / Nominatim lent : repli commune la plus proche
    }

    if (communeName.isEmpty) {
      final nearest = _nearestCivCommune(pos.latitude, pos.longitude);
      communeName = nearest.name;
    }

    return CivLocationSelection(
      commune: communeName,
      quartier: quartierName,
      lat: pos.latitude,
      lon: pos.longitude,
    );
  } catch (_) {
    if (context.mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Position GPS indisponible pour le moment. Reessayez ou choisissez dans la liste.')),
      );
    }
    return null;
  }
}

/// Champ selecteur structure Commune / Ville + Quartier (Cote d'Ivoire)
/// avec detection GPS temps reel et reverse-geocoding Nominatim.
class CivCommuneQuartierField extends StatefulWidget {
  final String commune;
  final String quartier;
  final String label;
  final String hint;
  final bool requireQuartier;
  final bool darkSurface;
  final bool showGpsButton;
  final ValueChanged<CivLocationSelection> onSelected;

  const CivCommuneQuartierField({
    super.key,
    required this.commune,
    this.quartier = '',
    this.label = 'Commune / Ville et quartier',
    this.hint = 'Choisir votre commune et quartier',
    this.requireQuartier = true,
    this.darkSurface = false,
    this.showGpsButton = true,
    required this.onSelected,
  });

  @override
  State<CivCommuneQuartierField> createState() => _CivCommuneQuartierFieldState();
}

class _CivCommuneQuartierFieldState extends State<CivCommuneQuartierField> {
  bool _locating = false;

  Future<void> _locateNow() async {
    if (_locating) return;
    setState(() => _locating = true);
    try {
      final res = await detectCurrentCivLocation(context);
      if (res != null && mounted) {
        widget.onSelected(res);
      }
    } finally {
      if (mounted) setState(() => _locating = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isDark = widget.darkSurface || Theme.of(context).brightness == Brightness.dark;
    final bg = isDark ? const Color(0xFF1A2230) : const Color(0xFFF8FAFC);
    final border = isDark ? const Color(0xFF2E3B4E) : const Color(0xFFCBD5E1);
    final textPrimary = isDark ? Colors.white : const Color(0xFF0F172A);
    final textMuted = isDark ? const Color(0xFF94A3B8) : const Color(0xFF64748B);
    final accent = const Color(0xFFEA580C);
    final gpsAccent = const Color(0xFF0284C7);
    final display = formatCivLocation(widget.commune, widget.quartier);

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (widget.label.isNotEmpty) ...[
          Row(
            children: [
              Expanded(
                child: Text(
                  widget.label,
                  style: TextStyle(
                    fontSize: 12.5,
                    fontWeight: FontWeight.w600,
                    color: isDark ? const Color(0xFFE2E8F0) : const Color(0xFF334155),
                  ),
                ),
              ),
              if (widget.showGpsButton)
                TextButton.icon(
                  onPressed: _locating ? null : _locateNow,
                  style: TextButton.styleFrom(
                    foregroundColor: gpsAccent,
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                    minimumSize: Size.zero,
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                  icon: _locating
                      ? const SizedBox(
                          width: 13,
                          height: 13,
                          child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF0284C7)),
                        )
                      : const Icon(Icons.my_location_rounded, size: 14),
                  label: Text(
                    _locating ? 'Localisation...' : 'GPS temps reel',
                    style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w700),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 6),
        ],
        InkWell(
          borderRadius: BorderRadius.circular(12),
          onTap: () async {
            final res = await showCivLocationPicker(
              context,
              initialCommune: widget.commune,
              initialQuartier: widget.quartier,
              requireQuartier: widget.requireQuartier,
              darkSurface: isDark,
            );
            if (res != null) widget.onSelected(res);
          },
          child: Container(
            width: double.infinity,
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 14),
            decoration: BoxDecoration(
              color: bg,
              borderRadius: BorderRadius.circular(12),
              border: Border.all(color: display.isNotEmpty ? accent.withValues(alpha: 0.65) : border),
            ),
            child: Row(
              children: [
                Icon(
                  Icons.location_on_outlined,
                  size: 20,
                  color: display.isNotEmpty ? accent : textMuted,
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    display.isNotEmpty ? display : widget.hint,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      fontSize: 14.5,
                      fontWeight: display.isNotEmpty ? FontWeight.w600 : FontWeight.w400,
                      color: display.isNotEmpty ? textPrimary : textMuted,
                    ),
                  ),
                ),
                Icon(Icons.keyboard_arrow_down_rounded, color: textMuted),
              ],
            ),
          ),
        ),
      ],
    );
  }
}

Future<CivLocationSelection?> showCivLocationPicker(
  BuildContext context, {
  String initialCommune = '',
  String initialQuartier = '',
  bool requireQuartier = true,
  bool darkSurface = false,
}) {
  return showModalBottomSheet<CivLocationSelection>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    backgroundColor: Colors.transparent,
    builder: (ctx) => _CivLocationSheet(
      initialCommune: initialCommune,
      initialQuartier: initialQuartier,
      requireQuartier: requireQuartier,
      darkSurface: darkSurface || Theme.of(ctx).brightness == Brightness.dark,
    ),
  );
}

class _CivLocationSheet extends StatefulWidget {
  final String initialCommune;
  final String initialQuartier;
  final bool requireQuartier;
  final bool darkSurface;

  const _CivLocationSheet({
    required this.initialCommune,
    required this.initialQuartier,
    required this.requireQuartier,
    required this.darkSurface,
  });

  @override
  State<_CivLocationSheet> createState() => _CivLocationSheetState();
}

class _CivLocationSheetState extends State<_CivLocationSheet> {
  final _searchCtrl = TextEditingController();
  final _otherQuartierCtrl = TextEditingController();
  CivCommune? _selectedCommune;
  String _query = '';
  bool _manualQuartier = false;

  @override
  void initState() {
    super.initState();
    final parsed = parseCivLocation(
      formatCivLocation(widget.initialCommune, widget.initialQuartier),
    );
    _selectedCommune = findCivCommune(parsed.commune);
    if (parsed.quartier.isNotEmpty &&
        _selectedCommune != null &&
        !_selectedCommune!.quartiers.contains(parsed.quartier)) {
      _otherQuartierCtrl.text = parsed.quartier;
    }
  }

  @override
  void dispose() {
    _searchCtrl.dispose();
    _otherQuartierCtrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final isDark = widget.darkSurface;
    final sheetBg = isDark ? const Color(0xFF0F172A) : Colors.white;
    final cardBg = isDark ? const Color(0xFF1E293B) : const Color(0xFFF8FAFC);
    final textPrimary = isDark ? Colors.white : const Color(0xFF0F172A);
    final textMuted = isDark ? const Color(0xFF94A3B8) : const Color(0xFF64748B);
    final border = isDark ? const Color(0xFF334155) : const Color(0xFFE2E8F0);
    final accent = const Color(0xFFEA580C);
    final qLow = _query.trim().toLowerCase();

    final bottomInset = MediaQuery.of(context).viewInsets.bottom;
    return AnimatedPadding(
      duration: const Duration(milliseconds: 180),
      padding: EdgeInsets.only(bottom: bottomInset),
      child: Container(
        height: MediaQuery.of(context).size.height * 0.78,
        decoration: BoxDecoration(
          color: sheetBg,
          borderRadius: const BorderRadius.vertical(top: Radius.circular(22)),
        ),
        child: Column(
          children: [
            const SizedBox(height: 10),
            Container(
              width: 40,
              height: 4,
              decoration: BoxDecoration(
                color: border,
                borderRadius: BorderRadius.circular(2),
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
              child: Row(
                children: [
                  if (_selectedCommune != null && widget.requireQuartier)
                    IconButton(
                      onPressed: () {
                        setState(() {
                          _selectedCommune = null;
                          _query = '';
                          _searchCtrl.clear();
                          _manualQuartier = false;
                        });
                      },
                      icon: Icon(Icons.arrow_back_rounded, color: textPrimary),
                    ),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          _selectedCommune == null || !widget.requireQuartier
                              ? 'Choisir une commune ou ville'
                              : 'Quartier · ${_selectedCommune!.name}',
                          style: TextStyle(
                            fontSize: 16.5,
                            fontWeight: FontWeight.w700,
                            color: textPrimary,
                          ),
                        ),
                        Text(
                          _selectedCommune == null || !widget.requireQuartier
                              ? 'Abidjan, Grand-Bassam et principales villes CI'
                              : 'Selectionnez votre quartier precis',
                          style: TextStyle(fontSize: 12, color: textMuted),
                        ),
                      ],
                    ),
                  ),
                  IconButton(
                    onPressed: () => Navigator.of(context).pop(),
                    icon: Icon(Icons.close_rounded, color: textMuted),
                  ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
              child: TextField(
                controller: _searchCtrl,
                onChanged: (v) => setState(() => _query = v),
                style: TextStyle(color: textPrimary),
                decoration: InputDecoration(
                  prefixIcon: Icon(Icons.search_rounded, color: textMuted),
                  hintText: _selectedCommune == null || !widget.requireQuartier
                      ? 'Rechercher Cocody, Marcory, Bassam...'
                      : 'Rechercher un quartier...',
                  hintStyle: TextStyle(color: textMuted),
                  filled: true,
                  fillColor: cardBg,
                  contentPadding: const EdgeInsets.symmetric(vertical: 12),
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(12),
                    borderSide: BorderSide(color: border),
                  ),
                  enabledBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(12),
                    borderSide: BorderSide(color: border),
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(12),
                    borderSide: BorderSide(color: accent),
                  ),
                ),
              ),
            ),
            Expanded(
              child: _selectedCommune == null || !widget.requireQuartier
                  ? _buildCommuneList(qLow, textPrimary, textMuted, border, accent)
                  : _buildQuartierList(qLow, textPrimary, textMuted, border, cardBg, accent),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildCommuneList(
    String qLow,
    Color textPrimary,
    Color textMuted,
    Color border,
    Color accent,
  ) {
    final items = kCivCommunes.where((c) {
      if (qLow.isEmpty) return true;
      return c.name.toLowerCase().contains(qLow) ||
          c.zone.toLowerCase().contains(qLow) ||
          c.quartiers.any((q) => q.toLowerCase().contains(qLow));
    }).toList();

    return ListView.separated(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
      itemCount: items.length,
      separatorBuilder: (_, __) => Divider(height: 1, color: border),
      itemBuilder: (_, i) {
        final c = items[i];
        final isCur = _selectedCommune?.name == c.name;
        return ListTile(
          contentPadding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
          leading: Icon(
            isCur ? Icons.check_circle_rounded : Icons.location_city_outlined,
            color: isCur ? accent : textMuted,
          ),
          title: Text(
            c.name,
            style: TextStyle(
              fontWeight: isCur ? FontWeight.w700 : FontWeight.w600,
              color: textPrimary,
            ),
          ),
          subtitle: Text(
            '${c.zone} · ${c.quartiers.length} quartiers',
            style: TextStyle(fontSize: 12, color: textMuted),
          ),
          trailing: Icon(Icons.chevron_right_rounded, color: textMuted),
          onTap: () {
            if (!widget.requireQuartier) {
              Navigator.of(context).pop(
                CivLocationSelection(
                  commune: c.name,
                  quartier: '',
                  lat: c.lat,
                  lon: c.lon,
                ),
              );
              return;
            }
            setState(() {
              _selectedCommune = c;
              _query = '';
              _searchCtrl.clear();
              _manualQuartier = false;
            });
          },
        );
      },
    );
  }

  Widget _buildQuartierList(
    String qLow,
    Color textPrimary,
    Color textMuted,
    Color border,
    Color cardBg,
    Color accent,
  ) {
    final c = _selectedCommune!;
    final quartiers = c.quartiers
        .where((q) => qLow.isEmpty || q.toLowerCase().contains(qLow))
        .toList();

    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
      children: [
        ListTile(
          contentPadding: const EdgeInsets.symmetric(horizontal: 6),
          leading: Icon(Icons.my_location_rounded, color: accent),
          title: Text(
            'Tout ${c.name} (sans preciser de quartier)',
            style: TextStyle(fontWeight: FontWeight.w600, color: accent),
          ),
          onTap: () => Navigator.of(context).pop(
            CivLocationSelection(
              commune: c.name,
              quartier: '',
              lat: c.lat,
              lon: c.lon,
            ),
          ),
        ),
        Divider(height: 1, color: border),
        ...quartiers.map(
          (q) => Column(
            children: [
              ListTile(
                contentPadding: const EdgeInsets.symmetric(horizontal: 6),
                leading: Icon(Icons.place_outlined, color: textMuted, size: 20),
                title: Text(
                  q,
                  style: TextStyle(fontWeight: FontWeight.w500, color: textPrimary),
                ),
                onTap: () => Navigator.of(context).pop(
                  CivLocationSelection(
                    commune: c.name,
                    quartier: q,
                    lat: c.lat,
                    lon: c.lon,
                  ),
                ),
              ),
              Divider(height: 1, color: border),
            ],
          ),
        ),
        ListTile(
          contentPadding: const EdgeInsets.symmetric(horizontal: 6),
          leading: Icon(Icons.edit_location_alt_outlined, color: textMuted),
          title: Text(
            '$kCivOtherQuartier (preciser)',
            style: TextStyle(fontWeight: FontWeight.w600, color: textPrimary),
          ),
          onTap: () => setState(() => _manualQuartier = !_manualQuartier),
        ),
        if (_manualQuartier) ...[
          const SizedBox(height: 6),
          Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _otherQuartierCtrl,
                  style: TextStyle(color: textPrimary),
                  decoration: InputDecoration(
                    hintText: 'Nom du quartier ou repere',
                    hintStyle: TextStyle(color: textMuted),
                    filled: true,
                    fillColor: cardBg,
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(10),
                      borderSide: BorderSide(color: border),
                    ),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              ElevatedButton(
                style: ElevatedButton.styleFrom(
                  backgroundColor: accent,
                  foregroundColor: Colors.white,
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                ),
                onPressed: () {
                  final custom = _otherQuartierCtrl.text.trim();
                  if (custom.isEmpty) return;
                  Navigator.of(context).pop(
                    CivLocationSelection(
                      commune: c.name,
                      quartier: custom,
                      lat: c.lat,
                      lon: c.lon,
                    ),
                  );
                },
                child: const Text('Valider'),
              ),
            ],
          ),
        ],
      ],
    );
  }
}
