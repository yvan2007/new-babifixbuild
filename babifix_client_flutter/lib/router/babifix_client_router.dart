import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../babifix_design_system.dart';
import '../features/auth/forgot_password_screen.dart';
// devis_detail_screen.dart conservé en legacy. Le router pointe désormais
// vers `DevisKanbanScreen` (Phase A + C1/C2) qui inclut le rendu Kanban,
// la timeline 8 étapes et le bouton "Accepter & payer" qui ouvre l'écran
// escrow C5. L'ancien écran reste accessible pour rétrocompat si besoin.
import '../features/home/actualite_detail_screen.dart';
import '../features/map/providers_map_screen.dart';
import '../features/reservations/rate_provider_screen.dart';
import '../features/reservations/reservations_history_screen.dart';
import '../models/client_models.dart';

Widget _fadeSlideTransition(
  BuildContext context,
  Animation<double> animation,
  Animation<double> secondaryAnimation,
  Widget child,
) {
  if (MediaQuery.maybeDisableAnimationsOf(context) ?? false) {
    return child;
  }
  final curved = CurvedAnimation(parent: animation, curve: BabifixDesign.curveOut);
  return FadeTransition(
    opacity: curved,
    child: SlideTransition(
      position: Tween<Offset>(
        begin: const Offset(0, 0.045),
        end: Offset.zero,
      ).animate(curved),
      child: ScaleTransition(
        scale: Tween<double>(begin: 0.96, end: 1.0).animate(curved),
        child: child,
      ),
    ),
  );
}

abstract final class BabifixRoutes {
  static const onboarding = '/onboarding';
  static const home = '/home';
  static const auth = '/auth';
  static const serviceDetail = '/service/:id';
  static const bookingFlow = '/booking/:serviceId';
  static const providerProfile = '/provider/:id';
  static const notifications = '/notifications';
  static const payment = '/payment/:reservationId';
  static const chat = '/chat';
  static const chatRoom = '/chat/:prestataireId';
  static const editProfile = '/profile/edit';
  static const actualiteDetail = '/actualite/:id';
  static const reservationsHistory = '/reservations';
  static const rateProvider = '/reservations/:ref/rate';
  static const forgotPassword = '/auth/forgot-password';
  static const providersMap = '/map';
  static const devisDetail = '/devis/:reference';
}

GoRouter createBabifixClientRouter({
  required bool hasSeenOnboarding,
  required Listenable refreshListenable,
  required Widget Function(BuildContext) onboardingBuilder,
  required Widget Function(BuildContext) homeBuilder,
  required Widget Function(BuildContext, String serviceId) bookingBuilder,
  required Widget Function(BuildContext, String serviceId) serviceDetailBuilder,
  required Widget Function(BuildContext, String providerId)
  providerProfileBuilder,
  required Widget Function(BuildContext) notificationsBuilder,
  required Widget Function(BuildContext, String reservationId) paymentBuilder,
  required Widget Function(BuildContext) messagesBuilder,
  required Widget Function(BuildContext, String prestataireId) chatRoomBuilder,
  required Widget Function(BuildContext) editProfileBuilder,
  required Widget Function(BuildContext, String reference) devisDetailBuilder,
  GlobalKey<NavigatorState>? navigatorKey,
}) {
  return GoRouter(
    navigatorKey: navigatorKey,
    initialLocation: '/home',
    refreshListenable: refreshListenable,
    routes: [
      GoRoute(
        path: '/home',
        pageBuilder: (ctx, state) => CustomTransitionPage(
          child: homeBuilder(ctx),
          transitionsBuilder: _fadeSlideTransition,
        ),
      ),
      GoRoute(path: '/onboarding', builder: (ctx, _) => onboardingBuilder(ctx)),
      GoRoute(
        path: '/',
        redirect: (_, __) => hasSeenOnboarding ? '/home' : '/onboarding',
      ),
      GoRoute(
        path: BabifixRoutes.bookingFlow,
        pageBuilder: (ctx, state) => CustomTransitionPage(
          child: bookingBuilder(ctx, state.pathParameters['serviceId'] ?? '0'),
          transitionsBuilder: _fadeSlideTransition,
        ),
      ),
      GoRoute(
        path: BabifixRoutes.payment,
        pageBuilder: (ctx, state) => CustomTransitionPage(
          child: paymentBuilder(
            ctx,
            state.pathParameters['reservationId'] ?? '0',
          ),
          transitionsBuilder: _fadeSlideTransition,
        ),
      ),
      GoRoute(
        path: BabifixRoutes.providerProfile,
        pageBuilder: (ctx, state) => CustomTransitionPage(
          child: providerProfileBuilder(ctx, state.pathParameters['id'] ?? '0'),
          transitionsBuilder: _fadeSlideTransition,
        ),
      ),
      GoRoute(
        path: BabifixRoutes.notifications,
        builder: (ctx, _) => notificationsBuilder(ctx),
      ),
      GoRoute(
        path: BabifixRoutes.actualiteDetail,
        pageBuilder: (ctx, state) {
          final item = state.extra as ClientActualiteItem?;
          final isLight = Theme.of(ctx).brightness == Brightness.light;
          return CustomTransitionPage(
            child: item != null
                ? ActualiteDetailScreen(item: item, isLight: isLight)
                : const Scaffold(
                    body: Center(child: Text('Actualité introuvable')),
                  ),
            transitionsBuilder: _fadeSlideTransition,
          );
        },
      ),
      GoRoute(
        path: BabifixRoutes.chat,
        builder: (ctx, _) => messagesBuilder(ctx),
      ),
      GoRoute(
        path: BabifixRoutes.chatRoom,
        builder: (ctx, state) =>
            chatRoomBuilder(ctx, state.pathParameters['prestataireId'] ?? '0'),
      ),
      GoRoute(
        path: BabifixRoutes.editProfile,
        builder: (ctx, _) => editProfileBuilder(ctx),
      ),
      GoRoute(
        path: BabifixRoutes.reservationsHistory,
        builder: (ctx, _) => const ReservationsHistoryScreen(),
      ),
      GoRoute(
        path: BabifixRoutes.rateProvider,
        builder: (ctx, state) {
          final ref = state.pathParameters['ref'] ?? '';
          return RateProviderScreen(reservationReference: ref);
        },
      ),
      GoRoute(
        path: BabifixRoutes.forgotPassword,
        builder: (ctx, _) => const ForgotPasswordScreen(),
      ),
      GoRoute(
        path: BabifixRoutes.providersMap,
        builder: (ctx, _) => const ProvidersMapScreen(),
      ),
      GoRoute(
        path: BabifixRoutes.devisDetail,
        pageBuilder: (ctx, state) => CustomTransitionPage(
          child: devisDetailBuilder(
            ctx,
            state.pathParameters['reference'] ?? '',
          ),
          transitionsBuilder: _fadeSlideTransition,
        ),
      ),
    ],
    errorBuilder: (ctx, state) => Scaffold(
      body: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(
              Icons.error_outline_rounded,
              size: 48,
              color: Color(0xFF4CC9F0),
            ),
            const SizedBox(height: 12),
            Text('Page introuvable', style: Theme.of(ctx).textTheme.titleLarge),
            const SizedBox(height: 8),
            TextButton(
              onPressed: () => ctx.go(BabifixRoutes.home),
              child: const Text("Retour à l'accueil"),
            ),
          ],
        ),
      ),
    ),
  );
}
