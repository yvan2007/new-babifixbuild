/// Referentiel structure des communes, villes et quartiers de Cote d'Ivoire.
/// Utilise par les formulaires d'inscription, profil, reservation et filtres
/// afin d'eviter toute saisie manuelle incoherente et tout crash DropdownButton.
class CivCommune {
  final String name;
  final String zone;
  final double lat;
  final double lon;
  final List<String> quartiers;

  const CivCommune({
    required this.name,
    required this.zone,
    required this.lat,
    required this.lon,
    required this.quartiers,
  });
}

const String kCivOtherQuartier = 'Autre quartier';

const List<CivCommune> kCivCommunes = [
  CivCommune(
    name: 'Cocody',
    zone: 'Abidjan',
    lat: 5.3599,
    lon: -3.9870,
    quartiers: [
      'Angre 7e/8e/9e Tranche',
      'Angre Chateau',
      'Angre Djorobite',
      'Angre Gestoci',
      'Angre Star',
      'Attoban',
      'Blockhauss',
      'Bonoumin',
      'Danga',
      'Deux Plateaux Aghien',
      'Deux Plateaux Les Perles',
      'Deux Plateaux Vallon',
      'Faya',
      'M\'Badon',
      'M\'Pouto',
      'Riviera 2',
      'Riviera 3',
      'Riviera 4',
      'Riviera Golf',
      'Riviera Palmeraie',
      'Saint-Jean',
      'Sogephia',
    ],
  ),
  CivCommune(
    name: 'Marcory',
    zone: 'Abidjan',
    lat: 5.3029,
    lon: -3.9822,
    quartiers: [
      'Anoumabo',
      'Bietry',
      'Centre Commercial',
      'HIB',
      'INJS',
      'Marcory Residentiel',
      'Remblais',
      'Zone 4C',
    ],
  ),
  CivCommune(
    name: 'Plateau',
    zone: 'Abidjan',
    lat: 5.3235,
    lon: -4.0246,
    quartiers: [
      'Avenue Chardy',
      'Cite Administrative',
      'Indenie',
      'Quartier des Affaires',
      'Sorbonne',
    ],
  ),
  CivCommune(
    name: 'Treichville',
    zone: 'Abidjan',
    lat: 5.2946,
    lon: -4.0063,
    quartiers: [
      'Arras',
      'Belleville',
      'Biafra',
      'Gare de Bassam',
      'Zone 3',
    ],
  ),
  CivCommune(
    name: 'Koumassi',
    zone: 'Abidjan',
    lat: 5.2951,
    lon: -3.9502,
    quartiers: [
      'Grand Campement',
      'Nord-Est',
      'Prodomo',
      'Remblais',
      'Sicogi',
      'Zone Industrielle',
    ],
  ),
  CivCommune(
    name: 'Port-Bouet',
    zone: 'Abidjan',
    lat: 5.2571,
    lon: -3.9277,
    quartiers: [
      'Adjahui',
      'Aeroport',
      'Derriere Wharf',
      'Gonzalez',
      'Jean-Folly',
      'Vridi Canal',
      'Vridi Cite',
      'Vridi Zone Industrielle',
    ],
  ),
  CivCommune(
    name: 'Yopougon',
    zone: 'Abidjan',
    lat: 5.3453,
    lon: -4.0840,
    quartiers: [
      'Ananeraie',
      'Andokoi',
      'Gesco',
      'Koute',
      'Maroc',
      'Micao',
      'Niangon Nord',
      'Niangon Sud',
      'Nouveau Quartier',
      'Port-Bouet 2',
      'Selmer',
      'Sideci',
      'Siporex',
      'Toit Rouge',
      'Wassakara',
      'Zone Industrielle',
    ],
  ),
  CivCommune(
    name: 'Abobo',
    zone: 'Abidjan',
    lat: 5.4241,
    lon: -4.0209,
    quartiers: [
      'Abobo Baoule',
      'Abobo Gare',
      'Anador',
      'Avocatier',
      'Belleville',
      'Derriere Rail',
      'Kennedy',
      'N\'Dotre',
      'PK 18',
      'Sagbe',
      'Samake',
    ],
  ),
  CivCommune(
    name: 'Adjame',
    zone: 'Abidjan',
    lat: 5.3522,
    lon: -4.0257,
    quartiers: [
      '220 Logements',
      'Bracodi',
      'Bromakote',
      'Forum des Marches',
      'Liberte',
      'Saint-Michel',
      'Williamsville',
    ],
  ),
  CivCommune(
    name: 'Attecoube',
    zone: 'Abidjan',
    lat: 5.3338,
    lon: -4.0398,
    quartiers: [
      'Abobo Doume',
      'Agban',
      'Locodjro',
      'Mossikro',
      'Sante',
      'Sebroko',
    ],
  ),
  CivCommune(
    name: 'Bingerville',
    zone: 'Grand Abidjan',
    lat: 5.3558,
    lon: -3.8854,
    quartiers: [
      'Abatta',
      'Akouai-Sante',
      'Bingerville Centre',
      'Blanchon',
      'Cite Fefe',
      'Feh Kesse',
      'Jardin Botanique',
      'Nouvelle Cite',
    ],
  ),
  CivCommune(
    name: 'Anyama',
    zone: 'Grand Abidjan',
    lat: 5.4946,
    lon: -4.0518,
    quartiers: [
      'Ahoue',
      'Anyama Centre',
      'Anyama Gare',
      'Ebimpe',
      'Schneider',
    ],
  ),
  CivCommune(
    name: 'Songon',
    zone: 'Grand Abidjan',
    lat: 5.3204,
    lon: -4.2528,
    quartiers: [
      'Kassemble',
      'Songon Agban',
      'Songon Dagbe',
      'Songon Kassemble',
      'Songon M\'Bratte',
    ],
  ),
  CivCommune(
    name: 'Grand-Bassam',
    zone: 'Sud-Comoe',
    lat: 5.2118,
    lon: -3.7388,
    quartiers: [
      'Imperial',
      'Modeste',
      'Moossou',
      'Mockeyville',
      'Phare',
      'Quartier France',
      'Rosiers',
      'Vitre',
    ],
  ),
  CivCommune(
    name: 'Dabou',
    zone: 'Grands-Ponts',
    lat: 5.3256,
    lon: -4.3768,
    quartiers: ['Centre-Ville', 'Kpass', 'Wrod', 'Zone Residentielle'],
  ),
  CivCommune(
    name: 'Assinie-Mafia',
    zone: 'Sud-Comoe',
    lat: 5.1404,
    lon: -3.2879,
    quartiers: ['Assinie France', 'Assinie Mafia', 'PK 12', 'PK 18'],
  ),
  CivCommune(
    name: 'Bonoua',
    zone: 'Sud-Comoe',
    lat: 5.2725,
    lon: -3.5963,
    quartiers: ['Bonoua Centre', 'Brimbo', 'Yaou'],
  ),
  CivCommune(
    name: 'Jacqueville',
    zone: 'Grands-Ponts',
    lat: 5.2052,
    lon: -4.4149,
    quartiers: ['Ahua', 'Centre-Ville', 'Sassako'],
  ),
  CivCommune(
    name: 'Bouake',
    zone: 'Interieur',
    lat: 7.6939,
    lon: -5.0303,
    quartiers: ['Air France', 'Ahougnansou', 'Commerce', 'Dar Es Salam', 'Koko', 'N\'Gattakro', 'Nimbo'],
  ),
  CivCommune(
    name: 'Yamoussoukro',
    zone: 'Interieur',
    lat: 6.8276,
    lon: -5.2893,
    quartiers: ['220 Logements', 'Habitat', 'Millionnaire', 'Morofe', 'N\'Zuessi', 'Quartier Residentiel'],
  ),
  CivCommune(
    name: 'San-Pedro',
    zone: 'Interieur',
    lat: 4.7485,
    lon: -6.6363,
    quartiers: ['Bardot', 'Cite', 'Lac', 'Nitoro', 'Seweke', 'Zone Industrielle'],
  ),
  CivCommune(
    name: 'Korhogo',
    zone: 'Interieur',
    lat: 9.4580,
    lon: -5.6296,
    quartiers: ['Commerce', 'Koko', 'Petit Paris', 'Residentiel', 'Soba'],
  ),
  CivCommune(
    name: 'Daloa',
    zone: 'Interieur',
    lat: 6.8774,
    lon: -6.4502,
    quartiers: ['Abattoir', 'Commerce', 'Huberson', 'Kennedy', 'Lobia', 'Tazibouo'],
  ),
  CivCommune(
    name: 'Man',
    zone: 'Interieur',
    lat: 7.4125,
    lon: -7.5538,
    quartiers: ['Commerce', 'Grand Gbapleu', 'Libreville', 'Residentiel'],
  ),
  CivCommune(
    name: 'Gagnoa',
    zone: 'Interieur',
    lat: 6.1319,
    lon: -5.9506,
    quartiers: ['Babre', 'Commerce', 'Dioulabougou', 'Soleil'],
  ),
  CivCommune(
    name: 'Abengourou',
    zone: 'Interieur',
    lat: 6.7297,
    lon: -3.4964,
    quartiers: ['Cafetou', 'Commerce', 'Hbk', 'Indenie'],
  ),
  CivCommune(
    name: 'Agboville',
    zone: 'Interieur',
    lat: 5.9280,
    lon: -4.2132,
    quartiers: ['Chateau', 'Commerce', 'Obodjikro', 'Residentiel'],
  ),
  CivCommune(
    name: 'Divo',
    zone: 'Interieur',
    lat: 5.8374,
    lon: -5.3572,
    quartiers: ['Bada', 'Commerce', 'Konankro', 'Residentiel'],
  ),
  CivCommune(
    name: 'Soubre',
    zone: 'Interieur',
    lat: 5.7856,
    lon: -6.6083,
    quartiers: ['Campement', 'Commerce', 'Dabouyo', 'Residentiel'],
  ),
  CivCommune(
    name: 'Bondoukou',
    zone: 'Interieur',
    lat: 8.0402,
    lon: -2.8000,
    quartiers: ['Commerce', 'Lycee', 'Zanzan'],
  ),
  CivCommune(
    name: 'Adzope',
    zone: 'Interieur',
    lat: 6.1069,
    lon: -3.8619,
    quartiers: ['Ancien Marche', 'Centre-Ville', 'Tp'],
  ),
  CivCommune(
    name: 'Odienne',
    zone: 'Interieur',
    lat: 9.5051,
    lon: -7.5643,
    quartiers: ['Bromakote', 'Commerce', 'Habitat'],
  ),
];

/// Retrouve une commune par correspondance souple (insensible aux accents/casse).
CivCommune? findCivCommune(String? raw) {
  final q = _normCiv(raw ?? '');
  if (q.isEmpty) return null;
  for (final c in kCivCommunes) {
    if (_normCiv(c.name) == q) return c;
  }
  for (final c in kCivCommunes) {
    final cn = _normCiv(c.name);
    if (q.startsWith(cn) || q.contains(cn)) return c;
  }
  return null;
}

/// Decompose une chaine "Cocody · Riviera 3" ou "Cocody, Riviera 3" ou "Cocody".
({String commune, String quartier}) parseCivLocation(String? raw) {
  final clean = (raw ?? '').trim();
  if (clean.isEmpty) return (commune: '', quartier: '');
  final sep = clean.contains('·')
      ? '·'
      : (clean.contains(',') ? ',' : (clean.contains(' - ') ? ' - ' : ''));
  if (sep.isNotEmpty) {
    final parts = clean.split(sep).map((e) => e.trim()).where((e) => e.isNotEmpty).toList();
    if (parts.length >= 2) {
      final found = findCivCommune(parts.first);
      return (commune: found?.name ?? parts.first, quartier: parts.sublist(1).join(', '));
    }
  }
  final found = findCivCommune(clean);
  if (found != null) {
    final rest = clean
        .replaceFirst(RegExp(RegExp.escape(found.name), caseSensitive: false), '')
        .replaceAll(RegExp(r'^[\s·,\-]+'), '')
        .trim();
    return (commune: found.name, quartier: rest);
  }
  return (commune: clean, quartier: '');
}

String formatCivLocation(String commune, String quartier) {
  final c = commune.trim();
  final q = quartier.trim();
  if (c.isEmpty) return q;
  if (q.isEmpty) return c;
  return '$c · $q';
}

String _normCiv(String s) {
  return s
      .toLowerCase()
      .replaceAll(RegExp(r'[àâä]'), 'a')
      .replaceAll(RegExp(r'[éèêë]'), 'e')
      .replaceAll(RegExp(r'[îï]'), 'i')
      .replaceAll(RegExp(r'[ôö]'), 'o')
      .replaceAll(RegExp(r'[ùûü]'), 'u')
      .replaceAll('ç', 'c')
      .replaceAll(RegExp(r'[^a-z0-9]+'), ' ')
      .trim();
}
