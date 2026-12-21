"""
Services Lot 2B (Partie 3) : Grand Livre Immuable, RBAC 4 Yeux, LeakageDetector & ARTCI.

Regroupe :
  1. Comptabilite en partie double (LedgerEntry append-only + reconcile_daily_finances + gel auto >= seuil)
  2. Matrice RBAC Admin + Principe des 4 yeux (PendingFinancialApproval) + Journal Audit
  3. Moteur anti-contournement hebdomadaire (LeakageDetector)
  4. URLs signees 60s KYC prive + Anonymisation ARTCI compatible fiscalement
"""

import hashlib
import hmac
import logging
import os
import secrets
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

logger = logging.getLogger(__name__)


# =============================================================================
# 1. COMPTABILITE PARTIE DOUBLE & RECONCILIATION NOCTURNE
# =============================================================================


class LedgerService:
    """Grand Livre immuable : toute ecriture equilibree (Debit == Credit), correction par extourne."""

    @staticmethod
    @transaction.atomic
    def post_balanced(
        *,
        group_ref: str,
        lines: list[tuple[str, Decimal | int | float, Decimal | int | float]],
        reservation=None,
        actor_user=None,
        note: str = "",
        is_reversal: bool = False,
        reverses_entry=None,
    ) -> list:
        from adminpanel.models import LedgerEntry

        total_d = sum((Decimal(str(d or 0)) for _, d, _ in lines), Decimal("0"))
        total_c = sum((Decimal(str(c or 0)) for _, _, c in lines), Decimal("0"))
        if total_d != total_c or total_d <= 0:
            raise ValueError(f"Ecriture non equilibree (debit={total_d}, credit={total_c})")

        created = []
        for acc, deb, cred in lines:
            obj = LedgerEntry.objects.create(
                entry_group_ref=group_ref[:64],
                account_code=acc,
                debit_fcfa=Decimal(str(deb or 0)),
                credit_fcfa=Decimal(str(cred or 0)),
                reservation=reservation,
                actor_user=actor_user,
                note=note[:255],
                is_reversal=is_reversal,
                reverses_entry=reverses_entry,
            )
            created.append(obj)
        return created

    @staticmethod
    def expected_platform_liabilities_and_equity() -> dict[str, Decimal]:
        """Somme exacte de l'invariant comptable BABIFIX depuis les tables sources."""
        from adminpanel.models import (
            GuaranteeReserveEntry,
            HardwareDisbursement,
            PlatformRevenue,
            ProAccount,
            Provider,
            Reservation,
        )

        # 1. Sequestres actifs : sommes recues sur missions non liberees et non annulees
        escrow_active = (
            Reservation.objects.filter(
                funds_released_at__isnull=True,
                montant_verse__gt=0,
            )
            .exclude(statut__in=[Reservation.Status.CANCELLED, "Annulee", "Annulée"])
            .aggregate(s=Sum("montant_verse"))["s"]
            or Decimal("0")
        )
        # 2. Wallets Artisans
        wallets = Provider.objects.aggregate(s=Sum("solde_fcfa"))["s"] or Decimal("0")
        # 3. Soldes Packs B2B
        b2b_prepaid = ProAccount.objects.aggregate(s=Sum("solde_prepaye_fcfa"))["s"] or Decimal("0")
        # 4. Du Quincailleries (bons non encore regles)
        hw_owed = (
            HardwareDisbursement.objects.exclude(
                statut__in=[HardwareDisbursement.Statut.PAID, HardwareDisbursement.Statut.CANCELLED]
            ).aggregate(s=Sum("amount_fcfa"))["s"]
            or Decimal("0")
        )
        # 5. Fonds de Garantie
        g_in = (
            GuaranteeReserveEntry.objects.filter(entry_type=GuaranteeReserveEntry.EntryType.CREDIT)
            .aggregate(s=Sum("amount_fcfa"))["s"]
            or Decimal("0")
        )
        g_out = (
            GuaranteeReserveEntry.objects.filter(entry_type=GuaranteeReserveEntry.EntryType.DEBIT)
            .aggregate(s=Sum("amount_fcfa"))["s"]
            or Decimal("0")
        )
        guarantee_pool = max(Decimal("0"), g_in - g_out)
        # 6. Revenus nets BABIFIX
        rev = PlatformRevenue.objects.aggregate(s=Sum("amount_fcfa"))["s"] or Decimal("0")

        total_expected = escrow_active + wallets + b2b_prepaid + hw_owed + guarantee_pool + rev
        return {
            "escrow_active": escrow_active,
            "wallets": wallets,
            "b2b_prepaid": b2b_prepaid,
            "hardware_owed": hw_owed,
            "guarantee_pool": guarantee_pool,
            "babifix_revenue": rev,
            "total_expected": total_expected,
        }

    @classmethod
    @transaction.atomic
    def reconcile_daily_finances(cls, bank_balance_fcfa: Decimal | float | None = None) -> dict[str, Any]:
        """Verifie l'invariant exact (>= 1 FCFA -> alerte ; >= seuil critique -> gel retraits)."""
        from adminpanel.models import FinancialReconciliationLog, Notification, PlatformConfig

        comp = cls.expected_platform_liabilities_and_equity()
        expected = comp["total_expected"]
        real_bank = Decimal(str(bank_balance_fcfa)) if bank_balance_fcfa is not None else expected
        discrepancy = real_bank - expected

        cfg = PlatformConfig.get_solo()
        crit_thresh = Decimal(str(getattr(cfg, "reconcile_critical_threshold_fcfa", 25000) or 25000))
        alert_sent = abs(discrepancy) >= Decimal("1")
        freeze = abs(discrepancy) >= crit_thresh

        if freeze and not cfg.payouts_frozen:
            cfg.payouts_frozen = True
            cfg.payouts_frozen_reason = f"Gel auto reconciliation nocturne : ecart {int(discrepancy)} FCFA"
            cfg.save(update_fields=["payouts_frozen", "payouts_frozen_reason"])

        if alert_sent:
            try:
                Notification.objects.create(
                    user=None,
                    title=f"ALERTE RECONCILIATION : ecart {int(discrepancy)} FCFA",
                    body=f"Banque={int(real_bank)} FCFA vs Attendu={int(expected)} FCFA (Gel={freeze}).",
                    notif_type=Notification.NotifType.SYSTEM,
                    reference=f"REC-{timezone.localdate().isoformat()}",
                )
            except Exception:
                pass

        log = FinancialReconciliationLog.objects.create(
            reconciled_date=timezone.localdate(),
            bank_balance_fcfa=real_bank,
            ledger_expected_fcfa=expected,
            discrepancy_fcfa=discrepancy,
            payouts_frozen=freeze,
            alert_sent=alert_sent,
            details_json={k: float(v) for k, v in comp.items()},
        )
        return {
            "log_id": log.id,
            "bank_balance_fcfa": float(real_bank),
            "ledger_expected_fcfa": float(expected),
            "discrepancy_fcfa": float(discrepancy),
            "alert_sent": alert_sent,
            "payouts_frozen": freeze,
        }


# =============================================================================
# 2. MATRICE RBAC & PRINCIPE DES 4 YEUX
# =============================================================================


class RbacService:
    """Controle strict des permissions par role et principe des 4 yeux pour operations financieres."""

    PERMISSIONS = {
        "KYC_AGENT": {"kyc"},
        "OPS_SUPPORT": {"missions", "disputes", "task_force", "voucher_capped"},
        "B2B_MANAGER": {"b2b"},
        "FINANCE_COMPTA": {"ledger", "invoices", "hardware_payouts", "reconciliation"},
        "SUPER_ADMIN": {"*"},
    }

    OPS_VOUCHER_CAP_FCFA = Decimal("5000")

    @classmethod
    def get_role(cls, user) -> str:
        from adminpanel.models import UserProfile

        if not user or not getattr(user, "is_authenticated", False):
            return ""
        up = UserProfile.objects.filter(user=user).first()
        rbac = (getattr(up, "admin_rbac_role", "") or "").upper()
        if rbac:
            return rbac
        if getattr(user, "is_superuser", False):
            return "SUPER_ADMIN"
        return ""

    @classmethod
    def has_permission(cls, user, capability: str) -> bool:
        role = cls.get_role(user)
        perms = cls.PERMISSIONS.get(role, set())
        return "*" in perms or capability in perms

    @classmethod
    @transaction.atomic
    def propose_approval(
        cls,
        *,
        user,
        action_type: str,
        target_ref: str,
        amount_fcfa: Decimal | float,
        reason: str,
    ):
        from adminpanel.models import AdminAuditLog, PendingFinancialApproval

        obj = PendingFinancialApproval.objects.create(
            action_type=action_type[:40],
            target_ref=target_ref[:80],
            amount_fcfa=Decimal(str(amount_fcfa or 0)),
            reason=reason,
            proposed_by=user,
            status=PendingFinancialApproval.Status.PENDING,
        )
        AdminAuditLog.objects.create(
            admin_user=user,
            action=AdminAuditLog.ActionType.OTHER,
            target_type="PendingFinancialApproval",
            target_id=obj.id,
            target_label=f"Propose {action_type} ({target_ref})",
            new_value_json={"amount_fcfa": float(obj.amount_fcfa), "reason": reason},
        )
        return obj

    @classmethod
    @transaction.atomic
    def decide_approval(cls, *, approval, decider_user, decision: str) -> dict[str, Any]:
        from adminpanel.models import AdminAuditLog, PendingFinancialApproval, PlatformConfig

        ap = PendingFinancialApproval.objects.select_for_update().get(pk=approval.pk)
        if cls.get_role(decider_user) != "SUPER_ADMIN":
            return {"ok": False, "error": "super_admin_required"}
        if ap.proposed_by_id == decider_user.id:
            return {"ok": False, "error": "four_eyes_violation_same_actor"}
        if ap.status != PendingFinancialApproval.Status.PENDING:
            return {"ok": False, "error": "already_decided"}

        d = (decision or "").strip().lower()
        ap.approved_by = decider_user
        ap.resolved_at = timezone.now()
        ap.status = (
            PendingFinancialApproval.Status.APPROVED
            if d in ("approve", "accept")
            else PendingFinancialApproval.Status.REJECTED
        )
        ap.save(update_fields=["approved_by", "resolved_at", "status"])

        if ap.status == PendingFinancialApproval.Status.APPROVED and ap.action_type == "UNFREEZE_PAYOUTS":
            cfg = PlatformConfig.get_solo()
            cfg.payouts_frozen = False
            cfg.payouts_frozen_reason = ""
            cfg.save(update_fields=["payouts_frozen", "payouts_frozen_reason"])

        AdminAuditLog.objects.create(
            admin_user=decider_user,
            action=AdminAuditLog.ActionType.PAYMENT_VALIDATED,
            target_type="PendingFinancialApproval",
            target_id=ap.id,
            target_label=f"{ap.status} {ap.action_type} ({ap.target_ref})",
            old_value_json={"status": "PENDING"},
            new_value_json={"status": ap.status},
        )
        return {"ok": True, "status": ap.status}


# =============================================================================
# 3. MOTEUR ANTI-CONTOURNEMENT HEBDOMADAIRE (LeakageDetector)
# =============================================================================


class LeakageDetectorService:
    """Calcule un score de fuite hebdomadaire par artisan (appels, annulations EN_ROUTE, regex chat)."""

    @staticmethod
    def run_weekly_audit() -> list:
        from adminpanel.models import Call, LeakageRiskReport, Message, Provider, Reservation
        from adminpanel.text_utils import detect_contact_evasion_hits

        today = timezone.localdate()
        since = timezone.now() - timedelta(days=7)
        reports = []
        for prov in Provider.objects.filter(statut=Provider.Status.VALID):
            calls = Call.objects.filter(reservation__assigned_provider=prov, started_at__gte=since).count()
            cancelled_after = Reservation.objects.filter(
                assigned_provider=prov,
                cancelled_at__gte=since,
            ).count()
            en_route_cancel = Reservation.objects.filter(
                assigned_provider=prov,
                cancelled_at__gte=since,
                en_route_confirmed_at__isnull=False,
            ).count()
            msgs = Message.objects.filter(
                conversation__reservation__assigned_provider=prov,
                created_at__gte=since,
            ).values_list("body", flat=True)
            regex_hits = sum(detect_contact_evasion_hits(m) for m in msgs)

            score = min(100, cancelled_after * 15 + en_route_cancel * 25 + regex_hits * 20 + (15 if calls >= 5 and cancelled_after >= 2 else 0))
            rep = LeakageRiskReport.objects.create(
                provider=prov,
                period_end=today,
                calls_count=calls,
                cancelled_after_contact_count=cancelled_after,
                en_route_cancelled_count=en_route_cancel,
                regex_evasion_hits=regex_hits,
                risk_score=score,
                flagged=score >= 60,
                details_json={"calls": calls, "cancelled": cancelled_after, "en_route_cancel": en_route_cancel, "regex_hits": regex_hits},
            )
            reports.append(rep)
        return reports


# =============================================================================
# 4. STOCKAGE PRIVE KYC (URL SIGNEE 60s) & ANONYMISATION ARTCI
# =============================================================================


def _kyc_hmac_secret() -> bytes:
    raw = (os.getenv("KYC_URL_SIGNING_SECRET") or settings.SECRET_KEY or "babifix-kyc").encode("utf-8")
    return raw


def generate_signed_kyc_url(media_path: str, *, ttl_seconds: int = 60) -> str:
    """Genere une URL signee expirant apres 60 secondes pour agents KYC authentifies."""
    exp = int(timezone.now().timestamp()) + max(10, int(ttl_seconds or 60))
    payload = f"{media_path}:{exp}".encode("utf-8")
    sig = hmac.new(_kyc_hmac_secret(), payload, hashlib.sha256).hexdigest()
    return f"/api/kyc/private-media/?path={media_path}&exp={exp}&sig={sig}"


def verify_signed_kyc_url(media_path: str, exp_str: str, sig: str) -> bool:
    try:
        exp = int(exp_str)
    except (TypeError, ValueError):
        return False
    if int(timezone.now().timestamp()) > exp:
        return False
    expected = hmac.new(_kyc_hmac_secret(), f"{media_path}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, (sig or "").strip())


@transaction.atomic
def anonymize_user_artci(user) -> dict[str, Any]:
    """Droit a l'oubli ARTCI compatible fiscalement : anonymise PII tout en gardant factures/Grand Livre."""
    from adminpanel.models import UserProfile

    tag = f"DELETED_USER_{user.id}"
    user.username = tag
    user.first_name = "Compte"
    user.last_name = "Supprime"
    user.email = f"{tag.lower()}@deleted.local"
    user.is_active = False
    user.save(update_fields=["username", "first_name", "last_name", "email", "is_active"])

    up = UserProfile.objects.filter(user=user).first()
    if up:
        up.phone_e164 = ""
        up.active = False
        up.is_deleted = True
        up.deleted_at = timezone.now()
        up.anonymized_at = timezone.now()
        up.device_fingerprint = ""
        up.emergency_contact_phone = ""
        up.save(
            update_fields=[
                "phone_e164",
                "active",
                "is_deleted",
                "deleted_at",
                "anonymized_at",
                "device_fingerprint",
                "emergency_contact_phone",
            ]
        )
    return {"ok": True, "anonymized_label": tag}
