"""
WalletService : gestion du wallet prestataire BABIFIX.

Flux :
  1. Paiement client confirmé → credit_provider(payment)
  2. Prestataire demande retrait → request_withdrawal(provider_id, amount, phone, operator)

Bugs corrigés v2 :
  - payment.amount → payment.montant (champ réel du modèle Payment)
  - reservation.prestataire (CharField nom) → reservation.assigned_provider (FK Provider)
  - Ajout tracking PlatformRevenue sur chaque commission perçue
"""

import logging
import os
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

BABIFIX_COMMISSION_RATE = Decimal("0.18")
WITHDRAWAL_MIN_FCFA = Decimal("1000")
# Plafond cumulé de retrait par prestataire et par jour (anti-fraude).
WITHDRAWAL_DAILY_CAP_FCFA = Decimal(
    os.getenv("WITHDRAWAL_DAILY_CAP_FCFA", "500000")
)
URGENCE_SURCHARGE_PCT = 20  # +20 % sur le montant si is_urgent


def _get_system_commission_rate() -> Decimal:
    """Recupere le taux de commission global depuis PlatformConfig (fallback BABIFIX_COMMISSION_RATE)."""
    try:
        from adminpanel.models import PlatformConfig
        cfg = PlatformConfig.get_solo()
        if cfg and cfg.base_commission_pct:
            return Decimal(str(cfg.base_commission_pct)) / Decimal("100")
    except Exception:
        pass
    return BABIFIX_COMMISSION_RATE


def _get_withdrawal_limits() -> tuple[Decimal, Decimal, set[str]]:
    """Retourne (min_fcfa, daily_cap_fcfa, allowed_operators) depuis PlatformConfig."""
    try:
        from adminpanel.services.platform_config_service import (
            get_runtime_configs,
            parse_enabled_operators,
        )
        _, cfg = get_runtime_configs()
        min_w = Decimal(str(getattr(cfg, "min_withdrawal_fcfa", WITHDRAWAL_MIN_FCFA) or WITHDRAWAL_MIN_FCFA))
        cap_w = Decimal(str(getattr(cfg, "daily_withdrawal_cap_fcfa", WITHDRAWAL_DAILY_CAP_FCFA) or WITHDRAWAL_DAILY_CAP_FCFA))
        ops = set(parse_enabled_operators(getattr(cfg, "enabled_operators_csv", "")))
        return min_w, cap_w, ops
    except Exception:
        return WITHDRAWAL_MIN_FCFA, WITHDRAWAL_DAILY_CAP_FCFA, {"mtn", "orange", "wave", "moov"}


class WalletService:

    @staticmethod
    @transaction.atomic
    def credit_provider(payment) -> dict:
        """
        Crédite le wallet prestataire après confirmation d'un paiement.
        Déduit la commission BABIFIX (15 %) et enregistre les transactions.
        Enregistre aussi la commission dans PlatformRevenue.
        """
        from adminpanel.models import Provider, WalletTransaction, PlatformRevenue, Reservation
        from adminpanel.services.referral_service import ReferralService

        reservation = getattr(payment, "reservation", None)
        if not reservation:
            logger.warning("credit_provider: payment %s has no reservation", payment.pk)
            return {"error": "no_reservation"}

        # ← CORRECTION: assigned_provider est la FK Provider, pas le CharField nom
        provider = getattr(reservation, "assigned_provider", None)
        if not provider:
            # Fallback: chercher via prestataire_user
            prestataire_user = getattr(reservation, "prestataire_user", None)
            if prestataire_user:
                provider = Provider.objects.filter(user=prestataire_user).first()
        if not provider:
            logger.warning("credit_provider: reservation %s has no provider", reservation.pk)
            return {"error": "no_provider"}

        try:
            prov = Provider.objects.select_for_update().get(pk=provider.pk)
        except Provider.DoesNotExist:
            return {"error": "provider_not_found"}

        # ← CORRECTION: payment.montant, pas payment.amount
        gross = Decimal(str(payment.montant or 0))
        if gross <= 0:
            return {"error": "amount_zero"}

        # Taux de commission effectif (réduit pour premium)
        commission_rate = _get_effective_commission_rate(prov)
        commission = (gross * commission_rate).quantize(Decimal("1"))
        net = gross - commission

        # Créditer le wallet du prestataire
        prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + net
        prov.save(update_fields=["solde_fcfa"])

        WalletTransaction.objects.create(
            provider=prov,
            tx_type="credit",
            amount_fcfa=net,
            reference=reservation.reference,
            description=f"Paiement reçu : {reservation.reference} (net après commission {int(commission_rate * 100)}%)",
            status="success",
        )
        WalletTransaction.objects.create(
            provider=prov,
            tx_type="commission",
            amount_fcfa=commission,
            reference=reservation.reference,
            description=f"Commission BABIFIX {int(commission_rate * 100)}% sur {reservation.reference}",
            status="success",
        )

        # Enregistrer la commission côté plateforme BABIFIX
        PlatformRevenue.objects.create(
            amount_fcfa=commission,
            source="commission",
            reference=reservation.reference,
            description=f"Commission {int(commission_rate * 100)}% : {prov.nom} : {reservation.reference}",
            payment=payment,
        )

        # Bonus filleul : créditer 1000 FCFA sur la première réservation terminée
        try:
            if reservation.client_user_id:
                from django.contrib.auth.models import User
                client_user = User.objects.get(pk=reservation.client_user_id)
                ReferralService.validate_first_booking_reward(client_user)
        except Exception as exc:
            logger.warning("Erreur bonus filleul: %s", exc)

        # Notifier le prestataire en temps réel via WebSocket
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer
            channel_layer = get_channel_layer()
            async_to_sync(channel_layer.group_send)(
                f"prestataire_{prov.user_id}",
                {
                    "type": "prestataire_notify",
                    "event_type": "wallet.credited",
                    "payload": {
                        "solde_fcfa": float(prov.solde_fcfa),
                        "net": float(net),
                        "commission": float(commission),
                        "reference": reservation.reference,
                    },
                },
            )
        except Exception as exc:
            logger.warning("WS wallet.credited failed: %s", exc)

        logger.info(
            "WalletService: crédité %s FCFA au prestataire %s : commission BABIFIX %s FCFA",
            net, prov.pk, commission,
        )
        return {
            "solde_after": float(prov.solde_fcfa),
            "credit": float(net),
            "commission": float(commission),
            "commission_rate_pct": int(commission_rate * 100),
        }

    @staticmethod
    @transaction.atomic
    def credit_provider_premium(provider, tier: str, amount_fcfa: Decimal) -> dict:
        """Enregistre un paiement d'abonnement premium dans PlatformRevenue."""
        from adminpanel.models import PlatformRevenue
        PlatformRevenue.objects.create(
            amount_fcfa=amount_fcfa,
            source="premium",
            reference=f"PREMIUM-{provider.pk}-{tier}",
            description=f"Abonnement premium {tier} : {provider.nom}",
        )
        return {"ok": True, "amount": float(amount_fcfa), "tier": tier}

    @staticmethod
    def disputed_hold_fcfa(provider) -> Decimal:
        """Calcule le montant total temporairement gele sur le Wallet suite a un litige grave/ouvert."""
        from adminpanel.models import Dispute, Reservation
        from adminpanel.services.escrow_service import _latest_devis, _reconciled_commission_net

        if not provider:
            return Decimal("0")
        open_res_ids = list(
            Dispute.objects.filter(
                decision=Dispute.Decision.OPEN,
                reservation__isnull=False,
                reservation__assigned_provider_id=provider.pk,
            )
            .values_list("reservation_id", "priorite")
            .distinct()
        )
        if not open_res_ids:
            return Decimal("0")

        held = Decimal("0")
        seen_ids = set()
        for res_id, prio in open_res_ids:
            if res_id in seen_ids:
                continue
            seen_ids.add(res_id)
            res = Reservation.objects.filter(pk=res_id).first()
            if not res or not res.dispute_ouverte:
                continue
            # Gel wallet si les fonds de cette mission ont deja ete liberes vers le wallet
            # ou si un litige critique/Haute priorite bloque un montant equivalent.
            is_serious = bool(res.funds_released_at) or (prio == Dispute.Priority.HIGH)
            if not is_serious:
                continue
            devis = _latest_devis(res)
            if devis:
                amt = _reconciled_commission_net(res, devis)[2]
                if amt <= 0:
                    amt = Decimal(str(devis.total_ttc or res.montant or 0))
            else:
                amt = Decimal(str(res.montant or 0))
            if amt > 0:
                held += amt
        return held.quantize(Decimal("1"))

    @staticmethod
    @transaction.atomic
    def request_withdrawal(provider_id: int, amount_fcfa: Decimal, phone: str, operator: str) -> dict:
        """
        Initie une demande de retrait Mobile Money.
        Status → pending (admin valide ou API Mobile Money déclenche le virement).
        """
        from adminpanel.models import PlatformConfig, Provider, WalletTransaction

        cfg = PlatformConfig.get_solo()
        if getattr(cfg, "payouts_frozen", False):
            return {
                "error": "payouts_frozen_reconciliation",
                "detail": "Les retraits sont temporairement geles suite a la reconciliation comptable nocturne.",
            }

        min_w, daily_cap, valid_operators = _get_withdrawal_limits()
        if amount_fcfa < min_w:
            return {
                "error": "min_amount",
                "detail": f"Montant minimum de retrait : {min_w} FCFA",
            }

        if operator not in valid_operators:
            return {"error": "invalid_operator", "detail": f"Opérateur invalide : {operator}"}

        try:
            prov = Provider.objects.select_for_update().get(pk=provider_id)
        except Provider.DoesNotExist:
            return {"error": "provider_not_found"}

        # Numéro ivoirien : 10 chiffres (indicatif +225 retiré si présent).
        _digits = "".join(ch for ch in (phone or "") if ch.isdigit())
        if _digits.startswith("225") and len(_digits) == 13:
            _digits = _digits[3:]
        phone = _digits
        operator = (operator or "").strip().lower()

        if len(phone) != 10:
            return {
                "error": "invalid_phone",
                "detail": "Le numéro doit comporter 10 chiffres.",
            }

        # Numéros de retrait enregistrés (principal + secours). Le solde est
        # unique : on n'autorise le retrait que vers un numéro enregistré, et
        # via son opérateur natif OU Wave (Wave fonctionne sur presque tous les
        # numéros CI). Si aucun numéro n'est encore enregistré (1er retrait),
        # on accepte le numéro fourni et on le fixe comme principal plus bas.
        registered = {}
        if (prov.wallet_phone or "").strip():
            registered[prov.wallet_phone.strip()] = (prov.wallet_operator or "").lower()
        if (prov.wallet_phone_2 or "").strip():
            registered[prov.wallet_phone_2.strip()] = (prov.wallet_operator_2 or "").lower()

        if registered:
            if phone not in registered:
                return {
                    "error": "phone_not_registered",
                    "detail": "Ce numéro n'est pas enregistré. Ajoutez-le dans vos numéros de retrait.",
                }
            native_op = registered[phone]
            allowed_channels = {"wave"}
            if native_op:
                allowed_channels.add(native_op)
            if operator not in allowed_channels:
                return {
                    "error": "channel_not_allowed",
                    "detail": (
                        "Canal indisponible pour ce numéro. Choisissez : "
                        + ", ".join(sorted(allowed_channels))
                    ),
                }

        # Anti-fraude 1 : identité validée requise (KYC approuvé OU compte validé
        # par l'admin) avant tout retrait.
        kyc_ok = (getattr(prov, "kyc_status", "") == "approved") or (
            prov.statut == Provider.Status.VALID
        )
        if not kyc_ok:
            return {
                "error": "kyc_required",
                "detail": "Votre identité doit être validée avant d'effectuer un retrait.",
            }

        # Anti-fraude 2 : plafond cumulé par jour.
        from django.db.models import Sum

        start_day = timezone.now().replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        today_sum = WalletTransaction.objects.filter(
            provider=prov,
            tx_type="debit",
            status__in=["pending", "processing", "success"],
            created_at__gte=start_day,
        ).aggregate(t=Sum("amount_fcfa"))["t"] or Decimal("0")
        if today_sum + amount_fcfa > daily_cap:
            cap_str = f"{daily_cap:,.0f}".replace(",", " ")
            today_str = f"{today_sum:,.0f}".replace(",", " ")
            return {
                "error": "daily_cap",
                "detail": (
                    f"Plafond journalier de retrait atteint "
                    f"({cap_str} FCFA). Deja demande "
                    f"aujourd'hui : {today_str} FCFA."
                ),
            }

        held_dispute = WalletService.disputed_hold_fcfa(prov)
        available_fcfa = max(Decimal("0"), (prov.solde_fcfa or Decimal("0")) - held_dispute)
        if held_dispute > 0 and amount_fcfa > available_fcfa:
            return {
                "error": "dispute_hold",
                "disputed_hold_fcfa": float(held_dispute),
                "available_fcfa": float(available_fcfa),
                "detail": (
                    f"Montant bloque ({int(held_dispute)} FCFA) en attente d'arbitrage "
                    f"sur un litige ouvert. Disponible pour retrait : {int(available_fcfa)} FCFA."
                ),
            }

        if (prov.solde_fcfa or Decimal("0")) < amount_fcfa:
            return {
                "error": "insufficient_funds",
                "detail": f"Solde insuffisant ({prov.solde_fcfa} FCFA disponible)",
            }

        prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) - amount_fcfa
        # On mémorise le dernier canal utilisé (pour le défaut intelligent)
        # mais on N'ÉCRASE PAS les numéros enregistrés.
        prov.wallet_last_phone = phone
        prov.wallet_last_operator = operator
        save_fields = ["solde_fcfa", "wallet_last_phone", "wallet_last_operator"]
        # 1er retrait sans numéro enregistré : on fixe le principal.
        if not (prov.wallet_phone or "").strip():
            prov.wallet_phone = phone
            prov.wallet_operator = operator
            save_fields += ["wallet_phone", "wallet_operator"]
        prov.save(update_fields=save_fields)

        tx = WalletTransaction.objects.create(
            provider=prov,
            tx_type="debit",
            amount_fcfa=amount_fcfa,
            status="pending",
            phone=phone,
            operator=operator,
            description=f"Retrait {operator.upper()} vers {phone}",
        )

        # Notifier le prestataire via WebSocket
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer
            channel_layer = get_channel_layer()
            async_to_sync(channel_layer.group_send)(
                f"prestataire_{prov.user_id}",
                {
                    "type": "prestataire_notify",
                    "event_type": "wallet.withdrawal_requested",
                    "payload": {
                        "tx_id": tx.pk,
                        "amount": float(amount_fcfa),
                        "solde_after": float(prov.solde_fcfa),
                        "operator": operator,
                        "phone": phone,
                        "status": "pending",
                    },
                },
            )
        except Exception as exc:
            logger.warning("WS wallet.withdrawal_requested failed: %s", exc)

        # Notifier l'admin qu'un retrait est en attente
        try:
            from adminpanel.push_dispatch import _schedule
            from django.contrib.auth.models import User
            admin_ids = list(User.objects.filter(is_staff=True, is_active=True).values_list("id", flat=True))
            if admin_ids:
                amt_str = f"{amount_fcfa:,.0f}".replace(",", " ")
                _schedule(
                    admin_ids,
                    "BABIFIX : Demande de retrait",
                    f"{prov.nom} demande un retrait de {amt_str} FCFA via {operator.upper()}",
                    {
                        "type": "wallet.withdrawal_pending",
                        "provider_id": str(prov.pk),
                        "amount": str(amount_fcfa),
                        "route": "/admin/withdrawals",
                    },
                )
        except Exception as exc:
            logger.warning("Erreur notif admin retrait: %s", exc)

        logger.info(
            "WalletService: retrait %s FCFA demandé par provider %s via %s %s",
            amount_fcfa, provider_id, operator, phone,
        )
        return {
            "status": "pending",
            "tx_id": tx.pk,
            "solde_after": float(prov.solde_fcfa),
            "amount": float(amount_fcfa),
            "operator": operator,
            "phone": phone,
        }

    # ── Versement automatique (payout GeniusPay) ───────────────────────────
    @staticmethod
    def process_withdrawal(tx_id: int) -> dict:
        """Exécute le versement Mobile Money d'un retrait EN ATTENTE.

        Claim atomique (pending → processing) pour empêcher tout double envoi,
        puis appel payout GeniusPay HORS verrou. En cas d'échec d'envoi, le
        solde est immédiatement recrédité (refund)."""
        from adminpanel.models import WalletTransaction
        from adminpanel.geniuspay import geniuspay_send_payout

        # Phase 1 : claim atomique
        with transaction.atomic():
            tx = (
                WalletTransaction.objects.select_for_update()
                .filter(pk=tx_id, tx_type="debit", status="pending")
                .first()
            )
            if not tx:
                return {"error": "not_found_or_not_pending"}
            tx.status = "processing"
            tx.save(update_fields=["status"])
            provider = tx.provider
            amount = tx.amount_fcfa
            phone = tx.phone
            operator = tx.operator
            prov_nom = provider.nom

        ext_ref = tx.reference or f"RET-{tx.pk}"
        result = geniuspay_send_payout(
            amount=amount,
            phone=phone,
            operator=operator,
            recipient_name=prov_nom,
            reference=ext_ref,
            description=f"Retrait BABIFIX #{tx.pk}",
        )

        if not result.get("ok"):
            WalletService._refund_withdrawal(tx_id, reason=str(result.get("error")))
            return {"error": "payout_failed", "detail": result.get("error")}

        # Phase 2 : mise à jour selon la réponse (completed immédiat ou pending)
        with transaction.atomic():
            tx = WalletTransaction.objects.select_for_update().get(pk=tx_id)
            tx.reference = result.get("external_reference") or ext_ref
            tx.status = "success" if result.get("status") == "completed" else "processing"
            tx.save(update_fields=["reference", "status"])

        WalletService._notify_withdrawal_status(tx)
        logger.info(
            "WalletService.process_withdrawal: tx %s → %s (ref=%s)",
            tx.pk, tx.status, tx.reference,
        )
        return {
            "ok": True,
            "status": tx.status,
            "tx_id": tx.pk,
            "external_reference": tx.reference,
        }

    @staticmethod
    def _refund_withdrawal(tx_id: int, reason: str = "") -> None:
        """Recrédite le solde du prestataire après un versement échoué."""
        from adminpanel.models import Provider, WalletTransaction

        with transaction.atomic():
            tx = WalletTransaction.objects.select_for_update().get(pk=tx_id)
            if tx.status == "failed":
                return  # déjà remboursé (idempotent)
            prov = Provider.objects.select_for_update().get(pk=tx.provider_id)
            prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + tx.amount_fcfa
            prov.save(update_fields=["solde_fcfa"])
            tx.status = "failed"
            tx.description = (f"{tx.description or ''} | Échec versement: {reason}")[:480]
            tx.save(update_fields=["status", "description"])
            WalletTransaction.objects.create(
                provider=prov,
                tx_type="refund",
                amount_fcfa=tx.amount_fcfa,
                status="success",
                reference=tx.reference,
                description=f"Remboursement retrait échoué #{tx.pk}",
            )
        WalletService._notify_withdrawal_status(tx, refunded=True)
        logger.info("WalletService._refund_withdrawal: tx %s remboursé (%s)", tx_id, reason)

    @staticmethod
    def handle_payout_webhook(*, external_reference: str, success: bool, raw=None) -> dict:
        """Met à jour un retrait suite au webhook GeniusPay payout.* (idempotent)."""
        from adminpanel.models import WalletTransaction

        tx = (
            WalletTransaction.objects.filter(
                reference=external_reference, tx_type="debit"
            )
            .order_by("-created_at")
            .first()
        )
        if not tx:
            logger.warning("payout webhook: retrait introuvable ref=%s", external_reference)
            return {"error": "tx_not_found"}
        if success:
            if tx.status != "success":
                tx.status = "success"
                tx.save(update_fields=["status"])
                WalletService._notify_withdrawal_status(tx)
            return {"ok": True, "status": "success"}
        # Échec → rembourser si pas déjà fait
        if tx.status != "failed":
            WalletService._refund_withdrawal(tx.pk, reason="payout.failed (webhook)")
        return {"ok": True, "status": "failed_refunded"}

    @staticmethod
    def _notify_withdrawal_status(tx, refunded: bool = False) -> None:
        """Notifie le prestataire (push + WebSocket) de l'état de son retrait."""
        try:
            from adminpanel.push_dispatch import _schedule

            amt_str = f"{tx.amount_fcfa:,.0f}".replace(",", " ")
            if tx.status == "success":
                title = "BABIFIX : Retrait effectue"
                body = (
                    f"Votre retrait de {amt_str} FCFA via "
                    f"{tx.operator.upper()} a ete verse."
                )
                ev = "wallet.withdrawal_done"
            elif refunded or tx.status == "failed":
                title = "BABIFIX : Retrait echoue"
                body = (
                    f"Votre retrait de {amt_str} FCFA a echoue. "
                    f"Le montant a ete recredite sur votre solde."
                )
                ev = "wallet.withdrawal_failed"
            else:
                title = "BABIFIX : Retrait en cours"
                body = (
                    f"Votre retrait de {amt_str} FCFA est en cours "
                    f"de traitement."
                )
                ev = "wallet.withdrawal_processing"
            _schedule([tx.provider.user_id], title, body, {"type": ev, "tx_id": str(tx.pk)})
        except Exception as exc:
            logger.warning("notify withdrawal status (push) failed: %s", exc)
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer

            layer = get_channel_layer()
            if layer:
                async_to_sync(layer.group_send)(
                    f"prestataire_{tx.provider.user_id}",
                    {
                        "type": "prestataire_notify",
                        "event_type": "wallet.withdrawal_update",
                        "payload": {
                            "tx_id": tx.pk,
                            "status": tx.status,
                            "amount": float(tx.amount_fcfa),
                        },
                    },
                )
        except Exception:
            pass

    @staticmethod
    def get_wallet_summary(provider_id: int) -> dict:
        """Retourne le solde et les 50 dernières transactions d'un prestataire."""
        from adminpanel.models import Provider, WalletTransaction

        try:
            prov = Provider.objects.get(pk=provider_id)
        except Provider.DoesNotExist:
            return {"error": "provider_not_found"}

        txs = WalletTransaction.objects.filter(provider=prov).order_by("-created_at")[:50]

        # Numéro de carte BABIFIX : UNIQUE et STABLE par prestataire, jamais
        # réattribué (dérivé de l'ID provider qui n'est jamais réutilisé).
        # Déterministe (toujours le même pour ce presta) + bien réparti (le
        # last4 diffère d'un presta à l'autre, contrairement à l'ancien « 5432 »
        # qui était identique pour tout le monde).
        import hashlib as _hl

        _seed = int(
            _hl.sha256(f"BABIFIX-WALLET-CARD-{prov.pk}".encode()).hexdigest(), 16
        )
        _digits12 = f"{_seed % (10 ** 12):012d}"
        card_number = "5039" + _digits12  # 16 chiffres
        held_dispute = WalletService.disputed_hold_fcfa(prov)
        solde_num = float(prov.solde_fcfa or 0)
        available_num = max(0.0, solde_num - float(held_dispute))
        return {
            "solde_fcfa": solde_num,
            "disputed_hold_fcfa": float(held_dispute),
            "available_withdrawal_fcfa": available_num,
            "is_task_force_b2b": bool(getattr(prov, "is_task_force_b2b", False)),
            "b2b_payout_mode": getattr(prov, "b2b_payout_mode", "on_demand") or "on_demand",
            "b2b_last_weekly_payout_at": (
                prov.b2b_last_weekly_payout_at.isoformat()
                if getattr(prov, "b2b_last_weekly_payout_at", None)
                else None
            ),
            # Titulaire + numéro de carte (affichés sur la carte wallet).
            "prestataire_nom": prov.nom or "",
            "card_number": card_number,
            "card_last4": card_number[-4:],
            # Abonnement → la carte change de couleur/finition selon le tier.
            "premium_tier": (prov.premium_tier or "standard") if prov.is_premium else "standard",
            "is_premium": bool(prov.is_premium),
            "wallet_phone": prov.wallet_phone,
            "wallet_operator": prov.wallet_operator,
            "wallet_phone_2": prov.wallet_phone_2,
            "wallet_operator_2": prov.wallet_operator_2,
            "wallet_last_phone": prov.wallet_last_phone,
            "wallet_last_operator": prov.wallet_last_operator,
            "transactions": [
                {
                    "id": t.pk,
                    "type": t.tx_type,
                    "amount": float(t.amount_fcfa),
                    "status": t.status,
                    "reference": t.reference,
                    "description": t.description,
                    "operator": t.operator,
                    "phone": t.phone,
                    "created_at": t.created_at.isoformat(),
                }
                for t in txs
            ],
        }

    @staticmethod
    def get_platform_summary(days: int = 30) -> dict:
        """Résumé des revenus BABIFIX sur les N derniers jours."""
        from adminpanel.models import PlatformRevenue, WalletTransaction
        from django.db.models import Sum, Count

        threshold = timezone.now() - timezone.timedelta(days=days)

        rev_qs = PlatformRevenue.objects.filter(created_at__gte=threshold)
        total = rev_qs.aggregate(total=Sum("amount_fcfa"))["total"] or Decimal("0")
        by_source = list(
            rev_qs.values("source").annotate(total=Sum("amount_fcfa"), count=Count("id"))
        )

        # Retraits en attente
        pending_withdrawals = WalletTransaction.objects.filter(
            tx_type="debit", status="pending"
        ).aggregate(total=Sum("amount_fcfa"), count=Count("id"))

        return {
            "period_days": days,
            "total_revenue_fcfa": float(total),
            "by_source": [
                {"source": s["source"], "total": float(s["total"] or 0), "count": s["count"]}
                for s in by_source
            ],
            "pending_withdrawals_count": pending_withdrawals["count"] or 0,
            "pending_withdrawals_fcfa": float(pending_withdrawals["total"] or 0),
        }

    @staticmethod
    def run_weekly_task_force_payout(*, now=None, force: bool = False) -> dict:
        """Option B Task Force B2B : virement groupe hebdomadaire chaque vendredi 16h00.

        Idempotent sur la semaine ISO ('WEEKLY-<YYYY>-W<WW>-<provider_id>').
        Respecte le gel de litiges, le minimum de retrait et le plafond journalier.
        """
        from django.db.models import Q, Sum
        from adminpanel.models import Provider, WalletTransaction

        now = now or timezone.localtime(timezone.now())
        iso_year, iso_week, iso_weekday = now.isocalendar()
        if not force and iso_weekday != 5:
            return {"ok": True, "skipped": True, "reason": "not_friday", "weekday": iso_weekday}

        min_w, daily_cap, valid_operators = _get_withdrawal_limits()
        start_day = now.replace(hour=0, minute=0, second=0, microsecond=0)

        candidates = list(
            Provider.objects.filter(
                is_task_force_b2b=True,
                b2b_payout_mode="weekly_friday",
                statut=Provider.Status.VALID,
                is_deleted=False,
            )
            .values_list("pk", flat=True)
            .order_by("pk")
        )

        processed = []
        skipped = []
        for pid in candidates:
            week_ref = f"WEEKLY-{iso_year}-W{iso_week:02d}-{pid}"
            tx_id = None
            with transaction.atomic():
                prov = Provider.objects.select_for_update().get(pk=pid)
                if WalletTransaction.objects.filter(
                    provider=prov,
                    tx_type="debit",
                    status__in=["pending", "processing", "success"],
                ).filter(Q(reference__startswith=week_ref) | Q(description__contains=week_ref)).exists():
                    skipped.append({"provider_id": pid, "reason": "already_paid_this_week"})
                    continue

                raw_digits = "".join(ch for ch in (prov.wallet_phone or "") if ch.isdigit())
                if raw_digits.startswith("225") and len(raw_digits) == 13:
                    raw_digits = raw_digits[3:]
                if len(raw_digits) != 10:
                    skipped.append({"provider_id": pid, "reason": "missing_or_invalid_phone"})
                    continue

                op = (prov.wallet_operator or "wave").strip().lower()
                if op not in valid_operators:
                    op = "wave" if "wave" in valid_operators else next(iter(valid_operators))

                held = WalletService.disputed_hold_fcfa(prov)
                avail = max(Decimal("0"), Decimal(str(prov.solde_fcfa or 0)) - held)
                today_sum = WalletTransaction.objects.filter(
                    provider=prov,
                    tx_type="debit",
                    status__in=["pending", "processing", "success"],
                    created_at__gte=start_day,
                ).aggregate(t=Sum("amount_fcfa"))["t"] or Decimal("0")
                rem_cap = max(Decimal("0"), daily_cap - today_sum)
                amt = min(avail, rem_cap).quantize(Decimal("1"))

                if amt < min_w:
                    skipped.append({
                        "provider_id": pid,
                        "reason": "below_min_or_cap",
                        "available_fcfa": float(avail),
                    })
                    continue

                prov.solde_fcfa = Decimal(str(prov.solde_fcfa or 0)) - amt
                prov.b2b_last_weekly_payout_at = now
                prov.save(update_fields=["solde_fcfa", "b2b_last_weekly_payout_at"])
                tx = WalletTransaction.objects.create(
                    provider=prov,
                    tx_type="debit",
                    amount_fcfa=amt,
                    operator=op,
                    phone=raw_digits,
                    reference=week_ref[:100],
                    description=f"Virement groupe vendredi Task Force B2B (S{iso_week:02d}/{iso_year}) [{week_ref}]",
                    status="pending",
                )
                tx_id = tx.pk

            if tx_id is not None:
                res_po = WalletService.process_withdrawal(tx_id)
                processed.append({
                    "provider_id": pid,
                    "tx_id": tx_id,
                    "amount_fcfa": float(amt),
                    "payout_result": res_po,
                })

        return {
            "ok": True,
            "week": f"{iso_year}-W{iso_week:02d}",
            "processed_count": len(processed),
            "skipped_count": len(skipped),
            "processed": processed,
            "skipped": skipped,
        }


def _get_effective_commission_rate(provider) -> Decimal:
    """Commission effective réellement prélevée (fraction, ex. 0.12).

    SOURCE UNIQUE DE VÉRITÉ : délègue à ProviderSubscriptionService pour que la
    commission prélevée soit EXACTEMENT celle affichée dans le calculateur de
    rentabilité de l'app. Logique : taux catégorie (ou système) − remise
    dégressive par volume (missions/mois) − réduction premium. Plancher 5 %.
    """
    try:
        from adminpanel.services.provider_subscription_service import (
            ProviderSubscriptionService,
        )

        pct = ProviderSubscriptionService.calculate_effective_commission(provider)
        return (Decimal(str(pct)) / Decimal("100")).quantize(Decimal("0.0001"))
    except Exception:
        # Repli défensif : taux catégorie/système − réduction premium simple.
        base = _get_system_commission_rate()
        if provider.category_id:
            try:
                from adminpanel.models import CategoryCommission
                cc = CategoryCommission.objects.get(
                    category_id=provider.category_id, actif=True
                )
                base = Decimal(str(cc.commission_rate)) / Decimal("100")
            except Exception:
                pass
        now = timezone.now()
        prem_until = getattr(provider, "premium_until", None)
        grace_until = getattr(provider, "premium_grace_until", None)
        if prem_until and grace_until is None:
            grace_until = prem_until + timezone.timedelta(hours=48)
        in_valid_window = (not prem_until) or (prem_until >= now) or (grace_until and grace_until > now)
        is_active_prem = bool(getattr(provider, "is_premium", False) and in_valid_window)
        tier_now = (getattr(provider, "premium_tier", "") or "").lower() if is_active_prem else "standard"
        reduction = {"silver": 5, "gold": 10}.get(tier_now, 0)
        effective = base - Decimal(str(reduction)) / Decimal("100")
        return max(Decimal("0.05"), effective)
