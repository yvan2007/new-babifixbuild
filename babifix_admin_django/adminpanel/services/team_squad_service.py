"""Service Metier Grands Batiments Multi-Intervenants & Chef d'Equipe / Escouade.

Couvre :
1. Chef d'Equipe & Apprentis par palier d'abonnement :
   - Standard (Gratuit) : max 1 apprenti valide (CNI + photo Admin), presence patron OBLIGATOIRE
   - Pro Silver         : max 3 assistants valides, presence chef d'equipe OBLIGATOIRE
   - Pro Gold           : max 5 assistants + delegation senior autonome (propre QR + sous-compte)
   - Regle intangible   : zero inconnu non enregistre sur chantier.
2. Escouade Babifix (Many-to-Many) :
   - Plusieurs artisans sur une meme mission, QR individuel par artisan, credit Wallet individuel
     selon forfait_fcfa ou quote_part_pct (conservation stricte de la masse nette).
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

from ..models import (
    AdminAuditLog,
    MissionSquadMember,
    Notification,
    Provider,
    ProviderAssistant,
    Reservation,
    WalletTransaction,
)

logger = logging.getLogger(__name__)


def _public_person_name(full_name: str) -> str:
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return "Assistant"
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[1][0].upper()}."


def serialize_assistant(assistant: ProviderAssistant, *, include_private: bool = False) -> dict[str, Any]:
    from ..views_verify import sign_wallet_qr_code

    data: dict[str, Any] = {
        "id": assistant.pk,
        "provider_id": assistant.provider_id,
        "public_name": _public_person_name(assistant.full_name),
        "photo_url": assistant.photo_url or "",
        "role": assistant.role,
        "role_label": assistant.get_role_display(),
        "status": assistant.status,
        "status_label": assistant.get_status_display(),
        "is_active": bool(assistant.is_active),
        "qr_code": sign_wallet_qr_code("assistant", assistant.pk) if assistant.status == ProviderAssistant.Status.APPROVED else "",
        "requires_patron": assistant.role != ProviderAssistant.Role.DELEGUE_SENIOR,
        "approved_at": assistant.approved_at.isoformat() if assistant.approved_at else None,
        "created_at": assistant.created_at.isoformat() if assistant.created_at else None,
    }
    if include_private:
        data["full_name"] = assistant.full_name
        cni = (assistant.cni_number or "").strip()
        data["cni_masked"] = (f"***{cni[-4:]}" if len(cni) >= 4 else "***") if cni else ""
        data["cni_number"] = cni
        data["cni_recto_url"] = assistant.cni_recto_url or ""
        data["phone"] = assistant.phone or ""
        data["rejection_reason"] = assistant.rejection_reason or ""
        data["has_delegated_account"] = bool(assistant.delegated_user_id)
    return data


def list_provider_team(provider: Provider, *, include_private: bool = True) -> dict[str, Any]:
    policy = provider.get_assistant_policy()
    qs = provider.assistants.filter(is_active=True).order_by("-created_at")
    items = [serialize_assistant(a, include_private=include_private) for a in qs]
    used_slots = qs.filter(
        status__in=[ProviderAssistant.Status.PENDING, ProviderAssistant.Status.APPROVED]
    ).count()
    return {
        "policy": policy,
        "used_slots": used_slots,
        "remaining_slots": max(0, policy["max_assistants"] - used_slots),
        "assistants": items,
    }


@transaction.atomic
def add_assistant(
    provider: Provider,
    *,
    full_name: str,
    cni_number: str = "",
    cni_recto_url: str = "",
    photo_url: str = "",
    phone: str = "",
    role: str = ProviderAssistant.Role.APPRENTI,
) -> dict[str, Any]:
    clean_name = (full_name or "").strip()[:160]
    if not clean_name:
        return {"error": "full_name_required", "detail": "Le nom complet de l'assistant est requis."}

    clean_cni = (cni_number or "").strip()[:64]
    clean_cni_url = (cni_recto_url or "").strip()
    clean_photo = (photo_url or "").strip()
    if not (clean_cni or clean_cni_url):
        return {"error": "cni_required", "detail": "Numero ou photo CNI obligatoire pour tout assistant."}
    if not clean_photo:
        return {"error": "photo_required", "detail": "Photo d'identite obligatoire pour l'affichage sur QR Code."}

    policy = provider.get_assistant_policy()
    clean_role = (role or ProviderAssistant.Role.APPRENTI).strip().upper()
    if clean_role not in (ProviderAssistant.Role.APPRENTI, ProviderAssistant.Role.DELEGUE_SENIOR):
        return {"error": "invalid_role", "detail": "Role invalide."}

    if clean_role == ProviderAssistant.Role.DELEGUE_SENIOR and not policy["can_delegate_senior"]:
        return {
            "error": "gold_tier_required",
            "detail": "La delegation autonome d'un technicien senior est reservee au palier Pro Gold.",
        }

    used_slots = provider.assistants.filter(
        is_active=True,
        status__in=[ProviderAssistant.Status.PENDING, ProviderAssistant.Status.APPROVED],
    ).count()
    if used_slots >= policy["max_assistants"]:
        return {
            "error": "assistant_quota_reached",
            "tier": policy["tier"],
            "max_assistants": policy["max_assistants"],
            "detail": (
                f"Plafond atteint pour votre palier ({policy['tier'].upper()} : "
                f"{policy['max_assistants']} assistant(s) maximum)."
            ),
        }

    assistant = ProviderAssistant.objects.create(
        provider=provider,
        full_name=clean_name,
        cni_number=clean_cni,
        cni_recto_url=clean_cni_url,
        photo_url=clean_photo,
        phone=(phone or "").strip()[:32],
        role=clean_role,
        status=ProviderAssistant.Status.PENDING,
        is_active=True,
    )
    return {"ok": True, "assistant": serialize_assistant(assistant, include_private=True), "policy": policy}


@transaction.atomic
def admin_review_assistant(
    assistant: ProviderAssistant,
    *,
    admin_user=None,
    approve: bool = True,
    reason: str = "",
) -> dict[str, Any]:
    now = timezone.now()
    if approve:
        if assistant.role == ProviderAssistant.Role.DELEGUE_SENIOR:
            policy = assistant.provider.get_assistant_policy()
            if not policy["can_delegate_senior"]:
                return {
                    "error": "gold_tier_required",
                    "detail": "Le titulaire doit etre Pro Gold actif pour valider une delegation senior.",
                }
        assistant.status = ProviderAssistant.Status.APPROVED
        assistant.rejection_reason = ""
        assistant.approved_by = admin_user
        assistant.approved_at = now
        assistant.save(update_fields=["status", "rejection_reason", "approved_by", "approved_at"])
        if assistant.provider.user_id:
            Notification.objects.create(
                user_id=assistant.provider.user_id,
                title="Assistant valide sur votre equipe",
                body=f"{assistant.full_name} est approuve(e) et apparait desormais sur votre QR Code groupe.",
                notif_type=Notification.NotifType.VALIDATION,
            )
    else:
        assistant.status = ProviderAssistant.Status.REJECTED
        assistant.rejection_reason = (reason or "Piece non conforme")[:255]
        assistant.approved_by = admin_user
        assistant.approved_at = now
        assistant.save(update_fields=["status", "rejection_reason", "approved_by", "approved_at"])

    AdminAuditLog.objects.create(
        admin_user=admin_user,
        action=AdminAuditLog.ActionType.OTHER,
        target_type="ProviderAssistant",
        target_id=assistant.pk,
        target_label=assistant.full_name,
        details={"approved": bool(approve), "provider_id": assistant.provider_id, "reason": assistant.rejection_reason},
    )
    return {"ok": True, "assistant": serialize_assistant(assistant, include_private=True)}


@transaction.atomic
def assign_squad_members(
    reservation: Reservation,
    members_spec: list[dict[str, Any]],
) -> dict[str, Any]:
    """Configure une mission en mode Escouade Babifix (Many-to-Many) avec repartition claire.

    members_spec: [{"provider_id": int, "role": "CHEF"|"MEMBRE", "forfait_fcfa": 0, "quote_part_pct": 50}, ...]
    """
    from ..views_verify import sign_wallet_qr_code

    if not members_spec:
        return {"error": "members_required", "detail": "Ajoutez au moins un artisan a l'escouade."}

    seen_ids: set[int] = set()
    created_rows: list[MissionSquadMember] = []
    MissionSquadMember.objects.filter(reservation=reservation).delete()

    first_provider = None
    for idx, item in enumerate(members_spec):
        pid = item.get("provider_id")
        if not str(pid).isdigit():
            return {"error": "invalid_provider_id"}
        pid_int = int(pid)
        if pid_int in seen_ids:
            continue
        prov = Provider.objects.filter(pk=pid_int, is_deleted=False, statut=Provider.Status.VALID).first()
        if not prov:
            return {"error": "provider_not_found_or_invalid", "provider_id": pid_int}
        seen_ids.add(pid_int)
        if first_provider is None:
            first_provider = prov
        role = str(item.get("role") or (MissionSquadMember.Role.CHEF if idx == 0 else MissionSquadMember.Role.MEMBRE)).upper()
        if role not in (MissionSquadMember.Role.CHEF, MissionSquadMember.Role.MEMBRE):
            role = MissionSquadMember.Role.MEMBRE
        forfait = Decimal(str(item.get("forfait_fcfa") or 0))
        pct = Decimal(str(item.get("quote_part_pct") or 0))
        qr_tok = sign_wallet_qr_code("squad", f"{reservation.reference}:{prov.pk}")
        m = MissionSquadMember.objects.create(
            reservation=reservation,
            provider=prov,
            role=role,
            forfait_fcfa=max(Decimal("0"), forfait),
            quote_part_pct=max(Decimal("0"), pct),
            arrival_qr_token=qr_tok,
        )
        created_rows.append(m)

    reservation.team_mode = "escouade"
    if reservation.assigned_provider_id is None and first_provider is not None:
        reservation.assigned_provider = first_provider
        reservation.prestataire = first_provider.nom
        reservation.prestataire_user = first_provider.user
    reservation.save(update_fields=["team_mode", "assigned_provider", "prestataire", "prestataire_user"])
    return {
        "ok": True,
        "reference": reservation.reference,
        "team_mode": reservation.team_mode,
        "members": [
            {
                "id": m.pk,
                "provider_id": m.provider_id,
                "provider_nom": m.provider.nom,
                "role": m.role,
                "forfait_fcfa": float(m.forfait_fcfa),
                "quote_part_pct": float(m.quote_part_pct),
                "arrival_qr_token": m.arrival_qr_token,
                "arrival_qr_verified": bool(m.arrival_qr_verified),
            }
            for m in created_rows
        ],
    }


def distribute_squad_earnings(
    reservation: Reservation,
    total_net: Decimal,
    total_commission: Decimal,
    *,
    tx_description_prefix: str = "Libération escrow escouade",
) -> list[dict[str, Any]]:
    """Repartit le net de la mission entre tous les membres de l'Escouade (conservation stricte).

    Appele uniquement depuis un bloc @transaction.atomic (EscrowService.release_funds ou B2BService).
    """
    members = list(
        MissionSquadMember.objects.select_related("provider")
        .select_for_update()
        .filter(reservation=reservation)
        .order_by("id")
    )
    if not members or total_net <= 0:
        return []

    net_int = total_net.quantize(Decimal("1"))
    forfaits = [max(Decimal("0"), Decimal(str(m.forfait_fcfa or 0))) for m in members]
    sum_forfaits = sum(forfaits, Decimal("0"))

    shares: list[Decimal] = []
    if sum_forfaits > 0:
        # Repartition par forfaits declares (plafonnee/proportionnee au net reel si depassement)
        if sum_forfaits <= net_int:
            shares = [f.quantize(Decimal("1")) for f in forfaits]
            rem = net_int - sum(shares, Decimal("0"))
            # Attribuer le reliquat au Chef d'equipe (ou premier membre) s'il n'avait pas de forfait fixe > 0
            chef_idx = next((i for i, m in enumerate(members) if m.role == MissionSquadMember.Role.CHEF), 0)
            shares[chef_idx] += rem
        else:
            allocated = Decimal("0")
            for i, f in enumerate(forfaits):
                if i == len(forfaits) - 1:
                    shares.append(max(Decimal("0"), net_int - allocated))
                else:
                    part = (net_int * f / sum_forfaits).quantize(Decimal("1"))
                    shares.append(part)
                    allocated += part
    else:
        pcts = [max(Decimal("0"), Decimal(str(m.quote_part_pct or 0))) for m in members]
        sum_pcts = sum(pcts, Decimal("0"))
        if sum_pcts <= 0:
            pcts = [Decimal("100") / Decimal(len(members)) for _ in members]
            sum_pcts = sum(pcts, Decimal("0"))
        allocated = Decimal("0")
        for i, p in enumerate(pcts):
            if i == len(pcts) - 1:
                shares.append(max(Decimal("0"), net_int - allocated))
            else:
                part = (net_int * p / sum_pcts).quantize(Decimal("1"))
                shares.append(part)
                allocated += part

    payouts = []
    now = timezone.now()
    for member, share in zip(members, shares):
        prov = Provider.objects.select_for_update().get(pk=member.provider_id)
        if share > 0:
            prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + share
            prov.save(update_fields=["solde_fcfa"])
            WalletTransaction.objects.create(
                provider=prov,
                tx_type="credit",
                amount_fcfa=share,
                reference=reservation.reference,
                description=f"{tx_description_prefix} ({member.role}) : {reservation.reference}",
                status="success",
            )
        member.wallet_credited_fcfa = share
        member.wallet_credited_at = now
        member.save(update_fields=["wallet_credited_fcfa", "wallet_credited_at"])
        payouts.append({
            "provider_id": prov.pk,
            "provider_nom": prov.nom,
            "role": member.role,
            "amount_fcfa": float(share),
            "new_balance": float(prov.solde_fcfa),
        })
    return payouts
