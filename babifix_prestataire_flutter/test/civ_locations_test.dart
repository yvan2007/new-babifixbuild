import 'package:flutter_test/flutter_test.dart';
import 'package:babifix_prestataire_flutter/shared/data/civ_locations.dart';

void main() {
  test('parseCivLocation decoupe commune et quartier proprement', () {
    final p1 = parseCivLocation('Cocody · Riviera 3');
    expect(p1.commune, 'Cocody');
    expect(p1.quartier, 'Riviera 3');

    final p2 = parseCivLocation('Grand-Bassam, Moossou');
    expect(p2.commune, 'Grand-Bassam');
    expect(p2.quartier, 'Moossou');

    final p3 = parseCivLocation('Bouake');
    expect(p3.commune, 'Bouake');
    expect(p3.quartier, '');
  });

  test('kCivCommunes contient Abidjan, Grand-Bassam et villes interieures', () {
    final names = kCivCommunes.map((c) => c.name).toSet();
    expect(names.contains('Cocody'), isTrue);
    expect(names.contains('Anyama'), isTrue);
    expect(names.contains('Grand-Bassam'), isTrue);
    expect(names.contains('Yamoussoukro'), isTrue);
    expect(names.contains('San-Pedro'), isTrue);
    expect(findCivCommune('cocody')?.quartiers, contains('Riviera Palmeraie'));
  });
}
