import 'dart:async';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../../babifix_design_system.dart';
import '../../services/babifix_api.dart' show MediaApi;
import '../../services/lot2b_pro_api.dart';
import '../../shared/widgets/babifix_snackbar.dart';

/// Bouton discret d'urgence securite : maintien 3 secondes requis pour eviter tout faux declenchement.
class ProSosPanicHoldButton extends StatefulWidget {
  const ProSosPanicHoldButton({
    super.key,
    required this.reservationReference,
    this.onTriggered,
  });

  final String reservationReference;
  final VoidCallback? onTriggered;

  @override
  State<ProSosPanicHoldButton> createState() => _ProSosPanicHoldButtonState();
}

class _ProSosPanicHoldButtonState extends State<ProSosPanicHoldButton> {
  Timer? _holdTimer;
  double _progress = 0.0;
  bool _sending = false;
  bool _sent = false;

  @override
  void dispose() {
    _holdTimer?.cancel();
    super.dispose();
  }

  void _startHold() {
    if (_sending || _sent) return;
    _holdTimer?.cancel();
    const tickMs = 50;
    const totalMs = 3000;
    var elapsed = 0;
    setState(() => _progress = 0.02);
    _holdTimer = Timer.periodic(const Duration(milliseconds: tickMs), (t) {
      elapsed += tickMs;
      final p = (elapsed / totalMs).clamp(0.0, 1.0);
      if (!mounted) {
        t.cancel();
        return;
      }
      setState(() => _progress = p);
      if (elapsed >= totalMs) {
        t.cancel();
        _fireSos();
      }
    });
  }

  void _cancelHold() {
    if (_progress >= 1.0 || _sending) return;
    _holdTimer?.cancel();
    if (mounted && _progress > 0) {
      setState(() => _progress = 0.0);
    }
  }

  Future<void> _fireSos() async {
    setState(() => _sending = true);
    try {
      await Lot2bProApi.triggerSosPanic(widget.reservationReference);
      if (!mounted) return;
      setState(() {
        _sending = false;
        _sent = true;
        _progress = 1.0;
      });
      showBabifixToast(
        context,
        type: BabifixToastType.error,
        title: 'Alerte SOS envoyee',
        message: 'Centre Ops alerte et SMS d\'urgence transmis.',
      );
      widget.onTriggered?.call();
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _sending = false;
        _progress = 0.0;
      });
      showBabifixToast(context, type: BabifixToastType.error, message: '$e');
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final bg = _sent
        ? (isLight ? const Color(0xFFFEE2E2) : const Color(0xFF450A0A))
        : (isLight ? const Color(0xFFFFF1F2) : const Color(0xFF2D0A10));
    final border = isLight ? const Color(0xFFFCA5A5) : const Color(0xFF991B1B);
    final fg = isLight ? const Color(0xFF991B1B) : const Color(0xFFFCA5A5);

    return GestureDetector(
      onLongPressStart: (_) => _startHold(),
      onLongPressEnd: (_) => _cancelHold(),
      onTapDown: (_) => _startHold(),
      onTapUp: (_) => _cancelHold(),
      onTapCancel: _cancelHold,
      child: Container(
        width: double.infinity,
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: border),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(Icons.emergency_share_rounded, color: fg, size: 18),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    _sent
                        ? 'Alerte SOS active : equipe Ops notifiee'
                        : 'Urgence securite SOS (maintenir 3s)',
                    style: TextStyle(
                      fontSize: 12.5,
                      fontWeight: FontWeight.w800,
                      color: fg,
                    ),
                  ),
                ),
              ],
            ),
            if (_progress > 0 && !_sent) ...[
              const SizedBox(height: 6),
              LinearProgressIndicator(
                value: _progress,
                minHeight: 4,
                backgroundColor: border.withValues(alpha: 0.3),
                valueColor: AlwaysStoppedAnimation<Color>(fg),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

/// Panneau d'actions terrain Lot 2B : PIN Tiers, Photo Avant, Suivi GPS En Route & Cles Diaspora.
class ProLot2bMissionPanel extends StatefulWidget {
  const ProLot2bMissionPanel({
    super.key,
    required this.reservationReference,
    required this.statut,
    this.isRemoteOwner = false,
    this.onUpdated,
  });

  final String reservationReference;
  final String statut;
  final bool isRemoteOwner;
  final VoidCallback? onUpdated;

  @override
  State<ProLot2bMissionPanel> createState() => _ProLot2bMissionPanelState();
}

class _ProLot2bMissionPanelState extends State<ProLot2bMissionPanel> {
  bool _busy = false;
  String? _shareToken;
  String? _beforePhotoUrl;

  Future<void> _openPinSheet() async {
    final pinCtrl = TextEditingController();
    String selfieUrl = '';
    bool uploading = false;
    bool sending = false;

    final ok = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) => Padding(
          padding: EdgeInsets.only(
            left: 16,
            right: 16,
            top: 16,
            bottom: MediaQuery.of(ctx).viewInsets.bottom + 18,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(
                'Accueil Tiers sur place (PIN 4 chiffres)',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 6),
              Text(
                widget.isRemoteOwner
                    ? 'Mode Diaspora actif : saisissez le PIN fourni par le gardien/parent et joignez votre selfie devant la porte.'
                    : 'Saisissez le code PIN a 4 chiffres recu par le tiers qui vous accueille.',
                style: const TextStyle(fontSize: 12.5, color: Color(0xFF475569)),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: pinCtrl,
                keyboardType: TextInputType.number,
                maxLength: 4,
                decoration: const InputDecoration(
                  labelText: 'Code PIN (4 chiffres)',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              const SizedBox(height: 8),
              OutlinedButton.icon(
                onPressed: uploading
                    ? null
                    : () async {
                        final picker = ImagePicker();
                        final x = await picker.pickImage(source: ImageSource.camera, imageQuality: 80);
                        if (x == null) return;
                        setModalState(() => uploading = true);
                        try {
                          final url = await MediaApi.uploadFile(x.path);
                          setModalState(() => selfieUrl = url);
                        } catch (e) {
                          if (ctx.mounted) showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                        } finally {
                          setModalState(() => uploading = false);
                        }
                      },
                icon: Icon(selfieUrl.isNotEmpty ? Icons.check_circle : Icons.face_retouching_natural, size: 18),
                label: Text(
                  uploading
                      ? 'Envoi selfie...'
                      : selfieUrl.isNotEmpty
                          ? 'Selfie arrivee pret'
                          : 'Prendre selfie devant l\'entree',
                ),
              ),
              const SizedBox(height: 12),
              FilledButton(
                style: FilledButton.styleFrom(backgroundColor: BabifixDesign.navy),
                onPressed: sending
                    ? null
                    : () async {
                        if (pinCtrl.text.trim().length != 4) {
                          showBabifixToast(ctx, type: BabifixToastType.error, message: 'Entrez 4 chiffres.');
                          return;
                        }
                        setModalState(() => sending = true);
                        try {
                          await Lot2bProApi.verifyOnsitePin(
                            widget.reservationReference,
                            pinCode: pinCtrl.text.trim(),
                            selfieUrl: selfieUrl,
                          );
                          if (ctx.mounted) Navigator.pop(ctx, true);
                        } catch (e) {
                          if (ctx.mounted) showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                        } finally {
                          setModalState(() => sending = false);
                        }
                      },
                child: const Text('Valider entree chantier'),
              ),
            ],
          ),
        ),
      ),
    );
    pinCtrl.dispose();
    if (ok == true && mounted) {
      showBabifixToast(context, type: BabifixToastType.success, message: 'Arrivee certifiee par code PIN.');
      widget.onUpdated?.call();
    }
  }

  Future<void> _captureBeforePhoto() async {
    setState(() => _busy = true);
    try {
      final picker = ImagePicker();
      final x = await picker.pickImage(source: ImageSource.camera, imageQuality: 85);
      if (x == null) return;
      final url = await MediaApi.uploadFile(x.path);
      await Lot2bProApi.submitBeforePhoto(widget.reservationReference, beforePhotoUrl: url);
      if (!mounted) return;
      setState(() => _beforePhotoUrl = url);
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Photo Etat des lieux Avant enregistree.',
      );
      widget.onUpdated?.call();
    } catch (e) {
      if (mounted) showBabifixToast(context, type: BabifixToastType.error, message: '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _startTracking() async {
    setState(() => _busy = true);
    try {
      final res = await Lot2bProApi.startLiveTracking(widget.reservationReference);
      if (!mounted) return;
      setState(() => _shareToken = (res['public_share_token'] ?? '').toString());
      showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Suivi GPS temps reel active jusqu\'au scan QR d\'arrivee.',
      );
    } catch (e) {
      if (mounted) showBabifixToast(context, type: BabifixToastType.error, message: '$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _openDiasporaKeySheet() async {
    String eventType = 'handover';
    String photoUrl = '';
    final sigCtrl = TextEditingController(text: 'GARDIEN_VALIDATION');
    bool otpOk = false;
    bool uploading = false;
    bool sending = false;

    final ok = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) => Padding(
          padding: EdgeInsets.only(
            left: 16,
            right: 16,
            top: 16,
            bottom: MediaQuery.of(ctx).viewInsets.bottom + 18,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(
                'Decharge numerique cles (Maison vide)',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                children: [
                  ChoiceChip(
                    label: const Text('Remise des cles'),
                    selected: eventType == 'handover',
                    onSelected: (_) => setModalState(() => eventType = 'handover'),
                  ),
                  ChoiceChip(
                    label: const Text('Restitution fin chantier'),
                    selected: eventType == 'return',
                    onSelected: (_) => setModalState(() => eventType = 'return'),
                  ),
                ],
              ),
              const SizedBox(height: 8),
              CheckboxListTile(
                contentPadding: EdgeInsets.zero,
                dense: true,
                value: otpOk,
                onChanged: (v) => setModalState(() => otpOk = v == true),
                title: const Text('Consentement OTP du proprietaire verifie', style: TextStyle(fontSize: 12.5)),
              ),
              OutlinedButton.icon(
                onPressed: uploading
                    ? null
                    : () async {
                        final picker = ImagePicker();
                        final x = await picker.pickImage(source: ImageSource.camera, imageQuality: 85);
                        if (x == null) return;
                        setModalState(() => uploading = true);
                        try {
                          final url = await MediaApi.uploadFile(x.path);
                          setModalState(() => photoUrl = url);
                        } catch (e) {
                          if (ctx.mounted) showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                        } finally {
                          setModalState(() => uploading = false);
                        }
                      },
                icon: Icon(photoUrl.isNotEmpty ? Icons.check_circle : Icons.key_rounded, size: 18),
                label: Text(uploading ? 'Envoi photo...' : photoUrl.isNotEmpty ? 'Photo cles prete' : 'Photo des cles (obligatoire)'),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: sigCtrl,
                decoration: const InputDecoration(
                  labelText: 'Nom / Visa du gardien ou tiers',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              const SizedBox(height: 12),
              FilledButton(
                style: FilledButton.styleFrom(backgroundColor: BabifixDesign.navy),
                onPressed: (sending || photoUrl.isEmpty)
                    ? null
                    : () async {
                        setModalState(() => sending = true);
                        try {
                          await Lot2bProApi.recordDiasporaKeyEvent(
                            widget.reservationReference,
                            eventType: eventType,
                            photoUrl: photoUrl,
                            signatureB64: sigCtrl.text.trim(),
                            ownerOtpVerified: otpOk,
                          );
                          if (ctx.mounted) Navigator.pop(ctx, true);
                        } catch (e) {
                          if (ctx.mounted) showBabifixToast(ctx, type: BabifixToastType.error, message: '$e');
                        } finally {
                          setModalState(() => sending = false);
                        }
                      },
                child: const Text('Horodater la decharge'),
              ),
            ],
          ),
        ),
      ),
    );
    sigCtrl.dispose();
    if (ok == true && mounted) {
      showBabifixToast(context, type: BabifixToastType.success, message: 'Decharge cles horodatee.');
      widget.onUpdated?.call();
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final cardBg = isLight ? const Color(0xFFF8FAFC) : BabifixDesign.navySurface;
    final border = isLight ? const Color(0xFFE2E8F0) : BabifixDesign.borderDark;

    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: cardBg,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              OutlinedButton.icon(
                onPressed: _busy ? null : _openPinSheet,
                icon: const Icon(Icons.pin_outlined, size: 17),
                label: const Text('Code PIN Tiers'),
              ),
              OutlinedButton.icon(
                onPressed: _busy ? null : _captureBeforePhoto,
                icon: Icon(
                  _beforePhotoUrl != null ? Icons.verified_rounded : Icons.add_a_photo_outlined,
                  size: 17,
                ),
                label: Text(_beforePhotoUrl != null ? 'Photo Avant OK' : 'Photo Avant'),
              ),
              OutlinedButton.icon(
                onPressed: _busy ? null : _startTracking,
                icon: const Icon(Icons.my_location_rounded, size: 17),
                label: Text(_shareToken != null && _shareToken!.isNotEmpty ? 'GPS Live actif' : 'GPS Live En Route'),
              ),
              if (widget.isRemoteOwner)
                OutlinedButton.icon(
                  onPressed: _busy ? null : _openDiasporaKeySheet,
                  icon: const Icon(Icons.vpn_key_outlined, size: 17),
                  label: const Text('Cles Diaspora'),
                ),
            ],
          ),
          const SizedBox(height: 10),
          ProSosPanicHoldButton(reservationReference: widget.reservationReference),
        ],
      ),
    );
  }
}
