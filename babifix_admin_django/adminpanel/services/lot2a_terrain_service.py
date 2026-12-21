"""
Services Lot 2A BABIFIX : Cœur Terrain & Prix.

Regroupe :
  1. Workflow Kanban dynamique selon Category.workflow_template
  2. Psychologie des Prix (Client zero mention 'commission', Artisan net garanti) & Garde-fous (+60 %)
  3. Avenants sur place (MissionAmendment) pendant IN_PROGRESS
  4. Forfait Diagnostic Anti-Tourisme (liberation auto vers Wallet sur refus ou silence 24h)
  5. Flux SAV / Garantie (WarrantyClaim, priorite 4h + reassignation + Fonds de garantie)
  6. Score Risque Client bilaterale (ClientRiskProfile : 2+ mauvaise foi -> Cash bloque ; grave -> suspension)
"""

import logging
import secrets
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


# =============================================================================
# 1. WORKFLOW KANBAN DYNAMIQUE PAR CATEGORIE METIER
# =============================================================================

WORKFLOW_TEMPLATES: dict[str, dict[str, Any]] = {
    "TECH_REPAIR": {
        "template": "TECH_REPAIR",
        "label": "Depannage & Pieces",
        "columns": [
            "Nouvelles / Diagnostic",
            "Devis & Avenants",
            "En cours (Chantier)",
            "Validation 48h",
            "Termine / SAV",
        ],
        "hide_line_a": False,
        "require_old_part_on_close": True,
        "allow_amendment": True,
        "double_qr_checkout": False,
        "milestone_ratio": None,
        "hide_cash": False,
    },
    "TIME_SERVICE": {
        "template": "TIME_SERVICE",
        "label": "Service au temps / Personnel",
        "columns": [
            "Demandes",
            "Planifie",
            "Pointage Actif (En poste)",
            "Check-out & Validation",
            "Termine",
        ],
        "hide_line_a": True,
        "require_old_part_on_close": False,
        "allow_amendment": False,
        "double_qr_checkout": True,
        "milestone_ratio": None,
        "hide_cash": False,
    },
    "PROJECT_MULTI_DAY": {
        "template": "PROJECT_MULTI_DAY",
        "label": "Chantier / Sur-mesure",
        "columns": [
            "Visite Technique",
            "Devis & Acompte",
            "Approvisionnement",
            "Execution (Jalons)",
            "Reception",
        ],
        "hide_line_a": False,
        "require_old_part_on_close": True,
        "allow_amendment": True,
        "double_qr_checkout": False,
        "milestone_ratio": {"start_pct": 40, "completion_pct": 60},
        "hide_cash": False,
    },
    "B2B_SLA": {
        "template": "B2B_SLA",
        "label": "Urgence Task Force B2B",
        "columns": [
            "Urgences Assignees",
            "En route (SLA)",
            "Intervention",
            "Rapport envoye",
        ],
        "hide_line_a": False,
        "require_old_part_on_close": True,
        "allow_amendment": True,
        "double_qr_checkout": False,
        "milestone_ratio": None,
        "hide_cash": True,
    },
}


def get_workflow_template_spec(category=None, is_b2b: bool = False) -> dict[str, Any]:
    """Retourne le schema Kanban dynamique complet pour une categorie / mission."""
    if is_b2b:
        key = "B2B_SLA"
    else:
        raw = getattr(category, "workflow_template", "") if category else ""
        key = raw if raw in WORKFLOW_TEMPLATES else "TECH_REPAIR"
    return dict(WORKFLOW_TEMPLATES[key])


def map_reservation_to_kanban_column(reservation, spec: dict[str, Any] | None = None) -> tuple[int, str]:
    """Determine l'index et le libelle de colonne Kanban selon workflow_template et statut."""
    if spec is None:
        cat = getattr(getattr(reservation, "assigned_provider", None), "category", None)
        spec = get_workflow_template_spec(cat, is_b2b=bool(getattr(reservation, "pro_site_id", None)))

    cols = spec["columns"]
    st = (getattr(reservation, "statut", "") or "").upper()
    tpl = spec["template"]

    if tpl == "B2B_SLA":
        if st in ("EN_ATTENTE_CLIENT", "TERMINEE"):
            return (3, cols[3])
        if st in ("INTERVENTION_EN_COURS", "EN_COURS"):
            return (2, cols[2])
        if getattr(reservation, "en_route_confirmed_at", None):
            return (1, cols[1])
        return (0, cols[0])

    if st in ("TERMINEE",):
        return (len(cols) - 1, cols[-1])
    if st in ("EN ATTENTE CLIENT", "EN_ATTENTE_CLIENT"):
        return (min(3, len(cols) - 1), cols[min(3, len(cols) - 1)])
    if st in ("INTERVENTION_EN_COURS", "EN COURS", "EN_COURS"):
        if tpl == "PROJECT_MULTI_DAY":
            return (3, cols[3])
        return (2, cols[2])
    if st in ("DEVIS_ACCEPTE", "CONFIRMEE"):
        if tpl == "PROJECT_MULTI_DAY":
            return (2, cols[2])
        return (1, cols[1])
    if st in ("DEVIS_ENVOYE", "DEVIS_EN_COURS"):
        return (1, cols[1])
    return (0, cols[0])


def compute_kanban_urgency(reservation) -> str:
    """Retourne urgent_red | today_blue | planned_gray pour les cartes Kanban."""
    now = timezone.now()
    if getattr(reservation, "dispute_ouverte", False):
        return "urgent_red"
    if getattr(reservation, "sos_mode", False) or getattr(reservation, "is_urgent", False):
        return "urgent_red"
    sched = getattr(reservation, "scheduled_date", None)
    if sched:
        today = timezone.localdate()
        if sched < today:
            return "urgent_red"
        if sched == today:
            return "today_blue"
        return "planned_gray"
    if getattr(reservation, "pro_site_id", None) and (now - reservation.created_at) > timedelta(hours=2):
        return "urgent_red"
    if reservation.created_at.date() == timezone.localdate():
        return "today_blue"
    return "planned_gray"


# =============================================================================
# 2. PSYCHOLOGIE DES PRIX & GARDE-FOU PRIX (+60 %)
# =============================================================================

GUARDRAIL_MAX_OVER_PCT = 60


def evaluate_price_guardrail(
    *,
    category_id: int | None = None,
    total_ttc: float | Decimal = 0,
    description: str = "",
    justification: str = "",
    ville: str = "Abidjan",
) -> dict[str, Any]:
    """Controle la coherence par rapport aux bornes categorie / referentiel (+60 % max sans justification)."""
    from adminpanel.models import Category
    from adminpanel.services.intelligence_service import SmartDevisAdvisor

    amount = float(total_ttc or 0)
    bench = SmartDevisAdvisor.estimate_price_range(
        category_id=category_id,
        description=description,
        ville=ville,
    )
    min_ref = float(bench.get("min_fcfa") or 5000)
    max_ref = float(bench.get("max_fcfa") or 40000)
    has_category_guardrail = False

    if category_id:
        cat = Category.objects.filter(pk=category_id).first()
        if cat:
            if cat.min_price_guardrail and float(cat.min_price_guardrail) > 0:
                min_ref = float(cat.min_price_guardrail)
                has_category_guardrail = True
            if cat.max_price_guardrail and float(cat.max_price_guardrail) > 0:
                max_ref = float(cat.max_price_guardrail)
                has_category_guardrail = True

    ceiling_60 = max_ref * (1.0 + GUARDRAIL_MAX_OVER_PCT / 100.0)
    exceeds_60 = amount > 0 and max_ref > 0 and amount > ceiling_60
    justif_clean = (justification or "").strip()
    blocked = bool(exceeds_60 and len(justif_clean) < 15)

    return {
        "min_ref_fcfa": int(round(min_ref)),
        "max_ref_fcfa": int(round(max_ref)),
        "ceiling_60_fcfa": int(round(ceiling_60)),
        "amount_fcfa": int(round(amount)),
        "has_category_guardrail": has_category_guardrail,
        "exceeds_guardrail": exceeds_60,
        "requires_justification": exceeds_60,
        "blocked": blocked,
        "error": "price_guardrail_justification_required" if blocked else "",
        "message": (
            f"Ce tarif ({int(round(amount))} FCFA) depasse de plus de 60 % le plafond habituel "
            f"({int(round(max_ref))} FCFA). Saisissez une justification technique detaillee (min. 15 caracteres)."
            if exceeds_60
            else ""
        ),
    }


def format_client_price_breakdown(reservation, devis=None) -> dict[str, Any]:
    """Formate le detail client SANS JAMAIS mentionner le mot 'commission'.

    Affiche : Ligne A (0 % frais BABIFIX), Ligne B (Prestation & Main-d'oeuvre),
    Frais de Protection & Garantie (infobulle sequestre + ONECI + 14j),
    Majoration urgence si presente, et Credit Diagnostic deduit en vert.
    """
    if devis is None and reservation is not None:
        from adminpanel.models import Devis as _Dev
        devis = _Dev.objects.filter(reservation=reservation).order_by("-created_at").first()

    line_a = Decimal(str(getattr(devis, "total_fournitures", 0) or 0))
    line_b = Decimal(str(getattr(devis, "total_main_oeuvre", 0) or 0))
    protection = Decimal(str(getattr(devis, "frais_garantie_client_montant", 0) or 0))
    if devis and line_a == 0 and line_b == 0 and Decimal(str(devis.sous_total or 0)) > 0:
        line_b = Decimal(str(devis.sous_total or 0))

    total_devis = Decimal(str(getattr(devis, "total_ttc", 0) or (line_a + line_b + protection)))
    diag_credit = Decimal("0")
    if reservation is not None and getattr(reservation, "caution_payee", False):
        diag_credit = Decimal(str(getattr(reservation, "caution_montant", 0) or 0))

    urgency_pct = int(getattr(reservation, "urgence_surcharge_pct", 0) or 0) if reservation else 0
    urgency_amount = Decimal("0")
    if urgency_pct > 0 and line_b > 0:
        urgency_amount = (line_b * Decimal(urgency_pct) / Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )

    total_client = max(Decimal("0"), total_devis - diag_credit)

    rows = [
        {
            "key": "line_a_parts",
            "label": "Pieces & Fournitures (Ligne A)",
            "badge": "0 % de frais BABIFIX",
            "amount_fcfa": float(line_a),
            "tone": "success",
        },
        {
            "key": "line_b_labor",
            "label": "Prestation & Main-d'oeuvre (Ligne B)",
            "badge": "",
            "amount_fcfa": float(line_b),
            "tone": "neutral",
        },
        {
            "key": "protection_fee",
            "label": "Frais de Protection & Garantie",
            "badge": "Sequestre + ONECI",
            "tooltip": "Paiement bloque sous sequestre + Artisan verifie ONECI + Garantie reprise 14 jours",
            "amount_fcfa": float(protection),
            "pct": float(getattr(devis, "frais_garantie_client_pct", 6) or 6),
            "tone": "info",
        },
    ]
    if urgency_amount > 0:
        rows.append(
            {
                "key": "urgency_surcharge",
                "label": f"Majoration Urgence / Nuit (+{urgency_pct} %)",
                "badge": "Priorite",
                "amount_fcfa": float(urgency_amount),
                "tone": "warning",
            }
        )
    if diag_credit > 0:
        rows.append(
            {
                "key": "diagnostic_credit",
                "label": "Credit Diagnostic deduit (Diagnostic offert)",
                "badge": "Deduit",
                "amount_fcfa": float(-diag_credit),
                "tone": "success",
            }
        )

    return {
        "rows": rows,
        "line_a_fcfa": float(line_a),
        "line_b_fcfa": float(line_b),
        "protection_fee_fcfa": float(protection),
        "protection_tooltip": "Paiement bloque sous sequestre + Artisan verifie ONECI + Garantie reprise 14 jours",
        "diagnostic_credit_fcfa": float(diag_credit),
        "total_client_fcfa": float(total_client),
    }


def format_artisan_net_breakdown(
    *,
    line_a_parts: Decimal | float,
    line_b_labor: Decimal | float,
    commission_rate_pct: int = 18,
    fournitures_mode: str = "QUINCAILLERIE",
) -> dict[str, Any]:
    """Transparence totale cote prestataire : affiche MO brute, part plateforme et net Wallet."""
    from adminpanel.models import PlatformConfig

    parts = max(Decimal("0"), Decimal(str(line_a_parts or 0)))
    labor = max(Decimal("0"), Decimal(str(line_b_labor or 0)))
    total_rate = max(Decimal("0"), Decimal(str(commission_rate_pct or 18)))
    try:
        cfg_client_pct = Decimal(str(getattr(PlatformConfig.get_solo(), "frais_garantie_client_pct", 6) or 6))
    except Exception:
        cfg_client_pct = Decimal("6")

    client_pct = min(total_rate, cfg_client_pct)
    pro_pct = max(Decimal("0"), total_rate - client_pct)
    part_plateforme = (labor * pro_pct / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    net_mo = max(Decimal("0"), labor - part_plateforme)
    net_wallet = net_mo if fournitures_mode == "QUINCAILLERIE" else (net_mo + parts)

    return {
        "line_a_parts_fcfa": float(parts),
        "line_a_note": "Paye directement a la quincaillerie partenaire : 0 FCFA deduit de votre Wallet",
        "line_b_labor_fcfa": float(labor),
        "commission_rate_pct": int(total_rate),
        "part_artisan_pct": float(pro_pct),
        "part_plateforme_fcfa": float(part_plateforme),
        "net_garanti_wallet_fcfa": float(net_wallet),
    }


# =============================================================================
# 3. AVENANT SUR PLACE (MissionAmendment) PENDANT IN_PROGRESS
# =============================================================================


class MissionAmendmentService:
    """Gestion des devis complementaires sur place pendant INTERVENTION_EN_COURS."""

    IN_PROGRESS_STATUSES = {"INTERVENTION_EN_COURS", "En cours", "IN_PROGRESS"}

    @staticmethod
    @transaction.atomic
    def create_amendment(
        *,
        reservation,
        provider,
        line_a_parts: Decimal | float = 0,
        line_b_labor: Decimal | float = 0,
        description: str = "",
        proof_media_url: str = "",
    ) -> dict[str, Any]:
        from adminpanel.models import MissionAmendment
        from adminpanel.push_dispatch import _schedule

        if (reservation.statut or "") not in MissionAmendmentService.IN_PROGRESS_STATUSES:
            return {"ok": False, "error": "amendment_only_during_intervention"}
        if reservation.assigned_provider_id != provider.pk:
            return {"ok": False, "error": "forbidden"}

        proof = (proof_media_url or "").strip()
        if not proof:
            return {"ok": False, "error": "proof_media_required"}

        a_val = max(Decimal("0"), Decimal(str(line_a_parts or 0)))
        b_val = max(Decimal("0"), Decimal(str(line_b_labor or 0)))
        if (a_val + b_val) <= 0:
            return {"ok": False, "error": "amount_must_be_positive"}

        amendment = MissionAmendment.objects.create(
            reservation=reservation,
            provider=provider,
            description=(description or "").strip()[:255],
            line_a_parts=a_val,
            line_b_labor=b_val,
            proof_media_url=proof[:500],
            status=MissionAmendment.Status.PENDING,
        )

        if reservation.client_user_id:
            _schedule(
                [reservation.client_user_id],
                f"Avenant sur place ({reservation.reference})",
                f"Votre artisan propose un ajustement de {int(a_val + b_val)} FCFA avec preuve photo/video.",
                {
                    "type": "mission.amendment_created",
                    "reference": reservation.reference,
                    "amendment_id": amendment.id,
                },
            )

        return {"ok": True, "amendment": amendment}

    @staticmethod
    @transaction.atomic
    def respond_amendment(*, amendment, client_user, decision: str) -> dict[str, Any]:
        from adminpanel.models import (
            Devis,
            HardwareDisbursement,
            LigneDevis,
            MissionAmendment,
            Reservation,
        )
        from adminpanel.push_dispatch import _schedule

        am = MissionAmendment.objects.select_for_update().select_related("reservation", "provider").get(
            pk=amendment.pk
        )
        res = Reservation.objects.select_for_update().get(pk=am.reservation_id)
        if res.client_user_id != client_user.id:
            return {"ok": False, "error": "forbidden"}
        if am.status != MissionAmendment.Status.PENDING:
            return {"ok": False, "error": "amendment_already_responded"}

        d = (decision or "").strip().lower()
        if d not in ("approve", "accept", "reject", "refuse"):
            return {"ok": False, "error": "invalid_decision"}

        now = timezone.now()
        if d in ("reject", "refuse"):
            am.status = MissionAmendment.Status.REJECTED
            am.responded_at = now
            am.save(update_fields=["status", "responded_at"])
            _schedule(
                [am.provider.user_id] if am.provider and am.provider.user_id else [],
                f"Avenant refuse ({res.reference})",
                "Le client a refuse l'avenant. Poursuivez strictement selon le devis initial.",
                {"type": "mission.amendment_rejected", "reference": res.reference, "amendment_id": am.id},
            )
            return {"ok": True, "status": am.status, "reservation_montant": float(res.montant or 0)}

        # Approve : mise a jour devis + montant total + bon quincaillerie si Ligne A > 0
        am.status = MissionAmendment.Status.APPROVED
        am.responded_at = now
        devis = Devis.objects.filter(reservation=res, statut=Devis.Statut.ACCEPTE).order_by("-created_at").first()
        if not devis:
            devis = Devis.objects.filter(reservation=res).order_by("-created_at").first()

        old_total = Decimal(str(res.montant or 0))
        extra_total = am.line_a_parts + am.line_b_labor
        if devis:
            if am.line_a_parts > 0:
                LigneDevis.objects.create(
                    devis=devis,
                    type_ligne=LigneDevis.TypeLigne.FOURNITURE,
                    description=f"Avenant pieces #{am.id} : {am.description}"[:255],
                    quantite=1,
                    prix_unitaire=am.line_a_parts,
                )
            if am.line_b_labor > 0:
                LigneDevis.objects.create(
                    devis=devis,
                    type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
                    description=f"Avenant MO #{am.id} : {am.description}"[:255],
                    quantite=1,
                    prix_unitaire=am.line_b_labor,
                )
            devis.refresh_from_db()
            devis.save()
            new_total = Decimal(str(devis.total_ttc or 0))
            delta = max(Decimal("0"), new_total - old_total)
        else:
            delta = extra_total
            new_total = old_total + delta

        res.montant = new_total
        res.montant_restant = Decimal(str(res.montant_restant or 0)) + delta
        res.save(update_fields=["montant", "montant_restant"])

        if am.line_a_parts > 0 and devis and getattr(devis, "hardware_partner_id", None):
            code = f"BABI-AV-{secrets.token_hex(3).upper()}"
            disb = HardwareDisbursement.objects.create(
                partner=devis.hardware_partner,
                reservation=res,
                devis=devis,
                amount_fcfa=am.line_a_parts,
                bon_commande_ref=f"AV-{am.id}-{res.reference}"[:40],
                pickup_code=code,
                statut=HardwareDisbursement.Statut.READY_PICKUP,
                bon_commande_payload={"amendment_id": am.id, "description": am.description},
            )
            am.hardware_disbursement = disb
            am.save(update_fields=["status", "responded_at", "hardware_disbursement"])
        else:
            am.save(update_fields=["status", "responded_at"])

        _schedule(
            [am.provider.user_id] if am.provider and am.provider.user_id else [],
            f"Avenant accepte ({res.reference})",
            f"Le client a approuve l'avenant (+{int(delta)} FCFA).",
            {"type": "mission.amendment_approved", "reference": res.reference, "amendment_id": am.id},
        )
        return {
            "ok": True,
            "status": am.status,
            "delta_fcfa": float(delta),
            "reservation_montant": float(res.montant or 0),
        }


# =============================================================================
# 4. FORFAIT DIAGNOSTIC ANTI-TOURISME
# =============================================================================


class DiagnosticForfeitService:
    """Libere le forfait diagnostic au Wallet artisan apres refus devis ou silence client 24h."""

    TIMEOUT_HOURS = 24

    @staticmethod
    @transaction.atomic
    def forfeit_to_provider(reservation, reason: str = "refused_devis") -> dict[str, Any]:
        from adminpanel.models import Provider, Reservation, WalletTransaction

        res = Reservation.objects.select_for_update().get(pk=reservation.pk)
        if res.diagnostic_forfeited_to_provider_at is not None:
            return {"ok": False, "already_forfeited": True}
        amount = Decimal(str(getattr(res, "caution_montant", 0) or 0))
        if amount <= 0 or not res.caution_payee or not res.visite_effectuee:
            return {"ok": False, "not_eligible": True}
        if not res.assigned_provider_id:
            return {"ok": False, "no_provider": True}

        prov = Provider.objects.select_for_update().get(pk=res.assigned_provider_id)
        now = timezone.now()
        prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + amount
        prov.save(update_fields=["solde_fcfa"])

        ref = f"{res.reference}-DIAG"
        label = (
            "Refus devis apres visite diagnostic"
            if reason == "refused_devis"
            else "Non-reponse client 24h apres devis diagnostic"
        )
        WalletTransaction.objects.create(
            provider=prov,
            tx_type=WalletTransaction.TxType.CREDIT,
            amount_fcfa=amount,
            reference=ref,
            description=f"Forfait diagnostic indemnise ({label}) : {res.reference}",
            status=WalletTransaction.TxStatus.SUCCESS,
        )
        res.diagnostic_forfeited_to_provider_at = now
        res.save(update_fields=["diagnostic_forfeited_to_provider_at"])

        try:
            from adminpanel.push_dispatch import _schedule

            _schedule(
                [prov.user_id] if prov.user_id else [],
                f"Forfait diagnostic verse ({res.reference})",
                f"{int(amount)} FCFA credites sur votre Wallet suite a la visite.",
                {"type": "wallet.diagnostic_forfeited", "reference": res.reference},
            )
        except Exception:
            pass

        return {"ok": True, "amount_fcfa": float(amount), "provider_id": prov.pk, "reason": reason}

    @classmethod
    def process_expired_diagnostic_offers(cls) -> int:
        """Libere les forfaits diagnostic dont les devis fermes restent sans reponse apres 24h."""
        from adminpanel.models import Devis, Reservation

        cutoff = timezone.now() - timedelta(hours=cls.TIMEOUT_HOURS)
        qs = Reservation.objects.filter(
            caution_payee=True,
            visite_effectuee=True,
            caution_montant__gt=0,
            diagnostic_forfeited_to_provider_at__isnull=True,
            statut=Reservation.Status.DEVIS_ENVOYE,
        )
        count = 0
        for res in qs:
            stale_devis = Devis.objects.filter(
                reservation=res,
                statut=Devis.Statut.ENVOYE,
                est_estimation=False,
                updated_at__lte=cutoff,
            ).exists()
            if stale_devis:
                res_out = cls.forfeit_to_provider(res, reason="timeout_24h")
                if res_out.get("ok"):
                    count += 1
        return count


# =============================================================================
# 5. FLUX SAV / GARANTIE 7 A 14 JOURS (WarrantyClaim)
# =============================================================================


class WarrantyClaimService:
    """Gestion des reclamations garantie : priorite 4h artisan initial, puis reassignation."""

    PRIORITY_HOURS = 4
    DEFAULT_GUARANTEE_COST_FCFA = Decimal("7500")

    @staticmethod
    @transaction.atomic
    def create_claim(
        *,
        reservation,
        client_user,
        proof_video_url: str,
        description: str = "",
    ) -> dict[str, Any]:
        from adminpanel.models import Reservation, WarrantyClaim
        from adminpanel.push_dispatch import _schedule

        if reservation.client_user_id != client_user.id:
            return {"ok": False, "error": "forbidden"}
        if reservation.statut not in (Reservation.Status.DONE, "Terminee", "Terminée"):
            return {"ok": False, "error": "mission_not_settled"}
        if not reservation.garantie_active:
            return {"ok": False, "error": "warranty_inactive"}
        now = timezone.now()
        if reservation.garantie_expire_at and reservation.garantie_expire_at < now:
            return {"ok": False, "error": "warranty_expired"}

        proof = (proof_video_url or "").strip()
        if not proof:
            return {"ok": False, "error": "warranty_proof_video_required"}

        existing_open = WarrantyClaim.objects.filter(
            parent_mission=reservation,
            status__in=[WarrantyClaim.Status.PENDING_ORIGINAL, WarrantyClaim.Status.ACCEPTED_ORIGINAL],
        ).first()
        if existing_open:
            return {"ok": False, "error": "warranty_claim_already_open"}

        sub_ref = f"SAV-{reservation.pk}-{secrets.token_hex(3).upper()}"[:40]
        sub_res = Reservation.objects.create(
            reference=sub_ref,
            title=f"SAV Garantie : {reservation.title}"[:200],
            client=reservation.client,
            prestataire=reservation.prestataire,
            montant=Decimal("0"),
            statut=Reservation.Status.CONFIRMED,
            payment_type=Reservation.PaymentType.MOBILE_MONEY,
            address_label=reservation.address_label,
            address_street=reservation.address_street,
            address_quartier=reservation.address_quartier,
            address_ville=reservation.address_ville,
            address_pays=reservation.address_pays,
            address_repere=reservation.address_repere,
            latitude=reservation.latitude,
            longitude=reservation.longitude,
            description_probleme=description or "Panne recurrente sous garantie",
            client_user=reservation.client_user,
            prestataire_user=reservation.prestataire_user,
            assigned_provider=reservation.assigned_provider,
            parent_mission=reservation,
            is_urgent=True,
        )

        deadline = now + timedelta(hours=WarrantyClaimService.PRIORITY_HOURS)
        claim = WarrantyClaim.objects.create(
            parent_mission=reservation,
            replacement_mission=sub_res,
            client_user=client_user,
            original_provider=reservation.assigned_provider,
            assigned_provider=reservation.assigned_provider,
            description=(description or "").strip(),
            proof_video_url=proof[:500],
            status=WarrantyClaim.Status.PENDING_ORIGINAL,
            deadline_at=deadline,
        )

        reservation.warranty_reintervention_requested_at = now
        reservation.warranty_reintervention_reason = (description or "Panne sous garantie")[:255]
        reservation.save(
            update_fields=["warranty_reintervention_requested_at", "warranty_reintervention_reason"]
        )

        if reservation.assigned_provider and reservation.assigned_provider.user_id:
            _schedule(
                [reservation.assigned_provider.user_id],
                f"SAV Urgent 4h ({reservation.reference})",
                "Reclamation sous garantie ouverte. Confirmez votre reprise gratuite sous 4h.",
                {"type": "warranty.claim_opened", "reference": reservation.reference, "claim_id": claim.id},
            )

        return {"ok": True, "claim": claim, "replacement_mission": sub_res}

    @staticmethod
    @transaction.atomic
    def respond_claim(*, claim, provider, decision: str) -> dict[str, Any]:
        from adminpanel.models import WarrantyClaim
        from adminpanel.push_dispatch import _schedule

        wc = WarrantyClaim.objects.select_for_update().select_related(
            "parent_mission", "replacement_mission"
        ).get(pk=claim.pk)
        if wc.original_provider_id != provider.pk:
            return {"ok": False, "error": "forbidden"}
        if wc.status != WarrantyClaim.Status.PENDING_ORIGINAL:
            return {"ok": False, "error": "claim_not_pending"}

        d = (decision or "").strip().lower()
        if d in ("accept", "approve"):
            wc.status = WarrantyClaim.Status.ACCEPTED_ORIGINAL
            wc.accepted_at = timezone.now()
            wc.save(update_fields=["status", "accepted_at"])
            if wc.client_user_id:
                _schedule(
                    [wc.client_user_id],
                    f"Garantie prise en charge ({wc.parent_mission.reference})",
                    "Votre artisan initial a accepte la reprise gratuite sous garantie.",
                    {"type": "warranty.claim_accepted", "claim_id": wc.id},
                )
            return {"ok": True, "status": wc.status}

        if d in ("refuse", "reject"):
            return WarrantyClaimService._reassign_via_guarantee_pool(wc, reason="refused_by_original")

        return {"ok": False, "error": "invalid_decision"}

    @staticmethod
    def _compute_guarantee_amount(parent_mission) -> Decimal:
        from adminpanel.models import Devis as _Dev

        devis = (
            _Dev.objects.filter(reservation=parent_mission).order_by("-created_at").first()
            if parent_mission is not None
            else None
        )
        mo = Decimal(str(getattr(devis, "total_main_oeuvre", 0) or 0))
        if mo <= 0:
            return WarrantyClaimService.DEFAULT_GUARANTEE_COST_FCFA
        val = (mo * Decimal("0.50")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return max(Decimal("5000"), min(val, Decimal("25000")))

    @classmethod
    @transaction.atomic
    def _reassign_via_guarantee_pool(cls, wc, reason: str = "timeout_4h") -> dict[str, Any]:
        from adminpanel.models import (
            GuaranteeReserveEntry,
            Provider,
            WalletTransaction,
            WarrantyClaim,
        )
        from adminpanel.push_dispatch import _schedule

        wc = WarrantyClaim.objects.select_for_update().select_related(
            "parent_mission", "replacement_mission", "original_provider"
        ).get(pk=wc.pk)
        if wc.status == WarrantyClaim.Status.REASSIGNED:
            return {"ok": True, "status": wc.status, "already_reassigned": True}

        orig = wc.original_provider
        cat_id = getattr(orig, "category_id", None) if orig else None
        qs = Provider.objects.filter(statut=Provider.Status.VALID, disponible=True, is_task_force_b2b=False)
        if orig:
            qs = qs.exclude(pk=orig.pk)
        if cat_id:
            cat_backup = qs.filter(category_id=cat_id).order_by("-average_rating", "-fiabilite_score").first()
            backup = cat_backup or qs.order_by("-average_rating", "-fiabilite_score").first()
        else:
            backup = qs.order_by("-average_rating", "-fiabilite_score").first()

        amount = cls._compute_guarantee_amount(wc.parent_mission)
        ref = f"SAV-POOL-{wc.id}"
        if not GuaranteeReserveEntry.objects.filter(
            reference=ref, entry_type=GuaranteeReserveEntry.EntryType.DEBIT
        ).exists():
            GuaranteeReserveEntry.objects.create(
                entry_type=GuaranteeReserveEntry.EntryType.DEBIT,
                amount_fcfa=amount,
                reservation=wc.parent_mission,
                reference=ref,
                note=f"Reassignation SAV #{wc.id} ({reason}) financee par le fonds de garantie",
            )

        # Sanction artisan defaillant (deduction wallet + baisse fiabilite)
        penalty = amount
        if orig:
            orig_locked = Provider.objects.select_for_update().get(pk=orig.pk)
            solde = Decimal(str(orig_locked.solde_fcfa or 0))
            deducted = min(solde, penalty)
            if deducted > 0:
                orig_locked.solde_fcfa = solde - deducted
                WalletTransaction.objects.create(
                    provider=orig_locked,
                    tx_type=WalletTransaction.TxType.DEBIT,
                    amount_fcfa=deducted,
                    reference=ref,
                    description=f"Penalite SAV non assure ({wc.parent_mission.reference})",
                    status=WalletTransaction.TxStatus.SUCCESS,
                )
            orig_locked.fiabilite_score = max(0, int(orig_locked.fiabilite_score or 100) - 15)
            orig_locked.save(update_fields=["solde_fcfa", "fiabilite_score"])

        if wc.replacement_mission:
            wc.replacement_mission.assigned_provider = backup
            wc.replacement_mission.prestataire = backup.nom if backup else "A affecter (SAV)"
            wc.replacement_mission.prestataire_user = backup.user if backup else None
            wc.replacement_mission.save(
                update_fields=["assigned_provider", "prestataire", "prestataire_user"]
            )

        wc.assigned_provider = backup
        wc.status = WarrantyClaim.Status.REASSIGNED
        wc.reassigned_at = timezone.now()
        wc.funded_by_guarantee_pool = True
        wc.guarantee_amount_fcfa = amount
        wc.penalty_amount_fcfa = penalty
        wc.save(
            update_fields=[
                "assigned_provider",
                "status",
                "reassigned_at",
                "funded_by_guarantee_pool",
                "guarantee_amount_fcfa",
                "penalty_amount_fcfa",
            ]
        )

        if backup and backup.user_id:
            _schedule(
                [backup.user_id],
                f"Mission SAV garantie ({wc.parent_mission.reference})",
                f"Reprise SAV assignee et reglee par le Fonds de Garantie ({int(amount)} FCFA).",
                {"type": "warranty.reassigned_to_you", "claim_id": wc.id},
            )

        return {
            "ok": True,
            "status": wc.status,
            "reassigned_provider_id": backup.pk if backup else None,
            "guarantee_amount_fcfa": float(amount),
            "penalty_amount_fcfa": float(penalty),
        }

    @classmethod
    def expire_overdue_warranty_claims(cls) -> int:
        from adminpanel.models import WarrantyClaim

        now = timezone.now()
        overdue = WarrantyClaim.objects.filter(
            status=WarrantyClaim.Status.PENDING_ORIGINAL,
            deadline_at__lte=now,
        )
        reassigned = 0
        for claim in overdue:
            out = cls._reassign_via_guarantee_pool(claim, reason="timeout_4h")
            if out.get("ok"):
                reassigned += 1
        return reassigned


# =============================================================================
# 6. NOTATION BILATERALE & SCORE RISQUE CLIENT (ClientRiskProfile)
# =============================================================================


class ClientRiskService:
    """Met a jour ClientRiskProfile selon ClientRating : 2+ mauvaise foi -> Cash retire ; 1+ grave -> Suspension."""

    BAD_FAITH_TAGS = {
        "mauvaise foi",
        "annulation abusive",
        "tentative de contournement",
        "refus de paiement",
    }
    GRAVE_TAGS = {
        "comportement abusif",
        "securite",
        "agression",
        "tentative d'arnaque",
    }

    @classmethod
    @transaction.atomic
    def record_rating_and_update_risk(cls, rating_obj) -> dict[str, Any]:
        from adminpanel.models import ClientRiskProfile, UserProfile
        from adminpanel.models_v2 import ClientRating

        client_user = getattr(rating_obj, "client_user", None)
        if not client_user:
            return {"updated": False}

        all_ratings = list(ClientRating.objects.filter(client_user=client_user))
        total = len(all_ratings)
        avg = round(sum(r.note for r in all_ratings) / total, 2) if total else 5.0

        bad_faith_cnt = 0
        grave_cnt = 0
        for r in all_ratings:
            sev = (getattr(r, "severity", "") or "normal").lower()
            tags_norm = {str(t).strip().lower() for t in (getattr(r, "tags", None) or [])}
            if sev == "grave" or bool(tags_norm & cls.GRAVE_TAGS):
                grave_cnt += 1
            elif sev == "bad_faith" or bool(tags_norm & cls.BAD_FAITH_TAGS):
                bad_faith_cnt += 1

        up = UserProfile.objects.filter(user=client_user).first()
        profile, _ = ClientRiskProfile.objects.get_or_create(
            user=client_user,
            defaults={"phone_key": up.phone_e164 if up else ""},
        )
        profile.rating_count = total
        profile.average_rating = avg
        profile.bad_faith_count = bad_faith_cnt
        profile.grave_report_count = grave_cnt

        if bad_faith_cnt >= 2 or grave_cnt >= 1:
            profile.cash_disabled = True
        if grave_cnt >= 1:
            profile.suspended = True
            profile.last_incident_reason = (rating_obj.commentaire or "Signalement grave prestataire")[:500]
            if up and up.active:
                up.active = False
                up.save(update_fields=["active"])
            if client_user.is_active:
                client_user.is_active = False
                client_user.save(update_fields=["is_active"])
        profile.save()

        return {
            "updated": True,
            "cash_disabled": profile.cash_disabled,
            "suspended": profile.suspended,
            "bad_faith_count": profile.bad_faith_count,
            "grave_report_count": profile.grave_report_count,
            "average_rating": profile.average_rating,
        }

    @staticmethod
    def get_risk_flags(user) -> dict[str, Any]:
        from adminpanel.models import ClientRiskProfile

        if not user or not getattr(user, "id", None):
            return {"cash_disabled": False, "suspended": False, "bad_faith_count": 0}
        prof = ClientRiskProfile.objects.filter(user=user).first()
        if not prof:
            return {"cash_disabled": False, "suspended": False, "bad_faith_count": 0}
        return {
            "cash_disabled": bool(prof.cash_disabled),
            "suspended": bool(prof.suspended),
            "bad_faith_count": int(prof.bad_faith_count or 0),
            "grave_report_count": int(prof.grave_report_count or 0),
        }
