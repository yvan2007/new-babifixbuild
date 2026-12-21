"""Vues API Lot 1 : Contrats Numeriques (OTP + tactile + PDF), Equipes/Assistants, Escouades & Virement Hebdo B2B."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .auth import enforce_session_csrf, require_api_auth, verify_token
from .throttle import check_rate_limit, rate_limited_response
from .models import DigitalContract, ProAccount, Provider, ProviderAssistant, Reservation
from .services.digital_contract_service import (
    ensure_contract,
    extract_client_ip,
    generate_contract_pdf,
    request_signature_otp,
    serialize_contract,
    verify_and_sign_contract,
)
from .services.team_squad_service import (
    add_assistant,
    admin_review_assistant,
    assign_squad_members,
    list_provider_team,
    serialize_assistant,
)
from .services.wallet_service import WalletService

logger = logging.getLogger(__name__)


def _json_body(request) -> dict | None:
    try:
        return json.loads((request.body or b"").decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _admin_session_or_token(request) -> tuple[bool, int | None, JsonResponse | None]:
    """Autorise soit un JWT/token Bearer role admin, soit une session staff Django + CSRF."""
    auth_h = request.headers.get("Authorization", "")
    if auth_h.startswith("Bearer "):
        tok = verify_token(auth_h.split(" ", 1)[1].strip())
        if not tok or tok.get("role") != "admin":
            return False, None, JsonResponse({"error": "forbidden"}, status=403)
        raw_uid = tok.get("uid") or tok.get("user_id") or tok.get("sub")
        try:
            uid = int(raw_uid) if raw_uid is not None else None
        except (TypeError, ValueError):
            uid = None
        return True, uid, None

    csrf_err = enforce_session_csrf(request)
    if csrf_err is not None:
        return False, None, JsonResponse({"error": "csrf_failed"}, status=403)
    user = getattr(request, "user", None)
    if user and user.is_authenticated and (user.is_staff or user.is_superuser):
        return True, user.pk, None
    return False, None, JsonResponse({"error": "admin_required"}, status=403)


def _can_access_contract(request, contract: DigitalContract) -> bool:
    if request.api_role == "admin":
        return True
    uid = request.api_user_id
    if contract.user_id and contract.user_id == uid:
        return True
    if contract.provider_id and contract.provider.user_id == uid:
        return True
    if contract.pro_account_id and contract.pro_account.user_id == uid:
        return True
    return False


# =============================================================================
# 1. Contrats Numeriques & PDF verrouille
# =============================================================================

@csrf_exempt
@require_GET
@require_api_auth(["prestataire", "client", "admin"])
def api_contracts_list(request):
    """GET /api/contracts/ : liste les contrats numeriques actifs/archives de l'utilisateur."""
    uid = request.api_user_id
    role = request.api_role

    if role == "prestataire":
        prov = Provider.objects.filter(user_id=uid, is_deleted=False).first()
        if not prov:
            return JsonResponse({"error": "provider_not_found"}, status=404)
        ensure_contract(DigitalContract.ContractType.B2C_ARTISAN, provider=prov)
        if getattr(prov, "is_task_force_b2b", False):
            ensure_contract(DigitalContract.ContractType.B2B_TASK_FORCE, provider=prov)
        qs = DigitalContract.objects.filter(provider=prov).order_by("-created_at")
    elif role == "client":
        acc = ProAccount.objects.filter(user_id=uid, actif=True).first()
        if acc:
            ensure_contract(DigitalContract.ContractType.B2B_CLIENT, pro_account=acc)
            qs = DigitalContract.objects.filter(pro_account=acc).order_by("-created_at")
        else:
            qs = DigitalContract.objects.filter(user_id=uid).order_by("-created_at")
    else:
        qs = DigitalContract.objects.all().order_by("-created_at")[:50]

    contracts = [serialize_contract(c, request=request) for c in qs]
    return JsonResponse({"ok": True, "contracts": contracts}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "client", "admin"])
def api_contract_request_otp(request, contract_id: int):
    """POST /api/contracts/<id>/request-otp/ : envoie OTP SMS 6 chiffres pour signature."""
    if check_rate_limit(request, "contract_request_otp", max_requests=5, window=120):
        return rate_limited_response()
    contract = DigitalContract.objects.select_related("provider").filter(pk=contract_id).first()
    if not contract:
        return JsonResponse({"error": "not_found"}, status=404)
    if not _can_access_contract(request, contract):
        return JsonResponse({"error": "forbidden"}, status=403)
    if (
        request.api_role != "admin"
        and contract.contract_type == DigitalContract.ContractType.B2B_TASK_FORCE
        and (not contract.provider_id or not getattr(contract.provider, "is_task_force_b2b", False))
    ):
        return JsonResponse(
            {"error": "task_force_required", "detail": "Avenant reserve aux membres de la Task Force B2B."},
            status=403,
        )
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    res = request_signature_otp(contract, raw_phone=str(body.get("phone") or ""))
    return JsonResponse(res, status=200 if res.get("ok") else 400)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "client", "admin"])
def api_contract_sign(request, contract_id: int):
    """POST /api/contracts/<id>/sign/ : verifie OTP SMS + signature tactile, verrouille PDF."""
    if check_rate_limit(request, "contract_sign", max_requests=8, window=120):
        return rate_limited_response()
    contract = DigitalContract.objects.select_related("provider").filter(pk=contract_id).first()
    if not contract:
        return JsonResponse({"error": "not_found"}, status=404)
    if not _can_access_contract(request, contract):
        return JsonResponse({"error": "forbidden"}, status=403)
    if (
        request.api_role != "admin"
        and contract.contract_type == DigitalContract.ContractType.B2B_TASK_FORCE
        and (not contract.provider_id or not getattr(contract.provider, "is_task_force_b2b", False))
    ):
        return JsonResponse(
            {"error": "task_force_required", "detail": "Avenant reserve aux membres de la Task Force B2B."},
            status=403,
        )
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    res = verify_and_sign_contract(
        contract,
        otp_code=str(body.get("otp_code") or body.get("code") or ""),
        signature_strokes=body.get("signature_strokes") or body.get("strokes"),
        signature_png_b64=str(body.get("signature_png_b64") or ""),
        signer_name=str(body.get("signer_name") or ""),
        raw_phone=str(body.get("phone") or ""),
        ip_address=extract_client_ip(request),
        request=request,
        skip_otp_compat=False,
    )
    return JsonResponse(res, status=200 if res.get("ok") else 400)


@require_GET
@require_api_auth(["prestataire", "client", "admin"])
def api_contract_pdf(request, contract_id: int):
    """GET /api/contracts/<id>/pdf/ : telechargement controle anti-IDOR du PDF verrouille."""
    contract = DigitalContract.objects.filter(pk=contract_id).first()
    if not contract:
        return JsonResponse({"error": "not_found"}, status=404)
    if not _can_access_contract(request, contract):
        return JsonResponse({"error": "forbidden"}, status=403)

    if contract.pdf_relative_path:
        media_root = Path(getattr(settings, "MEDIA_ROOT", Path(settings.BASE_DIR) / "media"))
        candidate = (media_root / contract.pdf_relative_path).resolve()
        try:
            candidate.relative_to(media_root.resolve())
        except ValueError:
            return JsonResponse({"error": "invalid_path"}, status=400)
        if candidate.is_file():
            resp = FileResponse(open(candidate, "rb"), content_type="application/pdf")
            resp["Content-Disposition"] = f'inline; filename="{candidate.name}"'
            return resp

    pdf_bytes = generate_contract_pdf(contract)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="{contract.reference}.pdf"'
    return resp


@csrf_exempt
@require_http_methods(["GET", "POST"])
def api_b2b_contract_public(request, signing_token: str):
    """Lien securise de signature du Contrat Pack Prepaye B2B Entreprise (avant 1er paiement).

    GET  -> retourne le contrat et ses clauses
    POST -> action='request_otp' ou 'sign' avec otp_code + signature tactile
    """
    token = (signing_token or "").strip()
    if len(token) < 16:
        return JsonResponse({"error": "invalid_token"}, status=400)
    contract = DigitalContract.objects.filter(
        signing_token=token,
        contract_type=DigitalContract.ContractType.B2B_CLIENT,
    ).first()
    if not contract:
        return JsonResponse({"error": "not_found"}, status=404)

    if request.method == "GET":
        return JsonResponse({"ok": True, "contract": serialize_contract(contract, request=request)}, status=200)

    if check_rate_limit(request, "b2b_contract_public", max_requests=12, window=120):
        return rate_limited_response()
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    action = str(body.get("action") or "").strip().lower()
    if action == "request_otp":
        res = request_signature_otp(contract, raw_phone=str(body.get("phone") or ""))
        return JsonResponse(res, status=200 if res.get("ok") else 400)
    if action and action != "sign":
        return JsonResponse({"error": "invalid_action", "detail": "Action attendue : request_otp ou sign."}, status=400)
    if "otp_code" not in body and "code" not in body and "signature_strokes" not in body and "signature_png_b64" not in body:
        return JsonResponse({"error": "missing_action", "detail": "Precisez action='request_otp' ou fournissez OTP et signature."}, status=400)

    res = verify_and_sign_contract(
        contract,
        otp_code=str(body.get("otp_code") or body.get("code") or ""),
        signature_strokes=body.get("signature_strokes") or body.get("strokes"),
        signature_png_b64=str(body.get("signature_png_b64") or ""),
        signer_name=str(body.get("signer_name") or ""),
        raw_phone=str(body.get("phone") or ""),
        ip_address=extract_client_ip(request),
        request=request,
        skip_otp_compat=False,
    )
    return JsonResponse(res, status=200 if res.get("ok") else 400)


# =============================================================================
# 2. Chef d'Equipe & Apprentis par palier + Escouade Babifix
# =============================================================================

@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["prestataire"])
def api_prestataire_team(request):
    """GET -> liste l'equipe + quota du palier · POST -> declare un apprenti/assistant."""
    prov = Provider.objects.filter(user_id=request.api_user_id, is_deleted=False).first()
    if not prov:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    if request.method == "GET":
        return JsonResponse({"ok": True, **list_provider_team(prov, include_private=True)}, status=200)

    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    res = add_assistant(
        prov,
        full_name=str(body.get("full_name") or ""),
        cni_number=str(body.get("cni_number") or ""),
        cni_recto_url=str(body.get("cni_recto_url") or ""),
        photo_url=str(body.get("photo_url") or ""),
        phone=str(body.get("phone") or ""),
        role=str(body.get("role") or ProviderAssistant.Role.APPRENTI),
    )
    return JsonResponse(res, status=200 if res.get("ok") else 400)


@csrf_exempt
@require_http_methods(["DELETE", "POST"])
@require_api_auth(["prestataire"])
def api_prestataire_team_deactivate(request, assistant_id: int):
    """Desactive un apprenti/assistant de l'equipe du prestataire."""
    prov = Provider.objects.filter(user_id=request.api_user_id, is_deleted=False).first()
    if not prov:
        return JsonResponse({"error": "provider_not_found"}, status=404)
    ast = ProviderAssistant.objects.filter(pk=assistant_id, provider=prov).first()
    if not ast:
        return JsonResponse({"error": "not_found"}, status=404)
    ast.is_active = False
    ast.status = ProviderAssistant.Status.REVOKED
    ast.save(update_fields=["is_active", "status"])
    return JsonResponse({"ok": True, "assistant": serialize_assistant(ast, include_private=True)}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_mission_team(request, reference: str):
    """Selectionne les assistants approuves participant a cette mission (QR Code groupe)."""
    prov = Provider.objects.filter(user_id=request.api_user_id, is_deleted=False).first()
    if not prov:
        return JsonResponse({"error": "provider_not_found"}, status=404)
    res = Reservation.objects.filter(reference=reference, assigned_provider=prov).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    raw_ids = body.get("assistant_ids") or []
    if not isinstance(raw_ids, list):
        return JsonResponse({"error": "invalid_assistant_ids"}, status=400)

    policy = prov.get_assistant_policy()
    clean_ids = [int(x) for x in raw_ids if str(x).isdigit()]
    approved = list(
        ProviderAssistant.objects.filter(
            pk__in=clean_ids,
            provider=prov,
            is_active=True,
            status=ProviderAssistant.Status.APPROVED,
        )
    )
    if len(approved) != len(set(clean_ids)):
        return JsonResponse(
            {"error": "unapproved_assistant", "detail": "Chaque intervenant doit etre approuve par l'administration."},
            status=400,
        )
    if len(approved) > policy["max_assistants"]:
        return JsonResponse(
            {"error": "assistant_quota_reached", "max_assistants": policy["max_assistants"]},
            status=400,
        )
    res.authorized_assistants.set(approved)
    res.team_mode = "chef_equipe" if approved else "solo"
    res.save(update_fields=["team_mode"])
    return JsonResponse({
        "ok": True,
        "reference": res.reference,
        "team_mode": res.team_mode,
        "authorized_assistants": [serialize_assistant(a) for a in approved],
    }, status=200)


@csrf_exempt
@require_GET
def api_admin_assistants_pending(request):
    """GET /api/admin/assistants/ : liste des assistants en attente de validation Admin."""
    ok_adm, _uid, err_resp = _admin_session_or_token(request)
    if not ok_adm:
        return err_resp
    st = (request.GET.get("status") or ProviderAssistant.Status.PENDING).strip().upper()
    qs = ProviderAssistant.objects.select_related("provider").filter(is_active=True)
    if st != "ALL":
        qs = qs.filter(status=st)
    items = []
    for a in qs.order_by("-created_at")[:100]:
        row = serialize_assistant(a, include_private=True)
        row["provider_nom"] = a.provider.nom if a.provider_id else ""
        row["provider_tier"] = a.provider.get_assistant_policy().get("tier", "standard") if a.provider_id else "standard"
        items.append(row)
    return JsonResponse({"ok": True, "assistants": items}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
def api_admin_assistants_review(request, assistant_id: int):
    """POST /api/admin/assistants/<id>/review/ : Admin valide ou rejette un apprenti/delegue."""
    from django.contrib.auth.models import User

    ok_adm, adm_uid, err_resp = _admin_session_or_token(request)
    if not ok_adm:
        return err_resp

    ast = ProviderAssistant.objects.select_related("provider").filter(pk=assistant_id).first()
    if not ast:
        return JsonResponse({"error": "not_found"}, status=404)
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    admin_u = User.objects.filter(pk=adm_uid).first() if adm_uid else None
    res = admin_review_assistant(
        ast,
        admin_user=admin_u,
        approve=bool(body.get("approve", True)),
        reason=str(body.get("reason") or ""),
    )
    return JsonResponse(res, status=200 if res.get("ok") else 400)


@csrf_exempt
@require_http_methods(["POST"])
def api_admin_mission_squad_assign(request):
    """POST /api/admin/b2b/squad-assign/ : assigne une Escouade multi-artisans (M2M)."""
    ok_adm, _uid, err_resp = _admin_session_or_token(request)
    if not ok_adm:
        return err_resp
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    ref = str(body.get("reference") or "").strip()
    members = body.get("members") or []
    res = Reservation.objects.filter(reference=ref).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if not isinstance(members, list):
        return JsonResponse({"error": "invalid_members"}, status=400)
    out = assign_squad_members(res, members)
    return JsonResponse(out, status=200 if out.get("ok") else 400)


# =============================================================================
# 3. Option de decaissement Task Force B2B (Option A libre / Option B vendredi)
# =============================================================================

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_wallet_payout_mode(request):
    """POST /api/prestataire/wallet/payout-mode/ : bascule Option A (libre) vs Option B (vendredi)."""
    prov = Provider.objects.filter(user_id=request.api_user_id, is_deleted=False).first()
    if not prov:
        return JsonResponse({"error": "provider_not_found"}, status=404)
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)
    mode = str(body.get("mode") or body.get("b2b_payout_mode") or "").strip().lower()
    if mode not in ("on_demand", "weekly_friday"):
        return JsonResponse({"error": "invalid_mode"}, status=400)
    if mode == "weekly_friday" and not getattr(prov, "is_task_force_b2b", False):
        return JsonResponse(
            {"error": "task_force_required", "detail": "Le virement groupe du vendredi est reserve a la Task Force B2B."},
            status=400,
        )
    prov.b2b_payout_mode = mode
    prov.save(update_fields=["b2b_payout_mode"])
    return JsonResponse({"ok": True, "b2b_payout_mode": prov.b2b_payout_mode}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
def api_admin_weekly_payout_run(request):
    """POST /api/admin/wallet/weekly-payout-run/ : declenche le batch vendredi Task Force B2B."""
    ok_adm, _uid, err_resp = _admin_session_or_token(request)
    if not ok_adm:
        return err_resp
    body = _json_body(request) or {}
    out = WalletService.run_weekly_task_force_payout(force=bool(body.get("force", False)))
    return JsonResponse(out, status=200 if out.get("ok") else 400)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "admin"])
def api_client_offline_sync(request, reference: str):
    """POST /api/client/reservations/<ref>/offline-sync/
    Synchronise en differe cote Client :
    1) Declaration exacte de remise d'especes hors-ligne (double confirmation cash complete)
    2) Scan QR Code d'arrivee mis en cache local hors-ligne.
    """
    from datetime import datetime, timedelta
    from decimal import Decimal
    from django.db import transaction as db_tx
    from .models import Notification, Payment
    from .services.escrow_service import EscrowService
    from .views_verify import _extract_qr_code, _verify_wallet_qr_code, sign_wallet_qr_code

    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if request.api_role != "admin" and res.client_user_id != request.api_user_id:
        return JsonResponse({"error": "forbidden"}, status=403)
    body = _json_body(request)
    if body is None:
        return JsonResponse({"error": "invalid_json"}, status=400)

    now = timezone.now()

    def _safe_dt(raw):
        if not raw:
            return now
        try:
            dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
            if timezone.is_naive(dt):
                dt = timezone.make_aware(dt, timezone.get_current_timezone())
            if dt > now + timedelta(minutes=5) or (res.created_at and dt < res.created_at - timedelta(minutes=5)):
                return now
            return dt
        except ValueError:
            return now

    out = {"ok": True, "reference": res.reference, "cash_synced": False, "arrival_synced": False}

    raw_qr = (body.get("arrival_qr_code") or "").strip()
    if raw_qr and not res.arrival_qr_verified:
        kind, code = _extract_qr_code(raw_qr)
        matched_pid = None
        if res.arrival_qr_token and raw_qr == res.arrival_qr_token:
            matched_pid = res.assigned_provider_id
        else:
            obj_pro = _verify_wallet_qr_code("pro", code)
            if obj_pro and obj_pro.isdigit():
                matched_pid = int(obj_pro)
            elif not kind and res.assigned_provider_id:
                expected = sign_wallet_qr_code("arrival", f"{res.reference}:{res.assigned_provider_id}")
                if raw_qr == expected:
                    matched_pid = res.assigned_provider_id
        if not res.assigned_provider_id or matched_pid != res.assigned_provider_id:
            return JsonResponse({"error": "apprenti_non_autorise"}, status=403)
        rec_dt = _safe_dt(body.get("arrival_recorded_at"))
        res.arrival_qr_verified = True
        res.arrival_qr_verified_at = rec_dt
        res.offline_arrival_recorded_at = res.offline_arrival_recorded_at or rec_dt
        res.offline_arrival_synced_at = now
        res.garantie_active = True
        res.garantie_annulee_motif = ""
        res.save(update_fields=[
            "arrival_qr_verified",
            "arrival_qr_verified_at",
            "offline_arrival_recorded_at",
            "offline_arrival_synced_at",
            "garantie_active",
            "garantie_annulee_motif",
        ])
        try:
            from .services.lot2b_smart_diaspora_service import LiveTrackingService

            LiveTrackingService.stop_on_arrival(res)
        except Exception:
            pass
        out["arrival_synced"] = True

    amt_raw = body.get("cash_declare_amount_fcfa")
    if amt_raw is not None:
        if res.payment_type != Reservation.PaymentType.ESPECES:
            return JsonResponse({"error": "not_cash_reservation"}, status=400)
        if res.statut != "Terminee" or not res.client_confirme_prestation_at:
            return JsonResponse({"error": "prestation_not_confirmed"}, status=400)
        try:
            sub_dec = Decimal(str(amt_raw))
        except Exception:
            return JsonResponse({"error": "invalid_amount_fcfa"}, status=400)
        q_cash = EscrowService.quote(res)
        expected_cash = q_cash.cash_remainder if q_cash.devis_id else (res.montant_restant or res.montant or Decimal("0"))
        if abs(sub_dec - expected_cash) > Decimal("1"):
            return JsonResponse({"error": "cash_amount_mismatch", "expected_cash_fcfa": int(expected_cash)}, status=400)

        rec_cash = _safe_dt(body.get("cash_recorded_at"))
        with db_tx.atomic():
            if not res.cash_client_declared_at:
                res.cash_client_declared_at = rec_cash
                res.cash_client_declared_amount = sub_dec
            res.offline_cash_recorded_at = res.offline_cash_recorded_at or rec_cash
            res.offline_cash_synced_at = now
            if res.cash_prestataire_confirmed_at and res.cash_prestataire_confirmed_amount is not None:
                # Le prestataire avait deja synchronise sa reception hors-ligne -> validation finale!
                if abs(res.cash_prestataire_confirmed_amount - sub_dec) > Decimal("1"):
                    return JsonResponse({"error": "cash_amount_mismatch"}, status=400)
                res.cash_admin_validated_at = now
                res.cash_flow_status = Reservation.CashFlowStatus.VALIDATED
                res.solde_valide = True
                ref_pay = f"PAY-CASH-{res.reference}"
                Payment.objects.get_or_create(
                    reference=ref_pay,
                    defaults={
                        "client": res.client,
                        "prestataire": res.prestataire,
                        "montant": expected_cash,
                        "commission": Decimal("0"),
                        "etat": Payment.State.COMPLETE,
                        "reservation": res,
                        "type_paiement": Payment.TypePaiement.ESPECES,
                        "valide_par_admin": True,
                    },
                )
                res.save(update_fields=[
                    "cash_client_declared_at",
                    "cash_client_declared_amount",
                    "offline_cash_recorded_at",
                    "offline_cash_synced_at",
                    "cash_admin_validated_at",
                    "cash_flow_status",
                    "solde_valide",
                ])
                try:
                    EscrowService.release_funds(res)
                except Exception as exc_rel:
                    logger.warning("offline client cash release_funds %s: %s", res.reference, exc_rel)
            else:
                res.cash_flow_status = Reservation.CashFlowStatus.PENDING_PRESTATAIRE
                res.save(update_fields=[
                    "cash_client_declared_at",
                    "cash_client_declared_amount",
                    "offline_cash_recorded_at",
                    "offline_cash_synced_at",
                    "cash_flow_status",
                ])
                if res.assigned_provider_id and getattr(res.assigned_provider, "user_id", None):
                    Notification.objects.create(
                        user_id=res.assigned_provider.user_id,
                        title=f"Especes declarees hors-ligne ({res.reference})",
                        body="Le client a synchronise son paiement en especes. Confirmez la reception exacte.",
                        notif_type=Notification.NotifType.PAYMENT,
                        reference=res.reference,
                    )
        out["cash_synced"] = True
        out["cash_flow_status"] = res.cash_flow_status

    return JsonResponse(out, status=200)
