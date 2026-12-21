import 'dart:async';
import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../../services/babifix_api.dart';

/// File d'attente hors-ligne pour les preuves critiques de mission :
/// 1) QR d'arrivee client (anti-apprenti),
/// 2) Video de cloture 10s + duree enregistree localement,
/// 3) Double confirmation especes exactes (hors-ligne avec empreinte SHA-256).
///
/// Stockee dans SharedPreferences pour survivre aux coupures reseau / redemarrages
/// et synchronisee des le retour de la connectivite vers `/offline-sync/`.
class OfflineMissionQueue with WidgetsBindingObserver {
  OfflineMissionQueue._();
  static final OfflineMissionQueue instance = OfflineMissionQueue._();

  static const _kQueueKey = 'pro_babifix_offline_mission_queue_v1';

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

  Future<List<Map<String, dynamic>>> _loadQueue() async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString(_kQueueKey);
    if (raw == null || raw.isEmpty) return [];
    try {
      final list = jsonDecode(raw);
      if (list is List) {
        return list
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
    final items = await _loadQueue();
    pendingCount.value = items.length;
  }

  Future<int> countForReference(String reference) async {
    final items = await _loadQueue();
    return items.where((e) => e['reference'] == reference).length;
  }

  String _computeSeal(String reference, String kind, String val, String isoTs) {
    final raw = '$reference|$kind|$val|$isoTs';
    return sha256.convert(utf8.encode(raw)).toString().substring(0, 16);
  }

  Future<void> enqueueArrivalQr({
    required String reference,
    required String qrCode,
    DateTime? recordedAt,
  }) async {
    final items = await _loadQueue();
    items.removeWhere(
      (e) => e['reference'] == reference && e['type'] == 'arrival_qr',
    );
    final ts = (recordedAt ?? DateTime.now()).toUtc().toIso8601String();
    items.add({
      'id': '${reference}_arr_${DateTime.now().millisecondsSinceEpoch}',
      'reference': reference,
      'type': 'arrival_qr',
      'arrival_qr_code': qrCode,
      'arrival_recorded_at': ts,
      'checksum': _computeSeal(reference, 'arrival_qr', qrCode, ts),
    });
    await _saveQueue(items);
  }

  Future<void> enqueueClosingVideo({
    required String reference,
    required String videoPath,
    required int dureeSec,
    String videoUrlIfUploaded = '',
    DateTime? recordedAt,
  }) async {
    final items = await _loadQueue();
    items.removeWhere(
      (e) => e['reference'] == reference && e['type'] == 'closing_video',
    );
    final ts = (recordedAt ?? DateTime.now()).toUtc().toIso8601String();
    items.add({
      'id': '${reference}_vid_${DateTime.now().millisecondsSinceEpoch}',
      'reference': reference,
      'type': 'closing_video',
      'video_path': videoPath,
      'video_url': videoUrlIfUploaded,
      'duree_sec': dureeSec,
      'closing_recorded_at': ts,
      'checksum': _computeSeal(reference, 'closing_video', '$dureeSec:$videoPath', ts),
    });
    await _saveQueue(items);
  }

  Future<void> enqueueCashConfirm({
    required String reference,
    required int amountFcfa,
    DateTime? recordedAt,
  }) async {
    final items = await _loadQueue();
    items.removeWhere(
      (e) => e['reference'] == reference && e['type'] == 'cash_confirm',
    );
    final ts = (recordedAt ?? DateTime.now()).toUtc().toIso8601String();
    items.add({
      'id': '${reference}_cash_${DateTime.now().millisecondsSinceEpoch}',
      'reference': reference,
      'type': 'cash_confirm',
      'cash_confirm_amount_fcfa': amountFcfa,
      'cash_confirm_recorded_at': ts,
      'checksum': _computeSeal(reference, 'cash_confirm', '$amountFcfa', ts),
    });
    await _saveQueue(items);
  }

  /// Synchronise toutes les preuves en attente. Retourne le nombre d'elements envoyes.
  Future<int> syncAll() async {
    if (_syncing) return 0;
    _syncing = true;
    int synced = 0;
    try {
      final items = await _loadQueue();
      if (items.isEmpty) return 0;

      final remaining = <Map<String, dynamic>>[];
      for (final item in items) {
        final ok = await _trySyncItem(item);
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

  Future<bool> _trySyncItem(Map<String, dynamic> item) async {
    final ref = (item['reference'] ?? '').toString().trim();
    if (ref.isEmpty) return true; // entree invalide -> nettoyer
    final kind = (item['type'] ?? '').toString();
    try {
      if (kind == 'arrival_qr') {
        final code = (item['arrival_qr_code'] ?? '').toString().trim();
        if (code.isEmpty) return true;
        final res = await ReservationApi.offlineSync(
          ref,
          arrivalQrCode: code,
          arrivalRecordedAt: item['arrival_recorded_at']?.toString(),
        );
        return res['ok'] == true;
      }

      if (kind == 'closing_video') {
        var videoUrl = (item['video_url'] ?? '').toString().trim();
        final path = (item['video_path'] ?? '').toString().trim();
        final duree = (item['duree_sec'] as num?)?.toInt() ?? 10;

        if (videoUrl.isEmpty && path.isNotEmpty) {
          final fileUrl = await MediaApi.uploadFile(path);
          if (fileUrl.isEmpty) return false;
          videoUrl = fileUrl;
        }

        if (videoUrl.isEmpty) return false;
        final res = await ReservationApi.offlineSync(
          ref,
          closingVideoUrl: videoUrl,
          dureeSec: duree,
          closingRecordedAt: item['closing_recorded_at']?.toString(),
        );
        return res['ok'] == true;
      }

      if (kind == 'cash_confirm') {
        final amount = (item['cash_confirm_amount_fcfa'] as num?)?.toInt() ?? 0;
        if (amount <= 0) return true;
        final res = await ReservationApi.offlineSync(
          ref,
          cashConfirmAmountFcfa: amount,
          cashConfirmRecordedAt: item['cash_confirm_recorded_at']?.toString(),
        );
        return res['ok'] == true;
      }
      return true;
    } catch (_) {
      return false;
    }
  }
}
