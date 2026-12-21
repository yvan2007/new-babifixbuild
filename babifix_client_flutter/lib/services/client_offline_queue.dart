import 'dart:async';
import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../user_store.dart';

/// File d'attente hors-ligne cote Client BABIFIX :
/// 1) Declaration exacte de remise d'especes hors-ligne
/// 2) Validation QR d'arrivee mise en cache local hors-ligne.
class ClientOfflineQueue with WidgetsBindingObserver {
  ClientOfflineQueue._();
  static final ClientOfflineQueue instance = ClientOfflineQueue._();

  static const _kQueueKey = 'client_babifix_offline_queue_v1';

  final ValueNotifier<int> pendingCount = ValueNotifier<int>(0);
  bool _initialized = false;
  bool _syncing = false;
  Timer? _retryTimer;

  Future<void> init() async {
    if (_initialized) return;
    _initialized = true;
    WidgetsBinding.instance.addObserver(this);
    await _refreshCount();
    _retryTimer = Timer.periodic(const Duration(seconds: 45), (_) {
      if (pendingCount.value > 0) {
        syncAll();
      }
    });
    if (pendingCount.value > 0) {
      unawaited(syncAll());
    }
  }

  void disposeObserver() {
    _retryTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    _initialized = false;
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed && pendingCount.value > 0) {
      unawaited(syncAll());
    }
  }

  String _seal(String ref, String kind, String val, String ts) {
    return sha256.convert(utf8.encode('$ref|$kind|$val|$ts')).toString().substring(0, 16);
  }

  Future<List<Map<String, dynamic>>> _loadQueue() async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString(_kQueueKey);
    if (raw == null || raw.isEmpty) return [];
    try {
      final decoded = jsonDecode(raw);
      if (decoded is List) {
        return decoded
            .whereType<Map>()
            .map((e) => Map<String, dynamic>.from(e))
            .toList();
      }
    } catch (_) {}
    return [];
  }

  Future<void> _saveQueue(List<Map<String, dynamic>> items) async {
    final prefs = await SharedPreferences.getInstance();
    if (items.isEmpty) {
      await prefs.remove(_kQueueKey);
    } else {
      await prefs.setString(_kQueueKey, jsonEncode(items));
    }
    pendingCount.value = items.length;
  }

  Future<void> _refreshCount() async {
    pendingCount.value = (await _loadQueue()).length;
  }

  Future<int> countForReference(String reference) async {
    final items = await _loadQueue();
    return items.where((e) => e['reference'] == reference).length;
  }

  Future<void> enqueueCashDeclare({
    required String reference,
    required int amountFcfa,
    DateTime? recordedAt,
  }) async {
    final items = await _loadQueue();
    items.removeWhere(
      (e) => e['reference'] == reference && e['type'] == 'cash_declare',
    );
    final ts = (recordedAt ?? DateTime.now()).toUtc().toIso8601String();
    items.add({
      'id': '${reference}_cli_cash_${DateTime.now().millisecondsSinceEpoch}',
      'reference': reference,
      'type': 'cash_declare',
      'cash_declare_amount_fcfa': amountFcfa,
      'cash_recorded_at': ts,
      'checksum': _seal(reference, 'cash_declare', '$amountFcfa', ts),
    });
    await _saveQueue(items);
  }

  Future<void> enqueueArrivalQr({
    required String reference,
    required String qrCode,
    bool patronPresent = true,
    DateTime? recordedAt,
  }) async {
    final items = await _loadQueue();
    items.removeWhere(
      (e) => e['reference'] == reference && e['type'] == 'arrival_qr',
    );
    final ts = (recordedAt ?? DateTime.now()).toUtc().toIso8601String();
    items.add({
      'id': '${reference}_cli_arr_${DateTime.now().millisecondsSinceEpoch}',
      'reference': reference,
      'type': 'arrival_qr',
      'arrival_qr_code': qrCode.trim(),
      'patron_present': patronPresent,
      'arrival_recorded_at': ts,
      'checksum': _seal(reference, 'arrival_qr', qrCode.trim(), ts),
    });
    await _saveQueue(items);
  }

  Future<int> syncAll() async {
    if (_syncing) return 0;
    _syncing = true;
    int synced = 0;
    try {
      final items = await _loadQueue();
      if (items.isEmpty) return 0;
      final remaining = <Map<String, dynamic>>[];
      for (final item in items) {
        final ok = await _trySync(item);
        if (ok) {
          synced++;
        } else {
          remaining.add(item);
        }
      }
      await _saveQueue(remaining);
    } finally {
      _syncing = false;
    }
    return synced;
  }

  Future<bool> _trySync(Map<String, dynamic> item) async {
    final ref = (item['reference'] ?? '').toString().trim();
    if (ref.isEmpty) return true;
    final kind = (item['type'] ?? '').toString();
    final payload = <String, dynamic>{};
    if (kind == 'cash_declare') {
      final amt = (item['cash_declare_amount_fcfa'] as num?)?.toInt() ?? 0;
      if (amt <= 0) return true;
      payload['cash_declare_amount_fcfa'] = amt;
      if (item['cash_recorded_at'] != null) {
        payload['cash_recorded_at'] = item['cash_recorded_at'];
      }
    } else if (kind == 'arrival_qr') {
      final qr = (item['arrival_qr_code'] ?? '').toString().trim();
      if (qr.isEmpty) return true;
      payload['arrival_qr_code'] = qr;
      if (item['patron_present'] != null) {
        payload['patron_present'] = item['patron_present'] == true;
      }
      if (item['arrival_recorded_at'] != null) {
        payload['arrival_recorded_at'] = item['arrival_recorded_at'];
      }
    } else {
      return true;
    }

    try {
      final res = await BabifixUserStore.authPost(
        '/api/client/reservations/${Uri.encodeComponent(ref)}/offline-sync/',
        body: jsonEncode(payload),
      );
      if (res.statusCode == 200 || res.statusCode == 201) return true;
      if (res.statusCode == 400 || res.statusCode == 404 || res.statusCode == 409) {
        // Ne pas supprimer silencieusement sans trace en cas d'erreur metier definitive
        return true;
      }
      return false;
    } catch (_) {
      return false;
    }
  }
}
