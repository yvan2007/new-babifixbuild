/// Francs CFA (XOF) : affichage uniforme « 22 400 FCFA » (espaces fines insecables).

String _spacedThousands(int n) {
  final s = n.abs().toString();
  final buf = StringBuffer();
  if (n < 0) buf.write('-');
  for (var i = 0; i < s.length; i++) {
    if (i > 0 && (s.length - i) % 3 == 0) {
      buf.write('\u202f');
    }
    buf.write(s[i]);
  }
  return buf.toString();
}

String formatFcfa(num? value) {
  if (value == null) return 'N/A';
  return '${_spacedThousands(value.round())} FCFA';
}

/// Formate un montant fourni sous forme de chaine (ex. « 12500.0 »).
/// Renvoie la chaine d'origine si elle n'est pas un nombre ou vaut 0.
String formatFcfaFromString(String raw) {
  final cleaned = raw.trim().replaceAll(RegExp(r'[\s\u00A0\u202F]+'), '');
  final n = double.tryParse(cleaned.replaceAll(',', '.'));
  if (n == null || n == 0) return raw;
  return formatFcfa(n.round());
}

/// Formate n'importe quelle valeur numerique ou chaine (y compris 0 -> « 0 FCFA »).
String formatFcfaAlways(dynamic raw, {bool signed = false}) {
  num? parsed;
  if (raw is num) {
    parsed = raw;
  } else if (raw != null) {
    final cleaned = raw
        .toString()
        .replaceAll(RegExp(r'fcfa|f\s*cfa|cfa', caseSensitive: false), '')
        .replaceAll(RegExp(r'[\s\u00A0\u202F]+'), '')
        .replaceAll(',', '.')
        .trim();
    parsed = double.tryParse(cleaned);
  }
  final v = (parsed ?? 0).round();
  final prefix = signed && v > 0 ? '+' : '';
  return '$prefix${_spacedThousands(v)} FCFA';
}
