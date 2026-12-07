"""
Referral Service — Système de parrainage BABIFIX
Client → Code promo → Filleul + Parrain = Crédits wallet

Bugs corrigés v2 :
  - self.CODE_LENGTH → cls.CODE_LENGTH dans generate_referral_code()
  - profile.recommended_by = parrain.user_id → parrain.user (ForeignKey)
  - Crédits wallet réels au lieu de simples compteurs
"""
import logging
import secrets
from dataclasses import dataclass
from typing import Optional

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from ..models import UserProfile

logger = logging.getLogger(__name__)


@dataclass
class ReferralResult:
    success: bool
    referral_code: Optional[str] = None
    error: Optional[str] = None


class ReferralService:
    CREDIT_PARRAIN = Decimal_int = 2000   # FCFA en bon non retirable credite au parrain
    CREDIT_FILLEUL = 1000                 # FCFA en bon non retirable credite au filleul (1ere reservation >= 20 000 FCFA)
    MIN_ORDER_FCFA = 20000                # Minimum de commande exige pour debloquer le bonus
    CODE_LENGTH = 8

    @classmethod
    def generate_referral_code(cls, user: User) -> str:
        """Génère un code de parrainage unique."""
        prefix = user.username[:3].upper()
        # ← CORRECTION: cls.CODE_LENGTH, pas self.CODE_LENGTH
        suffix = secrets.token_hex(4)[:cls.CODE_LENGTH - len(prefix)]
        code = f"{prefix}{suffix}".upper()
        # Garantir l'unicité
        while UserProfile.objects.filter(referral_code=code).exists():
            suffix = secrets.token_hex(4)[:cls.CODE_LENGTH - len(prefix)]
            code = f"{prefix}{suffix}".upper()
        return code

    @classmethod
    @transaction.atomic
    def create_referral_code(cls, user: User) -> ReferralResult:
        try:
            profile, _ = UserProfile.objects.get_or_create(user=user)
            if profile.referral_code:
                return ReferralResult(success=True, referral_code=profile.referral_code)
            profile.referral_code = cls.generate_referral_code(user)
            profile.save(update_fields=["referral_code"])
            return ReferralResult(success=True, referral_code=profile.referral_code)
        except Exception as e:
            logger.exception("Erreur création code referral: %s", e)
            return ReferralResult(success=False, error="creation_failed")

    @classmethod
    @transaction.atomic
    def apply_referral_code(cls, code: str, new_user: User) -> ReferralResult:
        """Applique un code de parrainage lors de l'inscription."""
        try:
            parrain_profile = UserProfile.objects.filter(
                referral_code=code.upper().strip()
            ).select_related("user").first()

            if not parrain_profile:
                return ReferralResult(success=False, error="invalid_code")

            # ← CORRECTION: parrain_profile.user est l'utilisateur parrain
            if parrain_profile.user_id == new_user.id:
                return ReferralResult(success=False, error="self_referral_not_allowed")

            # Vérifier que le filleul n'a pas déjà utilisé un code
            new_profile, _ = UserProfile.objects.get_or_create(user=new_user)
            if new_profile.referral_code_used:
                return ReferralResult(success=False, error="code_already_used")

            # Lier le filleul au parrain (anti-fraude : les bonus sont credites
            # a la 1ere reservation terminee via validate_first_booking_reward,
            # conformement aux conditions affichees dans l'app).
            new_profile.recommended_by = parrain_profile.user
            new_profile.referral_code_used = code.upper().strip()
            new_profile.save(update_fields=["recommended_by", "referral_code_used"])

            logger.info("Referral applique: filleul=%s parrain=%s", new_user.id, parrain_profile.user_id)
            return ReferralResult(success=True)

        except Exception as e:
            logger.exception("Erreur application referral: %s", e)
            return ReferralResult(success=False, error="application_failed")

    @classmethod
    def _credit_user_reward(cls, target_user: User, amount: int, reference: str, description: str) -> None:
        """Credite un utilisateur uniquement en bon de reduction non retirable (jamais cash retirable)."""
        from decimal import Decimal
        from adminpanel.models import Provider

        prof, _ = UserProfile.objects.select_for_update().get_or_create(user=target_user)
        prof.fidelite_credit_fcfa = (prof.fidelite_credit_fcfa or Decimal("0")) + Decimal(str(amount))
        prof.save(update_fields=["fidelite_credit_fcfa"])

        # Si l'utilisateur est aussi prestataire, on trace dans bonus_reduction_fcfa (non retirable),
        # JAMAIS dans Provider.solde_fcfa retirable en Mobile Money.
        provider = Provider.objects.select_for_update().filter(user=target_user).first()
        if provider:
            provider.bonus_reduction_fcfa = (getattr(provider, "bonus_reduction_fcfa", 0) or Decimal("0")) + Decimal(str(amount))
            provider.save(update_fields=["bonus_reduction_fcfa"])

    @classmethod
    @transaction.atomic
    def validate_first_booking_reward(cls, user: User, reservation=None) -> bool:
        """
        Credite les bonus parrainage (en bon de reduction non retirable) a la 1ere prestation
        terminee >= 20 000 FCFA du filleul :
          - Parrain : CREDIT_PARRAIN (2 000 FCFA) -> bon non retirable
          - Filleul : CREDIT_FILLEUL (1 000 FCFA) -> bon non retirable
        """
        from decimal import Decimal
        from adminpanel.models import Devis, Reservation
        try:
            profile = (
                UserProfile.objects.select_for_update()
                .select_related("recommended_by")
                .filter(user=user)
                .first()
            )
            if not profile or not profile.recommended_by_id or profile.referral_bonus_applied:
                return False

            # Verification du seuil minimum de commande (>= 20 000 FCFA)
            order_obj = reservation
            if order_obj is None:
                order_obj = (
                    Reservation.objects.filter(
                        client_user=user,
                        statut__in=[Reservation.Status.DONE, "Terminee", "DONE"],
                    )
                    .order_by("-prestation_terminee_at", "-id")
                    .first()
                )
            if order_obj is None:
                order_obj = (
                    Reservation.objects.filter(
                        prestataire_user=user,
                        statut__in=[Reservation.Status.DONE, "Terminee", "DONE"],
                    )
                    .order_by("-prestation_terminee_at", "-id")
                    .first()
                )
            if order_obj is None:
                return False

            # Calculer la valeur brute de la commande (avant remise fidelite)
            latest_dev = (
                Devis.objects.filter(reservation=order_obj, statut=Devis.Statut.ACCEPTE)
                .order_by("-id")
                .first()
            )
            gross_order = Decimal(str(getattr(latest_dev, "total_ttc", 0) or 0))
            if gross_order <= 0:
                gross_order = (
                    Decimal(str(getattr(order_obj, "montant", 0) or 0))
                    + Decimal(str(getattr(order_obj, "remise_fidelite", 0) or 0))
                )
            if gross_order < Decimal(str(cls.MIN_ORDER_FCFA)):
                logger.info(
                    "Bonus parrainage differe/refuse : commande %s = %s FCFA (< %s FCFA)",
                    getattr(order_obj, "reference", "?"),
                    gross_order,
                    cls.MIN_ORDER_FCFA,
                )
                return False

            profile.referral_bonus_applied = True
            profile.save(update_fields=["referral_bonus_applied"])

            # 1. Recompenser le filleul
            try:
                cls._credit_user_reward(
                    user,
                    cls.CREDIT_FILLEUL,
                    reference=f"REFERRAL-BONUS-{user.id}",
                    description="Bon reduction filleul parrainage (>= 20 000 FCFA)",
                )
            except Exception as exc:
                logger.warning("Erreur credit bonus filleul user=%s: %s", user.id, exc)

            # 2. Recompenser le parrain
            parrain_user = profile.recommended_by
            if parrain_user:
                try:
                    parrain_profile, _ = UserProfile.objects.select_for_update().get_or_create(user=parrain_user)
                    parrain_profile.referral_credits_earned = (
                        (parrain_profile.referral_credits_earned or 0) + cls.CREDIT_PARRAIN
                    )
                    parrain_profile.save(update_fields=["referral_credits_earned"])
                    cls._credit_user_reward(
                        parrain_user,
                        cls.CREDIT_PARRAIN,
                        reference=f"REFERRAL-{user.id}",
                        description=f"Bon parrainage non retirable : commande de {user.username}",
                    )
                except Exception as exc:
                    logger.warning("Erreur credit bonus parrain user=%s: %s", parrain_user.id, exc)

            logger.info("Bonus parrainage bon reduction applique : filleul=%s parrain=%s", user.id, profile.recommended_by_id)
            return True

        except Exception:
            logger.exception("Erreur validate_first_booking_reward user=%s", getattr(user, "id", None))
            return False

    @classmethod
    def get_referral_stats(cls, user: User) -> dict:
        profile = UserProfile.objects.filter(user=user).first()
        if not profile:
            return {
                "code": None,
                "filleuls": 0,
                "credits_earned": 0,
                "min_order_fcfa": cls.MIN_ORDER_FCFA,
                "reward_type": "bon_reduction_non_retirable",
            }

        filleuls = UserProfile.objects.filter(recommended_by=user).count()
        return {
            "code": profile.referral_code or None,
            "filleuls": filleuls,
            "credits_earned": float(profile.referral_credits_earned or 0),
            "bon_reduction_fcfa": float(profile.fidelite_credit_fcfa or 0),
            "bonus_premiere_reservation": profile.referral_bonus_applied,
            "credit_parrain": cls.CREDIT_PARRAIN,
            "credit_filleul": cls.CREDIT_FILLEUL,
            "min_order_fcfa": cls.MIN_ORDER_FCFA,
            "reward_type": "bon_reduction_non_retirable",
        }


# ── Commission variable par catégorie ────────────────────────────────────────
CATEGORY_COMMISSIONS = {
    "plomberie": 15,
    "menage": 20,
    "electricite": 15,
    "peinture": 18,
    "maconnerie": 18,
    "jardinage": 20,
    "default": 18,
}


def get_category_commission(category_slug: str) -> int:
    return CATEGORY_COMMISSIONS.get(category_slug.lower(), CATEGORY_COMMISSIONS["default"])


def calculate_agent_commission(
    base_amount: float,
    category_slug: str,
    provider_tier: str = "bronze",
) -> float:
    base_commission = get_category_commission(category_slug)
    premium_reduction = {"bronze": 0, "silver": 5, "gold": 10}.get(provider_tier, 0)
    effective_rate = max(5, base_commission - premium_reduction)
    return base_amount * (effective_rate / 100)
