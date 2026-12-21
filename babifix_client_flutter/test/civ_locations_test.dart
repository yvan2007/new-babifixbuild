import 'package:flutter_test/flutter_test.dart';
import 'package:babifix_client_flutter/shared/data/civ_locations.dart';

void main() {
  test('parseCivLocation decoupe commune et quartier proprement', () {
    final p1 = parseCivLocation('Cocody · Angre 7e/8e/9e Tranche');
    expect(p1.commune, 'Cocody');
    expect(p1.quartier, 'Angre 7e/8e/9e Tranche');

    final p2 = parseCivLocation('Marcory, Bietry');
    expect(p2.commune, 'Marcory');
    expect(p2.quartier, 'Bietry');
  });

  test('formatCivLocation et findCivCommune sont coherents', () {
    expect(formatCivLocation('Grand-Bassam', 'Quartier France'), 'Grand-Bassam · Quartier France');
    expect(formatCivLocation('Plateau', ''), 'Plateau');
    expect(findCivCommune('abobo')?.zone, 'Abidjan');
  });
}
