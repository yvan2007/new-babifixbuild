"""Commande Django securisee pour repartir d'une base propre (tests -> zero).

Usage (dry-run sans suppression) :
    python manage.py reset_babifix_data --dry-run

Usage (reset complet en conservant les comptes admin et le catalogue 77 metiers) :
    python manage.py reset_babifix_data --confirm-reset

Options :
    --drop-catalog   Supprime aussi Category / CategoryCommission / SurgePricingRule
    --drop-admins    Supprime aussi les comptes staff/superuser (deconseille)
    --keep-kyc-files Ne supprime pas les fichiers locaux private_kyc/
"""

from __future__ import annotations

import shutil
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from adminpanel import models as m
from adminpanel.models_v2 import ClientRating


def _safe_models(names: list[str]) -> list[type]:
    found: list[type] = []
    for name in names:
        cls = getattr(m, name, None)
        if cls is not None:
            found.append(cls)
    return found


TRANSACTIONAL_MODEL_NAMES = [
    # Feuilles & logs metiers
    "DiasporaWatchVisitReport",
    "DiasporaWatchSubscription",
    "LeakageRiskReport",
    "WalletVoucher",
    "SOSPanicAlert",
    "PendingFinancialApproval",
    "FinancialReconciliationLog",
    "LedgerEntry",
    "LiveTrackingSession",
    "PropertyEquipmentLog",
    "SeasonalBundleSubscription",
    "AffiliateReferralPayout",
    "AffiliatePartner",
    "ClientRiskProfile",
    "WarrantyClaim",
    "MissionAmendment",
    "CalendarBlock",
    "DigitalContract",
    "MissionSquadMember",
    "ProviderAssistant",
    "ProPrepaidTransaction",
    "DeferredDemand",
    "HardwareDisbursement",
    "GuaranteeReserveEntry",
    "SystemEventLog",
    "AdminAuditLog",
    "PlatformRevenue",
    "Abonnement",
    "LigneDevis",
    "Devis",
    "Message",
    "Call",
    "Conversation",
    "Rating",
    "Notification",
    "DeviceToken",
    "ClientSavedAddress",
    "ClientFavorite",
    "PrestataireUnavailability",
    "PrestataireAvailabilitySlot",
    "Payment",
    "Dispute",
    "ReservationStatusHistory",
    "Reservation",
    "WalletTransaction",
    "ProInvoice",
    "ProSite",
    "ProAccount",
    "MetierPropose",
    "Actualite",
    "Provider",
    "Client",
]

CATALOG_MODEL_NAMES = [
    "SeasonalBundle",
    "HardwarePartner",
    "SurgePricingRule",
    "CategoryCommission",
    "Category",
]


class Command(BaseCommand):
    help = "Reinitialise proprement les donnees transactionnelles et comptes de test BABIFIX."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Affiche les volumes qui seraient supprimes sans rien modifier.",
        )
        parser.add_argument(
            "--confirm-reset",
            action="store_true",
            help="Confirmation explicite obligatoire pour executer la suppression.",
        )
        parser.add_argument(
            "--drop-catalog",
            action="store_true",
            help="Supprime aussi le catalogue des 77 categories et regles tarifaires.",
        )
        parser.add_argument(
            "--drop-admins",
            action="store_true",
            help="Supprime aussi les comptes is_staff / is_superuser.",
        )
        parser.add_argument(
            "--keep-kyc-files",
            action="store_true",
            help="Conserve les fichiers locaux sous private_kyc/.",
        )

    def handle(self, *args, **options):
        dry_run: bool = options["dry_run"]
        confirm: bool = options["confirm_reset"]
        drop_catalog: bool = options["drop_catalog"]
        drop_admins: bool = options["drop_admins"]
        keep_kyc_files: bool = options["keep_kyc_files"]

        if not dry_run and not confirm:
            raise CommandError(
                "Securite : utilisez --dry-run pour previsualiser ou --confirm-reset pour executer."
            )

        models_to_clear = [ClientRating] + _safe_models(TRANSACTIONAL_MODEL_NAMES)
        if drop_catalog:
            models_to_clear.extend(_safe_models(CATALOG_MODEL_NAMES))

        admin_ids = set(
            User.objects.filter(is_staff=True).values_list("id", flat=True)
        ) | set(User.objects.filter(is_superuser=True).values_list("id", flat=True))

        self.stdout.write(
            self.style.NOTICE(
                f"Mode: {'DRY-RUN (aucune suppression)' if dry_run else 'EXECUTION REELLE'}"
            )
        )
        counts = {}
        for model in models_to_clear:
            counts[model._meta.label] = model.objects.count()
            if counts[model._meta.label]:
                self.stdout.write(f"  - {model._meta.label}: {counts[model._meta.label]} lignes")

        profiles_qs = (
            m.UserProfile.objects.all()
            if drop_admins
            else m.UserProfile.objects.exclude(user_id__in=admin_ids)
        )
        users_qs = (
            User.objects.all() if drop_admins else User.objects.exclude(id__in=admin_ids)
        )
        self.stdout.write(f"  - adminpanel.UserProfile (hors admin={not drop_admins}): {profiles_qs.count()} lignes")
        self.stdout.write(f"  - auth.User (hors admin={not drop_admins}): {users_qs.count()} lignes")

        if dry_run:
            self.stdout.write(self.style.SUCCESS("Dry-run termine : aucune donnee modifiee."))
            return

        with transaction.atomic():
            for model in models_to_clear:
                model.objects.all().delete()
            profiles_qs.delete()
            users_qs.delete()

        # Nettoyage des fichiers KYC locaux ephemeres / orphelins
        removed_files = 0
        if not keep_kyc_files:
            kyc_root = Path(settings.BASE_DIR) / "private_kyc"
            for sub in ("kyc", "cni", "selfies"):
                sub_dir = kyc_root / sub
                if sub_dir.is_dir():
                    for item in list(sub_dir.iterdir()):
                        if item.is_file():
                            item.unlink()
                            removed_files += 1
                        elif item.is_dir():
                            shutil.rmtree(item)
                            removed_files += 1

        # Reinitialisation des sequences PostgreSQL pour repartir proprement a ID 1
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                for model in models_to_clear:
                    table = model._meta.db_table
                    cursor.execute(
                        f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), 1, false) "
                        f"WHERE pg_get_serial_sequence('{table}', 'id') IS NOT NULL;"
                    )

        # Invalidation cache bootstrap
        try:
            from django.core.cache import cache

            cache.clear()
        except Exception:
            pass

        self.stdout.write(
            self.style.SUCCESS(
                f"Reset termine avec succes. Fichiers private_kyc supprimes: {removed_files}. "
                f"Admins conserves: {0 if drop_admins else len(admin_ids)}. "
                f"Catalogue conserve: {not drop_catalog}."
            )
        )
