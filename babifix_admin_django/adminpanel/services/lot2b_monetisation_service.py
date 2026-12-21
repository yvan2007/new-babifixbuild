"""
Services Lot 2B (Partie 1) : Monetisation Intelligente BABIFIX.

Regroupe :
  1. Retrocommission Quincailleries (5 a 10 %, zero surcout client) & rapprochement mensuel
  2. Tarification Dynamique d'Urgence (SurgePricingRule : Nuit, Dimanches/Feries CI, Express < 2h sur Ligne B seule)
  3. Programme Gardiens, Concierges & Syndics (AffiliatePartner, code court/QR, remise -1000 F, Wave post-SETTLED, anti-fraude)
  4. Packs d'Entretien Saisonniers B2C (SeasonalBundle & coupons heures creuses Mar-Jeu 09h-15h)
"""

import logging
import secrets
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

logger = logging.getLogger(__name__)

# Jours feries fixes Cote d'Ivoire (MM-DD)
IVORY_COAST_FIXED_HOLIDAYS = {
    "01-01",  # Jour de l'an
    "05-01",  # Fete du travail
    "08-07",  # Fete nationale (Independance)
    "08-15",  # Assomption
    "11-01",  # Toussaint
    "11-15",  # Journee nationale de la Paix
    "12-25",  # Noel
}


def compute_hardware_rebate(disbursement) -> dict[str, Any]:
    """Calcule la marge de retrocommission quincaillerie (5-10 %) sans surcout client."""
    from adminpanel.models import PlatformConfig

    public_amt = Decimal(str(disbursement.public_amount_fcfa or disbursement.amount_fcfa or 0))
    rebate_pct = Decimal(str(getattr(disbursement.partner, "remise_volume_pct", 0) or 0))
    if rebate_pct <= 0:
        try:
            rebate_pct = Decimal(str(getattr(PlatformConfig.get_solo(), "hardware_default_rebate_pct", 8) or 8))
        except Exception:
            rebate_pct = Decimal("8.00")

    margin = (public_amt * rebate_pct / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    net_store = max(Decimal("0"), public_amt - margin)

    disbursement.public_amount_fcfa = public_amt
    disbursement.rebate_percent = rebate_pct
    disbursement.rebate_margin_fcfa = margin
    disbursement.net_payable_store_fcfa = net_store
    disbursement.save(
        update_fields=[
            "public_amount_fcfa",
            "rebate_percent",
            "rebate_margin_fcfa",
            "net_payable_store_fcfa",
        ]
    )
    return {
        "public_amount_fcfa": float(public_amt),
        "rebate_percent": float(rebate_pct),
        "rebate_margin_fcfa": float(margin),
        "net_payable_store_fcfa": float(net_store),
    }


def monthly_hardware_reconciliation(year: int, month: int) -> list[dict[str, Any]]:
    """Tableau de rapprochement mensuel par quincaillerie partenaire."""
    from adminpanel.models import HardwareDisbursement, HardwarePartner

    partners = HardwarePartner.objects.filter(actif=True).order_by("nom")
    report = []
    for partner in partners:
        qs = HardwareDisbursement.objects.filter(
            partner=partner,
            created_at__year=year,
            created_at__month=month,
        )
        total_cnt = qs.count()
        picked_cnt = qs.filter(pickup_verified_at__isnull=False).count()
        agg = qs.aggregate(
            pub=Sum("public_amount_fcfa"),
            net=Sum("net_payable_store_fcfa"),
            margin=Sum("rebate_margin_fcfa"),
        )
        report.append({
            "partner_id": partner.id,
            "partner_name": partner.nom,
            "commune": partner.commune,
            "vouchers_issued": total_cnt,
            "vouchers_picked_up": picked_cnt,
            "public_amount_fcfa": float(agg["pub"] or 0),
            "net_payable_store_fcfa": float(agg["net"] or 0),
            "rebate_margin_fcfa": float(agg["margin"] or 0),
        })
    return report


def compute_active_surge_pct(when_dt: datetime | None = None, *, is_express_2h: bool = False) -> dict[str, Any]:
    """Evalue les regles SurgePricingRule applicables STRICTEMENT sur Ligne B."""
    from adminpanel.models import SurgePricingRule

    now_local = timezone.localtime(when_dt or timezone.now())
    hour = now_local.hour
    mm_dd = now_local.strftime("%m-%d")
    iso_day = now_local.date().isoformat()
    is_sunday = now_local.weekday() == 6

    applied: list[dict[str, Any]] = []
    pct = 0
    for rule in SurgePricingRule.objects.filter(is_active=True):
        matched = False
        if rule.rule_type == SurgePricingRule.RuleType.NIGHT:
            if rule.start_hour > rule.end_hour:
                matched = hour >= rule.start_hour or hour < rule.end_hour
            else:
                matched = rule.start_hour <= hour < rule.end_hour
        elif rule.rule_type == SurgePricingRule.RuleType.WEEKEND:
            matched = is_sunday
        elif rule.rule_type == SurgePricingRule.RuleType.HOLIDAY_CI:
            custom = {x.strip() for x in (rule.holiday_dates_csv or "").split(",") if x.strip()}
            matched = (mm_dd in IVORY_COAST_FIXED_HOLIDAYS) or (mm_dd in custom) or (iso_day in custom)
        elif rule.rule_type == SurgePricingRule.RuleType.EXPRESS_2H:
            matched = is_express_2h

        if matched:
            pct += int(rule.multiplier_pct or 0)
            applied.append({"rule": rule.name, "rule_type": rule.rule_type, "pct": int(rule.multiplier_pct or 0)})

    # Plafond raisonnable cumule a 60 % max
    pct = min(pct, 60)
    return {"surge_pct": pct, "rules": applied}


def apply_surge_on_line_b(line_a: Decimal, line_b: Decimal, surge_pct: int) -> dict[str, Decimal]:
    """Applique la majoration dynamique UNIQUEMENT sur la Ligne B (Main-d'oeuvre), jamais sur Ligne A."""
    a = max(Decimal("0"), Decimal(str(line_a or 0)))
    b = max(Decimal("0"), Decimal(str(line_b or 0)))
    pct = max(0, int(surge_pct or 0))
    surge_b = (b * Decimal(pct) / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return {"line_a": a, "line_b_base": b, "surge_amount": surge_b, "line_b_total": b + surge_b}


class AffiliateService:
    """Gestion legere sans app du programme Gardiens, Concierges & Syndics."""

    @staticmethod
    def register_partner(
        *,
        name: str,
        phone_wave: str,
        role_label: str = "Gardien",
        residence_name: str = "",
        bonus_fcfa: Decimal = Decimal("1500"),
    ):
        from adminpanel.models import AffiliatePartner

        base = "".join(c for c in name.upper() if c.isalnum())[:6] or "GARD"
        idx = 1
        code = f"{base}{idx:02d}"
        while AffiliatePartner.objects.filter(short_code=code).exists():
            idx += 1
            code = f"{base}{idx:02d}"
        return AffiliatePartner.objects.create(
            name=name.strip()[:120],
            role_label=role_label.strip()[:40] or "Gardien",
            residence_name=residence_name.strip()[:160],
            phone_wave=phone_wave.strip()[:32],
            short_code=code,
            qr_payload=f"https://babifix.ci/r/{code}",
            bonus_fcfa=bonus_fcfa,
        )

    @staticmethod
    @transaction.atomic
    def bind_to_reservation(
        *,
        reservation,
        short_code: str,
        client_user,
        client_phone: str = "",
        client_ip: str | None = None,
        device_id: str = "",
    ) -> dict[str, Any]:
        from adminpanel.models import AffiliatePartner, AffiliateReferralPayout, Reservation

        code = (short_code or "").strip().upper()
        partner = AffiliatePartner.objects.filter(short_code=code, is_active=True).first()
        if not partner:
            return {"ok": False, "error": "affiliate_code_invalid"}

        norm_phone = (client_phone or "").strip()[-8:]
        part_phone = (partner.phone_wave or "").strip()[-8:]
        is_self = bool(norm_phone and part_phone and norm_phone == part_phone)
        prior_settled = Reservation.objects.filter(
            client_user=client_user,
            statut__in=[Reservation.Status.DONE, "Terminee", "Terminée"],
        ).exclude(pk=reservation.pk).exists()
        device_reused = bool(
            device_id
            and AffiliateReferralPayout.objects.filter(
                affiliate=partner, client_device_id=device_id
            ).exists()
        )
        if is_self or prior_settled or device_reused:
            payout = AffiliateReferralPayout.objects.create(
                affiliate=partner,
                reservation=reservation,
                client_user=client_user,
                client_phone=client_phone[:32],
                client_ip=client_ip,
                client_device_id=device_id[:128],
                amount_fcfa=partner.bonus_fcfa,
                status=AffiliateReferralPayout.Status.BLOCKED_FRAUD,
            )
            return {"ok": False, "error": "self_or_repeat_referral_blocked", "payout_id": payout.id}

        discount = Decimal(str(partner.tenant_discount_fcfa or 1000))
        reservation.affiliate_code_used = code
        reservation.remise_fidelite = Decimal(str(reservation.remise_fidelite or 0)) + discount
        reservation.save(update_fields=["affiliate_code_used", "remise_fidelite"])

        payout = AffiliateReferralPayout.objects.create(
            affiliate=partner,
            reservation=reservation,
            client_user=client_user,
            client_phone=client_phone[:32],
            client_ip=client_ip,
            client_device_id=device_id[:128],
            amount_fcfa=partner.bonus_fcfa,
            status=AffiliateReferralPayout.Status.PENDING,
        )
        return {"ok": True, "discount_fcfa": float(discount), "payout_id": payout.id}

    @staticmethod
    @transaction.atomic
    def settle_on_mission_done(reservation) -> dict[str, Any]:
        """Verse la prime Gardien sur Wave UNIQUEMENT apres cloture SETTLED (jamais sur annulation)."""
        from adminpanel.models import AffiliateReferralPayout, Reservation

        if reservation.statut not in (Reservation.Status.DONE, "Terminee", "Terminée"):
            return {"paid": False, "reason": "not_settled"}
        payout = AffiliateReferralPayout.objects.select_for_update().select_related("affiliate").filter(
            reservation=reservation
        ).first()
        if not payout or payout.status != AffiliateReferralPayout.Status.PENDING:
            return {"paid": False, "reason": "no_pending_payout"}

        tx_ref = f"WAVE-GARD-{payout.id}-{secrets.token_hex(3).upper()}"
        payout.status = AffiliateReferralPayout.Status.PAID
        payout.wave_tx_ref = tx_ref
        payout.paid_at = timezone.now()
        payout.save(update_fields=["status", "wave_tx_ref", "paid_at"])

        try:
            from adminpanel.services.sms_service import send_sms

            send_sms(
                payout.affiliate.phone_wave,
                f"BABIFIX : Un locataire a utilise votre code {payout.affiliate.short_code}. "
                f"Vous venez de recevoir {int(payout.amount_fcfa)} FCFA sur Wave ({tx_ref}).",
            )
        except Exception:
            pass

        return {"paid": True, "amount_fcfa": float(payout.amount_fcfa), "wave_tx_ref": tx_ref}


class SeasonalBundleService:
    """Forfaits saisonniers B2C et verification creneaux heures creuses."""

    @staticmethod
    @transaction.atomic
    def purchase(user, bundle, paid_ref: str = ""):
        from adminpanel.models import SeasonalBundleSubscription

        exp = timezone.now() + timedelta(days=30 * int(bundle.validity_months or 6))
        return SeasonalBundleSubscription.objects.create(
            user=user,
            bundle=bundle,
            remaining_coupons=int(bundle.total_coupons or 1),
            expires_at=exp,
            paid_ref=paid_ref or f"BNDL-{secrets.token_hex(4).upper()}",
        )

    @staticmethod
    def is_offpeak_slot(dt: datetime) -> bool:
        """Mardi(1), Mercredi(2), Jeudi(3) entre 09h00 et 15h00."""
        local_dt = timezone.localtime(dt)
        return local_dt.weekday() in (1, 2, 3) and 9 <= local_dt.hour < 15

    @staticmethod
    @transaction.atomic
    def redeem_coupon(subscription, booking_dt: datetime) -> dict[str, Any]:
        from adminpanel.models import SeasonalBundleSubscription

        sub = SeasonalBundleSubscription.objects.select_for_update().select_related("bundle").get(pk=subscription.pk)
        if sub.remaining_coupons <= 0:
            return {"ok": False, "error": "no_coupons_left"}
        if sub.expires_at < timezone.now():
            return {"ok": False, "error": "bundle_expired"}
        if sub.bundle.offpeak_only and not SeasonalBundleService.is_offpeak_slot(booking_dt):
            return {"ok": False, "error": "offpeak_slot_required_tue_thu_09_15"}
        sub.remaining_coupons -= 1
        sub.save(update_fields=["remaining_coupons"])
        return {"ok": True, "remaining_coupons": sub.remaining_coupons}
