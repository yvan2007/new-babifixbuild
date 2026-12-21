"""
Endpoints API Lot 2B BABIFIX : Monetisation, Smart IA, Grand Livre/RBAC, Standards & Diaspora.
"""

import json
import logging
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .auth import require_api_auth
from .models import (
    AffiliatePartner,
    DiasporaWatchSubscription,
    DiasporaWatchVisitReport,
    HardwareDisbursement,
    LedgerEntry,
    LiveTrackingSession,
    PendingFinancialApproval,
    PlatformConfig,
    PropertyEquipmentLog,
    Provider,
    Reservation,
    SeasonalBundle,
    SeasonalBundleSubscription,
    WalletVoucher,
)
from .services.lot2b_ledger_rbac_service import (
    LeakageDetectorService,
    LedgerService,
    RbacService,
    anonymize_user_artci,
    generate_signed_kyc_url,
    verify_signed_kyc_url,
)
from .services.lot2b_monetisation_service import (
    AffiliateService,
    SeasonalBundleService,
    apply_surge_on_line_b,
    compute_active_surge_pct,
    monthly_hardware_reconciliation,
)
from .services.lot2b_smart_diaspora_service import (
    LiveTrackingService,
    VoiceDiagnosticService,
    apply_voucher_to_line_b,
    generate_diaspora_watch_report_pdf,
    record_diaspora_key_event,
    trigger_sos_panic,
    verify_onsite_pin,
)

logger = logging.getLogger(__name__)


def _parse_json(request) -> tuple[dict | None, JsonResponse | None]:
    try:
        return json.loads(request.body.decode("utf-8") or "{}"), None
    except json.JSONDecodeError:
        return None, JsonResponse({"error": "invalid_json"}, status=400)


def _api_user(request):
    from django.contrib.auth.models import User

    uid = getattr(request, "api_user_id", None)
    return User.objects.filter(pk=int(uid)).first() if uid else None


def _require_rbac(request, capability: str) -> JsonResponse | None:
    user = _api_user(request)
    if not user or not RbacService.has_permission(user, capability):
        return JsonResponse({"error": "rbac_forbidden", "required": capability}, status=403)
    return None


# -----------------------------------------------------------------------------
# 1. Monetisation : Quincailleries, Surge Ligne B, Gardiens, SeasonalBundles
# -----------------------------------------------------------------------------

@require_GET
@require_api_auth(["admin"])
def api_admin_hardware_reconciliation(request):
    err = _require_rbac(request, "hardware_payouts")
    if err:
        return err
    now = timezone.localdate()
    year = int(request.GET.get("year") or now.year)
    month = int(request.GET.get("month") or now.month)
    rows = monthly_hardware_reconciliation(year, month)
    return JsonResponse({"ok": True, "year": year, "month": month, "partners": rows})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def api_surge_preview(request):
    line_a = Decimal("0")
    line_b = Decimal("0")
    express_2h = False
    if request.method == "POST":
        payload, err = _parse_json(request)
        if err:
            return err
        line_a = Decimal(str(payload.get("line_a_parts", 0) or 0))
        line_b = Decimal(str(payload.get("line_b_labor", 0) or 0))
        express_2h = bool(payload.get("is_express_2h", False))
    else:
        express_2h = request.GET.get("express") in ("1", "true", "True")

    surge_info = compute_active_surge_pct(is_express_2h=express_2h)
    applied = apply_surge_on_line_b(line_a, line_b, surge_info["surge_pct"])
    return JsonResponse({
        "ok": True,
        "surge_pct": surge_info["surge_pct"],
        "rules": surge_info["rules"],
        "line_a_fcfa": float(applied["line_a"]),
        "line_b_base_fcfa": float(applied["line_b_base"]),
        "surge_amount_fcfa": float(applied["surge_amount"]),
        "line_b_total_fcfa": float(applied["line_b_total"]),
    })


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["admin"])
def api_admin_affiliates(request):
    err = _require_rbac(request, "missions")
    if err and _require_rbac(request, "b2b"):
        return err
    if request.method == "GET":
        rows = [
            {
                "id": a.id,
                "name": a.name,
                "role_label": a.role_label,
                "residence_name": a.residence_name,
                "phone_wave": a.phone_wave,
                "short_code": a.short_code,
                "qr_payload": a.qr_payload,
                "bonus_fcfa": float(a.bonus_fcfa),
                "tenant_discount_fcfa": float(a.tenant_discount_fcfa),
            }
            for a in AffiliatePartner.objects.filter(is_active=True)[:100]
        ]
        return JsonResponse({"ok": True, "affiliates": rows})

    payload, perr = _parse_json(request)
    if perr:
        return perr
    name = str(payload.get("name", "") or "").strip()
    phone = str(payload.get("phone_wave", "") or "").strip()
    if not name or not phone:
        return JsonResponse({"error": "name_and_phone_wave_required"}, status=400)
    a = AffiliateService.register_partner(
        name=name,
        phone_wave=phone,
        role_label=str(payload.get("role_label", "Gardien") or "Gardien"),
        residence_name=str(payload.get("residence_name", "") or ""),
        bonus_fcfa=Decimal(str(payload.get("bonus_fcfa", 1500) or 1500)),
    )
    return JsonResponse(
        {"ok": True, "id": a.id, "short_code": a.short_code, "qr_payload": a.qr_payload},
        status=201,
    )


@require_GET
@require_api_auth(["client"])
def api_client_seasonal_bundles(request):
    bundles = [
        {
            "id": b.id,
            "title": b.title,
            "description": b.description,
            "price_fcfa": float(b.price_fcfa),
            "normal_price_fcfa": float(b.normal_price_fcfa),
            "total_coupons": b.total_coupons,
            "validity_months": b.validity_months,
            "offpeak_only": b.offpeak_only,
        }
        for b in SeasonalBundle.objects.filter(is_active=True)
    ]
    user = _api_user(request)
    subs = [
        {
            "id": s.id,
            "bundle_title": s.bundle.title,
            "remaining_coupons": s.remaining_coupons,
            "expires_at": s.expires_at.isoformat(),
        }
        for s in SeasonalBundleSubscription.objects.select_related("bundle").filter(user=user)
    ]
    return JsonResponse({"ok": True, "bundles": bundles, "subscriptions": subs})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_purchase_bundle(request, bundle_id: int):
    bundle = SeasonalBundle.objects.filter(pk=bundle_id, is_active=True).first()
    if not bundle:
        return JsonResponse({"error": "not_found"}, status=404)
    sub = SeasonalBundleService.purchase(_api_user(request), bundle)
    return JsonResponse({
        "ok": True,
        "subscription_id": sub.id,
        "remaining_coupons": sub.remaining_coupons,
        "expires_at": sub.expires_at.isoformat(),
    }, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_redeem_bundle(request):
    payload, err = _parse_json(request)
    if err:
        return err
    sub_id = payload.get("subscription_id")
    sub = SeasonalBundleSubscription.objects.filter(pk=sub_id, user=_api_user(request)).first()
    if not sub:
        return JsonResponse({"error": "not_found"}, status=404)
    raw_dt = str(payload.get("booking_datetime", "") or "").strip()
    try:
        booking_dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00")) if raw_dt else timezone.now()
        if timezone.is_naive(booking_dt):
            booking_dt = timezone.make_aware(booking_dt)
    except ValueError:
        return JsonResponse({"error": "invalid_datetime"}, status=400)
    out = SeasonalBundleService.redeem_coupon(sub, booking_dt)
    return JsonResponse(out, status=200 if out.get("ok") else 400)


# -----------------------------------------------------------------------------
# 2. Smart IA & Temps Reel : Carnet Sante, Diagnostic Vocal, GPS Live
# -----------------------------------------------------------------------------

@require_GET
@require_api_auth(["client"])
def api_client_property_health(request):
    logs = [
        {
            "id": lg.id,
            "equipment_label": lg.equipment_label,
            "address_label": lg.address_label,
            "parts_replaced": lg.parts_replaced,
            "serviced_at": lg.serviced_at.isoformat(),
            "next_reminder_at": lg.next_reminder_at.isoformat(),
            "favorite_provider_id": lg.favorite_provider_id,
            "favorite_provider_name": lg.favorite_provider.nom if lg.favorite_provider_id else "",
        }
        for lg in PropertyEquipmentLog.objects.select_related("favorite_provider").filter(
            client_user_id=int(request.api_user_id)
        )
    ]
    return JsonResponse({"ok": True, "equipments": logs})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_voice_diagnostic(request):
    payload, err = _parse_json(request)
    if err:
        return err
    out = VoiceDiagnosticService.analyze(
        audio_url=str(payload.get("audio_url", "") or ""),
        transcript_text=str(payload.get("transcript", "") or ""),
        category_id=int(payload["category_id"]) if str(payload.get("category_id", "")).isdigit() else None,
        ville=str(payload.get("ville", "Abidjan") or "Abidjan"),
    )
    return JsonResponse(out)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_live_tracking(request, reference: str, action: str = "start"):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if not res.assigned_provider or res.assigned_provider.user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)

    if action == "start":
        out = LiveTrackingService.start_or_get(res)
        return JsonResponse(out, status=200 if out.get("ok") else 400)

    payload, err = _parse_json(request)
    if err:
        return err
    try:
        lat = float(payload["latitude"])
        lon = float(payload["longitude"])
    except (KeyError, TypeError, ValueError):
        return JsonResponse({"error": "lat_lon_required"}, status=400)
    out = LiveTrackingService.update_gps(res, lat, lon)
    return JsonResponse(out, status=200 if out.get("ok") else 400)


@require_GET
def api_public_live_tracking(request, share_token: str):
    sess = LiveTrackingSession.objects.select_related("reservation", "provider").filter(
        public_share_token=share_token
    ).first()
    if not sess:
        return JsonResponse({"error": "not_found"}, status=404)
    if not sess.is_active or getattr(sess.reservation, "arrival_qr_verified", False):
        return JsonResponse({"error": "tracking_expired_arrived"}, status=410)
    return JsonResponse({
        "ok": True,
        "reference": sess.reservation.reference,
        "provider_name": sess.provider.nom,
        "latitude": sess.last_lat,
        "longitude": sess.last_lon,
    })


# -----------------------------------------------------------------------------
# 3. Grand Livre, Reconciliation, RBAC 4 Yeux, LeakageDetector, ARTCI & KYC Prive
# -----------------------------------------------------------------------------

@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["admin"])
def api_admin_ledger(request):
    err = _require_rbac(request, "ledger")
    if err:
        return err
    if request.method == "GET":
        rows = [
            {
                "id": e.id,
                "group_ref": e.entry_group_ref,
                "account_code": e.account_code,
                "debit_fcfa": float(e.debit_fcfa),
                "credit_fcfa": float(e.credit_fcfa),
                "note": e.note,
                "is_reversal": e.is_reversal,
                "created_at": e.created_at.isoformat(),
            }
            for e in LedgerEntry.objects.all()[:100]
        ]
        cfg = PlatformConfig.get_solo()
        return JsonResponse({
            "ok": True,
            "payouts_frozen": bool(cfg.payouts_frozen),
            "payouts_frozen_reason": cfg.payouts_frozen_reason,
            "entries": rows,
        })

    payload, perr = _parse_json(request)
    if perr:
        return perr
    lines_raw = payload.get("lines") or []
    try:
        parsed_lines = [
            (str(l["account_code"]), Decimal(str(l.get("debit", 0))), Decimal(str(l.get("credit", 0))))
            for l in lines_raw
        ]
        created = LedgerService.post_balanced(
            group_ref=str(payload.get("group_ref") or f"MAN-{int(timezone.now().timestamp())}"),
            lines=parsed_lines,
            actor_user=_api_user(request),
            note=str(payload.get("note", "") or ""),
        )
    except Exception as exc:
        return JsonResponse({"error": "ledger_invalid", "detail": str(exc)}, status=400)
    return JsonResponse({"ok": True, "created_count": len(created)}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["admin"])
def api_admin_run_reconciliation(request):
    err = _require_rbac(request, "reconciliation")
    if err:
        return err
    payload, perr = _parse_json(request)
    if perr:
        return perr
    bank_bal = payload.get("bank_balance_fcfa")
    out = LedgerService.reconcile_daily_finances(
        bank_balance_fcfa=Decimal(str(bank_bal)) if bank_bal is not None else None
    )
    return JsonResponse({"ok": True, **out})


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["admin"])
def api_admin_approvals(request):
    if request.method == "GET":
        rows = [
            {
                "id": a.id,
                "action_type": a.action_type,
                "target_ref": a.target_ref,
                "amount_fcfa": float(a.amount_fcfa),
                "status": a.status,
                "proposed_by_id": a.proposed_by_id,
                "approved_by_id": a.approved_by_id,
            }
            for a in PendingFinancialApproval.objects.all()[:50]
        ]
        return JsonResponse({"ok": True, "approvals": rows})

    if _require_rbac(request, "disputes") and _require_rbac(request, "reconciliation"):
        return JsonResponse({"error": "rbac_forbidden"}, status=403)
    payload, perr = _parse_json(request)
    if perr:
        return perr
    ap = RbacService.propose_approval(
        user=_api_user(request),
        action_type=str(payload.get("action_type", "WALLET_ADJUSTMENT")),
        target_ref=str(payload.get("target_ref", "")),
        amount_fcfa=payload.get("amount_fcfa", 0),
        reason=str(payload.get("reason", "")),
    )
    return JsonResponse({"ok": True, "approval_id": ap.id, "status": ap.status}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["admin"])
def api_admin_decide_approval(request, approval_id: int):
    ap = PendingFinancialApproval.objects.filter(pk=approval_id).first()
    if not ap:
        return JsonResponse({"error": "not_found"}, status=404)
    payload, perr = _parse_json(request)
    if perr:
        return perr
    out = RbacService.decide_approval(
        approval=ap,
        decider_user=_api_user(request),
        decision=str(payload.get("decision", "")),
    )
    return JsonResponse(out, status=200 if out.get("ok") else 403)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["admin"])
def api_admin_run_leakage_audit(request):
    err = _require_rbac(request, "missions")
    if err:
        return err
    reps = LeakageDetectorService.run_weekly_audit()
    flagged = [
        {"provider_id": r.provider_id, "provider": r.provider.nom, "risk_score": r.risk_score, "details": r.details_json}
        for r in reps
        if r.flagged
    ]
    return JsonResponse({"ok": True, "total_audited": len(reps), "flagged_count": len(flagged), "flagged": flagged})


@require_GET
@require_api_auth(["admin"])
def api_kyc_signed_url(request):
    err = _require_rbac(request, "kyc")
    if err:
        return err
    path = (request.GET.get("path") or "").strip().lstrip("/")
    if not path or ".." in path:
        return JsonResponse({"error": "invalid_path"}, status=400)
    signed = generate_signed_kyc_url(path, ttl_seconds=60)
    return JsonResponse({"ok": True, "signed_url": signed, "expires_in_seconds": 60})


@require_GET
@require_api_auth(["admin"])
def api_kyc_private_media(request):
    err = _require_rbac(request, "kyc")
    if err:
        return err
    path = (request.GET.get("path") or "").strip().lstrip("/")
    exp = request.GET.get("exp") or ""
    sig = request.GET.get("sig") or ""
    if not verify_signed_kyc_url(path, exp, sig) or ".." in path:
        return JsonResponse({"error": "signed_url_expired_or_invalid"}, status=403)
    # Les pieces KYC sont stockees dans BASE_DIR/private_kyc (avec repli MEDIA_ROOT pour anciens fichiers)
    private_root = (Path(settings.BASE_DIR) / "private_kyc").resolve()
    media_root = Path(settings.MEDIA_ROOT).resolve()
    target = None
    for root in (private_root, media_root):
        cand = (root / path).resolve()
        try:
            cand.relative_to(root)
        except ValueError:
            continue
        if cand.exists() and cand.is_file():
            target = cand
            break
    if target is None:
        return JsonResponse({"error": "not_found"}, status=404)
    return FileResponse(open(target, "rb"))


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_anonymize_artci(request):
    user = _api_user(request)
    if not user:
        return JsonResponse({"error": "unauthorized"}, status=401)
    out = anonymize_user_artci(user)
    return JsonResponse(out)


# -----------------------------------------------------------------------------
# 4. Standards Grandes Boites & Haute Securite Diaspora
# -----------------------------------------------------------------------------

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_verify_onsite_pin(request, reference: str):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if not res.assigned_provider or res.assigned_provider.user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    payload, err = _parse_json(request)
    if err:
        return err
    out = verify_onsite_pin(
        res,
        str(payload.get("pin_code", "") or ""),
        selfie_url=str(payload.get("selfie_url", "") or ""),
    )
    return JsonResponse(out, status=200 if out.get("ok") else 400)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_before_photo(request, reference: str):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if not res.assigned_provider or res.assigned_provider.user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    payload, err = _parse_json(request)
    if err:
        return err
    url = str(payload.get("before_photo_url", "") or "").strip()[:500]
    if not url:
        return JsonResponse({"error": "before_photo_url_required"}, status=400)
    res.before_photo_url = url
    if url not in (res.photos_avant or []):
        res.photos_avant = [*(res.photos_avant or []), url]
    res.save(update_fields=["before_photo_url", "photos_avant"])
    return JsonResponse({"ok": True, "before_photo_url": url})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "prestataire"])
def api_mission_sos_panic(request, reference: str):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    is_cli = res.client_user_id == uid
    is_pro = res.assigned_provider and res.assigned_provider.user_id == uid
    if not is_cli and not is_pro:
        return JsonResponse({"error": "forbidden"}, status=403)

    payload, err = _parse_json(request)
    if err:
        return err
    alert = trigger_sos_panic(
        reservation=res,
        user=_api_user(request),
        role="client" if is_cli else "prestataire",
        lat=payload.get("latitude"),
        lon=payload.get("longitude"),
    )
    return JsonResponse({
        "ok": True,
        "alert_id": alert.id,
        "emergency_sms_sent_to": alert.emergency_sms_sent_to,
        "status": alert.status,
    }, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["admin"])
def api_admin_issue_voucher(request):
    user = _api_user(request)
    err = _require_rbac(request, "voucher_capped")
    if err:
        return err
    payload, perr = _parse_json(request)
    if perr:
        return perr
    amount = Decimal(str(payload.get("amount_fcfa", 0) or 0))
    if amount <= 0:
        return JsonResponse({"error": "amount_positive_required"}, status=400)
    role = RbacService.get_role(user)
    if role == "OPS_SUPPORT" and amount > RbacService.OPS_VOUCHER_CAP_FCFA:
        return JsonResponse({"error": "ops_voucher_cap_5000_exceeded"}, status=403)
    target_uid = payload.get("client_user_id")
    if not target_uid:
        return JsonResponse({"error": "client_user_id_required"}, status=400)

    import secrets as _sec
    code = f"AVOIR-{_sec.token_hex(3).upper()}"
    v = WalletVoucher.objects.create(
        code=code,
        client_user_id=int(target_uid),
        amount_fcfa=amount,
        remaining_fcfa=amount,
        line_b_only=True,
        issued_by=user,
        reason=str(payload.get("reason", "Geste commercial") or "")[:255],
        expires_at=timezone.now() + timezone.timedelta(days=30),
    )
    return JsonResponse({"ok": True, "code": v.code, "amount_fcfa": float(v.amount_fcfa)}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_apply_voucher(request, reference: str):
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if res.client_user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    payload, err = _parse_json(request)
    if err:
        return err
    devis = res.devis_set.order_by("-created_at").first()
    out = apply_voucher_to_line_b(res, devis, str(payload.get("code", "") or ""), _api_user(request))
    return JsonResponse(out, status=200 if out.get("ok") else 400)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_diaspora_keys(request, reference: str):
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if not res.assigned_provider or res.assigned_provider.user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    payload, err = _parse_json(request)
    if err:
        return err
    out = record_diaspora_key_event(
        reservation=res,
        event_type=str(payload.get("event_type", "handover") or "handover").lower(),
        photo_url=str(payload.get("photo_url", "") or ""),
        signature_b64=str(payload.get("signature_b64", "") or ""),
        owner_otp_verified=bool(payload.get("owner_otp_verified", False)),
    )
    return JsonResponse(out, status=200 if out.get("ok") else 400)


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["client"])
def api_client_diaspora_watch(request):
    uid = int(request.api_user_id)
    if request.method == "GET":
        subs = []
        for s in DiasporaWatchSubscription.objects.filter(owner_user_id=uid):
            reps = [
                {
                    "id": r.id,
                    "summary": r.summary,
                    "visited_at": r.visited_at.isoformat(),
                    "pdf_url": f"/api/client/diaspora-watch/report/{r.id}/pdf/",
                }
                for r in s.visit_reports.all()[:12]
            ]
            subs.append({
                "id": s.id,
                "property_label": s.property_label,
                "address_label": s.address_label,
                "monthly_fee_fcfa": float(s.monthly_fee_fcfa),
                "cadence": s.cadence,
                "reports": reps,
            })
        return JsonResponse({"ok": True, "subscriptions": subs})

    payload, err = _parse_json(request)
    if err:
        return err
    try:
        fee_val = Decimal(str(payload.get("monthly_fee_fcfa", 35000) or 35000))
    except Exception:
        return JsonResponse({"error": "invalid_monthly_fee"}, status=400)
    sub = DiasporaWatchSubscription.objects.create(
        owner_user_id=uid,
        property_label=str(payload.get("property_label", "Villa Abidjan") or "Villa Abidjan")[:160],
        address_label=str(payload.get("address_label", "") or "")[:255],
        onsite_proxy_name=str(payload.get("onsite_proxy_name", "") or "")[:120],
        onsite_proxy_phone=str(payload.get("onsite_proxy_phone", "") or "")[:32],
        monthly_fee_fcfa=fee_val,
        cadence=str(payload.get("cadence", "monthly") or "monthly"),
    )
    return JsonResponse({"ok": True, "subscription_id": sub.id}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_diaspora_watch_report(request, sub_id: int):
    sub = DiasporaWatchSubscription.objects.filter(pk=sub_id).first()
    if not sub:
        return JsonResponse({"error": "not_found"}, status=404)
    prov = Provider.objects.filter(user_id=int(request.api_user_id)).first()
    if not prov or not getattr(prov, "is_task_force_b2b", False):
        return JsonResponse({"error": "task_force_required"}, status=403)
    payload, err = _parse_json(request)
    if err:
        return err
    rep = DiasporaWatchVisitReport.objects.create(
        subscription=sub,
        assigned_provider=prov,
        checklist_json=payload.get("checklist") if isinstance(payload.get("checklist"), dict) else {},
        video_urls=payload.get("video_urls") if isinstance(payload.get("video_urls"), list) else [],
        summary=str(payload.get("summary", "Controle preventif mensuel conforme") or ""),
    )
    generate_diaspora_watch_report_pdf(rep)
    return JsonResponse({"ok": True, "report_id": rep.id, "pdf_relative_path": rep.pdf_relative_path}, status=201)


@require_GET
@require_api_auth(["client", "admin"])
def api_diaspora_watch_report_pdf(request, report_id: int):
    rep = DiasporaWatchVisitReport.objects.select_related("subscription").filter(pk=report_id).first()
    if not rep:
        return JsonResponse({"error": "not_found"}, status=404)
    if request.api_role != "admin" and rep.subscription.owner_user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    if not rep.pdf_relative_path:
        generate_diaspora_watch_report_pdf(rep)
    full = (Path(settings.MEDIA_ROOT) / (rep.pdf_relative_path or "")).resolve()
    try:
        full.relative_to(Path(settings.MEDIA_ROOT).resolve())
    except ValueError:
        return JsonResponse({"error": "invalid_path"}, status=400)
    if not full.exists() or not full.is_file():
        generate_diaspora_watch_report_pdf(rep)
        full = (Path(settings.MEDIA_ROOT) / (rep.pdf_relative_path or "")).resolve()
    if not full.exists() or not full.is_file():
        return JsonResponse({"error": "not_found"}, status=404)
    return FileResponse(open(full, "rb"), content_type="application/pdf")
