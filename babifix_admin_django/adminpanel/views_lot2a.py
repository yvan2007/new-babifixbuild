"""
Endpoints API Lot 2A BABIFIX : Cœur Terrain & Prix.

Expose :
  - Kanban dynamique & apercu prix artisan / garde-fou +60 %
  - Calendrier Day/Week/Month, blocages manuels, urgent toggle & flux iCal (.ics)
  - Avenants sur place (MissionAmendment) & reponse client
  - Reclamations SAV / Garantie 7-14j (WarrantyClaim, priorite 4h)
  - Check-out double QR (TIME_SERVICE) & statut risque client (Cash gating)
"""

import json
import logging
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .auth import require_api_auth
from .models import (
    CalendarBlock,
    MissionAmendment,
    Provider,
    Reservation,
    WarrantyClaim,
)
from .services.calendar_service import CalendarService
from .services.lot2a_terrain_service import (
    ClientRiskService,
    MissionAmendmentService,
    WarrantyClaimService,
    compute_kanban_urgency,
    evaluate_price_guardrail,
    format_artisan_net_breakdown,
    get_workflow_template_spec,
    map_reservation_to_kanban_column,
)
from .services.wallet_service import _get_effective_commission_rate

logger = logging.getLogger(__name__)


def _parse_json(request) -> tuple[dict | None, JsonResponse | None]:
    try:
        return json.loads(request.body.decode("utf-8") or "{}"), None
    except json.JSONDecodeError:
        return None, JsonResponse({"error": "invalid_json"}, status=400)


def _get_provider_for_user(user_id: int) -> Provider | None:
    return Provider.objects.select_related("category").filter(user_id=user_id).first()


def _get_api_user(request) -> User | None:
    uid = getattr(request, "api_user_id", None)
    if not uid:
        return None
    return User.objects.filter(pk=int(uid)).first()


def _serialize_amendment(am: MissionAmendment) -> dict:
    return {
        "id": am.id,
        "reservation_reference": am.reservation.reference if am.reservation_id else "",
        "description": am.description,
        "line_a_parts_fcfa": float(am.line_a_parts or 0),
        "line_b_labor_fcfa": float(am.line_b_labor or 0),
        "total_extra_fcfa": float((am.line_a_parts or 0) + (am.line_b_labor or 0)),
        "proof_media_url": am.proof_media_url,
        "status": am.status,
        "hardware_pickup_code": am.hardware_disbursement.pickup_code if am.hardware_disbursement_id else "",
        "responded_at": am.responded_at.isoformat() if am.responded_at else None,
        "created_at": am.created_at.isoformat(),
    }


def _serialize_warranty_claim(wc: WarrantyClaim) -> dict:
    return {
        "id": wc.id,
        "parent_reference": wc.parent_mission.reference if wc.parent_mission_id else "",
        "replacement_reference": wc.replacement_mission.reference if wc.replacement_mission_id else "",
        "description": wc.description,
        "proof_video_url": wc.proof_video_url,
        "status": wc.status,
        "deadline_at": wc.deadline_at.isoformat() if wc.deadline_at else None,
        "accepted_at": wc.accepted_at.isoformat() if wc.accepted_at else None,
        "reassigned_at": wc.reassigned_at.isoformat() if wc.reassigned_at else None,
        "funded_by_guarantee_pool": bool(wc.funded_by_guarantee_pool),
        "guarantee_amount_fcfa": float(wc.guarantee_amount_fcfa or 0),
        "penalty_amount_fcfa": float(wc.penalty_amount_fcfa or 0),
        "created_at": wc.created_at.isoformat(),
    }


# -----------------------------------------------------------------------------
# 1. Kanban dynamique & Apercu prix temps reel artisan
# -----------------------------------------------------------------------------

@require_GET
@require_api_auth(["prestataire"])
def api_prestataire_kanban_config(request):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    force_b2b = (
        request.GET.get("b2b") in ("1", "true", "True")
        and bool(getattr(provider, "is_task_force_b2b", False))
    )
    is_b2b_ctx = force_b2b or (
        bool(getattr(provider, "is_task_force_b2b", False)) and request.GET.get("b2b") not in ("0", "false", "False") and not provider.category
    )
    spec = get_workflow_template_spec(provider.category, is_b2b=is_b2b_ctx)

    missions = (
        Reservation.objects.select_related("pro_site", "assigned_provider__category")
        .filter(assigned_provider=provider)
        .exclude(statut=Reservation.Status.CANCELLED)
        .order_by("-created_at")[:50]
    )
    items = []
    counts = [0] * len(spec["columns"])
    for m in missions:
        m_spec = get_workflow_template_spec(
            getattr(m.assigned_provider, "category", None),
            is_b2b=bool(getattr(m, "pro_site_id", None)),
        )
        col_idx, col_label = map_reservation_to_kanban_column(m, spec if not m.pro_site_id else m_spec)
        if not m.pro_site_id and col_idx < len(counts):
            counts[col_idx] += 1
        items.append({
            "reference": m.reference,
            "title": m.title,
            "statut": m.statut,
            "workflow_template": m_spec["template"],
            "column_index": col_idx,
            "column_label": col_label,
            "urgency_badge": compute_kanban_urgency(m),
            "is_b2b": bool(m.pro_site_id),
        })

    return JsonResponse({
        "ok": True,
        "spec": spec,
        "column_counts": counts,
        "missions": items,
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_price_preview(request):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    payload, err = _parse_json(request)
    if err:
        return err

    line_a = Decimal(str(payload.get("line_a_parts", payload.get("total_fournitures", 0)) or 0))
    line_b = Decimal(str(payload.get("line_b_labor", payload.get("total_main_oeuvre", 0)) or 0))
    f_mode = str(payload.get("fournitures_mode") or "QUINCAILLERIE").upper()
    desc = str(payload.get("description", "") or "")
    justif = str(payload.get("guardrail_justification", "") or "")

    eff_pct = int((_get_effective_commission_rate(provider) * Decimal("100")).quantize(Decimal("1")))
    net_info = format_artisan_net_breakdown(
        line_a_parts=line_a,
        line_b_labor=line_b,
        commission_rate_pct=eff_pct,
        fournitures_mode=f_mode,
    )
    guardrail = evaluate_price_guardrail(
        category_id=provider.category_id,
        total_ttc=line_a + line_b,
        description=desc,
        justification=justif,
        ville=provider.ville or "Abidjan",
    )
    spec = get_workflow_template_spec(provider.category)
    return JsonResponse({
        "ok": True,
        "breakdown": net_info,
        "guardrail": guardrail,
        "workflow_template": spec["template"],
        "hide_line_a": bool(spec["hide_line_a"]),
    })


# -----------------------------------------------------------------------------
# 2. Calendrier Jour/Semaine/Mois, Blocages, Urgent toggle, Flux iCal (.ics)
# -----------------------------------------------------------------------------

@require_GET
@require_api_auth(["prestataire"])
def api_prestataire_calendar(request):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    view_mode = (request.GET.get("view") or "week").lower()
    raw_date = (request.GET.get("date") or "").strip()
    target_day = None
    if raw_date:
        try:
            target_day = date.fromisoformat(raw_date)
        except ValueError:
            return JsonResponse({"error": "invalid_date"}, status=400)

    data = CalendarService.get_colored_calendar(provider, view_mode=view_mode, target_date=target_day)
    ical_path = f"/api/prestataire/calendar/{data['ical_token']}.ics"
    data["ical_path"] = ical_path
    data["ical_url"] = request.build_absolute_uri(ical_path)
    return JsonResponse({"ok": True, **data})


@csrf_exempt
@require_http_methods(["POST", "DELETE"])
@require_api_auth(["prestataire"])
def api_prestataire_calendar_blocks(request, block_id: int | None = None):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    if request.method == "DELETE":
        blk = CalendarBlock.objects.filter(pk=block_id, provider=provider).first()
        if not blk:
            return JsonResponse({"error": "not_found"}, status=404)
        blk.is_active = False
        blk.save(update_fields=["is_active"])
        return JsonResponse({"ok": True, "deleted_id": blk.id})

    payload, err = _parse_json(request)
    if err:
        return err

    raw_start = (payload.get("start_at") or "").strip()
    raw_end = (payload.get("end_at") or "").strip()
    if not raw_start or not raw_end:
        return JsonResponse({"error": "start_end_required"}, status=400)
    try:
        start_dt = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(raw_end.replace("Z", "+00:00"))
        if timezone.is_naive(start_dt):
            start_dt = timezone.make_aware(start_dt)
        if timezone.is_naive(end_dt):
            end_dt = timezone.make_aware(end_dt)
    except ValueError:
        return JsonResponse({"error": "invalid_datetime"}, status=400)

    try:
        buf = int(payload.get("buffer_minutes", 30) or 30)
    except (TypeError, ValueError):
        buf = 30

    if CalendarService.has_conflict_with_buffer(provider, start_dt, end_dt, buffer_minutes=buf):
        return JsonResponse(
            {
                "error": "calendar_conflict_with_buffer",
                "detail": "Ce creneau chevauche un rendez-vous ou sa marge de trajet (30-45 min).",
            },
            status=409,
        )

    try:
        blk = CalendarService.create_manual_block(
            provider,
            start_dt,
            end_dt,
            title=str(payload.get("title") or "Creneau personnel bloque"),
            buffer_minutes=buf,
            notes=str(payload.get("notes") or ""),
        )
    except ValueError as exc:
        return JsonResponse({"error": "invalid_range", "detail": str(exc)}, status=400)

    return JsonResponse({
        "ok": True,
        "block": {
            "id": blk.id,
            "title": blk.title,
            "block_type": blk.block_type,
            "color_code": blk.color_code,
            "start_at": blk.start_at.isoformat(),
            "end_at": blk.end_at.isoformat(),
            "buffer_minutes": blk.buffer_minutes,
        },
    }, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_urgent_online(request):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    payload, err = _parse_json(request)
    if err:
        return err

    if "is_urgent_online" in payload:
        target = bool(payload.get("is_urgent_online"))
    else:
        target = not bool(provider.is_urgent_online)
    provider.is_urgent_online = target
    provider.save(update_fields=["is_urgent_online"])
    return JsonResponse({"ok": True, "is_urgent_online": provider.is_urgent_online})


@require_GET
def public_provider_ical_feed(request, ical_token: str):
    tok = (ical_token or "").strip()
    if len(tok) < 16:
        return HttpResponse("Not found", status=404)
    provider = Provider.objects.filter(ical_token=tok).first()
    if not provider:
        return HttpResponse("Not found", status=404)
    ics = CalendarService.build_ical_feed(provider)
    resp = HttpResponse(ics, content_type="text/calendar; charset=utf-8")
    resp["Content-Disposition"] = f'inline; filename="babifix-agenda-{provider.pk}.ics"'
    return resp


# -----------------------------------------------------------------------------
# 3. Avenants sur place (MissionAmendment)
# -----------------------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_create_amendment(request, reference: str):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    payload, err = _parse_json(request)
    if err:
        return err

    out = MissionAmendmentService.create_amendment(
        reservation=res,
        provider=provider,
        line_a_parts=payload.get("line_a_parts", 0),
        line_b_labor=payload.get("line_b_labor", 0),
        description=str(payload.get("description", "") or ""),
        proof_media_url=str(payload.get("proof_media_url", "") or ""),
    )
    if not out.get("ok"):
        code = 403 if out.get("error") == "forbidden" else 400
        return JsonResponse({"error": out.get("error")}, status=code)

    return JsonResponse({"ok": True, "amendment": _serialize_amendment(out["amendment"])}, status=201)


@require_GET
@require_api_auth(["client", "prestataire", "admin"])
def api_reservation_amendments(request, reference: str):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    uid = int(request.api_user_id)
    role = getattr(request, "api_role", "")
    is_client = res.client_user_id == uid
    is_presta = res.assigned_provider and res.assigned_provider.user_id == uid
    if role != "admin" and not is_client and not is_presta:
        return JsonResponse({"error": "forbidden"}, status=403)

    rows = [_serialize_amendment(a) for a in res.amendments.select_related("hardware_disbursement", "reservation")]
    return JsonResponse({"ok": True, "amendments": rows})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_respond_amendment(request, amendment_id: int):
    am = MissionAmendment.objects.select_related("reservation", "provider").filter(pk=amendment_id).first()
    if not am:
        return JsonResponse({"error": "not_found"}, status=404)

    payload, err = _parse_json(request)
    if err:
        return err

    decision = str(payload.get("decision", "") or "")
    client_user = _get_api_user(request)
    if not client_user:
        return JsonResponse({"error": "unauthorized"}, status=401)
    out = MissionAmendmentService.respond_amendment(
        amendment=am,
        client_user=client_user,
        decision=decision,
    )
    if not out.get("ok"):
        code = 403 if out.get("error") == "forbidden" else 400
        return JsonResponse({"error": out.get("error")}, status=code)

    am.refresh_from_db()
    return JsonResponse({**out, "amendment": _serialize_amendment(am)})


# -----------------------------------------------------------------------------
# 4. SAV / Garantie 7-14 jours (WarrantyClaim)
# -----------------------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_create_warranty_claim(request, reference: str):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    payload, err = _parse_json(request)
    if err:
        return err

    client_user = _get_api_user(request)
    if not client_user:
        return JsonResponse({"error": "unauthorized"}, status=401)
    out = WarrantyClaimService.create_claim(
        reservation=res,
        client_user=client_user,
        proof_video_url=str(payload.get("proof_video_url", "") or ""),
        description=str(payload.get("description", "") or ""),
    )
    if not out.get("ok"):
        code = 403 if out.get("error") == "forbidden" else 400
        return JsonResponse({"error": out.get("error")}, status=code)

    return JsonResponse(
        {
            "ok": True,
            "warranty_claim": _serialize_warranty_claim(out["claim"]),
            "replacement_reference": out["replacement_mission"].reference,
        },
        status=201,
    )


@require_GET
@require_api_auth(["prestataire"])
def api_prestataire_list_warranty_claims(request):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    claims = WarrantyClaim.objects.select_related("parent_mission", "replacement_mission").filter(
        original_provider=provider
    )
    return JsonResponse({"ok": True, "claims": [_serialize_warranty_claim(c) for c in claims]})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_respond_warranty_claim(request, claim_id: int):
    provider = _get_provider_for_user(int(request.api_user_id))
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    claim = WarrantyClaim.objects.filter(pk=claim_id).first()
    if not claim:
        return JsonResponse({"error": "not_found"}, status=404)

    payload, err = _parse_json(request)
    if err:
        return err

    out = WarrantyClaimService.respond_claim(
        claim=claim,
        provider=provider,
        decision=str(payload.get("decision", "") or ""),
    )
    if not out.get("ok"):
        code = 403 if out.get("error") == "forbidden" else 400
        return JsonResponse({"error": out.get("error")}, status=code)

    claim.refresh_from_db()
    return JsonResponse({**out, "warranty_claim": _serialize_warranty_claim(claim)})


# -----------------------------------------------------------------------------
# 5. Double QR Check-out (TIME_SERVICE) & Client Risk Flags (Cash Gating)
# -----------------------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_checkout_qr(request, reference: str):
    """Double QR Check-out obligatoire pour TIME_SERVICE : calcule les heures supp."""
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if res.client_user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    if not res.arrival_qr_verified:
        return JsonResponse({"error": "arrival_qr_required_first"}, status=400)

    payload, err = _parse_json(request)
    if err:
        return err

    qr_code = str(payload.get("arrival_qr_code") or payload.get("qr_code") or "").strip()
    if qr_code and res.arrival_qr_code and qr_code != res.arrival_qr_code:
        return JsonResponse({"error": "invalid_qr_code", "detail": "QR Code de depart non reconnu pour cette mission."}, status=400)
    try:
        expected_hours = float(payload.get("expected_hours", 8) or 8)
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid_expected_hours"}, status=400)
    if expected_hours <= 0 or expected_hours > 240:
        expected_hours = 8.0
    now = timezone.now()
    overtime_min = 0
    if res.intervention_started_at:
        elapsed_min = max(0, int((now - res.intervention_started_at).total_seconds() // 60))
        planned_min = int(expected_hours * 60)
        if elapsed_min > planned_min:
            overtime_min = elapsed_min - planned_min

    res.checkout_qr_verified = True
    res.checkout_qr_verified_at = now
    res.overtime_minutes = overtime_min
    res.save(update_fields=["checkout_qr_verified", "checkout_qr_verified_at", "overtime_minutes"])

    return JsonResponse({
        "ok": True,
        "checkout_qr_verified": True,
        "checkout_qr_verified_at": now.isoformat(),
        "overtime_minutes": overtime_min,
    })


@require_GET
@require_api_auth(["client"])
def api_client_risk_status(request):
    flags = ClientRiskService.get_risk_flags(_get_api_user(request))
    return JsonResponse({"ok": True, **flags})
