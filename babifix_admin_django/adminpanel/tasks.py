"""
Tâches Celery BABIFIX : expiration automatique et SLA réservations.

Beat schedule à configurer dans settings.py :
    CELERY_BEAT_SCHEDULE = {
        'expire-pending-reservations': {
            'task': 'adminpanel.tasks.expire_pending_reservations',
            'schedule': crontab(minute=0),  # toutes les heures
        },
        'auto-confirm-interventions': {
            'task': 'adminpanel.tasks.auto_confirm_interventions',
            'schedule': crontab(minute=30),  # toutes les heures à H+30
        },
        'expire-disputes': {
            'task': 'adminpanel.tasks.expire_stale_disputes',
            'schedule': crontab(hour=2, minute=0),  # chaque nuit à 2h
        },
    }
"""

import logging

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)

SLA_DEMANDE_HEURES = 72   # Annuler DEMANDE_ENVOYEE sans réponse après 72h
SLA_CONFIRM_HEURES = 48   # Auto-confirmer EN_ATTENTE_CLIENT après 48h


@shared_task(name="adminpanel.tasks.expire_pending_reservations")
def expire_pending_reservations():
    """
    Annule automatiquement les réservations DEMANDE_ENVOYEE sans réponse du
    prestataire après SLA_DEMANDE_HEURES (72h).
    """
    from adminpanel.models import Reservation

    cutoff = timezone.now() - timezone.timedelta(hours=SLA_DEMANDE_HEURES)
    qs = Reservation.objects.filter(
        statut="DEMANDE_ENVOYEE",
        created_at__lt=cutoff,
    )
    count = 0
    for resa in qs:
        try:
            resa.statut = "Annulee"
            resa.note_client = (
                f"[AUTO] Annulée automatiquement après {SLA_DEMANDE_HEURES}h sans réponse du prestataire."
            )
            resa.save(update_fields=["statut", "note_client"])
            _notify_sla_expiry(resa)
            count += 1
        except Exception as exc:
            logger.error("Erreur expiration réservation %s: %s", resa.reference, exc)

    logger.info("expire_pending_reservations: %d réservation(s) annulée(s)", count)
    return {"expired": count}


@shared_task(name="adminpanel.tasks.auto_confirm_interventions")
def auto_confirm_interventions():
    """
    Auto-confirme les réservations EN_ATTENTE_CLIENT (prestation terminée mais
    client silencieux) après SLA_CONFIRM_HEURES (48h).
    """
    from django.db.models import Q
    from adminpanel.models import Reservation

    cutoff = timezone.now() - timezone.timedelta(hours=SLA_CONFIRM_HEURES)
    qs = Reservation.objects.filter(
        Q(prestation_terminee_at__lt=cutoff)
        | Q(prestation_terminee_at__isnull=True, created_at__lt=cutoff),
        statut="En attente client",
    )
    count = 0
    for resa in qs:
        try:
            now_dt = timezone.now()
            resa.statut = "Terminee"
            resa.client_confirme_prestation_at = resa.client_confirme_prestation_at or now_dt
            resa.prestation_terminee_at = resa.prestation_terminee_at or now_dt
            resa.save(update_fields=[
                "statut",
                "client_confirme_prestation_at",
                "prestation_terminee_at",
            ])
            # Libération des fonds escrow vers le wallet prestataire (idempotent)
            try:
                from adminpanel.services.escrow_service import EscrowService
                EscrowService.release_funds(resa)
            except Exception as exc_rel:
                logger.warning("auto_confirm release_funds %s: %s", resa.reference, exc_rel)
            # Programme de fidélité : créditer les points au client
            try:
                from adminpanel.services.fidelite_service import FideliteService
                FideliteService.award_for_reservation(resa)
            except Exception as exc:
                logger.warning("fidélité auto-confirm %s: %s", resa.reference, exc)
            _notify_auto_confirm(resa)
            count += 1
        except Exception as exc:
            logger.error("Erreur auto-confirmation réservation %s: %s", resa.reference, exc)

    logger.info("auto_confirm_interventions: %d réservation(s) auto-confirmée(s)", count)
    return {"confirmed": count}


@shared_task(name="adminpanel.tasks.expire_premium_subscriptions")
def expire_premium_subscriptions():
    """Désactive les abonnements premium expirés (toutes les heures à H:15)."""
    try:
        from adminpanel.services.provider_subscription_service import ProviderSubscriptionService
        count = ProviderSubscriptionService.check_and_update_expired()
        logger.info("expire_premium_subscriptions: %d abonnement(s) désactivé(s)", count)
        return {"expired": count}
    except Exception as exc:
        logger.error("expire_premium_subscriptions erreur: %s", exc)
        return {"error": str(exc)}


@shared_task(name="adminpanel.tasks.expire_stale_disputes")
def expire_stale_disputes():
    """
    Délègue à DisputeService.auto_expire_disputes() pour clore les litiges
    en médiation depuis plus de 5 jours sans activité.
    """
    try:
        from adminpanel.services.dispute_service import DisputeService

        result = DisputeService.auto_expire_disputes()
        logger.info("expire_stale_disputes: %s", result)
        return result
    except Exception as exc:
        logger.error("expire_stale_disputes erreur: %s", exc)
        return {"error": str(exc)}


# ---------------------------------------------------------------------------
# Helpers internes
# ---------------------------------------------------------------------------

def _notify_sla_expiry(resa):
    """Notifie client et prestataire de l'expiration SLA."""
    try:
        from adminpanel.push_dispatch import _schedule

        if resa.client_user_id:
            _schedule(
                [resa.client_user_id],
                "BABIFIX : Réservation expirée",
                f"Votre demande {resa.reference} a été annulée : le prestataire n'a pas répondu dans les délais.",
                {"type": "reservation.expired", "reference": resa.reference},
            )
        if resa.prestataire_user_id:
            _schedule(
                [resa.prestataire_user_id],
                "BABIFIX : Demande expirée",
                f"La demande {resa.reference} a expiré (72h sans réponse de votre part).",
                {"type": "reservation.expired", "reference": resa.reference},
            )
    except Exception as exc:
        logger.warning("Erreur notification expiration %s: %s", resa.reference, exc)


def _notify_auto_confirm(resa):
    """Notifie client et prestataire de la confirmation automatique."""
    try:
        from adminpanel.push_dispatch import _schedule

        if resa.client_user_id:
            _schedule(
                [resa.client_user_id],
                "BABIFIX : Prestation confirmée",
                f"La prestation {resa.reference} a été confirmée automatiquement. Vous pouvez maintenant noter le prestataire.",
                {"type": "reservation.auto_confirmed", "reference": resa.reference},
            )
        if resa.prestataire_user_id:
            _schedule(
                [resa.prestataire_user_id],
                "BABIFIX : Prestation terminée",
                f"La prestation {resa.reference} est maintenant terminée (confirmée automatiquement).",
                {"type": "reservation.auto_confirmed", "reference": resa.reference},
            )
    except Exception as exc:
        logger.warning("Erreur notification auto-confirm %s: %s", resa.reference, exc)


@shared_task(name="adminpanel.tasks.check_h45_h30_ghost_protocol")
def check_h45_h30_ghost_protocol():
    """Filet anti-abandon (« Artisan Fantome ») :
    - H-45 min : push exigeant la confirmation de mise en route par l'artisan.
    - H-30 min : sans confirmation, penalite fiabilite + reassignation secours <= 25 km.
    """
    from datetime import datetime, timedelta
    import math
    from django.db import transaction
    from adminpanel.models import Devis, Notification, Provider, Reservation
    from adminpanel.services.reliability_service import ReliabilityService
    from adminpanel.push_dispatch import _schedule

    now = timezone.now()
    tz = timezone.get_current_timezone()
    notified_count = 0
    reassigned_count = 0

    candidates = (
        Reservation.objects.filter(
            statut__in=[Reservation.Status.CONFIRMED, "Confirmee", "Confirmée"],
            assigned_provider__isnull=False,
            intervention_started_at__isnull=True,
            scheduled_date__isnull=False,
        )
        .select_related("assigned_provider", "assigned_provider__category")
    )

    for resa in candidates:
        devis = (
            Devis.objects.filter(reservation=resa, statut=Devis.Statut.ACCEPTE)
            .order_by("-created_at")
            .first()
        )
        start_time = getattr(devis, "heure_debut", None) if devis else None
        if not start_time:
            continue
        target_date = getattr(devis, "date_proposee", None) or resa.scheduled_date
        if not target_date:
            continue
        start_dt = datetime.combine(target_date, start_time)
        if timezone.is_naive(start_dt):
            start_dt = timezone.make_aware(start_dt, tz)

        # Ignore les creneaux passes depuis > 12h ou a plus de 45 min
        if now < start_dt - timedelta(minutes=45) or now > start_dt + timedelta(hours=12):
            continue

        # 1. H-30 min sans confirmation -> penalite + reassignation secours
        if now >= start_dt - timedelta(minutes=30) and not resa.en_route_confirmed_at:
            ghost_prov = resa.assigned_provider
            with transaction.atomic():
                if ghost_prov:
                    ReliabilityService._adjust_provider(ghost_prov, -12)
                    ReliabilityService.check_auto_suspension(ghost_prov)
                # Rechercher un prestataire de secours valide <= 25 km
                backup = None
                qs_b = Provider.objects.filter(
                    statut=Provider.Status.VALID,
                    is_deleted=False,
                    disponible=True,
                ).exclude(pk=ghost_prov.pk if ghost_prov else 0)
                if ghost_prov and ghost_prov.category_id:
                    qs_b = qs_b.filter(category_id=ghost_prov.category_id)
                best_dist = 999.0
                for cand in qs_b:
                    d_km = 10.0
                    if resa.latitude is not None and resa.longitude is not None and cand.latitude is not None and cand.longitude is not None:
                        lat1, lon1 = math.radians(float(resa.latitude)), math.radians(float(resa.longitude))
                        lat2, lon2 = math.radians(float(cand.latitude)), math.radians(float(cand.longitude))
                        a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
                        d_km = 6371.0 * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
                    if d_km <= 25.0 and d_km < best_dist:
                        best_dist = d_km
                        backup = cand

                resa.reassigned_ghost_count = int(getattr(resa, "reassigned_ghost_count", 0) or 0) + 1
                if backup:
                    resa.assigned_provider = backup
                    resa.prestataire = backup.nom
                    resa.prestataire_user_id = backup.user_id
                    resa.en_route_notified_at = now
                    resa.en_route_confirmed_at = None
                else:
                    resa.assigned_provider = None
                    resa.prestataire = ""
                    resa.prestataire_user_id = None
                    resa.statut = Reservation.Status.DEMANDE_ENVOYEE
                    resa.en_route_notified_at = None
                resa.save(update_fields=[
                    "reassigned_ghost_count",
                    "assigned_provider",
                    "prestataire",
                    "prestataire_user",
                    "statut",
                    "en_route_notified_at",
                    "en_route_confirmed_at",
                ])

            if ghost_prov and ghost_prov.user_id:
                Notification.objects.create(
                    user_id=ghost_prov.user_id,
                    title=f"Mission retiree (H-30) : {resa.reference}",
                    body="Vous n'avez pas confirme votre mise en route a H-30. Penalite fiabilite appliquee.",
                    notif_type=Notification.NotifType.RESERVATION,
                    reference=resa.reference,
                )
            if resa.client_user_id:
                Notification.objects.create(
                    user_id=resa.client_user_id,
                    title=f"Reassignation en cours : {resa.reference}",
                    body=(
                        f"Votre intervention est reassignee automatiquement a {backup.nom}."
                        if backup
                        else "Nous recherchons immediatement un artisan de secours disponible."
                    ),
                    notif_type=Notification.NotifType.RESERVATION,
                    reference=resa.reference,
                )
            if backup and backup.user_id:
                _schedule(
                    [backup.user_id],
                    f"Urgence secours H-30 : {resa.reference}",
                    f"Mission reassignee d'urgence : {resa.title or resa.reference}.",
                    {"type": "reservation.ghost_reassigned", "reference": resa.reference},
                )
            reassigned_count += 1
            continue

        # 2. H-45 min -> envoyer push exigeant confirmation de mise en route
        if not resa.en_route_notified_at:
            resa.en_route_notified_at = now
            resa.save(update_fields=["en_route_notified_at"])
            if resa.assigned_provider and resa.assigned_provider.user_id:
                Notification.objects.create(
                    user_id=resa.assigned_provider.user_id,
                    title=f"H-45 : Confirmez votre depart ({resa.reference})",
                    body="Confirmez que vous etes en route dans les 15 min pour eviter une reassignation.",
                    notif_type=Notification.NotifType.RESERVATION,
                    reference=resa.reference,
                )
                _schedule(
                    [resa.assigned_provider.user_id],
                    f"H-45 : Confirmez votre depart ({resa.reference})",
                    "Appuyez sur Je suis en route pour conserver votre mission.",
                    {"type": "reservation.h45_en_route", "reference": resa.reference},
                )
            notified_count += 1

    return {"notified_h45": notified_count, "reassigned_h30": reassigned_count}
