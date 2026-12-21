"""Verification publique cryptographique des cartes Wallet (Prestataire, Client, Vitrine)."""

from __future__ import annotations

import hashlib
import hmac

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from .models import (
    AdminAuditLog,
    MissionSquadMember,
    Provider,
    ProviderAssistant,
    Reservation,
    User,
    UserProfile,
)


def _qr_signing_key() -> bytes:
    raw = (getattr(settings, "SECRET_KEY", "") or "babifix-qr-key").strip()
    return f"babifix-wallet-qr:{raw}".encode("utf-8")


def sign_wallet_qr_code(kind: str, object_id: int | str) -> str:
    """Genere un identifiant public signe non devinable (ex: '12-a1b2c3d4e5')."""
    msg = f"{kind}:{object_id}".encode("utf-8")
    sig = hmac.new(_qr_signing_key(), msg, hashlib.sha256).hexdigest()[:10]
    return f"{object_id}-{sig}"


def build_wallet_qr_url(kind: str, object_id: int | str, request=None) -> str:
    """Construit l'URL officielle scannable pour une carte Wallet ou Bouclier."""
    code = sign_wallet_qr_code(kind, object_id)
    path = f"/verify/{kind}/{code}/"
    if request is not None:
        try:
            return request.build_absolute_uri(path)
        except Exception:
            pass
    base = "https://new-babifixbuild.onrender.com"
    return f"{base}{path}"


def _verify_wallet_qr_code(kind: str, code: str) -> str | None:
    """Valide le HMAC du QR code sans exposer ni accepter un ID arbitraire forge."""
    parts = (code or "").strip().split("-", 1)
    if len(parts) != 2:
        return None
    obj_id, sig = parts[0].strip(), parts[1].strip().lower()
    if not obj_id or not sig:
        return None
    expected = sign_wallet_qr_code(kind, obj_id).split("-", 1)[1]
    if hmac.compare_digest(expected, sig):
        return obj_id
    return None


@require_GET
def public_verify_qr_card(request, kind: str, code: str):
    """Page et API publique de verification de carte Wallet/Bouclier au scan QR.

    Strictement conforme Loi ivoirienne n° 2013-450 : aucune donnee personnelle
    sensible (telephone, CNI, email, adresse exacte) n'est jamais exposee.
    """
    clean_kind = (kind or "").strip().lower()
    wants_json = (
        request.GET.get("format") == "json"
        or "application/json" in (request.headers.get("Accept") or "").lower()
    )

    data = {
        "valid": False,
        "kind": clean_kind,
        "badge": "Code invalide",
        "title": "Verification impossible",
        "subtitle": "Ce code QR ne correspond pas a une carte officielle BABIFIX active.",
        "kyc_verified": False,
        "details": [],
        "code_public": code[:40],
    }

    if clean_kind == "demo":
        tier = (code or "gold").strip().lower()
        tier_label = "Pro Gold (8 %)" if "gold" in tier else ("Pro Silver (13 %)" if "silver" in tier else "Standard (18 %)")
        data = {
            "valid": True,
            "kind": "demo",
            "badge": "CARTE OFFICIELLE BABIFIX (DEMO VITRINE)",
            "title": "Certification Wallet & Sequestre BABIFIX",
            "subtitle": f"Exemple de carte verifiee - Palier {tier_label}",
            "kyc_verified": True,
            "details": [
                ("Identite & KYC", "CNI et selfie controles avant visibilite client"),
                ("Protection Sequestre", "Fonds cantonnes jusqu'a validation OTP des travaux"),
                ("Canaux de paiement", "Wave, Orange Money, MTN MoMo, Moov Money & Especes"),
                ("Conformite", "Loi ivoirienne n° 2013-450 · Abidjan, Cote d'Ivoire"),
            ],
            "code_public": f"BFX-DEMO-{tier[:12].upper()}",
        }
    elif clean_kind in ("pro", "provider", "prestataire"):
        obj_id = _verify_wallet_qr_code("pro", code)
        prov = Provider.objects.select_related("category").filter(pk=int(obj_id), is_deleted=False).first() if (obj_id and obj_id.isdigit()) else None
        if prov:
            kyc_ok = (prov.kyc_status == "approved") or bool(
                prov.statut == Provider.Status.VALID and (prov.cni_recto_url or prov.cni_url or prov.kyc_cni_recto_url)
            )
            is_valid_prov = prov.statut == Provider.Status.VALID
            tier = (prov.premium_tier or "standard").upper() if prov.is_premium else "STANDARD"
            rating_txt = f"{float(prov.average_rating or 0):.1f}/5 ({int(prov.rating_count or 0)} avis)" if prov.rating_count else "Nouveau prestataire"
            name_parts = (prov.nom or "Artisan").strip().split()
            public_name = name_parts[0] + (f" {name_parts[1][:1]}." if len(name_parts) > 1 else "")
            approved_assists = list(
                ProviderAssistant.objects.filter(
                    provider=prov,
                    is_active=True,
                    status=ProviderAssistant.Status.APPROVED,
                ).order_by("id")
            )
            assist_summary = ", ".join(
                f"{(a.full_name.split()[0] if a.full_name else 'Assistant')} ({'Senior' if a.role == 'DELEGUE_SENIOR' else 'Apprenti'})"
                for a in approved_assists
            ) or "Aucun assistant enregistre"
            data = {
                "valid": is_valid_prov,
                "kind": "pro",
                "badge": "PRESTATAIRE VERIFIE BABIFIX" if (is_valid_prov and kyc_ok) else ("COMPTE ACTIF · KYC EN COURS" if is_valid_prov else "DOSSIER EN VERIFICATION"),
                "title": public_name,
                "subtitle": f"{(prov.category.nom if prov.category_id else prov.specialite) or 'Artisan multi-services'} · {prov.ville or 'Cote d Ivoire'}",
                "kyc_verified": kyc_ok,
                "details": [
                    ("Statut compte", prov.statut),
                    ("Dossier CNI / KYC", "Verifie et conforme" if kyc_ok else "En attente de pieces/validation"),
                    ("Palier Wallet", tier),
                    ("Equipe habilitee", assist_summary),
                    ("Note moyenne", rating_txt),
                    ("Fiabilite plateforme", f"{int(getattr(prov, 'fiabilite_score', 100) or 100)} / 100"),
                ],
                "code_public": f"BFX-PRO-{prov.pk:05d}",
            }
    elif clean_kind in ("assistant", "apprenti"):
        obj_id = _verify_wallet_qr_code("assistant", code)
        ast = (
            ProviderAssistant.objects.select_related("provider")
            .filter(pk=int(obj_id), is_active=True)
            .first()
            if (obj_id and obj_id.isdigit())
            else None
        )
        if ast and ast.provider_id:
            parts = (ast.full_name or "Assistant").strip().split()
            public_name = parts[0] + (f" {parts[1][:1]}." if len(parts) > 1 else "")
            can_solo = (
                ast.role == ProviderAssistant.Role.DELEGUE_SENIOR
                and ast.provider.get_assistant_policy().get("can_delegate_senior", False)
            )
            is_valid_ast = (
                ast.status == ProviderAssistant.Status.APPROVED
                and ast.provider.statut == Provider.Status.VALID
            )
            data = {
                "valid": is_valid_ast,
                "kind": "assistant",
                "badge": "ASSISTANT CERTIFIE BABIFIX" if is_valid_ast else "ASSISTANT NON VALIDE",
                "title": public_name,
                "subtitle": f"{ast.get_role_display()} · Equipe {ast.provider.nom}",
                "kyc_verified": ast.status == ProviderAssistant.Status.APPROVED,
                "details": [
                    ("Chef d'equipe", ast.provider.nom),
                    ("Habilitation", "Delegation autonome Pro Gold" if can_solo else "Presence obligatoire du patron sur place"),
                    ("Statut Admin", ast.get_status_display()),
                    ("Regle securite", "Zero inconnu autorise sur le chantier"),
                ],
                "code_public": f"BFX-AST-{ast.pk:05d}",
            }
    elif clean_kind == "client":
        obj_id = _verify_wallet_qr_code("client", code)
        u = User.objects.filter(pk=int(obj_id), is_active=True).first() if (obj_id and obj_id.isdigit()) else None
        prof = UserProfile.objects.filter(user=u, role=UserProfile.Role.CLIENT).first() if u else None
        if u and prof:
            missions_cnt = Reservation.objects.filter(client_user=u, statut="Terminee").count()
            pts = int(getattr(prof, "points_fidelite", 0) or 0)
            tier = "Bouclier Or" if (pts >= 500 or missions_cnt >= 10) else ("Bouclier Argent" if (pts >= 150 or missions_cnt >= 3) else "Bouclier Actif")
            raw_name = (u.get_full_name() or u.username or "Client").strip().split()
            public_name = raw_name[0] + (f" {raw_name[1][:1]}." if len(raw_name) > 1 else "")
            data = {
                "valid": bool(prof.active),
                "kind": "client",
                "badge": "MEMBRE BOUCLIER BABIFIX ACTIF",
                "title": public_name,
                "subtitle": f"Niveau {tier} · Protection Sequestre active",
                "kyc_verified": True,
                "details": [
                    ("Protection", "Paiement securise sous sequestre et arbitrage < 24 h"),
                    ("Statut Bouclier", tier),
                    ("Missions terminees", str(missions_cnt)),
                    ("Points fidelite", f"{pts} pts"),
                ],
                "code_public": f"BFX-CLI-{u.pk:05d}",
            }

    if wants_json:
        return JsonResponse(data, status=200 if data["valid"] else 404)
    return render(
        request,
        "adminpanel/verify_wallet_qr.html",
        {"qr": data},
        status=200 if data["valid"] else 404,
    )


def _extract_qr_code(raw: str) -> tuple[str | None, str]:
    """Extrait (kind, code) depuis un code brut ('12-abcd') ou une URL /verify/pro/12-abcd/."""
    s = (raw or "").strip()
    if not s:
        return None, ""
    if "/verify/" in s:
        tail = s.split("/verify/", 1)[1].strip("/")
        parts = tail.split("/")
        if len(parts) >= 2:
            return parts[0].lower(), parts[1].strip()
    return None, s


@require_GET
def api_prestataire_arrival_qr(request, reference):
    """GET /api/prestataire/requests/<ref>/arrival-qr/ : QR dynamique d'arrivee chantier."""
    from .auth import require_api_auth as _req_auth
    return _arrival_qr_get_impl(request, reference)


def _arrival_qr_get_impl(request, reference):
    from .auth import verify_token
    auth_h = request.META.get("HTTP_AUTHORIZATION", "")
    if not auth_h.startswith("Bearer "):
        return JsonResponse({"error": "unauthorized"}, status=401)
    tok = verify_token(auth_h[7:].strip())
    if not tok or tok.get("role") not in ("prestataire", "admin"):
        return JsonResponse({"error": "forbidden"}, status=403)
    uid = tok.get("uid")
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    prov = res.assigned_provider
    is_squad_member = bool(
        prov and res.squad_members.filter(provider__user_id=uid).exists()
    )
    if not prov or (tok.get("role") != "admin" and prov.user_id != uid and not is_squad_member):
        return JsonResponse({"error": "forbidden"}, status=403)
    if not res.arrival_qr_token:
        res.arrival_qr_token = sign_wallet_qr_code("arrival", f"{res.reference}:{prov.pk}")
        res.save(update_fields=["arrival_qr_token"])

    from .services.team_squad_service import serialize_assistant

    policy = prov.get_assistant_policy()
    auth_qs = res.authorized_assistants.filter(
        is_active=True, status=ProviderAssistant.Status.APPROVED
    )
    if not auth_qs.exists():
        auth_qs = prov.assistants.filter(
            is_active=True, status=ProviderAssistant.Status.APPROVED
        )[: policy["max_assistants"]]
    assistants_list = [serialize_assistant(a, include_private=False) for a in auth_qs]
    squad_rows = [
        {
            "provider_id": m.provider_id,
            "provider_nom": m.provider.nom,
            "role": m.role,
            "arrival_qr_token": m.arrival_qr_token or sign_wallet_qr_code("squad", f"{res.reference}:{m.provider_id}"),
            "arrival_qr_verified": bool(m.arrival_qr_verified),
        }
        for m in res.squad_members.select_related("provider").all()
    ]
    return JsonResponse({
        "ok": True,
        "reference": res.reference,
        "team_mode": getattr(res, "team_mode", "solo") or "solo",
        "provider_id": prov.pk,
        "provider_nom": prov.nom,
        "provider_photo_url": prov.photo_portrait_url or prov.selfie_url or "",
        "pro_card_code": sign_wallet_qr_code("pro", prov.pk),
        "arrival_qr_token": res.arrival_qr_token,
        "verify_url": build_wallet_qr_url("pro", prov.pk, request=request),
        "arrival_qr_verified": bool(res.arrival_qr_verified),
        "patron_presence_required": any(a["role"] == "APPRENTI" for a in assistants_list) or not policy["can_delegate_senior"],
        "assistants": assistants_list,
        "squad_members": squad_rows,
    })


def api_client_verify_arrival_qr(request, reference):
    """POST /api/client/reservations/<ref>/verify-arrival-qr/
    Protocole Anti-Apprenti & Grands Batiments :
    - Verifie le Chef d'equipe (et les assistants declares/approuves sur QR groupe).
    - Standard/Silver : apprenti interdit sans presence physique du patron (sinon annulation + penalite).
    - Pro Gold : delegation d'un technicien senior approuve autorisee avec son propre QR.
    - Escouade B2B/Chantier : valide individuellement le QR de chaque artisan membre.
    - Zero inconnu sur chantier.
    """
    import json
    from django.utils import timezone
    from .auth import verify_token

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    auth_h = request.META.get("HTTP_AUTHORIZATION", "")
    if not auth_h.startswith("Bearer "):
        return JsonResponse({"error": "unauthorized"}, status=401)
    tok = verify_token(auth_h[7:].strip())
    if not tok or tok.get("role") not in ("client", "admin"):
        return JsonResponse({"error": "forbidden"}, status=403)
    uid = tok.get("uid")
    res = Reservation.objects.select_related("assigned_provider").filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if tok.get("role") != "admin" and res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)

    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    raw_qr = (body.get("qr_code") or body.get("code") or body.get("url") or "").strip()
    if not raw_qr:
        return JsonResponse({"error": "qr_code_required"}, status=400)

    # Regle intangible : zero inconnu non declare/valide
    unknown_ids = body.get("present_assistant_ids")
    if isinstance(unknown_ids, list) and unknown_ids and res.assigned_provider_id:
        valid_ids = set(
            ProviderAssistant.objects.filter(
                provider_id=res.assigned_provider_id,
                is_active=True,
                status=ProviderAssistant.Status.APPROVED,
            ).values_list("pk", flat=True)
        )
        for aid_raw in unknown_ids:
            if not str(aid_raw).isdigit() or int(aid_raw) not in valid_ids:
                res.garantie_active = False
                res.garantie_annulee_motif = "Intervenant inconnu non enregistre detecte sur le chantier"
                res.save(update_fields=["garantie_active", "garantie_annulee_motif"])
                return JsonResponse(
                    {
                        "error": "inconnu_non_autorise",
                        "arrival_qr_verified": False,
                        "garantie_active": False,
                        "message": "Personne non declaree sur le QR groupe. Acces refuse et garantie annulee.",
                    },
                    status=403,
                )

    kind, code = _extract_qr_code(raw_qr)
    matched_provider_id = None
    matched_squad_member = None
    matched_assistant = None

    # 1. Mode Escouade : QR d'un membre assigne
    if getattr(res, "team_mode", "solo") == "escouade" and res.squad_members.exists():
        squad_qs = list(res.squad_members.select_related("provider").all())
        for sm in squad_qs:
            exp_sq = sm.arrival_qr_token or sign_wallet_qr_code("squad", f"{res.reference}:{sm.provider_id}")
            if raw_qr == exp_sq or raw_qr == sign_wallet_qr_code("arrival", f"{res.reference}:{sm.provider_id}"):
                matched_squad_member = sm
                matched_provider_id = res.assigned_provider_id or sm.provider_id
                break
            obj_pro = _verify_wallet_qr_code("pro", code)
            if obj_pro and obj_pro.isdigit() and int(obj_pro) == sm.provider_id:
                matched_squad_member = sm
                matched_provider_id = res.assigned_provider_id or sm.provider_id
                break

    # 2. QR d'un assistant ou delegue senior (`assistant:<id>-<sig>` ou `/verify/assistant/<code>/`)
    if matched_provider_id is None and kind in ("assistant", "apprenti"):
        obj_ast = _verify_wallet_qr_code("assistant", code)
        if obj_ast and obj_ast.isdigit():
            ast = ProviderAssistant.objects.select_related("provider").filter(
                pk=int(obj_ast),
                provider_id=res.assigned_provider_id,
                is_active=True,
                status=ProviderAssistant.Status.APPROVED,
            ).first()
            if ast:
                matched_assistant = ast
                patron_present = body.get("patron_present")
                can_solo = (
                    ast.role == ProviderAssistant.Role.DELEGUE_SENIOR
                    and ast.provider.get_assistant_policy().get("can_delegate_senior", False)
                )
                if not can_solo and patron_present is not True:
                    # Regle stricte : apprenti envoye seul -> echec QR et annulation mission
                    res.garantie_active = False
                    res.garantie_annulee_motif = "Apprenti envoye seul sans le patron (protocole anti-apprenti)"
                    res.statut = Reservation.Status.CANCELLED
                    res.cancellation_stage = "anti_apprenti"
                    res.cancellation_by = "system"
                    res.cancelled_at = timezone.now()
                    res.save(update_fields=[
                        "garantie_active",
                        "garantie_annulee_motif",
                        "statut",
                        "cancellation_stage",
                        "cancellation_by",
                        "cancelled_at",
                    ])
                    prov = ast.provider
                    prov.fiabilite_score = max(0, int(prov.fiabilite_score or 100) - 15)
                    prov.save(update_fields=["fiabilite_score"])
                    AdminAuditLog.objects.create(
                        admin_user=None,
                        action=AdminAuditLog.ActionType.OTHER,
                        target_type="Reservation",
                        target_id=res.pk,
                        target_label=res.reference,
                        details={"event": "patron_absent_apprenti_seul", "assistant_id": ast.pk},
                    )
                    return JsonResponse(
                        {
                            "error": "patron_absent_mission_annulee",
                            "arrival_qr_verified": False,
                            "garantie_active": False,
                            "mission_cancelled": True,
                            "message": "Presence obligatoire du patron pour tout apprenti. Mission annulee et artisan penalise.",
                        },
                        status=403,
                    )
                matched_provider_id = res.assigned_provider_id

    # 3. Token specifique d'arrivee ou carte Pro du chef
    if matched_provider_id is None:
        if res.arrival_qr_token and raw_qr == res.arrival_qr_token:
            matched_provider_id = res.assigned_provider_id
        else:
            obj_pro = _verify_wallet_qr_code("pro", code)
            if obj_pro and obj_pro.isdigit():
                matched_provider_id = int(obj_pro)
            elif not kind:
                expected_arrival = sign_wallet_qr_code("arrival", f"{res.reference}:{res.assigned_provider_id}")
                if raw_qr == expected_arrival:
                    matched_provider_id = res.assigned_provider_id

    if not res.assigned_provider_id or matched_provider_id != res.assigned_provider_id:
        res.garantie_active = False
        res.garantie_annulee_motif = "QR non conforme ou apprenti non certifie sur site"
        res.save(update_fields=["garantie_active", "garantie_annulee_motif"])
        AdminAuditLog.objects.create(
            admin_user=None,
            action=AdminAuditLog.ActionType.OTHER,
            target_type="Reservation",
            target_id=res.pk,
            target_label=res.reference,
            details={"event": "anti_apprenti_mismatch", "scanned": raw_qr[:100]},
        )
        return JsonResponse(
            {
                "error": "apprenti_non_autorise",
                "arrival_qr_verified": False,
                "garantie_active": False,
                "message": "L'artisan present ne correspond pas au profil certifie assigne. Garantie et assurance annulees.",
            },
            status=403,
        )

    now = timezone.now()
    if matched_squad_member is not None:
        matched_squad_member.arrival_qr_verified = True
        matched_squad_member.arrival_qr_verified_at = now
        matched_squad_member.save(update_fields=["arrival_qr_verified", "arrival_qr_verified_at"])

    res.arrival_qr_verified = True
    res.arrival_qr_verified_at = res.arrival_qr_verified_at or now
    res.garantie_active = True
    res.garantie_annulee_motif = ""
    res.save(update_fields=[
        "arrival_qr_verified",
        "arrival_qr_verified_at",
        "garantie_active",
        "garantie_annulee_motif",
    ])
    try:
        from .services.lot2b_smart_diaspora_service import LiveTrackingService

        LiveTrackingService.stop_on_arrival(res)
    except Exception:
        pass
    squad_total = res.squad_members.count() if getattr(res, "team_mode", "solo") == "escouade" else 0
    squad_verified = res.squad_members.filter(arrival_qr_verified=True).count() if squad_total else 0
    return JsonResponse({
        "ok": True,
        "reference": res.reference,
        "team_mode": getattr(res, "team_mode", "solo") or "solo",
        "arrival_qr_verified": True,
        "garantie_active": True,
        "provider_nom": res.assigned_provider.nom if res.assigned_provider else "",
        "delegated_assistant": matched_assistant.full_name if matched_assistant else "",
        "squad_verified_count": squad_verified,
        "squad_total_count": squad_total,
    })
