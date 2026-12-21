import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'dart:async';
import 'dart:convert';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';
import 'package:url_launcher/url_launcher.dart';

import 'package:shared_preferences/shared_preferences.dart';
import 'package:geolocator/geolocator.dart';
import 'package:permission_handler/permission_handler.dart';
import 'package:flutter_dotenv/flutter_dotenv.dart';
// import 'package:zego_uikit_prebuilt_call/zego_uikit_prebuilt_call.dart';  // désactivé : voir services/zego_call_service.dart
// import 'package:zego_uikit_signaling_plugin/zego_uikit_signaling_plugin.dart';

import 'babifix_design_system.dart';
import 'babifix_api_config.dart';
import 'babifix_fcm.dart';
import 'babifix_money.dart';
import 'json_utils.dart';
import 'user_store.dart';

import 'models/client_models.dart';
import 'shared/geo_utils.dart';
import 'shared/widgets/babifix_distance_chip.dart';
import 'shared/widgets/babifix_slide_to_confirm.dart';
import 'shared/widgets/babifix_prestation_timer.dart';
import 'shared/in_app_notifications.dart';
import 'shared/offline_cache.dart';
import 'services/notification_overlay.dart';
import 'services/notification_sound_service.dart';
import 'services/zego_call_service.dart';
import 'services/client_offline_queue.dart';
import 'shared/widgets/auth_required_dialog.dart';
import 'shared/widgets/babifix_client_shield_card.dart';
import 'shared/widgets/babifix_provider_cards.dart';
import 'shared/widgets/babifix_ring_loader.dart';
import 'shared/widgets/category_strip.dart';
import 'shared/services/babifix_remote_config.dart';
import 'shared/services/real_time_sync.dart';
import 'features/auth/onboarding_screen.dart';
import 'features/auth/auth_screen.dart';
import 'features/auth/biometric_login_screen.dart';
import 'features/auth/forgot_password_screen.dart';
import 'features/disputes/my_disputes_screen.dart';
import 'features/disputes/dispute_open_screen.dart';
import 'features/profile/edit_profile_screen.dart';
import 'features/profile/my_addresses_screen.dart';
import 'features/map/providers_map_screen.dart';
import 'features/chat/messages_screen.dart';
import 'features/chat/chat_room_screen.dart' hide ClientChatMsg;
import 'features/booking/booking_flow_screen.dart';
import 'features/booking/devis_kanban_screen.dart';
import 'features/booking/escrow_quote_screen.dart';
import 'features/booking/confirm_completion_screen.dart';
import 'features/booking/client_journal_screen.dart';
import 'features/reservations/premium_receipt_screen.dart';
import 'features/call/call_history_screen.dart';
import 'shared/widgets/babifix_osm_map.dart';
import 'shared/widgets/message_with_photos_field.dart';
import 'shared/widgets/payment_method_logo.dart';
import 'package:latlong2/latlong.dart';
import 'features/providers/provider_profile_premium_screen.dart';
import 'features/notifications/notifications_screen.dart';
import 'features/payment/payment_screen.dart';
import 'features/fidelite/fidelite_screen.dart';
import 'package:go_router/go_router.dart';
import 'theme/app_theme.dart';
import 'router/babifix_client_router.dart';
import 'services/fcm_router.dart';
import 'splash_screen.dart';
import 'shared/widgets/babifix_snackbar.dart';
import 'shared/widgets/app_version_gate.dart';
import 'shared/widgets/error_reporter.dart';
import 'shared/services/haptics_service.dart';
import 'shared/widgets/babifix_button.dart';
import 'shared/widgets/babifix_motion.dart';
import 'shared/widgets/babifix_skeleton.dart';
import 'shared/widgets/babifix_page_route.dart';

// Le navigatorKey est partagé entre l'ancien Zego (legacy) et le nouveau
// BabifixFcmRouter qui ouvre IncomingCallScreen sur FCM call.incoming.
final GlobalKey<NavigatorState> zegoNavigatorKey =
    BabifixFcmRouter.navigatorKey;

/// Retourne null si la coordonnée est invalide (null, 0, ou hors CI).
double? _validCoord(double? v) {
  if (v == null || v == 0.0) return null;
  return v;
}

/// Aligne sur [adminpanel.views._normalize_category_key] : espaces → underscores, max 24.
String babifixCategoryFilterKey(String nom) {
  final x = nom.trim().toUpperCase().replaceAll(RegExp(r'\s+'), '_');
  return x.length > 24 ? x.substring(0, 24) : x;
}

/// Date/heure du flux reservation → libelle API (`when_label`).
String reservationWhenLabelFromFlowData(Map<String, dynamic> flowData) {
  final timeStr = '${flowData['time'] ?? ''}'.trim();
  final dateStr = '${flowData['date'] ?? ''}'.trim();
  if (dateStr.isEmpty) return timeStr;
  try {
    final d = DateTime.parse(dateStr).toLocal();
    final dh = '${d.day}/${d.month}/${d.year}';
    if (timeStr.isNotEmpty) return '$dh a $timeStr';
    return dh;
  } catch (_) {
    if (timeStr.isNotEmpty) return '$dateStr $timeStr'.trim();
    return dateStr;
  }
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  // Monitoring : capter les crashs et les remonter au backend (→ Sentry).
  initErrorReporter(app: 'client', version: kAppVersion);

  try {
    await dotenv.load(fileName: ".env");
  } catch (_) {}

  await babifixResolveLocalApiBaseUrl();
  try {
    await BabifixFcm.ensureInitialized();
  } catch (e) {
    debugPrint('BABIFIX FCM init failed: $e');
  }
  
  // Zego SDK temporairement desactive : voir services/zego_call_service.dart
  // if (isZegoConfigured) {
  //   ZegoUIKitPrebuiltCallInvitationService().setNavigatorKey(zegoNavigatorKey);
  // }
  
  runApp(const BabifixClientApp());
}

Future<void> _initLiveKitForClientIfNeeded(String? authToken, BuildContext? context) async {
  debugPrint('[LiveKit Client Init] token=${authToken != null}, alreadyInit=${BabifixLiveKitService.isInitialized}');
  // URL et clés LiveKit ne sont plus dans l'app — récupérées au runtime
  // depuis /api/livekit/token (backend authoritative).

  if (authToken == null || authToken.isEmpty) {
    debugPrint('[LiveKit Client Init] No auth token, skipping');
    return;
  }
  if (BabifixLiveKitService.isInitialized) {
    debugPrint('[LiveKit Client Init] Already initialized');
    return;
  }

  try {
    debugPrint('[LiveKit Client Init] Fetching /api/auth/me...');
    final res = await http.get(
      Uri.parse('${babifixApiBaseUrl()}/api/auth/me'),
      headers: {'Authorization': 'Bearer $authToken'},
    );
    debugPrint('[LiveKit Client Init] /api/auth/me status=${res.statusCode}');

    if (res.statusCode == 200) {
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      final userId = data['id'] as int?;
      final userName = '${data['username'] ?? 'Client'}';

      debugPrint('[LiveKit Client Init] Got userId=$userId, userName=$userName');

      if (userId != null) {
        await BabifixLiveKitService.init(
          userId: userId,
          userName: userName,
          context: context,
        );
        debugPrint('[LiveKit Client Init] INITIALIZED SUCCESS! isInitialized=${BabifixLiveKitService.isInitialized}');
      }
    }
  } catch (e, stack) {
    debugPrint('[LiveKit Client Init] ERROR: $e');
    debugPrint('[LiveKit Client Init] Stack: $stack');
  }
}

// AppPaletteMode is defined in theme/app_theme.dart

class BabifixClientApp extends StatefulWidget {
  const BabifixClientApp({super.key});

  @override
  State<BabifixClientApp> createState() => _BabifixClientAppState();
}

class _BabifixClientAppState extends State<BabifixClientApp> {
  AppPaletteMode paletteMode = AppPaletteMode.white;
  bool hasSeenOnboarding = false;
  bool _prefsLoaded = false;
  final _routerRefresh = ValueNotifier<int>(0);
  GoRouter? _router;

  static const _kPaletteKey = 'client_palette';
  static const _kOnboardingKey = 'client_onboarding_done';

  @override
  void initState() {
    super.initState();
    _loadPrefs();
    BabifixNotificationSoundService.ensureInitialized();
    // Synchronise la configuration dynamique plateforme (commissions, frais, maintenance)
    BabifixRemoteConfig.instance.initAndSync();
  }

  Future<void> _loadPrefs() async {
    // Charge les prefs ET force un délai minimum pour que l'animation
    // du splash ait le temps de se jouer (1800ms = entrée + ~1 cycle loader).
    final started = DateTime.now();
    final p = await SharedPreferences.getInstance();
    final newPalette = switch (p.getString(_kPaletteKey)) {
      'blue' => AppPaletteMode.blue,
      'light' => AppPaletteMode.light,
      _ => AppPaletteMode.white,
    };
    final newSeen = p.getBool(_kOnboardingKey) ?? false;
    final elapsed = DateTime.now().difference(started);
    const minSplash = Duration(milliseconds: 350);
    if (elapsed < minSplash) {
      await Future.delayed(minSplash - elapsed);
    }
    if (!mounted) return;
    setState(() {
      paletteMode = newPalette;
      hasSeenOnboarding = newSeen;
      _prefsLoaded = true;
    });
  }

  Future<void> _persistPalette(AppPaletteMode mode) async {
    final p = await SharedPreferences.getInstance();
    await p.setString(
      _kPaletteKey,
      switch (mode) {
        AppPaletteMode.blue => 'blue',
        AppPaletteMode.white => 'white',
        AppPaletteMode.light => 'light',
      },
    );
  }

  Future<void> _onOnboardingDone() async {
    final p = await SharedPreferences.getInstance();
    await p.setBool(_kOnboardingKey, true);
    if (!mounted) return;
    setState(() => hasSeenOnboarding = true);
    _routerRefresh.value++;
  }

  void _onPaletteChanged(AppPaletteMode mode) {
    setState(() => paletteMode = mode);
    _persistPalette(mode);
  }

  ThemeData _themeForMode(AppPaletteMode mode) => BabifixTheme.forMode(mode);

  @override
  Widget build(BuildContext context) {
    if (!_prefsLoaded) {
      return const BabifixSplashScreen();
    }
    _router ??= createBabifixClientRouter(
      hasSeenOnboarding: hasSeenOnboarding,
      refreshListenable: _routerRefresh,
      onboardingBuilder: (_) => OnboardingScreen(onDone: _onOnboardingDone),
      homeBuilder: (_) => ClientHomePage(
        paletteMode: paletteMode,
        onPaletteChanged: _onPaletteChanged,
        onLogout: () {},
      ),
      serviceDetailBuilder: (_, id) =>
          ProviderProfilePremiumScreen(providerId: int.tryParse(id) ?? 0),
      bookingBuilder: (context, sid) => Builder(
        builder: (ctx) {
          final parsedProviderId = int.tryParse(sid);
          return BookingFlowScreen(
            serviceTitle: parsedProviderId != null ? 'Demande de service' : sid,
            servicePrice: 0,
            providerId: parsedProviderId,
            onConfirm: (data) async {
              if (BabifixRemoteConfig.instance.current.maintenance) {
                return {
                  'ok': false,
                  'error':
                      'Maintenance en cours : les nouvelles reservations sont temporairement desactivees.',
                };
              }
              final token = await BabifixUserStore.ensureValidApiToken();
              if (token == null) return {'ok': false, 'error': 'Non connecté'};

              debugPrint('📤 BOOKING BUILDER : provider_id: ${data['provider_id'] ?? "null"}, title: ${data['title']}');
              try {
                final resp = await BabifixUserStore.authPost(
                  '/api/client/reservations',
                  body: jsonEncode(data),
                );
                debugPrint('📥 BOOKING BUILDER : status: ${resp.statusCode}, body: ${resp.body}');

                if (resp.statusCode == 201) {
                  final result = jsonDecode(resp.body);
                  return {'ok': true, 'reference': result['reference']};
                } else {
                  final detail = babifixFormatApiErrorBody(resp.body);
                  return {
                    'ok': false,
                    'error': detail.isNotEmpty ? detail : 'Erreur ${resp.statusCode}',
                  };
                }
              } catch (e) {
                debugPrint('❌ BOOKING BUILDER ERROR: $e');
                return {'ok': false, 'error': '$e'};
              }
            },
          );
        },
      ),
      providerProfileBuilder: (_, id) =>
          ProviderProfilePremiumScreen(providerId: int.tryParse(id) ?? 0),
      notificationsBuilder: (_) => const NotificationsScreen(),
      paymentBuilder: (_, rid) =>
          PaymentScreen(reservationId: int.tryParse(rid) ?? 0),
      messagesBuilder: (_) => MessagesScreen(apiBase: babifixApiBaseUrl()),
      chatRoomBuilder: (_, pid) =>
          ChatRoomScreen(name: 'Chat', peerUserId: int.tryParse(pid)),
      editProfileBuilder: (ctx) => FutureBuilder<bool>(
        future: BabifixUserStore.isLoggedIn(),
        builder: (fCtx, snap) {
          if (!snap.hasData) {
            return const Scaffold(
              body: Center(child: BabifixRingLoader.cyan(size: 28)),
            );
          }
          if (snap.data != true) {
            return AuthScreen(
              onAuthSuccess: () => fCtx.go(BabifixRoutes.home),
            );
          }
          return EditProfileScreen(
            initialName: '',
            initialEmail: '',
            initialPhone: '',
            initialAddress: '',
            initialAvatarBytes: null,
            onSaved: () => fCtx.pop(),
          );
        },
      ),
      devisDetailBuilder: (_, ref) =>
          DevisKanbanScreen(reservationReference: ref),
      navigatorKey: zegoNavigatorKey,
    );
    return MaterialApp.router(
      debugShowCheckedModeBanner: false,
      title: 'BABIFIX',
      scrollBehavior: const BabifixScrollBehavior(),
      theme: _themeForMode(paletteMode),
      routerConfig: _router!,
    );
  }
}

class ClientHomePage extends StatefulWidget {
  const ClientHomePage({
    super.key,
    required this.paletteMode,
    required this.onPaletteChanged,
    required this.onLogout,
  });

  final AppPaletteMode paletteMode;
  final ValueChanged<AppPaletteMode> onPaletteChanged;
  final VoidCallback onLogout;

  @override
  State<ClientHomePage> createState() => _ClientHomePageState();
}

class _ClientHomePageState extends State<ClientHomePage>
    with WidgetsBindingObserver {
  static const _logoAsset = 'assets/images/babifix-logo.png';
  int navIndex = 0;
  int categoryIndex = 0;
  DateTime? _lastBackPress;

  // ── Recherche et filtres services ────────────────────────────────────────
  String _searchQuery = '';
  Timer? _searchDebounce;
  final _searchCtrl = TextEditingController();
  // Filtres avances
  double _filterMinRating = 0;
  String _filterCommune = ''; // '' = toutes communes
  double _filterMaxDistance = 0; // 0 = toutes distances (km)
  bool _filterDispoOnly = false; // disponibles uniquement
  bool _filterVerifiedOnly = false; // vérifiés uniquement
  String _filterSort = 'default'; // default | distance | rating | elite

  String profileName = '';
  String profileEmail = '';
  String profilePhone = '';
  String profileAddress = '';
  Uint8List? profileAvatarBytes;
  bool sessionLoggedIn = false;

  String? authToken;
  bool loadingRemote = false;
  bool _showEmptyAfterDelay = false;

  /// Onglets categories : « Tous » + entrees API `/api/public/categories/`.
  List<CategoryTab> categoryTabs = const [
    CategoryTab(
      icon: Icons.grid_view_rounded,
      label: 'Tous',
      filterKey: 'TOUS',
    ),
  ];

  /// Donnees 100 % issues de l'API — aucune liste locale fictive.
  List<ClientService> services = <ClientService>[];

  /// Nombre de tentatives de chargement (retry auto si serveur froid au boot).
  int _remoteLoadAttempts = 0;

  /// Moyens de paiement (logos) — home + fallback public.
  List<PaymentMethodOption> paymentMethodsRemote = <PaymentMethodOption>[];

  /// Prestataires recents (carousel accueil).
  List<RecentProviderCard> recentProviders = <RecentProviderCard>[];

  /// Rayon adaptatif renvoyé par le backend (km) — pour afficher un bandeau
  /// "Recherche élargie à X km" quand le serveur a dû élargir.
  double? _radiusUsedKm;
  bool _radiusAdaptive = false;

  /// Email support (parametre site Django).
  String contactAdminEmail = '';
  String _verifyQrUrl = '';

  List<ClientReservation> reservations = <ClientReservation>[];
  List<(String, String)> news = <(String, String)>[];
  List<ClientActualiteItem> actualites = <ClientActualiteItem>[];

  int _unreadChatTotal = 0;
  final ValueNotifier<List<BabifixInAppNotif>> _clientInAppNotifs =
      ValueNotifier<List<BabifixInAppNotif>>([]);

  StreamSubscription<dynamic>? _clientWsSub;
  WebSocketChannel? _clientWsChannel;
  StreamSubscription<RemoteMessage>? _clientFcmSub;
  StreamSubscription<RemoteMessage>? _clientFcmOpenedSub;
  Timer? _clientPollTimer;
  Timer? _clientWsReconnectTimer;
  bool _isAppForeground = true;
  bool _clientWsConnected = false;
  bool _clientSyncSeeded = false;
  final Set<String> _knownClientServerNotifIds = <String>{};
  int _clientPollCycle = 0;

  late final PageController _recentProvidersCarouselController;

  @override
  void dispose() {
    ClientOfflineQueue.instance.disposeObserver();
    WidgetsBinding.instance.removeObserver(this);
    BabifixRemoteConfig.instance.config.removeListener(_onRemoteConfigChanged);
    _recentProvidersCarouselController.dispose();
    _clientInAppNotifs.dispose();
    _clientPollTimer?.cancel();
    _clientWsReconnectTimer?.cancel();
    _clientWsSub?.cancel();
    _clientWsChannel?.sink.close();
    _clientFcmSub?.cancel();
    _clientFcmOpenedSub?.cancel();
    _searchDebounce?.cancel();
    _searchCtrl.dispose();
    super.dispose();
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(ClientOfflineQueue.instance.init());
    _recentProvidersCarouselController = PageController(viewportFraction: 0.88);
    _restoreClientNotifsThenInit();
    // Chargement immediat des categories (sans authentification)
    _loadPublicCategories();
    // Synchronisation temps réel (WebSocket + fallback polling 30 s).
    RealTimeSyncService.instance.startSync();
    RealTimeSyncService.instance.categoriesStream.listen((_) {
      if (mounted) {
        // Auto-refresh sans afficher de banniere
        _loadRemoteData();
      }
    });
    RealTimeSyncService.instance.providersStream.listen((_) {
      if (mounted) {
        // Recharger les prestataires en temps réel (force update)
        _loadPublicProviders(forceUpdate: true);
      }
    });
    // Contrôle de version (force update) + pré-prompt notifications après affichage.
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) checkAppVersionGate(context, app: 'client');
      Future.delayed(const Duration(milliseconds: 900), () {
        if (mounted) BabifixFcm.promptForPermissionIfNeeded(context);
      });
    });
    BabifixRemoteConfig.instance.config.addListener(_onRemoteConfigChanged);
    if (BabifixRemoteConfig.instance.current.maintenance) {
      _onRemoteConfigChanged();
    }
    // Tap sur une notification LOCALE (celle réellement visible en haut de
    // l'écran quand l'app est ouverte/en arrière-plan) : avant ce correctif
    // seul `onMessageOpenedApp` (tap système, rarement déclenché pour ce
    // type de message) était câblé — le tap le plus fréquent ne faisait RIEN.
    // Branché tôt, indépendamment du login, pour ne rater aucun tap.
    BabifixNotificationSoundService.setOnTap((payload) {
      try {
        final d = jsonDecode(payload);
        if (d is Map) _handleFcmNavigation(Map<String, dynamic>.from(d));
      } catch (_) {}
    });
  }

  Future<void> _restoreClientNotifsThenInit() async {
    // La restauration des notifications NE DOIT JAMAIS bloquer le démarrage :
    // si le stockage local est corrompu et que ça lève une exception, on
    // n'appellerait jamais _initSession() → l'app resterait VIDE (ni catégories,
    // ni prestataires, ni actualités, ni prompt GPS). On isole donc cette étape.
    try {
      final list = await loadInAppNotifList(BabifixInAppNotifStorageKeys.client);
      if (mounted) _clientInAppNotifs.value = list;
    } catch (e) {
      debugPrint('BABIFIX: restore notifs échoué (ignoré): $e');
    }
    if (!mounted) return;
    _loadProfile();
    _initSession();
  }

  void _pushClientNotif({
    required String category,
    required String title,
    required String body,
    String? actionRoute,
    BabifixNotifSeverity severity = BabifixNotifSeverity.info,
  }) {
    final n = BabifixInAppNotif(
      id: 'c-${DateTime.now().microsecondsSinceEpoch}',
      audience: BabifixNotifAudience.client,
      category: category,
      title: title,
      body: body,
      createdAt: DateTime.now(),
      severity: severity,
      actionRoute: actionRoute,
    );
    pushInAppNotification(
      _clientInAppNotifs,
      n,
      persistStorageKey: BabifixInAppNotifStorageKeys.client,
    );
    BabifixNotificationSoundService.playForegroundChime(
      urgent: severity == BabifixNotifSeverity.urgent,
    );
    if (mounted && severity != BabifixNotifSeverity.urgent) {
      final overlay = zegoNavigatorKey.currentState?.overlay ?? Overlay.maybeOf(context);
      if (overlay != null) {
        BabifixNotificationOverlay.show(
          overlay: overlay,
          title: title,
          body: body,
          onTap: (actionRoute != null && actionRoute.isNotEmpty)
              ? () => _applyClientNotifRoute(actionRoute)
              : null,
        );
      }
    }
    if (severity == BabifixNotifSeverity.urgent) {
      _showClientUrgentDialog(n);
    }
  }

  Future<void> _syncClientServerNotifications() async {
    final t = authToken ?? await BabifixUserStore.getApiToken();
    if (t == null || t.isEmpty) return;
    try {
      final res = await BabifixUserStore.authGet(
        '${babifixApiBaseUrl()}/api/notifications',
      ).timeout(const Duration(seconds: 8));
      if (res.statusCode == 200 && mounted) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final rawList = (data['notifications'] as List? ?? [])
            .map((e) => Map<String, dynamic>.from(e as Map))
            .toList();
        final newlyArrivedUnread = <Map<String, dynamic>>[];
        final fetchedIds = <String>{};
        for (final item in rawList) {
          final idStr = 'srv-${item['id']}';
          fetchedIds.add(idStr);
          if (_clientSyncSeeded &&
              !_knownClientServerNotifIds.contains(idStr) &&
              item['lu'] != true) {
            newlyArrivedUnread.add(item);
          }
        }
        _knownClientServerNotifIds
          ..clear()
          ..addAll(fetchedIds);
        _clientSyncSeeded = true;

        syncServerInAppNotifications(
          hub: _clientInAppNotifs,
          audience: BabifixNotifAudience.client,
          serverItems: rawList,
          persistStorageKey: BabifixInAppNotifStorageKeys.client,
        );

        if (newlyArrivedUnread.isNotEmpty) {
          final latest = newlyArrivedUnread.first;
          final isUrgent =
              '${latest['type'] ?? ''}'.toLowerCase() == 'dispute';
          BabifixNotificationSoundService.playForegroundChime(urgent: isUrgent);
          final overlay = zegoNavigatorKey.currentState?.overlay ?? Overlay.maybeOf(context);
          if (overlay != null) {
            BabifixNotificationOverlay.show(
              overlay: overlay,
              title: '${latest['title'] ?? 'Nouvelle notification'}',
              body: '${latest['body'] ?? ''}',
              onTap: () => _applyClientNotifRoute('reservations'),
            );
          }
          // Recharge immediatement les reservations / devis / statuts.
          _loadClientHomeData();
        }
      }
    } catch (_) {}
  }

  void _showClientUrgentDialog(BabifixInAppNotif n) {
    if (!mounted) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final overlay = zegoNavigatorKey.currentState?.overlay ?? Overlay.maybeOf(context);
      if (overlay != null) {
        BabifixNotificationOverlay.show(
          overlay: overlay,
          title: n.title,
          body: n.body,
          isUrgent: true,
          duration: const Duration(seconds: 5),
          onTap: (n.actionRoute != null && n.actionRoute!.isNotEmpty)
              ? () => _applyClientNotifRoute(n.actionRoute)
              : null,
        );
      }
    });
  }

  void _handleFcmNavigation(Map<String, dynamic> data) {
    if (!mounted) return;
    final type = '${data['type'] ?? ''}'.toLowerCase();
    switch (type) {
      case 'chat.message':
        _openMessages();
        break;
      case 'reservation.updated':
      case 'reservation.confirmed':
      case 'payment.success':
      case 'payment.validated':
      case 'litige.ouvert':
      case 'litige.resolved':
        setState(() => navIndex = 3);
        // Ouvre DIRECTEMENT la réservation concernée si la référence est fournie.
        final ref = '${data['reference'] ?? ''}';
        if (ref.isNotEmpty) _openClientReservationByRef(ref);
        break;
      case 'notification':
      case 'broadcast':
      case 'actualite.published':
        setState(() => navIndex = 2);
        break;
      case 'provider.approved':
      case 'services':
        setState(() => navIndex = 1);
        break;
      default:
        setState(() => navIndex = 0);
    }
  }

  /// Ouvre le détail de la réservation `ref` après un tap sur une notification.
  /// Si elle n'est pas encore chargée, on recharge puis on réessaie.
  void _openClientReservationByRef(String ref) {
    ClientReservation? find() {
      for (final r in reservations) {
        if (r.reference == ref) return r;
      }
      return null;
    }

    final r = find();
    if (r != null) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _showReservationDetails(r);
      });
      return;
    }
    _loadRemoteData().then((_) {
      if (!mounted) return;
      final r2 = find();
      if (r2 != null) _showReservationDetails(r2);
    });
  }

  /// Message SPÉCIFIQUE (titre, corps) côté CLIENT selon le statut, pour les
  /// événements temps réel (WebSocket) qui n'ont pas de texte prêt.
  (String, String) _clientReservationNotifText(String statut, String ref) {
    final r = ref.isNotEmpty ? ' ($ref)' : '';
    switch (statut) {
      case 'DEVIS_ENVOYE':
        return ('Devis reçu', 'Vous avez reçu un devis pour votre réservation$r.');
      case 'DEVIS_ACCEPTE':
        return ('Devis accepté', 'Votre devis$r est accepté. Le prestataire va intervenir.');
      case 'INTERVENTION_EN_COURS':
        return ('Intervention démarrée', 'L\'intervention$r a commencé.');
      case 'En attente client':
        return ('Prestation terminée', 'Confirmez la prestation$r pour finaliser.');
      case 'Terminee':
        return ('Prestation confirmée', 'Vous avez confirmé la prestation$r. Merci !');
      case 'Annulee':
        return ('Réservation annulée', 'La réservation$r a été annulée.');
      default:
        return ('Votre réservation', 'Le statut de votre réservation$r a évolué.');
    }
  }

  void _applyClientNotifRoute(String? r) {
    if (r == null || r.isEmpty) return;
    final clean = r.replaceAll('/', '').trim();
    switch (clean) {
      case 'messages':
      case 'chat':
        _openMessages();
        break;
      case 'actus':
      case 'actualites':
        setState(() => navIndex = 2);
        break;
      case 'reservations':
      case 'demandes':
      case 'paiements':
      case 'litiges':
        setState(() => navIndex = 3);
        break;
      case 'services':
        setState(() => navIndex = 1);
        break;
      case 'profil':
      case 'profile':
        setState(() => navIndex = 4);
        break;
      default:
        setState(() => navIndex = 0);
    }
  }

  Future<void> _refreshUnreadChat() async {
    final t = await BabifixUserStore.getApiToken();
    if (t == null || t.isEmpty) return;
    try {
      final res = await BabifixUserStore.authGet(
        '/api/messages/unread-total',
      ).timeout(const Duration(seconds: 15));
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final n = jsonInt(data['total']);
        if (mounted) setState(() => _unreadChatTotal = n);
      }
    } catch (_) {}
  }

  void _startClientRealtimePolling() {
    _clientPollTimer?.cancel();
    // Polling intelligent : 20s hors WS, 60s si WS connecte, pause en arriere-plan.
    _clientPollTimer = Timer.periodic(const Duration(seconds: 20), (_) {
      if (!mounted || !_isAppForeground) return;
      final t = authToken;
      if (t == null || t.isEmpty) return;
      _clientPollCycle++;
      if (_clientWsConnected && _clientPollCycle % 3 != 0) {
        return;
      }
      _syncClientServerNotifications();
      _refreshUnreadChat();
      if (_clientPollCycle % 2 == 0) {
        _loadClientHomeData();
      }
      if (_clientPollCycle % 6 == 0) {
        BabifixRemoteConfig.instance.refresh();
      }
    });
  }

  Future<void> _attachClientRealtime() async {
    _clientWsSub?.cancel();
    _clientWsReconnectTimer?.cancel();
    _clientFcmSub?.cancel();
    _clientFcmOpenedSub?.cancel();
    _startClientRealtimePolling();
    final t = authToken;
    if (t == null || t.isEmpty) return;
    try {
      // Sur Web comme sur mobile, ?token= garantit la compatibilite WebSocket.
      final uri = Uri.parse(
        '${babifixWsBaseUrl()}/ws/client/events/?token=${Uri.encodeQueryComponent(t)}',
      );
      _clientWsChannel?.sink.close();
      _clientWsChannel = WebSocketChannel.connect(uri);
      _clientWsConnected = true;
      final ch = _clientWsChannel!;
      _clientWsSub = ch.stream.listen((raw) {
        _clientWsConnected = true;
        try {
          final m = jsonDecode(raw as String) as Map<String, dynamic>;
          final typ = '${m['type'] ?? ''}';
          if (typ == 'provider.approved' ||
              typ == 'provider.updated' ||
              typ == 'providers.updated') {
            _loadRemoteData();
          } else if (typ == 'actualite.published') {
            _loadRemoteData();
            _pushClientNotif(
              category: 'actu',
              title: 'Actualite BABIFIX',
              body: 'Une nouvelle annonce a ete publiee.',
              actionRoute: 'actus',
              severity: BabifixNotifSeverity.important,
            );
          } else if (typ == 'call.incoming' || typ == 'call.ended' || typ == 'call.rejected' || typ == 'call.answered') {
            final pl = m['payload'];
            if (pl is Map) {
              BabifixFcmRouter.route({
                'type': typ,
                ...Map<String, dynamic>.from(pl),
              });
            }
          } else if (typ == 'reservations.sync') {
            _loadRemoteData();
          } else if (typ == 'chat.message') {
            _refreshUnreadChat();
            _syncClientServerNotifications();
            _pushClientNotif(
              category: 'message',
              title: 'Nouveau message',
              body: 'Votre prestataire ou le support vous a ecrit.',
              actionRoute: 'messages',
            );
          } else if (typ == 'notification.created') {
            _syncClientServerNotifications();
            final pl = m['payload'];
            if (pl is Map) {
              final nt = '${pl['notif_type'] ?? 'general'}'.toLowerCase();
              final nTitle = '${pl['title'] ?? 'Notification'}';
              final nBody = '${pl['body'] ?? ''}';
              _pushClientNotif(
                category: nt == 'dispute'
                    ? 'litige'
                    : (nt == 'payment' ? 'paiement' : 'demande'),
                title: nTitle,
                body: nBody,
                actionRoute: nt == 'payment' ? 'paiements' : 'reservations',
                severity: nt == 'dispute'
                    ? BabifixNotifSeverity.urgent
                    : BabifixNotifSeverity.important,
              );
            }
          } else if (typ.contains('payment')) {
            _loadRemoteData();
            _syncClientServerNotifications();
            _pushClientNotif(
              category: 'paiement',
              title: 'Mise a jour paiement',
              body: 'Votre paiement a ete mis a jour.',
              actionRoute: 'paiements',
              severity: BabifixNotifSeverity.important,
            );
          } else if (typ.contains('reservation') ||
              typ.contains('booking') ||
              typ == 'prestation.updated') {
            _loadRemoteData();
            _syncClientServerNotifications();
            final pl = m['payload'];
            final ref = (pl is Map) ? '${pl['reference'] ?? ''}' : '';
            final statut = (pl is Map) ? '${pl['statut'] ?? ''}' : '';
            const clientNotifStatuts = {
              'DEVIS_ENVOYE',
              'Confirmee',
              'INTERVENTION_EN_COURS',
              'En attente client',
              'Annulee',
            };
            if (typ != 'reservation.created' &&
                clientNotifStatuts.contains(statut)) {
              final txt = _clientReservationNotifText(statut, ref);
              _pushClientNotif(
                category: 'demande',
                title: txt.$1,
                body: txt.$2,
                actionRoute: 'reservations',
                severity: BabifixNotifSeverity.important,
              );
            }
          } else if (typ == 'config.updated' || typ == 'settings.updated') {
            final pl = m['payload'];
            if (pl is Map) {
              BabifixRemoteConfig.instance
                  .applyPayload(Map<String, dynamic>.from(pl));
            } else {
              BabifixRemoteConfig.instance.refresh();
            }
          } else if (typ.contains('dispute') || typ == 'litige.ouvert') {
            _syncClientServerNotifications();
            _pushClientNotif(
              category: 'litige',
              title: 'Litige / reclamation',
              body:
                  'Une action est requise sur un dossier. Consultez vos rendez-vous.',
              actionRoute: 'reservations',
              severity: BabifixNotifSeverity.urgent,
            );
          } else if (typ == 'provider.availability_changed') {
            final payload = m['payload'] as Map<String, dynamic>? ?? {};
            final pid = payload['provider_id'] as int?;
            final dispo = payload['disponible'] as bool?;
            if (pid != null && dispo != null && mounted) {
              setState(() {
                services = services
                    .map(
                      (s) => s.providerId == pid
                          ? s.copyWith(disponible: dispo)
                          : s,
                    )
                    .toList();
                recentProviders = recentProviders
                    .map((p) => p.id == pid ? p.copyWith(disponible: dispo) : p)
                    .toList();
              });
            }
          }
        } catch (_) {}
      }, onError: (_) {
        _clientWsConnected = false;
        _clientWsReconnectTimer?.cancel();
        _clientWsReconnectTimer = Timer(const Duration(seconds: 6), () {
          if (mounted && authToken != null && _isAppForeground) _attachClientRealtime();
        });
      }, onDone: () {
        _clientWsConnected = false;
        _clientWsReconnectTimer?.cancel();
        _clientWsReconnectTimer = Timer(const Duration(seconds: 6), () {
          if (mounted && authToken != null && _isAppForeground) _attachClientRealtime();
        });
      });
    } catch (_) {}
    // iOS sans config Firebase → ne pas accéder à FirebaseMessaging (crash).
    if (!BabifixFcm.isReady) return;
    _clientFcmSub = FirebaseMessaging.onMessage.listen((msg) {
      final d = msg.data;
      final ty = '${d['type'] ?? ''}';
      if (ty == 'provider.approved' || ty == 'provider.updated') {
        _loadRemoteData();
      } else if (ty == 'actualite.published') {
        _loadRemoteData();
        _pushClientNotif(
          category: 'actu',
          title: 'Actualite',
          body: 'Nouvelle publication BABIFIX.',
          actionRoute: 'actus',
          severity: BabifixNotifSeverity.important,
        );
      } else if (ty == 'chat.message') {
        _refreshUnreadChat();
        _syncClientServerNotifications();
        _pushClientNotif(
          category: 'message',
          title: 'Message',
          body: 'Nouveau message dans votre messagerie.',
          actionRoute: 'messages',
        );
      } else if (ty.contains('reservation') || ty.contains('booking')) {
        _loadRemoteData();
        _syncClientServerNotifications();
        final specTitle = msg.notification?.title;
        final specBody = msg.notification?.body;
        _pushClientNotif(
          category: 'demande',
          title: (specTitle != null && specTitle.isNotEmpty)
              ? specTitle
              : 'Votre réservation',
          body: (specBody != null && specBody.isNotEmpty)
              ? specBody
              : 'Le statut d\'une de vos réservations a évolué.',
          actionRoute: 'reservations',
          severity: BabifixNotifSeverity.important,
        );
      } else if (ty.contains('dispute') || ty == 'litige.ouvert') {
        _syncClientServerNotifications();
        _pushClientNotif(
          category: 'litige',
          title: 'Litige',
          body: 'Signalement en cours : consultez vos rendez-vous.',
          actionRoute: 'reservations',
          severity: BabifixNotifSeverity.urgent,
        );
      } else if (ty.contains('payment')) {
        _loadRemoteData();
        _syncClientServerNotifications();
        _pushClientNotif(
          category: 'paiement',
          title: msg.notification?.title ?? 'Paiement BABIFIX',
          body: msg.notification?.body ?? 'Mise a jour de votre paiement.',
          actionRoute: 'paiements',
          severity: BabifixNotifSeverity.important,
        );
      } else if (ty == 'notification') {
        _syncClientServerNotifications();
        _pushClientNotif(
          category: 'actu',
          title: msg.notification?.title ?? '${d['title'] ?? 'BABIFIX'}',
          body: msg.notification?.body ?? '${d['body'] ?? ''}',
          actionRoute: 'reservations',
          severity: BabifixNotifSeverity.important,
        );
      }
    });
    _clientFcmOpenedSub = FirebaseMessaging.onMessageOpenedApp.listen((msg) {
      _handleFcmNavigation(msg.data);
    });

    // Message qui a lance l\'app depuis etat termine
    FirebaseMessaging.instance.getInitialMessage().then((msg) {
      if (msg != null && mounted) {
        _handleFcmNavigation(msg.data);
      }
    });
  }

  Future<void> _loadProfile() async {
    final logged = await BabifixUserStore.isLoggedIn();
    if (!logged) {
      if (!mounted) return;
      setState(() {
        sessionLoggedIn = false;
        authToken = null;
        profileName = '';
        profileEmail = '';
        profilePhone = '';
        profileAddress = '';
        profileAvatarBytes = null;
      });
      return;
    }
    // Récupère nom/téléphone réels du serveur (corrige le nom = email hérité,
    // et remonte le téléphone saisi à l'inscription). Sans réseau : valeurs locales.
    await BabifixUserStore.hydrateProfileFromServer();
    final m = await BabifixUserStore.loadProfile();
    final av = await BabifixUserStore.loadAvatarBytes();
    final tok = await BabifixUserStore.getApiToken();
    if (!mounted) return;
    setState(() {
      sessionLoggedIn = true;
      authToken = tok;
      profileName = (m['name'] ?? '').trim();
      profileEmail = (m['email'] ?? '').trim();
      profilePhone = (m['phone'] ?? '').trim();
      profileAddress = (m['address'] ?? '').trim();
      profileAvatarBytes = av;
    });
  }

  Future<void> _logout() async {
    // Confirmation explicite avant de déconnecter
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
        icon: const Icon(Icons.logout_rounded,
            size: 48, color: Color(0xFFEF4444)),
        title: const Text(
          'Se déconnecter ?',
          style: TextStyle(fontWeight: FontWeight.w800),
        ),
        content: const Text(
          'Vous serez déconnecté de votre compte BABIFIX et devrez vous '
          'reconnecter pour accéder à vos réservations et conversations.',
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 13.5, height: 1.4),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Annuler'),
          ),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFFEF4444),
              foregroundColor: Colors.white,
            ),
            icon: const Icon(Icons.logout_rounded, size: 16),
            label: const Text('Déconnecter'),
            onPressed: () => Navigator.pop(ctx, true),
          ),
        ],
      ),
    );
    if (ok != true) return;
    _clientWsSub?.cancel();
    _clientFcmSub?.cancel();
    _clientFcmOpenedSub?.cancel();
    await BabifixLiveKitService.uninit();
    await BabifixUserStore.logout();
    authToken = null;
    if (mounted) {
      await _loadProfile();
      setState(() {});
    }
  }

  Future<void> _deleteAccount() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
        icon: const Icon(Icons.delete_forever_rounded,
            size: 48, color: Color(0xFFEF4444)),
        title: const Text('Supprimer mon compte ?',
            style: TextStyle(fontWeight: FontWeight.w800)),
        content: const Text(
          'Cette action est définitive. Vos données personnelles seront '
          'effacées (loi n°2013-450). Possible uniquement sans réservation '
          'ni litige en cours.',
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 13.5, height: 1.4),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Annuler'),
          ),
          ElevatedButton.icon(
            style: ElevatedButton.styleFrom(
              backgroundColor: const Color(0xFFEF4444),
              foregroundColor: Colors.white,
            ),
            icon: const Icon(Icons.delete_forever_rounded, size: 16),
            label: const Text('Supprimer'),
            onPressed: () => Navigator.pop(ctx, true),
          ),
        ],
      ),
    );
    if (ok != true) return;
    final token = await BabifixUserStore.getApiToken();
    if (token == null || token.isEmpty) return;
    try {
      final resp = await http.delete(
        Uri.parse('${babifixApiBaseUrl()}/api/auth/delete-account'),
        headers: {
          'Authorization': 'Bearer $token',
          'Content-Type': 'application/json',
        },
        body: jsonEncode({'confirmation': 'supprimer'}),
      );
      if (!mounted) return;
      if (resp.statusCode == 200) {
        _clientWsSub?.cancel();
        _clientFcmSub?.cancel();
        _clientFcmOpenedSub?.cancel();
        await BabifixLiveKitService.uninit();
        await BabifixUserStore.logout();
        authToken = null;
        if (mounted) {
          await _loadProfile();
          setState(() {});
        }
        if (mounted) {
          showBabifixToast(context,
              type: BabifixToastType.success,
              title: 'Compte supprimé',
              message: 'Votre compte a bien été supprimé.');
        }
      } else {
        String msg = 'Suppression impossible pour le moment.';
        try {
          msg = (jsonDecode(resp.body)['message'] ?? msg).toString();
        } catch (_) {}
        showBabifixToast(context,
            type: BabifixToastType.error, title: 'Impossible', message: msg);
      }
    } catch (_) {
      if (mounted) {
        showBabifixToast(context,
            type: BabifixToastType.error,
            message: 'Erreur réseau. Réessayez.');
      }
    }
  }

  Future<void> _launchUrl(String url) async {
    final uri = Uri.parse(url);
    if (await canLaunchUrl(uri)) {
      await launchUrl(uri, mode: LaunchMode.externalApplication);
    }
  }

  Future<void> _openBiometricSettings() async {
    if (!mounted) return;
    if (!await _ensureAuthOrPrompt('activer la connexion biométrique')) {
      return;
    }
    if (!mounted) return;
    await showModalBottomSheet<void>(
      context: context,
      backgroundColor: Colors.transparent,
      isScrollControlled: true,
      builder: (ctx) => _ClientBiometricLockSheet(isLight: _isLight),
    );
  }

  Future<void> _openForgotPassword() async {
    if (!mounted) return;
    final logged = await BabifixUserStore.isLoggedIn();
    if (logged) {
      _showClientChangePasswordSheet();
    } else {
      await Navigator.of(context).push<void>(
        MaterialPageRoute(builder: (_) => const ForgotPasswordScreen()),
      );
    }
  }

  void _showClientChangePasswordSheet() {
    showModalBottomSheet<void>(
      context: context,
      backgroundColor: Colors.transparent,
      isScrollControlled: true,
      builder: (ctx) => _ClientChangePasswordModal(isLight: _isLight),
    );
  }

  Future<void> _openEditProfile() async {
    if (!mounted) return;
    final logged = await BabifixUserStore.isLoggedIn();
    if (!logged) {
      final wantLogin = await promptLoginRequired(
        context,
        action: 'modifier votre profil',
      );
      if (!mounted || !wantLogin) return;
      await _openAuth();
      // Si la connexion a réussi, on rouvre l'écran d'édition.
      if (mounted && await BabifixUserStore.isLoggedIn()) {
        await _openEditProfile();
      }
      return;
    }
    final p = await BabifixUserStore.loadProfile();
    final av = await BabifixUserStore.loadAvatarBytes();
    if (!mounted) return;
    await Navigator.of(context).push<void>(
      MaterialPageRoute(
        builder: (ctx) => EditProfileScreen(
          initialName: p['name'] ?? '',
          initialEmail: p['email'] ?? '',
          initialPhone: p['phone'] ?? '',
          initialAddress: p['address'] ?? '',
          initialAvatarBytes: av,
          onSaved: () {
            Navigator.of(ctx).pop();
            _loadProfile();
          },
        ),
      ),
    );
  }

  // "white" ET "light" sont des thèmes clairs ; seul "blue" (navy) est sombre.
  bool get _isWhite => widget.paletteMode == AppPaletteMode.white;
  bool get _isLight => widget.paletteMode != AppPaletteMode.blue;
  Color get _textPrimary => _isLight ? BabifixDesign.textStrongLight : BabifixDesign.textStrongDark;
  Color get _textSecondary =>
      _isLight ? BabifixDesign.textMutedLight : BabifixDesign.textMutedDark;
  Color get _cardBg => _isLight ? BabifixDesign.bgWhite : BabifixDesign.navySurface;

  bool _bypassMaintenanceForActiveMission = false;
  bool _dismissScheduledNotice = false;
  List<Map<String, dynamic>> _detectedActiveInterventions =
      <Map<String, dynamic>>[];
  bool _checkingActiveInterventions = false;
  bool _hasCheckedActiveOnMaintenance = false;
  bool _checkingMaintenanceStatus = false;

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.inactive ||
        state == AppLifecycleState.hidden ||
        state == AppLifecycleState.detached) {
      _isAppForeground = false;
      return;
    }
    if (state == AppLifecycleState.resumed && mounted) {
      _isAppForeground = true;
      BabifixRemoteConfig.instance.refresh();
      BabifixUserStore.isLoggedIn().then((logged) async {
        if (!logged || !mounted) return;
        final tok = await BabifixUserStore.ensureValidApiToken();
        if (tok != null && tok.isNotEmpty) {
          authToken = tok;
          BabifixFcm.registerTokenWithBackend(tok).catchError((_) {});
          _syncClientServerNotifications().catchError((_) {});
          _refreshUnreadChat().catchError((_) {});
          _loadClientHomeData().catchError((_) {});
        }
      });
    }
  }

  void _onRemoteConfigChanged() {
    final cfg = BabifixRemoteConfig.instance.current;
    if (cfg.maintenance) {
      if (!_checkingActiveInterventions && !_hasCheckedActiveOnMaintenance) {
        _refreshActiveInterventionsForMaintenance();
      }
      if (!cfg.maintenanceAllowActive && _bypassMaintenanceForActiveMission) {
        if (mounted) {
          setState(() => _bypassMaintenanceForActiveMission = false);
        }
      }
    } else {
      if (_bypassMaintenanceForActiveMission ||
          _hasCheckedActiveOnMaintenance ||
          _detectedActiveInterventions.isNotEmpty) {
        if (mounted) {
          setState(() {
            _bypassMaintenanceForActiveMission = false;
            _hasCheckedActiveOnMaintenance = false;
            _detectedActiveInterventions = <Map<String, dynamic>>[];
          });
        }
      }
    }
  }

  Future<void> _refreshActiveInterventionsForMaintenance() async {
    if (_checkingActiveInterventions) return;
    if (mounted) setState(() => _checkingActiveInterventions = true);
    try {
      final token = await BabifixUserStore.getApiToken();
      final active =
          await BabifixRemoteConfig.instance.fetchActiveInterventions(token);
      if (!mounted) return;
      setState(() {
        _detectedActiveInterventions = active;
        _hasCheckedActiveOnMaintenance = true;
        _checkingActiveInterventions = false;
        if (active.isEmpty && _bypassMaintenanceForActiveMission) {
          _bypassMaintenanceForActiveMission = false;
        }
      });
    } catch (_) {
      if (mounted) {
        setState(() {
          _hasCheckedActiveOnMaintenance = true;
          _checkingActiveInterventions = false;
        });
      }
    }
  }

  bool _blockNewReservationIfMaintenance() {
    if (!BabifixRemoteConfig.instance.current.maintenance) return false;
    if (mounted) {
      showBabifixToast(
        context,
        type: BabifixToastType.warning,
        title: 'Maintenance en cours',
        message:
            'Les nouvelles réservations sont temporairement désactivées. Seules vos interventions en cours restent accessibles.',
        duration: const Duration(seconds: 3),
      );
    }
    return true;
  }

  @override
  Widget build(BuildContext context) {
    return ValueListenableBuilder<BabifixRemoteConfigData>(
      valueListenable: BabifixRemoteConfig.instance.config,
      builder: (context, remoteCfg, _) {
        final canBypass = _bypassMaintenanceForActiveMission &&
            remoteCfg.maintenanceAllowActive &&
            _detectedActiveInterventions.isNotEmpty;
        if (remoteCfg.maintenance && !canBypass) {
          final customMsg = remoteCfg.maintenanceMessage.isNotEmpty
              ? remoteCfg.maintenanceMessage
              : 'BABIFIX effectue une mise a jour technique pour ameliorer votre service. L application reviendra automatiquement des la fin de l intervention.';
          final hasActive = _detectedActiveInterventions.isNotEmpty;
          final isDark = widget.paletteMode == AppPaletteMode.blue;
          final pageBg = isDark ? BabifixDesign.navy : const Color(0xFFF8FAFC);
          final cardBg = isDark ? const Color(0xFF102342) : Colors.white;
          final cardBorder =
              isDark ? const Color(0xFF1E3A63) : const Color(0xFFE2E8F0);
          final titleColor = isDark ? Colors.white : BabifixDesign.navy;
          final bodyColor =
              isDark ? const Color(0xFFCBD5E1) : const Color(0xFF475569);
          final boxBg =
              isDark ? const Color(0xFF0B1B34) : const Color(0xFFF8FAFC);
          return Scaffold(
            backgroundColor: pageBg,
            body: SafeArea(
              child: Center(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 22,
                    vertical: 24,
                  ),
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 440),
                    child: Container(
                      padding: const EdgeInsets.all(24),
                      decoration: BoxDecoration(
                        color: cardBg,
                        borderRadius: BorderRadius.circular(22),
                        border: Border.all(
                          color: cardBorder,
                          width: 1.2,
                        ),
                        boxShadow: [
                          BoxShadow(
                            color: (isDark
                                    ? Colors.black
                                    : const Color(0xFF0F172A))
                                .withValues(alpha: isDark ? 0.28 : 0.06),
                            blurRadius: 24,
                            offset: const Offset(0, 10),
                          ),
                        ],
                      ),
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Image.asset(
                            'assets/images/babifix-logo.png',
                            height: 48,
                            fit: BoxFit.contain,
                          ),
                          const SizedBox(height: 18),
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 12,
                              vertical: 5,
                            ),
                            decoration: BoxDecoration(
                              color: BabifixDesign.ciOrange.withValues(
                                alpha: isDark ? 0.16 : 0.10,
                              ),
                              borderRadius: BorderRadius.circular(999),
                              border: Border.all(
                                color: BabifixDesign.ciOrange.withValues(
                                  alpha: 0.40,
                                ),
                              ),
                            ),
                            child: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                const Icon(
                                  Icons.build_circle_rounded,
                                  size: 15,
                                  color: BabifixDesign.ciOrange,
                                ),
                                const SizedBox(width: 6),
                                Text(
                                  'MAINTENANCE EN COURS',
                                  style: TextStyle(
                                    color: isDark
                                        ? const Color(0xFFFDBA74)
                                        : const Color(0xFFC2410C),
                                    fontSize: 11,
                                    fontWeight: FontWeight.w800,
                                    letterSpacing: 0.8,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(height: 14),
                          Text(
                            'Mise a jour de la plateforme',
                            textAlign: TextAlign.center,
                            style: TextStyle(
                              color: titleColor,
                              fontSize: 21,
                              fontWeight: FontWeight.w800,
                              letterSpacing: -0.3,
                            ),
                          ),
                          if (remoteCfg.maintenanceScheduledAt.isNotEmpty ||
                              remoteCfg.maintenanceEndAt.isNotEmpty) ...[
                            const SizedBox(height: 12),
                            Container(
                              padding: const EdgeInsets.symmetric(
                                horizontal: 14,
                                vertical: 8,
                              ),
                              decoration: BoxDecoration(
                                color: isDark
                                    ? const Color(0xFF4CC9F0)
                                        .withValues(alpha: 0.12)
                                    : const Color(0xFFE0F2FE),
                                borderRadius: BorderRadius.circular(12),
                                border: Border.all(
                                  color: isDark
                                      ? const Color(0xFF4CC9F0)
                                          .withValues(alpha: 0.35)
                                      : const Color(0xFF7DD3FC),
                                ),
                              ),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Icon(
                                    Icons.schedule_rounded,
                                    size: 16,
                                    color: isDark
                                        ? const Color(0xFF4CC9F0)
                                        : const Color(0xFF0284C7),
                                  ),
                                  const SizedBox(width: 8),
                                  Flexible(
                                    child: Text(
                                      [
                                        if (remoteCfg
                                            .maintenanceScheduledAt.isNotEmpty)
                                          'Debut : ${remoteCfg.maintenanceScheduledAt}',
                                        if (remoteCfg
                                            .maintenanceEndAt.isNotEmpty)
                                          'Reprise prevue : ${remoteCfg.maintenanceEndAt}',
                                      ].join(' · '),
                                      textAlign: TextAlign.center,
                                      style: TextStyle(
                                        color: isDark
                                            ? const Color(0xFFE0F2FE)
                                            : const Color(0xFF0369A1),
                                        fontSize: 12.5,
                                        fontWeight: FontWeight.w700,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ],
                          const SizedBox(height: 14),
                          Text(
                            customMsg,
                            textAlign: TextAlign.center,
                            style: TextStyle(
                              color: bodyColor,
                              fontSize: 13.5,
                              height: 1.5,
                            ),
                          ),
                          const SizedBox(height: 18),
                          if (_checkingActiveInterventions)
                            Container(
                              width: double.infinity,
                              padding: const EdgeInsets.all(14),
                              decoration: BoxDecoration(
                                color: boxBg,
                                borderRadius: BorderRadius.circular(14),
                                border: Border.all(color: cardBorder),
                              ),
                              child: Row(
                                mainAxisAlignment: MainAxisAlignment.center,
                                children: [
                                  SizedBox(
                                    width: 16,
                                    height: 16,
                                    child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                      color: isDark
                                          ? const Color(0xFF4CC9F0)
                                          : BabifixDesign.navy,
                                    ),
                                  ),
                                  const SizedBox(width: 10),
                                  Text(
                                    'Detection de vos interventions en cours...',
                                    style: TextStyle(
                                      color: bodyColor,
                                      fontSize: 12.5,
                                      fontWeight: FontWeight.w600,
                                    ),
                                  ),
                                ],
                              ),
                            )
                          else if (remoteCfg.maintenanceAllowActive && hasActive)
                            Container(
                              width: double.infinity,
                              padding: const EdgeInsets.all(16),
                              decoration: BoxDecoration(
                                color: isDark
                                    ? const Color(0xFF0E3B2E)
                                        .withValues(alpha: 0.72)
                                    : const Color(0xFFECFDF5),
                                borderRadius: BorderRadius.circular(16),
                                border: Border.all(
                                  color: const Color(0xFF10B981).withValues(
                                    alpha: isDark ? 0.5 : 0.45,
                                  ),
                                ),
                              ),
                              child: Column(
                                children: [
                                  Row(
                                    mainAxisAlignment: MainAxisAlignment.center,
                                    children: [
                                      Icon(
                                        Icons.verified_user_rounded,
                                        color: isDark
                                            ? const Color(0xFF34D399)
                                            : const Color(0xFF059669),
                                        size: 18,
                                      ),
                                      const SizedBox(width: 7),
                                      Flexible(
                                        child: Text(
                                          '${_detectedActiveInterventions.length} intervention${_detectedActiveInterventions.length > 1 ? 's' : ''} active${_detectedActiveInterventions.length > 1 ? 's' : ''} detectee${_detectedActiveInterventions.length > 1 ? 's' : ''}',
                                          style: TextStyle(
                                            color: isDark
                                                ? Colors.white
                                                : const Color(0xFF065F46),
                                            fontWeight: FontWeight.w800,
                                            fontSize: 14,
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                  const SizedBox(height: 8),
                                  ..._detectedActiveInterventions.take(2).map(
                                    (m) {
                                      final ref =
                                          (m['reference'] ?? '').toString();
                                      final titre = (m['title'] ??
                                              m['service'] ??
                                              'Intervention')
                                          .toString();
                                      final st =
                                          (m['statut'] ?? m['status'] ?? '')
                                              .toString();
                                      return Container(
                                        width: double.infinity,
                                        margin: const EdgeInsets.only(bottom: 6),
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 10,
                                          vertical: 7,
                                        ),
                                        decoration: BoxDecoration(
                                          color: isDark
                                              ? Colors.black
                                                  .withValues(alpha: 0.22)
                                              : Colors.white,
                                          borderRadius:
                                              BorderRadius.circular(10),
                                          border: isDark
                                              ? null
                                              : Border.all(
                                                  color:
                                                      const Color(0xFFA7F3D0),
                                                ),
                                        ),
                                        child: Text(
                                          '$ref · $titre · $st',
                                          maxLines: 1,
                                          overflow: TextOverflow.ellipsis,
                                          textAlign: TextAlign.center,
                                          style: TextStyle(
                                            color: isDark
                                                ? const Color(0xFFD1FAE5)
                                                : const Color(0xFF047857),
                                            fontSize: 12,
                                            fontWeight: FontWeight.w700,
                                          ),
                                        ),
                                      );
                                    },
                                  ),
                                  const SizedBox(height: 4),
                                  Text(
                                    'Continuez le suivi et le paiement de votre intervention. Les nouvelles reservations restent bloquees.',
                                    textAlign: TextAlign.center,
                                    style: TextStyle(
                                      color: isDark
                                          ? const Color(0xFFA7F3D0)
                                          : const Color(0xFF047857),
                                      fontSize: 11.5,
                                      height: 1.35,
                                    ),
                                  ),
                                  const SizedBox(height: 12),
                                  SizedBox(
                                    width: double.infinity,
                                    child: ElevatedButton.icon(
                                      onPressed: () {
                                        setState(() {
                                          _bypassMaintenanceForActiveMission =
                                              true;
                                          navIndex = 2;
                                        });
                                      },
                                      icon: const Icon(
                                        Icons.play_arrow_rounded,
                                        size: 20,
                                      ),
                                      label: const Text(
                                        'Continuer mon intervention',
                                        style: TextStyle(
                                          fontWeight: FontWeight.w800,
                                          fontSize: 13.5,
                                        ),
                                      ),
                                      style: ElevatedButton.styleFrom(
                                        backgroundColor:
                                            const Color(0xFF059669),
                                        foregroundColor: Colors.white,
                                        padding: const EdgeInsets.symmetric(
                                          vertical: 12,
                                        ),
                                        shape: RoundedRectangleBorder(
                                          borderRadius:
                                              BorderRadius.circular(12),
                                        ),
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            )
                          else
                            Container(
                              width: double.infinity,
                              padding: const EdgeInsets.all(12),
                              decoration: BoxDecoration(
                                color: boxBg,
                                borderRadius: BorderRadius.circular(12),
                                border: Border.all(color: cardBorder),
                              ),
                              child: Text(
                                'Aucune intervention en cours sur votre compte. Les nouvelles reservations reprendront des la fin de la maintenance.',
                                textAlign: TextAlign.center,
                                style: TextStyle(
                                  color: bodyColor,
                                  fontSize: 12,
                                  height: 1.4,
                                ),
                              ),
                            ),
                          if (remoteCfg.supportPhone.isNotEmpty) ...[
                            const SizedBox(height: 14),
                            Row(
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                Icon(
                                  Icons.support_agent_rounded,
                                  size: 16,
                                  color: isDark
                                      ? const Color(0xFF4CC9F0)
                                      : const Color(0xFF0284C7),
                                ),
                                const SizedBox(width: 6),
                                Text(
                                  'Support : ${remoteCfg.supportPhone}',
                                  style: TextStyle(
                                    color: isDark
                                        ? const Color(0xFFBAE6FD)
                                        : BabifixDesign.navy,
                                    fontWeight: FontWeight.w700,
                                    fontSize: 13,
                                  ),
                                ),
                              ],
                            ),
                          ],
                          const SizedBox(height: 18),
                          BabifixButton(
                            label: "Actualiser le statut",
                            loadingLabel: "Verification...",
                            isLoading: _checkingMaintenanceStatus,
                            icon: Icons.refresh_rounded,
                            onPressed: _checkingMaintenanceStatus
                                ? null
                                : () async {
                                    setState(() => _checkingMaintenanceStatus = true);
                                    try {
                                      final ok = await BabifixRemoteConfig.instance.refresh();
                                      if (!mounted) return;
                                      if (!ok) {
                                        showBabifixToast(
                                          context,
                                          type: BabifixToastType.error,
                                          message: 'Impossible de joindre le serveur pour le moment.',
                                        );
                                        return;
                                      }
                                      if (BabifixRemoteConfig.instance.current.maintenance) {
                                        await _refreshActiveInterventionsForMaintenance();
                                        if (!mounted) return;
                                        showBabifixToast(
                                          context,
                                          type: BabifixToastType.info,
                                          message: 'Maintenance toujours en cours. Merci de votre patience.',
                                        );
                                      } else {
                                        showBabifixToast(
                                          context,
                                          type: BabifixToastType.success,
                                          message: 'Service retabli ! Bienvenue sur BABIFIX.',
                                        );
                                      }
                                    } finally {
                                      if (mounted) {
                                        setState(() => _checkingMaintenanceStatus = false);
                                      }
                                    }
                                  },
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ),
          );
        }

        final showPreBanner = !remoteCfg.maintenance &&
            remoteCfg.maintenanceScheduledAt.isNotEmpty &&
            !_dismissScheduledNotice;
        final showBypassBanner = remoteCfg.maintenance && canBypass;
        final shell = _buildShellScaffold(context);
        if (!showPreBanner && !showBypassBanner) {
          return shell;
        }
        return Column(
          children: [
            Material(
              color: showBypassBanner
                  ? const Color(0xFF0E3B2E)
                  : const Color(0xFF9A3412),
              child: SafeArea(
                bottom: false,
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 12,
                    vertical: 7,
                  ),
                  child: Row(
                    children: [
                      Icon(
                        showBypassBanner
                            ? Icons.shield_rounded
                            : Icons.schedule_rounded,
                        size: 16,
                        color: const Color(0xFFE7C463),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          showBypassBanner
                              ? 'Maintenance active · Acces continuite pour votre mission en cours'
                              : 'Maintenance prevue a ${remoteCfg.maintenanceScheduledAt}${remoteCfg.maintenanceEndAt.isNotEmpty ? ' (fin ${remoteCfg.maintenanceEndAt})' : ''}${remoteCfg.maintenanceMessage.isNotEmpty ? ' · ${remoteCfg.maintenanceMessage}' : ''}',
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 11.5,
                            fontWeight: FontWeight.w700,
                          ),
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      const SizedBox(width: 6),
                      GestureDetector(
                        onTap: () {
                          setState(() {
                            if (showBypassBanner) {
                              _bypassMaintenanceForActiveMission = false;
                            } else {
                              _dismissScheduledNotice = true;
                            }
                          });
                        },
                        child: const Icon(
                          Icons.close_rounded,
                          size: 16,
                          color: Colors.white70,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
            Expanded(child: shell),
          ],
        );
      },
    );
  }

  Widget _buildShellScaffold(BuildContext context) {
    final activeTab = categoryTabs.isEmpty
        ? null
        : categoryTabs[categoryIndex.clamp(0, categoryTabs.length - 1)];
    final activeKey = activeTab?.filterKey ?? 'TOUS';
    final activeLabel = (activeTab?.label ?? '').trim().toLowerCase();
    final visibleServices = activeKey == 'TOUS'
        ? services
        : services.where((s) {
            // Match principal : même clé de catégorie.
            if (babifixCategoryFilterKey(s.category) == activeKey) return true;
            // Repli TOLÉRANT (données incohérentes : catégorie du presta ≠ libellé
            // exact de l'onglet) → on compare aussi les libellés en souple.
            final sc = s.category.trim().toLowerCase();
            if (sc.isEmpty || activeLabel.isEmpty) return false;
            return sc == activeLabel ||
                sc.contains(activeLabel) ||
                activeLabel.contains(sc);
          }).toList();
    return Scaffold(
      extendBody: true,
      body: PopScope(
        canPop: false,
        onPopInvokedWithResult: (bool didPop, _) {
          if (didPop) return;
          // Si on n'est pas sur l'onglet Accueil → y revenir (ne PAS quitter).
          if (navIndex != 0) {
            setState(() => navIndex = 0);
            return;
          }
          // Sur l'Accueil → double appui en moins de 2 s pour quitter.
          final now = DateTime.now();
          if (_lastBackPress != null &&
              now.difference(_lastBackPress!) < const Duration(seconds: 2)) {
            SystemNavigator.pop();
          } else {
            _lastBackPress = now;
            showBabifixToast(
              context,
              message: 'Appuyez une seconde fois pour quitter',
              type: BabifixToastType.info,
              title: 'Quitter',
              duration: const Duration(seconds: 2),
            );
          }
        },
        child: Container(
        decoration: BoxDecoration(
          gradient: _isWhite
              ? BabifixDesign.pageGradientWhite
              : (_isLight
                  ? BabifixDesign.pageGradientLight
                  : BabifixDesign.pageGradientDark),
        ),
        child: navIndex == 0
            ? _buildNews()
            : navIndex == 1
            ? _buildServices(visibleServices)
            : navIndex == 2
            ? _buildActualites()
            : navIndex == 3
            ? _buildReservations()
            : _buildProfile(),
        ),
      ),
      bottomNavigationBar: SafeArea(
        minimum: const EdgeInsets.fromLTRB(14, 0, 14, 10),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 6),
          decoration: BoxDecoration(
            color: BabifixDesign.elevatedSurfaceOf(context),
            borderRadius: BorderRadius.circular(24),
            border: Border.all(
              color: BabifixDesign.borderOf(context),
              width: 1,
            ),
            boxShadow: _isLight
                ? const [
                    BoxShadow(
                      color: Color(0x0F0F172A),
                      blurRadius: 16,
                      offset: Offset(0, 6),
                    ),
                  ]
                : const [
                    BoxShadow(
                      color: Color(0x40000000),
                      blurRadius: 18,
                      offset: Offset(0, 6),
                    ),
                  ],
          ),
          child: Row(
            children: [
              _buildFloatingNavItem(
                index: 0,
                icon: Icons.home_rounded,
                label: 'Accueil',
              ),
              _buildFloatingNavItem(
                index: 1,
                icon: Icons.home_repair_service,
                label: 'Services',
              ),
              _buildFloatingNavItem(
                index: 2,
                icon: Icons.newspaper_rounded,
                label: 'Actus',
              ),
              Expanded(
                child: ValueListenableBuilder<List<BabifixInAppNotif>>(
                  valueListenable: _clientInAppNotifs,
                  builder: (context, notifs, _) {
                    final actionable = reservations
                        .where((r) =>
                            r.canAcceptDevis ||
                            r.canPayDeposit ||
                            r.canConfirmService ||
                            r.canPayRemainder ||
                            r.canPayCaution ||
                            r.canPay)
                        .length;
                    final unreadRdv = notifs
                        .where((n) =>
                            !n.read &&
                            (n.category == 'demande' ||
                                n.category == 'paiement' ||
                                n.category == 'litige' ||
                                n.actionRoute == 'reservations' ||
                                n.actionRoute == 'paiements'))
                        .length;
                    final totalBadge =
                        actionable > unreadRdv ? actionable : unreadRdv;
                    return _buildFloatingNavItemInner(
                      index: 3,
                      icon: Icons.calendar_month,
                      label: 'Rendez-vous',
                      badgeCount: totalBadge,
                    );
                  },
                ),
              ),
              _buildFloatingNavItem(
                index: 4,
                icon: Icons.person,
                label: 'Profil',
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _topPill({
    required Widget icon,
    required String tooltip,
    required VoidCallback onTap,
    int badge = 0,
  }) {
    final bg = _isLight ? const Color(0xFFF1F5F9) : const Color(0xFF13294B);
    final border =
        _isLight ? const Color(0xFFE2E8F0) : const Color(0xFF1E3A63);
    return Padding(
      padding: const EdgeInsets.only(left: 6),
      child: Stack(
        clipBehavior: Clip.none,
        children: [
          Tooltip(
            message: tooltip,
            child: InkWell(
              onTap: onTap,
              borderRadius: BorderRadius.circular(11),
              child: Container(
                width: 36,
                height: 36,
                decoration: BoxDecoration(
                  color: bg,
                  borderRadius: BorderRadius.circular(11),
                  border: Border.all(color: border),
                ),
                alignment: Alignment.center,
                child: icon,
              ),
            ),
          ),
          if (badge > 0)
            Positioned(
              right: -3,
              top: -4,
              child: IgnorePointer(
                child: Container(
                  padding:
                      const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
                  constraints:
                      const BoxConstraints(minWidth: 16, minHeight: 16),
                  decoration: BoxDecoration(
                    color: const Color(0xFFDC2626),
                    borderRadius: BorderRadius.circular(99),
                    border: Border.all(color: Colors.white, width: 1.2),
                  ),
                  child: Text(
                    badge > 99 ? '99+' : '$badge',
                    textAlign: TextAlign.center,
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 9,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }

  Widget _buildTopBar(String title, {bool showHelp = true}) {
    final width = MediaQuery.sizeOf(context).width;
    final titleSize = width < 360
        ? 22.0
        : width < 430
        ? 24.0
        : 25.0;
    final iconColor = _isLight ? BabifixDesign.navy : Colors.white;
    return Container(
      decoration: BoxDecoration(
        border: Border(
          bottom: BorderSide(
            color: _isLight ? const Color(0xFFE2E8F0) : const Color(0x1AFFFFFF),
          ),
        ),
      ),
      child: SafeArea(
        bottom: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 8, 12, 10),
          child: Row(
            children: [
              Container(
                width: 40,
                height: 40,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  border: Border.all(
                    color: BabifixDesign.borderOf(context),
                    width: 1,
                  ),
                  image: const DecorationImage(
                    image: AssetImage(_logoAsset),
                    fit: BoxFit.cover,
                  ),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: titleSize,
                    fontWeight: FontWeight.w800,
                    letterSpacing: -0.5,
                    color: _textPrimary,
                    height: 1.1,
                  ),
                ),
              ),
              if (showHelp)
                _topPill(
                  tooltip: 'Aide & Support',
                  onTap: _showHelpSheet,
                  icon: Icon(Icons.help_outline_rounded, size: 19, color: iconColor),
                ),
              ValueListenableBuilder<List<BabifixInAppNotif>>(
                valueListenable: _clientInAppNotifs,
                builder: (context, _, __) {
                  final unread = countUnreadInApp(
                    _clientInAppNotifs,
                    BabifixNotifAudience.client,
                  );
                  return _topPill(
                    tooltip: 'Notifications',
                    badge: unread,
                    onTap: () {
                      Navigator.of(context)
                          .push<void>(
                            MaterialPageRoute(
                              builder: (_) => NotificationsScreen(
                                inAppHub: _clientInAppNotifs,
                                onNavigateRoute: (r) => _applyClientNotifRoute(r),
                              ),
                            ),
                          )
                          .then((_) => _syncClientServerNotifications());
                    },
                    icon: Icon(
                      Icons.notifications_outlined,
                      size: 19,
                      color: iconColor,
                    ),
                  );
                },
              ),
              _topPill(
                tooltip: 'Messages',
                badge: _unreadChatTotal,
                onTap: _openMessages,
                icon: const Icon(
                  Icons.chat_bubble_outline_rounded,
                  size: 19,
                  color: Color(0xFF0284C7),
                ),
              ),
              PopupMenuButton<String>(
                tooltip: 'Plus',
                offset: const Offset(0, 44),
                icon: Container(
                  width: 36,
                  height: 36,
                  decoration: BoxDecoration(
                    color: _isLight
                        ? const Color(0xFFF1F5F9)
                        : const Color(0xFF13294B),
                    borderRadius: BorderRadius.circular(11),
                    border: Border.all(
                      color: _isLight
                          ? const Color(0xFFE2E8F0)
                          : const Color(0xFF1E3A63),
                    ),
                  ),
                  child: Icon(
                    Icons.more_horiz_rounded,
                    size: 19,
                    color: iconColor,
                  ),
                ),
                onSelected: (value) async {
                  switch (value) {
                    case 'help':
                      _showHelpSheet();
                      break;
                    case 'support':
                      _contactAdminMail();
                      break;
                    case 'settings':
                      setState(() => navIndex = 4);
                      break;
                    case 'about':
                      _showAboutDialog();
                      break;
                    case 'logout':
                      await _confirmLogout();
                      break;
                  }
                },
                itemBuilder: (context) => [
                  PopupMenuItem(
                    value: 'settings',
                    child: Row(
                      children: [
                        Icon(Icons.settings_rounded, size: 20, color: iconColor),
                        const SizedBox(width: 12),
                        const Text('Paramètres'),
                      ],
                    ),
                  ),
                  if (showHelp)
                    PopupMenuItem(
                      value: 'help',
                      child: Row(
                        children: [
                          Icon(Icons.help_outline_rounded, size: 20, color: iconColor),
                          const SizedBox(width: 12),
                          const Text('Aide'),
                        ],
                      ),
                    ),
                  if (contactAdminEmail.isNotEmpty)
                    PopupMenuItem(
                      value: 'support',
                      child: Row(
                        children: [
                          Icon(Icons.support_agent_rounded, size: 20, color: iconColor),
                          const SizedBox(width: 12),
                          const Text("Contacter l'admin"),
                        ],
                      ),
                    ),
                  PopupMenuItem(
                    value: 'about',
                    child: Row(
                      children: [
                        Icon(Icons.info_outline_rounded, size: 20, color: iconColor),
                        const SizedBox(width: 12),
                        const Text('À propos de BABIFIX'),
                      ],
                    ),
                  ),
                  if (authToken != null) const PopupMenuDivider(),
                  if (authToken != null)
                    PopupMenuItem(
                      value: 'logout',
                      child: Row(
                        children: [
                          const Icon(Icons.logout_rounded,
                              size: 20, color: Color(0xFFEF4444)),
                          const SizedBox(width: 12),
                          const Text('Se déconnecter',
                              style: TextStyle(color: Color(0xFFEF4444))),
                        ],
                      ),
                    ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  void _showAboutDialog() {
    showAboutDialog(
      context: context,
      applicationName: 'BABIFIX',
      applicationVersion: 'v1.0.0',
      applicationIcon: Container(
        width: 56,
        height: 56,
        decoration: BoxDecoration(
          gradient: LinearGradient(
            colors: [BabifixDesign.darkNavy, BabifixDesign.cyan],
          ),
          borderRadius: BorderRadius.circular(14),
        ),
        child: const Icon(Icons.home_work_rounded, color: Colors.white, size: 32),
      ),
      applicationLegalese: '© 2026 BABIFIX SARL : Plateforme de services à '
          "domicile en Côte d'Ivoire.\nTous droits réservés.",
      children: const [
        SizedBox(height: 16),
        Text(
          "BABIFIX met en relation les clients avec des artisans qualifiés "
          "et vérifiés pour tout type de prestation à domicile : plomberie, "
          "électricité, peinture, ménage et bien plus.\n\n"
          "Paiement sécurisé en Mobile Money, géolocalisation des prestataires "
          "et garantie BABIFIX sur chaque intervention.",
          style: TextStyle(fontSize: 13, height: 1.4),
        ),
        SizedBox(height: 12),
        Text('contact@babifix.ci  •  www.babifix.ci',
            style: TextStyle(fontSize: 12, color: Color(0xFF64748B))),
      ],
    );
  }

  Future<void> _confirmLogout() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        icon: Icon(Icons.logout_rounded,
            color: const Color(0xFFEF4444), size: 32),
        title: const Text('Se déconnecter ?',
            style: TextStyle(fontWeight: FontWeight.w800)),
        content: const Text(
          'Vous devrez vous reconnecter avec vos identifiants pour accéder à '
          'votre profil et à vos réservations.',
          style: TextStyle(fontSize: 13),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Annuler'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: const Color(0xFFEF4444),
            ),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Se déconnecter'),
          ),
        ],
      ),
    );
    if (ok == true) await _logout();
  }

  void _showHelpSheet() {
    showModalBottomSheet<void>(
      context: context,
      backgroundColor: _isLight ? Colors.white : BabifixDesign.navySurface,
      isScrollControlled: true,
      showDragHandle: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => DraggableScrollableSheet(
        expand: false,
        initialChildSize: 0.58,
        maxChildSize: 0.92,
        minChildSize: 0.35,
        builder: (_, scrollCtrl) => ListView(
          controller: scrollCtrl,
          padding: const EdgeInsets.fromLTRB(20, 4, 20, 28),
          children: [
            Row(
              children: [
                Container(
                  width: 40,
                  height: 40,
                  decoration: BoxDecoration(
                    color: BabifixDesign.cyan.withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: const Icon(
                    Icons.help_outline_rounded,
                    color: Color(0xFF0284C7),
                    size: 22,
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Aide BABIFIX',
                        style: TextStyle(
                          fontSize: 20,
                          fontWeight: FontWeight.w800,
                          color: _textPrimary,
                        ),
                      ),
                      Text(
                        'Comment utiliser l\'application client',
                        style: TextStyle(color: _textSecondary, fontSize: 13),
                      ),
                    ],
                  ),
                ),
              ],
            ),
            const SizedBox(height: 18),
            _HelpRow(
              icon: Icons.home_repair_service_rounded,
              title: 'Réserver un artisan',
              body:
                  'Onglet Services : choisissez un métier ou artisan, puis Réserver pour recevoir un devis sur mesure.',
            ),
            _HelpRow(
              icon: Icons.calendar_month_rounded,
              title: 'Suivre vos interventions',
              body:
                  'Onglet Rendez-vous : suivez le devis, le paiement Mobile Money sous séquestre et validez la fin des travaux.',
            ),
            _HelpRow(
              icon: Icons.chat_bubble_outline_rounded,
              title: 'Messages unifiés',
              body:
                  'Toutes vos prestations avec le même artisan restent regroupées dans un seul fil de discussion.',
            ),
            _HelpRow(
              icon: Icons.palette_outlined,
              title: 'Apparence & coordonnées',
              body:
                  'Profil -> Thème : Blanc par défaut, Clair ou Bleu BABIFIX, plus vos adresses d\'intervention.',
            ),
            const SizedBox(height: 14),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: () {
                      Navigator.pop(ctx);
                      _contactAdminMail();
                    },
                    icon: const Icon(Icons.support_agent_rounded, size: 18),
                    label: const Text('Contacter l\'admin'),
                    style: OutlinedButton.styleFrom(
                      padding: const EdgeInsets.symmetric(vertical: 13),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: FilledButton.icon(
                    onPressed: () {
                      Navigator.pop(ctx);
                      setState(() => navIndex = 1);
                    },
                    style: FilledButton.styleFrom(
                      backgroundColor: BabifixDesign.ciOrange,
                      foregroundColor: Colors.white,
                      padding: const EdgeInsets.symmetric(vertical: 13),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                    ),
                    icon: const Icon(Icons.shopping_bag_outlined, size: 18),
                    label: const Text('Voir services'),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  /// Accueil : barre superieure fixe protegee par SafeArea puis scroll vertical.
  Widget _buildNews() {
    return Column(
      children: [
        _buildTopBar('Accueil'),
        Expanded(
          child: RefreshIndicator(
            onRefresh: _loadRemoteData,
            child: SingleChildScrollView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.only(bottom: 120),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  _buildHomeHero(),
            if (services.isNotEmpty || recentProviders.isNotEmpty)
              _buildEmergencyExpressSection(),
            const SizedBox(height: 4),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 4),
              child: SingleChildScrollView(
                primary: false,
                scrollDirection: Axis.horizontal,
                child: Row(
                  children: [
                    // Raccourci découverte : carte interactive des prestataires
                    // à proximité (rayon adaptatif + radar pulsant animé).
                    _HomeQuickChip(
                      icon: Icons.map_outlined,
                      label: 'Carte',
                      isLight: _isLight,
                      onTap: () => Navigator.of(context).push<void>(
                        MaterialPageRoute(
                          builder: (_) => const ProvidersMapScreen(),
                        ),
                      ),
                    ),
                    const SizedBox(width: 10),
                    _HomeQuickChip(
                      icon: Icons.calendar_month_rounded,
                      label: 'Mes RDV',
                      isLight: _isLight,
                      onTap: () => setState(() => navIndex = 3),
                    ),
                    const SizedBox(width: 10),
                    _HomeQuickChip(
                      icon: Icons.newspaper_rounded,
                      label: 'Actus',
                      isLight: _isLight,
                      onTap: () => setState(() => navIndex = 2),
                    ),
                    const SizedBox(width: 10),
                    _HomeQuickChip(
                      icon: Icons.chat_bubble_outline_rounded,
                      label: 'Messages',
                      isLight: _isLight,
                      onTap: _openMessages,
                    ),
                  ],
                ),
              ),
            ),
            if (recentProviders.isNotEmpty) ...[
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
                child: Row(
                  children: [
                    Container(
                      width: 4,
                      height: 22,
                      decoration: BoxDecoration(
                        color: const Color(0xFFD97706),
                        borderRadius: BorderRadius.circular(4),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            recentProviders.any((p) =>
                                    p.distanceKm != null && p.distanceKm! <= 8.0)
                                ? "Artisans proches & Recommandés"
                                : "Prestataires d'Élite & Recommandés",
                            style: TextStyle(
                              fontSize: 17,
                              fontWeight: FontWeight.w800,
                              color: _textPrimary,
                              letterSpacing: -0.4,
                            ),
                          ),
                          const SizedBox(height: 2),
                          Text(
                            recentProviders.any((p) =>
                                    p.distanceKm != null && p.distanceKm! <= 8.0)
                                ? 'Intervenants disponibles autour de vous, classés par note ★ et distance'
                                : 'Classés par abonnement Pro, note ★ et zone d\'intervention',
                            style: TextStyle(
                              fontSize: 11.5,
                              fontWeight: FontWeight.w600,
                              color: _textSecondary,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
              if (_radiusAdaptive && _radiusUsedKm != null)
                _RadiusBanner(radiusKm: _radiusUsedKm!),
              SizedBox(
                height: 162,
                child: ListView.builder(
                  scrollDirection: Axis.horizontal,
                  padding: const EdgeInsets.fromLTRB(16, 2, 12, 8),
                  itemCount: recentProviders.length,
                  itemBuilder: (context, i) {
                    final p = recentProviders[i];
                    final img = babifixResolveMediaUrl(p.imageUrl);
                    final tierStyle = BabifixTierVisual.fromTier(
                      tier: p.premiumTier,
                      isLight: _isLight,
                      disponible: p.disponible,
                    );
                    final words = p.nom.trim().split(RegExp(r'\s+'));
                    final initials = words.length >= 2
                        ? '${words[0][0]}${words[1][0]}'.toUpperCase()
                        : (p.nom.isNotEmpty ? p.nom[0].toUpperCase() : '?');
                    return Container(
                      width: 248,
                      margin: const EdgeInsets.only(right: 12),
                      decoration: BoxDecoration(
                        borderRadius: BorderRadius.circular(18),
                        boxShadow: [
                          BoxShadow(
                            color: _isLight
                                ? const Color(0x0D0B1B34)
                                : const Color(0x28000000),
                            blurRadius: 14,
                            offset: const Offset(0, 5),
                          ),
                        ],
                      ),
                      child: Opacity(
                        opacity: p.disponible ? 1.0 : 0.60,
                        child: Material(
                          color: tierStyle.headerTint ?? _cardBg,
                          borderRadius: BorderRadius.circular(18),
                          clipBehavior: Clip.antiAlias,
                          child: InkWell(
                            onTap: () {
                              if (p.id > 0) {
                                Navigator.of(context).push<void>(
                                  MaterialPageRoute(
                                    builder: (_) => ProviderProfilePremiumScreen(
                                      providerId: p.id,
                                      onStartReservation: (service) async {
                                        if (_blockNewReservationIfMaintenance()) {
                                          return false;
                                        }
                                        final result =
                                            await Navigator.of(
                                              context,
                                            ).push<Map<String, dynamic>?>(
                                              MaterialPageRoute(
                                                builder: (_) => BookingFlowScreen(
                                                  serviceTitle: service.title,
                                                  servicePrice: service.price,
                                                  providerId: p.id,
                                                  onConfirm: (data) async {
                                                    final created =
                                                        await _createReservation(
                                                          service,
                                                          flowData: data,
                                                        );
                                                    if (created && mounted) {
                                                      setState(
                                                        () => navIndex = 3,
                                                      );
                                                    }
                                                    return created
                                                        ? {'ok': true}
                                                        : {'ok': false};
                                                  },
                                                ),
                                              ),
                                            );
                                        return result?['ok'] == true;
                                      },
                                    ),
                                  ),
                                );
                              } else {
                                setState(() {
                                  navIndex = 1;
                                  categoryIndex = 0;
                                });
                              }
                            },
                            child: Container(
                              padding: const EdgeInsets.all(13),
                              decoration: BoxDecoration(
                                borderRadius: BorderRadius.circular(18),
                                border: Border.all(
                                  color: tierStyle.borderColor,
                                  width: tierStyle.borderWidth,
                                ),
                              ),
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                                children: [
                                  Row(
                                    children: [
                                      Hero(
                                        tag: 'babifix-recent-${p.id}',
                                        child: Container(
                                          width: 48,
                                          height: 48,
                                          decoration: BoxDecoration(
                                            borderRadius: BorderRadius.circular(14),
                                            color: _isLight
                                                ? const Color(0xFFE0F2FE)
                                                : const Color(0xFF13294B),
                                            border: Border.all(
                                              color: BabifixDesign.cyan.withValues(alpha: 0.35),
                                            ),
                                          ),
                                          clipBehavior: Clip.antiAlias,
                                          child: img.isNotEmpty
                                              ? (img.startsWith('assets/')
                                                  ? Image.asset(img, fit: BoxFit.cover)
                                                  : Image.network(
                                                      img,
                                                      fit: BoxFit.cover,
                                                      errorBuilder: (_, __, ___) => Center(
                                                        child: Text(
                                                          initials,
                                                          style: TextStyle(
                                                            color: _isLight
                                                                ? BabifixDesign.navy
                                                                : Colors.white,
                                                            fontWeight: FontWeight.w800,
                                                            fontSize: 16,
                                                          ),
                                                        ),
                                                      ),
                                                    ))
                                              : Center(
                                                  child: Text(
                                                    initials,
                                                    style: TextStyle(
                                                      color: _isLight
                                                          ? BabifixDesign.navy
                                                          : Colors.white,
                                                      fontWeight: FontWeight.w800,
                                                      fontSize: 16,
                                                    ),
                                                  ),
                                                ),
                                        ),
                                      ),
                                      const SizedBox(width: 10),
                                      Expanded(
                                        child: Column(
                                          crossAxisAlignment: CrossAxisAlignment.start,
                                          children: [
                                            Row(
                                              children: [
                                                Expanded(
                                                  child: Text(
                                                    p.nom,
                                                    maxLines: 1,
                                                    overflow: TextOverflow.ellipsis,
                                                    style: TextStyle(
                                                      fontWeight: FontWeight.w800,
                                                      fontSize: 14.5,
                                                      color: _textPrimary,
                                                      letterSpacing: -0.2,
                                                    ),
                                                  ),
                                                ),
                                                if (p.isCertified) ...[
                                                  const SizedBox(width: 4),
                                                  const Icon(
                                                    Icons.verified_user_rounded,
                                                    size: 14,
                                                    color: Color(0xFF16A34A),
                                                  ),
                                                ],
                                              ],
                                            ),
                                            const SizedBox(height: 2),
                                            Text(
                                              p.specialite,
                                              maxLines: 1,
                                              overflow: TextOverflow.ellipsis,
                                              style: TextStyle(
                                                fontSize: 11.5,
                                                fontWeight: FontWeight.w700,
                                                color: _isLight
                                                    ? const Color(0xFF0284C7)
                                                    : BabifixDesign.cyan,
                                              ),
                                            ),
                                          ],
                                        ),
                                      ),
                                    ],
                                  ),
                                  Row(
                                    children: [
                                      const Icon(
                                        Icons.star_rounded,
                                        size: 14,
                                        color: Color(0xFFF59E0B),
                                      ),
                                      const SizedBox(width: 3),
                                      Text(
                                        p.ratingCount > 0
                                            ? '${p.averageRating.toStringAsFixed(1)} (${p.ratingCount})'
                                            : 'Certifié',
                                        style: TextStyle(
                                          fontSize: 11.5,
                                          fontWeight: FontWeight.w800,
                                          color: _textPrimary,
                                        ),
                                      ),
                                      const SizedBox(width: 8),
                                      Icon(
                                        Icons.location_on_outlined,
                                        size: 12,
                                        color: _textSecondary,
                                      ),
                                      const SizedBox(width: 2),
                                      Expanded(
                                        child: Text(
                                          p.ville,
                                          maxLines: 1,
                                          overflow: TextOverflow.ellipsis,
                                          style: TextStyle(
                                            fontSize: 11,
                                            color: _textSecondary,
                                          ),
                                        ),
                                      ),
                                      if (p.distanceKm != null)
                                        BabifixDistanceChip(
                                          distanceKm: p.distanceKm!,
                                          compact: true,
                                        ),
                                    ],
                                  ),
                                  Row(
                                    children: [
                                      Container(
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 7,
                                          vertical: 3,
                                        ),
                                        decoration: BoxDecoration(
                                          color: (p.disponible
                                                  ? const Color(0xFF16A34A)
                                                  : const Color(0xFFD97706))
                                              .withValues(alpha: 0.12),
                                          borderRadius: BorderRadius.circular(8),
                                        ),
                                        child: Text(
                                          p.disponible ? 'Disponible' : 'Occupé',
                                          style: TextStyle(
                                            fontSize: 10,
                                            fontWeight: FontWeight.w800,
                                            color: p.disponible
                                                ? const Color(0xFF16A34A)
                                                : const Color(0xFFB45309),
                                          ),
                                        ),
                                      ),
                                      const SizedBox(width: 6),
                                      Flexible(
                                        child: BabifixTierBadge(
                                          tier: p.premiumTier,
                                          customLabel: p.premiumBadge,
                                          isLight: _isLight,
                                          compact: true,
                                        ),
                                      ),
                                      const Spacer(),
                                      Icon(
                                        Icons.arrow_forward_rounded,
                                        size: 15,
                                        color: _textSecondary,
                                      ),
                                    ],
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ),
                      ),
                    );
                  },
                ),
              ),
            ],
            // ── CTA vers l'onglet Services ──────────────────────────────
            Container(
              margin: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              child: GestureDetector(
                onTap: () => setState(() {
                  navIndex = 1;
                  categoryIndex = 0;
                }),
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    gradient: LinearGradient(
                      colors: [BabifixDesign.ciBlue, BabifixDesign.cyan],
                    ),
                    borderRadius: BorderRadius.circular(18),
                    boxShadow: [
                      BoxShadow(
                        color: BabifixDesign.cyan.withValues(alpha: 0.25),
                        blurRadius: 16,
                        offset: const Offset(0, 6),
                      ),
                    ],
                  ),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 20,
                      vertical: 16,
                    ),
                    child: Row(
                      children: [
                        const Icon(
                          Icons.home_repair_service,
                          color: Colors.white,
                          size: 24,
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              const Text(
                                'Explorer les services',
                                style: TextStyle(
                                  color: Colors.white,
                                  fontWeight: FontWeight.w700,
                                  fontSize: 16,
                                ),
                              ),
                              Text(
                                '${categoryTabs.length > 1 ? categoryTabs.length - 1 : ''} categories disponibles',
                                style: const TextStyle(
                                  color: Colors.white70,
                                  fontSize: 13,
                                ),
                              ),
                            ],
                          ),
                        ),
                        const Icon(
                          Icons.arrow_forward_ios_rounded,
                          color: Colors.white70,
                          size: 16,
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
            _buildHowItWorksSection(),
            _buildTrustPaymentStrip(),
            const SizedBox(height: 8),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 10),
              child: Align(
                alignment: Alignment.centerLeft,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'À la une',
                      style: TextStyle(
                        fontSize: 22,
                        fontWeight: FontWeight.w800,
                        color: _textPrimary,
                        letterSpacing: -0.5,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      'Offres, actus et nouveautes BABIFIX',
                      style: TextStyle(
                        fontSize: 13,
                        height: 1.35,
                        color: _textSecondary,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                  ],
                ),
              ),
            ),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 16),
                child: Column(
                  children: [
                    for (int index = 0; index < actualites.length; index++)
                      _buildFeaturedNewsCard(index),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    ),
  ],
);
  }

  void _triggerEmergencyCategory(String categoryQuery) {
    setState(() {
      _searchCtrl.text = categoryQuery;
      _searchQuery = categoryQuery.toLowerCase();
      navIndex = 1;
    });
  }

  // ── ACCUEIL : Dépannage Express (ruban compact) ─────────────────────────
  Widget _buildEmergencyExpressSection() {
    final emergencies = [
      (
        'Plomberie',
        Icons.water_drop_rounded,
        const Color(0xFF0284C7),
        'plomberie',
      ),
      (
        'Électricité',
        Icons.bolt_rounded,
        const Color(0xFFD97706),
        'electricite',
      ),
      (
        'Serrurerie',
        Icons.vpn_key_rounded,
        const Color(0xFFE87722),
        'serrurerie',
      ),
      (
        'Climatisation',
        Icons.ac_unit_rounded,
        const Color(0xFF0EA5E9),
        'climatisation',
      ),
    ];

    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.flash_on_rounded, size: 15, color: Color(0xFFDC2626)),
              const SizedBox(width: 5),
              Text(
                'Urgences Express',
                style: TextStyle(
                  fontSize: 13.5,
                  fontWeight: FontWeight.w800,
                  color: _textPrimary,
                ),
              ),
              const SizedBox(width: 8),
              Flexible(
                child: Text(
                  '· Intervention rapide',
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 11.5,
                    fontWeight: FontWeight.w600,
                    color: _textSecondary,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              children: emergencies.map((item) {
                final (label, icon, col, query) = item;
                return Padding(
                  padding: const EdgeInsets.only(right: 8),
                  child: InkWell(
                    onTap: () => _triggerEmergencyCategory(query),
                    borderRadius: BorderRadius.circular(12),
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 12,
                        vertical: 8,
                      ),
                      decoration: BoxDecoration(
                        color: _cardBg,
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(
                          color: _isLight
                              ? const Color(0xFFE2E8F0)
                              : const Color(0xFF1E3A63),
                        ),
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Container(
                            width: 24,
                            height: 24,
                            decoration: BoxDecoration(
                              color: col.withValues(alpha: 0.14),
                              borderRadius: BorderRadius.circular(7),
                            ),
                            child: Icon(icon, color: col, size: 14),
                          ),
                          const SizedBox(width: 7),
                          Text(
                            label,
                            style: TextStyle(
                              fontSize: 12.5,
                              fontWeight: FontWeight.w700,
                              color: _textPrimary,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                );
              }).toList(),
            ),
          ),
        ],
      ),
    );
  }

  // ── ACCUEIL : Hero banner personnalise ───────────────────────────────────
  Widget _buildHomeHero() {
    final firstName = profileName.split(' ').first;
    final greet = (firstName.isEmpty || firstName == 'Invite')
        ? 'Bienvenue sur BABIFIX'
        : 'Bonjour, $firstName !';
    final heroLight = _isLight;
    final heroTitleColor = heroLight ? BabifixDesign.navy : Colors.white;
    final heroSubColor = heroLight
        ? const Color(0xFF475569)
        : Colors.white.withValues(alpha: 0.72);
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
      child: Container(
        padding: const EdgeInsets.fromLTRB(20, 18, 20, 18),
        decoration: BoxDecoration(
          color: heroLight ? BabifixDesign.surfaceOf(context) : BabifixDesign.navySurface,
          borderRadius: BorderRadius.circular(20),
          border: Border.all(
            color: heroLight
                ? BabifixDesign.borderOf(context)
                : Colors.white.withValues(alpha: 0.12),
            width: 1.0,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // Badge localisation
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
              decoration: BoxDecoration(
                color: BabifixDesign.ciOrange.withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(20),
                border: Border.all(
                  color: BabifixDesign.ciOrange.withValues(alpha: 0.35),
                ),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(
                    Icons.location_on_rounded,
                    size: 12,
                    color: BabifixDesign.ciOrange,
                  ),
                  const SizedBox(width: 4),
                  Text(
                    'Côte d\'Ivoire',
                    style: TextStyle(
                      fontSize: 11,
                      fontWeight: FontWeight.w700,
                      color: BabifixDesign.ciOrange,
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 12),
            Text(
              greet,
              style: TextStyle(
                fontSize: 22,
                fontWeight: FontWeight.w900,
                color: heroTitleColor,
                letterSpacing: -0.4,
              ),
            ),
            const SizedBox(height: 4),
            Text(
              'Trouvez un artisan qualifié et vérifiable\nen quelques secondes.',
              style: TextStyle(
                fontSize: 13,
                color: heroSubColor,
                height: 1.45,
              ),
            ),
            const SizedBox(height: 16),
            // Barre de recherche vers onglet Services
            GestureDetector(
              onTap: _openUniversalSearchSheet,
              child: Container(
                padding: const EdgeInsets.symmetric(
                  horizontal: 14,
                  vertical: 12,
                ),
                decoration: BoxDecoration(
                  color: heroLight
                      ? const Color(0xFFF8FAFC)
                      : Colors.white.withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(14),
                  border: Border.all(
                    color: heroLight
                        ? BabifixDesign.borderOf(context)
                        : Colors.white.withValues(alpha: 0.16),
                  ),
                ),
                child: Row(
                  children: [
                    Icon(
                      Icons.search_rounded,
                      color: heroLight
                          ? const Color(0xFF475569)
                          : Colors.white.withValues(alpha: 0.7),
                      size: 20,
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        'Plombier, électricien, peintre...',
                        style: TextStyle(
                          color: heroLight
                              ? const Color(0xFF64748B)
                              : Colors.white.withValues(alpha: 0.65),
                          fontSize: 14,
                        ),
                      ),
                    ),
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 12,
                        vertical: 7,
                      ),
                      decoration: BoxDecoration(
                        color: BabifixDesign.ciOrange,
                        borderRadius: BorderRadius.circular(10),
                      ),
                      child: const Text(
                        'Chercher',
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                          color: Colors.white,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  // ── ACCUEIL : Comment ca marche (3 etapes) ───────────────────────────────
  Widget _buildHowItWorksSection() {
    const steps = [
      (Icons.search_rounded, 'Recherchez', '0xFF4CC9F0'),
      (Icons.calendar_today_rounded, 'Reservez', '0xFFE87722'),
      (Icons.verified_rounded, 'Profitez', '0xFF22C55E'),
    ];
    const stepColors = [
      Color(0xFF4CC9F0),
      Color(0xFFE87722),
      Color(0xFF22C55E),
    ];
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 8, 16, 4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 4,
                height: 20,
                decoration: BoxDecoration(
                  color: BabifixDesign.ciGreen,
                  borderRadius: BorderRadius.circular(4),
                ),
              ),
              const SizedBox(width: 10),
              Text(
                'Comment ca marche',
                style: TextStyle(
                  fontSize: 18,
                  fontWeight: FontWeight.w800,
                  color: _textPrimary,
                  letterSpacing: -0.4,
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: _cardBg,
              borderRadius: BorderRadius.circular(20),
              border: Border.all(
                color: _isLight
                    ? const Color(0x140F172A)
                    : const Color(0x12FFFFFF),
              ),
            ),
            child: Row(
              children: List.generate(5, (i) {
                if (i.isOdd) {
                  return Expanded(
                    child: Container(
                      height: 1,
                      margin: const EdgeInsets.only(bottom: 20),
                      color: _isLight
                          ? const Color(0xFFE2E8F0)
                          : const Color(0xFF374151),
                    ),
                  );
                }
                final idx = i ~/ 2;
                final c = stepColors[idx];
                final step = steps[idx];
                return Expanded(
                  flex: 2,
                  child: Column(
                    children: [
                      Container(
                        width: 54,
                        height: 54,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: c.withValues(alpha: 0.10),
                          border: Border.all(color: c.withValues(alpha: 0.25)),
                        ),
                        child: Stack(
                          alignment: Alignment.center,
                          children: [
                            Icon(step.$1, color: c, size: 26),
                            Positioned(
                              top: 0,
                              right: 0,
                              child: Container(
                                width: 17,
                                height: 17,
                                decoration: BoxDecoration(
                                  color: c,
                                  shape: BoxShape.circle,
                                ),
                                child: Center(
                                  child: Text(
                                    '${idx + 1}',
                                    style: const TextStyle(
                                      fontSize: 9,
                                      fontWeight: FontWeight.w900,
                                      color: Colors.white,
                                    ),
                                  ),
                                ),
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(height: 8),
                      Text(
                        step.$2,
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                          color: _textPrimary,
                        ),
                      ),
                    ],
                  ),
                );
              }),
            ),
          ),
        ],
      ),
    );
  }

  // ── ACCUEIL : Bande de confiance Mobile Money ────────────────────────────
  Widget _buildTrustPaymentStrip() {
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 8, 16, 4),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 13),
        decoration: BoxDecoration(
          color: _isLight
              ? const Color(0xFFF0FDF4)
              : const Color(0xFF052E16).withValues(alpha: 0.5),
          borderRadius: BorderRadius.circular(16),
          border: Border.all(
            color: _isLight
                ? const Color(0xFFBBF7D0)
                : BabifixDesign.ciGreen.withValues(alpha: 0.25),
          ),
        ),
        child: Row(
          children: [
            Icon(Icons.lock_rounded, size: 18, color: BabifixDesign.ciGreen),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                'Paiements 100 % securises en FCFA',
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w700,
                  color: _isLight
                      ? const Color(0xFF166534)
                      : BabifixDesign.ciGreen,
                ),
              ),
            ),
            const SizedBox(width: 8),
            const BabifixMobileMoneyLogoStrip(height: 20),
          ],
        ),
      ),
    );
  }

  Widget _buildFeaturedNewsCard(int index) {
    if (index >= actualites.length) return const SizedBox.shrink();
    final item = actualites[index];
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: GestureDetector(
        onTap: () => _openActualiteDetail(item),
        child: TweenAnimationBuilder<double>(
        duration: Duration(milliseconds: 320 + (index * 70)),
        tween: Tween(begin: 0, end: 1),
        curve: Curves.easeOutCubic,
        builder: (context, value, child) => Opacity(
          opacity: value,
          child: Transform.translate(
            offset: Offset(0, (1 - value) * 20),
            child: child,
          ),
        ),
        child: Container(
          decoration: BoxDecoration(
            color: _cardBg,
            borderRadius: BorderRadius.circular(24),
            border: Border.all(
              color: _isLight
                  ? const Color(0x140F172A)
                  : const Color(0x12FFFFFF),
            ),
            boxShadow: [
              BoxShadow(
                color: _isLight
                    ? const Color(0x140F172A)
                    : const Color(0x30000000),
                blurRadius: 18,
                offset: Offset(0, 10),
              ),
            ],
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              ClipRRect(
                borderRadius: const BorderRadius.vertical(
                  top: Radius.circular(24),
                ),
                child: SizedBox(
                  height: 168,
                  width: double.infinity,
                  child: Stack(
                    fit: StackFit.expand,
                    children: [
                      _buildMediaImage(
                        item.imageUrl,
                        fallbackIcon: Icons.campaign_rounded,
                      ),
                      DecoratedBox(
                        decoration: BoxDecoration(
                          gradient: LinearGradient(
                            begin: Alignment.topCenter,
                            end: Alignment.bottomCenter,
                            colors: [
                              Colors.black.withValues(alpha: 0.12),
                              Colors.black.withValues(alpha: 0.5),
                            ],
                          ),
                        ),
                      ),
                      Positioned(
                        top: 12,
                        left: 12,
                        child: Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 11,
                            vertical: 6,
                          ),
                          decoration: BoxDecoration(
                            color: Colors.white.withValues(alpha: 0.92),
                            borderRadius: BorderRadius.circular(20),
                            boxShadow: [
                              BoxShadow(
                                color: Colors.black.withValues(alpha: 0.1),
                                blurRadius: 8,
                                offset: const Offset(0, 2),
                              ),
                            ],
                          ),
                          child: Text(
                            item.categorieTag,
                            style: TextStyle(
                              color: BabifixDesign.navy,
                              fontWeight: FontWeight.w800,
                              fontSize: 12,
                              letterSpacing: 0.2,
                            ),
                          ),
                        ),
                      ),
                      Positioned(
                        right: 12,
                        bottom: 12,
                        child: Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 8,
                            vertical: 5,
                          ),
                          decoration: BoxDecoration(
                            color: Colors.black.withValues(alpha: 0.55),
                            borderRadius: BorderRadius.circular(8),
                          ),
                          child: Row(
                            children: [
                              const Icon(
                                Icons.calendar_today,
                                size: 14,
                                color: Colors.white,
                              ),
                              const SizedBox(width: 4),
                              Text(
                                item.dateLabel,
                                style: const TextStyle(
                                    fontSize: 12, color: Colors.white),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 16, 14),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      item.titre,
                      style: TextStyle(
                        fontSize: 17,
                        fontWeight: FontWeight.w700,
                        color: _textPrimary,
                        letterSpacing: -0.2,
                      ),
                    ),
                    const SizedBox(height: 8),
                    // Extrait court : l'accueil ne montre qu'un aperçu ;
                    // le texte complet s'ouvre au clic (détail actualité).
                    Text(
                      item.description,
                      maxLines: 2,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(color: _textSecondary, height: 1.35),
                    ),
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        Text(
                          'Lire la suite',
                          style: TextStyle(
                            fontSize: 12.5,
                            fontWeight: FontWeight.w700,
                            color: BabifixDesign.ciOrange,
                          ),
                        ),
                        const SizedBox(width: 3),
                        Icon(Icons.arrow_forward_rounded,
                            size: 14, color: BabifixDesign.ciOrange),
                      ],
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
      ),
    );
  }

  void _openUniversalSearchSheet() {
    final base = babifixApiBaseUrl();
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: _isLight ? Colors.white : const Color(0xFF0F172A),
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) {
        final ctl = TextEditingController(text: _searchQuery);
        Map<String, dynamic>? apiData;
        bool busy = false;
        Timer? debounce;

        return StatefulBuilder(
          builder: (ctx, setModalState) {
            void runQuery(String val) {
              debounce?.cancel();
              final q = val.trim();
              if (q.isEmpty) {
                setModalState(() {
                  apiData = null;
                  busy = false;
                });
                return;
              }
              setModalState(() => busy = true);
              debounce = Timer(const Duration(milliseconds: 220), () async {
                try {
                  final res = await http
                      .get(Uri.parse('$base/api/public/search/?q=${Uri.encodeQueryComponent(q)}'))
                      .timeout(const Duration(seconds: 6));
                  if (res.statusCode == 200 && ctx.mounted) {
                    setModalState(() {
                      apiData = jsonDecode(res.body) as Map<String, dynamic>;
                      busy = false;
                    });
                    return;
                  }
                } catch (_) {}
                if (ctx.mounted) setModalState(() => busy = false);
              });
            }

            final qText = ctl.text.trim();
            final remoteCats = (apiData?['categories'] as List<dynamic>? ?? []);
            final remoteProvs = (apiData?['providers'] as List<dynamic>? ?? []);
            final remoteSupplies = (apiData?['supplies'] as List<dynamic>? ?? []);

            final localMatches = qText.isEmpty
                ? services.take(6).toList()
                : services
                    .where((s) => _matchesSmartQuery(qText, s.title, s.category, ville: s.ville))
                    .take(8)
                    .toList();

            return Padding(
              padding: EdgeInsets.fromLTRB(
                18,
                14,
                18,
                MediaQuery.of(ctx).viewInsets.bottom + 22,
              ),
              child: SingleChildScrollView(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Center(
                      child: Container(
                        width: 40,
                        height: 4,
                        decoration: BoxDecoration(
                          color: Colors.grey.withValues(alpha: 0.35),
                          borderRadius: BorderRadius.circular(99),
                        ),
                      ),
                    ),
                    const SizedBox(height: 14),
                    TextField(
                      controller: ctl,
                      autofocus: true,
                      style: TextStyle(color: _textPrimary, fontSize: 15),
                      onChanged: (v) {
                        setModalState(() {});
                        runQuery(v);
                      },
                      onSubmitted: (v) {
                        Navigator.of(ctx).pop();
                        setState(() {
                          _searchCtrl.text = v.trim();
                          _searchQuery = v.trim().toLowerCase();
                          navIndex = 1;
                        });
                      },
                      decoration: InputDecoration(
                        hintText: 'Metier, artisan, commune, panne (fuite, nounou)...',
                        hintStyle: TextStyle(color: _textSecondary, fontSize: 13.5),
                        prefixIcon: Icon(Icons.search_rounded, color: _textSecondary),
                        suffixIcon: qText.isNotEmpty
                            ? IconButton(
                                icon: Icon(Icons.close_rounded, color: _textSecondary),
                                onPressed: () {
                                  ctl.clear();
                                  runQuery('');
                                },
                              )
                            : null,
                        filled: true,
                        fillColor: _isLight
                            ? const Color(0xFFF1F5F9)
                            : const Color(0xFF1E293B),
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(14),
                          borderSide: BorderSide.none,
                        ),
                      ),
                    ),
                    if (busy) ...[
                      const SizedBox(height: 10),
                      const LinearProgressIndicator(minHeight: 2),
                    ],
                    if (remoteCats.isNotEmpty) ...[
                      const SizedBox(height: 14),
                      Text(
                        'CORPS DE METIERS',
                        style: TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.w800,
                          color: _textSecondary,
                        ),
                      ),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: remoteCats.take(8).map((c) {
                          final nom = '${c['nom'] ?? ''}';
                          return ActionChip(
                            label: Text(nom),
                            onPressed: () {
                              Navigator.of(ctx).pop();
                              _triggerEmergencyCategory(nom);
                            },
                          );
                        }).toList(),
                      ),
                    ],
                    const SizedBox(height: 14),
                    Text(
                      remoteProvs.isNotEmpty
                          ? 'ARTISANS TROUVES'
                          : (qText.isEmpty ? 'SUGGESTIONS RAPIDES' : 'PRESTATAIRES DISPONIBLES'),
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.w800,
                        color: _textSecondary,
                      ),
                    ),
                    const SizedBox(height: 8),
                    if (remoteProvs.isNotEmpty)
                      ...remoteProvs.take(5).map((rp) {
                        final pid = jsonInt(rp['id']);
                        return ListTile(
                          dense: true,
                          contentPadding: EdgeInsets.zero,
                          leading: CircleAvatar(
                            backgroundColor: BabifixDesign.navy,
                            child: Text(
                              '${rp['nom'] ?? '?'}'.isNotEmpty
                                  ? '${rp['nom'] ?? '?'}'[0].toUpperCase()
                                  : '?',
                              style: const TextStyle(color: Colors.white),
                            ),
                          ),
                          title: Text(
                            '${rp['nom'] ?? ''}',
                            style: TextStyle(fontWeight: FontWeight.w700, color: _textPrimary),
                          ),
                          subtitle: Text(
                            '${rp['specialite'] ?? ''} · ${rp['ville'] ?? ''}',
                            style: TextStyle(color: _textSecondary, fontSize: 12),
                          ),
                          trailing: rp['casier_verifie'] == true
                              ? BabifixCasierBadge(isLight: _isLight, compact: true)
                              : const Icon(Icons.chevron_right_rounded),
                          onTap: () {
                            Navigator.of(ctx).pop();
                            Navigator.of(context).push<void>(
                              MaterialPageRoute(
                                builder: (_) => ProviderProfilePremiumScreen(
                                  providerId: pid,
                                ),
                              ),
                            );
                          },
                        );
                      })
                    else if (localMatches.isNotEmpty)
                      ...localMatches.take(5).map(
                        (s) => ListTile(
                          dense: true,
                          contentPadding: EdgeInsets.zero,
                          leading: Icon(Icons.handyman_rounded, color: BabifixDesign.ciBlue),
                          title: Text(
                            s.title,
                            style: TextStyle(fontWeight: FontWeight.w700, color: _textPrimary),
                          ),
                          subtitle: Text(
                            '${s.category}${s.ville.isNotEmpty ? ' · ${s.ville}' : ''}',
                            style: TextStyle(color: _textSecondary, fontSize: 12),
                          ),
                          trailing: const Icon(Icons.chevron_right_rounded),
                          onTap: () {
                            Navigator.of(ctx).pop();
                            if (s.providerId > 0) {
                              Navigator.of(context).push<void>(
                                MaterialPageRoute(
                                  builder: (_) => ProviderProfilePremiumScreen(
                                    providerId: s.providerId,
                                  ),
                                ),
                              );
                            } else {
                              _triggerEmergencyCategory(s.category);
                            }
                          },
                        ),
                      )
                    else
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 8),
                        child: Text(
                          'Aucun resultat exact. Appuyez sur Entree pour voir le catalogue complet.',
                          style: TextStyle(color: _textSecondary, fontSize: 13),
                        ),
                      ),
                    if (remoteSupplies.isNotEmpty) ...[
                      const SizedBox(height: 10),
                      Text(
                        'FOURNITURES ASSOCIEES',
                        style: TextStyle(
                          fontSize: 11,
                          fontWeight: FontWeight.w800,
                          color: _textSecondary,
                        ),
                      ),
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        runSpacing: 6,
                        children: remoteSupplies.take(5).map((sup) {
                          final cname = '${sup['categorie_nom'] ?? ''}';
                          return ActionChip(
                            label: Text('${sup['nom'] ?? ''} ($cname)'),
                            onPressed: () {
                              Navigator.of(ctx).pop();
                              _triggerEmergencyCategory(cname);
                            },
                          );
                        }).toList(),
                      ),
                    ],
                  ],
                ),
              ),
            );
          },
        );
      },
    );
  }

  static bool _matchesSmartQuery(
    String query,
    String title,
    String category, {
    String ville = '',
    List<CategoryTab> allTabs = const [],
  }) {
    final q = normalizeBabifixSearch(query);
    if (q.isEmpty) return true;
    final t = normalizeBabifixSearch(title);
    final c = normalizeBabifixSearch(category);
    final v = normalizeBabifixSearch(ville);
    final kwMatch = allTabs.any(
      (tab) =>
          normalizeBabifixSearch(tab.label) == c &&
          normalizeBabifixSearch(tab.searchKeywords).contains(q),
    );
    if (t.contains(q) || c.contains(q) || v.contains(q) || kwMatch) return true;

    const symptomMap = <String, List<String>>{
      'fuite': ['plomb', 'eau', 'sanitaire', 'goutte'],
      'robinet': ['plomb', 'eau', 'sanitaire'],
      'wc': ['plomb', 'sanitaire', 'toilette'],
      'evier': ['plomb', 'sanitaire'],
      'courant': ['electr', 'eclair', 'panne'],
      'disjoncteur': ['electr', 'eclair'],
      'prise': ['electr', 'eclair'],
      'clim': ['climatisation', 'froid', 'frigo'],
      'froid': ['climatisation', 'frigo'],
      'serrure': ['serrur', 'cle', 'porte'],
      'cle': ['serrur', 'cle'],
      'peindre': ['peint', 'pinceau', 'mur'],
      'carreau': ['carrel', 'carreau'],
      'meuble': ['menuis', 'bois'],
      'porte': ['menuis', 'serrur'],
      'menage': ['menage', 'nettoy', 'propr'],
      'nounou': ['nounou', 'garde', 'enfant', 'babysit'],
      'enfant': ['nounou', 'garde', 'soutien'],
      'bebe': ['nounou', 'garde'],
      'chauffeur': ['chauffeur', 'conduite', 'auto'],
      'voiture': ['mecani', 'chauffeur', 'auto'],
    };
    for (final entry in symptomMap.entries) {
      if (q.contains(entry.key)) {
        for (final target in entry.value) {
          if (t.contains(target) || c.contains(target)) return true;
        }
      }
    }
    return false;
  }

  Widget _buildServices(List<ClientService> visibleServices) {
    // Filtrage + tri intelligent
    var filtered = visibleServices.where((s) {
      if (_searchQuery.isNotEmpty &&
          !_matchesSmartQuery(
            _searchQuery,
            s.title,
            s.category,
            ville: s.ville,
            allTabs: categoryTabs,
          )) {
        return false;
      }
      if (_filterMinRating > 0 && s.rating < _filterMinRating) return false;
      if (_filterCommune.isNotEmpty &&
          !s.ville.toLowerCase().contains(_filterCommune.toLowerCase())) {
        return false;
      }
      if (_filterMaxDistance > 0 &&
          s.distanceKm != null &&
          s.distanceKm! > _filterMaxDistance) return false;
      if (_filterDispoOnly && !s.disponible) return false;
      if (_filterVerifiedOnly && !s.verified) return false;
      return true;
    }).toList();
    if (_filterSort == 'distance') {
      filtered.sort((a, b) =>
          (a.distanceKm ?? 1e9).compareTo(b.distanceKm ?? 1e9));
    } else if (_filterSort == 'rating') {
      filtered.sort((a, b) => b.rating.compareTo(a.rating));
    } else if (_filterSort == 'elite') {
      filtered.sort((a, b) => b.eliteScore.compareTo(a.eliteScore));
    } else {
      filtered.sort((a, b) {
        final dA = a.disponible ? 0 : 1;
        final dB = b.disponible ? 0 : 1;
        if (dA != dB) return dA.compareTo(dB);
        return b.eliteScore.compareTo(a.eliteScore);
      });
    }

    return Column(
      children: [
        _buildTopBar('Services'),
        Expanded(
          child: RefreshIndicator(
            onRefresh: _loadRemoteData,
            child: SingleChildScrollView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.only(bottom: 120),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  // ── Barre de recherche ──────────────────────────────────────
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 4),
              child: TextField(
                controller: _searchCtrl,
                onChanged: (value) {
                  _searchDebounce?.cancel();
                  _searchDebounce = Timer(
                    const Duration(milliseconds: 300),
                    () => setState(() => _searchQuery = value.toLowerCase()),
                  );
                },
                decoration: InputDecoration(
                  hintText: 'Rechercher un service…',
                  hintStyle: TextStyle(
                    color: _textSecondary.withValues(alpha: 0.6),
                  ),
                  prefixIcon: Icon(Icons.search_rounded, color: _textSecondary),
                  suffixIcon: _searchQuery.isNotEmpty
                      ? IconButton(
                          icon: const Icon(Icons.clear_rounded),
                          onPressed: () {
                            _searchCtrl.clear();
                            setState(() => _searchQuery = '');
                          },
                        )
                      : null,
                  filled: true,
                  fillColor: _cardBg,
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(16),
                    borderSide: BorderSide(
                      color: _isLight
                          ? const Color(0x140F172A)
                          : const Color(0x15FFFFFF),
                    ),
                  ),
                  enabledBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(16),
                    borderSide: BorderSide(
                      color: _isLight
                          ? const Color(0x140F172A)
                          : const Color(0x15FFFFFF),
                    ),
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(16),
                    borderSide: BorderSide(color: BabifixDesign.cyan, width: 2),
                  ),
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 16,
                    vertical: 14,
                  ),
                ),
              ),
            ),
            // ── Filtres avances ──────────────────────────────────────────
            _buildFilterChipsRow(filtered.length),
            if (categoryTabs.isNotEmpty)
              CategoryStrip(
                categories: categoryTabs,
                active: categoryIndex.clamp(0, categoryTabs.length - 1),
                isLight: _isLight,
                onSelect: (index) {
                  setState(() => categoryIndex = index);
                  // Reload all providers with force update
                  _loadPublicProviders(forceUpdate: true);
                },
              ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 10),
              child: Align(
                alignment: Alignment.centerLeft,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Catalogue',
                      style: TextStyle(
                        fontSize: 22,
                        fontWeight: FontWeight.w800,
                        color: _textPrimary,
                        letterSpacing: -0.5,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      (loadingRemote && services.isEmpty)
                          ? 'Chargement du catalogue...'
                          : _searchQuery.isNotEmpty
                          ? '${filtered.length} resultat(s) pour "$_searchQuery"'
                          : filtered.isEmpty
                          ? 'Aucun service dans cette categorie'
                          : 'Reservez en un clic : ${filtered.length} prestation(s)',
                      style: TextStyle(
                        fontSize: 13,
                        height: 1.35,
                        color: _textSecondary,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                  ],
                ),
              ),
            ),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16),
              child: Column(
                children: [
                  if (loadingRemote && services.isEmpty)
                    ...List<Widget>.generate(
                      3,
                      (i) => _buildCatalogSkeletonCard(i),
                    ),
                  if (!loadingRemote &&
                      filtered.isEmpty &&
                      _showEmptyAfterDelay)
                    _searchQuery.isNotEmpty
                        ? _buildSearchEmptyState()
                        : _buildCategoryEmptyState(),
                  for (int index = 0; index < filtered.length; index++)
                    _buildCatalogServiceCard(filtered[index], index),
                ],
              ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ],
    );
  }

  bool get _hasActiveFilters =>
      _filterMinRating > 0 ||
      _filterCommune.isNotEmpty ||
      _filterMaxDistance > 0 ||
      _filterDispoOnly ||
      _filterVerifiedOnly ||
      _filterSort != 'default';

  Widget _buildFilterChipsRow(int count) {
    final sortLabels = {
      'default': 'Recommandes',
      'distance': 'Plus proche',
      'rating': 'Mieux notes',
      'elite': 'Plus fiables',
    };
    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      padding: const EdgeInsets.fromLTRB(16, 6, 16, 2),
      child: Row(
        children: [
          // Filter icon button
          GestureDetector(
            onTap: _openFilterSheet,
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
              decoration: BoxDecoration(
                color: _hasActiveFilters
                    ? BabifixDesign.ciOrange.withValues(alpha: 0.15)
                    : _cardBg,
                borderRadius: BorderRadius.circular(20),
                border: Border.all(
                  color: _hasActiveFilters
                      ? BabifixDesign.ciOrange
                      : _textSecondary.withValues(alpha: 0.2),
                ),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(
                    Icons.tune_rounded,
                    size: 16,
                    color: _hasActiveFilters
                        ? BabifixDesign.ciOrange
                        : _textSecondary,
                  ),
                  const SizedBox(width: 4),
                  Text(
                    'Filtres${_hasActiveFilters ? ' ●' : ''}',
                    style: TextStyle(
                      fontSize: 13,
                      color: _hasActiveFilters
                          ? BabifixDesign.ciOrange
                          : _textSecondary,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ],
              ),
            ),
          ),
          const SizedBox(width: 8),
          // Raccourci Proches (<= 10 km) en un tap
          GestureDetector(
            onTap: () => setState(() {
              if (_filterMaxDistance == 10) {
                _filterMaxDistance = 0;
                if (_filterSort == 'distance') _filterSort = 'default';
              } else {
                _filterMaxDistance = 10;
                _filterSort = 'distance';
              }
            }),
            child: Container(
              margin: const EdgeInsets.only(right: 8),
              padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 7),
              decoration: BoxDecoration(
                color: _filterMaxDistance > 0 && _filterMaxDistance <= 10
                    ? const Color(0xFF16A34A).withValues(alpha: 0.14)
                    : _cardBg,
                borderRadius: BorderRadius.circular(20),
                border: Border.all(
                  color: _filterMaxDistance > 0 && _filterMaxDistance <= 10
                      ? const Color(0xFF16A34A)
                      : _textSecondary.withValues(alpha: 0.2),
                ),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(
                    Icons.near_me_rounded,
                    size: 14,
                    color: _filterMaxDistance > 0 && _filterMaxDistance <= 10
                        ? const Color(0xFF16A34A)
                        : _textSecondary,
                  ),
                  const SizedBox(width: 4),
                  Text(
                    'Proches (≤ 10 km)',
                    style: TextStyle(
                      fontSize: 12.5,
                      fontWeight: FontWeight.w600,
                      color: _filterMaxDistance > 0 && _filterMaxDistance <= 10
                          ? const Color(0xFF16A34A)
                          : _textSecondary,
                    ),
                  ),
                ],
              ),
            ),
          ),
          // Raccourci Disponibles en un tap
          GestureDetector(
            onTap: () => setState(() => _filterDispoOnly = !_filterDispoOnly),
            child: Container(
              margin: const EdgeInsets.only(right: 8),
              padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 7),
              decoration: BoxDecoration(
                color: _filterDispoOnly
                    ? BabifixDesign.cyan.withValues(alpha: 0.14)
                    : _cardBg,
                borderRadius: BorderRadius.circular(20),
                border: Border.all(
                  color: _filterDispoOnly
                      ? BabifixDesign.cyan
                      : _textSecondary.withValues(alpha: 0.2),
                ),
              ),
              child: Text(
                'Disponibles',
                style: TextStyle(
                  fontSize: 12.5,
                  fontWeight: FontWeight.w600,
                  color: _filterDispoOnly ? BabifixDesign.cyan : _textSecondary,
                ),
              ),
            ),
          ),
          // Sort chip
          if (_filterSort != 'default')
            _filterChip(
              label: sortLabels[_filterSort] ?? _filterSort,
              onRemove: () => setState(() => _filterSort = 'default'),
            ),
          if (_filterMinRating > 0)
            _filterChip(
              label: '≥ ${_filterMinRating.toStringAsFixed(1)} ★',
              onRemove: () => setState(() => _filterMinRating = 0),
            ),
          if (_filterCommune.isNotEmpty)
            _filterChip(
              label: _filterCommune,
              onRemove: () => setState(() => _filterCommune = ''),
            ),
          if (_filterMaxDistance > 0)
            _filterChip(
              label: '≤ ${_filterMaxDistance.toStringAsFixed(0)} km',
              onRemove: () => setState(() => _filterMaxDistance = 0),
            ),
          if (_filterDispoOnly)
            _filterChip(
              label: 'Disponibles',
              onRemove: () => setState(() => _filterDispoOnly = false),
            ),
          if (_filterVerifiedOnly)
            _filterChip(
              label: 'Vérifiés',
              onRemove: () => setState(() => _filterVerifiedOnly = false),
            ),
          if (_hasActiveFilters) ...[
            const SizedBox(width: 4),
            GestureDetector(
              onTap: () => setState(() {
                _filterMinRating = 0;
                _filterCommune = '';
                _filterMaxDistance = 0;
                _filterDispoOnly = false;
                _filterVerifiedOnly = false;
                _filterSort = 'default';
              }),
              child: Text(
                'Effacer tout',
                style: TextStyle(
                  fontSize: 12,
                  color: _textSecondary,
                  decoration: TextDecoration.underline,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _filterChip({required String label, required VoidCallback onRemove}) {
    return Container(
      margin: const EdgeInsets.only(right: 8),
      padding: const EdgeInsets.fromLTRB(10, 6, 6, 6),
      decoration: BoxDecoration(
        color: BabifixDesign.cyan.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: BabifixDesign.cyan.withValues(alpha: 0.5)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Text(
            label,
            style: TextStyle(
              fontSize: 12,
              color: BabifixDesign.cyan,
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(width: 4),
          GestureDetector(
            onTap: onRemove,
            child: Icon(
              Icons.close_rounded,
              size: 14,
              color: BabifixDesign.iconOnLight,
            ),
          ),
        ],
      ),
    );
  }

  void _openFilterSheet() {
    double tempMinRating = _filterMinRating;
    String tempCommune = _filterCommune;
    double tempMaxDistance = _filterMaxDistance;
    bool tempDispoOnly = _filterDispoOnly;
    bool tempVerifiedOnly = _filterVerifiedOnly;
    String tempSort = _filterSort;
    const communes = [
      '',
      'Cocody',
      'Marcory',
      'Plateau',
      'Yopougon',
      'Koumassi',
      'Treichville',
      'Abobo',
      'Adjamé',
      'Port-Bouët',
      'Bingerville',
    ];

    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: _isLight ? Colors.white : BabifixDesign.navySurface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setSheetState) => DraggableScrollableSheet(
          expand: false,
          initialChildSize: 0.78,
          maxChildSize: 0.92,
          minChildSize: 0.45,
          builder: (_, scrollCtrl) => SingleChildScrollView(
            controller: scrollCtrl,
            padding: EdgeInsets.fromLTRB(
              24,
              20,
              24,
              MediaQuery.of(ctx).viewInsets.bottom + 24,
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    const Text(
                      'Filtrer les artisans',
                      style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800),
                    ),
                    const Spacer(),
                    TextButton(
                      onPressed: () {
                        setSheetState(() {
                          tempMinRating = 0;
                          tempCommune = '';
                          tempMaxDistance = 0;
                          tempDispoOnly = false;
                          tempVerifiedOnly = false;
                          tempSort = 'default';
                        });
                      },
                      child: const Text('Réinitialiser'),
                    ),
                  ],
                ),
                const Divider(),
                const SizedBox(height: 8),
                const Text(
                  'Trier par',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
                ),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    for (final entry in {
                      'default': 'Recommandés',
                      'distance': 'Plus proche',
                      'rating': 'Mieux notés',
                      'elite': 'Plus fiables',
                    }.entries)
                      ChoiceChip(
                        label: Text(entry.value),
                        selected: tempSort == entry.key,
                        onSelected: (_) =>
                            setSheetState(() => tempSort = entry.key),
                      ),
                  ],
                ),
                const SizedBox(height: 16),
                const Text(
                  'Commune d\'intervention',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
                ),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    for (final c in communes)
                      ChoiceChip(
                        label: Text(c.isEmpty ? 'Toutes' : c),
                        selected: tempCommune == c,
                        onSelected: (_) =>
                            setSheetState(() => tempCommune = c),
                      ),
                  ],
                ),
                const SizedBox(height: 16),
                Row(
                  children: [
                    const Text(
                      'Note minimale : ',
                      style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
                    ),
                    Text(
                      tempMinRating == 0
                          ? 'Toutes'
                          : '${tempMinRating.toStringAsFixed(1)} ★',
                      style: const TextStyle(
                        fontWeight: FontWeight.w700,
                        color: BabifixDesign.ciOrange,
                      ),
                    ),
                  ],
                ),
                Slider(
                  value: tempMinRating,
                  min: 0,
                  max: 5,
                  divisions: 10,
                  label: tempMinRating == 0
                      ? 'Toutes'
                      : '${tempMinRating.toStringAsFixed(1)} ★',
                  activeColor: BabifixDesign.ciOrange,
                  onChanged: (v) => setSheetState(() => tempMinRating = v),
                ),
                const SizedBox(height: 8),
                // ── Distance maximale ────────────────────────────────────
                Row(
                  children: [
                    const Icon(Icons.place_rounded, size: 16, color: BabifixDesign.ciOrange),
                    const SizedBox(width: 4),
                    const Text(
                      'Distance max : ',
                      style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
                    ),
                    Text(
                      tempMaxDistance == 0
                          ? 'Toutes'
                          : '${tempMaxDistance.toStringAsFixed(0)} km',
                      style: const TextStyle(
                        fontWeight: FontWeight.w700,
                        color: BabifixDesign.ciOrange,
                      ),
                    ),
                  ],
                ),
                Slider(
                  value: tempMaxDistance,
                  min: 0,
                  max: 50,
                  divisions: 10,
                  label: tempMaxDistance == 0
                      ? 'Toutes'
                      : '${tempMaxDistance.toStringAsFixed(0)} km',
                  activeColor: BabifixDesign.ciOrange,
                  onChanged: (v) => setSheetState(() => tempMaxDistance = v),
                ),
                Wrap(
                  spacing: 8,
                  children: [
                    for (final km in [0, 5, 15, 30, 50])
                      ChoiceChip(
                        label: Text(km == 0 ? 'Tous' : '≤ $km km'),
                        selected: tempMaxDistance == km.toDouble(),
                        onSelected: (_) =>
                            setSheetState(() => tempMaxDistance = km.toDouble()),
                      ),
                  ],
                ),
                const SizedBox(height: 10),
                SwitchListTile(
                  contentPadding: EdgeInsets.zero,
                  dense: true,
                  activeThumbColor: BabifixDesign.ciOrange,
                  title: const Text('Disponibles uniquement',
                      style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14)),
                  value: tempDispoOnly,
                  onChanged: (v) => setSheetState(() => tempDispoOnly = v),
                ),
                SwitchListTile(
                  contentPadding: EdgeInsets.zero,
                  dense: true,
                  activeThumbColor: BabifixDesign.ciOrange,
                  title: const Text('Prestataires vérifiés uniquement',
                      style: TextStyle(fontWeight: FontWeight.w600, fontSize: 14)),
                  value: tempVerifiedOnly,
                  onChanged: (v) => setSheetState(() => tempVerifiedOnly = v),
                ),
                const SizedBox(height: 16),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton(
                    style: FilledButton.styleFrom(
                      foregroundColor: Colors.white,
                      backgroundColor: BabifixDesign.ciOrange,
                      padding: const EdgeInsets.symmetric(vertical: 14),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(14),
                      ),
                    ),
                    onPressed: () {
                      setState(() {
                        _filterMinRating = tempMinRating;
                        _filterCommune = tempCommune;
                        _filterMaxDistance = tempMaxDistance;
                        _filterDispoOnly = tempDispoOnly;
                        _filterVerifiedOnly = tempVerifiedOnly;
                        _filterSort = tempSort;
                      });
                      Navigator.of(ctx).pop();
                    },
                    child: const Text(
                      'Appliquer les filtres',
                      style: TextStyle(fontWeight: FontWeight.w800),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildCatalogSkeletonCard(int index) {
    return _buildShimmerCard(index);
  }

  Widget _buildShimmerCard(int index) {
    return const BabifixSkeletonScope(
      child: Padding(
        padding: EdgeInsets.only(bottom: 14),
        child: BabifixSkeletonCard(lines: 3),
      ),
    );
  }

  Widget _buildSearchEmptyState() {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 32),
      child: Column(
        children: [
          Icon(
            Icons.search_off_rounded,
            size: 56,
            color: _textSecondary.withValues(alpha: 0.4),
          ),
          const SizedBox(height: 14),
          Text(
            'Aucun resultat pour "$_searchQuery"',
            textAlign: TextAlign.center,
            style: TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w700,
              color: _textPrimary,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            'Essayez un autre mot-cle ou consultez\ntoutes les categories.',
            textAlign: TextAlign.center,
            style: TextStyle(color: _textSecondary, height: 1.45),
          ),
          const SizedBox(height: 16),
          OutlinedButton.icon(
            onPressed: () {
              _searchCtrl.clear();
              setState(() {
                _searchQuery = '';
                categoryIndex = 0;
              });
            },
            icon: const Icon(Icons.grid_view_rounded, size: 18),
            label: const Text('Voir tout le catalogue'),
          ),
        ],
      ),
    );
  }

  Widget _buildCategoryEmptyState() {
    final idx = categoryTabs.isEmpty
        ? 0
        : categoryIndex.clamp(0, categoryTabs.length - 1);
    final tab = categoryTabs.isNotEmpty ? categoryTabs[idx] : null;
    final catColor = tab?.color ?? BabifixDesign.cyan;
    final catIcon = tab?.icon ?? Icons.home_repair_service;
    final catLabel = tab?.label ?? '';
    final isAll = catLabel == 'Tous' || catLabel.isEmpty;

    return Center(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 40),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 96,
              height: 96,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                gradient: RadialGradient(
                  colors: [
                    catColor.withValues(alpha: 0.2),
                    catColor.withValues(alpha: 0.05),
                  ],
                ),
                border: Border.all(
                  color: catColor.withValues(alpha: 0.3),
                  width: 1.5,
                ),
              ),
              child: Icon(catIcon, size: 44, color: catColor),
            ),
            const SizedBox(height: 20),
            Text(
              isAll
                  ? 'Aucun prestataire\ndisponible pour l\'instant'
                  : 'Aucun prestataire\nen $catLabel pour l\'instant',
              textAlign: TextAlign.center,
              style: TextStyle(
                fontSize: 18,
                fontWeight: FontWeight.w700,
                color: _textPrimary,
                height: 1.4,
              ),
            ),
            const SizedBox(height: 10),
            Text(
              'De nouveaux prestataires arrivent bientot.\nExplore les autres categories !',
              textAlign: TextAlign.center,
              style: TextStyle(
                fontSize: 14,
                color: _textSecondary,
                height: 1.6,
              ),
            ),
            const SizedBox(height: 24),
            if (!isAll)
              OutlinedButton.icon(
                onPressed: () => setState(() => categoryIndex = 0),
                icon: const Icon(Icons.grid_view_rounded, size: 16),
                label: const Text('Voir tout'),
                style: OutlinedButton.styleFrom(
                  foregroundColor: BabifixDesign.cyan,
                  side: BorderSide(color: BabifixDesign.cyan),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(12),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildCatalogServiceCard(ClientService item, int index) {
    final outlineStyle = OutlinedButton.styleFrom(
      foregroundColor: _textPrimary,
      side: BorderSide(
        color: BabifixDesign.cyan.withValues(alpha: _isLight ? 0.45 : 0.6),
      ),
      padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 8),
      minimumSize: const Size(0, 38),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
    );
    final tierStyle = BabifixTierVisual.fromTier(
      tier: item.premiumTier,
      isLight: _isLight,
      disponible: item.disponible,
    );
    final catPretty = () {
      final s = item.category.replaceAll('_', ' ').trim().toLowerCase();
      return s.isEmpty ? s : '${s[0].toUpperCase()}${s.substring(1)}';
    }();
    final isTrulyNearby = item.distanceKm != null && item.distanceKm! <= 10.0;

    return Opacity(
      opacity: item.disponible ? 1.0 : 0.5,
      child: AnimatedContainer(
        duration: Duration(milliseconds: 180 + (index * 30).clamp(0, 240)),
        margin: const EdgeInsets.only(bottom: 10),
        decoration: BoxDecoration(
          color: tierStyle.headerTint ?? _cardBg,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(
            color: tierStyle.borderColor,
            width: tierStyle.borderWidth,
          ),
          boxShadow: [
            BoxShadow(
              color: _isLight
                  ? const Color(0x0D0F172A)
                  : const Color(0x22000000),
              blurRadius: 12,
              offset: const Offset(0, 4),
            ),
          ],
        ),
        clipBehavior: Clip.antiAlias,
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Hero(
                    tag: 'babifix-service-${item.providerId}',
                    child: ClipRRect(
                      borderRadius: BorderRadius.circular(12),
                      child: SizedBox(
                        width: 80,
                        height: 80,
                        child: Stack(
                          fit: StackFit.expand,
                          children: [
                            DecoratedBox(
                              decoration: BoxDecoration(color: item.color),
                              child: _buildMediaImage(
                                item.imageUrl,
                                fallbackAsset: 'assets/images/service-plomberie.jpg',
                                fallbackIcon: Icons.handyman_rounded,
                              ),
                            ),
                            if (!item.disponible)
                              Container(
                                color: Colors.black.withValues(alpha: 0.52),
                                alignment: Alignment.center,
                                child: const Text(
                                  'Indispo',
                                  style: TextStyle(
                                    color: Colors.white,
                                    fontWeight: FontWeight.w700,
                                    fontSize: 10.5,
                                  ),
                                ),
                              ),
                          ],
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Flexible(
                              child: Container(
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 8,
                                  vertical: 3,
                                ),
                                decoration: BoxDecoration(
                                  color: BabifixDesign.cyan.withValues(alpha: 0.12),
                                  borderRadius: BorderRadius.circular(8),
                                ),
                                child: Text(
                                  catPretty,
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    color: _isLight
                                        ? const Color(0xFF0369A1)
                                        : const Color(0xFF7DD3FC),
                                    fontWeight: FontWeight.w700,
                                    fontSize: 10.5,
                                  ),
                                ),
                              ),
                            ),
                            if (isTrulyNearby) ...[
                              const SizedBox(width: 6),
                              Container(
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 7,
                                  vertical: 3,
                                ),
                                decoration: BoxDecoration(
                                  color: const Color(0xFF16A34A).withValues(alpha: 0.14),
                                  borderRadius: BorderRadius.circular(8),
                                ),
                                child: const Text(
                                  'Proche',
                                  style: TextStyle(
                                    fontSize: 10.5,
                                    fontWeight: FontWeight.w700,
                                    color: Color(0xFF15803D),
                                  ),
                                ),
                              ),
                            ],
                          ],
                        ),
                        const SizedBox(height: 5),
                        Text(
                          item.title.replaceAll(', ', ' · '),
                          style: TextStyle(
                            fontWeight: FontWeight.w800,
                            fontSize: 14.5,
                            color: _textPrimary,
                            letterSpacing: -0.2,
                            height: 1.2,
                          ),
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                        ),
                        const SizedBox(height: 6),
                        Wrap(
                          spacing: 6,
                          runSpacing: 4,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Icon(Icons.star_rounded,
                                    size: 14, color: Colors.amber.shade600),
                                const SizedBox(width: 2),
                                Text(
                                  item.ratingCount > 0
                                      ? '${item.rating.toStringAsFixed(1)} (${item.ratingCount})'
                                      : 'Certifié',
                                  style: TextStyle(
                                    fontSize: 12,
                                    fontWeight: FontWeight.w700,
                                    color: _textPrimary,
                                  ),
                                ),
                              ],
                            ),
                            if (item.distanceKm != null)
                              BabifixDistanceChip(
                                distanceKm: item.distanceKm!,
                                compact: true,
                              )
                            else if (item.ville.isNotEmpty)
                              Text(
                                item.ville,
                                style: TextStyle(
                                  fontSize: 11.5,
                                  color: _textSecondary,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                            BabifixTierBadge(
                              tier: item.premiumTier,
                              customLabel: item.premiumBadge,
                              isLight: _isLight,
                              compact: true,
                            ),
                            if (item.casierVerifie)
                              BabifixCasierBadge(
                                isLight: _isLight,
                                compact: true,
                              ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 10),
              Row(
                children: [
                  Expanded(
                    child: OutlinedButton.icon(
                      style: outlineStyle,
                      onPressed: () => Navigator.of(context).push<void>(
                        MaterialPageRoute(
                          builder: (_) => ProviderProfilePremiumScreen(
                            providerId: item.providerId,
                            onStartReservation: (service) async {
                              if (_blockNewReservationIfMaintenance()) {
                                return false;
                              }
                              final result = await Navigator.of(context)
                                  .push<Map<String, dynamic>?>(
                                MaterialPageRoute(
                                  builder: (_) => BookingFlowScreen(
                                    serviceTitle: service.title,
                                    servicePrice: service.price,
                                    providerId: item.providerId,
                                    onConfirm: (data) async {
                                      final ok = await _createReservation(
                                        service,
                                        flowData: data,
                                      );
                                      if (ok && mounted) {
                                        setState(() => navIndex = 3);
                                      }
                                      return ok
                                          ? {'ok': true}
                                          : {'ok': false};
                                    },
                                  ),
                                ),
                              );
                              return result?['ok'] == true;
                            },
                          ),
                        ),
                      ),
                      icon: const Icon(
                        Icons.info_outline_rounded,
                        size: 16,
                      ),
                      label: const Text('Détails', style: TextStyle(fontSize: 13)),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: BabifixButton(
                      label: 'Réserver',
                      height: 44,
                      onPressed: item.disponible
                          ? () {
                              if (_blockNewReservationIfMaintenance()) return;
                              Navigator.of(context).push<void>(
                              babifixRoute(
                                (_) => BookingFlowScreen(
                                  serviceTitle: item.title,
                                  servicePrice: item.price,
                                  providerId: item.providerId,
                                  onConfirm: (data) async {
                                    final ok = await _createReservation(
                                      item,
                                      flowData: data,
                                    );
                                    if (ok && mounted) {
                                      setState(() => navIndex = 3);
                                    }
                                    return ok
                                        ? {'ok': true}
                                        : {'ok': false};
                                  },
                                ),
                              ),
                            );
                            }
                          : null,
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  String _paymentLabelClient(String code) {
    switch (code) {
      case 'ESPECES':
        return 'Especes';
      case 'MOBILE_MONEY':
        return 'Mobile Money';
      case 'CARTE':
        return 'Carte';
      default:
        return code.isEmpty ? 'N/A' : code;
    }
  }

  Widget _buildReservations() {
    final cancelled = reservations.where((r) =>
        r.status == 'Annulee' ||
        r.status == 'CANCELLED').toList();

    bool isCashAwaitingHandshake(ClientReservation r) {
      if (r.paymentType.toUpperCase() != 'ESPECES') return false;
      final doneStatus = r.status == 'Terminee' || r.status == 'DONE' || r.clientConfirmed;
      if (!doneStatus) return false;
      return r.cashFlowStatus != 'validated' && !r.receiptAvailable;
    }

    // « En attente client » = le presta a termine mais le client n'a PAS encore
    // confirme. Idem pour un paiement especes non encore valide par les 2 parties :
    // la carte reste dans « En cours » tant que le reglement n'est pas boucle.
    final completed = reservations.where((r) =>
        !cancelled.contains(r) &&
        !(r.status == 'En attente client' && !r.clientConfirmed) &&
        !isCashAwaitingHandshake(r) &&
        !_canDeclareCash(r) && (
        r.status == 'Terminee' ||
        r.status == 'DONE' ||
        r.clientConfirmed ||
        r.receiptAvailable)).toList();

    final active = reservations.where((r) =>
        !cancelled.contains(r) &&
        !completed.contains(r) && (
        r.status == 'Confirmee' ||
        r.status == 'DEVIS_ACCEPTE' ||
        r.status == 'INTERVENTION_EN_COURS' ||
        r.status == 'En attente client' ||
        r.status == 'En cours' ||
        r.canConfirmService ||
        r.canPay ||
        _canDeclareCash(r) ||
        isCashAwaitingHandshake(r))).toList();

    final pending = reservations.where((r) =>
        !cancelled.contains(r) &&
        !completed.contains(r) &&
        !active.contains(r)).toList();

    // Tri : le plus RÉCENT en haut dans CHAQUE section. On s'appuie sur le
    // numéro de référence (RES-005 > RES-004 …), qui est séquentiel.
    int seq(ClientReservation r) {
      final m = RegExp(r'(\d+)\s*$').firstMatch(r.reference);
      return m != null ? (int.tryParse(m.group(1)!) ?? 0) : 0;
    }
    for (final list in [active, completed, pending, cancelled]) {
      list.sort((a, b) => seq(b).compareTo(seq(a)));
    }

    return Column(
      children: [
        _buildTopBar('Rendez-vous'),
        // Raccourci historique des appels
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 0, 14, 4),
          child: SizedBox(
            width: double.infinity,
            child: OutlinedButton.icon(
              onPressed: () => Navigator.of(context).push<void>(
                MaterialPageRoute(
                  builder: (_) => const CallHistoryScreen(),
                ),
              ),
              icon: const Icon(Icons.history, size: 18),
              label: const Text('Historique des appels'),
            ),
          ),
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 14, 16, 8),
          child: Align(
            alignment: Alignment.centerLeft,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Mes reservations',
                  style: TextStyle(
                    fontSize: 24,
                    fontWeight: FontWeight.w800,
                    color: _textPrimary,
                  ),
                ),
                Text(
                  '${reservations.length} element(s) : tirez pour actualiser',
                  style: TextStyle(fontSize: 13, color: _textSecondary),
                ),
              ],
            ),
          ),
        ),
        if (loadingRemote) const LinearProgressIndicator(minHeight: 2),
        Expanded(
          child: reservations.isEmpty
              ? RefreshIndicator(
                  onRefresh: _loadRemoteData,
                  child: ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(28, 70, 28, 120),
                    children: [
                      Center(
                        child: Container(
                          width: 120,
                          height: 120,
                          decoration: BoxDecoration(
                            shape: BoxShape.circle,
                            gradient: LinearGradient(
                              begin: Alignment.topLeft,
                              end: Alignment.bottomRight,
                              colors: [
                                BabifixDesign.cyan.withValues(alpha: 0.22),
                                BabifixDesign.cyan.withValues(alpha: 0.05),
                              ],
                            ),
                            border: Border.all(
                              color: BabifixDesign.cyan.withValues(alpha: 0.25),
                            ),
                          ),
                          child: const Icon(
                            Icons.event_available_rounded,
                            size: 54,
                            color: BabifixDesign.cyan,
                          ),
                        ),
                      ),
                      const SizedBox(height: 24),
                      Text(
                        'Aucune réservation pour l\'instant',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          fontSize: 21,
                          fontWeight: FontWeight.w800,
                          color: _textPrimary,
                          letterSpacing: -0.3,
                        ),
                      ),
                      const SizedBox(height: 10),
                      Text(
                        'Trouvez un prestataire vérifié et réservez en quelques clics. Vos demandes apparaîtront ici.',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          color: _textSecondary,
                          height: 1.5,
                          fontSize: 14.5,
                        ),
                      ),
                      const SizedBox(height: 28),
                      Center(
                        child: FilledButton.icon(
                          onPressed: () => setState(() => navIndex = 1),
                          icon: const Icon(Icons.home_repair_service_rounded),
                          label: const Text('Découvrir les services'),
                          style: FilledButton.styleFrom(
                            backgroundColor: BabifixDesign.cyan,
                            foregroundColor: BabifixDesign.navy,
                            padding: const EdgeInsets.symmetric(
                                horizontal: 26, vertical: 14),
                            shape: RoundedRectangleBorder(
                                borderRadius: BorderRadius.circular(14)),
                            textStyle: const TextStyle(
                                fontWeight: FontWeight.w800, fontSize: 15),
                          ),
                        ),
                      ),
                    ],
                  ),
                )
              : RefreshIndicator(
                  onRefresh: _loadRemoteData,
                  child: ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(0, 0, 0, 120),
                    children: [
                      // ── Pipeline visuel en haut ──────────────────────
                      _buildReservationPipeline(
                        pending: pending.length,
                        active: active.length,
                        completed: completed.length,
                        total: reservations.length,
                      ),
                      const SizedBox(height: 16),
                      // ── En attente / Devis (Nouvelles) ────────────────
                      if (pending.isNotEmpty) ...[
                        _buildSectionHeader(
                          title: 'En attente',
                          subtitle: 'Action requise de votre part',
                          count: pending.length,
                          color: const Color(0xFFF59E0B),
                          icon: Icons.hourglass_empty_rounded,
                        ),
                        ...pending.map((r) => _buildReservationCard(r, isPending: true)),
                        const SizedBox(height: 8),
                      ],
                      // ── En cours / Actives ────────────────────────────
                      if (active.isNotEmpty) ...[
                        _buildSectionHeader(
                          title: 'En cours',
                          subtitle: 'Intervention programmee ou en cours',
                          count: active.length,
                          color: const Color(0xFF4CC9F0),
                          icon: Icons.play_circle_rounded,
                        ),
                        ...active.map((r) => _buildReservationCard(r, isActive: true)),
                        const SizedBox(height: 8),
                      ],
                      // ── Terminées ─────────────────────────────────────
                      if (completed.isNotEmpty) ...[
                        _buildSectionHeader(
                          title: 'Terminées',
                          subtitle: 'Prestations finalisees',
                          count: completed.length,
                          color: const Color(0xFF22C55E),
                          icon: Icons.check_circle_rounded,
                          muted: true,
                        ),
                        ...completed.map((r) => _buildReservationCard(r, isCompleted: true)),
                        const SizedBox(height: 8),
                      ],
                      // ── Annulées ──────────────────────────────────────
                      if (cancelled.isNotEmpty) ...[
                        _buildSectionHeader(
                          title: 'Annulées',
                          subtitle: 'Reservations annulees',
                          count: cancelled.length,
                          color: const Color(0xFFEF4444),
                          icon: Icons.cancel_rounded,
                          muted: true,
                        ),
                        ...cancelled.map((r) => _buildReservationCard(r, isCancelled: true)),
                      ],
                    ],
                  ),
                ),
        ),
      ],
    );
  }

  Widget _buildReservationPipeline({
    required int pending,
    required int active,
    required int completed,
    required int total,
  }) {
    final steps = [
      _PipelineStep(
        label: 'Demande',
        count: pending,
        icon: Icons.send_rounded,
        color: pending > 0 ? const Color(0xFFF59E0B) : const Color(0xFF475569),
        active: pending > 0,
      ),
      _PipelineStep(
        label: 'En cours',
        count: active,
        icon: Icons.build_rounded,
        color: active > 0 ? const Color(0xFF4CC9F0) : const Color(0xFF475569),
        active: active > 0,
      ),
      _PipelineStep(
        label: 'Termine',
        count: completed,
        icon: Icons.check_circle_rounded,
        color: completed > 0 ? const Color(0xFF22C55E) : const Color(0xFF475569),
        active: completed > 0,
      ),
    ];

    return Container(
      margin: const EdgeInsets.symmetric(horizontal: 16),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        gradient: const LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: [Color(0xFF0F172A), Color(0xFF1E293B)],
        ),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: const Color(0x22FFFFFF)),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withValues(alpha: 0.15),
            blurRadius: 12,
            offset: const Offset(0, 4),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.all(8),
                decoration: BoxDecoration(
                  color: BabifixDesign.cyan.withValues(alpha: 0.12),
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Icon(
                  Icons.route_rounded,
                  color: BabifixDesign.iconOnLight,
                  size: 18,
                ),
              ),
              const SizedBox(width: 10),
              const Text(
                'Suivi global',
                style: TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w800,
                  color: Colors.white,
                ),
              ),
              const Spacer(),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                decoration: BoxDecoration(
                  color: const Color(0xFF7C3AED).withValues(alpha: 0.15),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  '$total total',
                  style: const TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w700,
                    color: Color(0xFF7C3AED),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 16),
          Row(
            children: [
              for (int i = 0; i < steps.length; i++) ...[
                Expanded(
                  child: _PipelineStepWidget(step: steps[i]),
                ),
                if (i < steps.length - 1)
                  Container(
                    width: 24,
                    height: 2,
                    decoration: BoxDecoration(
                      gradient: LinearGradient(
                        colors: [
                          steps[i].active ? steps[i].color : const Color(0xFF334155),
                          steps[i + 1].active ? steps[i + 1].color : const Color(0xFF334155),
                        ],
                      ),
                      borderRadius: BorderRadius.circular(1),
                    ),
                  ),
              ],
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildSectionHeader({
    required String title,
    required String subtitle,
    required int count,
    required Color color,
    required IconData icon,
    bool muted = false,
  }) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
      child: Row(
        children: [
          Container(
            width: 4,
            height: 20,
            decoration: BoxDecoration(
              color: muted ? color.withValues(alpha: 0.4) : color,
              borderRadius: BorderRadius.circular(4),
            ),
          ),
          const SizedBox(width: 10),
          Icon(icon, size: 18, color: muted ? color.withValues(alpha: 0.6) : color),
          const SizedBox(width: 8),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w800,
                    color: muted ? _textSecondary : color,
                  ),
                ),
                Text(
                  subtitle,
                  style: TextStyle(
                    fontSize: 11,
                    color: _textSecondary.withValues(alpha: muted ? 0.5 : 0.7),
                  ),
                ),
              ],
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
            decoration: BoxDecoration(
              color: color.withValues(alpha: muted ? 0.1 : 0.15),
              borderRadius: BorderRadius.circular(8),
            ),
            child: Text(
              '$count',
              style: TextStyle(
                fontSize: 13,
                fontWeight: FontWeight.w800,
                color: muted ? color.withValues(alpha: 0.5) : color,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildReservationCard(
    ClientReservation r, {
    bool isPending = false,
    bool isActive = false,
    bool isCompleted = false,
    bool isCancelled = false,
  }) {
    final isDevis = r.status == 'DEVIS_ENVOYE' || r.canViewDevis || r.canAcceptDevis;
    final showActions = r.canConfirmService ||
        r.canPay ||
        r.canRate ||
        r.canViewDevis ||
        r.canAcceptDevis ||
        r.canPayDeposit ||
        r.canPayRemainder ||
        r.canPayCaution ||
        r.needCashRemainder ||
        _canDeclareCash(r);

    return GestureDetector(
      onTap: () => _showReservationDetails(r),
      child: Container(
        margin: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
        decoration: BoxDecoration(
          color: _isLight
              ? Colors.white
              : (isPending
                  ? const Color(0xFF1E1508)
                  : isActive
                      ? const Color(0xFF0A1B26)
                      : _cardBg),
          borderRadius: BorderRadius.circular(16),
          border: Border.all(
            color: isPending
                ? const Color(0xFFF59E0B).withValues(alpha: _isLight ? 0.55 : 0.3)
                : isActive
                    ? const Color(0xFF4CC9F0).withValues(alpha: _isLight ? 0.55 : 0.2)
                    : isCancelled
                        ? _isLight
                            ? const Color(0x0A0F172A)
                            : const Color(0x10FFFFFF)
                        : _isLight
                            ? const Color(0x120F172A)
                            : const Color(0x22FFFFFF),
            width: (isPending || isActive) ? 1.5 : 1,
          ),
          boxShadow: isPending
              ? [
                  BoxShadow(
                    color: const Color(0x140F172A),
                    blurRadius: 10,
                    offset: const Offset(0, 3),
                  ),
                ]
              : isActive
                  ? [
                      BoxShadow(
                        color: const Color(0x140F172A),
                        blurRadius: 10,
                        offset: const Offset(0, 3),
                      ),
                    ]
                  : isCancelled
                      ? null
                      : [
                          // Ombre douce pour la profondeur (cartes terminées/standard).
                          BoxShadow(
                            color: _isLight
                                ? const Color(0x140F172A)
                                : const Color(0x33000000),
                            blurRadius: 14,
                            offset: const Offset(0, 5),
                          ),
                        ],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 14, 16, 0),
              child: Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            if (isPending)
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: const Color(0xFFF59E0B).withValues(alpha: 0.15),
                                  borderRadius: BorderRadius.circular(4),
                                ),
                                child: const Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    Icon(Icons.access_time_rounded, size: 10, color: Color(0xFFF59E0B)),
                                    SizedBox(width: 3),
                                    Text(
                                      'Nouveau',
                                      style: TextStyle(
                                        fontSize: 9,
                                        fontWeight: FontWeight.w800,
                                        color: Color(0xFFF59E0B),
                                        letterSpacing: 0.5,
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            if (isActive)
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: const Color(0xFF4CC9F0).withValues(alpha: 0.15),
                                  borderRadius: BorderRadius.circular(4),
                                ),
                                child: const Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    Icon(Icons.play_circle_rounded, size: 10, color: Color(0xFF4CC9F0)),
                                    SizedBox(width: 3),
                                    Text(
                                      'Actif',
                                      style: TextStyle(
                                        fontSize: 9,
                                        fontWeight: FontWeight.w800,
                                        color: Color(0xFF4CC9F0),
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            const SizedBox(width: 6),
                            Expanded(
                              child: Text(
                                r.title,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: TextStyle(
                                  fontWeight: FontWeight.w700,
                                  fontSize: 14,
                                  color: _isLight
                                      ? _textPrimary
                                      : (isPending || isActive
                                          ? Colors.white
                                          : _textPrimary),
                                ),
                              ),
                            ),
                          ],
                        ),
                        if (r.serviceTitle.isNotEmpty ||
                            r.providerName.isNotEmpty) ...[
                          const SizedBox(height: 3),
                          Text(
                            () {
                              final parts = <String>[];
                              if (r.serviceTitle.isNotEmpty) {
                                parts.add(r.serviceTitle);
                              }
                              if (r.providerName.isNotEmpty &&
                                  r.providerName.toLowerCase() !=
                                      r.serviceTitle.toLowerCase()) {
                                parts.add(r.providerName);
                              }
                              return parts.join('  ·  ');
                            }(),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontWeight: FontWeight.w600,
                              fontSize: 12.5,
                              color: _isLight
                                  ? _textPrimary
                                  : (isPending || isActive
                                      ? Colors.white.withValues(alpha: 0.82)
                                      : _textPrimary),
                            ),
                          ),
                        ],
                        const SizedBox(height: 4),
                        Text(
                          r.whenLabel,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: _isLight
                                ? _textSecondary
                                : (isPending || isActive
                                    ? Colors.white.withValues(alpha: 0.5)
                                    : _textSecondary),
                            fontSize: 12,
                          ),
                        ),
                        // Date prévue choisie par le client (bien visible).
                        if (r.scheduledDate.isNotEmpty) ...[
                          const SizedBox(height: 4),
                          Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(Icons.event_rounded,
                                  size: 13,
                                  color: (!_isLight && (isPending || isActive))
                                      ? const Color(0xFF7EC8E3)
                                      : const Color(0xFF0084D1)),
                              const SizedBox(width: 4),
                              Text(
                                'Prévu le ${r.scheduledDate.split('-').reversed.join('/')}',
                                style: TextStyle(
                                  fontSize: 12,
                                  fontWeight: FontWeight.w700,
                                  color: (!_isLight && (isPending || isActive))
                                      ? const Color(0xFF7EC8E3)
                                      : const Color(0xFF0084D1),
                                ),
                              ),
                            ],
                          ),
                        ],
                      ],
                    ),
                  ),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                    decoration: BoxDecoration(
                      color: (!_isLight && (isPending || isActive))
                          ? Colors.white.withValues(alpha: 0.08)
                          : isCancelled
                              ? const Color(0xFFEF4444).withValues(alpha: 0.08)
                              : const Color(0xFFE0F2FE),
                      borderRadius: BorderRadius.circular(8),
                    ),
                    child: Text(
                      _paymentLabelClient(r.paymentType),
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.w700,
                        color: (!_isLight && (isPending || isActive))
                            ? Colors.white.withValues(alpha: 0.6)
                            : isCancelled
                                ? const Color(0xFFEF4444)
                                : const Color(0xFF0369A1),
                      ),
                    ),
                  ),
                ],
              ),
            ),
            if (r.disputeOuverte) ...[
              const SizedBox(height: 8),
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 16),
                child: Row(
                  children: [
                    Icon(Icons.warning_rounded, size: 14, color: Colors.orange.shade700),
                    const SizedBox(width: 4),
                    Text(
                      'Litige signalé',
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.w700,
                        color: Colors.orange.shade700,
                      ),
                    ),
                  ],
                ),
              ),
            ],
            // Chrono de la prestation : live pendant l'intervention, durée
            // figée (preuve horodatée) une fois les travaux terminés.
            if (r.interventionStartedAt != null) ...[
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 4, 16, 0),
                child: BabifixPrestationTimer(
                  startedAt: r.interventionStartedAt,
                  endedAt: r.prestationTermineeAt,
                ),
              ),
            ],
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 10, 16, 14),
              child: Row(
                children: [
                  Text(
                    () {
                      final n = double.tryParse(r.amount) ?? 0;
                      if (n <= 0) {
                        return isDevis ? 'Devis à consulter' : 'Montant sur devis';
                      }
                      final formatted = formatFcfa(n.round());
                      return isDevis ? 'Devis · $formatted' : formatted;
                    }(),
                    style: TextStyle(
                      color: isPending
                          ? const Color(0xFFF59E0B)
                          : isActive
                              ? const Color(0xFF7EC8E3)
                              : _textSecondary,
                      fontWeight: FontWeight.w800,
                      fontSize: 16,
                      fontFeatures: BabifixDesign.tabularFigures,
                    ),
                  ),
                  const Spacer(),
                  _ReservationStatusPill(
                    status: r.status,
                    statusLabel: r.statusLabel,
                    isDevis: isDevis,
                  ),
                ],
              ),
            ),
            // Actions rapides
            if (showActions) ...[
              Divider(height: 1, color: BabifixDesign.borderOf(context)),
              Padding(
                padding: const EdgeInsets.fromLTRB(12, 8, 12, 10),
                child: Wrap(
                  spacing: 6,
                  runSpacing: 6,
                  children: [
                    if (r.canViewDevis || r.canAcceptDevis)
                      _QuickActionChip(
                        icon: Icons.description_outlined,
                        label: 'Consulter le devis',
                        isPrimary: r.canAcceptDevis,
                        onTap: () {
                          Navigator.of(context).push<void>(
                            babifixRoute(
                              (_) => DevisKanbanScreen(
                                reservationReference: r.reference,
                              ),
                            ),
                          );
                        },
                      ),
                    if (r.canConfirmService)
                      _QuickActionChip(
                        icon: Icons.check_circle_outline,
                        label: 'Confirmer',
                        isPrimary: true,
                        onTap: () {
                          Navigator.of(context).push<void>(
                            babifixRoute(
                              (_) => ConfirmCompletionScreen(
                                reservationReference: r.reference,
                              ),
                            ),
                          );
                        },
                      ),
                    // Mon journal : disponible dès que la prestation est terminée
                    _QuickActionChip(
                      icon: Icons.menu_book_outlined,
                      label: 'Mon journal',
                      color: const Color(0xFF0EA5E9),
                      onTap: () {
                        Navigator.of(context).push<void>(
                          babifixRoute(
                            (_) => ClientJournalScreen(
                              reservationReference: r.reference,
                            ),
                          ),
                        );
                      },
                    ),
                    // Reçu : final après paiement, ou APERÇU dès qu'un devis
                    // existe (le client peut voir le reçu AVANT d'accepter).
                    if (r.receiptAvailable || r.canViewDevis || r.canAcceptDevis)
                      _QuickActionChip(
                        icon: Icons.receipt_long_outlined,
                        label: r.receiptAvailable ? 'Reçu' : 'Aperçu reçu',
                        color: const Color(0xFF6366F1),
                        onTap: () {
                          Navigator.of(context).push<void>(
                            babifixRoute(
                              (_) => PremiumReceiptScreen(
                                reservationReference: r.reference,
                              ),
                            ),
                          );
                        },
                      ),
                    if (r.canPay)
                      _QuickActionChip(
                        icon: Icons.payment_rounded,
                        label: 'Payer',
                        isPrimary: true,
                        onTap: () {
                          if (r.id > 0) {
                            Navigator.of(context).push<void>(
                              babifixRoute(
                                (_) => PaymentScreen(
                                  reservationId: r.id,
                                  serviceTitle: r.title,
                                ),
                              ),
                            );
                          } else {
                            _openPostPrestationPaySheet(r);
                          }
                        },
                      ),
                    if (r.canPayCaution)
                      _QuickActionChip(
                        icon: Icons.home_repair_service_rounded,
                        label: 'Caution visite',
                        isPrimary: true,
                        onTap: () => _payCaution(r),
                      ),
                    if (r.canPayDeposit)
                      _QuickActionChip(
                        icon: Icons.download_rounded,
                        label: 'Acompte',
                        isPrimary: true,
                        onTap: () => _payDeposit(r),
                      ),
                    if (r.canPayRemainder)
                      _QuickActionChip(
                        icon: Icons.done_all_rounded,
                        label: 'Solde final',
                        isPrimary: true,
                        onTap: () => _payRemainder(r),
                      ),
                    if (r.needCashRemainder)
                      _QuickActionChip(
                        icon: Icons.money_rounded,
                        label: 'Régler en espèces',
                        isPrimary: true,
                        onTap: () {
                          showBabifixToast(
                            context,
                            type: BabifixToastType.info,
                            message: 'Payez le solde directement au prestataire en espèces.',
                          );
                        },
                      ),
                    if (r.canRate)
                      _QuickActionChip(
                        icon: r.rated ? Icons.star_rounded : Icons.star_outline_rounded,
                        label: r.rated ? 'Déjà noté' : 'Noter',
                        color: r.rated ? const Color(0xFFCBD5E1) : const Color(0xFF7C3AED),
                        onTap: r.rated ? null : () => _rateReservation(r),
                      ),
                  ],
                ),
              ),
              if (_canDeclareCash(r)) ...[
                const SizedBox(height: 6),
                Padding(
                  padding: const EdgeInsets.fromLTRB(12, 0, 12, 12),
                  child: BabifixSlideToConfirm(
                    key: ValueKey('cash_slide_${r.reference}'),
                    label: 'Glisser : j\'ai paye en especes',
                    confirmingLabel: 'Declaration en cours...',
                    confirmedLabel: 'Paiement declare',
                    color: const Color(0xFF059669),
                    icon: Icons.payments_rounded,
                    height: 54,
                    onConfirmed: () => _declareCashPayment(r),
                  ),
                ),
              ],
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildActualites() {
    return Column(
      children: [
        _buildTopBar('Actualites'),
        if (loadingRemote) const LinearProgressIndicator(minHeight: 2),
        Expanded(
          child: actualites.isEmpty
              ? RefreshIndicator(
                  onRefresh: _loadRemoteData,
                  child: ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(24, 40, 24, 120),
                    children: [
                      Icon(
                        Icons.article_outlined,
                        size: 72,
                        color: _textSecondary.withValues(alpha: 0.5),
                      ),
                      const SizedBox(height: 16),
                      Text(
                        'Aucune actualite publiee',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          fontSize: 20,
                          fontWeight: FontWeight.w800,
                          color: _textPrimary,
                        ),
                      ),
                      const SizedBox(height: 8),
                      Text(
                        'L\'equipe BABIFIX publiera ici les annonces et mises a jour.',
                        textAlign: TextAlign.center,
                        style: TextStyle(color: _textSecondary, height: 1.4),
                      ),
                    ],
                  ),
                )
              : RefreshIndicator(
                  onRefresh: _loadRemoteData,
                  child: ListView.builder(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(16, 0, 16, 120),
                    itemCount: actualites.length,
                    itemBuilder: (context, index) {
                      final a = actualites[index];
                      return Padding(
                        padding: const EdgeInsets.only(bottom: 12),
                        child: Material(
                          color: _cardBg,
                          borderRadius: BorderRadius.circular(16),
                          child: InkWell(
                            borderRadius: BorderRadius.circular(16),
                            onTap: () => _openActualiteDetail(a),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.stretch,
                              children: [
                                if (a.imageUrl.isNotEmpty)
                                  ClipRRect(
                                    borderRadius: const BorderRadius.vertical(
                                      top: Radius.circular(16),
                                    ),
                                    child: AspectRatio(
                                      aspectRatio: 16 / 9,
                                      child: Image.network(
                                        babifixResolveMediaUrl(a.imageUrl),
                                        fit: BoxFit.cover,
                                        errorBuilder: (_, __, ___) => Container(
                                          color: const Color(0xFFE2E8F0),
                                          child: const Icon(
                                            Icons.image_not_supported_outlined,
                                          ),
                                        ),
                                      ),
                                    ),
                                  ),
                                Padding(
                                  padding: const EdgeInsets.all(14),
                                  child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Text(
                                        a.categorieTag.replaceAll('_', ' '),
                                        style: TextStyle(
                                          fontSize: 0.75 * 16,
                                          fontWeight: FontWeight.w700,
                                          color: const Color(0xFF4CC9F0),
                                        ),
                                      ),
                                      const SizedBox(height: 6),
                                      Text(
                                        a.titre,
                                        style: TextStyle(
                                          fontSize: 18,
                                          fontWeight: FontWeight.w800,
                                          color: _textPrimary,
                                        ),
                                      ),
                                      const SizedBox(height: 8),
                                      Text(
                                        a.description,
                                        maxLines: 4,
                                        overflow: TextOverflow.ellipsis,
                                        style: TextStyle(
                                          color: _textSecondary,
                                          height: 1.4,
                                        ),
                                      ),
                                      const SizedBox(height: 6),
                                      Text(
                                        a.dateLabel,
                                        style: TextStyle(
                                          fontSize: 12,
                                          color: _textSecondary.withValues(
                                            alpha: 0.85,
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      );
                    },
                  ),
                ),
        ),
      ],
    );
  }

  Future<void> _openActualiteDetail(ClientActualiteItem a) async {
    final t = authToken;
    final isPublic = t == null;
    try {
      final uri = Uri.parse(
        '${babifixApiBaseUrl()}/api/${isPublic ? "public" : "client"}/actualites/${a.id}',
      );
      final res = await http.get(
        uri,
        headers: isPublic ? {} : {'Authorization': 'Bearer $t'},
      );
      if (res.statusCode != 200 || !mounted) return;
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      final item = data['item'] as Map<String, dynamic>? ?? {};
      final full = ClientActualiteItem(
        id: jsonInt(item['id']),
        titre: '${item['titre'] ?? ''}',
        description: '${item['description'] ?? ''}',
        imageUrl: babifixResolveMediaUrl('${item['image_url'] ?? ''}'),
        categorieTag: '${item['categorie_tag'] ?? ''}',
        dateLabel: '${item['date_publication'] ?? ''}'.split('T').first,
      );
      if (!mounted) return;
      context.push('/actualite/${full.id}', extra: full);
    } catch (_) {}
  }

  /// Explique le système d'escrow et affiche le détail du coffret séquestre client.
  Future<void> _showEscrowExplanation() async {
    if (!mounted) return;
    final lockedItems = reservations
        .where((r) => !r.fundsReleased && r.montantVerse > 0)
        .toList();
    final totalLocked = lockedItems
        .map((r) => r.montantVerse.round())
        .fold<int>(0, (sum, value) => sum + value);

    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: _isLight ? Colors.white : const Color(0xFF0E1D36),
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 14, 20, 20),
          child: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Center(
                  child: Container(
                    width: 40,
                    height: 4,
                    decoration: BoxDecoration(
                      color: _textSecondary.withValues(alpha: 0.35),
                      borderRadius: BorderRadius.circular(99),
                    ),
                  ),
                ),
                const SizedBox(height: 16),
                Row(
                  children: [
                    Container(
                      width: 42,
                      height: 42,
                      decoration: BoxDecoration(
                        color: const Color(0xFF22C55E).withValues(alpha: 0.14),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(
                          color: const Color(0xFF22C55E).withValues(alpha: 0.35),
                        ),
                      ),
                      child: const Icon(
                        Icons.verified_user_rounded,
                        color: Color(0xFF22C55E),
                        size: 22,
                      ),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Paiement Protege BABIFIX',
                            style: TextStyle(
                              fontWeight: FontWeight.w800,
                              color: _textPrimary,
                              fontSize: 17,
                            ),
                          ),
                          Text(
                            'Votre argent est garde en securite jusqu\'a la fin',
                            style: TextStyle(
                              color: _textSecondary,
                              fontSize: 12,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 16),
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: _isLight
                        ? const Color(0xFF0B1B34)
                        : const Color(0xFF071122),
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(
                      color: const Color(0xFF22C55E).withValues(alpha: 0.42),
                    ),
                  ),
                  child: Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text(
                            'FONDS BLOQUÉS EN GARANTIE',
                            style: TextStyle(
                              color: Color(0xFF94A3B8),
                              fontSize: 10,
                              fontWeight: FontWeight.w700,
                              letterSpacing: 0.9,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            totalLocked > 0
                                ? formatFcfa(totalLocked)
                                : '0 FCFA bloqué',
                            style: const TextStyle(
                              color: Colors.white,
                              fontSize: 22,
                              fontWeight: FontWeight.w900,
                              fontFeatures: BabifixDesign.tabularFigures,
                            ),
                          ),
                        ],
                      ),
                      Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 10, vertical: 5),
                        decoration: BoxDecoration(
                          color: const Color(0xFF22C55E).withValues(alpha: 0.16),
                          borderRadius: BorderRadius.circular(99),
                          border: Border.all(
                            color: const Color(0xFF22C55E).withValues(alpha: 0.4),
                          ),
                        ),
                        child: Text(
                          lockedItems.isEmpty
                              ? 'Bouclier prêt'
                              : '${lockedItems.length} mission${lockedItems.length > 1 ? "s" : ""}',
                          style: const TextStyle(
                            color: Color(0xFF4ADE80),
                            fontSize: 11.5,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
                if (lockedItems.isNotEmpty) ...[
                  const SizedBox(height: 14),
                  Text(
                    'MISSIONS ACTUELLEMENT PROTÉGÉES',
                    style: TextStyle(
                      color: _textSecondary,
                      fontSize: 10.5,
                      fontWeight: FontWeight.w800,
                      letterSpacing: 0.8,
                    ),
                  ),
                  const SizedBox(height: 8),
                  ...lockedItems.take(4).map((item) => Container(
                        margin: const EdgeInsets.only(bottom: 8),
                        padding: const EdgeInsets.symmetric(
                            horizontal: 12, vertical: 10),
                        decoration: BoxDecoration(
                          color: _isLight
                              ? const Color(0xFFF8FAFC)
                              : Colors.white.withValues(alpha: 0.05),
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(
                            color: _isLight
                                ? const Color(0xFFE2E8F0)
                                : Colors.white.withValues(alpha: 0.10),
                          ),
                        ),
                        child: Row(
                          children: [
                            const Icon(Icons.lock_clock_rounded,
                                size: 17, color: Color(0xFF22C55E)),
                            const SizedBox(width: 10),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    item.serviceTitle.isNotEmpty
                                        ? item.serviceTitle
                                        : 'Intervention BABIFIX',
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(
                                      color: _textPrimary,
                                      fontSize: 13,
                                      fontWeight: FontWeight.w700,
                                    ),
                                  ),
                                  Text(
                                    [
                                      if (item.providerName.isNotEmpty)
                                        item.providerName,
                                      if (item.reference.isNotEmpty)
                                        item.reference,
                                    ].join(' · '),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(
                                      color: _textSecondary,
                                      fontSize: 11,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                            const SizedBox(width: 8),
                            Text(
                              formatFcfa(item.montantVerse.round()),
                              style: TextStyle(
                                color: _textPrimary,
                                fontSize: 13,
                                fontWeight: FontWeight.w800,
                                fontFeatures: BabifixDesign.tabularFigures,
                              ),
                            ),
                          ],
                        ),
                      )),
                ],
                const SizedBox(height: 12),
                _escrowStep(
                    '1',
                    'Dépôt cantonné',
                    'Votre montant reste isolé chez BABIFIX : ni le client ni l\'artisan ne peuvent le retirer pendant le chantier.'),
                _escrowStep(
                    '2',
                    'Intervention tracée',
                    'Le prestataire exécute la prestation à l\'adresse prévue avec horodatage.'),
                _escrowStep(
                    '3',
                    'Validation & libération',
                    'Dès votre confirmation de fin de travaux, le net est transféré sur le Wallet du prestataire.'),
                const SizedBox(height: 10),
                Container(
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: const Color(0xFF22C55E).withValues(alpha: 0.10),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(
                      color: const Color(0xFF22C55E).withValues(alpha: 0.25),
                    ),
                  ),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Icon(Icons.gavel_rounded,
                          size: 18, color: Color(0xFF16A34A)),
                      const SizedBox(width: 9),
                      Expanded(
                        child: Text(
                          'En cas de litige, les fonds restent gelés automatiquement jusqu\'à l\'arbitrage BABIFIX sous 24 h.',
                          style: TextStyle(
                            color: _textPrimary,
                            fontSize: 12.5,
                            height: 1.4,
                            fontWeight: FontWeight.w500,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 16),
                FilledButton(
                  onPressed: () => Navigator.pop(ctx),
                  style: FilledButton.styleFrom(
                    backgroundColor: BabifixDesign.cyan,
                    foregroundColor: const Color(0xFF0B1B34),
                    padding: const EdgeInsets.symmetric(vertical: 14),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(14),
                    ),
                  ),
                  child: const Text(
                    'Compris',
                    style: TextStyle(fontWeight: FontWeight.w800),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _escrowStep(String n, String title, String desc) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 24,
            height: 24,
            decoration: const BoxDecoration(
              shape: BoxShape.circle,
              color: Color(0xFF4CC9F0),
            ),
            alignment: Alignment.center,
            child: Text(n,
                style: const TextStyle(
                    color: Color(0xFF0B1B34),
                    fontWeight: FontWeight.w900,
                    fontSize: 12)),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(title,
                    style: TextStyle(
                        color: _textPrimary,
                        fontWeight: FontWeight.w700,
                        fontSize: 13)),
                Text(desc,
                    style: TextStyle(
                        color: _textSecondary, fontSize: 12, height: 1.4)),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildProfile() {
    // « En cours » = réservation engagée mais pas encore terminée/annulée
    // (le statut brut n'est jamais littéralement « En cours » : c'est
    // INTERVENTION_EN_COURS, En attente client, Confirmee, DEVIS_ACCEPTE…).
    const _terminal = {'Terminée', 'Terminee', 'DONE', 'Annulee', 'Annulée'};
    const _devisPhase = {'DEMANDE_ENVOYEE', 'DEVIS_EN_COURS', 'DEVIS_ENVOYE'};
    final activeCount = reservations
        .where((r) =>
            !_terminal.contains(r.status) && !_devisPhase.contains(r.status))
        .length;
    final completedCount = reservations
        .where((r) => r.status == 'Terminée' || r.status == 'Terminee')
        .length;
    // « Bloqué » = somme des montants réellement séquestrés (payés en ligne,
    // pas encore libérés au prestataire).
    final totalEscrow = reservations
        .where((r) => !r.fundsReleased && r.montantVerse > 0)
        .map((r) => r.montantVerse.round())
        .fold<int>(0, (sum, value) => sum + value);

    final hasCompleteProfile = sessionLoggedIn &&
        profileName.isNotEmpty &&
        profileEmail.isNotEmpty &&
        profilePhone.isNotEmpty;

    return Column(
      children: [
        _buildTopBar('Profil'),
        Expanded(
          child: RefreshIndicator(
            onRefresh: _loadRemoteData,
            color: BabifixDesign.cyan,
            backgroundColor: _cardBg,
            child: ListView(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 120),
              physics: const AlwaysScrollableScrollPhysics(),
              children: [
                if (!sessionLoggedIn)
                  Container(
                    padding: const EdgeInsets.fromLTRB(20, 22, 20, 22),
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(20),
                      color: _isLight ? Colors.white : const Color(0xFF0B1B34),
                      border: Border.all(
                        color: _isLight
                            ? BabifixDesign.cyan.withValues(alpha: 0.45)
                            : Colors.white.withValues(alpha: 0.12),
                        width: _isLight ? 1.5 : 1.0,
                      ),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Container(
                              width: 56,
                              height: 56,
                              decoration: BoxDecoration(
                                shape: BoxShape.circle,
                                color: _isLight
                                    ? BabifixDesign.cyan.withValues(alpha: 0.14)
                                    : const Color(0xFF1B4B7C),
                              ),
                              child: Icon(
                                Icons.person_outline_rounded,
                                size: 28,
                                color: _isLight ? BabifixDesign.navy : Colors.white,
                              ),
                            ),
                            const SizedBox(width: 14),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    'Espace client BABIFIX',
                                    style: TextStyle(
                                      fontSize: 17,
                                      fontWeight: FontWeight.w800,
                                      color: _isLight
                                          ? BabifixDesign.navy
                                          : Colors.white,
                                    ),
                                  ),
                                  const SizedBox(height: 4),
                                  Text(
                                    'Connectez-vous ou créez un compte pour réserver et gérer vos informations.',
                                    style: TextStyle(
                                      color: _isLight
                                          ? const Color(0xFF475569)
                                          : Colors.white.withValues(alpha: 0.78),
                                      fontSize: 12.5,
                                      height: 1.35,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 16),
                        SizedBox(
                          width: double.infinity,
                          child: FilledButton.icon(
                            onPressed: _openAuth,
                            icon: const Icon(Icons.login_rounded, size: 18),
                            label: const Text(
                              'Se connecter / Créer un compte',
                              style: TextStyle(fontWeight: FontWeight.w800),
                            ),
                            style: FilledButton.styleFrom(
                              backgroundColor: BabifixDesign.navy,
                              foregroundColor: Colors.white,
                              padding: const EdgeInsets.symmetric(vertical: 14),
                              shape: RoundedRectangleBorder(
                                borderRadius: BorderRadius.circular(14),
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  )
                else
                // ── Hero card profil · adaptée au thème (Blanc / Clair / Bleu BABIFIX) ──
                Container(
                  padding: const EdgeInsets.fromLTRB(20, 22, 16, 20),
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(20),
                    color: _isLight ? Colors.white : const Color(0xFF0B1B34),
                    border: Border.all(
                      color: _isLight
                          ? BabifixDesign.cyan.withValues(alpha: 0.45)
                          : Colors.white.withValues(alpha: 0.12),
                      width: _isLight ? 1.5 : 1.0,
                    ),
                    boxShadow: [
                      BoxShadow(
                        color: _isLight
                            ? BabifixDesign.navy.withValues(alpha: 0.08)
                            : const Color(0x1A0F172A),
                        blurRadius: 14,
                        offset: const Offset(0, 6),
                      ),
                    ],
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          // Avatar plat avec bordure de marque
                          Container(
                            child: Container(
                              width: 72,
                              height: 72,
                              decoration: BoxDecoration(
                                shape: BoxShape.circle,
                                color: _isLight
                                    ? BabifixDesign.cyan.withValues(alpha: 0.16)
                                    : const Color(0xFF1B4B7C),
                                border: Border.all(
                                  color: _isLight
                                      ? BabifixDesign.cyan.withValues(alpha: 0.55)
                                      : Colors.white.withValues(alpha: 0.18),
                                  width: 2,
                                ),
                              ),
                              child: profileAvatarBytes != null
                                  ? ClipOval(
                                      child: Image.memory(
                                        profileAvatarBytes!,
                                        fit: BoxFit.cover,
                                        width: 72,
                                        height: 72,
                                      ),
                                    )
                                  : Center(
                                      child: Text(
                                        profileName.isNotEmpty
                                            ? profileName[0].toUpperCase()
                                            : '?',
                                        style: TextStyle(
                                          color: _isLight
                                              ? BabifixDesign.navy
                                              : Colors.white,
                                          fontSize: 28,
                                          fontWeight: FontWeight.w900,
                                        ),
                                      ),
                                    ),
                            ),
                          ),
                          const SizedBox(width: 16),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    Flexible(
                                      child: Text(
                                        profileName.isEmpty
                                            ? 'Mon compte'
                                            : profileName,
                                        style: TextStyle(
                                          fontSize: 18,
                                          fontWeight: FontWeight.w900,
                                          color: _isLight
                                              ? BabifixDesign.navy
                                              : Colors.white,
                                          letterSpacing: 0.2,
                                        ),
                                        maxLines: 1,
                                        overflow: TextOverflow.ellipsis,
                                      ),
                                    ),
                                    if (hasCompleteProfile) ...[
                                      const SizedBox(width: 6),
                                      Container(
                                        padding: const EdgeInsets.all(2),
                                        decoration: const BoxDecoration(
                                          shape: BoxShape.circle,
                                          color: Color(0xFF22C55E),
                                        ),
                                        child: const Icon(
                                          Icons.check_rounded,
                                          color: Colors.white,
                                          size: 12,
                                        ),
                                      ),
                                    ],
                                  ],
                                ),
                                const SizedBox(height: 4),
                                Text(
                                  profileEmail.isEmpty
                                      ? 'Connectez-vous ou créez un compte'
                                      : profileEmail,
                                  style: TextStyle(
                                    color: _isLight
                                        ? const Color(0xFF475569)
                                        : Colors.white.withValues(alpha: 0.78),
                                    fontSize: 12.5,
                                  ),
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                ),
                                if (profilePhone.isNotEmpty) ...[
                                  const SizedBox(height: 4),
                                  Row(
                                    children: [
                                      Icon(
                                        Icons.phone_rounded,
                                        size: 12,
                                        color: _isLight
                                            ? BabifixDesign.cyan
                                            : Colors.white.withValues(alpha: 0.7),
                                      ),
                                      const SizedBox(width: 4),
                                      Text(
                                        profilePhone,
                                        style: TextStyle(
                                          color: _isLight
                                              ? const Color(0xFF475569)
                                              : Colors.white.withValues(alpha: 0.78),
                                          fontSize: 12,
                                        ),
                                      ),
                                    ],
                                  ),
                                ],
                              ],
                            ),
                          ),
                          // Bouton édition discret en haut à droite
                          Material(
                            color: _isLight
                                ? BabifixDesign.cyan.withValues(alpha: 0.14)
                                : Colors.white.withValues(alpha: 0.12),
                            shape: const CircleBorder(),
                            child: InkWell(
                              onTap: _openEditProfile,
                              customBorder: const CircleBorder(),
                              child: Padding(
                                padding: const EdgeInsets.all(10),
                                child: Icon(
                                  Icons.edit_outlined,
                                  color: _isLight
                                      ? BabifixDesign.navy
                                      : Colors.white,
                                  size: 18,
                                ),
                              ),
                            ),
                          ),
                        ],
                      ),
                      if (sessionLoggedIn) ...[
                        const SizedBox(height: 18),
                        Row(
                          children: [
                            _HeroStat(
                              icon: Icons.event_available_rounded,
                              value: '${reservations.length}',
                              label: 'Réservations',
                            ),
                            const SizedBox(width: 10),
                            _HeroStat(
                              icon: Icons.pending_actions_rounded,
                              value: '$activeCount',
                              label: 'En cours',
                              accent: const Color(0xFFF59E0B),
                            ),
                            const SizedBox(width: 10),
                            _HeroStat(
                              icon: Icons.lock_clock_rounded,
                              value: totalEscrow > 0
                                  ? formatFcfa(totalEscrow)
                                  : '0 F',
                              label: 'Bloqué',
                              accent: const Color(0xFF22C55E),
                              valueFontSize: 13,
                            ),
                          ],
                        ),
                        const SizedBox(height: 14),
                        BabifixClientShieldCard(
                          holderName: profileName.isEmpty
                              ? 'Membre BABIFIX'
                              : profileName,
                          tierLabel: completedCount >= 10
                              ? 'Or'
                              : (completedCount >= 3 ? 'Argent' : 'Bronze'),
                          creditFcfa: totalEscrow.toDouble(),
                          points: completedCount * 25,
                          missionsCount: completedCount,
                          verifyQrUrl: _verifyQrUrl,
                          compact: true,
                          actionLabel: 'Mon Programme',
                          onTapAction: () {
                            Navigator.push(
                              context,
                              MaterialPageRoute(
                                builder: (_) => FideliteScreen(isLight: _isLight),
                              ),
                            );
                          },
                        ),
                        const SizedBox(height: 12),
                        GestureDetector(
                          onTap: _showEscrowExplanation,
                          child: Container(
                            padding: const EdgeInsets.all(14),
                            decoration: BoxDecoration(
                              color: _isLight
                                  ? const Color(0xFFF8FAFC)
                                  : const Color(0xFF102241),
                              borderRadius: BorderRadius.circular(15),
                              border: Border.all(
                                color: totalEscrow > 0
                                    ? const Color(0xFF22C55E)
                                        .withValues(alpha: 0.45)
                                    : (_isLight
                                        ? const Color(0xFFE2E8F0)
                                        : Colors.white.withValues(alpha: 0.14)),
                              ),
                            ),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    Container(
                                      width: 30,
                                      height: 30,
                                      decoration: BoxDecoration(
                                        color: const Color(0xFF22C55E)
                                            .withValues(alpha: 0.14),
                                        borderRadius: BorderRadius.circular(9),
                                      ),
                                      child: const Icon(
                                        Icons.verified_user_rounded,
                                        color: Color(0xFF22C55E),
                                        size: 16,
                                      ),
                                    ),
                                    const SizedBox(width: 10),
                                    Expanded(
                                      child: Column(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.start,
                                        children: [
                                          Text(
                                            'PAIEMENT PROTEGE CLIENT',
                                            style: TextStyle(
                                              color: _isLight
                                                  ? const Color(0xFF475569)
                                                  : const Color(0xFF94A3B8),
                                              fontSize: 10,
                                              fontWeight: FontWeight.w800,
                                              letterSpacing: 0.8,
                                            ),
                                          ),
                                          Text(
                                            totalEscrow > 0
                                                ? '${formatFcfa(totalEscrow)} bloqués en garantie'
                                                : 'Protection active · 0 F bloqué',
                                            style: TextStyle(
                                              color: _isLight
                                                  ? const Color(0xFF0F172A)
                                                  : Colors.white,
                                              fontSize: 14,
                                              fontWeight: FontWeight.w800,
                                              fontFeatures:
                                                  BabifixDesign.tabularFigures,
                                            ),
                                          ),
                                        ],
                                      ),
                                    ),
                                    Container(
                                      padding: const EdgeInsets.symmetric(
                                          horizontal: 8, vertical: 4),
                                      decoration: BoxDecoration(
                                        color: const Color(0xFF22C55E)
                                            .withValues(alpha: 0.14),
                                        borderRadius: BorderRadius.circular(99),
                                      ),
                                      child: const Text(
                                        'Protégé',
                                        style: TextStyle(
                                          color: Color(0xFF16A34A),
                                          fontSize: 10,
                                          fontWeight: FontWeight.w800,
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                                if (totalEscrow > 0) ...[
                                  const SizedBox(height: 10),
                                  ClipRRect(
                                    borderRadius: BorderRadius.circular(99),
                                    child: Row(
                                      children: [
                                        Expanded(
                                          flex: 2,
                                          child: Container(
                                            height: 5,
                                            color: const Color(0xFF22C55E),
                                          ),
                                        ),
                                        const SizedBox(width: 3),
                                        Expanded(
                                          flex: 2,
                                          child: Container(
                                            height: 5,
                                            color: const Color(0xFF4CC9F0),
                                          ),
                                        ),
                                        const SizedBox(width: 3),
                                        Expanded(
                                          flex: 1,
                                          child: Container(
                                            height: 5,
                                            color: _isLight
                                                ? const Color(0xFFCBD5E1)
                                                : Colors.white
                                                    .withValues(alpha: 0.16),
                                          ),
                                        ),
                                      ],
                                    ),
                                  ),
                                  const SizedBox(height: 7),
                                ],
                                Row(
                                  children: [
                                    Expanded(
                                      child: Text(
                                        totalEscrow > 0
                                            ? 'Dépôt isolé jusqu\'à votre confirmation de fin de travaux.'
                                            : 'Chaque acompte en ligne est stocké en sécurité avant versement.',
                                        style: TextStyle(
                                          color: _isLight
                                              ? const Color(0xFF475569)
                                              : Colors.white70,
                                          fontSize: 11.5,
                                          height: 1.35,
                                        ),
                                      ),
                                    ),
                                    const SizedBox(width: 8),
                                    Icon(
                                      Icons.arrow_forward_ios_rounded,
                                      size: 12,
                                      color: _isLight
                                          ? const Color(0xFF64748B)
                                          : Colors.white54,
                                    ),
                                  ],
                                ),
                              ],
                            ),
                          ),
                        ),
                        if (completedCount > 0) ...[
                          const SizedBox(height: 10),
                          Container(
                            padding: const EdgeInsets.symmetric(
                                horizontal: 12, vertical: 8),
                            decoration: BoxDecoration(
                              color: _isLight
                                  ? const Color(0xFFFFF7ED)
                                  : Colors.white.withValues(alpha: 0.08),
                              borderRadius: BorderRadius.circular(10),
                              border: Border.all(
                                color: _isLight
                                    ? BabifixDesign.ciOrange.withValues(alpha: 0.35)
                                    : Colors.white.withValues(alpha: 0.12),
                              ),
                            ),
                            child: Row(
                              children: [
                                const Icon(
                                  Icons.workspace_premium_rounded,
                                  color: Color(0xFFF59E0B),
                                  size: 16,
                                ),
                                const SizedBox(width: 8),
                                Text(
                                  '$completedCount chantier${completedCount > 1 ? "s" : ""} terminé${completedCount > 1 ? "s" : ""} avec BABIFIX',
                                  style: TextStyle(
                                    color: _isLight
                                        ? const Color(0xFF0F172A)
                                        : Colors.white,
                                    fontSize: 12,
                                    fontWeight: FontWeight.w600,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ],
                      ],
                    ],
                  ),
                ),
                if (sessionLoggedIn) ...[
                  // ── Section : Mon Compte ─────────────────────────────
                  const SizedBox(height: 20),
                  _SectionLabel(label: 'MON COMPTE', icon: Icons.person_rounded, color: BabifixDesign.cyan, isLight: _isLight),
                  const SizedBox(height: 8),
                  _PremiumActionTile(
                    icon: Icons.person_outline_rounded,
                    title: 'Modifier le profil',
                    subtitle: 'Photo, nom, coordonnees',
                    onTap: _openEditProfile,
                  ),
                  const SizedBox(height: 8),
                  _PremiumActionTile(
                    icon: Icons.location_on_outlined,
                    title: 'Mes adresses',
                    subtitle: 'Maison, bureau… pour réserver au bon endroit',
                    onTap: () async {
                      if (!await _ensureAuthOrPrompt('gérer vos adresses')) {
                        return;
                      }
                      if (!mounted) return;
                      Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => const MyAddressesScreen(),
                        ),
                      );
                    },
                  ),
                  const SizedBox(height: 8),
                  _PremiumActionTile(
                    icon: Icons.chat_bubble_outline_rounded,
                    title: 'Messages',
                    subtitle: 'Échanger avec vos prestataires',
                    onTap: _openMessages,
                  ),
                  const SizedBox(height: 8),
                  _PremiumActionTile(
                    icon: Icons.emoji_events_rounded,
                    title: 'Mon Programme',
                    subtitle: 'Fidélité, garanties & parrainage',
                    onTap: () async {
                      if (!await _ensureAuthOrPrompt(
                          'accéder à votre programme de fidélité')) {
                        return;
                      }
                      if (!mounted) return;
                      Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => FideliteScreen(isLight: _isLight),
                        ),
                      );
                    },
                  ),
                  const SizedBox(height: 8),
                  _PremiumActionTile(
                    icon: Icons.gavel_rounded,
                    title: 'Mes litiges',
                    subtitle: 'Suivre l\'état de vos signalements',
                    onTap: () async {
                      if (!await _ensureAuthOrPrompt('voir vos litiges')) return;
                      if (!mounted) return;
                      Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => const MyDisputesScreen(),
                        ),
                      );
                    },
                  ),
                ],

                // ── Section : Preferences ─────────────────────────────
                const SizedBox(height: 20),
                _SectionLabel(label: 'PRÉFÉRENCES', icon: Icons.palette_outlined, color: const Color(0xFF7C3AED), isLight: _isLight),
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                  decoration: BoxDecoration(
                    color: _cardBg,
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(color: _isLight ? const Color(0x10000000) : const Color(0x18FFFFFF)),
                  ),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Row(children: [
                      Container(
                        width: 40, height: 40,
                        decoration: BoxDecoration(shape: BoxShape.circle, color: const Color(0xFF7C3AED).withValues(alpha: 0.12)),
                        child: const Icon(Icons.brightness_6_rounded, color: Color(0xFF7C3AED), size: 20),
                      ),
                      const SizedBox(width: 12),
                      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text("Theme d'affichage", style: TextStyle(fontWeight: FontWeight.w700, color: _textPrimary, fontSize: 14)),
                        Text(
                          switch (widget.paletteMode) {
                            AppPaletteMode.white => 'Blanc (actif)',
                            AppPaletteMode.blue => 'Bleu BABIFIX (actif)',
                            AppPaletteMode.light => 'Clair (actif)',
                          },
                          style: TextStyle(color: _textSecondary, fontSize: 12),
                        ),
                      ])),
                    ]),
                    const SizedBox(height: 12),
                    Wrap(spacing: 8, runSpacing: 8, children: [
                      for (final m in const [
                        (AppPaletteMode.white, 'Blanc'),
                        (AppPaletteMode.light, 'Clair'),
                        (AppPaletteMode.blue, 'Bleu BABIFIX'),
                      ])
                        ChoiceChip(
                          label: Text(m.$2),
                          selected: widget.paletteMode == m.$1,
                          onSelected: (_) => widget.onPaletteChanged(m.$1),
                        ),
                    ]),
                  ]),
                ),

                // ── Section : Securite ────────────────────────────────
                const SizedBox(height: 20),
                _SectionLabel(label: 'SÉCURITÉ', icon: Icons.lock_outline_rounded, color: const Color(0xFFF59E0B), isLight: _isLight),
                const SizedBox(height: 8),
                _PremiumActionTile(
                  icon: Icons.fingerprint_rounded,
                  title: 'Connexion biométrique',
                  subtitle: 'Face ID / Empreinte pour accéder rapidement',
                  onTap: _openBiometricSettings,
                ),
                const SizedBox(height: 8),
                _PremiumActionTile(
                  icon: Icons.lock_outline_rounded,
                  title: 'Changer le mot de passe',
                  subtitle: 'Modifier votre mot de passe de connexion',
                  onTap: _openForgotPassword,
                ),

                // ── Section : Support & Aide ─────────────────────────
                const SizedBox(height: 20),
                _SectionLabel(label: 'SUPPORT & AIDE', icon: Icons.support_agent_rounded, color: const Color(0xFF22C55E), isLight: _isLight),
                const SizedBox(height: 8),
                _PremiumActionTile(
                  icon: Icons.support_agent_rounded,
                  title: "Contacter l\'administrateur",
                  subtitle: contactAdminEmail.isEmpty ? 'Email support BABIFIX' : contactAdminEmail,
                  onTap: _contactAdminMail,
                ),
                const SizedBox(height: 8),
                _PremiumActionTile(
                  icon: Icons.help_center_outlined,
                  title: 'FAQ & aide',
                  subtitle: 'Guide reservation, paiement, avis',
                  onTap: _showHelpSheet,
                ),
                const SizedBox(height: 8),
                _PremiumActionTile(
                  icon: Icons.info_outline_rounded,
                  title: 'À propos de BABIFIX',
                  subtitle: 'Version, mentions legales et support',
                  onTap: () => showAboutDialog(
                    context: context,
                    applicationName: 'BABIFIX',
                    applicationVersion: '1.0.0',
                    applicationIcon: const CircleAvatar(backgroundImage: AssetImage(_logoAsset)),
                    children: const [Text('Plateforme premium de services a domicile avec reservation et paiement securise.')],
                  ),
                ),

                // ── Section : Legal ───────────────────────────────────
                const SizedBox(height: 20),
                _SectionLabel(label: 'LÉGAL', icon: Icons.description_outlined, color: const Color(0xFF64748B), isLight: _isLight),
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                  decoration: BoxDecoration(
                    color: _cardBg,
                    borderRadius: BorderRadius.circular(18),
                    border: Border.all(color: _isLight ? const Color(0x10000000) : const Color(0x18FFFFFF)),
                  ),
                  child: Row(
                    mainAxisAlignment: MainAxisAlignment.spaceAround,
                    children: [
                      _LegalLink(label: 'CGU', icon: Icons.description_outlined, isLight: _isLight,
                          onTap: () => _launchUrl('https://babifix.ci/cgu')),
                      _VerticalDivider(isLight: _isLight),
                      _LegalLink(label: 'Confidentialite', icon: Icons.privacy_tip_outlined, isLight: _isLight,
                          onTap: () => _launchUrl('https://babifix.ci/privacy')),
                      _VerticalDivider(isLight: _isLight),
                      _LegalLink(label: 'Aide', icon: Icons.help_outline_rounded, isLight: _isLight,
                          onTap: _showHelpSheet),
                    ],
                  ),
                ),

                // ── Badge BABIFIX Protect ─────────────────────────────
                const SizedBox(height: 16),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(16),
                    color: _isWhite ? Colors.white : null,
                    gradient: _isWhite
                        ? null
                        : LinearGradient(
                            colors: _isLight
                                ? const [Color(0xFFF0FDF4), Color(0xFFDCFCE7)]
                                : const [Color(0xFF052010), Color(0xFF073318)],
                          ),
                    border: Border.all(color: _isLight ? const Color(0xFF86EFAC) : const Color(0x3322C55E)),
                  ),
                  child: Row(
                    children: [
                      const Icon(Icons.verified_user_rounded, color: Color(0xFF22C55E), size: 22),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              'BABIFIX Protect',
                              style: TextStyle(
                                fontWeight: FontWeight.w800,
                                color: _textPrimary,
                                fontSize: 13,
                              ),
                            ),
                            Text(
                              'Paiement securise · Prestataires verifies · Support 7j/7',
                              style: TextStyle(
                                color: _textSecondary,
                                fontSize: 11,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),

                // ── Zone Deconnexion ──────────────────────────────────
                const SizedBox(height: 20),
                if (sessionLoggedIn) ...[
                  Container(
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(18),
                      border: Border.all(color: const Color(0xFFEF4444).withValues(alpha: 0.3)),
                      color: _isWhite ? Colors.white : null,
                      gradient: _isWhite
                          ? null
                          : LinearGradient(
                              colors: _isLight
                                  ? const [Color(0xFFFFF5F5), Color(0xFFFFEBEB)]
                                  : const [Color(0xFF1A0808), Color(0xFF220E0E)],
                            ),
                    ),
                    child: Material(
                      color: Colors.transparent,
                      borderRadius: BorderRadius.circular(18),
                      child: InkWell(
                        onTap: _logout,
                        borderRadius: BorderRadius.circular(18),
                        child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Row(children: [
                            Container(
                              width: 40, height: 40,
                              decoration: BoxDecoration(shape: BoxShape.circle, color: const Color(0xFFEF4444).withValues(alpha: 0.12)),
                              child: const Icon(Icons.logout_rounded, color: Color(0xFFEF4444), size: 20),
                            ),
                            const SizedBox(width: 12),
                            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                              const Text('Deconnexion', style: TextStyle(fontWeight: FontWeight.w800, color: Color(0xFFEF4444), fontSize: 14)),
                              Text('Quitter ce compte sur cet appareil', style: TextStyle(color: const Color(0xFFEF4444).withValues(alpha: 0.7), fontSize: 12)),
                            ])),
                            const Icon(Icons.chevron_right_rounded, color: Color(0xFFEF4444)),
                          ]),
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(height: 8),
                  Center(
                    child: TextButton.icon(
                      onPressed: _deleteAccount,
                      icon: Icon(Icons.delete_forever_rounded,
                          size: 16,
                          color: const Color(0xFFEF4444).withValues(alpha: 0.8)),
                      label: Text('Supprimer mon compte',
                          style: TextStyle(
                              fontSize: 12.5,
                              fontWeight: FontWeight.w600,
                              color: const Color(0xFFEF4444).withValues(alpha: 0.8))),
                    ),
                  ),
                  Center(
                    child: Wrap(
                      alignment: WrapAlignment.center,
                      spacing: 4,
                      children: [
                        TextButton(
                          onPressed: () =>
                              _launchUrl('https://babifix.ci/confidentialite/'),
                          child: const Text('Confidentialité',
                              style: TextStyle(
                                  fontSize: 11.5, color: Color(0xFF94A3B8))),
                        ),
                        const Text('·',
                            style: TextStyle(color: Color(0xFF94A3B8))),
                        TextButton(
                          onPressed: () => _launchUrl('https://babifix.ci/cgu/'),
                          child: const Text('CGU',
                              style: TextStyle(
                                  fontSize: 11.5, color: Color(0xFF94A3B8))),
                        ),
                      ],
                    ),
                  ),
                ]
                else
                  Container(
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(18),
                      border: Border.all(color: BabifixDesign.cyan.withValues(alpha: 0.3)),
                      color: _isWhite ? Colors.white : null,
                      gradient: _isWhite
                          ? null
                          : LinearGradient(
                              colors: _isLight
                                  ? const [Color(0xFFEFFAFF), Color(0xFFE0F7FE)]
                                  : const [Color(0xFF071523), Color(0xFF0B2035)],
                            ),
                    ),
                    child: Material(
                      color: Colors.transparent,
                      borderRadius: BorderRadius.circular(18),
                      child: InkWell(
                        onTap: _openAuth,
                        borderRadius: BorderRadius.circular(18),
                        child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Row(children: [
                            Container(
                              width: 40, height: 40,
                              decoration: BoxDecoration(shape: BoxShape.circle, color: BabifixDesign.cyan.withValues(alpha: 0.12)),
                              child: const Icon(Icons.login_rounded, color: Color(0xFF4CC9F0), size: 20),
                            ),
                            const SizedBox(width: 12),
                            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                              const Text('Connexion', style: TextStyle(fontWeight: FontWeight.w800, color: Color(0xFF4CC9F0), fontSize: 14)),
                              Text('Se connecter ou creer un compte', style: TextStyle(color: _textSecondary, fontSize: 12)),
                            ])),
                            const Icon(Icons.chevron_right_rounded, color: Color(0xFF4CC9F0)),
                          ]),
                        ),
                      ),
                    ),
                  ),
                const SizedBox(height: 16),
                Center(
                  child: Text(
                    "BABIFIX v1.0.0 · Abidjan, Cote d'Ivoire",
                    style: TextStyle(fontSize: 11, color: _textSecondary.withValues(alpha: 0.5)),
                  ),
                ),
              ],
            ),
          ), // RefreshIndicator
        ),
      ],
    );
  }

  Future<void> _initSession() async {
    final logged = await BabifixUserStore.isLoggedIn();
    authToken = logged ? await BabifixUserStore.getApiToken() : null;
    // PRIORITÉ : charger les données tout de suite. On ne bloque JAMAIS le
    // chargement de l'écran derrière l'enregistrement FCM ou LiveKit (qui
    // peuvent traîner/échouer au réveil du serveur).
    await _loadRemoteData();
    // Le reste en best-effort, non bloquant (erreurs ignorées).
    if (authToken != null) {
      BabifixFcm.registerTokenWithBackend(authToken!).catchError((_) {});
      _syncClientServerNotifications().catchError((_) {});
    }
    _initLiveKitForClientIfNeeded(authToken, context).catchError((_) {});
    _refreshUnreadChat().catchError((_) {});
    _attachClientRealtime().catchError((_) {});
  }

  Future<void> _loadRemoteData() async {
    if (mounted) setState(() => loadingRemote = true);

    // try/finally : quoi qu'il arrive (timeout, erreur réseau, cold start),
    // on éteint TOUJOURS le loader → l'app ne reste jamais figée sur l'écran vide.
    try {
      // Chargements EN PARALLÈLE : chaque bloc a son propre try/catch + timeout.
      // Avant, c'était séquentiel → la demande de permission GPS (dans
      // _loadPublicProviders) bloquait le chargement des actualités/catégories
      // tant que l'utilisateur n'avait pas répondu au dialogue. En parallèle,
      // les catégories et actualités s'affichent même si le GPS est en attente.
      final futures = <Future<void>>[
        _loadPublicCategories(),
        _loadPublicProviders(forceUpdate: true),
      ];
      if (authToken != null) {
        futures.add(_loadClientHomeData());
      } else {
        futures.add(_loadPublicActualites());
      }
      // Demande de localisation EN ARRIÈRE-PLAN (le dialogue système apparaît)
      // SANS bloquer l'affichage des prestataires. Une fois accordée, on
      // recharge la liste avec les distances.
      _requestLocationInBackground();
      await Future.wait(futures);
    } catch (e) {
      debugPrint('BABIFIX: _loadRemoteData error: $e');
    } finally {
      if (mounted) {
        setState(() => loadingRemote = false);
        Future.delayed(const Duration(milliseconds: 600), () {
          if (mounted) setState(() => _showEmptyAfterDelay = true);
        });
        // COLD START : si rien n'a chargé (serveur Render endormi → tous les
        // appels ont timeout au 1er essai), on retente automatiquement quelques
        // fois. Le serveur se réveille en ~10-50 s ; sans ce retry l'app restait
        // « vide » jusqu'à ce que l'utilisateur tire pour rafraîchir.
        _remoteLoadAttempts++;
        final rienCharge = services.isEmpty && categoryTabs.length <= 1;
        if (rienCharge && _remoteLoadAttempts < 4) {
          final delay = Duration(seconds: 3 * _remoteLoadAttempts);
          debugPrint('BABIFIX: rien chargé (essai $_remoteLoadAttempts) → retry dans ${delay.inSeconds}s');
          Future.delayed(delay, () {
            if (mounted) _loadRemoteData();
          });
        } else if (!rienCharge) {
          _remoteLoadAttempts = 0; // reset une fois des données obtenues
        }
      }
    }
  }

  /// Charge les prestataires publics sans authentification.
  /// Si la permission GPS est déjà accordée, filtre par position en temps réel.
  /// Si [forceUpdate] est true, met à jour services même si déjà chargés.
  // Demande la permission de localisation EN ARRIÈRE-PLAN (le dialogue système
  // apparaît) sans bloquer l'affichage. Si l'utilisateur accorde, on recharge
  // les prestataires pour renseigner les distances. Ne JAMAIS attendre ceci
  // dans le chemin critique d'affichage.
  bool _locationAsked = false;
  Future<void> _requestLocationInBackground() async {
    if (_locationAsked) return;
    _locationAsked = true;
    try {
      var perm = await Geolocator.checkPermission();
      if (perm == LocationPermission.denied) {
        perm = await Geolocator.requestPermission(); // ← dialogue système
      }
      final ok = perm == LocationPermission.always ||
          perm == LocationPermission.whileInUse;
      if (ok && mounted) {
        // On récupère une position FRAÎCHE en arrière-plan (réchauffe le cache
        // que lira ensuite _loadPublicProviders), sans bloquer l'affichage déjà
        // fait. Puis on recharge pour renseigner les distances.
        try {
          await Geolocator.getCurrentPosition(
            locationSettings: const LocationSettings(
              accuracy: LocationAccuracy.high,
            ),
          ).timeout(const Duration(seconds: 12));
        } catch (_) {/* pas grave : la liste est déjà affichée */}
        if (mounted) await _loadPublicProviders(forceUpdate: true);
      }
    } catch (_) {}
  }

  Future<void> _loadPublicProviders({int? categoryId, bool forceUpdate = false}) async {
    try {
      final base = babifixApiBaseUrl();
      final params = <String, String>{};

      // Filtrer par catégorie si spécifié
      if (categoryId != null) {
        params['category'] = categoryId.toString();
      }

      // Ajouter les coordonnées GPS si la permission est déjà accordée (non bloquant).
      // On vérifie via Geolocator (le plugin qui sert réellement le GPS) — son
      // check est plus fiable que permission_handler côté émulateur / certains
      // ROM Android où les deux plugins peuvent désynchroniser leur état.
      try {
        debugPrint('BABIFIX-GPS: STEP 1 checkPermission()');
        final gperm = await Geolocator.checkPermission();
        debugPrint('BABIFIX-GPS: STEP 1 result = $gperm');
        // IMPORTANT : on NE DEMANDE PAS la permission ici. Le dialogue système
        // bloquait le chargement des prestataires tant que l'utilisateur n'avait
        // pas répondu (→ catégories visibles mais prestataires absents). On
        // utilise le GPS uniquement s'il est DÉJÀ accordé ; la demande se fait à
        // l'ouverture de la carte « Prestataires près de moi ».
        final gpsOK = gperm == LocationPermission.always
            || gperm == LocationPermission.whileInUse;
        debugPrint('BABIFIX-GPS: STEP 3 gpsOK=$gpsOK');
        if (gpsOK) {
          // IMPORTANT : ici on n'utilise QUE la position en CACHE (instantanée).
          // On NE fait PLUS de getCurrentPosition (qui pouvait bloquer ~12 s sur
          // émulateur) → les prestataires s'affichent TOUT DE SUITE. La position
          // fraîche est récupérée séparément en arrière-plan
          // (_requestLocationInBackground) puis la liste se recharge.
          debugPrint('BABIFIX-GPS: STEP 4 getLastKnownPosition (cache only)...');
          final Position? pos = await Geolocator.getLastKnownPosition();
          // On n'utilise la position que si elle est en Côte d'Ivoire.
          if (pos != null && isInCotedIvoire(pos.latitude, pos.longitude)) {
            params['lat'] = pos.latitude.toStringAsFixed(6);
            params['lon'] = pos.longitude.toStringAsFixed(6);
            params['radius'] = 'auto';
            debugPrint('BABIFIX: position GPS cache (${params['lat']}, ${params['lon']}) radius=auto');
          }
        }
      } catch (e) {
        debugPrint('BABIFIX-GPS: EXCEPTION $e');
      }

      // Repli sans GPS : si aucune position n'a pu être obtenue (permission
      // refusée, GPS coupé), on utilise l'adresse enregistrée au profil pour
      // calculer quand même la distance en km vers les prestataires.
      if (!params.containsKey('lat')) {
        final saved = await BabifixUserStore.loadAddressCoords();
        if (saved != null) {
          params['lat'] = saved.lat.toStringAsFixed(6);
          params['lon'] = saved.lng.toStringAsFixed(6);
          params['radius'] = 'auto';
          debugPrint('BABIFIX-GPS: repli adresse enregistrée (${params['lat']}, ${params['lon']})');
        }
      }

      final uri = Uri.parse('$base/api/public/providers/').replace(queryParameters: params);
      debugPrint('BABIFIX: Fetching providers from: $uri');
      final pres = await http.get(uri).timeout(const Duration(seconds: 15));
      if (pres.statusCode == 200) {
        final pdata = jsonDecode(pres.body) as Map<String, dynamic>;
        final rows = (pdata['providers'] as List<dynamic>? ?? []);
        debugPrint('BABIFIX: Found ${rows.length} providers');

        // Rayon adaptatif backend : on lit ce que le serveur a réellement utilisé.
        final ru = pdata['radius_used'];
        if (ru is num) _radiusUsedKm = ru.toDouble();
        _radiusAdaptive = pdata['radius_adaptive'] == true;

        final rp = rows.map((x) {
          final dk = jsonDoubleNullable(x['distance_km']);
          return RecentProviderCard(
            id: jsonInt(x['id']),
            nom: '${x['nom'] ?? ''}',
            specialite: '${x['specialite'] ?? ''}',
            ville: '${x['ville'] ?? ''}',
            imageUrl: babifixResolveMediaUrl(
              '${x['photo_portrait_url'] ?? x['image_url'] ?? ''}',
            ),
            tarif: null,
            disponible: x['disponible'] != false,
            distanceKm: dk,
            premiumTier: '${x['premium_tier'] ?? 'standard'}',
            premiumBadge: '${x['premium_badge'] ?? ''}',
            averageRating: jsonDouble(x['average_rating']),
            ratingCount: jsonInt(x['rating_count']),
            isCertified: x['is_certified'] == true,
            palier: '${x['palier'] ?? 'PALIER_1_PROXIMITE'}',
            palierLabel: '${x['palier_label'] ?? 'Artisan terrain'}',
            eliteScore: jsonDouble(x['elite_score']),
            trustReasons: (x['trust_reasons'] as List<dynamic>? ?? const [])
                .map((e) => '$e')
                .where((e) => e.trim().isNotEmpty)
                .toList(),
            casierVerifie: x['casier_verifie'] == true,
            regimeKyc: '${x['regime_kyc'] ?? 'STANDARD_TERRAIN'}',
            avgResponseMin: jsonIntNullable(x['avg_response_min']),
            completedJobs: jsonInt(x['completed_jobs']),
          );
        }).toList();

        // Convertir aussi en ClientService pour l'onglet Services (fallback sans auth)
        final publicServices = rp.map((p) {
          final raw = rows.firstWhere(
            (r) => jsonInt(r['id']) == p.id,
            orElse: () => <String, dynamic>{},
          );
          final catName = '${raw['category_nom'] ?? ''}'.trim();
          return ClientService(
            title: p.nom,
            category: catName.isNotEmpty ? catName : p.specialite,
            duration: p.palierLabel,
            price: 0,
            rating: p.averageRating,
            ratingCount: p.ratingCount,
            verified: true,
            isCertified: p.isCertified,
            palierLabel: p.palierLabel,
            premiumTier: p.premiumTier,
            eliteScore: p.eliteScore,
            trustReasons: p.trustReasons,
            ville: p.ville,
            casierVerifie: p.casierVerifie,
            regimeKyc: p.regimeKyc,
            avgResponseMin: p.avgResponseMin,
            completedJobs: p.completedJobs,
            color: const Color(0xFF0284c7),
            imageUrl: p.imageUrl.isNotEmpty
                ? p.imageUrl
                : 'assets/images/service-plomberie.jpg',
            providerId: p.id,
            distanceKm: p.distanceKm,
            disponible: p.disponible,
            premiumBadge: p.premiumBadge,
          );
        }).toList();

        if (mounted) {
          setState(() {
            recentProviders = rp;
            // Met à jour services si forceUpdate (refresh/realtime) ou si pas encore chargés
            if (forceUpdate || services.isEmpty) {
              services = publicServices;
            }
          });
        }
      }
    } catch (e) {
      debugPrint('BABIFIX: Error loading providers: $e');
    }
  }

  Future<void> _loadPublicCategories() async {
    try {
      final base = babifixApiBaseUrl();
      final url = '$base/api/public/categories/';
      debugPrint('BABIFIX: _loadPublicCategories START');
      final cres = await http.get(Uri.parse(url)).timeout(const Duration(seconds: 18));
      debugPrint('BABIFIX: Categories response status: ${cres.statusCode}');
      if (cres.statusCode == 200) {
        final cdata = jsonDecode(cres.body) as Map<String, dynamic>;
        final rows = (cdata['categories'] as List<dynamic>? ?? []);
        debugPrint('BABIFIX: Found ${rows.length} categories');

        List<CategoryTab> nextTabs = const [
          CategoryTab(
            icon: Icons.grid_view_rounded,
            label: 'Tous',
            filterKey: 'TOUS',
          ),
        ];

        for (final raw in rows) {
          final m = raw as Map<String, dynamic>;
          final nom = '${m['nom'] ?? m['name'] ?? ''}'.trim();
          if (nom.isEmpty) continue;
          // Filtre : on cache les catégories sans aucun prestataire (UX propre).
          final pc = m['providers_count'];
          if (pc is num && pc <= 0) continue;
          final fk = babifixCategoryFilterKey(nom);
          final iconSlug = '${m['icone_slug'] ?? ''}'.trim();
          final iconUrl = '${m['icone_url'] ?? ''}'.trim();
          nextTabs = [
            ...nextTabs,
            CategoryTab(
              iconeSlug: iconSlug,
              iconNetworkUrl: iconUrl.isNotEmpty
                  ? babifixResolveMediaUrl(iconUrl)
                  : null,
              label: nom,
              filterKey: fk,
              groupe: '${m['groupe'] ?? 'Maison & Services'}',
              regimeKyc: '${m['regime_kyc'] ?? 'STANDARD_TERRAIN'}',
              searchKeywords: (m['search_keywords'] is List)
                  ? (m['search_keywords'] as List)
                        .map((e) => '$e'.trim())
                        .where((e) => e.isNotEmpty)
                        .join(' ')
                  : '${m['search_keywords'] ?? ''}',
            ),
          ];
        }

        if (mounted) {
          setState(() {
            categoryTabs = nextTabs;
            if (categoryIndex >= categoryTabs.length) {
              categoryIndex = 0;
            }
          });
        }
      }
    } catch (e) {
      debugPrint('BABIFIX: Error loading categories: $e');
    }
    // Note : le loader est éteint par le finally de _loadRemoteData.
  }

  Future<void> _loadPublicActualites() async {
    try {
      final base = babifixApiBaseUrl();
      final url = '$base/api/public/actualites';
      final res = await http.get(Uri.parse(url)).timeout(const Duration(seconds: 18));
      if (res.statusCode == 200 && mounted) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final items = (data['items'] as List<dynamic>? ?? []).cast<Map<String, dynamic>>();
        setState(() {
          actualites = items.map((m) => ClientActualiteItem(
            id: jsonInt(m['id']),
            titre: '${m['titre'] ?? ''}',
            description: '${m['description'] ?? ''}',
            imageUrl: babifixResolveMediaUrl('${m['image_url'] ?? ''}'),
            categorieTag: '${m['categorie_tag'] ?? ''}',
            dateLabel: '${m['date_publication'] ?? ''}'.split('T').first,
          )).toList();
        });
      }
    } catch (_) {}
  }

  Future<void> _loadClientHomeData() async {
    try {
      final base = babifixApiBaseUrl();
      final params = <String, String>{};
      try {
        final gperm = await Geolocator.checkPermission();
        if (gperm == LocationPermission.always || gperm == LocationPermission.whileInUse) {
          final Position? pos = await Geolocator.getLastKnownPosition();
          if (pos != null && isInCotedIvoire(pos.latitude, pos.longitude)) {
            params['lat'] = pos.latitude.toStringAsFixed(6);
            params['lon'] = pos.longitude.toStringAsFixed(6);
          } else {
            // Hors CI (emulateur) ou pas encore de cache GPS : adresse enregistree instantanee,
            // et acquisition GPS fraiche en arriere-plan pour ne jamais figer le chargement 12 s.
            final saved = await BabifixUserStore.loadAddressCoords();
            if (saved != null) {
              params['lat'] = saved.lat.toStringAsFixed(6);
              params['lon'] = saved.lng.toStringAsFixed(6);
            }
            unawaited(_requestLocationInBackground());
          }
        } else {
          final saved = await BabifixUserStore.loadAddressCoords();
          if (saved != null) {
            params['lat'] = saved.lat.toStringAsFixed(6);
            params['lon'] = saved.lng.toStringAsFixed(6);
          }
        }
      } catch (_) {
        final saved = await BabifixUserStore.loadAddressCoords();
        if (saved != null) {
          params['lat'] = saved.lat.toStringAsFixed(6);
          params['lon'] = saved.lng.toStringAsFixed(6);
        }
      }
      final uri = Uri.parse('$base/api/client/home').replace(queryParameters: params.isNotEmpty ? params : null);
      final res = await BabifixUserStore.authGet(uri.toString());
      if (res.statusCode == 401 || res.statusCode == 403) {
        final stillLogged = await BabifixUserStore.isLoggedIn();
        if (!stillLogged) {
          authToken = null;
          if (mounted) {
            setState(() {
              sessionLoggedIn = false;
              loadingRemote = false;
            });
          }
        } else if (mounted) {
          setState(() => loadingRemote = false);
        }
        return;
      }
      if (res.statusCode != 200) {
        if (mounted) setState(() => loadingRemote = false);
        return;
      }
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      BabifixOfflineCache.saveHomeData(data);

      List<CategoryTab> nextTabs = const [
        CategoryTab(
          icon: Icons.grid_view_rounded,
          label: 'Tous',
          filterKey: 'TOUS',
        ),
      ];
      try {
        final url = '$base/api/public/categories/';
        final cres = await http.get(Uri.parse(url));
        if (cres.statusCode == 200) {
          final cdata = jsonDecode(cres.body) as Map<String, dynamic>;
          final rows = (cdata['categories'] as List<dynamic>? ?? []);
          for (final raw in rows) {
            final m = raw as Map<String, dynamic>;
            final nom = '${m['nom'] ?? m['name'] ?? ''}'.trim();
            if (nom.isEmpty) continue;
            final fk = babifixCategoryFilterKey(nom);
            final iconSlug = '${m['icone_slug'] ?? ''}'.trim();
            final iconUrl = '${m['icone_url'] ?? ''}'.trim();
            final kwRaw = (m['search_keywords'] as List<dynamic>? ?? const []);
            nextTabs = [
              ...nextTabs,
              CategoryTab(
                iconeSlug: iconSlug,
                iconNetworkUrl: iconUrl.isNotEmpty
                    ? babifixResolveMediaUrl(iconUrl)
                    : null,
                label: nom,
                filterKey: fk,
                groupe: '${m['groupe'] ?? ''}'.trim(),
                regimeKyc: '${m['regime_kyc'] ?? 'STANDARD_TERRAIN'}'.trim(),
                searchKeywords: kwRaw
                    .map((e) => '$e'.trim())
                    .where((e) => e.isNotEmpty)
                    .join(' '),
              ),
            ];
          }
        }
      } catch (e) {}
      final remoteServices = (data['services'] as List<dynamic>? ?? [])
          .map(
            (item) => ClientService(
              title: '${item['title'] ?? ''}',
              category:
                  '${item['category_filter_key'] ?? babifixCategoryFilterKey('${item['category'] ?? ''}')}',
              duration: '${item['duration'] ?? ''}',
              price: 0,
              rating: jsonDouble(item['rating']),
              verified: item['verified'] == true,
              color: _parseHexColor('${item['color'] ?? '#244B5A'}'),
              imageUrl: babifixResolveMediaUrl('${item['image_url'] ?? ''}')
                      .isNotEmpty
                  ? babifixResolveMediaUrl('${item['image_url'] ?? ''}')
                  : 'assets/images/service-plomberie.jpg',
              providerId: jsonInt(item['provider_id']),
              disponible: item['disponible'] != false,
              distanceKm: jsonDoubleNullable(item['distance_km']),
              premiumBadge: '${item['premium_badge'] ?? ''}',
              premiumTier: '${item['premium_tier'] ?? 'standard'}',
              palierLabel: '${item['palier_label'] ?? 'Artisan terrain'}',
              isCertified: item['is_certified'] == true,
              ratingCount: jsonInt(item['rating_count']),
              eliteScore: jsonDouble(item['elite_score']),
              ville: '${item['ville'] ?? ''}'.trim(),
              casierVerifie: item['casier_verifie'] == true,
              regimeKyc: '${item['regime_kyc'] ?? 'STANDARD_TERRAIN'}',
              avgResponseMin: jsonIntNullable(item['avg_response_min']),
              completedJobs: jsonInt(item['completed_jobs']),
              trustReasons: (item['trust_reasons'] as List<dynamic>? ?? const [])
                  .map((e) => '$e')
                  .where((e) => e.trim().isNotEmpty)
                  .toList(),
            ),
          )
          .toList();

      final remoteReservations = (data['reservations'] as List<dynamic>? ?? [])
          .map(
            (item) => ClientReservation(
              title: '${item['title'] ?? ''}',
              whenLabel: '${item['when_label'] ?? ''}',
              scheduledDate: '${item['scheduled_date'] ?? ''}',
              amount: '${item['amount'] ?? ''}',
              status: '${item['status'] ?? ''}',
              reference: '${item['reference'] ?? item['title'] ?? ''}',
              id: jsonInt(item['id']),
              canRate: jsonBool(item['can_rate']),
              rated: jsonBool(item['rated']),
              paymentType: '${item['payment_type'] ?? 'ESPECES'}',
              cashFlowStatus: '${item['cash_flow_status'] ?? ''}',
              canConfirmService: jsonBool(item['can_confirm_service']),
              canPay: jsonBool(item['can_pay']),
              canViewDevis: jsonBool(item['can_view_devis']),
              canAcceptDevis: jsonBool(item['can_accept_devis']),
              canPayDeposit: jsonBool(item['can_pay_deposit']),
              canPayRemainder: jsonBool(item['can_pay_remainder']),
              cautionMontant: jsonDoubleNullable(item['caution_montant']) ?? 0,
              fraisMiseEnRelation:
                  jsonDoubleNullable(item['frais_mise_en_relation']) ?? 500,
              cautionMotif: '${item['caution_motif'] ?? ''}',
              cautionPayee: jsonBool(item['caution_payee']),
              visiteEffectuee: jsonBool(item['visite_effectuee']),
              canPayCaution: jsonBool(item['can_pay_caution']),
              needCashRemainder: jsonBool(item['need_cash_remainder']),
              receiptAvailable: jsonBool(item['receipt_available']),
              clientConfirmed:
                  '${item['client_confirme_prestation_at'] ?? ''}'.isNotEmpty,
              disputeOuverte: jsonBool(item['dispute_ouverte']),
              statusLabel: '${item['status_label'] ?? ''}'.trim(),
              latitude: _validCoord(jsonDoubleNullable(item['latitude'])),
              longitude: _validCoord(jsonDoubleNullable(item['longitude'])),
                            addressLabel: '${item['address_label'] ?? ''}'.trim(),
              addressStreet: '${item['address_street'] ?? ''}'.trim(),
              addressQuartier: '${item['address_quartier'] ?? ''}'.trim(),
              addressVille: '${item['address_ville'] ?? ''}'.trim(),
              addressPays: '${item['address_pays'] ?? ''}'.trim(),
              addressRepere: '${item['address_repere'] ?? ''}'.trim(),
              addressIsApproximate: item['address_is_approximate'] == true,
              interventionStartedAt: DateTime.tryParse(
                      '${item['intervention_started_at'] ?? ''}')
                  ?.toLocal(),
              prestationTermineeAt: DateTime.tryParse(
                      '${item['prestation_terminee_at'] ?? ''}')
                  ?.toLocal(),
              montantVerse: jsonDoubleNullable(item['montant_verse']) ?? 0,
              fundsReleased: item['funds_released'] == true,
              serviceTitle: '${item['service_title'] ?? ''}'.trim(),
              providerName: '${item['provider_name'] ?? ''}'.trim(),
              arrivalQrVerified: jsonBool(item['arrival_qr_verified']),
              garantieActive: jsonBool(item['garantie_active']),
              expectedCashFcfa: jsonDoubleNullable(item['expected_cash_fcfa']) ?? 0,
              missionStatus: '${item['mission_status'] ?? ''}'.trim(),
              clotureCountdownEndAt: DateTime.tryParse(
                      '${item['cloture_countdown_end_at'] ?? ''}')
                  ?.toLocal(),
              hardwarePickupRef: (item['hardware_pickup'] is Map)
                  ? '${item['hardware_pickup']['bon_commande_ref'] ?? ''}'
                  : '',
              hardwarePickupCode: (item['hardware_pickup'] is Map)
                  ? '${item['hardware_pickup']['pickup_code'] ?? ''}'
                  : '',
              hardwarePartnerName: (item['hardware_pickup'] is Map)
                  ? '${item['hardware_pickup']['partner_name'] ?? ''}'
                  : '',
            ),
          )
          .toList();

      final remoteNews = (data['news'] as List<dynamic>? ?? [])
          .map<(String, String)>(
            (item) => ('${item['title']}', '${item['subtitle']}'),
          )
          .toList();

      final remoteActualites = (data['actualites'] as List<dynamic>? ?? [])
          .map(
            (item) => ClientActualiteItem(
              id: jsonInt(item['id']),
              titre: '${item['titre'] ?? ''}',
              description: '${item['description'] ?? ''}',
              imageUrl: babifixResolveMediaUrl('${item['image_url'] ?? ''}'),
              categorieTag: '${item['categorie_tag'] ?? ''}',
              dateLabel: '${item['date_publication'] ?? ''}'.split('T').first,
            ),
          )
          .toList();

      var pm = (data['payment_methods'] as List<dynamic>? ?? []).map((raw) {
        final x = raw as Map<String, dynamic>;
        return PaymentMethodOption(
          id: '${x['id'] ?? ''}',
          label: '${x['label'] ?? ''}',
          logoUrl: '${x['logo_url'] ?? ''}',
        );
      }).toList();
      if (pm.isEmpty) {
        try {
          final pr = await http.get(
            Uri.parse('$base/api/public/payment-methods/'),
          );
          if (pr.statusCode == 200) {
            final pj = jsonDecode(pr.body) as Map<String, dynamic>;
            pm = (pj['payment_methods'] as List<dynamic>? ?? []).map((raw) {
              final x = raw as Map<String, dynamic>;
              return PaymentMethodOption(
                id: '${x['id'] ?? ''}',
                label: '${x['label'] ?? ''}',
                logoUrl: '${x['logo_url'] ?? ''}',
              );
            }).toList();
          }
        } catch (_) {}
      }
      final rp = (data['recent_providers'] as List<dynamic>? ?? []).map((raw) {
        final x = raw as Map<String, dynamic>;
        return RecentProviderCard(
          id: jsonInt(x['id']),
          nom: '${x['nom'] ?? ''}',
          specialite: '${x['specialite'] ?? ''}',
          ville: '${x['ville'] ?? ''}',
          imageUrl: babifixResolveMediaUrl(
            '${x['photo_portrait_url'] ?? x['image_url'] ?? ''}',
          ),
          tarif: null,
          disponible: x['disponible'] != false,
          distanceKm: jsonDoubleNullable(x['distance_km']),
          premiumTier: '${x['premium_tier'] ?? 'standard'}',
          premiumBadge: '${x['premium_badge'] ?? ''}',
          averageRating: jsonDouble(x['average_rating']),
          ratingCount: jsonInt(x['rating_count']),
          isCertified: x['is_certified'] == true,
          casierVerifie: x['casier_verifie'] == true,
          palier: '${x['palier'] ?? 'PALIER_1_PROXIMITE'}',
          palierLabel: '${x['palier_label'] ?? 'Artisan terrain'}',
          eliteScore: jsonDouble(x['elite_score']),
          trustReasons: (x['trust_reasons'] as List<dynamic>? ?? const [])
              .map((e) => '$e')
              .where((e) => e.trim().isNotEmpty)
              .toList(),
        );
      }).toList();
      final adminMail = '${data['contact_admin_email'] ?? ''}'.trim();
      final nextQr = '${data['verify_qr_url'] ?? ''}'.trim();

      if (!mounted) return;
      setState(() {
        // Ne remplacer les categories que si nextTabs contient plus que "Tous"
        // (evite d'ecraser les 77 categories deja chargees si la requête interne a echoue)
        if (nextTabs.length > 1) {
          categoryTabs = nextTabs;
          if (categoryIndex >= categoryTabs.length) {
            categoryIndex = 0;
          }
        }
        // Si l'API retourne des services auth → ils remplacent les services publics
        // Sinon on garde les services publics deja charges
        if (remoteServices.isNotEmpty) {
          services = remoteServices;
        }
        reservations = remoteReservations;
        final activeFromRemote = remoteReservations
            .where((r) => BabifixRemoteConfig.isReservationStatusActive(r.status))
            .map((r) => <String, dynamic>{
                  'reference': r.reference,
                  'title': r.title,
                  'statut': r.status,
                })
            .toList();
        _detectedActiveInterventions = activeFromRemote;
        _hasCheckedActiveOnMaintenance = true;
        if (BabifixRemoteConfig.instance.current.maintenance &&
            _bypassMaintenanceForActiveMission &&
            activeFromRemote.isEmpty) {
          _bypassMaintenanceForActiveMission = false;
        }
        news = remoteNews;
        actualites = remoteActualites;
        paymentMethodsRemote = pm;
        // N'écraser les prestataires que si le home en renvoie (sinon on
        // garderait ceux déjà chargés par _loadPublicProviders au lieu de vider).
        if (rp.isNotEmpty) recentProviders = rp;
        contactAdminEmail = adminMail;
        if (nextQr.isNotEmpty) _verifyQrUrl = nextQr;
        _showEmptyAfterDelay = services.isNotEmpty;
      });
      if (services.isEmpty) {
        Future.delayed(const Duration(milliseconds: 600), () {
          if (mounted) setState(() => _showEmptyAfterDelay = true);
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          // Ne pas effacer services — garder les services publics
          reservations = [];
          news = [];
          actualites = [];
          paymentMethodsRemote = [];
          recentProviders = [];
        });
      }
    } finally {
      if (mounted) setState(() => loadingRemote = false);
    }
  }

  Future<Map<String, String>?> _promptPaymentAndMessage() async {
    String payment = 'ESPECES';

    /// Operateurs Mobile Money courants en Cote d'Ivoire (libelles + couleurs d'identification).
    String mmOperator = 'ORANGE_MONEY';
    final msgCtrl = TextEditingController();
    final ok = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.only(
          left: 20,
          right: 20,
          bottom: MediaQuery.paddingOf(ctx).bottom + 16,
          top: 8,
        ),
        child: StatefulBuilder(
          builder: (ctx, setModal) => Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(
                'Type de paiement',
                style: TextStyle(fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  ChoiceChip(
                    label: const Text('Especes'),
                    selected: payment == 'ESPECES',
                    onSelected: (_) => setModal(() => payment = 'ESPECES'),
                  ),
                  ChoiceChip(
                    label: const Text('Mobile Money'),
                    selected: payment == 'MOBILE_MONEY',
                    onSelected: (_) => setModal(() => payment = 'MOBILE_MONEY'),
                  ),
                ],
              ),
              if (payment == 'MOBILE_MONEY') ...[
                const SizedBox(height: 12),
                const Text(
                  'Operateur (Cote d\'Ivoire)',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13),
                ),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    _MmLogoChip(
                      operatorId: 'ORANGE_MONEY',
                      label: 'Orange Money',
                      selected: mmOperator == 'ORANGE_MONEY',
                      onTap: () => setModal(() => mmOperator = 'ORANGE_MONEY'),
                    ),
                    _MmLogoChip(
                      operatorId: 'MTN_MOMO',
                      label: 'MTN MoMo',
                      selected: mmOperator == 'MTN_MOMO',
                      onTap: () => setModal(() => mmOperator = 'MTN_MOMO'),
                    ),
                    _MmLogoChip(
                      operatorId: 'WAVE',
                      label: 'Wave',
                      selected: mmOperator == 'WAVE',
                      onTap: () => setModal(() => mmOperator = 'WAVE'),
                    ),
                    _MmLogoChip(
                      operatorId: 'MOOV',
                      label: 'Moov',
                      selected: mmOperator == 'MOOV',
                      onTap: () => setModal(() => mmOperator = 'MOOV'),
                    ),
                  ],
                ),
              ],
              const SizedBox(height: 12),
              TextField(
                controller: msgCtrl,
                maxLines: 2,
                decoration: const InputDecoration(
                  labelText: 'Message pour le prestataire (optionnel)',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 16),
              FilledButton(
                onPressed: () => Navigator.pop(ctx, true),
                child: const Text('Continuer'),
              ),
            ],
          ),
        ),
      ),
    );
    if (ok != true) return null;
    final out = <String, String>{
      'payment_type': payment,
      'message': msgCtrl.text.trim(),
    };
    if (payment == 'MOBILE_MONEY') {
      out['mobile_money_operator'] = mmOperator;
    }
    return out;
  }

  /// Lit une valeur de `flowData` en chaîne propre ('' si absente/null).
  static String _str(dynamic v) => (v ?? '').toString().trim();

  Future<bool> _createReservation(
    ClientService service, {
    Map<String, dynamic>? flowData,
  }) async {
    if (_blockNewReservationIfMaintenance()) {
      return false;
    }
    // Refresh token before request to avoid invalid_token
    final freshToken = await BabifixUserStore.ensureValidApiToken();
    if (freshToken == null || freshToken.isEmpty) {
      if (!mounted) return false;
      // Dialog premium avec 2 choix : Se connecter / Continuer à visiter.
      final wantLogin = await promptLoginRequired(
        context,
        action: 'finaliser votre réservation',
      );
      if (!mounted) return false;
      if (wantLogin) {
        // Bascule sur l'onglet Profil + ouvre directement l'écran d'auth.
        setState(() => navIndex = 4);
        await _openAuth();
        // Connexion réussie → on REPREND la réservation automatiquement
        // (avant : on retournait false → le client devait tout recommencer).
        final t2 = await BabifixUserStore.getApiToken();
        if (mounted && t2 != null && t2.isNotEmpty) {
          return _createReservation(service, flowData: flowData);
        }
      }
      // Sinon (connexion annulée) : on reste là où on était, sans bruit.
      return false;
    }
    authToken = freshToken;

    double? lat;
    double? lon;
    String addressLabel = '';
    String whenLabel = '';
    String paymentType;
    String message = '';
    String? mobileMoneyOperator;
    final photoAttachments = <String>[];
    bool isUrgent = false;
    String descriptionProbleme = '';
    String disponibilites = '';
    String addressRepere = '';

    if (flowData != null) {
      whenLabel = reservationWhenLabelFromFlowData(flowData);
      paymentType = '${flowData['payment_type'] ?? 'ESPECES'}';
      // Le formulaire envoie « client_message » / « address_label » (pas
      // « message » / « address ») : on lit les bonnes clés, avec repli.
      message =
          '${flowData['client_message'] ?? flowData['message'] ?? ''}'.trim();
      addressLabel =
          '${flowData['address_label'] ?? flowData['address'] ?? ''}'.trim();
      addressRepere = '${flowData['address_repere'] ?? ''}'.trim();
      descriptionProbleme = '${flowData['description_probleme'] ?? ''}'.trim();
      disponibilites = '${flowData['disponibilites_client'] ?? ''}'.trim();
      isUrgent = flowData['is_urgent'] == true;
      // L'opérateur Mobile Money n'est plus choisi à la réservation : il sera
      // sélectionné au paiement (après le devis). On le transmet seulement
      // s'il est explicitement présent (compat. anciens flux).
      if (paymentType == 'MOBILE_MONEY') {
        final op = flowData['mobile_money_operator'];
        if (op != null && '$op'.trim().isNotEmpty) {
          mobileMoneyOperator = '$op'.trim();
        }
      }
      final la = flowData['latitude'];
      final lo = flowData['longitude'];
      if (la != null && lo != null) {
        if (la is num) {
          lat = la.toDouble();
        } else {
          lat = double.tryParse('$la');
        }
        if (lo is num) {
          lon = lo.toDouble();
        } else {
          lon = double.tryParse('$lo');
        }
      }
      final rawPhotos = flowData['photo_attachments'];
      if (rawPhotos is List) {
        for (final e in rawPhotos) {
          if (e is String) {
            final s = e.trim();
            if (s.startsWith('data:image/') ||
                s.startsWith('http://') ||
                s.startsWith('https://') ||
                s.startsWith('/media/')) {
              photoAttachments.add(s);
            }
          }
        }
      }
    } else {
      final choice = await _promptPaymentAndMessage();
      if (choice == null) return false;
      paymentType = choice['payment_type']!;
      message = choice['message'] ?? '';
      if (paymentType == 'MOBILE_MONEY') {
        final op = choice['mobile_money_operator'];
        if (op != null && op.isNotEmpty) mobileMoneyOperator = op;
      }
      try {
        final loc = await Permission.locationWhenInUse.request();
        if (loc.isGranted || loc.isLimited) {
          final pos = await Geolocator.getCurrentPosition(
            locationSettings: const LocationSettings(
              accuracy: LocationAccuracy.high,
            ),
          );
          lat = pos.latitude;
          lon = pos.longitude;
          if (addressLabel.isEmpty) {
            addressLabel =
                '${pos.latitude.toStringAsFixed(5)}, ${pos.longitude.toStringAsFixed(5)}';
          }
        }
      } catch (_) {
        // pas de GPS : la reservation part quand même sans coordonnees
      }
    }

    try {
      final uri = Uri.parse('${babifixApiBaseUrl()}/api/client/reservations');
      final body = <String, dynamic>{
        'title': service.title,
        'amount': formatFcfa(service.price),
        'price_fcfa': service.price,
        'payment_type': paymentType,
        if (mobileMoneyOperator != null && mobileMoneyOperator.isNotEmpty)
          'mobile_money_operator': mobileMoneyOperator,
        if (message.isNotEmpty) 'message': message,
        if (message.isNotEmpty) 'client_message': message,
        if (descriptionProbleme.isNotEmpty)
          'description_probleme': descriptionProbleme,
        if (disponibilites.isNotEmpty) 'disponibilites_client': disponibilites,
        if (addressRepere.isNotEmpty) 'address_repere': addressRepere,
        if (isUrgent) 'is_urgent': true,
        if (whenLabel.isNotEmpty) 'when_label': whenLabel,
        if (service.providerId > 0) 'provider_id': service.providerId,
        if (lat != null) 'latitude': lat,
        if (lon != null) 'longitude': lon,
        if (addressLabel.isNotEmpty) 'address_label': addressLabel,
        if (photoAttachments.isNotEmpty) 'photo_attachments': photoAttachments,
        // ── Champs saisis dans le tunnel qui étaient PERDUS ICI ────────────
        // Ce corps est reconstruit champ par champ à partir de `flowData` : tout
        // ce qui n'est pas recopié explicitement est jeté en silence. Ces cinq
        // champs étaient renseignés par le client, acceptés par l'API… mais
        // n'arrivaient jamais au serveur. Conséquences observées :
        //  • la note vocale était uploadée puis son URL jetée → aucun vocal
        //    côté prestataire ;
        //  • `scheduled_date` perdu → « le planning ne s'affiche pas ».
        if (_str(flowData?['audio_probleme']).isNotEmpty)
          'audio_probleme': _str(flowData?['audio_probleme']),
        if (_str(flowData?['video_probleme']).isNotEmpty)
          'video_probleme': _str(flowData?['video_probleme']),
        if (_str(flowData?['scheduled_date']).isNotEmpty)
          'scheduled_date': _str(flowData?['scheduled_date']),
        if (_str(flowData?['demande_type']).isNotEmpty)
          'demande_type': _str(flowData?['demande_type']),
        if (flowData?['reponses_exigences'] is Map &&
            (flowData!['reponses_exigences'] as Map).isNotEmpty)
          'reponses_exigences': flowData['reponses_exigences'],
        if (flowData?['prix_propose'] != null)
          'prix_propose': flowData?['prix_propose'],
        // Champs Lot 2B (Diaspora, Tiers PIN, Code Gardien, SOS, mode devis)
        if (flowData?['sos_mode'] == true) 'sos_mode': true,
        if (flowData?['is_remote_owner'] == true) 'is_remote_owner': true,
        if (_str(flowData?['access_mode']).isNotEmpty)
          'access_mode': _str(flowData?['access_mode']),
        if (_str(flowData?['onsite_contact_name']).isNotEmpty)
          'onsite_contact_name': _str(flowData?['onsite_contact_name']),
        if (_str(flowData?['onsite_contact_phone']).isNotEmpty)
          'onsite_contact_phone': _str(flowData?['onsite_contact_phone']),
        if (_str(flowData?['affiliate_code']).isNotEmpty)
          'affiliate_code': _str(flowData?['affiliate_code']),
        if (flowData?['use_devis'] == true) 'use_devis': true,
      };
      debugPrint('📤 CREATE RESERVATION : URL: $uri');
      debugPrint('📤 BODY: provider_id=${body['provider_id'] ?? "null"}, title=${body['title']}, price=${body['price_fcfa']}');
      final res = await BabifixUserStore.authPost(
        uri.toString(),
        body: jsonEncode(body),
      );
      debugPrint('📥 RESPONSE : status: ${res.statusCode}, body: ${res.body}');
      if (res.statusCode == 201) {
        final respJson = jsonDecode(res.body) as Map<String, dynamic>;
        final ref = respJson['reference'] ?? '?';
        debugPrint('✅ RESERVATION CREATED : ref: $ref');
        if (mounted) {
          showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Réservation créée: $ref (prestataire #${service.providerId})',
        duration: const Duration(seconds: 4),
      );
          await _loadRemoteData();
        }
        return true;
      }
      if (mounted) {
        // If provider is unavailable, mark the card gray immediately so the
        // user sees the feedback without waiting for a WebSocket event.
        try {
          final errJson = jsonDecode(res.body) as Map<String, dynamic>;
          if (errJson['error'] == 'provider_unavailable' &&
              service.providerId > 0) {
            setState(() {
              services = services
                  .map(
                    (s) => s.providerId == service.providerId
                        ? s.copyWith(disponible: false)
                        : s,
                  )
                  .toList();
              recentProviders = recentProviders
                  .map(
                    (p) => p.id == service.providerId
                        ? p.copyWith(disponible: false)
                        : p,
                  )
                  .toList();
            });
          }
        } catch (_) {}
        final detail = babifixFormatApiErrorBody(res.body);
        final msg = detail.isNotEmpty
            ? detail
            : 'Reservation impossible (${res.statusCode})';
        showBabifixToast(
        context,
        type: BabifixToastType.info,
        message: msg,
      );
      }
    } catch (_) {
      if (mounted) {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: 'Erreur reseau : reessayez dans un instant.',
      );
      }
    }
    return false;
  }

  bool _canDeclareCash(ClientReservation r) {
    if (r.status.trim() != 'Terminee') return false;
    if (r.paymentType != 'ESPECES') return false;
    // Le client peut déclarer « j'ai remis l'argent » tant qu'il ne l'a pas
    // encore fait. Après paiement de la commission (acompte), cash_flow_status
    // vaut « pending_admin » — il ne faut donc PAS exiger une valeur vide
    // (c'était le bug : le slide n'apparaissait jamais). On bloque seulement une
    // fois que le presta attend (pending_prestataire), validé ou refusé.
    final s = r.cashFlowStatus.trim();
    return s != 'pending_prestataire' && s != 'validated' && s != 'refused';
  }

  /// Retourne un message utilisateur lisible selon le code HTTP.
  String _friendlyHttpError(int code) {
    switch (code) {
      case 400:
        return 'Données invalides. Vérifiez les informations saisies.';
      case 401:
        return 'Votre session a expiré. Veuillez vous reconnecter.';
      case 403:
        return 'Vous n\'avez pas les droits pour effectuer cette action.';
      case 404:
        return 'Ressource introuvable. Veuillez réessayer.';
      case 409:
        return 'Conflit détecté. Le paiement pourrait être déjà en cours.';
      case 422:
        return 'Données incomplètes. Remplissez tous les champs requis.';
      case 429:
        return 'Trop de tentatives. Patientez quelques instants.';
      case 500:
        return 'Erreur serveur. Notre équipe est informée.';
      default:
        if (code >= 500) return 'Erreur serveur temporaire. Réessayez dans un instant.';
        return 'Une erreur est survenue (code $code). Veuillez réessayer.';
    }
  }

  Future<bool> _declareCashPayment(
    ClientReservation r, {
    int? amountFcfa,
  }) async {
    if (r.reference.isEmpty) return false;
    final token = await BabifixUserStore.ensureValidApiToken();
    if (token == null || token.isEmpty) {
      if (mounted) {
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: 'Connectez-vous pour declarer votre paiement.',
        );
      }
      return false;
    }
    try {
      final res = await BabifixUserStore.authPost(
        '/api/client/reservations/${Uri.encodeComponent(r.reference)}/cash-declare',
        body: jsonEncode(amountFcfa != null ? {'amount_fcfa': amountFcfa} : {}),
      );
      if (!mounted) return res.statusCode == 200;
      if (res.statusCode == 200) {
        showBabifixToast(
          context,
          type: BabifixToastType.success,
          message: 'Paiement especes declare : en attente du prestataire.',
        );
        await _loadRemoteData();
        return true;
      } else {
        final detail = babifixFormatApiErrorBody(res.body);
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: detail.isNotEmpty ? detail : _friendlyHttpError(res.statusCode),
        );
        return false;
      }
    } catch (_) {
      if (amountFcfa != null && amountFcfa > 0) {
        await ClientOfflineQueue.instance.enqueueCashDeclare(
          reference: r.reference,
          amountFcfa: amountFcfa,
        );
        if (mounted) {
          showBabifixToast(
            context,
            type: BabifixToastType.info,
            message: 'Hors connexion : remise d\'especes ($amountFcfa FCFA) mise en file d\'attente.',
          );
        }
        return true;
      }
      if (mounted) {
        showBabifixToast(
          context,
          type: BabifixToastType.error,
          message: 'Une erreur est survenue. Veuillez réessayer.',
        );
      }
      return false;
    }
  }

  int _parseReservationCashFallback(ClientReservation r) {
    if (r.expectedCashFcfa > 0) return r.expectedCashFcfa.round();
    final digits = r.amount.replaceAll(RegExp(r'[^0-9]'), '');
    return int.tryParse(digits) ?? 0;
  }

  void _showSwipeConfirmCash(ClientReservation r) {
    final initialVal = _parseReservationCashFallback(r);
    final amountCtl = TextEditingController(
      text: initialVal > 0 ? '$initialVal' : '',
    );
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) {
        return Padding(
          padding: EdgeInsets.fromLTRB(
            20,
            12,
            20,
            MediaQuery.viewInsetsOf(ctx).bottom + MediaQuery.paddingOf(ctx).bottom + 20,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(width: 40, height: 4, decoration: BoxDecoration(
                color: Colors.grey.shade300, borderRadius: BorderRadius.circular(2),
              )),
              const SizedBox(height: 16),
              const Icon(Icons.money_rounded, size: 48, color: Color(0xFF16A34A)),
              const SizedBox(height: 12),
              const Text('Confirmer le paiement en espèces',
                style: TextStyle(fontSize: 18, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 4),
              Text(
                'Saisissez et confirmez le montant exact remis en espèces (${initialVal > 0 ? "$initialVal FCFA" : r.amount}). Toute négociation à la baisse est bloquée.',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13, color: Colors.grey.shade600, height: 1.4),
              ),
              const SizedBox(height: 14),
              TextField(
                controller: amountCtl,
                keyboardType: TextInputType.number,
                decoration: const InputDecoration(
                  labelText: 'Montant exact remis (FCFA)',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              const SizedBox(height: 20),
              BabifixSlideToConfirm(
                label: 'Glisser : j\'ai paye en especes',
                confirmingLabel: 'Declaration en cours...',
                confirmedLabel: 'Paiement declare',
                color: const Color(0xFF059669),
                icon: Icons.payments_rounded,
                onConfirmed: () async {
                  final typed = int.tryParse(amountCtl.text.replaceAll(RegExp(r'[^0-9]'), ''));
                  if (typed == null || typed <= 0) {
                    showBabifixToast(
                      context,
                      type: BabifixToastType.warning,
                      message: 'Saisissez le montant exact en FCFA.',
                    );
                    return false;
                  }
                  final ok = await _declareCashPayment(r, amountFcfa: typed);
                  if (ok && ctx.mounted) Navigator.pop(ctx);
                  return ok;
                },
              ),
            ],
          ),
        );
      },
    );
  }

  void _openVerifyArrivalQrSheet(ClientReservation r) {
    final codeCtl = TextEditingController();
    bool busy = false;
    bool patronPresent = true;
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setS) => Padding(
          padding: EdgeInsets.fromLTRB(
            20,
            16,
            20,
            MediaQuery.viewInsetsOf(ctx).bottom + MediaQuery.paddingOf(ctx).bottom + 20,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(
                'Protocole Anti-Apprenti : QR d\'arrivée',
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 6),
              Container(
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: const Color(0xFFFFFBEB),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: const Color(0xFFF59E0B)),
                ),
                child: const Text(
                  'Sans scan QR conforme à l\'arrivée, la garantie de reprise 7-14 jours et l\'assurance BABIFIX sont annulées.',
                  style: TextStyle(fontSize: 12, color: Color(0xFF92400E), fontWeight: FontWeight.w600),
                ),
              ),
              const SizedBox(height: 12),
              TextField(
                controller: codeCtl,
                decoration: const InputDecoration(
                  labelText: 'Code ou lien QR affiché par l\'artisan',
                  hintText: 'Ex: 12-a1b2c3d4e5 ou /verify/pro/...',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              const SizedBox(height: 8),
              SwitchListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: const Text(
                  'Le patron / Chef d\'équipe est présent physiquement',
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                ),
                subtitle: const Text(
                  'Décochez si un apprenti se présente seul sans son chef.',
                  style: TextStyle(fontSize: 11.5),
                ),
                value: patronPresent,
                onChanged: (v) => setS(() => patronPresent = v),
              ),
              const SizedBox(height: 14),
              FilledButton.icon(
                onPressed: busy
                    ? null
                    : () async {
                        final code = codeCtl.text.trim();
                        if (code.isEmpty) return;
                        setS(() => busy = true);
                        try {
                          final res = await BabifixUserStore.authPost(
                            '/api/client/reservations/${Uri.encodeComponent(r.reference)}/verify-arrival-qr/',
                            body: jsonEncode({
                              'code': code,
                              'patron_present': patronPresent,
                            }),
                          );
                          if (!ctx.mounted) return;
                          Map<String, dynamic> j = {};
                          bool validJson = false;
                          try {
                            final parsed = jsonDecode(res.body);
                            if (parsed is Map<String, dynamic>) {
                              j = parsed;
                              validJson = true;
                            }
                          } catch (_) {}
                          if (!validJson && res.statusCode >= 500) {
                            await ClientOfflineQueue.instance.enqueueArrivalQr(
                              reference: r.reference,
                              qrCode: code,
                              patronPresent: patronPresent,
                            );
                            Navigator.pop(ctx);
                            if (mounted) {
                              showBabifixToast(
                                context,
                                type: BabifixToastType.info,
                                message: 'Serveur temporairement indisponible : scan QR mis en attente.',
                              );
                            }
                            return;
                          }
                          Navigator.pop(ctx);
                          if (!mounted) return;
                          showBabifixToast(
                            context,
                            type: res.statusCode == 200 ? BabifixToastType.success : BabifixToastType.error,
                            message: j['message']?.toString() ??
                                (res.statusCode == 200
                                    ? 'Artisan certifié présent ! Garantie activée.'
                                    : 'QR invalide ou non conforme.'),
                          );
                          await _loadRemoteData();
                        } catch (_) {
                          await ClientOfflineQueue.instance.enqueueArrivalQr(
                            reference: r.reference,
                            qrCode: code,
                            patronPresent: patronPresent,
                          );
                          if (!ctx.mounted) return;
                          Navigator.pop(ctx);
                          showBabifixToast(
                            context,
                            type: BabifixToastType.info,
                            message: 'Hors connexion : scan QR enregistre localement pour synchronisation.',
                          );
                        }
                      },
                icon: const Icon(Icons.verified_user_rounded),
                label: Text(busy ? 'Vérification...' : 'Valider l\'artisan présent'),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _payDeposit(ClientReservation r) async {
    if (authToken == null || r.reference.isEmpty) return;
    // Acompte payé via l'écran escrow (GeniusPay) — opérateur déjà choisi à la
    // réservation, montant calculé côté serveur (30 % en mobile money).
    await Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => EscrowQuoteScreen(reservationReference: r.reference),
      ),
    );
    await _loadRemoteData();
  }

  Future<void> _payCaution(ClientReservation r) async {
    if (authToken == null || r.reference.isEmpty) return;
    // Écran d'info clair AVANT de payer : le client comprend ce qu'est la
    // visite, combien et pourquoi (montant + motif + déductible du devis).
    final confirm = await _showCautionInfoSheet(r);
    if (confirm != true) return;
    // Même expérience de paiement qu'un règlement normal : choix opérateur
    // (logos), numéro Mobile Money, écran « Traitement… » puis succès. La
    // sheet réalise l'appel pay-caution et renvoie true si réglé.
    final paid = await _showCautionPaymentSheet(r);
    if (paid == true) {
      showBabifixToast(context,
          type: BabifixToastType.success,
          message: 'Caution réglée. Le prestataire va organiser la visite.');
      await _loadRemoteData();
    }
  }

  /// Initie le paiement securise de la caution via GeniusPay (kind="caution").
  /// Gere a la fois la validation immediate (sandbox / instantane) et le flux
  /// live (checkout_url + polling /api/paiements/geniuspay/status/<tx>/).
  Future<({bool ok, String? error})> _postCaution(
    ClientReservation r,
    String op,
    String phone,
  ) async {
    if (authToken == null || r.reference.isEmpty) {
      return (ok: false, error: 'Session expiree. Reconnectez-vous.');
    }
    try {
      final base = babifixApiBaseUrl();
      final uri = Uri.parse('$base/api/paiements/geniuspay/initiate/');
      final res = await http
          .post(
            uri,
            headers: {
              'Authorization': 'Bearer $authToken',
              'Content-Type': 'application/json',
            },
            body: jsonEncode({
              'reservation': r.reference,
              'kind': 'caution',
              'payment_method': op,
              'phone': phone,
            }),
          )
          .timeout(const Duration(seconds: 20));

      Map<String, dynamic> data = <String, dynamic>{};
      try {
        final parsed = jsonDecode(res.body);
        if (parsed is Map<String, dynamic>) data = parsed;
      } catch (_) {}

      if (res.statusCode < 200 || res.statusCode >= 300) {
        final msg = '${data['detail'] ?? data['error'] ?? ''}'.trim();
        return (
          ok: false,
          error: msg.isNotEmpty
              ? msg
              : 'Paiement refuse (${res.statusCode}). Verifiez votre solde et reessayez.',
        );
      }

      final st = '${data['status'] ?? ''}'.toUpperCase();
      if (st == 'VALIDE' ||
          st == 'COMPLETE' ||
          st == 'COMPLETED' ||
          st == 'PAID' ||
          data['caution_payee'] == true) {
        return (ok: true, error: null);
      }

      final checkoutUrl =
          '${data['checkout_url'] ?? data['payment_url'] ?? ''}'.trim();
      final txId = '${data['transaction_id'] ?? data['reference'] ?? ''}'.trim();
      if (checkoutUrl.isNotEmpty) {
        final parsedUrl = Uri.tryParse(checkoutUrl);
        if (parsedUrl != null && await canLaunchUrl(parsedUrl)) {
          await launchUrl(parsedUrl, mode: LaunchMode.externalApplication);
        }
      }

      if (txId.isNotEmpty) {
        for (var attempt = 0; attempt < 24; attempt++) {
          await Future.delayed(const Duration(seconds: 3));
          try {
            final stRes = await http
                .get(
                  Uri.parse(
                    '$base/api/paiements/geniuspay/status/${Uri.encodeComponent(txId)}/',
                  ),
                  headers: {'Authorization': 'Bearer $authToken'},
                )
                .timeout(const Duration(seconds: 10));
            if (stRes.statusCode == 200) {
              final sd = jsonDecode(stRes.body) as Map<String, dynamic>;
              final cur = '${sd['status'] ?? ''}'.toUpperCase();
              if (cur == 'VALIDE' ||
                  cur == 'COMPLETE' ||
                  cur == 'COMPLETED' ||
                  cur == 'PAID') {
                return (ok: true, error: null);
              }
              if (cur == 'ECHOUE' ||
                  cur == 'FAILED' ||
                  cur == 'CANCELLED' ||
                  cur == 'ANNULE') {
                return (
                  ok: false,
                  error: 'Paiement annule ou echoue cote operateur Mobile Money.',
                );
              }
            }
          } catch (_) {}
        }
        return (
          ok: false,
          error:
              'Confirmation en attente. Si vous avez valide sur votre telephone, actualisez la reservation.',
        );
      }

      return (ok: data['ok'] == true, error: null);
    } catch (_) {
      return (
        ok: false,
        error: 'Connexion impossible au serveur de paiement. Reessayez.',
      );
    }
  }

  Widget _cautionBreakdownRow(String label, String value, {bool bold = false}) {
    return Row(
      mainAxisAlignment: MainAxisAlignment.spaceBetween,
      children: [
        Flexible(
          child: Text(label,
              style: TextStyle(
                  fontSize: bold ? 13.5 : 12.5,
                  fontWeight: bold ? FontWeight.w800 : FontWeight.w500,
                  color: bold ? _textPrimary : _textSecondary)),
        ),
        const SizedBox(width: 10),
        Text(value,
            style: TextStyle(
                fontSize: bold ? 15 : 13,
                fontWeight: bold ? FontWeight.w900 : FontWeight.w700,
                color: bold ? const Color(0xFF22D3EE) : _textPrimary)),
      ],
    );
  }

  /// Sheet de paiement de la caution : reproduit l'UX d'un paiement Mobile
  /// Money (opérateur + numéro + traitement + succès). Renvoie true si réglé.
  Future<bool?> _showCautionPaymentSheet(ClientReservation r) {
    const ops = <List<String>>[
      ['ORANGE_MONEY', 'Orange Money'],
      ['MTN_MOMO', 'MTN Mobile Money'],
      ['WAVE', 'Wave'],
      ['MOOV', 'Moov'],
    ];
    String selectedOp = 'ORANGE_MONEY';
    final phoneCtrl = TextEditingController();
    String phase = 'form'; // form | processing | success | error
    String? errorMsg;
    // Phase 5 : le client règle le TRANSPORT (100 % presta) + un FRAIS FIXE de
    // mise en relation (BABIFIX). Le total est ce qu'il débourse par mobile.
    final transportVal = r.cautionMontant;
    final fraisVal = r.fraisMiseEnRelation;
    final totalVal = transportVal + fraisVal;
    final transport = transportVal.toStringAsFixed(0);
    final frais = fraisVal.toStringAsFixed(0);
    final montant = totalVal.toStringAsFixed(0); // total réglé par le client

    return showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      isDismissible: false,
      backgroundColor: _cardBg,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(22)),
      ),
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setSheet) {
          Future<void> pay() async {
            final phone = phoneCtrl.text.trim();
            if (phone.length != 10) {
              setSheet(() => errorMsg =
                  'Entrez un numéro Mobile Money à 10 chiffres (ex. 0700000000).');
              return;
            }
            setSheet(() {
              errorMsg = null;
              phase = 'processing';
            });
            final outcome = await _postCaution(r, selectedOp, phone);
            if (!ctx.mounted) return;
            if (outcome.ok) {
              setSheet(() => phase = 'success');
              await Future.delayed(const Duration(milliseconds: 1100));
              if (ctx.mounted) Navigator.pop(ctx, true);
            } else {
              setSheet(() {
                phase = 'error';
                errorMsg = outcome.error ??
                    'Paiement refuse. Verifiez votre solde et reessayez.';
              });
            }
          }

          Widget body;
          if (phase == 'processing') {
            body = Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const SizedBox(height: 8),
                const BabifixRingLoader.cyan(size: 38),
                const SizedBox(height: 16),
                Text('Traitement du paiement…',
                    style: TextStyle(
                        fontSize: 15,
                        fontWeight: FontWeight.w700,
                        color: _textPrimary)),
                const SizedBox(height: 6),
                Text('Confirmez sur votre téléphone si demandé.',
                    style: TextStyle(fontSize: 12.5, color: _textSecondary)),
                const SizedBox(height: 12),
              ],
            );
          } else if (phase == 'success') {
            body = Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const SizedBox(height: 8),
                Container(
                  width: 60,
                  height: 60,
                  decoration: BoxDecoration(
                    color: const Color(0xFF22C55E).withValues(alpha: 0.15),
                    shape: BoxShape.circle,
                  ),
                  child: const Icon(Icons.check_rounded,
                      color: Color(0xFF22C55E), size: 34),
                ),
                const SizedBox(height: 14),
                Text('Caution réglée',
                    style: TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w800,
                        color: _textPrimary)),
                const SizedBox(height: 4),
                Text('$montant FCFA bloqués en séquestre.',
                    style: TextStyle(fontSize: 12.5, color: _textSecondary)),
                const SizedBox(height: 12),
              ],
            );
          } else {
            body = Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text('Payer la visite',
                          style: TextStyle(
                              fontSize: 17,
                              fontWeight: FontWeight.w800,
                              color: _textPrimary)),
                    ),
                    Text('$montant FCFA',
                        style: const TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.w900,
                            color: Color(0xFF22D3EE))),
                  ],
                ),
                const SizedBox(height: 12),
                // Détail : transport (100 % presta) + frais de mise en relation.
                Container(
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: Colors.white.withValues(alpha: 0.04),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: Colors.white.withValues(alpha: 0.08)),
                  ),
                  child: Column(
                    children: [
                      _cautionBreakdownRow(
                          'Transport (versé au prestataire)', '$transport FCFA'),
                      const SizedBox(height: 6),
                      _cautionBreakdownRow(
                          'Frais de mise en relation', '$frais FCFA'),
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 8),
                        child: Divider(
                            height: 1, color: Colors.white.withValues(alpha: 0.10)),
                      ),
                      _cautionBreakdownRow('Total à régler', '$montant FCFA',
                          bold: true),
                    ],
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  'Le transport est intégralement reversé au prestataire et déduit '
                  'de votre devis. Les frais de mise en relation reviennent à BABIFIX. '
                  'Non remboursable sauf litige.',
                  style: TextStyle(
                      fontSize: 11, height: 1.4, color: _textSecondary),
                ),
                const SizedBox(height: 14),
                Text('Opérateur Mobile Money',
                    style: TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                        color: _textSecondary)),
                const SizedBox(height: 8),
                Row(
                  children: [
                    for (final o in ops) ...[
                      Expanded(
                        child: GestureDetector(
                          onTap: () => setSheet(() => selectedOp = o[0]),
                          child: Container(
                            margin: const EdgeInsets.only(right: 6),
                            padding: const EdgeInsets.symmetric(vertical: 8),
                            decoration: BoxDecoration(
                              color: selectedOp == o[0]
                                  ? const Color(0xFF4CC9F0).withValues(alpha: 0.12)
                                  : _textSecondary.withValues(alpha: 0.06),
                              borderRadius: BorderRadius.circular(12),
                              border: Border.all(
                                color: selectedOp == o[0]
                                    ? const Color(0xFF4CC9F0)
                                    : Colors.transparent,
                                width: 1.5,
                              ),
                            ),
                            child: Center(
                              child: SizedBox(
                                height: 30,
                                child: BabifixPaymentMethodLogo(
                                    methodId: o[0], height: 30),
                              ),
                            ),
                          ),
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 14),
                TextField(
                  controller: phoneCtrl,
                  keyboardType: TextInputType.phone,
                  maxLength: 10,
                  style: TextStyle(color: _textPrimary),
                  decoration: InputDecoration(
                    labelText: 'Numéro Mobile Money',
                    hintText: '0700000000',
                    counterText: '',
                    border: const OutlineInputBorder(),
                  ),
                ),
                if (errorMsg != null) ...[
                  const SizedBox(height: 8),
                  Text(errorMsg!,
                      style: const TextStyle(
                          color: Color(0xFFEF4444), fontSize: 12.5)),
                ],
                const SizedBox(height: 16),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => Navigator.pop(ctx, false),
                        style: OutlinedButton.styleFrom(
                          padding: const EdgeInsets.symmetric(vertical: 13),
                          side: BorderSide(
                              color: _textSecondary.withValues(alpha: 0.3)),
                        ),
                        child: Text('Annuler',
                            style: TextStyle(
                                fontWeight: FontWeight.w700,
                                color: _textPrimary)),
                      ),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      flex: 2,
                      child: FilledButton(
                        onPressed: pay,
                        style: FilledButton.styleFrom(
              foregroundColor: Colors.white,
                          backgroundColor: BabifixDesign.ciOrange,
                          padding: const EdgeInsets.symmetric(vertical: 13),
                        ),
                        child: Text('Payer $montant FCFA',
                            style: const TextStyle(
                                fontWeight: FontWeight.w800, fontSize: 15)),
                      ),
                    ),
                  ],
                ),
              ],
            );
          }

          return SafeArea(
            child: Padding(
              padding: EdgeInsets.fromLTRB(
                  20, 16, 20, 20 + MediaQuery.of(ctx).viewInsets.bottom),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Center(
                    child: Container(
                      width: 40,
                      height: 4,
                      decoration: BoxDecoration(
                        color: _textSecondary.withValues(alpha: 0.25),
                        borderRadius: BorderRadius.circular(4),
                      ),
                    ),
                  ),
                  const SizedBox(height: 16),
                  body,
                ],
              ),
            ),
          );
        },
      ),
    );
  }

  /// Le client REFUSE la visite proposée (tant que la caution n'est pas payée).
  /// Annule la demande côté serveur ; la réservation repart en cours.
  Future<void> _declineVisit(ClientReservation r) async {
    if (r.reference.isEmpty) return;
    final tok = await BabifixUserStore.ensureValidApiToken();
    if (tok == null || tok.isEmpty) return;
    authToken = tok;
    try {
      final res = await BabifixUserStore.authPost(
        '/api/reservations/${Uri.encodeComponent(r.reference)}/cancel-visit',
        body: '{}',
      );
      if (!mounted) return;
      if (res.statusCode == 200) {
        showBabifixToast(context,
            type: BabifixToastType.success,
            message: 'Visite refusée. Le prestataire est prévenu.');
        await _loadRemoteData();
      } else {
        showBabifixToast(context,
            type: BabifixToastType.error,
            message: _friendlyHttpError(res.statusCode));
      }
    } catch (_) {
      if (mounted) {
        showBabifixToast(context,
            type: BabifixToastType.error,
            message: 'Erreur réseau. Veuillez réessayer.');
      }
    }
  }

  Future<bool?> _showCautionInfoSheet(ClientReservation r) {
    final montant = r.cautionMontant.toStringAsFixed(0);
    return showModalBottomSheet<bool>(
      context: context,
      backgroundColor: _cardBg,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(22)),
      ),
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 16, 20, 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Center(
                child: Container(
                  width: 40, height: 4,
                  decoration: BoxDecoration(
                    color: _textSecondary.withValues(alpha: 0.25),
                    borderRadius: BorderRadius.circular(4),
                  ),
                ),
              ),
              const SizedBox(height: 16),
              Row(
                children: [
                  Container(
                    padding: const EdgeInsets.all(9),
                    decoration: BoxDecoration(
                      color: BabifixDesign.ciBlue.withValues(alpha: 0.12),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Icon(Icons.home_repair_service_rounded,
                        color: BabifixDesign.ciBlue, size: 20),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Text('Visite de diagnostic',
                        style: TextStyle(
                            fontSize: 17,
                            fontWeight: FontWeight.w800,
                            color: _textPrimary)),
                  ),
                ],
              ),
              const SizedBox(height: 12),
              Text(
                'Le prestataire souhaite se déplacer pour évaluer votre demande '
                'avant de vous proposer un devis précis.',
                style: TextStyle(
                    fontSize: 13.5, height: 1.45, color: _textSecondary),
              ),
              const SizedBox(height: 16),
              Container(
                width: double.infinity,
                padding: const EdgeInsets.all(14),
                decoration: BoxDecoration(
                  color: BabifixDesign.ciBlue.withValues(alpha: 0.07),
                  borderRadius: BorderRadius.circular(14),
                  border: Border.all(
                      color: BabifixDesign.ciBlue.withValues(alpha: 0.25)),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text('Caution demandée',
                        style: TextStyle(
                            fontSize: 12, color: _textSecondary)),
                    const SizedBox(height: 4),
                    Text('$montant FCFA',
                        style: TextStyle(
                            fontSize: 24,
                            fontWeight: FontWeight.w900,
                            color: _textPrimary)),
                    const SizedBox(height: 4),
                    Row(
                      children: [
                        Icon(Icons.info_outline_rounded,
                            size: 14, color: BabifixDesign.ciBlue),
                        const SizedBox(width: 5),
                        Expanded(
                          child: Text(
                            'Entièrement déduite de votre devis final si vous '
                            'l\'acceptez.',
                            style: TextStyle(
                                fontSize: 11.5,
                                color: _textSecondary,
                                height: 1.35),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
              if (r.cautionMotif.trim().isNotEmpty) ...[
                const SizedBox(height: 12),
                Text('Motif du prestataire',
                    style: TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                        color: _textSecondary)),
                const SizedBox(height: 3),
                Text(r.cautionMotif,
                    style: TextStyle(
                        fontSize: 13.5, height: 1.4, color: _textPrimary)),
              ],
              const SizedBox(height: 20),
              Row(
                children: [
                  Expanded(
                    child: OutlinedButton(
                      onPressed: () => Navigator.pop(ctx, false),
                      style: OutlinedButton.styleFrom(
                        padding: const EdgeInsets.symmetric(vertical: 13),
                        side: BorderSide(
                            color: _textSecondary.withValues(alpha: 0.3)),
                      ),
                      child: Text('Plus tard',
                          style: TextStyle(
                              fontWeight: FontWeight.w700,
                              color: _textPrimary)),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    flex: 2,
                    child: FilledButton(
                      onPressed: () => Navigator.pop(ctx, true),
                      style: FilledButton.styleFrom(
              foregroundColor: Colors.white,
                        backgroundColor: BabifixDesign.ciOrange,
                        padding: const EdgeInsets.symmetric(vertical: 13),
                      ),
                      child: const Text('Payer la caution',
                          style: TextStyle(
                              fontWeight: FontWeight.w800, fontSize: 15)),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 2),
              Center(
                child: TextButton(
                  onPressed: () {
                    Navigator.pop(ctx, false);
                    _declineVisit(r);
                  },
                  child: const Text('Refuser cette visite',
                      style: TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w600,
                          color: Color(0xFFEF4444))),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _payRemainder(ClientReservation r) async {
    if (authToken == null || r.reference.isEmpty) return;
    // Solde (70 %) payé via le même écran escrow/GeniusPay : il détecte la
    // phase "solde" et facture uniquement le reste dû.
    await Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => EscrowQuoteScreen(reservationReference: r.reference),
      ),
    );
    await _loadRemoteData();
  }

  // ── Statut → style visuel (couleur, icône, libellé, étape timeline) ──
  ({Color color, IconData icon, String label, int step}) _resaStatusMeta(
      ClientReservation r) {
    final s = r.status.trim();
    final low = s.toLowerCase();
    if (low.contains('annul')) {
      return (color: const Color(0xFFEF4444), icon: Icons.cancel_rounded,
          label: 'Annulée', step: 0);
    }
    // Le prestataire a terminé mais le CLIENT n'a pas encore confirmé.
    // État DISTINCT (surtout pas « Terminée ») : il reste l'étape de
    // confirmation. Timeline : intervention faite, « Terminé » encore en attente.
    // On le place avant le test « terminé » pour ignorer d'éventuels flags
    // résiduels (receipt/solde) tant que le client n'a pas confirmé.
    if (s == 'En attente client' && !r.clientConfirmed) {
      return (color: const Color(0xFFF59E0B), icon: Icons.fact_check_rounded,
          label: 'À confirmer', step: 3);
    }
    // Terminée : statut backend « Terminee/DONE », OU prestation confirmée par
    // le client / reçu disponible (cas espèces où le statut reste « Confirmee »).
    // Aligne la fiche détail sur le regroupement « Terminées » de la liste :
    // timeline complète (étape 4) + bouton « Voir le reçu ».
    if (low.contains('termin') || r.clientConfirmed || r.receiptAvailable) {
      return (color: const Color(0xFF22C55E), icon: Icons.verified_rounded,
          label: 'Terminée', step: 4);
    }
    if (s == 'INTERVENTION_EN_COURS' || low == 'en cours' ||
        low.contains('cours')) {
      return (color: const Color(0xFF4CC9F0), icon: Icons.build_circle_rounded,
          label: 'Intervention en cours', step: 3);
    }
    if (s == 'DEVIS_ACCEPTE' || low.contains('confirm')) {
      return (color: const Color(0xFF4CC9F0), icon: Icons.task_alt_rounded,
          label: 'Devis accepté', step: 2);
    }
    if (s == 'DEVIS_ENVOYE') {
      return (color: const Color(0xFFF59E0B), icon: Icons.description_rounded,
          label: 'Devis reçu', step: 2);
    }
    if (s == 'DEVIS_EN_COURS') {
      return (color: const Color(0xFFF59E0B), icon: Icons.hourglass_top_rounded,
          label: 'Devis en préparation', step: 1);
    }
    // DEMANDE_ENVOYEE / En attente
    return (color: const Color(0xFFF59E0B), icon: Icons.send_rounded,
        label: r.statusLabel.isNotEmpty ? r.statusLabel : 'Demande envoyée',
        step: 1);
  }

  String _formatAmountLabel(String raw) {
    final n = double.tryParse(raw);
    if (n == null || n <= 0) return 'Montant sur devis';
    return formatFcfa(n.round());
  }

  void _showReservationDetails(ClientReservation r) {
    final meta = _resaStatusMeta(r);
    final isCompleted = meta.step == 4;
    final isCancelled = r.status.toLowerCase().contains('annul');
    // "Payer" en ligne : seulement si pas terminé/annulé.
    final showPayOnline = r.canPay && !isCompleted && !isCancelled;

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) => DraggableScrollableSheet(
        initialChildSize: 0.68,
        minChildSize: 0.45,
        maxChildSize: 0.95,
        builder: (_, controller) => Container(
          decoration: BoxDecoration(
            color: _isLight ? const Color(0xFFF8FAFC) : const Color(0xFF0F1F38),
            borderRadius: const BorderRadius.vertical(top: Radius.circular(24)),
          ),
          child: ListView(
            controller: controller,
            padding: EdgeInsets.zero,
            children: [
              // Drag handle
              Center(
                child: Container(
                  width: 44,
                  height: 5,
                  margin: const EdgeInsets.only(top: 12, bottom: 8),
                  decoration: BoxDecoration(
                    color: _textSecondary.withValues(alpha: 0.3),
                    borderRadius: BorderRadius.circular(3),
                  ),
                ),
              ),

              // ── Header coloré selon le statut ──
              Container(
                margin: const EdgeInsets.fromLTRB(16, 8, 16, 0),
                padding: const EdgeInsets.all(18),
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                    colors: [
                      meta.color.withValues(alpha: 0.20),
                      meta.color.withValues(alpha: 0.06),
                    ],
                  ),
                  borderRadius: BorderRadius.circular(18),
                  border: Border.all(color: meta.color.withValues(alpha: 0.35)),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Container(
                          padding: const EdgeInsets.all(10),
                          decoration: BoxDecoration(
                            color: meta.color.withValues(alpha: 0.18),
                            borderRadius: BorderRadius.circular(12),
                          ),
                          child: Icon(meta.icon, color: meta.color, size: 22),
                        ),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                r.title,
                                style: TextStyle(
                                  fontSize: 17,
                                  fontWeight: FontWeight.w900,
                                  color: _textPrimary,
                                ),
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                              ),
                              const SizedBox(height: 2),
                              Text(
                                meta.label,
                                style: TextStyle(
                                  fontSize: 12.5,
                                  fontWeight: FontWeight.w700,
                                  color: meta.color,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),
                    Row(
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text('Montant',
                                style: TextStyle(
                                    fontSize: 11,
                                    color: _textSecondary,
                                    fontWeight: FontWeight.w600)),
                            const SizedBox(height: 2),
                            Text(
                              _formatAmountLabel(r.amount),
                              style: const TextStyle(
                                fontSize: 24,
                                fontWeight: FontWeight.w900,
                                color: Color(0xFF4CC9F0),
                              ),
                            ),
                          ],
                        ),
                        const Spacer(),
                        Container(
                          padding: const EdgeInsets.symmetric(
                              horizontal: 10, vertical: 5),
                          decoration: BoxDecoration(
                            color: _isLight
                                ? Colors.white
                                : Colors.white.withValues(alpha: 0.08),
                            borderRadius: BorderRadius.circular(8),
                          ),
                          child: Row(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Icon(
                                r.paymentType == 'MOBILE_MONEY'
                                    ? Icons.phone_iphone_rounded
                                    : Icons.payments_rounded,
                                size: 13,
                                color: _textSecondary,
                              ),
                              const SizedBox(width: 5),
                              Text(
                                r.paymentType == 'MOBILE_MONEY'
                                    ? 'Mobile Money'
                                    : 'Espèces',
                                style: TextStyle(
                                    fontSize: 11.5,
                                    color: _textSecondary,
                                    fontWeight: FontWeight.w600),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),

              // ── Timeline de progression ──
              if (!isCancelled)
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 20, 16, 4),
                  child: _ResaTimeline(currentStep: meta.step),
                ),

              // ── Infos détaillées ──
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 14, 16, 4),
                child: Column(
                  children: [
                    if (r.whenLabel.isNotEmpty)
                      _detailRow(Icons.schedule_rounded, 'Quand', r.whenLabel),
                    if (r.addressLabel.isNotEmpty)
                      _detailRow(Icons.location_on_outlined, 'Adresse',
                          r.addressLabel),
                    if (r.reference.isNotEmpty)
                      _detailRow(Icons.tag_rounded, 'Référence', r.reference),
                  ],
                ),
              ),

              // ── Carte du lieu d'intervention ──
              if (r.latitude != null && r.longitude != null &&
                  isInCotedIvoire(r.latitude!, r.longitude!))
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 16, 16, 0),
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(14),
                    child: BabifixOsmStaticPreview(
                      center: LatLng(r.latitude!, r.longitude!),
                      height: 140,
                    ),
                  ),
                ),

              // ── Caution en séquestre (où est l'argent ?) ──
              // Dès que la caution est réglée, le client voit clairement OÙ
              // est son argent MAINTENANT : en séquestre tant que la visite
              // n'a pas eu lieu (le prestataire n'est payé qu'APRÈS l'avoir
              // effectuée — voir api_prestataire_visite_done côté serveur),
              // puis versée une fois la visite faite. Avant ce correctif, le
              // message restait "bloquée en séquestre" même après le
              // versement réel au prestataire — factuellement faux.
              if (r.cautionPayee)
                Container(
                  margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: (r.visiteEffectuee
                            ? const Color(0xFF22C55E)
                            : const Color(0xFF06B6D4))
                        .withValues(alpha: 0.10),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(
                        color: (r.visiteEffectuee
                                ? const Color(0xFF22C55E)
                                : const Color(0xFF06B6D4))
                            .withValues(alpha: 0.35)),
                  ),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Icon(
                        r.visiteEffectuee
                            ? Icons.check_circle_rounded
                            : Icons.lock_rounded,
                        color: r.visiteEffectuee
                            ? const Color(0xFF22C55E)
                            : const Color(0xFF06B6D4),
                        size: 18,
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    r.visiteEffectuee
                                        ? 'Caution versée au prestataire'
                                        : 'Caution bloquée en séquestre',
                                    style: TextStyle(
                                        color: _textPrimary,
                                        fontWeight: FontWeight.w800,
                                        fontSize: 13),
                                  ),
                                ),
                                if (r.cautionMontant > 0)
                                  Text(
                                    '${r.cautionMontant.toStringAsFixed(0)} FCFA',
                                    style: TextStyle(
                                        color: r.visiteEffectuee
                                            ? const Color(0xFF4ADE80)
                                            : const Color(0xFF22D3EE),
                                        fontWeight: FontWeight.w900,
                                        fontSize: 14),
                                  ),
                              ],
                            ),
                            const SizedBox(height: 3),
                            Text(
                              r.visiteEffectuee
                                  ? 'Le prestataire a effectué la visite : cette '
                                      'somme lui a été intégralement reversée '
                                      '(déplacement rémunéré).'
                                  : 'Conservée en sécurité par BABIFIX tant que le '
                                      'prestataire n\'a pas encore fait la visite : '
                                      'ni versée, ni perdue. Remboursable si vous '
                                      'signalez un problème justifié.',
                              style: TextStyle(
                                  color: _textSecondary,
                                  fontSize: 11.5,
                                  height: 1.35),
                            ),
                            if (!r.visiteEffectuee &&
                                r.fraisMiseEnRelation > 0) ...[
                              const SizedBox(height: 6),
                              Row(
                                children: [
                                  Icon(Icons.info_outline_rounded,
                                      size: 13,
                                      color: _textSecondary.withValues(alpha: 0.8)),
                                  const SizedBox(width: 5),
                                  Expanded(
                                    child: Text(
                                      'Distinct des ${r.fraisMiseEnRelation.toStringAsFixed(0)} '
                                      'FCFA de frais de mise en relation, déjà '
                                      'encaissés par BABIFIX (non remboursables, '
                                      'sauf litige).',
                                      style: TextStyle(
                                          color: _textSecondary.withValues(alpha: 0.85),
                                          fontSize: 10.5,
                                          height: 1.3,
                                          fontStyle: FontStyle.italic),
                                    ),
                                  ),
                                ],
                              ),
                            ],
                          ],
                        ),
                      ),
                    ],
                  ),
                ),

              // ── Litige ouvert (si applicable) ──
              if (r.disputeOuverte)
                Container(
                  margin: const EdgeInsets.fromLTRB(16, 12, 16, 0),
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(
                    color: const Color(0xFFF59E0B).withValues(alpha: 0.12),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(
                        color: const Color(0xFFF59E0B).withValues(alpha: 0.4)),
                  ),
                  child: Row(
                    children: [
                      const Icon(Icons.gavel_rounded,
                          color: Color(0xFFF59E0B), size: 18),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          'Litige en cours : suivi avec BABIFIX',
                          style: TextStyle(
                            color: _textPrimary,
                            fontWeight: FontWeight.w600,
                            fontSize: 12.5,
                          ),
                        ),
                      ),
                    ],
                  ),
                ),

              // ── Actions contextuelles ──
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 20, 16, 28),
                child: _buildResaActions(
                  ctx, r, meta,
                  showPayOnline: showPayOnline,
                  isCompleted: isCompleted,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _detailRow(IconData icon, String label, String value) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 7),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, size: 16, color: _textSecondary),
          const SizedBox(width: 10),
          Text('$label : ',
              style: TextStyle(
                  fontSize: 13,
                  color: _textSecondary,
                  fontWeight: FontWeight.w600)),
          Expanded(
            child: Text(value,
                style: TextStyle(
                    fontSize: 13,
                    color: _textPrimary,
                    fontWeight: FontWeight.w600)),
          ),
        ],
      ),
    );
  }

  Widget _buildResaActions(
    BuildContext ctx,
    ClientReservation r,
    ({Color color, IconData icon, String label, int step}) meta, {
    required bool showPayOnline,
    required bool isCompleted,
  }) {
    final actions = <Widget>[];

    if (r.canConfirmService) {
      actions.add(_resaActionBtn(
        icon: Icons.check_circle_outline_rounded,
        label: 'Confirmer la prestation',
        primary: true,
        onTap: () {
          Navigator.pop(ctx);
          _confirmPrestationClient(r);
        },
      ));
    }
    if (r.canViewDevis || r.canAcceptDevis || r.status == 'DEVIS_ENVOYE' || meta.step >= 2) {
      actions.add(_resaActionBtn(
        icon: Icons.description_outlined,
        label: 'Consulter le devis',
        primary: r.canAcceptDevis || r.status == 'DEVIS_ENVOYE',
        accent: const Color(0xFF4CC9F0),
        onTap: () {
          Navigator.pop(ctx);
          Navigator.of(context).push<void>(
            MaterialPageRoute(
              builder: (_) => DevisKanbanScreen(
                reservationReference: r.reference,
              ),
            ),
          );
        },
      ));
    }
    if (r.canPayDeposit) {
      actions.add(_resaActionBtn(
        icon: Icons.download_rounded,
        label: "Payer l'acompte (30%)",
        primary: true,
        onTap: () {
          Navigator.pop(ctx);
          _payDeposit(r);
        },
      ));
    }
    if (r.canPayRemainder) {
      actions.add(_resaActionBtn(
        icon: Icons.done_all_rounded,
        label: "Payer le solde final",
        primary: true,
        onTap: () {
          Navigator.pop(ctx);
          _payRemainder(r);
        },
      ));
    }
    if (r.needCashRemainder) {
      actions.add(_resaActionBtn(
        icon: Icons.money_rounded,
        label: "Solde à régler en espèces",
        accent: const Color(0xFF22C55E),
        onTap: () {
          Navigator.pop(ctx);
          showBabifixToast(
            context,
            type: BabifixToastType.info,
            message: 'Payez le solde de ${r.amount} directement au prestataire en espèces.',
          );
        },
      ));
    }
    if (showPayOnline) {
      actions.add(_resaActionBtn(
        icon: Icons.payment_rounded,
        label: 'Payer en ligne',
        primary: true,
        onTap: () {
          Navigator.pop(ctx);
          if (r.id > 0) {
            Navigator.of(context).push<void>(
              MaterialPageRoute(
                builder: (_) => PaymentScreen(
                  reservationId: r.id,
                  serviceTitle: r.title,
                ),
              ),
            );
          } else {
            _openPostPrestationPaySheet(r);
          }
        },
      ));
    }
    if ((r.status == 'Confirmee' ||
            r.status == 'Confirmée' ||
            r.status == 'En cours' ||
            r.status == 'INTERVENTION_EN_COURS') &&
        !r.arrivalQrVerified) {
      actions.add(_resaActionBtn(
        icon: Icons.qr_code_scanner_rounded,
        label: 'Valider QR d\'arrivée (Garantie)',
        accent: const Color(0xFF06B6D4),
        onTap: () {
          Navigator.pop(ctx);
          _openVerifyArrivalQrSheet(r);
        },
      ));
    }
    if (_canDeclareCash(r)) {
      actions.add(_resaActionBtn(
        icon: Icons.swipe_rounded,
        label: 'Glisser pour confirmer espèces',
        accent: const Color(0xFF22C55E),
        onTap: () {
          Navigator.pop(ctx);
          _showSwipeConfirmCash(r);
        },
      ));
    }
    if (r.canRate) {
      actions.add(_resaActionBtn(
        icon: r.rated ? Icons.star_rounded : Icons.star_outline_rounded,
        label: r.rated ? 'Déjà noté' : 'Noter le prestataire',
        accent: r.rated ? const Color(0xFFCBD5E1) : const Color(0xFFF59E0B),
        onTap: r.rated
            ? null
            : () {
                Navigator.pop(ctx);
                _rateReservation(r);
              },
      ));
    }
    if (isCompleted) {
      // Reçu
      actions.add(_resaActionBtn(
        icon: Icons.receipt_long_rounded,
        label: 'Voir le reçu',
        onTap: () {
          Navigator.pop(ctx);
          Navigator.of(context).push<void>(
            MaterialPageRoute(
              builder: (_) => PremiumReceiptScreen(
                reservationReference: r.reference,
              ),
            ),
          );
        },
      ));
    }
    // Signaler un problème : possible dès que la caution est réglée (litige +
    // remboursement possible si souci pendant la visite) OU en fin de résa.
    if (!r.disputeOuverte && (isCompleted || meta.step >= 3 || r.cautionPayee)) {
      actions.add(_resaActionBtn(
        icon: Icons.report_problem_outlined,
        label: r.cautionPayee && meta.step < 3
            ? 'Signaler un problème (remboursement caution)'
            : 'Signaler un problème',
        accent: const Color(0xFFEF4444),
        onTap: () {
          Navigator.pop(ctx);
          if (_blockNewReservationIfMaintenance()) return;
          Navigator.of(context).push(
            MaterialPageRoute(
              builder: (_) => DisputeOpenScreen(
                reservationReference: r.reference,
                reservationTitle: r.title,
              ),
            ),
          );
        },
      ));
    }

    final isRefused = r.status.toUpperCase().contains('REFUS') ||
        r.statusLabel.toLowerCase().contains('refus');
    if (isRefused) {
      actions.add(_resaActionBtn(
        icon: Icons.edit_calendar_rounded,
        label: 'Modifier ma demande',
        primary: true,
        onTap: () {
          Navigator.pop(ctx);
          Navigator.of(context).push(
            MaterialPageRoute(
              builder: (_) => BookingFlowScreen(
                serviceTitle:
                    r.serviceTitle.isNotEmpty ? r.serviceTitle : r.title,
                servicePrice: 0,
                onConfirm: (data) async {
                  final ok = await _createReservation(
                    ClientService(
                      title: r.serviceTitle.isNotEmpty
                          ? r.serviceTitle
                          : r.title,
                      category: 'SERVICE',
                      duration: 'Disponible',
                      price: 0,
                      rating: 5.0,
                      verified: true,
                      color: const Color(0xFF0284C7),
                      imageUrl: 'assets/images/service-plomberie.jpg',
                    ),
                    flowData: data,
                  );
                  return {'ok': ok};
                },
              ),
            ),
          );
        },
      ));
    }

    if (actions.isEmpty) {
      return Container(
        padding: const EdgeInsets.all(16),
        decoration: BoxDecoration(
          color: _isLight
              ? Colors.white
              : Colors.white.withValues(alpha: 0.05),
          borderRadius: BorderRadius.circular(12),
        ),
        child: Row(
          children: [
            Icon(Icons.info_outline_rounded,
                size: 18, color: _textSecondary),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                'Aucune action requise pour le moment.',
                style: TextStyle(color: _textSecondary, fontSize: 13),
              ),
            ),
          ],
        ),
      );
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text('Actions',
            style: TextStyle(
                fontSize: 14,
                fontWeight: FontWeight.w800,
                color: _textPrimary)),
        const SizedBox(height: 12),
        ...actions
            .expand((w) => [w, const SizedBox(height: 10)])
            .toList()
          ..removeLast(),
      ],
    );
  }

  Widget _resaActionBtn({
    required IconData icon,
    required String label,
    VoidCallback? onTap,
    bool primary = false,
    Color? accent,
  }) {
    final c = accent ?? const Color(0xFF4CC9F0);
    if (primary) {
      return BabifixButton(
        label: label,
        icon: icon,
        height: 50,
        backgroundColor: accent,
        onPressed: onTap,
      );
    }
    return BabifixButton(
      label: label,
      icon: icon,
      height: 48,
      isOutlined: true,
      foregroundColor: c,
      onPressed: onTap,
    );
  }

  Future<void> _confirmPrestationClient(ClientReservation r) async {
    if (r.reference.isEmpty) return;
    final tok = await BabifixUserStore.ensureValidApiToken();
    if (tok == null || tok.isEmpty) return;
    authToken = tok;
    try {
      final res = await BabifixUserStore.authPost(
        '/api/client/reservations/${Uri.encodeComponent(r.reference)}/confirm-prestation',
        body: '{}',
      );
      if (!mounted) return;
      if (res.statusCode == 200) {
        showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Prestation confirmee : vous pouvez choisir le mode de paiement.',
      );
        await _loadRemoteData();
      } else {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: _friendlyHttpError(res.statusCode),
      );
      }
    } catch (e) {
      if (mounted) {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: 'Une erreur est survenue. Veuillez réessayer.',
      );
      }
    }
  }

  Future<void> _openPostPrestationPaySheet(ClientReservation r) async {
    if (authToken == null || r.reference.isEmpty) return;
    final methods = paymentMethodsRemote.isNotEmpty
        ? paymentMethodsRemote
        : const [
            PaymentMethodOption(id: 'ESPECES', label: 'Especes', logoUrl: ''),
            PaymentMethodOption(
              id: 'ORANGE_MONEY',
              label: 'Orange Money',
              logoUrl: '',
            ),
            PaymentMethodOption(
              id: 'MTN_MOMO',
              label: 'MTN Mobile Money',
              logoUrl: '',
            ),
            PaymentMethodOption(id: 'WAVE', label: 'Wave', logoUrl: ''),
            PaymentMethodOption(id: 'MOOV', label: 'Moov Money', logoUrl: ''),
          ];
    final selectedRef = <String>[methods.first.id];
    final noteCtrl = TextEditingController();
    final ok = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.only(
          left: 20,
          right: 20,
          bottom: MediaQuery.paddingOf(ctx).bottom + 16,
          top: 8,
        ),
        child: StatefulBuilder(
          builder: (ctx, setModal) => SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  'Paiement : ${r.reference}',
                  style: const TextStyle(
                    fontWeight: FontWeight.w800,
                    fontSize: 17,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  'Choisissez votre moyen de paiement',
                  style: TextStyle(fontSize: 13, color: _textSecondary),
                ),
                const SizedBox(height: 14),
                Wrap(
                  spacing: 10,
                  runSpacing: 10,
                  children: [
                    for (final m in methods)
                      InkWell(
                        onTap: () => setModal(() => selectedRef[0] = m.id),
                        borderRadius: BorderRadius.circular(14),
                        child: Container(
                          width: 158,
                          padding: const EdgeInsets.all(10),
                          decoration: BoxDecoration(
                            borderRadius: BorderRadius.circular(14),
                            border: Border.all(
                              color: selectedRef[0] == m.id
                                  ? const Color(0xFF4CC9F0)
                                  : const Color(0x220F172A),
                              width: selectedRef[0] == m.id ? 2 : 1,
                            ),
                            color: const Color(0xFFF8FAFC),
                          ),
                          child: Column(
                            children: [
                              SizedBox(
                                height: 44,
                                child: Center(
                                  child: BabifixPaymentMethodLogo(
                                    methodId: m.id,
                                    logoUrl: m.logoUrl.isNotEmpty
                                        ? m.logoUrl
                                        : null,
                                    height: 40,
                                  ),
                                ),
                              ),
                              const SizedBox(height: 6),
                              Text(
                                m.label,
                                textAlign: TextAlign.center,
                                style: const TextStyle(
                                  fontWeight: FontWeight.w700,
                                  fontSize: 12,
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                  ],
                ),
                const SizedBox(height: 14),
                TextField(
                  controller: noteCtrl,
                  maxLines: 2,
                  decoration: const InputDecoration(
                    labelText: 'Message (optionnel)',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 16),
                FilledButton(
                  onPressed: () => Navigator.pop(ctx, true),
                  child: const Text('Valider le paiement'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
    final noteText = noteCtrl.text.trim();
    noteCtrl.dispose();
    if (ok != true) return;
    final tok = await BabifixUserStore.ensureValidApiToken();
    if (tok == null || tok.isEmpty) return;
    authToken = tok;
    try {
      final res = await BabifixUserStore.authPost(
        '/api/client/reservations/${Uri.encodeComponent(r.reference)}/pay-post-prestation',
        body: jsonEncode({
          'payment_method_id': selectedRef[0],
          'message': noteText,
        }),
      );
      if (!mounted) return;
      if (res.statusCode == 200) {
        showBabifixToast(
        context,
        type: BabifixToastType.success,
        message: 'Mode de paiement enregistre.',
      );
        await _loadRemoteData();
      } else {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: _friendlyHttpError(res.statusCode),
      );
      }
    } catch (e) {
      if (mounted) {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: 'Une erreur est survenue. Veuillez réessayer.',
      );
      }
    }
  }

  Future<void> _contactAdminMail() async {
    final cfg = BabifixRemoteConfig.instance.current;
    final email = contactAdminEmail.trim().isNotEmpty
        ? contactAdminEmail.trim()
        : cfg.supportEmail;
    final phone = cfg.supportPhone.trim();
    final whatsapp = cfg.supportWhatsapp.trim();

    await showModalBottomSheet<void>(
      context: context,
      backgroundColor: _isLight ? Colors.white : BabifixDesign.navySurface,
      showDragHandle: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (ctx) => Padding(
        padding: const EdgeInsets.fromLTRB(20, 4, 20, 28),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Container(
                  width: 42,
                  height: 42,
                  decoration: BoxDecoration(
                    color: BabifixDesign.ciOrange.withValues(alpha: 0.14),
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: const Icon(
                    Icons.support_agent_rounded,
                    color: BabifixDesign.ciOrange,
                    size: 22,
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Contacter le Support BABIFIX',
                        style: TextStyle(
                          fontSize: 18,
                          fontWeight: FontWeight.w800,
                          color: _textPrimary,
                        ),
                      ),
                      Text(
                        'Assistance client disponible 7j/7',
                        style: TextStyle(fontSize: 12.5, color: _textSecondary),
                      ),
                    ],
                  ),
                ),
              ],
            ),
            const SizedBox(height: 18),
            if (whatsapp.isNotEmpty)
              _clientContactTile(
                icon: Icons.chat_rounded,
                color: const Color(0xFF16A34A),
                title: 'Écrire sur WhatsApp',
                subtitle: whatsapp,
                onTap: () async {
                  Navigator.pop(ctx);
                  final digits = whatsapp.replaceAll(RegExp(r'[^0-9]'), '');
                  final msg = Uri.encodeComponent(
                    'Bonjour Support BABIFIX, ici $profileName.',
                  );
                  final waUri = Uri.parse('https://wa.me/$digits?text=$msg');
                  if (!await launchUrl(waUri, mode: LaunchMode.externalApplication)) {
                    await Clipboard.setData(ClipboardData(text: whatsapp));
                    if (mounted) {
                      showBabifixToast(
                        context,
                        type: BabifixToastType.info,
                        message: 'Numéro WhatsApp copié : $whatsapp',
                      );
                    }
                  }
                },
              ),
            if (phone.isNotEmpty) ...[
              const SizedBox(height: 10),
              _clientContactTile(
                icon: Icons.phone_in_talk_rounded,
                color: const Color(0xFF0284C7),
                title: 'Appeler le Support',
                subtitle: phone,
                onTap: () async {
                  Navigator.pop(ctx);
                  final telUri =
                      Uri(scheme: 'tel', path: phone.replaceAll(' ', ''));
                  if (!await launchUrl(telUri)) {
                    await Clipboard.setData(ClipboardData(text: phone));
                    if (mounted) {
                      showBabifixToast(
                        context,
                        type: BabifixToastType.info,
                        message: 'Numéro copié : $phone',
                      );
                    }
                  }
                },
              ),
            ],
            const SizedBox(height: 10),
            _clientContactTile(
              icon: Icons.email_outlined,
              color: BabifixDesign.ciOrange,
              title: 'Envoyer un email',
              subtitle: email,
              onTap: () async {
                Navigator.pop(ctx);
                final mailUri = Uri(
                  scheme: 'mailto',
                  path: email,
                  queryParameters: {'subject': 'BABIFIX : Support client'},
                );
                if (!await launchUrl(mailUri)) {
                  await Clipboard.setData(ClipboardData(text: email));
                  if (mounted) {
                    showBabifixToast(
                      context,
                      type: BabifixToastType.success,
                      message: 'Email support copié : $email',
                    );
                  }
                }
              },
            ),
          ],
        ),
      ),
    );
  }

  Widget _clientContactTile({
    required IconData icon,
    required Color color,
    required String title,
    required String subtitle,
    required VoidCallback onTap,
  }) {
    final bg = _isLight ? const Color(0xFFF8FAFC) : const Color(0xFF132645);
    final border = _isLight ? const Color(0xFFE2E8F0) : const Color(0xFF1E3A63);
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(14),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: border),
        ),
        child: Row(
          children: [
            Container(
              width: 38,
              height: 38,
              decoration: BoxDecoration(
                color: color.withValues(alpha: 0.14),
                borderRadius: BorderRadius.circular(11),
              ),
              child: Icon(icon, color: color, size: 20),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    style: TextStyle(
                      color: _textPrimary,
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                  Text(
                    subtitle,
                    style: TextStyle(color: _textSecondary, fontSize: 12),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                ],
              ),
            ),
            Icon(Icons.arrow_forward_ios_rounded, size: 14, color: _textSecondary),
          ],
        ),
      ),
    );
  }

  Future<void> _rateReservation(ClientReservation r) async {
    if (authToken == null || r.reference.isEmpty) return;
    var stars = 5;
    final commentCtrl = TextEditingController();
    final photos = <Uint8List>[];
    final cs = Theme.of(context).colorScheme;

    final go = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      useSafeArea: true,
      builder: (ctx) {
        return Padding(
          padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(ctx).bottom),
          child: StatefulBuilder(
            builder: (ctx, setS) {
              return SingleChildScrollView(
                padding: EdgeInsets.fromLTRB(
                  20,
                  4,
                  20,
                  16 + MediaQuery.paddingOf(ctx).bottom,
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text(
                      'Votre avis',
                      style: TextStyle(
                        fontSize: 22,
                        fontWeight: FontWeight.w800,
                        color: cs.onSurface,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                        'La prestation est passee',
                      style: TextStyle(
                        fontSize: 14,
                        color: cs.onSurfaceVariant,
                        height: 1.35,
                      ),
                    ),
                    const SizedBox(height: 18),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        for (var n = 1; n <= 5; n++)
                          IconButton(
                            padding: const EdgeInsets.symmetric(horizontal: 4),
                            onPressed: () => setS(() => stars = n),
                            icon: Icon(
                              n <= stars
                                  ? Icons.star_rounded
                                  : Icons.star_outline_rounded,
                              size: 42,
                              color: n <= stars
                                  ? const Color(0xFFF59E0B)
                                  : cs.outlineVariant,
                            ),
                          ),
                      ],
                    ),
                    Center(
                      child: Text(
                        '$stars / 5',
                        style: TextStyle(
                          fontWeight: FontWeight.w700,
                          fontSize: 15,
                          color: cs.onSurfaceVariant,
                        ),
                      ),
                    ),
                    if (r.latitude != null && r.longitude != null &&
                        isInCotedIvoire(r.latitude!, r.longitude!)) ...[
                      const SizedBox(height: 20),
                      Text(
                        'Lieu de l\'intervention',
                        style: TextStyle(
                          fontWeight: FontWeight.w700,
                          fontSize: 13,
                          color: cs.onSurface.withValues(alpha: 0.88),
                        ),
                      ),
                      const SizedBox(height: 8),
                      BabifixOsmStaticPreview(
                        center: LatLng(r.latitude!, r.longitude!),
                        height: 140,
                      ),
                      if (r.addressLabel.isNotEmpty) ...[
                        const SizedBox(height: 8),
                        Text(
                          r.addressLabel,
                          style: TextStyle(
                            fontSize: 13,
                            color: cs.onSurfaceVariant,
                            height: 1.35,
                          ),
                        ),
                      ],
                    ],
                    const SizedBox(height: 20),
                    MessageWithPhotosField(
                      controller: commentCtrl,
                      photos: photos,
                      onPhotosChanged: (p) => setS(() {
                        photos
                          ..clear()
                          ..addAll(p);
                      }),
                      maxPhotos: 5,
                      hint: 'Commentaire ou details utiles (optionnel)',
                      messageHeading: 'Commentaire',
                      photosHeading: 'Photos avec votre avis',
                    ),
                    const SizedBox(height: 24),
                    Row(
                      children: [
                        TextButton(
                          onPressed: () => Navigator.pop(ctx, false),
                          child: const Text('Annuler'),
                        ),
                        const Spacer(),
                        FilledButton(
                          onPressed: () => Navigator.pop(ctx, true),
                          child: const Text('Envoyer'),
                        ),
                      ],
                    ),
                  ],
                ),
              );
            },
          ),
        );
      },
    );

    final commentaire = commentCtrl.text.trim();
    commentCtrl.dispose();

    if (go != true) return;

    final photoRows = photos
        .map((b) => 'data:image/jpeg;base64,${base64Encode(b)}')
        .toList();

    try {
      final path =
          '/api/client/reservations/${Uri.encodeComponent(r.reference)}/rating';
      final res = await BabifixUserStore.authPost(
        path,
        body: jsonEncode({
          'note': stars,
          'commentaire': commentaire,
          if (photoRows.isNotEmpty) 'photo_attachments': photoRows,
        }),
      );
      if (!mounted) return;
      if (res.statusCode == 200) {
        r.rated = true;
        showBabifixToast(
        context,
        type: BabifixToastType.info,
        message: 'Merci pour votre avis !',
      );
        await _loadRemoteData();
      } else {
        showBabifixToast(
        context,
        type: BabifixToastType.error,
        message: _friendlyHttpError(res.statusCode),
      );
      }
    } catch (e) {
      if (mounted) {
        showBabifixToast(
        context,
        type: BabifixToastType.info,
        message: 'Une erreur est survenue lors de l\'envoi de votre avis.',
      );
      }
    }
  }

  Color _parseHexColor(String input) {
    final value = input.replaceFirst('#', '');
    if (value.length == 6) {
      return Color(int.parse('FF$value', radix: 16));
    }
    return const Color(0xFF1F2937);
  }

  Widget _buildMediaImage(
    String rawPath, {
    String fallbackAsset = 'assets/images/babifix-logo.png',
    IconData fallbackIcon = Icons.image_outlined,
  }) {
    final resolved = babifixResolveMediaUrl(rawPath);
    Widget fallback() {
      if (fallbackAsset.isNotEmpty) {
        return Image.asset(
          fallbackAsset,
          fit: BoxFit.cover,
          errorBuilder: (_, __, ___) => DecoratedBox(
            decoration: const BoxDecoration(color: Color(0xFF0F172A)),
            child: Center(
              child: Icon(fallbackIcon, size: 32, color: Colors.white54),
            ),
          ),
        );
      }
      return DecoratedBox(
        decoration: const BoxDecoration(color: Color(0xFF0F172A)),
        child: Center(
          child: Icon(fallbackIcon, size: 32, color: Colors.white54),
        ),
      );
    }

    if (resolved.isEmpty) return fallback();
    if (resolved.startsWith('http://') || resolved.startsWith('https://')) {
      return Image.network(
        resolved,
        fit: BoxFit.cover,
        errorBuilder: (_, __, ___) => fallback(),
      );
    }
    if (resolved.startsWith('assets/')) {
      return Image.asset(
        resolved,
        fit: BoxFit.cover,
        errorBuilder: (_, __, ___) => fallback(),
      );
    }
    return fallback();
  }

  Future<void> _openAuth() async {
    if (!mounted) return;
    await Navigator.of(context).push<void>(
      MaterialPageRoute(
        builder: (ctx) => AuthScreen(
          onAuthSuccess: () async {
            Navigator.of(ctx).pop();
            final fresh = await BabifixUserStore.ensureValidApiToken();
            authToken = fresh;
            if (mounted) {
              setState(() => sessionLoggedIn = fresh != null && fresh.isNotEmpty);
              await _loadProfile();
              await _loadRemoteData();
              await _refreshUnreadChat();
              await _attachClientRealtime();
            }
          },
        ),
      ),
    );
  }

  Future<void> _openMessages() async {
    if (!mounted) return;
    final token = await BabifixUserStore.getApiToken();
    if (!mounted) return;
    if (token == null || token.isEmpty) {
      final wantLogin = await promptLoginRequired(
        context,
        action: 'voir vos messages',
      );
      if (!mounted || !wantLogin) return;
      setState(() => navIndex = 4);
      await _openAuth();
      return;
    }
    setState(() => authToken = token);
    await Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => MessagesScreen(apiBase: babifixApiBaseUrl()),
      ),
    );
    final again = await BabifixUserStore.getApiToken();
    if (mounted) {
      setState(() => authToken = again);
      await _refreshUnreadChat();
    }
  }

  /// Helper réutilisable pour toute action exigeant un compte.
  /// Retourne `true` si l'utilisateur est connecté (ou vient de l'être),
  /// `false` s'il préfère continuer à visiter.
  Future<bool> _ensureAuthOrPrompt(String action) async {
    final token = await BabifixUserStore.ensureValidApiToken();
    if (token != null && token.isNotEmpty) return true;
    if (!mounted) return false;
    final wantLogin = await promptLoginRequired(context, action: action);
    if (!mounted || !wantLogin) return false;
    setState(() => navIndex = 4);
    await _openAuth();
    final again = await BabifixUserStore.ensureValidApiToken();
    return again != null && again.isNotEmpty;
  }

  Widget _buildFloatingNavItem({
    required int index,
    required IconData icon,
    required String label,
    int badgeCount = 0,
  }) {
    return Expanded(
      child: _buildFloatingNavItemInner(
        index: index,
        icon: icon,
        label: label,
        badgeCount: badgeCount,
      ),
    );
  }

  Widget _buildFloatingNavItemInner({
    required int index,
    required IconData icon,
    required String label,
    int badgeCount = 0,
  }) {
    final selected = navIndex == index;
    final iconOff = _isLight
        ? const Color(0xFF475569)
        : const Color(0xFF94A3B8);
    final textOff = _isLight
        ? const Color(0xFF475569)
        : const Color(0xFF94A3B8);
    final textOn = _isLight ? BabifixDesign.navy : Colors.white;
    final activeTint = _isLight
        ? BabifixDesign.navy.withValues(alpha: 0.08)
        : BabifixDesign.cyan.withValues(alpha: 0.14);
    final activeIndicator = _isLight
        ? BabifixDesign.ciOrange
        : BabifixDesign.cyan;
    final reduceNav = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    return GestureDetector(
        onTap: () {
          HapticsService.selection();
          setState(() => navIndex = index);
          if (index == 3 && authToken != null && authToken!.isNotEmpty) {
            _loadClientHomeData();
            _syncClientServerNotifications();
          }
        },
        behavior: HitTestBehavior.opaque,
        child: AnimatedContainer(
          duration: reduceNav ? Duration.zero : BabifixDesign.durationTap,
          curve: BabifixDesign.curveOut,
          padding: const EdgeInsets.symmetric(vertical: 7, horizontal: 4),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(18),
            color: selected ? activeTint : Colors.transparent,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              AnimatedContainer(
                duration: reduceNav ? Duration.zero : BabifixDesign.durationTap,
                width: selected ? 18 : 0,
                height: 3,
                margin: const EdgeInsets.only(bottom: 4),
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(99),
                  color: activeIndicator,
                ),
              ),
              Stack(
                clipBehavior: Clip.none,
                children: [
                  BabifixBlurMorph(
                    duration: BabifixDesign.durationTap,
                    child: Icon(
                      icon,
                      key: ValueKey('cli-nav-$index-$selected'),
                      size: 21,
                      color: selected
                          ? (_isLight
                                ? BabifixDesign.navy
                                : BabifixDesign.cyan)
                          : iconOff,
                    ),
                  ),
                  if (badgeCount > 0)
                    Positioned(
                      right: -8,
                      top: -5,
                      child: Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 5,
                          vertical: 1,
                        ),
                        decoration: BoxDecoration(
                          color: const Color(0xFFEF4444),
                          borderRadius: BorderRadius.circular(9),
                          border: Border.all(
                            color: _isLight
                                ? Colors.white
                                : const Color(0xFF0F172A),
                            width: 1.2,
                          ),
                        ),
                        constraints: const BoxConstraints(
                          minWidth: 16,
                          minHeight: 16,
                        ),
                        child: Text(
                          badgeCount > 99 ? '99+' : '$badgeCount',
                          textAlign: TextAlign.center,
                          style: const TextStyle(
                            color: Colors.white,
                            fontSize: 9.5,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
              const SizedBox(height: 2),
              Text(
                label,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontSize: 11.5,
                  fontWeight: selected ? FontWeight.w700 : FontWeight.w500,
                  color: selected ? textOn : textOff,
                ),
              ),
            ],
          ),
        ),
    );
  }
}

class _ReservationStatusPill extends StatelessWidget {
  const _ReservationStatusPill({
    required this.status,
    required this.statusLabel,
    required this.isDevis,
  });

  final String status;
  final String statusLabel;
  final bool isDevis;

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final label = statusLabel.isNotEmpty
        ? statusLabel
        : (isDevis ? 'Devis reçu' : status);

    late Color bg;
    late Color fg;
    if (isDevis) {
      fg = isLight ? const Color(0xFFB45309) : const Color(0xFFFBBF24);
      bg = fg.withValues(alpha: 0.14);
    } else if (status == 'Confirmee' || status == 'DEVIS_ACCEPTE') {
      fg = isLight ? BabifixDesign.cyanDeep : BabifixDesign.cyan;
      bg = fg.withValues(alpha: 0.14);
    } else if (status == 'INTERVENTION_EN_COURS') {
      fg = isLight ? const Color(0xFF6D28D9) : const Color(0xFFC4B5FD);
      bg = fg.withValues(alpha: 0.14);
    } else if (status == 'Terminee' || status == 'DONE') {
      fg = isLight ? BabifixDesign.emeraldForest : const Color(0xFF4ADE80);
      bg = fg.withValues(alpha: 0.14);
    } else if (status == 'Annulee' ||
        status == 'Refusee' ||
        status == 'CANCELLED' ||
        status == 'REJECTED') {
      fg = isLight ? const Color(0xFFB91C1C) : const Color(0xFFFCA5A5);
      bg = fg.withValues(alpha: 0.14);
    } else {
      bg = isLight ? const Color(0xFFF1F5F9) : const Color(0x1EFFFFFF);
      fg = isLight ? const Color(0xFF334155) : const Color(0xFFCBD5E1);
    }

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(20),
      ),
      child: Text(
        label,
        style: TextStyle(fontSize: 11, color: fg, fontWeight: FontWeight.w700),
      ),
    );
  }
}

class _QuickActionChip extends StatelessWidget {
  const _QuickActionChip({
    required this.icon,
    required this.label,
    this.color,
    this.isPrimary = false,
    this.onTap,
  });

  final IconData icon;
  final String label;
  /// Conservé pour compat. d'appel ; ignoré au profit d'un rendu sobre
  /// (1 seul accent par écran : orange pour l'action principale, ardoise
  /// neutre pour les actions secondaires — fini l'arc‑en‑ciel « IA »).
  final Color? color;
  final bool isPrimary;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    // Action principale = bouton plein orange (CTA). Secondaire = puce
    // neutre ardoise, discrète et uniforme.
    const primary = Color(0xFFE87722);
    const neutral = Color(0xFF64748B);
    final fg = isPrimary ? Colors.white : neutral;

    return GestureDetector(
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 7),
        decoration: BoxDecoration(
          color: isPrimary ? primary : neutral.withValues(alpha: 0.10),
          borderRadius: BorderRadius.circular(10),
          border: isPrimary
              ? null
              : Border.all(color: neutral.withValues(alpha: 0.22)),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(icon, size: 14, color: fg),
            const SizedBox(width: 5),
            Text(
              label,
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w700,
                color: fg,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _PipelineStep {
  final String label;
  final int count;
  final IconData icon;
  final Color color;
  final bool active;
  const _PipelineStep({
    required this.label,
    required this.count,
    required this.icon,
    required this.color,
    required this.active,
  });
}

class _PipelineStepWidget extends StatelessWidget {
  const _PipelineStepWidget({required this.step});
  final _PipelineStep step;

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Container(
          width: 40,
          height: 40,
          decoration: BoxDecoration(
            color: step.color.withValues(alpha: 0.12),
            shape: BoxShape.circle,
            border: Border.all(
              color: step.color.withValues(alpha: step.active ? 0.4 : 0.15),
              width: step.active ? 2 : 1,
            ),
          ),
          child: Icon(
            step.icon,
            size: 18,
            color: step.color,
          ),
        ),
        const SizedBox(height: 6),
        Text(
          '${step.count}',
          style: TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.w800,
            color: step.color,
          ),
        ),
        const SizedBox(height: 2),
        Text(
          step.label,
          style: TextStyle(
            fontSize: 10,
            fontWeight: FontWeight.w600,
            color: step.active ? Colors.white.withValues(alpha: 0.8) : const Color(0xFF64748B),
          ),
        ),
      ],
    );
  }
}

class _SplashScreen extends StatefulWidget {
  const _SplashScreen();

  @override
  State<_SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends State<_SplashScreen>
    with SingleTickerProviderStateMixin {
  late final AnimationController _controller;
  late final Animation<double> _scaleAnimation;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      duration: const Duration(milliseconds: 1500),
      vsync: this,
    );
    _scaleAnimation = Tween<double>(begin: 0.0, end: 1.0).animate(
      CurvedAnimation(
        parent: _controller,
        curve: Curves.easeOutBack,
      ),
    );
    _controller.forward();
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0D1F3C),
      body: Center(
        child: AnimatedBuilder(
          animation: _scaleAnimation,
          builder: (context, child) {
            return Transform.scale(
              scale: _scaleAnimation.value,
              child: child,
            );
          },
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 120,
                height: 120,
                decoration: BoxDecoration(
                  color: const Color(0xFF4CC9F0),
                  borderRadius: BorderRadius.circular(24),
                ),
                child: const Icon(
                  Icons.home_repair_service,
                  size: 64,
                  color: Color(0xFF0D1F3C),
                ),
              ),
              const SizedBox(height: 24),
              Text(
                'BABIFIX',
                style: TextStyle(
                  fontSize: 32,
                  fontWeight: FontWeight.bold,
                  color: Colors.white.withValues(alpha: 0.95),
                  letterSpacing: 4,
                ),
              ),
              const SizedBox(height: 8),
              Text(
                'Services a domicile',
                style: TextStyle(
                  fontSize: 14,
                  color: Colors.white.withValues(alpha: 0.6),
                  letterSpacing: 1,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Raccourcis visibles sur l'onglet Accueil.
class _HomeQuickChip extends StatelessWidget {
  const _HomeQuickChip({
    required this.icon,
    required this.label,
    required this.isLight,
    required this.onTap,
  });

  final IconData icon;
  final String label;
  final bool isLight;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final fg = isLight ? const Color(0xFF0F172A) : Colors.white;
    final bg = isLight ? const Color(0xFFF8FAFC) : const Color(0xFF1E3A5F);
    final border = isLight ? const Color(0xFFCBD5E1) : const Color(0xFF334155);
    final ic = isLight ? BabifixDesign.ciBlue : const Color(0xFF9FE6FF);
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(16),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(16),
            color: bg,
            border: Border.all(
              color: border.withValues(alpha: isLight ? 0.85 : 1),
            ),
            boxShadow: [
              BoxShadow(
                color: Colors.black.withValues(alpha: isLight ? 0.04 : 0.25),
                blurRadius: 10,
                offset: const Offset(0, 3),
              ),
            ],
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(icon, size: 18, color: ic),
              const SizedBox(width: 8),
              Text(
                label,
                style: TextStyle(
                  fontWeight: FontWeight.w700,
                  fontSize: 13,
                  color: fg,
                  letterSpacing: -0.1,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Puce operateur Mobile Money (logo + libelle).
class _MmLogoChip extends StatelessWidget {
  const _MmLogoChip({
    required this.operatorId,
    required this.label,
    required this.selected,
    required this.onTap,
  });

  final String operatorId;
  final String label;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Material(
      color: selected
          ? cs.primaryContainer.withValues(alpha: 0.45)
          : cs.surfaceContainerHighest.withValues(alpha: 0.65),
      borderRadius: BorderRadius.circular(14),
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(14),
        child: Container(
          width: 108,
          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 8),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: selected ? BabifixDesign.cyan : Colors.transparent,
              width: selected ? 2 : 0,
            ),
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              BabifixPaymentMethodLogo(methodId: operatorId, height: 30),
              const SizedBox(height: 4),
              Text(
                label,
                textAlign: TextAlign.center,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  color: cs.onSurface,
                  fontWeight: FontWeight.w700,
                  fontSize: 10,
                  height: 1.15,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _HelpRow extends StatelessWidget {
  const _HelpRow({required this.icon, required this.title, required this.body});

  final IconData icon;
  final String title;
  final String body;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, size: 22, color: const Color(0xFF4CC9F0)),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  title,
                  style: const TextStyle(
                    fontWeight: FontWeight.w800,
                    fontSize: 15,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  body,
                  style: const TextStyle(
                    color: Color(0xFF64748B),
                    height: 1.35,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

// ── Stat chip compact pour le profil client ───────────────────────────────
// ── Statistique du hero profil (fond translucide sur gradient sombre) ───────
/// Timeline horizontale de progression d'une réservation.
/// 4 étapes : Demande → Devis → Intervention → Terminé.
class _ResaTimeline extends StatelessWidget {
  final int currentStep; // 1..4
  const _ResaTimeline({required this.currentStep});

  static const _steps = [
    (icon: Icons.send_rounded, label: 'Demande'),
    (icon: Icons.description_rounded, label: 'Devis'),
    (icon: Icons.build_circle_rounded, label: 'Intervention'),
    (icon: Icons.verified_rounded, label: 'Terminé'),
  ];

  @override
  Widget build(BuildContext context) {
    const cyan = Color(0xFF4CC9F0);
    const green = Color(0xFF22C55E);
    final isLight = Theme.of(context).brightness == Brightness.light;
    final idleColor = isLight
        ? const Color(0xFFCBD5E1)
        : Colors.white.withValues(alpha: 0.18);
    final idleText = isLight
        ? const Color(0xFF94A3B8)
        : Colors.white.withValues(alpha: 0.5);

    return Row(
      children: List.generate(_steps.length * 2 - 1, (i) {
        // Connecteurs aux index impairs.
        if (i.isOdd) {
          final leftStep = (i ~/ 2) + 1; // étape à gauche du connecteur
          final done = currentStep > leftStep;
          return Expanded(
            child: Container(
              height: 3,
              margin: const EdgeInsets.only(bottom: 18),
              color: done ? green : idleColor,
            ),
          );
        }
        final stepIndex = i ~/ 2; // 0..3
        final stepNum = stepIndex + 1;
        final reached = currentStep >= stepNum;
        final isCurrent = currentStep == stepNum;
        final c = currentStep == 4 && stepNum == 4
            ? green
            : (reached ? cyan : idleColor);
        return Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 34,
              height: 34,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: reached ? c : Colors.transparent,
                border: Border.all(
                    color: reached ? c : idleColor, width: 2),
                boxShadow: isCurrent
                    ? [BoxShadow(color: c.withValues(alpha: 0.4), blurRadius: 8)]
                    : null,
              ),
              child: Icon(
                _steps[stepIndex].icon,
                size: 16,
                color: reached ? Colors.white : idleText,
              ),
            ),
            const SizedBox(height: 5),
            Text(
              _steps[stepIndex].label,
              style: TextStyle(
                fontSize: 10,
                fontWeight: isCurrent ? FontWeight.w800 : FontWeight.w500,
                color: reached
                    ? (isLight ? const Color(0xFF0F172A) : Colors.white)
                    : idleText,
              ),
            ),
          ],
        );
      }),
    );
  }
}

class _HeroStat extends StatelessWidget {
  final IconData icon;
  final String value;
  final String label;
  final Color accent;
  final double valueFontSize;

  const _HeroStat({
    required this.icon,
    required this.value,
    required this.label,
    this.accent = const Color(0xFF4CC9F0),
    this.valueFontSize = 15,
  });

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    return Expanded(
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 8),
        decoration: BoxDecoration(
          color: isLight
              ? const Color(0xFFF8FAFC)
              : const Color(0xFF0F2242),
          borderRadius: BorderRadius.circular(14),
          border: Border.all(
            color: isLight
                ? const Color(0xFFE2E8F0)
                : const Color(0xFF1E3A63),
          ),
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 30,
              height: 30,
              decoration: BoxDecoration(
                color: accent.withValues(alpha: isLight ? 0.12 : 0.22),
                shape: BoxShape.circle,
              ),
              child: Icon(icon, color: accent, size: 16),
            ),
            const SizedBox(height: 6),
            FittedBox(
              fit: BoxFit.scaleDown,
              child: Text(
                value,
                style: TextStyle(
                  color: isLight ? BabifixDesign.navy : Colors.white,
                  fontWeight: FontWeight.w900,
                  fontSize: valueFontSize,
                  fontFeatures: BabifixDesign.tabularFigures,
                  letterSpacing: 0.2,
                ),
              ),
            ),
            const SizedBox(height: 2),
            Text(
              label,
              style: TextStyle(
                color: isLight
                    ? const Color(0xFF475569)
                    : Colors.white.withValues(alpha: 0.7),
                fontSize: 10.5,
                fontWeight: FontWeight.w600,
              ),
              textAlign: TextAlign.center,
            ),
          ],
        ),
      ),
    );
  }
}

// ── Lien legal compact ────────────────────────────────────────────────────────
class _LegalLink extends StatelessWidget {
  final String label;
  final IconData icon;
  final bool isLight;
  final VoidCallback onTap;

  const _LegalLink({
    required this.label,
    required this.icon,
    required this.isLight,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTap: onTap,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(
            icon,
            size: 18,
            color: isLight ? const Color(0xFF64748B) : const Color(0xFF94A3B8),
          ),
          const SizedBox(height: 4),
          Text(
            label,
            style: TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w600,
              color: isLight
                  ? const Color(0xFF475569)
                  : const Color(0xFF94A3B8),
            ),
          ),
        ],
      ),
    );
  }
}

class _VerticalDivider extends StatelessWidget {
  final bool isLight;
  const _VerticalDivider({required this.isLight});

  @override
  Widget build(BuildContext context) {
    return Container(
      width: 1,
      height: 32,
      color: isLight ? const Color(0x15000000) : const Color(0x20FFFFFF),
    );
  }
}

// ── Tuile action premium ──────────────────────────────────────────────────────
class _PremiumActionTile extends StatelessWidget {
  const _PremiumActionTile({
    required this.icon,
    required this.title,
    required this.subtitle,
    required this.onTap,
  });

  final IconData icon;
  final String title;
  final String subtitle;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final isLight = Theme.of(context).brightness == Brightness.light;
    final isWhiteBg = Theme.of(context).scaffoldBackgroundColor == const Color(0xFFFFFFFF);
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(14),
      child: Ink(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(14),
          gradient: LinearGradient(
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
            colors: isWhiteBg
                ? const [Color(0xFFFFFFFF), Color(0xFFFFFFFF)]
                : (isLight
                    ? const [Color(0xFFFFFFFF), Color(0xFFF8FAFC)]
                    : const [Color(0xFF1A2234), Color(0xFF121926)]),
          ),
          border: Border.all(
            color: isWhiteBg
                ? BabifixDesign.cyan.withValues(alpha: 0.35)
                : (isLight ? const Color(0x120F172A) : const Color(0x22FFFFFF)),
          ),
        ),
        child: Row(
          children: [
            CircleAvatar(
              radius: 20,
              backgroundColor: isLight
                  ? const Color(0x1A0284C7)
                  : const Color(0x337EC8E3),
              child: Icon(
                icon,
                color: isLight
                    ? const Color(0xFF0369A1)
                    : const Color(0xFF9FE6FF),
              ),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    style: TextStyle(
                      fontWeight: FontWeight.w700,
                      color: isLight ? const Color(0xFF0F172A) : Colors.white,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    subtitle,
                    style: TextStyle(
                      color: isLight
                          ? const Color(0xFF475569)
                          : const Color(0xFF9CA3AF),
                      fontSize: 12,
                    ),
                  ),
                ],
              ),
            ),
            Icon(
              Icons.chevron_right_rounded,
              color: isLight ? const Color(0xFF334155) : Colors.white70,
            ),
          ],
        ),
      ),
    );
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// Section label with colored icon stripe
// ─────────────────────────────────────────────────────────────────────────────
class _SectionLabel extends StatelessWidget {
  final String label;
  final IconData icon;
  final Color color;
  final bool isLight;

  const _SectionLabel({required this.label, required this.icon, required this.color, required this.isLight});

  @override
  Widget build(BuildContext context) {
    return Row(children: [
      Container(
        width: 28, height: 28,
        decoration: BoxDecoration(shape: BoxShape.circle, color: color.withValues(alpha: 0.15)),
        child: Icon(icon, size: 14, color: color),
      ),
      const SizedBox(width: 8),
      Text(
        label,
        style: TextStyle(fontSize: 11, fontWeight: FontWeight.w800, letterSpacing: 1.0,
            color: isLight ? const Color(0xFF64748B) : const Color(0xFF9CA3AF)),
      ),
    ]);
  }
}

// ─────────────────────────────────────────────────────────────────────────────
// _RadiusBanner : bandeau "Recherche elargie a X km" affiche au-dessus de la
// liste des prestataires quand le backend a dû élargir le rayon en mode auto.
// ─────────────────────────────────────────────────────────────────────────────
class _RadiusBanner extends StatefulWidget {
  const _RadiusBanner({required this.radiusKm});
  final double radiusKm;

  @override
  State<_RadiusBanner> createState() => _RadiusBannerState();
}

class _RadiusBannerState extends State<_RadiusBanner>
    with SingleTickerProviderStateMixin {
  late final AnimationController _ctl;

  @override
  void initState() {
    super.initState();
    _ctl = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1600),
    )..repeat();
  }

  @override
  void dispose() {
    _ctl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.fromLTRB(16, 0, 16, 8),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: BabifixDesign.cyan.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: BabifixDesign.cyan.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: [
          AnimatedBuilder(
            animation: _ctl,
            builder: (_, _) {
              return Transform.rotate(
                angle: _ctl.value * 6.283,
                child: Icon(Icons.radar_rounded,
                    size: 18, color: BabifixDesign.cyan),
              );
            },
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              'Rayon actif : ${widget.radiusKm.clamp(1, 25).round()} km (rayon strict 25 km).',
              style: const TextStyle(fontSize: 12.5, fontWeight: FontWeight.w600),
            ),
          ),
        ],
      ),
    );
  }
}


class _ClientBiometricLockSheet extends StatefulWidget {
  const _ClientBiometricLockSheet({required this.isLight});
  final bool isLight;

  @override
  State<_ClientBiometricLockSheet> createState() =>
      _ClientBiometricLockSheetState();
}

class _ClientBiometricLockSheetState extends State<_ClientBiometricLockSheet> {
  bool _enabled = false;
  bool _loading = true;
  bool _busy = false;
  bool _facePreferred = false;
  String _kindLabel = 'Face ID / Empreinte digitale';

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final e = await BiometricHelper.isBiometricEnabled();
    final isFace = await BiometricHelper.isFacePreferred();
    final label = await BiometricHelper.detectKindLabel();
    if (!mounted) return;
    setState(() {
      _enabled = e;
      _facePreferred = isFace;
      _kindLabel = label;
      _loading = false;
    });
  }

  Future<void> _toggle(bool value) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      if (value) {
        final canAuth = await BiometricHelper.canAuthenticate();
        if (!canAuth) {
          if (mounted) {
            showBabifixToast(
              context,
              type: BabifixToastType.warning,
              message:
                  'Configurez d\'abord $_kindLabel ou le code d\'écran dans vos réglages.',
            );
          }
          return;
        }
        final ok = await BiometricHelper.authenticate(
          reason: 'Confirmez avec $_kindLabel pour activer l\'accès rapide',
        );
        if (!ok) return;
        await BiometricHelper.enableBiometric();
        if (mounted) {
          setState(() => _enabled = true);
          showBabifixToast(
            context,
            type: BabifixToastType.success,
            message: '$_kindLabel activé pour votre compte BABIFIX.',
          );
        }
      } else {
        final ok = await BiometricHelper.authenticate(
          reason: 'Confirmez pour désactiver la biométrie',
        );
        if (!ok) return;
        await BiometricHelper.disableBiometric();
        if (mounted) {
          setState(() => _enabled = false);
          showBabifixToast(
            context,
            type: BabifixToastType.info,
            message: 'Connexion biométrique désactivée.',
          );
        }
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = widget.isLight;
    final fg = isLight ? const Color(0xFF0F172A) : Colors.white;
    final sub = isLight ? const Color(0xFF475569) : const Color(0xFFCBD5E1);
    final accent = isLight ? BabifixDesign.cyanDeep : BabifixDesign.cyan;
    final cardBg = isLight ? const Color(0xFFF8FAFC) : const Color(0xFF152540);
    final border = isLight ? const Color(0xFFE2E8F0) : const Color(0xFF243B5E);

    return Container(
      padding: const EdgeInsets.fromLTRB(24, 16, 24, 34),
      decoration: BoxDecoration(
        color: isLight ? Colors.white : const Color(0xFF0B1B34),
        borderRadius: const BorderRadius.vertical(top: Radius.circular(28)),
        border: Border(top: BorderSide(color: border)),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Container(
            width: 40,
            height: 4,
            decoration: BoxDecoration(
              color: sub.withValues(alpha: 0.35),
              borderRadius: BorderRadius.circular(4),
            ),
          ),
          const SizedBox(height: 18),
          Container(
            width: 68,
            height: 68,
            decoration: BoxDecoration(
              color: (_enabled ? BabifixDesign.success : accent)
                  .withValues(alpha: 0.14),
              shape: BoxShape.circle,
              border: Border.all(
                color: (_enabled ? BabifixDesign.success : accent)
                    .withValues(alpha: 0.35),
                width: 1.5,
              ),
            ),
            child: Icon(
              _facePreferred
                  ? Icons.face_retouching_natural_rounded
                  : Icons.fingerprint_rounded,
              size: 36,
              color: _enabled ? BabifixDesign.success : accent,
            ),
          ),
          const SizedBox(height: 14),
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Text(
                _kindLabel,
                style: TextStyle(
                  fontSize: 18,
                  fontWeight: FontWeight.w800,
                  color: fg,
                ),
              ),
              const SizedBox(width: 8),
              Container(
                padding:
                    const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: (_enabled ? BabifixDesign.success : sub)
                      .withValues(alpha: 0.14),
                  borderRadius: BorderRadius.circular(99),
                ),
                child: Text(
                  _enabled ? 'Actif' : 'Désactivé',
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w800,
                    color: _enabled
                        ? (isLight
                            ? const Color(0xFF15803D)
                            : const Color(0xFF4ADE80))
                        : sub,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            'Déverrouillez rapidement votre compte client et confirmez vos réservations avec $_kindLabel ou le code de votre appareil.',
            style: TextStyle(color: sub, fontSize: 13, height: 1.45),
            textAlign: TextAlign.center,
          ),
          const SizedBox(height: 18),
          if (_loading)
            const Padding(
              padding: EdgeInsets.all(12),
              child: BabifixRingLoader.cyan(size: 28),
            )
          else
            Container(
              decoration: BoxDecoration(
                color: cardBg,
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: border),
              ),
              child: SwitchListTile(
                value: _enabled,
                onChanged: _busy ? null : _toggle,
                activeThumbColor: BabifixDesign.success,
                title: Text(
                  'Activer $_kindLabel',
                  style: TextStyle(fontWeight: FontWeight.w700, color: fg),
                ),
                subtitle: Text(
                  _enabled
                      ? 'Accès biométrique actif'
                      : 'Appuyez pour activer la protection',
                  style: TextStyle(color: sub, fontSize: 12),
                ),
                secondary: Icon(
                  _enabled
                      ? Icons.verified_user_rounded
                      : Icons.lock_open_rounded,
                  color: _enabled ? BabifixDesign.success : accent,
                ),
              ),
            ),
          const SizedBox(height: 16),
          SizedBox(
            width: double.infinity,
            child: OutlinedButton(
              onPressed: () => Navigator.pop(context),
              style: OutlinedButton.styleFrom(
                foregroundColor: fg,
                side: BorderSide(color: border),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(14),
                ),
                padding: const EdgeInsets.symmetric(vertical: 13),
              ),
              child: const Text('Fermer',
                  style: TextStyle(fontWeight: FontWeight.w700)),
            ),
          ),
        ],
      ),
    );
  }
}

/// Feuille de modification de mot de passe client connecté
class _ClientChangePasswordModal extends StatefulWidget {
  const _ClientChangePasswordModal({required this.isLight});
  final bool isLight;

  @override
  State<_ClientChangePasswordModal> createState() => _ClientChangePasswordModalState();
}

class _ClientChangePasswordModalState extends State<_ClientChangePasswordModal> {
  final _oldPwCtrl = TextEditingController();
  final _newPwCtrl = TextEditingController();
  final _confirmPwCtrl = TextEditingController();

  bool _obscureOld = true;
  bool _obscureNew = true;
  bool _obscureConfirm = true;
  bool _loading = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _newPwCtrl.addListener(_refreshStrength);
    _confirmPwCtrl.addListener(_refreshStrength);
  }

  void _refreshStrength() {
    if (mounted) setState(() {});
  }

  int _passwordScore(String pw) {
    if (pw.isEmpty) return 0;
    var score = 0;
    if (pw.length >= 6) score++;
    if (pw.length >= 10) score++;
    if (RegExp(r'[A-Z]').hasMatch(pw) && RegExp(r'[a-z]').hasMatch(pw)) score++;
    if (RegExp(r'[0-9]').hasMatch(pw)) score++;
    if (RegExp(r'[^A-Za-z0-9]').hasMatch(pw)) score++;
    return score;
  }

  @override
  void dispose() {
    _oldPwCtrl.dispose();
    _newPwCtrl.dispose();
    _confirmPwCtrl.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final oldPw = _oldPwCtrl.text.trim();
    final newPw = _newPwCtrl.text.trim();
    final confirmPw = _confirmPwCtrl.text.trim();

    if (oldPw.isEmpty || newPw.isEmpty || confirmPw.isEmpty) {
      setState(() => _error = 'Tous les champs sont requis.');
      return;
    }
    if (newPw != confirmPw) {
      setState(() => _error = 'Les nouveaux mots de passe ne correspondent pas.');
      return;
    }
    if (newPw.length < 6) {
      setState(() => _error = 'Le mot de passe doit comporter au moins 6 caractères.');
      return;
    }

    setState(() {
      _loading = true;
      _error = null;
    });

    try {
      final token = await BabifixUserStore.getApiToken();
      final res = await http.post(
        Uri.parse('${babifixApiBaseUrl()}/api/auth/change-password/'),
        headers: {
          'Content-Type': 'application/json',
          if (token != null) 'Authorization': 'Bearer $token',
        },
        body: jsonEncode({
          'current_password': oldPw,
          'new_password': newPw,
        }),
      );

      if (!mounted) return;
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        final newTok = data['token'] as String?;
        if (newTok != null && newTok.isNotEmpty) {
          await BabifixUserStore.saveApiToken(newTok);
        }
        Navigator.of(context).pop();
        showBabifixToast(
          context,
          type: BabifixToastType.success,
          message: 'Mot de passe modifié avec succès !',
        );
      } else {
        String msg = 'Erreur lors du changement de mot de passe.';
        try {
          final data = jsonDecode(res.body) as Map<String, dynamic>;
          msg = data['message'] ?? data['error'] ?? msg;
          if (msg == 'invalid_current_password') msg = 'Le mot de passe actuel est incorrect.';
        } catch (_) {}
        setState(() {
          _loading = false;
          _error = msg;
        });
      }
    } catch (_) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = 'Impossible de contacter le serveur BABIFIX.';
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final isLight = widget.isLight;
    final bg = isLight ? Colors.white : const Color(0xFF0A1628);
    final border = isLight ? const Color(0x18000000) : const Color(0xFF1E3250);

    return Padding(
      padding: EdgeInsets.only(
        bottom: MediaQuery.of(context).viewInsets.bottom,
      ),
      child: Container(
        decoration: BoxDecoration(
          color: bg,
          borderRadius: const BorderRadius.vertical(top: Radius.circular(24)),
          border: Border.all(color: border),
        ),
        padding: const EdgeInsets.fromLTRB(24, 20, 24, 28),
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Center(
                child: Container(
                  width: 40,
                  height: 4,
                  decoration: BoxDecoration(
                    color: isLight ? Colors.black26 : Colors.white24,
                    borderRadius: BorderRadius.circular(2),
                  ),
                ),
              ),
              const SizedBox(height: 18),
              Row(
                children: [
                  Container(
                    width: 44,
                    height: 44,
                    decoration: BoxDecoration(
                      color: const Color(0xFF4CC9F0).withValues(alpha: 0.12),
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: const Icon(Icons.lock_reset_rounded, color: Color(0xFF4CC9F0), size: 24),
                  ),
                  const SizedBox(width: 14),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Modifier mon mot de passe',
                          style: TextStyle(
                            color: isLight ? const Color(0xFF0F172A) : Colors.white,
                            fontSize: 17,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          'Sécurité de votre compte client',
                          style: TextStyle(
                            color: isLight ? Colors.black54 : Colors.white60,
                            fontSize: 12,
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 20),
              _buildField(
                controller: _oldPwCtrl,
                label: 'Mot de passe actuel',
                isLight: isLight,
                obscure: _obscureOld,
                onToggle: () => setState(() => _obscureOld = !_obscureOld),
              ),
              const SizedBox(height: 12),
              _buildField(
                controller: _newPwCtrl,
                label: 'Nouveau mot de passe (min. 6 caractères)',
                isLight: isLight,
                obscure: _obscureNew,
                onToggle: () => setState(() => _obscureNew = !_obscureNew),
              ),
              if (_newPwCtrl.text.isNotEmpty) ...[
                const SizedBox(height: 8),
                Builder(builder: (_) {
                  final score = _passwordScore(_newPwCtrl.text);
                  final ratio = (score / 5).clamp(0.18, 1.0);
                  final Color barColor = score <= 2
                      ? const Color(0xFFEF4444)
                      : (score == 3
                          ? const Color(0xFFF59E0B)
                          : const Color(0xFF22C55E));
                  final String label = score <= 2
                      ? 'Robustesse faible'
                      : (score == 3 ? 'Robustesse moyenne' : 'Mot de passe solide');
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      ClipRRect(
                        borderRadius: BorderRadius.circular(99),
                        child: LinearProgressIndicator(
                          value: ratio,
                          minHeight: 5,
                          backgroundColor: isLight
                              ? const Color(0xFFE2E8F0)
                              : const Color(0xFF1E3250),
                          valueColor: AlwaysStoppedAnimation<Color>(barColor),
                        ),
                      ),
                      const SizedBox(height: 4),
                      Text(
                        label,
                        style: TextStyle(
                          fontSize: 11.5,
                          fontWeight: FontWeight.w700,
                          color: barColor,
                        ),
                      ),
                    ],
                  );
                }),
              ],
              const SizedBox(height: 12),
              _buildField(
                controller: _confirmPwCtrl,
                label: 'Confirmer le nouveau mot de passe',
                isLight: isLight,
                obscure: _obscureConfirm,
                onToggle: () => setState(() => _obscureConfirm = !_obscureConfirm),
              ),
              if (_confirmPwCtrl.text.isNotEmpty &&
                  _confirmPwCtrl.text == _newPwCtrl.text) ...[
                const SizedBox(height: 6),
                Row(
                  children: const [
                    Icon(Icons.check_circle_rounded,
                        size: 14, color: Color(0xFF22C55E)),
                    SizedBox(width: 6),
                    Text(
                      'Les mots de passe correspondent',
                      style: TextStyle(
                        fontSize: 11.5,
                        fontWeight: FontWeight.w700,
                        color: Color(0xFF22C55E),
                      ),
                    ),
                  ],
                ),
              ],
              if (_error != null) ...[
                const SizedBox(height: 12),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  decoration: BoxDecoration(
                    color: const Color(0x20EF4444),
                    borderRadius: BorderRadius.circular(10),
                    border: Border.all(color: const Color(0x50EF4444)),
                  ),
                  child: Row(
                    children: [
                      const Icon(Icons.error_outline_rounded, color: Color(0xFFEF4444), size: 16),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          _error!,
                          style: const TextStyle(color: Color(0xFFEF4444), fontSize: 13, fontWeight: FontWeight.w500),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
              const SizedBox(height: 22),
              BabifixButton(
                label: 'Enregistrer le nouveau mot de passe',
                isLoading: _loading,
                height: 50,
                onPressed: _submit,
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildField({
    required TextEditingController controller,
    required String label,
    required bool isLight,
    required bool obscure,
    required VoidCallback onToggle,
  }) {
    final fieldBg = isLight ? const Color(0xFFF1F5F9) : const Color(0xFF0F1E36);
    final border = isLight ? const Color(0x20000000) : const Color(0xFF243B5A);
    final textColor = isLight ? const Color(0xFF0F172A) : Colors.white;

    return Container(
      decoration: BoxDecoration(
        color: fieldBg,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: border),
      ),
      child: TextField(
        controller: controller,
        obscureText: obscure,
        style: TextStyle(color: textColor, fontSize: 14),
        decoration: InputDecoration(
          labelText: label,
          labelStyle: TextStyle(color: isLight ? Colors.black54 : Colors.white54, fontSize: 13),
          prefixIcon: const Icon(Icons.lock_outline_rounded, color: Color(0xFF4CC9F0), size: 18),
          suffixIcon: IconButton(
            icon: Icon(
              obscure ? Icons.visibility_outlined : Icons.visibility_off_outlined,
              color: isLight ? Colors.black45 : Colors.white54,
              size: 18,
            ),
            onPressed: onToggle,
          ),
          filled: false,
          border: InputBorder.none,
          enabledBorder: InputBorder.none,
          focusedBorder: InputBorder.none,
          contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        ),
      ),
    );
  }
}
