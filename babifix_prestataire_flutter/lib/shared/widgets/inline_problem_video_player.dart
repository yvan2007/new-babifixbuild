import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:video_player/video_player.dart';

import '../../babifix_design_system.dart';
import 'babifix_ring_loader.dart';

/// Lecteur video integre dans l'application pour lire directement la video
/// filmee par le client sans quitter l'ecran ni ouvrir un navigateur externe.
class InlineProblemVideoPlayer extends StatefulWidget {
  const InlineProblemVideoPlayer({
    super.key,
    required this.url,
    this.title = 'Vidéo du problème',
  });

  final String url;
  final String title;

  @override
  State<InlineProblemVideoPlayer> createState() =>
      _InlineProblemVideoPlayerState();
}

class _InlineProblemVideoPlayerState extends State<InlineProblemVideoPlayer> {
  VideoPlayerController? _controller;
  bool _loading = true;
  bool _hasError = false;
  bool _muted = false;

  @override
  void initState() {
    super.initState();
    _initController();
  }

  @override
  void didUpdateWidget(covariant InlineProblemVideoPlayer oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.url != widget.url) {
      _disposeController();
      _initController();
    }
  }

  Future<void> _initController() async {
    final uri = Uri.tryParse(widget.url);
    if (uri == null || widget.url.trim().isEmpty) {
      if (mounted) {
        setState(() {
          _loading = false;
          _hasError = true;
        });
      }
      return;
    }
    setState(() {
      _loading = true;
      _hasError = false;
    });
    final ctrl = VideoPlayerController.networkUrl(uri);
    _controller = ctrl;
    try {
      await ctrl.initialize();
      await ctrl.setLooping(true);
      ctrl.addListener(_onPlayerTick);
      if (!mounted) {
        await ctrl.dispose();
        return;
      }
      setState(() => _loading = false);
    } catch (_) {
      if (mounted) {
        setState(() {
          _loading = false;
          _hasError = true;
        });
      }
    }
  }

  void _onPlayerTick() {
    if (mounted) setState(() {});
  }

  void _disposeController() {
    final ctrl = _controller;
    _controller = null;
    if (ctrl != null) {
      ctrl.removeListener(_onPlayerTick);
      ctrl.dispose();
    }
  }

  @override
  void dispose() {
    _disposeController();
    super.dispose();
  }

  String _fmtDuration(Duration d) {
    final total = d.inSeconds;
    final m = (total ~/ 60).toString().padLeft(2, '0');
    final s = (total % 60).toString().padLeft(2, '0');
    return '$m:$s';
  }

  void _togglePlay() {
    final ctrl = _controller;
    if (ctrl == null || !ctrl.value.isInitialized) return;
    if (ctrl.value.isPlaying) {
      ctrl.pause();
    } else {
      ctrl.play();
    }
  }

  Future<void> _toggleMute() async {
    final ctrl = _controller;
    if (ctrl == null || !ctrl.value.isInitialized) return;
    final next = !_muted;
    await ctrl.setVolume(next ? 0.0 : 1.0);
    if (mounted) setState(() => _muted = next);
  }

  void _openFullscreen() {
    final ctrl = _controller;
    if (ctrl == null || !ctrl.value.isInitialized) return;
    showDialog<void>(
      context: context,
      builder: (dlgCtx) => Dialog(
        backgroundColor: Colors.black,
        insetPadding: const EdgeInsets.all(12),
        child: Stack(
          alignment: Alignment.center,
          children: [
            AspectRatio(
              aspectRatio: ctrl.value.aspectRatio <= 0
                  ? 16 / 9
                  : ctrl.value.aspectRatio.clamp(0.5, 2.2),
              child: GestureDetector(
                onTap: _togglePlay,
                child: VideoPlayer(ctrl),
              ),
            ),
            Positioned(
              top: 8,
              right: 8,
              child: IconButton(
                onPressed: () => Navigator.of(dlgCtx).pop(),
                icon: const Icon(Icons.close_rounded, color: Colors.white),
                style: IconButton.styleFrom(
                  backgroundColor: Colors.black.withValues(alpha: 0.55),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final borderColor = BabifixDesign.borderOf(context);
    final headerBg = BabifixDesign.elevatedSurfaceOf(context);
    final textPrimary = BabifixDesign.textPrimaryOf(context);
    final accent = isLight ? BabifixDesign.cyanDeep : BabifixDesign.cyan;

    if (_hasError) {
      return InkWell(
        onTap: () => launchUrl(
          Uri.parse(widget.url),
          mode: LaunchMode.externalApplication,
        ),
        borderRadius: BorderRadius.circular(12),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
          decoration: BoxDecoration(
            color: headerBg,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: borderColor),
          ),
          child: Row(
            children: [
              Icon(Icons.videocam_rounded, size: 18, color: accent),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '${widget.title} · Ouvrir le lecteur',
                  style: TextStyle(
                    color: textPrimary,
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
              Icon(Icons.open_in_new_rounded, size: 16, color: accent),
            ],
          ),
        ),
      );
    }

    final ctrl = _controller;
    final initialized = ctrl != null && ctrl.value.isInitialized;
    final ratio = initialized && ctrl.value.aspectRatio > 0
        ? ctrl.value.aspectRatio.clamp(0.75, 16 / 9)
        : 16 / 9;

    return Container(
      decoration: BoxDecoration(
        color: headerBg,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: borderColor),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        mainAxisSize: MainAxisSize.min,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 9, 8, 9),
            child: Row(
              children: [
                Icon(Icons.videocam_rounded, size: 17, color: accent),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    widget.title,
                    style: TextStyle(
                      color: textPrimary,
                      fontSize: 13,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
                if (initialized)
                  Text(
                    '${_fmtDuration(ctrl.value.position)} / ${_fmtDuration(ctrl.value.duration)}',
                    style: TextStyle(
                      color: BabifixDesign.textMutedOf(context),
                      fontSize: 11.5,
                      fontWeight: FontWeight.w600,
                      fontFeatures: BabifixDesign.tabularFigures,
                    ),
                  ),
              ],
            ),
          ),
          AspectRatio(
            aspectRatio: ratio,
            child: Container(
              color: const Color(0xFF0B1B34),
              child: _loading || !initialized
                  ? const Center(child: BabifixRingLoader.cyan(size: 32))
                  : Stack(
                      alignment: Alignment.center,
                      children: [
                        GestureDetector(
                          onTap: _togglePlay,
                          child: VideoPlayer(ctrl),
                        ),
                        if (!ctrl.value.isPlaying)
                          Material(
                            color: Colors.black.withValues(alpha: 0.52),
                            shape: const CircleBorder(),
                            child: InkWell(
                              onTap: _togglePlay,
                              customBorder: const CircleBorder(),
                              child: const Padding(
                                padding: EdgeInsets.all(14),
                                child: Icon(
                                  Icons.play_arrow_rounded,
                                  color: Colors.white,
                                  size: 36,
                                ),
                              ),
                            ),
                          ),
                        Positioned(
                          left: 0,
                          right: 0,
                          bottom: 0,
                          child: Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 8,
                              vertical: 4,
                            ),
                            color: Colors.black.withValues(alpha: 0.45),
                            child: Row(
                              children: [
                                IconButton(
                                  visualDensity: VisualDensity.compact,
                                  padding: EdgeInsets.zero,
                                  constraints: const BoxConstraints(
                                    minWidth: 32,
                                    minHeight: 32,
                                  ),
                                  onPressed: _togglePlay,
                                  icon: Icon(
                                    ctrl.value.isPlaying
                                        ? Icons.pause_rounded
                                        : Icons.play_arrow_rounded,
                                    color: Colors.white,
                                    size: 20,
                                  ),
                                ),
                                Expanded(
                                  child: VideoProgressIndicator(
                                    ctrl,
                                    allowScrubbing: true,
                                    padding: const EdgeInsets.symmetric(
                                      horizontal: 6,
                                      vertical: 8,
                                    ),
                                    colors: VideoProgressColors(
                                      playedColor: BabifixDesign.cyan,
                                      bufferedColor:
                                          Colors.white.withValues(alpha: 0.3),
                                      backgroundColor:
                                          Colors.white.withValues(alpha: 0.16),
                                    ),
                                  ),
                                ),
                                IconButton(
                                  visualDensity: VisualDensity.compact,
                                  padding: EdgeInsets.zero,
                                  constraints: const BoxConstraints(
                                    minWidth: 32,
                                    minHeight: 32,
                                  ),
                                  onPressed: _toggleMute,
                                  icon: Icon(
                                    _muted
                                        ? Icons.volume_off_rounded
                                        : Icons.volume_up_rounded,
                                    color: Colors.white,
                                    size: 18,
                                  ),
                                ),
                                IconButton(
                                  visualDensity: VisualDensity.compact,
                                  padding: EdgeInsets.zero,
                                  constraints: const BoxConstraints(
                                    minWidth: 32,
                                    minHeight: 32,
                                  ),
                                  onPressed: _openFullscreen,
                                  icon: const Icon(
                                    Icons.fullscreen_rounded,
                                    color: Colors.white,
                                    size: 20,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ),
            ),
          ),
        ],
      ),
    );
  }
}
