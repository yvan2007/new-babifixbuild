"""EscrowService : orchestration paiement BABIFIX (Phase F).

Règle métier confirmée par le porteur du projet :

1. Quand le client accepte un devis, il DOIT verser un acompte avant que le
   prestataire ne démarre l'intervention.

2. Deux stratégies selon `Reservation.payment_type` :

   * **ESPECES (cash)** : l'acompte est exactement la **commission** de la
     plateforme (`Devis.commission_montant` = 18 % du sous-total). Ce
     montant est versé en Mobile Money via GeniusPay et constitue
     immédiatement un `PlatformRevenue` (c'est notre part finale). Le solde
     (82 %) sera donné en cash au prestataire en main à main à la fin du
     chantier. La plateforme n'a plus rien à libérer à la confirmation.

   * **MOBILE_MONEY** : l'acompte est le **total du devis** (`total_ttc`).
     L'argent reste en escrow (compte plateforme) jusqu'à la confirmation
     client. À la confirmation, on libère `net_prestataire` (82 %) dans le
     wallet du prestataire et on enregistre `commission_montant` (18 %) en
     PlatformRevenue.

3. **AUCUN fonds ne quitte la plateforme avant `client_confirme_prestation_at`.**
   En particulier le wallet prestataire n'est jamais crédité au moment du
   paiement initial : uniquement à `release_funds()`.

4. Idempotence : `release_funds` est sûr d'être appelé plusieurs fois (il
   regarde `funds_released_at`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# B12 : Montant minimum acceptable en Mobile Money (limite GeniusPay 200 XOF).
# Si la commission cash devait être < ce seuil, on prélève ce minimum à la
# place ; le surplus (différence entre minimum et commission réelle) est
# tracé via `EscrowQuote.cash_minimum_surplus` puis reversé au prestataire
# à la confirmation pour qu'aucune partie ne soit lésée.
MIN_ONLINE_PAYMENT_XOF = Decimal("500")

# Mobile Money : part payée en acompte à la réservation (le reste = solde
# payé en ligne à la fin, avant la confirmation des travaux).
MOBILE_DEPOSIT_RATE = Decimal("0.30")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _notify_provider_funds_received(reservation, net_amount: float) -> None:
    """Prévient le prestataire que son argent est arrivé : push + e-mail.

    Le push passe par `_schedule` qui brande automatiquement « BABIFIX PRO »
    et ne cible que l'app prestataire.
    """
    if not getattr(reservation, "prestataire_user_id", None) or net_amount <= 0:
        return
    montant_txt = f"{net_amount:,.0f}".replace(",", " ")

    # 1) Push notification (app prestataire)
    try:
        from adminpanel.push_dispatch import _schedule
        _schedule(
            [reservation.prestataire_user_id],
            "Argent reçu",
            f"{montant_txt} FCFA crédités sur votre wallet pour {reservation.reference}.",
            {"type": "wallet.credited", "reference": reservation.reference},
        )
    except Exception:
        logger.warning("notif push presta (funds) échouée %s", reservation.reference, exc_info=True)

    # 2) E-mail de confirmation de versement (expéditeur « BABIFIX »)
    try:
        from django.contrib.auth.models import User
        from ..views_extra import send_babifix_email_html

        presta = User.objects.filter(pk=reservation.prestataire_user_id).first()
        if not (presta and presta.email):
            return
        nom = presta.get_full_name() or presta.username
        html = f"""
        <div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;border:1px solid #E2E8F0;border-radius:12px;overflow:hidden;background:#FFFFFF">
          <div style="background:#0B1B34;padding:20px 24px;border-bottom:3px solid #0E3B2E">
            <h2 style="color:#FFFFFF;margin:0;font-size:18px">BABIFIX PRO : Versement recu</h2>
          </div>
          <div style="padding:24px;color:#0F172A">
            <p>Bonjour <strong>{nom}</strong>,</p>
            <p>Bonne nouvelle : <strong>{montant_txt} FCFA</strong> (net apres commission) viennent d etre credites sur votre wallet BABIFIX pour la prestation <strong>{reservation.reference}</strong>.</p>
            <p>Vous pouvez demander un retrait depuis l application <strong>BABIFIX PRO</strong> (Mon Wallet).</p>
            <p style="color:#64748B;font-size:13px;margin-top:18px">Merci de votre confiance.<br>L equipe BABIFIX Cote d Ivoire</p>
          </div>
        </div>
        """
        send_babifix_email_html(
            to_email=presta.email,
            subject=f"BABIFIX : Versement reçu ({montant_txt} FCFA)",
            html_content=html,
        )
    except Exception:
        logger.warning("e-mail presta (funds) échoué %s", reservation.reference, exc_info=True)


def _latest_devis(reservation):
    """Devis ACCEPTE le plus récent, sinon ENVOYE, sinon None."""
    from adminpanel.models import Devis

    qs = Devis.objects.filter(reservation=reservation).order_by("-created_at")
    accepted = qs.filter(statut=Devis.Statut.ACCEPTE).first()
    if accepted:
        return accepted
    return qs.filter(statut=Devis.Statut.ENVOYE).first()


def _compute_devis_bases(reservation, devis) -> dict:
    """Calcule les assiettes exactes du devis scinde (Ligne A 0% / Ligne B commissionnee).

    Regle d'or :
      - Ligne A (FOURNITURE) : 0 % commission, 0 % frais garantie.
      - Ligne B (MAIN_OEUVRE / DEPLACEMENT / AUTRE) : seule base de la commission BABIFIX.
    """
    from decimal import ROUND_HALF_UP
    from adminpanel.models import LigneDevis, PlatformConfig

    lignes = list(devis.lignes.all()) if getattr(devis, "pk", None) else []
    if lignes:
        fourn_brut = sum(
            (l.total for l in lignes if l.type_ligne == LigneDevis.TypeLigne.FOURNITURE),
            Decimal("0"),
        )
        mo_brut = sum(
            (l.total for l in lignes if l.type_ligne != LigneDevis.TypeLigne.FOURNITURE),
            Decimal("0"),
        )
        remise_total = max(Decimal("0"), min(Decimal(str(devis.remise or 0)), fourn_brut + mo_brut))
        remise_mo = min(remise_total, mo_brut)
        remise_fourn = max(Decimal("0"), remise_total - remise_mo)
        fourn = max(Decimal("0"), fourn_brut - remise_fourn)
        mo = max(Decimal("0"), mo_brut - remise_mo)
    else:
        fourn = Decimal(str(getattr(devis, "total_fournitures", 0) or 0))
        mo = Decimal(str(getattr(devis, "total_main_oeuvre", 0) or 0))
        if fourn == 0 and mo == 0:
            # Retrocompatibilite fixtures tests sans LigneDevis
            mo = Decimal(str(getattr(devis, "total_ttc", 0) or 0))

    caution_restante = (
        Decimal(str(getattr(reservation, "caution_montant", 0) or 0))
        if getattr(reservation, "caution_deduite", False)
        else Decimal("0")
    )
    if caution_restante > 0:
        caution_sur_mo = min(caution_restante, mo)
        mo = max(Decimal("0"), mo - caution_sur_mo)
        caution_sur_fourn = max(Decimal("0"), caution_restante - caution_sur_mo)
        fourn = max(Decimal("0"), fourn - caution_sur_fourn)

    try:
        total_rate = Decimal(str(getattr(devis, "commission_rate", 18) or 18)) / Decimal("100")
    except Exception:
        total_rate = Decimal("0.18")
    if total_rate < 0:
        total_rate = Decimal("0")

    try:
        cfg = PlatformConfig.get_solo()
        garantie_cfg_pct = Decimal(str(getattr(cfg, "frais_garantie_client_pct", 6) or 6)) / Decimal("100")
    except Exception:
        garantie_cfg_pct = Decimal("0.06")

    garantie_pct = min(total_rate, garantie_cfg_pct)
    pro_pct = max(Decimal("0"), total_rate - garantie_pct)

    commission_pro = (mo * pro_pct).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    frais_garantie = (mo * garantie_pct).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    commission_totale = commission_pro + frais_garantie

    fourn_mode = getattr(devis, "fournitures_mode", "SEQUESTRE") or "SEQUESTRE"
    quincaillerie_montant = fourn if fourn_mode == "QUINCAILLERIE" else Decimal("0")
    fourn_artisan = Decimal("0") if fourn_mode == "QUINCAILLERIE" else fourn

    net_presta = max(Decimal("0"), (mo - commission_pro) + fourn_artisan)
    total_client_brut = fourn + mo + frais_garantie

    return {
        "fournitures": fourn.quantize(Decimal("1")),
        "main_oeuvre": mo.quantize(Decimal("1")),
        "commission_pro": commission_pro,
        "frais_garantie_client": frais_garantie,
        "frais_garantie_pct": int((garantie_pct * Decimal("100")).quantize(Decimal("1"))),
        "commission_pro_pct": int((pro_pct * Decimal("100")).quantize(Decimal("1"))),
        "commission_totale": commission_totale,
        "net_prestataire": net_presta.quantize(Decimal("1")),
        "quincaillerie_montant": quincaillerie_montant.quantize(Decimal("1")),
        "fournitures_mode": fourn_mode,
        "total_client_brut": total_client_brut.quantize(Decimal("1")),
    }


def _reste_apres_caution(reservation, devis) -> Decimal:
    """Total brut du par le client apres deduction de la caution (fournitures + MO + frais garantie client)."""
    bases = _compute_devis_bases(reservation, devis)
    return bases["total_client_brut"]


def _reconciled_commission_net(reservation, devis):
    """Retourne (reste_client_brut, commission_totale_babifix, net_prestataire)."""
    bases = _compute_devis_bases(reservation, devis)
    return bases["total_client_brut"], bases["commission_totale"], bases["net_prestataire"]


def _total_client_du(reservation, devis) -> Decimal:
    """Total réellement dû par le CLIENT via l'escrow = reservation.montant.

    `reservation.montant` est fixé à l'ACCEPTATION du devis et vaut déjà
    total_ttc − caution/transport éventuel (réglé à part, à la visite) −
    remise fidélité éventuelle (absorbée par BABIFIX). C'est la SEULE source
    de vérité pour ce que le client doit encore régler via l'escrow.

    BUG CORRIGÉ : cette fonction ne soustrayait QUE la remise fidélité du
    total brut du devis, en ignorant complètement la caution déjà versée.
    Résultat concret : un client ayant déjà payé 3 000 F de caution sur un
    devis de 5 000 F se voyait redemander une commission ET un reste calculés
    sur les 5 000 F complets (comme si rien n'avait encore été payé), au lieu
    des 2 000 F réellement dus. Le reçu (déjà corrigé) affichait le bon
    montant, mais l'écran de PAIEMENT (ce service) affichait l'ancien, faux :
    d'où les deux montants contradictoires vus par le client.
    """
    from adminpanel.models import Devis
    # Tant que le devis n'est pas encore ACCEPTE, reservation.montant peut
    # contenir une estimation pre-devis obsolete : on calcule depuis le devis.
    if getattr(devis, "statut", None) == Devis.Statut.ACCEPTE:
        reste = Decimal(str(getattr(reservation, "montant", 0) or 0))
        if reste > 0:
            return reste
    reste_avant_remise = _reste_apres_caution(reservation, devis)
    remise = Decimal(str(getattr(reservation, "remise_fidelite", 0) or 0))
    reste = reste_avant_remise - remise
    return reste if reste > 0 else Decimal("0")


# NB : l'absorption de la remise fidélité par BABIFIX (commission nette
# de revenu = commission brute − remise) est déjà actée par une écriture
# PlatformRevenue négative séparée dans `release_funds` (le presta, lui,
# touche toujours `net` inchangé, calculé sans la remise via
# `_reconciled_commission_net` ci-dessus).


@dataclass
class EscrowQuote:
    """Ce que le client doit verser maintenant pour démarrer l'intervention."""

    strategy: str  # "CASH_COMMISSION_ONLY" | "MOBILE_FULL"
    amount_due: Decimal  # montant à payer EN LIGNE (XOF entier)
    commission_montant: Decimal  # commission plateforme
    net_prestataire: Decimal  # ce que touchera le presta
    total_devis: Decimal  # total devis (référence affichage)
    cash_remainder: Decimal  # solde à payer cash au presta (0 si mobile)
    devis_id: Optional[int]
    devis_reference: str
    # B12 : Surplus prélevé en plus de la commission cash pour respecter
    # MIN_ONLINE_PAYMENT_XOF. Sera reversé au prestataire à la confirmation.
    cash_minimum_surplus: Decimal = Decimal("0")
    commission_rate: int = 18
    total_fournitures: Decimal = Decimal("0")
    total_main_oeuvre: Decimal = Decimal("0")
    commission_pro_montant: Decimal = Decimal("0")
    frais_garantie_client_montant: Decimal = Decimal("0")
    commission_part_pro_pct: int = 12
    frais_garantie_client_pct: int = 6
    quincaillerie_montant: Decimal = Decimal("0")
    fournitures_mode: str = "SEQUESTRE"


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------
class EscrowService:
    """Orchestration paiement initial + libération à la confirmation."""

    # ---------- Calcul du montant à payer ----------------------------------
    @staticmethod
    def quote(reservation) -> EscrowQuote:
        """Calcule l'acompte requis selon la stratégie de la réservation."""
        from adminpanel.models import Reservation

        devis = _latest_devis(reservation)
        if devis is None:
            return EscrowQuote(
                strategy="UNKNOWN",
                amount_due=Decimal("0"),
                commission_montant=Decimal("0"),
                net_prestataire=Decimal("0"),
                total_devis=Decimal("0"),
                cash_remainder=Decimal("0"),
                devis_id=None,
                devis_reference="",
            )

        bases = _compute_devis_bases(reservation, devis)
        total = Decimal(str(devis.total_ttc or 0))
        if total == 0 and bases["total_client_brut"] > 0:
            total = bases["total_client_brut"]
        commission = bases["commission_totale"]
        net = bases["net_prestataire"]
        fourn_val = bases["fournitures"]
        mo_val = bases["main_oeuvre"]
        comm_pro_val = bases["commission_pro"]

        cash_minimum_surplus = Decimal("0")
        if reservation.payment_type == Reservation.PaymentType.ESPECES:
            strategy = "CASH_COMMISSION_ONLY"
            remise_fid = Decimal(str(getattr(reservation, "remise_fidelite", 0) or 0))
            # Ligne A (pieces detachees) toujours reglee en ligne/sequestre (l'artisan ne manipule
            # jamais d'especes pour acheter du materiel) + commission BABIFIX sur main d'oeuvre.
            comm_due_online = max(Decimal("0"), commission - remise_fid)
            amount_due = fourn_val + comm_due_online
            if amount_due > 0 and amount_due < MIN_ONLINE_PAYMENT_XOF:
                cash_minimum_surplus = MIN_ONLINE_PAYMENT_XOF - amount_due
                amount_due = MIN_ONLINE_PAYMENT_XOF
            mo_net_cash = max(Decimal("0"), mo_val - comm_pro_val)
            cash_remainder = max(Decimal("0"), mo_net_cash - cash_minimum_surplus)
        else:
            montant_verse = Decimal(str(reservation.montant_verse or 0))
            total_client = _total_client_du(reservation, devis)
            if not reservation.acompte_valide:
                strategy = "MOBILE_DEPOSIT"  # phase 1 : acompte
                amount_due = (total_client * MOBILE_DEPOSIT_RATE).quantize(Decimal("1"))
            else:
                strategy = "MOBILE_REMAINDER"  # phase 2 : solde restant
                amount_due = total_client - montant_verse
            if amount_due < 0:
                amount_due = Decimal("0")
            if amount_due > 0 and amount_due < MIN_ONLINE_PAYMENT_XOF:
                amount_due = MIN_ONLINE_PAYMENT_XOF
                if amount_due > total_client:
                    amount_due = total_client
            cash_remainder = Decimal("0")

        return EscrowQuote(
            strategy=strategy,
            amount_due=amount_due.quantize(Decimal("1")),
            commission_montant=commission,
            net_prestataire=net,
            total_devis=total,
            cash_remainder=cash_remainder.quantize(Decimal("1")),
            devis_id=devis.id,
            devis_reference=devis.reference,
            cash_minimum_surplus=cash_minimum_surplus.quantize(Decimal("1")),
            commission_rate=int(devis.commission_rate or 18),
            total_fournitures=fourn_val,
            total_main_oeuvre=mo_val,
            commission_pro_montant=comm_pro_val,
            frais_garantie_client_montant=bases["frais_garantie_client"],
            commission_part_pro_pct=bases["commission_pro_pct"],
            frais_garantie_client_pct=bases["frais_garantie_pct"],
            quincaillerie_montant=bases["quincaillerie_montant"],
            fournitures_mode=bases["fournitures_mode"],
        )

    # ---------- Hook webhook GeniusPay -------------------------------------
    @staticmethod
    @transaction.atomic
    def mark_escrow_received(payment) -> dict:
        """Appelé par le webhook GeniusPay quand un paiement est validé.

        Ne crédite JAMAIS le wallet du prestataire.

        - Cash (acompte = commission) : enregistre directement en
          `PlatformRevenue` (c'est notre part finale) et marque
          `commission_collected_at`.
        - Mobile (paiement total) : marque l'acompte comme reçu en escrow,
          met à jour `montant_verse` et `acompte_valide`. Aucune écriture
          dans `PlatformRevenue` ni dans le wallet presta : on attendra la
          confirmation client (`release_funds`).
        """
        from adminpanel.models import PlatformRevenue, Reservation

        reservation = getattr(payment, "reservation", None)
        if not reservation:
            logger.warning(
                "mark_escrow_received: payment %s has no reservation", payment.pk
            )
            return {"error": "no_reservation"}

        gross = Decimal(str(payment.montant or 0))
        if gross <= 0:
            return {"error": "amount_zero"}

        reservation.montant_verse = (reservation.montant_verse or Decimal("0")) + gross
        reservation.acompte_valide = True
        if not reservation.cash_client_declared_at:
            reservation.cash_client_declared_at = timezone.now()
        # Met à jour le reste dû (utile au flux Mobile 30 %/70 % : après
        # l'acompte il reste 70 % à payer en ligne avant la confirmation).
        _devis_total = _latest_devis(reservation)
        _total_due = (
            _total_client_du(reservation, _devis_total)
            if _devis_total
            else reservation.montant_verse
        )
        reservation.montant_restant = max(Decimal("0"), _total_due - reservation.montant_verse)
        update_fields = [
            "montant_verse",
            "acompte_valide",
            "cash_client_declared_at",
            "montant_restant",
        ]

        if reservation.payment_type == Reservation.PaymentType.ESPECES:
            # La commission reste bloquée en escrow jusqu'à la confirmation
            # client + cash handover complet. On ne crée PAS PlatformRevenue
            # ici : ce sera fait dans release_funds.
            devis = _latest_devis(reservation)
            commission_due = (
                _reconciled_commission_net(reservation, devis)[1] if devis else gross
            )
            if commission_due > gross:
                commission_due = gross
            # On conserve le montant de la commission pour release_funds
            reservation.cash_flow_status = Reservation.CashFlowStatus.PENDING_ADMIN
            update_fields.append("cash_flow_status")
            surplus = gross - commission_due
            if surplus > 0:
                logger.info(
                    "EscrowService: surplus cash %s FCFA mis en escrow pour %s",
                    surplus,
                    reservation.reference,
                )
            logger.info(
                "EscrowService: commission cash %s FCFA bloquée en escrow pour %s "
                "(libérée à la confirmation client)",
                commission_due,
                reservation.reference,
            )
        else:
            # Mobile : tout est en escrow plateforme, rien n'est encore acquis.
            reservation.cash_flow_status = Reservation.CashFlowStatus.PENDING_ADMIN
            update_fields.append("cash_flow_status")
            logger.info(
                "EscrowService: escrow mobile %s FCFA bloqué pour %s",
                gross,
                reservation.reference,
            )

        reservation.save(update_fields=update_fields)

        # Bon de commande quincaillerie + code de retrait immediat a ESCROW_FUNDED
        hardware_order = EscrowService.ensure_hardware_pickup_order(reservation, _devis_total)

        # Notif temps réel
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer

            layer = get_channel_layer()
            if layer:
                async_to_sync(layer.group_send)(
                    f"reservation_{reservation.pk}",
                    {
                        "type": "reservation_event",
                        "event_type": "escrow.received",
                        "payload": {
                            "reference": reservation.reference,
                            "montant_verse": float(reservation.montant_verse),
                            "payment_type": reservation.payment_type,
                            "pickup_code": hardware_order.pickup_code if hardware_order else "",
                        },
                    },
                )
        except Exception as exc:
            logger.debug("WS escrow.received skipped: %s", exc)

        return {
            "ok": True,
            "strategy": (
                "CASH_COMMISSION_ONLY"
                if reservation.payment_type == Reservation.PaymentType.ESPECES
                else "MOBILE_FULL"
            ),
            "montant_verse": float(reservation.montant_verse),
            "pickup_code": hardware_order.pickup_code if hardware_order else "",
            "bon_commande_ref": hardware_order.bon_commande_ref if hardware_order else "",
        }

    # ---------- Bon de commande & Code retrait Quincaillerie ---------------
    @staticmethod
    @transaction.atomic
    def ensure_hardware_pickup_order(reservation, devis=None):
        """Emet le bon de commande numerique + code retrait unique des ESCROW_FUNDED."""
        import secrets
        from adminpanel.models import HardwareDisbursement

        if devis is None:
            devis = _latest_devis(reservation)
        if devis is None or not getattr(devis, "hardware_partner_id", None):
            return None
        bases = _compute_devis_bases(reservation, devis)
        if bases["fournitures_mode"] != "QUINCAILLERIE" or bases["quincaillerie_montant"] <= 0:
            return None

        existing = HardwareDisbursement.objects.filter(
            reservation=reservation, devis=devis
        ).first()
        if existing:
            if not existing.pickup_code or not existing.bon_commande_ref:
                existing.bon_commande_ref = existing.bon_commande_ref or f"BC-{reservation.reference}-{devis.pk}"
                existing.pickup_code = existing.pickup_code or f"BFX-{secrets.token_hex(3).upper()}"
                existing.save(update_fields=["bon_commande_ref", "pickup_code"])
            return existing

        lignes_a = []
        try:
            for li in devis.lignes.all():
                cat = getattr(li, "categorie", "") or ""
                if "fourniture" in cat.lower() or "piece" in cat.lower() or cat == "FOURNITURES":
                    lignes_a.append({
                        "designation": li.description,
                        "quantite": li.quantite,
                        "prix_unitaire": float(li.prix_unitaire),
                        "total": float(li.total),
                    })
        except Exception:
            lignes_a = []

        partner = devis.hardware_partner
        disb = HardwareDisbursement.objects.create(
            partner=partner,
            reservation=reservation,
            devis=devis,
            amount_fcfa=bases["quincaillerie_montant"],
            bon_commande_ref=f"BC-{reservation.reference}-{devis.pk}"[:40],
            pickup_code=f"BFX-{secrets.token_hex(3).upper()}",
            facture_url=getattr(devis, "fournitures_facture_url", "") or "",
            statut=HardwareDisbursement.Statut.READY_PICKUP,
            bon_commande_payload={
                "partner_nom": getattr(partner, "nom", ""),
                "partner_commune": getattr(partner, "commune", ""),
                "partner_adresse": getattr(partner, "adresse", ""),
                "artisan_nom": reservation.prestataire or "",
                "items_ligne_a": lignes_a,
                "montant_fcfa": float(bases["quincaillerie_montant"]),
            },
        )
        return disb

    @staticmethod
    @transaction.atomic
    def verify_hardware_pickup(pickup_code: str, partner_id: int | None = None) -> dict:
        """Valide le retrait materiel en quincaillerie (usage unique) et libere pour virement direct."""
        from adminpanel.models import HardwareDisbursement

        code = (pickup_code or "").strip().upper()
        if not code:
            return {"error": "pickup_code_required"}
        qs = HardwareDisbursement.objects.select_for_update().filter(pickup_code__iexact=code)
        if partner_id:
            qs = qs.filter(partner_id=partner_id)
        disb = qs.first()
        if not disb:
            return {"error": "pickup_code_not_found"}
        if disb.statut == HardwareDisbursement.Statut.CANCELLED:
            return {"error": "pickup_cancelled"}
        if disb.pickup_verified_at:
            return {
                "ok": True,
                "already_picked_up": True,
                "disbursement_id": disb.pk,
                "statut": disb.statut,
                "pickup_verified_at": disb.pickup_verified_at.isoformat(),
            }
        disb.pickup_verified_at = timezone.now()
        if disb.statut == HardwareDisbursement.Statut.READY_PICKUP:
            disb.statut = HardwareDisbursement.Statut.PENDING
        disb.save(update_fields=["pickup_verified_at", "statut"])
        return {
            "ok": True,
            "disbursement_id": disb.pk,
            "bon_commande_ref": disb.bon_commande_ref,
            "amount_fcfa": float(disb.amount_fcfa),
            "statut": disb.statut,
            "pickup_verified_at": disb.pickup_verified_at.isoformat(),
        }

    # ---------- Libération à la confirmation client ------------------------
    @staticmethod
    @transaction.atomic
    def release_funds(reservation) -> dict:
        """Libère les fonds après confirmation client.

        Idempotent : si `funds_released_at` est déjà set, retourne
        immédiatement.

        - Mobile : crédite le wallet presta de `net_prestataire`, enregistre
          la commission en `PlatformRevenue`.
        - Cash : rien à libérer (commission déjà encaissée, solde déjà payé
          main à main). On marque juste `funds_released_at`.
        """
        from adminpanel.models import (
            PlatformRevenue,
            Provider,
            Reservation,
            WalletTransaction,
        )

        if getattr(reservation, "funds_released_at", None):
            return {"ok": True, "already_released": True}

        # SÉCURITÉ ARGENT : un litige ouvert GÈLE le versement. Les fonds ne
        # bougent qu'après résolution admin (resolve_dispute) qui lève le flag.
        if getattr(reservation, "dispute_ouverte", False):
            logger.info(
                "release_funds: litige ouvert pour %s : versement gelé",
                reservation.reference,
            )
            return {"error": "dispute_open", "held": True}

        if not reservation.client_confirme_prestation_at:
            return {"error": "client_not_confirmed"}

        devis = _latest_devis(reservation)
        if devis is None:
            logger.warning(
                "release_funds: aucune devis pour %s : abort",
                reservation.reference,
            )
            return {"error": "no_devis"}

        # RECONCILIÉ : commission et net calculés sur le reste réellement dû
        # (net de la caution). Point le plus critique : c'est CE net qui est
        # réellement versé au wallet du prestataire ci-dessous.
        bases_rel = _compute_devis_bases(reservation, devis)
        commission = bases_rel["commission_totale"]
        net = bases_rel["net_prestataire"]
        mo_assiette = bases_rel["main_oeuvre"]
        fourn_assiette = bases_rel["fournitures"]

        def _fiscal_split(comm_amount: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
            """TVA 18 % exclusivement sur la commission BABIFIX + dotation reserve 2 %."""
            from adminpanel.models import PlatformConfig
            try:
                cfg = PlatformConfig.get_solo()
                tva_pct = Decimal(str(getattr(cfg, "tva_commission_pct", 18) or 18))
                res_pct = Decimal(str(getattr(cfg, "guarantee_reserve_pct", 2) or 2))
            except Exception:
                tva_pct, res_pct = Decimal("18"), Decimal("2")
            if comm_amount <= 0:
                return Decimal("0"), tva_pct, Decimal("0"), Decimal("0")
            ht = (comm_amount / (Decimal("1") + (tva_pct / Decimal("100")))).quantize(Decimal("1"))
            tva = comm_amount - ht
            res_2 = min(comm_amount, (mo_assiette * res_pct / Decimal("100")).quantize(Decimal("1"))) if mo_assiette > 0 else Decimal("0")
            return ht, tva_pct, tva, res_2

        def _record_revenue_and_reserve(comm_amount: Decimal, desc: str) -> None:
            from adminpanel.models import GuaranteeReserveEntry
            ht, tva_pct, tva_val, reserve_val = _fiscal_split(comm_amount)
            rev = PlatformRevenue.objects.create(
                amount_fcfa=comm_amount,
                commission_ht_fcfa=ht,
                tva_taux=tva_pct,
                tva_collectee_fcfa=tva_val,
                reserve_garantie_fcfa=reserve_val,
                source=PlatformRevenue.Source.COMMISSION,
                reference=reservation.reference,
                description=desc,
            )
            if reserve_val > 0 and not GuaranteeReserveEntry.objects.filter(
                reference=reservation.reference, entry_type=GuaranteeReserveEntry.EntryType.CREDIT
            ).exists():
                GuaranteeReserveEntry.objects.create(
                    entry_type=GuaranteeReserveEntry.EntryType.CREDIT,
                    amount_fcfa=reserve_val,
                    reservation=reservation,
                    platform_revenue=rev,
                    reference=reservation.reference,
                    note=f"Dotation fonds de garantie 2% ({reservation.reference})",
                )

        result = {
            "ok": True,
            "released_to_provider": 0.0,
            "platform_revenue": 0.0,
            "strategy": (
                "CASH_COMMISSION_ONLY"
                if reservation.payment_type == Reservation.PaymentType.ESPECES
                else "MOBILE_FULL"
            ),
        }

        if reservation.payment_type == Reservation.PaymentType.ESPECES:
            # La commission et les fournitures eventuelles etaient bloquees en escrow depuis l'acompte.
            montant_verse = Decimal(str(reservation.montant_verse or 0))
            verse_hors_fourn = max(Decimal("0"), montant_verse - fourn_assiette)
            commission_due = commission if verse_hors_fourn >= commission else verse_hors_fourn
            _record_revenue_and_reserve(
                commission_due,
                f"Commission liberee a la confirmation : {reservation.reference}",
            )
            result["platform_revenue"] = float(commission_due)
            # B12 : Surplus éventuel (devis très petit) reversé au presta
            surplus = verse_hors_fourn - commission_due
            # Si fournitures non versees en quincaillerie directe et payees en ligne, liberer au presta
            fourn_a_reverser = fourn_assiette if (fourn_assiette > 0 and bases_rel["fournitures_mode"] != "QUINCAILLERIE" and montant_verse >= fourn_assiette) else Decimal("0")
            total_credit_cash = surplus + fourn_a_reverser
            if total_credit_cash > 0:
                if getattr(reservation, "team_mode", "solo") == "escouade" and reservation.squad_members.exists():
                    from adminpanel.services.team_squad_service import distribute_squad_earnings

                    squad_payouts = distribute_squad_earnings(
                        reservation,
                        total_credit_cash.quantize(Decimal("1")),
                        commission_due,
                        tx_description_prefix="Surplus/Fournitures sequestre cash escouade",
                    )
                    result["released_to_provider"] = float(total_credit_cash)
                    result["squad_payouts"] = squad_payouts
                else:
                    provider = reservation.assigned_provider
                    if not provider and reservation.prestataire_user_id:
                        provider = Provider.objects.filter(
                            user_id=reservation.prestataire_user_id
                        ).first()
                    if provider:
                        prov = Provider.objects.select_for_update().get(pk=provider.pk)
                        prov.solde_fcfa = (
                            prov.solde_fcfa or Decimal("0")
                        ) + total_credit_cash.quantize(Decimal("1"))
                        prov.save(update_fields=["solde_fcfa"])
                        WalletTransaction.objects.create(
                            provider=prov,
                            tx_type="credit",
                            amount_fcfa=total_credit_cash.quantize(Decimal("1")),
                            reference=reservation.reference,
                            description=(
                                f"Surplus/Fournitures sequestre cash reverse : {reservation.reference}"
                            ),
                            status="success",
                        )
                        result["released_to_provider"] = float(total_credit_cash)
                        logger.info(
                            "EscrowService.release_funds: cash %s : surplus %s "
                            "reversé au presta",
                            reservation.reference,
                            surplus,
                        )
                    else:
                        logger.warning(
                            "release_funds cash surplus: provider introuvable pour %s",
                            reservation.reference,
                        )
            else:
                logger.info(
                    "EscrowService.release_funds: cash %s : commission %s "
                    "reconnue, net déjà en main à main.",
                    reservation.reference,
                    commission_due,
                )
        else:
            # Mobile : la plateforme libère le net vers le wallet presta et
            # acte la commission en PlatformRevenue.
            # Sécurité argent : ne rien libérer tant que le TOTAL dû par le client
            # (acompte 30 % + solde 70 %, MOINS la remise fidélité absorbée par
            # BABIFIX) n'a pas été encaissé en escrow.
            total_due = _total_client_du(reservation, devis)
            montant_verse = Decimal(str(reservation.montant_verse or 0))
            if montant_verse + Decimal("1") < total_due:  # tolérance arrondi 1 XOF
                logger.info(
                    "release_funds: solde non payé pour %s (versé %s / %s) : gelé",
                    reservation.reference, montant_verse, total_due,
                )
                return {"error": "remainder_not_paid", "held": True}
            is_squad = getattr(reservation, "team_mode", "solo") == "escouade" and reservation.squad_members.exists()
            provider = reservation.assigned_provider
            if not provider and reservation.prestataire_user_id:
                provider = Provider.objects.filter(
                    user_id=reservation.prestataire_user_id
                ).first()
            if not provider and is_squad:
                first_m = reservation.squad_members.select_related("provider").first()
                provider = first_m.provider if first_m else None
            if not provider:
                logger.warning(
                    "release_funds: aucun provider pour %s", reservation.reference
                )
                return {"error": "no_provider"}

            _gross = (net or Decimal("0")) + (commission or Decimal("0"))
            _pct = int(round((commission / _gross) * 100)) if _gross else 18

            if is_squad:
                from adminpanel.services.team_squad_service import distribute_squad_earnings

                squad_payouts = distribute_squad_earnings(
                    reservation,
                    net,
                    commission,
                    tx_description_prefix=f"Libération escrow escouade (commission {_pct} %)",
                )
                prov = Provider.objects.select_for_update().get(pk=provider.pk)
                result["squad_payouts"] = squad_payouts
            else:
                prov = Provider.objects.select_for_update().get(pk=provider.pk)
                prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + net
                prov.save(update_fields=["solde_fcfa"])

                WalletTransaction.objects.create(
                    provider=prov,
                    tx_type="credit",
                    amount_fcfa=net,
                    reference=reservation.reference,
                    description=(
                        f"Libération escrow : {reservation.reference} "
                        f"(net après commission {_pct} %)"
                    ),
                    status="success",
                )
            WalletTransaction.objects.create(
                provider=prov,
                tx_type="commission",
                amount_fcfa=commission,
                reference=reservation.reference,
                description=(
                    f"Commission BABIFIX {_pct} % prélevée : {reservation.reference}"
                ),
                status="success",
            )
            _record_revenue_and_reserve(
                commission,
                f"Commission {_pct} % libérée à la confirmation : {reservation.reference}",
            )

            # Fidélité : BABIFIX ABSORBE la remise offerte au client → écriture
            # NÉGATIVE qui vient réduire son revenu (le presta a touché son net
            # plein). Revenu net BABIFIX = commission − remise.
            _remise_fid = Decimal(str(reservation.remise_fidelite or 0))
            if _remise_fid > 0:
                PlatformRevenue.objects.create(
                    amount_fcfa=(-_remise_fid),
                    source=PlatformRevenue.Source.COMMISSION,
                    reference=reservation.reference,
                    description=(
                        f"Remise fidélité offerte au client : {reservation.reference}"
                    ),
                )

            result["released_to_provider"] = float(net)
            result["platform_revenue"] = float(commission - (reservation.remise_fidelite or 0))
            result["provider_balance"] = float(prov.solde_fcfa)

            # Notif temps réel
            try:
                from asgiref.sync import async_to_sync
                from channels.layers import get_channel_layer

                layer = get_channel_layer()
                if layer:
                    async_to_sync(layer.group_send)(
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
                logger.debug("WS wallet.credited skipped: %s", exc)

        # Quincaillerie partenaire : tracer versement direct (0 % commission) si mode QUINCAILLERIE
        if bases_rel["fournitures_mode"] == "QUINCAILLERIE" and bases_rel["quincaillerie_montant"] > 0 and getattr(devis, "hardware_partner_id", None):
            try:
                from adminpanel.models import HardwareDisbursement
                disb = HardwareDisbursement.objects.filter(reservation=reservation, devis=devis).first()
                if disb is None:
                    disb = EscrowService.ensure_hardware_pickup_order(reservation, devis)
                if disb and disb.statut == HardwareDisbursement.Statut.READY_PICKUP:
                    disb.statut = HardwareDisbursement.Statut.PENDING
                    disb.save(update_fields=["statut"])
                if disb:
                    from adminpanel.services.lot2b_monetisation_service import compute_hardware_rebate
                    compute_hardware_rebate(disb)
            except Exception:
                logger.warning("HardwareDisbursement creation failed %s", reservation.reference, exc_info=True)

        # Garantie reprise gratuite 7-14j (conditionnee au scan QR arrivee & non hors plateforme)
        from datetime import timedelta
        from adminpanel.models import PlatformConfig
        cfg_prob = PlatformConfig.get_solo()
        update_rel_fields = ["funds_released_at", "solde_valide", "cash_flow_status"]
        if getattr(reservation, "arrival_qr_verified", False):
            cat_slug = ""
            if reservation.assigned_provider_id and getattr(reservation.assigned_provider, "category_id", None):
                cat_slug = (reservation.assigned_provider.category.nom or "").lower()
            g_days = 14 if any(k in cat_slug for k in ("clim", "plomb", "electr", "froid")) else 7
            reservation.garantie_active = True
            reservation.garantie_jours = g_days
            reservation.garantie_expire_at = timezone.now() + timedelta(days=g_days)
            reservation.garantie_annulee_motif = ""
            update_rel_fields.extend(["garantie_active", "garantie_jours", "garantie_expire_at", "garantie_annulee_motif"])
        else:
            reservation.garantie_active = False
            if not reservation.garantie_annulee_motif:
                reservation.garantie_annulee_motif = "Protocole anti-apprenti : QR d'arrivee non scanne sur place."
            update_rel_fields.extend(["garantie_active", "garantie_annulee_motif"])

        reservation.funds_released_at = timezone.now()
        reservation.solde_valide = True
        reservation.cash_flow_status = Reservation.CashFlowStatus.VALIDATED
        reservation.save(update_fields=update_rel_fields)

        # Lot 2B : Prime Gardien (Wave post-SETTLED), Carnet Sante logement & Grand Livre partie double
        try:
            from adminpanel.services.lot2b_monetisation_service import AffiliateService
            from adminpanel.services.lot2b_smart_diaspora_service import PropertyHealthService
            from adminpanel.services.lot2b_ledger_rbac_service import LedgerService

            AffiliateService.settle_on_mission_done(reservation)
            PropertyHealthService.record_on_settlement(
                reservation,
                equipment_label=reservation.title or "Equipement domicile",
            )
            if reservation.payment_type != Reservation.PaymentType.ESPECES and (net + commission) > 0:
                LedgerService.post_balanced(
                    group_ref=f"SETTLE-{reservation.reference}",
                    lines=[
                        ("ESCROW_ACTIVE", net + commission, 0),
                        ("PROVIDER_WALLET", 0, net),
                        ("BABIFIX_REVENUE", 0, commission),
                    ],
                    reservation=reservation,
                    note=f"Liberation sequestre digital {reservation.reference}",
                )
            elif reservation.payment_type == Reservation.PaymentType.ESPECES and Decimal(str(result.get("platform_revenue") or 0)) > 0:
                com_cash = Decimal(str(result["platform_revenue"]))
                LedgerService.post_balanced(
                    group_ref=f"SETTLE-CASH-{reservation.reference}",
                    lines=[
                        ("ESCROW_ACTIVE", com_cash, 0),
                        ("BABIFIX_REVENUE", 0, com_cash),
                    ],
                    reservation=reservation,
                    note=f"Encaissement commission cash {reservation.reference}",
                )
        except Exception:
            logger.warning("Lot 2B settlement hook skipped %s", reservation.reference, exc_info=True)

        # Progression periode probatoire (5 premieres missions)
        if reservation.assigned_provider_id:
            try:
                prov_p = Provider.objects.select_for_update().get(pk=reservation.assigned_provider_id)
                req_missions = int(getattr(cfg_prob, "probation_missions_requises", 5) or 5)
                done_total = Reservation.objects.filter(
                    assigned_provider=prov_p, statut=Reservation.Status.DONE
                ).count()
                prov_p.probation_missions_validees = max(int(prov_p.probation_missions_validees or 0), done_total)
                if prov_p.probation_missions_validees >= req_missions:
                    prov_p.en_periode_probatoire = False
                    prov_p.probation_controle_requis = False
                else:
                    prov_p.en_periode_probatoire = True
                    # Controle aleatoire sur chantier pendant la periode probatoire (1 mission sur 2)
                    prov_p.probation_controle_requis = (prov_p.probation_missions_validees % 2 == 1)
                prov_p.save(update_fields=["probation_missions_validees", "en_periode_probatoire", "probation_controle_requis"])
            except Exception:
                logger.warning("probation update failed %s", reservation.reference, exc_info=True)

        # Prestation menée à terme : bonus de fiabilité (permissif, best-effort).
        try:
            from adminpanel.services.reliability_service import ReliabilityService
            ReliabilityService.on_completion(reservation)
        except Exception:
            logger.debug("reliability on_completion skipped", exc_info=True)

        # Prévenir le PRESTATAIRE que son argent est arrivé : push (BABIFIX PRO)
        # + e-mail de confirmation de versement.
        try:
            _notify_provider_funds_received(
                reservation, float(result.get("released_to_provider") or 0)
            )
        except Exception:
            logger.warning(
                "release_funds: notification presta échouée %s",
                reservation.reference, exc_info=True,
            )

        logger.info(
            "EscrowService.release_funds: %s : strategy=%s released=%s commission=%s",
            reservation.reference,
            result["strategy"],
            result.get("released_to_provider"),
            result.get("platform_revenue"),
        )
        return result

    # ---------- Résolution d'un litige (décision admin) --------------------
    @staticmethod
    @transaction.atomic
    def resolve_dispute(reservation, decision: str, indemnity_fcfa: Decimal | None = None) -> dict:
        """Applique la decision d'un litige sur les fonds (RELEASE / REFUND / SPLIT / REINTERVENTION / GUARANTEE_INDEMNITY)."""
        from adminpanel.models import (
            GuaranteeReserveEntry,
            Notification,
            Provider,
            Reservation,
            WalletTransaction,
        )

        d = (decision or "").strip().upper()
        is_release = d in ("RELEASE", "LIBERER PAIEMENT", "LIBÉRER PAIEMENT")
        is_refund = d in ("REFUND", "REMBOURSER CLIENT")
        is_split = d in ("SPLIT", "PARTAGE PARTIEL", "PARTAGE")
        is_reintervention = d in (
            "REINTERVENTION",
            "RE-INTERVENTION",
            "REINTERVENTION GRATUITE",
            "RE-INTERVENTION GRATUITE (GARANTIE)",
        )
        is_guarantee = d in (
            "GUARANTEE_INDEMNITY",
            "INDEMNISATION GARANTIE",
            "INDEMNISATION FONDS DE GARANTIE (< 24H)",
            "GUARANTEE",
        )

        if not (is_release or is_refund or is_split or is_reintervention or is_guarantee):
            return {"error": "decision_inconnue", "decision": decision}

        devis = _latest_devis(reservation)
        net = (
            _reconciled_commission_net(reservation, devis)[2]
            if devis else Decimal("0")
        )
        paid = Decimal(str(reservation.montant_verse or 0))

        # ── Libérer au prestataire ──────────────────────────────────────────
        if is_release:
            reservation.dispute_ouverte = False
            if not reservation.client_confirme_prestation_at:
                reservation.client_confirme_prestation_at = timezone.now()
            reservation.save(
                update_fields=["dispute_ouverte", "client_confirme_prestation_at"]
            )
            res = EscrowService.release_funds(reservation)
            res["action"] = "release"
            return res

        # ── Rembourser le client (rien au presta) ───────────────────────────
        if is_refund:
            # On ne rembourse que ce qui a reellement ete encaisse par la plateforme.
            refund_amount = paid if paid > 0 else Decimal("0")
            reservation.dispute_ouverte = False
            reservation.funds_released_at = timezone.now()  # bloque tout versement futur
            reservation.refund_owed_fcfa = refund_amount
            reservation.cash_flow_status = Reservation.CashFlowStatus.REFUSED
            reservation.statut = Reservation.Status.CANCELLED
            reservation.save(
                update_fields=[
                    "dispute_ouverte",
                    "funds_released_at",
                    "refund_owed_fcfa",
                    "cash_flow_status",
                    "statut",
                ]
            )
            logger.info(
                "resolve_dispute REFUND: %s : %s FCFA dûs au client",
                reservation.reference, refund_amount,
            )
            return {"action": "refund", "ok": True, "refund_owed": float(refund_amount)}

        # ── Re-intervention gratuite sous garantie (7-14j) ───────────────────
        if is_reintervention:
            now_dt = timezone.now()
            reservation.dispute_ouverte = False
            reservation.garantie_active = True
            reservation.warranty_reintervention_requested_at = now_dt
            if not reservation.warranty_reintervention_reason:
                reservation.warranty_reintervention_reason = "Re-intervention gratuite ordonnee sous garantie 7-14j"
            reservation.statut = Reservation.Status.IN_PROGRESS
            reservation.save(
                update_fields=[
                    "dispute_ouverte",
                    "garantie_active",
                    "warranty_reintervention_requested_at",
                    "warranty_reintervention_reason",
                    "statut",
                ]
            )
            if reservation.prestataire_user_id:
                Notification.objects.create(
                    user_id=reservation.prestataire_user_id,
                    title=f"Garantie : Re-intervention requise ({reservation.reference})",
                    body="Re-intervention gratuite ordonnee aux frais de la garantie plateforme sous 24h.",
                    notif_type=Notification.NotifType.RESERVATION,
                    reference=reservation.reference,
                )
            return {
                "action": "reintervention",
                "ok": True,
                "sla_hours": 24,
            }

        # ── Indemnisation directe < 24h via Fonds de Garantie ────────────────
        if is_guarantee:
            indemnity = (
                Decimal(str(indemnity_fcfa)).quantize(Decimal("1"))
                if indemnity_fcfa is not None
                else (paid if paid > 0 else Decimal(str(reservation.montant or 0)).quantize(Decimal("1")))
            )
            if indemnity > 0 and not GuaranteeReserveEntry.objects.filter(
                reference=reservation.reference,
                entry_type=GuaranteeReserveEntry.EntryType.DEBIT,
            ).exists():
                GuaranteeReserveEntry.objects.create(
                    entry_type=GuaranteeReserveEntry.EntryType.DEBIT,
                    amount_fcfa=indemnity,
                    reservation=reservation,
                    reference=reservation.reference,
                    note=f"Indemnisation client < 24h via fonds de garantie ({reservation.reference})",
                )
            reservation.dispute_ouverte = False
            reservation.funds_released_at = reservation.funds_released_at or timezone.now()
            reservation.refund_owed_fcfa = indemnity
            reservation.save(
                update_fields=["dispute_ouverte", "funds_released_at", "refund_owed_fcfa"]
            )
            if reservation.client_user_id:
                Notification.objects.create(
                    user_id=reservation.client_user_id,
                    title=f"Indemnisation garantie validee ({reservation.reference})",
                    body=f"Indemnisation de {int(indemnity)} FCFA ordonnee sous 24h depuis le fonds de garantie.",
                    notif_type=Notification.NotifType.PAYMENT,
                    reference=reservation.reference,
                )
            return {
                "action": "guarantee_indemnity",
                "ok": True,
                "indemnity_fcfa": float(indemnity),
                "sla_hours": 24,
            }

        # ── Partage 50/50 ───────────────────────────────────────────────────
        half_net = (net / 2).quantize(Decimal("1"))
        half_refund = (paid / 2).quantize(Decimal("1"))
        provider = reservation.assigned_provider
        if not provider and reservation.prestataire_user_id:
            provider = Provider.objects.filter(
                user_id=reservation.prestataire_user_id
            ).first()
        credited = Decimal("0")
        if provider and half_net > 0:
            prov = Provider.objects.select_for_update().get(pk=provider.pk)
            prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + half_net
            prov.save(update_fields=["solde_fcfa"])
            WalletTransaction.objects.create(
                provider=prov,
                tx_type="credit",
                amount_fcfa=half_net,
                reference=reservation.reference,
                description=f"Partage litige (50%) : {reservation.reference}",
                status="success",
            )
            credited = half_net
        reservation.dispute_ouverte = False
        reservation.funds_released_at = timezone.now()
        reservation.refund_owed_fcfa = half_refund
        reservation.save(
            update_fields=["dispute_ouverte", "funds_released_at", "refund_owed_fcfa"]
        )
        logger.info(
            "resolve_dispute SPLIT: %s : presta +%s, client remboursé %s",
            reservation.reference, credited, half_refund,
        )
        return {
            "action": "split",
            "ok": True,
            "to_provider": float(credited),
            "refund_owed": float(half_refund),
        }

    # ---------- Remboursement client automatique (payout GeniusPay) --------
    @staticmethod
    def _client_payout_target(reservation):
        """Téléphone + opérateur Mobile Money pour rembourser le client.

        Téléphone : numéro vérifié (UserProfile.phone_e164) du client.
        Opérateur : celui utilisé pour la réservation (mobile_money_operator).
        """
        from adminpanel.models import UserProfile

        phone = ""
        if reservation.client_user_id:
            prof = UserProfile.objects.filter(
                user_id=reservation.client_user_id
            ).first()
            if prof and prof.phone_e164:
                phone = prof.phone_e164.strip()
        operator = (reservation.mobile_money_operator or "").strip()
        return phone, operator

    @staticmethod
    def process_client_refund(reservation) -> dict:
        """Verse automatiquement au client le montant qui lui est dû
        (`refund_owed_fcfa`) via un payout GeniusPay. Pro & sécurisé :
        claim de statut pour éviter tout double versement, remboursement
        confirmé par webhook `payout.*`."""
        from adminpanel.models import Reservation
        from adminpanel.geniuspay import geniuspay_send_payout

        # Phase 1 : claim atomique
        with transaction.atomic():
            res = Reservation.objects.select_for_update().get(pk=reservation.pk)
            owed = Decimal(str(res.refund_owed_fcfa or 0))
            if owed <= 0 or res.refund_paid_at is not None:
                return {"ok": True, "skip": "nothing_owed_or_already_paid"}
            if res.refund_status in ("processing", "paid"):
                return {"ok": True, "skip": "already_" + res.refund_status}
            phone, operator = EscrowService._client_payout_target(res)
            if not phone or not operator:
                res.refund_status = "manual"  # infos MoMo manquantes → admin manuel
                res.save(update_fields=["refund_status"])
                logger.warning(
                    "process_client_refund: %s : tel/opérateur client manquant "
                    "→ remboursement manuel",
                    res.reference,
                )
                return {"error": "missing_client_mobile_money", "manual": True}
            res.refund_status = "processing"
            res.save(update_fields=["refund_status"])
            ref = res.reference
            client_name = res.client or "Client BABIFIX"

        ext_ref = f"REFUND-{ref}"
        result = geniuspay_send_payout(
            amount=owed,
            phone=phone,
            operator=operator,
            recipient_name=client_name,
            reference=ext_ref,
            description=f"Remboursement litige BABIFIX : {ref}",
        )

        if not result.get("ok"):
            with transaction.atomic():
                res = Reservation.objects.select_for_update().get(pk=reservation.pk)
                res.refund_status = "failed"
                res.save(update_fields=["refund_status"])
            logger.error(
                "process_client_refund: échec payout %s : %s",
                ref, result.get("error"),
            )
            EscrowService._notify_client_refund(reservation.pk, ok=False)
            return {"error": "payout_failed", "detail": result.get("error")}

        with transaction.atomic():
            res = Reservation.objects.select_for_update().get(pk=reservation.pk)
            res.refund_reference = result.get("external_reference") or ext_ref
            if result.get("status") == "completed":
                res.refund_status = "paid"
                res.refund_paid_at = timezone.now()
            else:
                res.refund_status = "processing"
            res.save(
                update_fields=["refund_reference", "refund_status", "refund_paid_at"]
            )
        if res.refund_status == "paid":
            EscrowService._notify_client_refund(reservation.pk, ok=True)
        logger.info(
            "process_client_refund: %s → %s (ref=%s)",
            ref, res.refund_status, res.refund_reference,
        )
        return {"ok": True, "status": res.refund_status, "reference": res.refund_reference}

    @staticmethod
    def handle_refund_payout_webhook(*, external_reference: str, success: bool) -> dict:
        """Confirme/échoue un remboursement client suite au webhook payout.*."""
        from adminpanel.models import Reservation

        res = Reservation.objects.filter(refund_reference=external_reference).first()
        if not res:
            return {"error": "refund_not_found"}
        if success:
            if res.refund_status != "paid":
                res.refund_status = "paid"
                res.refund_paid_at = timezone.now()
                res.save(update_fields=["refund_status", "refund_paid_at"])
                EscrowService._notify_client_refund(res.pk, ok=True)
            return {"ok": True, "status": "paid"}
        if res.refund_status != "failed":
            res.refund_status = "failed"
            res.save(update_fields=["refund_status"])
            EscrowService._notify_client_refund(res.pk, ok=False)
        return {"ok": True, "status": "failed"}

    @staticmethod
    def _notify_client_refund(reservation_pk: int, ok: bool) -> None:
        from adminpanel.models import Reservation

        res = Reservation.objects.filter(pk=reservation_pk).first()
        if not res or not res.client_user_id:
            return
        try:
            from adminpanel.push_dispatch import _schedule

            if ok:
                title = "BABIFIX : Remboursement effectue"
                refund_str = f"{res.refund_owed_fcfa:,.0f}".replace(",", " ")
                body = (
                    f"Votre remboursement de {refund_str} FCFA "
                    f"(litige {res.reference}) a ete verse sur votre compte Mobile Money."
                )
                ev = "refund.completed"
            else:
                title = "BABIFIX : Remboursement en traitement"
                body = (
                    f"Votre remboursement (litige {res.reference}) sera traité "
                    f"manuellement par notre équipe sous peu."
                )
                ev = "refund.failed"
            _schedule([res.client_user_id], title, body, {"type": ev, "reference": res.reference})
        except Exception as exc:
            logger.warning("notify client refund failed: %s", exc)
