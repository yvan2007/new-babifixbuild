"""
BABIFIX  :  vues API supplémentaires (ajout sans modifier views.py principal)
  - Email transactionnels
  - Toggle disponibilité prestataire
  - CRUD disponibilités (créneaux + indisponibilités)
  - Statistiques prestataire
  - Bulk actions admin (valider/refuser en masse)
  - Journal d'audit admin
  - Export CSV étendu
  - Favoris client
  - Historique paiements
  - Litiges prestataire
"""

import builtins
import csv
import json
import logging

from django.db.models import Avg, Count, Q, Sum
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from .auth import require_api_auth
from .models import (
    AdminAuditLog,
    Dispute,
    Payment,
    PrestataireAvailabilitySlot,
    PrestataireUnavailability,
    Provider,
    Reservation,
)

logger = logging.getLogger(__name__)


def _safe_print(*args, **kwargs):
    cleaned = []
    for arg in args:
        text = str(arg)
        cleaned.append(text.encode("cp1252", errors="ignore").decode("cp1252"))
    builtins.print(*cleaned, **kwargs)


print = _safe_print


from django.template.loader import render_to_string

def email_welcome(user, role: str) -> None:
    """Email de bienvenue Premium lors de l'inscription."""
    print(f"[EMAIL] email_welcome called: {user.email}, role={role}")
    if not user.email:
        print("[WARN] No user email, skipping")
        return

    is_prestataire = role == "prestataire"
    role_description = (
        "Rejoignez des milliers de prestataires certifiés"
        if is_prestataire
        else "Trouvez le prestataire idéal près de chez vous"
    )
    # Nom d'affichage propre (évite « Bienvenue, email@gmail.com »).
    display_name = (user.get_full_name() or user.username or "").strip()
    if "@" in display_name:
        display_name = display_name.split("@")[0]
    display_name = display_name.capitalize() if display_name else "bienvenue"

    html_content = render_to_string('emails/welcome.html', {
        "username": display_name,
        "role_description": role_description,
        "app_url": "https://new-babifixbuild.onrender.com",
        "is_prestataire": is_prestataire,
        "cta_text": "Accéder à mon espace" if is_prestataire
        else "Découvrir BABIFIX",
    })

    try:
        send_babifix_email_html(
            to_email=user.email,
            subject=f"Bienvenue sur BABIFIX !",
            html_content=html_content,
        )
    except Exception as exc:
        logger.warning("Email non envoyé (%s) : %s", user.email, exc)


def email_provider_accepted(provider: Provider) -> None:
    if not (provider.user and provider.user.email):
        return
    html_content = _render_email_template(
        "provider_decision.html",
        {"provider_name": provider.nom, "accepted": True, "motif": ""},
    )
    send_babifix_email_html(
        to_email=provider.user.email,
        subject="Votre dossier BABIFIX a ete accepte !",
        html_content=html_content,
    )


def email_provider_refused(provider: Provider, motif: str = "") -> None:
    if not (provider.user and provider.user.email):
        return
    html_content = _render_email_template(
        "provider_decision.html",
        {
            "provider_name": provider.nom,
            "accepted": False,
            "motif": motif or "Dossier incomplet ou non conforme.",
        },
    )
    send_babifix_email_html(
        to_email=provider.user.email,
        subject="Votre dossier BABIFIX necessite des ajustements",
        html_content=html_content,
    )


def email_new_reservation(provider: Provider, reservation: Reservation) -> None:
    if not (provider.user and provider.user.email):
        return
    # Privacy : masquer la rue exacte si address_is_approximate=True
    if getattr(reservation, "address_is_approximate", True):
        sector_label = (
            ", ".join(
                p for p in [
                    (getattr(reservation, "address_quartier", "") or "").strip(),
                    (getattr(reservation, "address_ville", "") or "").strip(),
                ] if p
            )
            or getattr(reservation, "sos_sector", "")
            or "Secteur client (adresse exacte masquee avant confirmation)"
        )
    else:
        sector_label = reservation.address_label or reservation.address_ville or "Non precisee"
    html_content = _render_email_template(
        "booking_new_provider.html",
        {
            "provider_name": provider.nom,
            "reservation_ref": reservation.reference,
            "service_title": reservation.title or reservation.reference,
            "client_name": reservation.client or "Client BABIFIX",
            "sector_label": sector_label,
            "sos_mode": bool(getattr(reservation, "sos_mode", False)),
        },
    )
    send_babifix_email_html(
        to_email=provider.user.email,
        subject=f"Nouvelle demande de service : {reservation.title or reservation.reference}",
        html_content=html_content,
    )


def email_mission_completed(reservation: Reservation) -> None:
    send_booking_done_email(reservation)


# =============================================================================
# TOGGLE DISPONIBILITE : PATCH /api/prestataire/availability/
# =============================================================================
@csrf_exempt
@require_api_auth(["prestataire", "admin"])
def api_prestataire_availability(request):
    if request.method != "PATCH":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "invalid_json"}, status=400)

    # Flutter envoie 'disponible', l'API documentée utilise 'is_available'  :  on accepte les deux
    is_available = payload.get("is_available")
    if is_available is None:
        is_available = payload.get("disponible")
    if not isinstance(is_available, bool):
        return JsonResponse(
            {"error": "is_available (or disponible) must be a boolean"}, status=400
        )

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    provider.disponible = is_available
    provider.save(update_fields=["disponible"])

    # Diffuser le changement en temps réel vers tous les clients connectés
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(
            "babifix_client_events",
            {
                "type": "client_notify",
                "event_type": "provider.availability_changed",
                "payload": {
                    "provider_id": provider.id,
                    "disponible": provider.disponible,
                },
            },
        )
    except Exception as exc:
        logger.warning("WS broadcast provider.availability_changed failed: %s", exc)

    return JsonResponse({"ok": True, "is_available": provider.disponible})


# =============================================================================
# BULK ACTIONS ADMIN  :  POST /api/admin/prestataires/bulk-action/
# =============================================================================
@csrf_exempt
def api_admin_bulk_provider_action(request):
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    from .auth import _is_user_active_and_role_ok, enforce_session_csrf, verify_token

    csrf_err = enforce_session_csrf(request)
    if csrf_err is not None:
        return csrf_err

    admin_user_id = None
    if request.user.is_authenticated and (request.user.is_staff or request.user.is_superuser):
        admin_user_id = request.user.id
    else:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            payload_tok = verify_token(auth_header.split(" ", 1)[1].strip())
            uid = (payload_tok or {}).get("uid") or (payload_tok or {}).get("user_id") or (payload_tok or {}).get("sub")
            if payload_tok and payload_tok.get("role") == "admin" and _is_user_active_and_role_ok(uid, "admin"):
                admin_user_id = int(uid)
            elif payload_tok and payload_tok.get("role") != "admin":
                return JsonResponse({"error": "forbidden_role"}, status=403)
    if admin_user_id is None:
        return JsonResponse({"error": "unauthorized"}, status=401)

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "invalid_json"}, status=400)

    ids = payload.get("ids", [])
    action = str(payload.get("action", "")).upper()
    motif = str(payload.get("motif", "")).strip()

    if not ids or action not in ("ACCEPT", "REFUSE", "SUSPEND", "RECALCULATE_KYC"):
        return JsonResponse(
            {"error": "ids (list) and action (ACCEPT|REFUSE|SUSPEND|RECALCULATE_KYC) required"},
            status=400,
        )

    providers = Provider.objects.filter(pk__in=ids)
    updated = 0

    action_type_map = {
        "ACCEPT": AdminAuditLog.ActionType.BULK_ACCEPT,
        "REFUSE": AdminAuditLog.ActionType.BULK_REFUSE,
        "SUSPEND": AdminAuditLog.ActionType.PROVIDER_SUSPENDED,
        "RECALCULATE_KYC": AdminAuditLog.ActionType.OTHER,
    }

    for provider in providers:
        old_statut = provider.statut
        if action == "ACCEPT":
            from .kyc_engine import can_approve_provider_for_regime
            ok_approve, approve_err = can_approve_provider_for_regime(provider, force_without_kyc=True)
            if not ok_approve:
                return JsonResponse(
                    {"error": "kyc_regime_incomplete", "detail": approve_err, "provider_id": provider.pk},
                    status=400,
                )
            has_docs = any(
                bool((getattr(provider, attr, "") or "").strip())
                for attr in ("cni_recto_url", "kyc_cni_recto_url", "cni_url", "selfie_url", "kyc_selfie_url")
            ) or getattr(provider, "kyc_status", "") in ("pending", "under_review", "approved")
            provider.statut = Provider.Status.VALID
            provider.is_approved = True
            fields = ["statut", "is_approved"]
            if has_docs and getattr(provider, "kyc_status", "") in ("pending", "under_review"):
                provider.kyc_status = "approved"
                provider.kyc_reviewed_at = timezone.now()
                fields += ["kyc_status", "kyc_reviewed_at"]
            provider.save(update_fields=fields)
            email_provider_accepted(provider)
        elif action == "REFUSE":
            provider.statut = Provider.Status.REFUSED
            provider.is_approved = False
            provider.refusal_reason = motif or "Dossier incomplet ou non conforme."
            provider.save(update_fields=["statut", "is_approved", "refusal_reason"])
            email_provider_refused(provider, motif)
        elif action == "SUSPEND":
            provider.statut = Provider.Status.SUSPENDED
            provider.is_approved = False
            provider.save(update_fields=["statut", "is_approved"])
        elif action == "RECALCULATE_KYC":
            from .kyc_engine import recalculate_provider_kyc

            recalculate_provider_kyc(provider)

        AdminAuditLog.objects.create(
            admin_user_id=admin_user_id,
            action=action_type_map.get(action, AdminAuditLog.ActionType.OTHER),
            target_type="Provider",
            target_id=provider.pk,
            target_label=provider.nom,
            details={"motif": motif, "old_statut": old_statut, "action": action},
        )
        updated += 1

    return JsonResponse({"ok": True, "updated": updated})


# =============================================================================
# JOURNAL AUDIT  :  GET /api/admin/audit-log/
# =============================================================================
@require_api_auth(["admin"])
@require_GET
def api_admin_audit_log(request):
    page = max(int(request.GET.get("page", 1)), 1)
    per_page = 50
    qs = AdminAuditLog.objects.select_related("admin_user").all()
    total = qs.count()
    logs = list(
        qs[(page - 1) * per_page : page * per_page].values(
            "id",
            "action",
            "target_type",
            "target_id",
            "target_label",
            "details",
            "created_at",
            "admin_user__username",
        )
    )
    return JsonResponse({"total": total, "page": page, "results": logs})


# =============================================================================
# EXPORT CSV  :  GET /api/admin/export/<kind>/
# =============================================================================
class _EchoWriter:
    def write(self, value):
        return value


@require_GET
def api_admin_export_csv(request, kind):
    # Accepte authentification soit par session Django staff, soit par token Bearer admin
    is_staff = request.user.is_authenticated and (request.user.is_staff or request.user.is_superuser)
    if not is_staff:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            from .auth import _is_user_active_and_role_ok, verify_token
            payload = verify_token(auth_header.split(" ", 1)[1].strip())
            uid = (payload or {}).get("uid") or (payload or {}).get("user_id") or (payload or {}).get("sub")
            if not payload or payload.get("role") != "admin" or not _is_user_active_and_role_ok(uid, "admin"):
                return JsonResponse({"error": "unauthorized", "detail": "Token admin invalide"}, status=401)
        else:
            return JsonResponse({"error": "unauthorized", "detail": "Session ou token admin requis"}, status=401)

    writer = _EchoWriter()
    kind_norm = str(kind).lower().strip()

    if kind_norm in ("providers", "prestataires"):
        qs = Provider.objects.all()
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(nom__icontains=q)
                | Q(specialite__icontains=q)
                | Q(ville__icontains=q)
                | Q(bio__icontains=q)
                | Q(user__username__icontains=q)
                | Q(user__email__icontains=q)
                | Q(user__profile__phone_e164__icontains=q)
            )
        statut = request.GET.get("statut", "").strip()
        if statut:
            qs = qs.filter(statut__iexact=statut)
        ville = request.GET.get("ville", "").strip()
        if ville:
            qs = qs.filter(ville__icontains=ville)
        specialite = request.GET.get("specialite", "").strip()
        if specialite:
            qs = qs.filter(specialite__icontains=specialite)
        disponible = request.GET.get("disponible", "").strip()
        if disponible in ("true", "1", "True"):
            qs = qs.filter(disponible=True)
        elif disponible in ("false", "0", "False"):
            qs = qs.filter(disponible=False)

        headers = [
            "ID",
            "Nom",
            "Téléphone",
            "Spécialité",
            "Ville",
            "Statut",
            "Score KYC",
            "Disponible",
            "Tarif d'intervention (FCFA)",
            "Note moyenne",
            "Nombre d'avis",
            "Approuvé",
            "Date d'inscription",
        ]

        def row_iter():
            from .views import _csv_safe_cell
            w = csv.writer(writer)
            yield w.writerow(headers)
            for p in qs.iterator():
                tel = ""
                if p.user:
                    prof = getattr(p.user, "profile", None)
                    tel = (prof.phone_e164 if prof and prof.phone_e164 else p.user.username) or ""
                created = p.created_at.strftime("%d/%m/%Y %H:%M") if hasattr(p, 'created_at') and p.created_at else ""
                yield w.writerow(
                    [
                        _csv_safe_cell(v)
                        for v in [
                            p.pk,
                            p.nom,
                            tel,
                            p.specialite,
                            p.ville,
                            p.statut,
                            f"{p.auto_check_score}/100" if p.auto_check_score is not None else "N/A",
                            "Oui" if p.disponible else "Non",
                            f"{p.tarif_horaire:.0f}" if p.tarif_horaire is not None else "Non défini",
                            f"{p.average_rating:.1f}" if p.average_rating is not None else "0.0",
                            p.rating_count,
                            "Oui" if p.is_approved else "Non",
                            created,
                        ]
                    ]
                )

    elif kind_norm in ("reservations", "bookings"):
        qs = Reservation.objects.all()
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(reference__icontains=q)
                | Q(client__icontains=q)
                | Q(prestataire__icontains=q)
                | Q(address_label__icontains=q)
            )
        statut = request.GET.get("statut", "").strip()
        if statut:
            qs = qs.filter(statut__iexact=statut)
        payment_type = request.GET.get("payment_type", "").strip()
        if payment_type:
            qs = qs.filter(payment_type__iexact=payment_type)

        headers = [
            "ID",
            "Référence",
            "Client",
            "Prestataire",
            "Montant (FCFA)",
            "Statut",
            "Statut paiement",
            "Mode de paiement",
            "Opérateur Mobile Money",
            "Adresse intervention",
            "Date création",
        ]

        def row_iter():
            from .views import _csv_safe_cell
            w = csv.writer(writer)
            yield w.writerow(headers)
            for r in qs.iterator():
                created = r.created_at.strftime("%d/%m/%Y %H:%M") if hasattr(r, 'created_at') and r.created_at else ""
                yield w.writerow(
                    [
                        _csv_safe_cell(v)
                        for v in [
                            r.pk,
                            r.reference,
                            r.client,
                            r.prestataire,
                            r.montant,
                            r.statut,
                            r.cash_flow_status,
                            r.payment_type,
                            r.mobile_money_operator,
                            r.address_label,
                            created,
                        ]
                    ]
                )

    elif kind_norm in ("payments", "paiements"):
        qs = Payment.objects.all().order_by("-created_at", "-id")
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(reference__icontains=q)
                | Q(client__icontains=q)
                | Q(prestataire__icontains=q)
                | Q(reference_externe__icontains=q)
            )
        etat = request.GET.get("etat", "").strip()
        if etat:
            qs = qs.filter(etat__iexact=etat)

        headers = [
            "ID",
            "Référence",
            "Client",
            "Prestataire",
            "Montant (FCFA)",
            "État",
            "Type paiement",
            "Validé par admin",
            "Référence externe",
            "Date",
        ]

        def row_iter():
            from .views import _csv_safe_cell
            w = csv.writer(writer)
            yield w.writerow(headers)
            for p in qs.iterator():
                created = p.created_at.strftime("%d/%m/%Y %H:%M") if hasattr(p, 'created_at') and p.created_at else ""
                yield w.writerow(
                    [
                        _csv_safe_cell(v)
                        for v in [
                            p.pk,
                            p.reference,
                            p.client,
                            p.prestataire,
                            p.montant,
                            p.etat,
                            p.type_paiement,
                            "Oui" if p.valide_par_admin else "Non",
                            p.reference_externe,
                            created,
                        ]
                    ]
                )

    elif kind_norm in ("clients", "customers"):
        from .models import Client
        qs = Client.objects.all()
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(nom__icontains=q)
                | Q(prenom__icontains=q)
                | Q(telephone__icontains=q)
                | Q(email__icontains=q)
                | Q(ville__icontains=q)
            )
        headers = ["ID", "Nom", "Prénom", "Téléphone", "Email", "Ville", "Date création"]

        def row_iter():
            from .views import _csv_safe_cell
            w = csv.writer(writer)
            yield w.writerow(headers)
            for c in qs.iterator():
                created = c.created_at.strftime("%d/%m/%Y %H:%M") if hasattr(c, 'created_at') and c.created_at else ""
                yield w.writerow([_csv_safe_cell(v) for v in [c.pk, c.nom, c.prenom, c.telephone, c.email, c.ville, created]])

    else:
        return JsonResponse({"error": f"Type d'export inconnu : {kind}"}, status=400)

    filename = f"babifix_{kind_norm}_{timezone.now().strftime('%Y%m%d_%H%M')}.csv"
    response = StreamingHttpResponse(
        row_iter(), content_type="text/csv; charset=utf-8-sig"
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


# Exemple d'appel pour notifier la validation KYC (à intégrer dans la vue de validation admin)
def email_provider_kyc_approved(provider: Provider) -> None:
    if not (provider.user and provider.user.email):
        return

    html_content = render_to_string('emails/kyc_approved.html', {
        "provider_name": provider.nom,
        "app_url": "https://babifix.ci/app",
    })

    try:
        send_babifix_email_html(
            to_email=provider.user.email,
            subject="Profil Vérifié - Vous pouvez recevoir des clients !",
            html_content=html_content,
        )
    except Exception as exc:
        logger.warning("Email KYC non envoyé (%s) : %s", provider.user.email, exc)

# =============================================================================
# CRUD DISPONIBILITÉS  :  GET/POST /api/prestataire/availability/
# =============================================================================
@csrf_exempt
@require_api_auth(["prestataire", "admin"])
def api_prestataire_availability_crud(request, id=None):
    """CRUD des créneaux de disponibilité."""
    try:
        provider = Provider.objects.get(user_id=request.api_user_id)
    except Provider.DoesNotExist:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    if request.method == "GET":
        slots = PrestataireAvailabilitySlot.objects.filter(
            provider=provider, actif=True
        )
        data = [
            {
                "id": s.id,
                "jour_semaine": s.jour_semaine,
                "heure_debut": s.heure_debut.isoformat(),
                "heure_fin": s.heure_fin.isoformat(),
            }
            for s in slots
        ]
        return JsonResponse({"slots": data})

    elif request.method == "POST":
        try:
            payload = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "invalid_json"}, status=400)

        jour = payload.get("jour_semaine")
        if jour is None:
            jour = payload.get("weekday")
        debut = payload.get("heure_debut") or payload.get("start_time")
        fin = payload.get("heure_fin") or payload.get("end_time")

        # NB : jour peut valoir 0 (lundi)  :  surtout pas de test « falsy »
        # (0 est falsy en Python), sinon le lundi est rejeté à tort.
        if jour is None or not debut or not fin:
            return JsonResponse(
                {"error": "jour_semaine, heure_debut, heure_fin required"}, status=400
            )
        try:
            jour = int(jour)
        except (TypeError, ValueError):
            return JsonResponse({"error": "jour_semaine invalide"}, status=400)
        if jour < 0 or jour > 6:
            return JsonResponse({"error": "jour_semaine hors plage (0-6)"}, status=400)

        from datetime import time

        try:
            debut_t = time.fromisoformat(debut)
            fin_t = time.fromisoformat(fin)
        except ValueError:
            return JsonResponse({"error": "invalid_time_format"}, status=400)

        # get_or_create sur la clé unique (provider, jour_semaine, heure_debut)
        # pour éviter le crash IntegrityError si le créneau existe déjà : on le
        # réactive simplement et on met à jour l'heure de fin.
        slot, created = PrestataireAvailabilitySlot.objects.get_or_create(
            provider=provider,
            jour_semaine=int(jour),
            heure_debut=debut_t,
            defaults={"heure_fin": fin_t, "actif": True},
        )
        if not created:
            slot.heure_fin = fin_t
            slot.actif = True
            slot.save(update_fields=["heure_fin", "actif"])
        return JsonResponse(
            {"id": slot.id, "ok": True, "created": created}, status=201
        )

    elif request.method == "DELETE":
        slot_id = id or request.GET.get("id")
        if slot_id:
            PrestataireAvailabilitySlot.objects.filter(
                pk=int(slot_id), provider=provider
            ).delete()
            return JsonResponse({"ok": True})
        return JsonResponse({"error": "id required"}, status=400)

    return JsonResponse({"error": "method_not_allowed"}, status=405)


# =============================================================================
# CRUD INDISPONIBILITÉS  :  GET/POST /api/prestataire/unavailability/
# =============================================================================
@csrf_exempt
@require_api_auth(["prestataire", "admin"])
def api_prestataire_unavailability_crud(request, id=None):
    """CRUD des périodes d'indisponibilité."""
    try:
        provider = Provider.objects.get(user_id=request.api_user_id)
    except Provider.DoesNotExist:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    if request.method == "GET":
        periods = PrestataireUnavailability.objects.filter(provider=provider)
        data = [
            {
                "id": p.id,
                "date_debut": p.date_debut.isoformat(),
                "date_fin": p.date_fin.isoformat(),
                "motif": p.motif,
            }
            for p in periods
        ]
        return JsonResponse({"periods": data})

    elif request.method == "POST":
        try:
            payload = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "invalid_json"}, status=400)

        # Accept both French and English key names
        debut = payload.get("date_debut") or payload.get("date_from")
        fin = payload.get("date_fin") or payload.get("date_to")
        motif = payload.get("motif") or payload.get("reason", "")

        if not all([debut, fin]):
            return JsonResponse({"error": "date_debut/date_from, date_fin/date_to required"}, status=400)

        from datetime import date

        try:
            debut_d = date.fromisoformat(debut)
            fin_d = date.fromisoformat(fin)
        except ValueError:
            return JsonResponse({"error": "invalid_date_format"}, status=400)

        period = PrestataireUnavailability.objects.create(
            provider=provider,
            date_debut=debut_d,
            date_fin=fin_d,
            motif=motif[:200],
        )
        return JsonResponse({"id": period.id, "ok": True}, status=201)

    elif request.method == "DELETE":
        period_id = id or request.GET.get("id")
        if period_id:
            PrestataireUnavailability.objects.filter(
                pk=int(period_id), provider=provider
            ).delete()
            return JsonResponse({"ok": True})
        return JsonResponse({"error": "id required"}, status=400)

    return JsonResponse({"error": "method_not_allowed"}, status=405)


# =============================================================================
# STATISTIQUES PRESTATAIRE  :  GET /api/prestataire/stats/
# =============================================================================
@require_api_auth(["prestataire", "admin"])
@require_GET
def api_prestataire_stats(request):
    """Statistiques détaillées du prestataire connecté."""
    try:
        provider = Provider.objects.get(user_id=request.api_user_id)
    except Provider.DoesNotExist:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    reservations = Reservation.objects.filter(assigned_provider=provider)

    total = reservations.count()
    terminees = reservations.filter(statut=Reservation.Status.DONE).count()
    en_cours = reservations.filter(
        statut__in=[Reservation.Status.CONFIRMED, Reservation.Status.IN_PROGRESS]
    ).count()
    en_attente = reservations.filter(statut=Reservation.Status.PENDING).count()
    annulees = reservations.filter(statut=Reservation.Status.CANCELLED).count()

    taux_completion = round((terminees / total * 100), 1) if total > 0 else 0

    # Revenus réels (somme des paiements complets)
    revenus = (
        Payment.objects.filter(
            reservation__assigned_provider=provider,
            etat=Payment.State.COMPLETE,
        ).aggregate(total=Sum("montant"))["total"]
        or 0
    )

    # Essayer de convertir en nombre si c'est une chaîne
    try:
        revenus = float(revenus)
    except (TypeError, ValueError):
        revenus = 0

    return JsonResponse(
        {
            "total_reservations": total,
            "terminees": terminees,
            "en_cours": en_cours,
            "en_attente": en_attente,
            "annulees": annulees,
            "taux_completion": taux_completion,
            "note_moyenne": provider.average_rating or 0,
            "nb_avis": provider.rating_count or 0,
            "revenus_total": revenus,
        }
    )


# =============================================================================
# FAVORIS PRESTATAIRES  :  GET/POST/DELETE /api/client/favorites/
# =============================================================================
@csrf_exempt
@require_api_auth(["client", "admin"])
def api_client_favorites(request):
    """Gérer les favoris du client."""
    from django.contrib.auth.models import User

    client_user_id = request.api_user_id
    client_user = User.objects.filter(id=client_user_id).first()
    if not client_user:
        return JsonResponse({"error": "auth_required"}, status=401)

    if request.method == "GET":
        from .models import ClientFavorite

        favorites = ClientFavorite.objects.filter(client=client_user).select_related(
            "provider"
        )
        data = [
            {
                "id": f.provider.id,
                "nom": f.provider.nom,
                "specialite": f.provider.specialite,
                "ville": f.provider.ville,
                "average_rating": float(f.provider.average_rating or 0),
                "tarif_horaire": float(f.provider.tarif_horaire or 0),
            }
            for f in favorites
        ]
        return JsonResponse({"favorites": data})

    elif request.method == "POST":
        try:
            payload = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)

        provider_id = payload.get("provider_id")
        if not provider_id:
            return JsonResponse({"error": "provider_id_required"}, status=400)

        from .models import ClientFavorite, Provider

        try:
            provider = Provider.objects.get(
                id=provider_id, statut=Provider.Status.VALID
            )
        except Provider.DoesNotExist:
            return JsonResponse({"error": "provider_not_found"}, status=404)

        favorite, created = ClientFavorite.objects.get_or_create(
            client=client_user,
            provider=provider,
        )
        return JsonResponse({"ok": True, "added": created}, status=201)

    elif request.method == "DELETE":
        provider_id = request.GET.get("provider_id")
        if not provider_id:
            return JsonResponse({"error": "provider_id_required"}, status=400)

        from .models import ClientFavorite

        deleted = ClientFavorite.objects.filter(
            client=client_user,
            provider_id=int(provider_id),
        ).delete()
        return JsonResponse({"ok": True, "deleted": deleted[0] > 0})

    return JsonResponse({"error": "method_not_allowed"}, status=405)


# =============================================================================
# HISTORIQUE PAIEMENTS CLIENT  :  GET /api/client/payments/
# =============================================================================
@require_GET
@require_api_auth(["client", "admin"])
def api_client_payments(request):
    """Historique des paiements du client."""
    from django.contrib.auth.models import User

    client_user_id = request.api_user_id
    client_user = User.objects.filter(id=client_user_id).first()
    if not client_user:
        return JsonResponse({"error": "auth_required"}, status=401)

    # Payment.client est un champ string (pas un FK)  :  on filtre par
    # username/email du client connecté.
    payments = Payment.objects.filter(
        client__in=[client_user.username, client_user.email]
    ).order_by("-created_at", "-id")

    data = [
        {
            "id": p.id,
            "reference": p.reference,
            "montant": float(p.montant) if p.montant is not None else 0.0,
            "etat": p.etat,
            "type_paiement": p.type_paiement or "",
            "operator": getattr(p, "mobile_money_operator", "") or "",
            "reservation_reference": p.reservation.reference if p.reservation else None,
            "created_at": p.created_at.isoformat() if hasattr(p, "created_at") and p.created_at else None,
        }
        for p in payments
    ]
    return JsonResponse({"payments": data})


# =============================================================================
# LITIGES PRESTATAIRE  :  GET /api/prestataire/disputes/
# =============================================================================
@require_GET
@require_api_auth(["prestataire", "admin"])
def api_prestataire_disputes(request):
    """Litiges pour le prestataire connecté.

    Le modèle Dispute stocke `prestataire` en CharField (nom), donc on
    passe par la FK `reservation.assigned_provider` qui est fiable.
    """
    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    disputes = (
        Dispute.objects
        .filter(reservation__assigned_provider=provider)
        .select_related("reservation")
        .order_by("-created_at")
    )

    def _serialize(d):
        res = d.reservation
        return {
            "id": d.id,
            "reference": d.reference,
            "motif": d.motif,
            "categorie": d.categorie,
            "categorie_label": d.get_categorie_display(),
            "priorite": d.priorite,
            "decision": d.decision,
            "decision_note": d.decision_note,
            "is_open": d.decision == Dispute.Decision.OPEN,
            "has_presta_response": bool(d.prestataire_response),
            "prestataire_response": d.prestataire_response,
            "photos_client_count": len(d.photos_client or []),
            "photos_prestataire_count": len(d.photos_prestataire or []),
            "client_name": d.client,
            "reservation_reference": res.reference if res else None,
            "reservation_title": (res.title if res else "") or "",
            "montant_concerne": (
                float(res.montant_verse or 0) if res else 0.0
            ),
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "decided_at": d.decided_at.isoformat() if d.decided_at else None,
        }

    return JsonResponse({
        "disputes": [_serialize(d) for d in disputes],
        "count_open": sum(1 for d in disputes if d.decision == Dispute.Decision.OPEN),
    })


# =============================================================================
# LITIGE  :  RÉPONSE PRESTATAIRE  :  POST /api/prestataire/disputes/<ref>/respond/
# Permet au prestataire d'apporter sa version + ses preuves photos.
# =============================================================================
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_respond_dispute(request, dispute_ref):
    import json as _json
    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)
    d = (
        Dispute.objects
        .filter(reference=dispute_ref, reservation__assigned_provider=provider)
        .first()
    )
    if not d:
        return JsonResponse({"error": "not_found"}, status=404)
    if d.decision != Dispute.Decision.OPEN:
        return JsonResponse(
            {"error": "already_resolved", "decision": d.decision}, status=409
        )

    try:
        body = _json.loads(request.body.decode("utf-8") or "{}")
    except _json.JSONDecodeError:
        body = {}

    response_text = str(body.get("response", "")).strip()[:2000]
    photos_raw = body.get("photos", []) or []
    if not isinstance(photos_raw, list):
        photos_raw = []
    photos = [
        str(p)[:600000]
        for p in photos_raw[:5]
        if isinstance(p, str) and p.startswith("data:image/")
    ]

    if not response_text and not photos:
        return JsonResponse({"error": "response_or_photos_required"}, status=400)

    from django.utils import timezone as _tz
    d.prestataire_response = response_text
    d.prestataire_response_at = _tz.now()
    if photos:
        d.photos_prestataire = photos
    d.save(update_fields=[
        "prestataire_response",
        "prestataire_response_at",
        "photos_prestataire",
    ])

    # Notif admin + message système dans le chat.
    try:
        from .services.conversation_service import post_system_event
        if d.reservation:
            post_system_event(
                d.reservation,
                event_type="dispute.presta_responded",
                body=(
                    f"Le prestataire a apporté sa version au litige "
                    f"{d.reference}."
                ),
                extra={
                    "dispute_ref": d.reference,
                    "has_photos": bool(photos),
                },
            )
    except Exception:
        pass

    try:
        from .push_dispatch import _schedule
        admin_ids = list(
            User.objects.filter(is_staff=True, is_active=True)
            .values_list("id", flat=True)
        )
        if admin_ids:
            _schedule(
                admin_ids,
                "BABIFIX  :  Réponse prestataire au litige",
                f"{provider.nom} a répondu au litige {d.reference}.",
                {
                    "type": "dispute.presta_responded",
                    "dispute_ref": d.reference,
                    "route": "/admin/disputes",
                },
            )
    except Exception:
        pass

    return JsonResponse({
        "ok": True,
        "dispute_reference": d.reference,
        "responded_at": d.prestataire_response_at.isoformat(),
    })


# =============================================================================
# LITIGES CLIENT  :  GET /api/client/disputes/
# =============================================================================
@require_GET
@require_api_auth(["client", "admin"])
def api_client_disputes(request):
    """Liste des litiges du client connecté.

    Filtrage via `reservation.client_user_id` pour cohérence avec l'auth.
    """
    uid = int(request.api_user_id)
    disputes = (
        Dispute.objects
        .filter(reservation__client_user_id=uid)
        .select_related("reservation")
        .order_by("-created_at")
    )

    def _serialize(d):
        res = d.reservation
        return {
            "id": d.id,
            "reference": d.reference,
            "motif": d.motif,
            "categorie": d.categorie,
            "categorie_label": d.get_categorie_display(),
            "priorite": d.priorite,
            "decision": d.decision,
            "decision_note": d.decision_note,
            "is_open": d.decision == Dispute.Decision.OPEN,
            "has_presta_response": bool(d.prestataire_response),
            "prestataire_response": d.prestataire_response,
            "photos_client_count": len(d.photos_client or []),
            "photos_prestataire_count": len(d.photos_prestataire or []),
            "prestataire_name": d.prestataire,
            "reservation_reference": res.reference if res else None,
            "reservation_title": (res.title if res else "") or "",
            "montant_concerne": (
                float(res.montant_verse or 0) if res else 0.0
            ),
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "decided_at": d.decided_at.isoformat() if d.decided_at else None,
        }

    return JsonResponse({
        "disputes": [_serialize(d) for d in disputes],
        "count_open": sum(1 for d in disputes if d.decision == Dispute.Decision.OPEN),
    })


# =============================================================================
# FONCTIONS EMAIL MANQUANTES (TODO 2  :  PARTIE 1)
# =============================================================================


def _render_email_template(template_name: str, context: dict) -> str:
    """Rend un template HTML d'email avec le contexte fourni."""
    from django.template.loader import render_to_string

    try:
        return render_to_string(f"emails/{template_name}", context)
    except Exception:
        return ""


def send_booking_done_email(reservation: "Reservation") -> None:
    """Email au client après mission terminée  :  invite à noter le prestataire."""
    client_user = getattr(reservation, "client_user", None)
    if not (client_user and client_user.email):
        return

    client_name = client_user.username
    if hasattr(client_user, "client_profile"):
        try:
            client_name = client_user.client_profile.nom
        except Exception:
            pass

    from .services.email_service import format_fcfa, format_french_date

    subject = f"Mission terminee : {reservation.title or reservation.reference}"
    date_str = ""
    if getattr(reservation, "prestation_terminee_at", None):
        date_str = format_french_date(reservation.prestation_terminee_at, with_time=False)
    elif hasattr(reservation, "date_mission") and reservation.date_mission:
        date_str = format_french_date(reservation.date_mission, with_time=False)

    html_content = _render_email_template(
        "booking_done.html",
        {
            "client_name": client_name,
            "reservation_title": reservation.title or reservation.reference,
            "prestataire_name": reservation.prestataire,
            "montant": format_fcfa(reservation.montant),
            "date_mission": date_str,
        },
    )

    send_babifix_email_html(
        to_email=client_user.email,
        subject=subject,
        html_content=html_content,
    )


def send_dispute_opened_email(
    reservation: "Reservation",
    description: str,
    opened_by: str,
) -> None:
    """Email à l'admin quand un litige est ouvert."""
    from django.conf import settings

    subject = f"Litige ouvert : Réservation {reservation.reference}"
    admin_url = f"https://{getattr(settings, 'ALLOWED_HOSTS', ['babifix.ci'])[0]}/admin/adminpanel/dispute/"
    html_content = _render_email_template(
        "dispute_opened.html",
        {
            "reservation_reference": reservation.reference,
            "client_name": reservation.client,
            "prestataire_name": reservation.prestataire,
            "description": description,
            "opened_by": opened_by,
            "montant": reservation.montant,
            "admin_url": admin_url,
        },
    )

    for admin_email in _get_admin_emails():
        send_babifix_email_html(
            to_email=admin_email,
            subject=subject,
            html_content=html_content,
        )


def send_newsletter_confirmation_email(email: str, confirm_url: str) -> None:
    """Email de confirmation double opt-in newsletter."""
    send_babifix_email_html(
        to_email=email,
        subject="Confirmez votre inscription à la newsletter BABIFIX",
        html_content=_render_email_template(
            "newsletter_confirmation.html",
            {
                "confirm_url": confirm_url,
            },
        ),
    )


def send_weekly_digest_email(prestataire: "Provider", stats_dict: dict) -> None:
    """Récapitulatif hebdomadaire envoyé au prestataire."""
    user_email = prestataire.user.email if prestataire.user else None
    if not user_email:
        return

    send_babifix_email_html(
        to_email=user_email,
        subject="Votre récapitulatif hebdomadaire BABIFIX",
        html_content=_render_email_template(
            "weekly_digest_prestataire.html",
            {
                "prestataire_name": prestataire.nom,
                "missions_completed": stats_dict.get("missions_completed", 0),
                "revenue": stats_dict.get("revenue", 0),
                "pending_bookings": stats_dict.get("pending_bookings", 0),
                "average_rating": stats_dict.get("average_rating", 0),
                "rating_count": stats_dict.get("rating_count", 0),
            },
        ),
    )


def send_babifix_email(to_email: str, subject: str, body: str) -> None:
    """Envoi d'un e-mail BABIFIX en texte simple.

    Wrapper autour de `send_babifix_email_html` : convertit le corps texte en
    HTML minimal (paragraphes) pour réutiliser le même transport SMTP threadé.
    (Était référencé par les e-mails transactionnels prestataire/réservation
    sans jamais être défini → les envois échouaient silencieusement.)
    """
    import html as _html

    safe = _html.escape(body or "")
    html_content = (
        '<div style="font-family:Arial,sans-serif;font-size:14px;color:#0B1B34;'
        'line-height:1.55;white-space:pre-wrap;">' + safe + "</div>"
    )
    send_babifix_email_html(to_email=to_email, subject=subject, html_content=html_content)


def send_babifix_email_html(
    to_email: str,
    subject: str,
    html_content: str,
    attachments: list | None = None,
    async_send: bool = True,
) -> None:
    """Envoi email HTML transactionnel BABIFIX via le service centralise."""
    from .services.email_service import send_babifix_html_email

    send_babifix_html_email(
        to_email=to_email,
        subject=subject,
        html_content=html_content,
        attachments=attachments,
        async_send=async_send,
    )


def _get_admin_emails() -> list:
    """Retourne la liste des emails des admins."""
    from django.contrib.auth.models import User

    return list(
        User.objects.filter(is_staff=True, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )


# =============================================================================
# Health Check  :  Endpoint de monitoring pour Docker/K8s
# =============================================================================
def api_health_check(request):
    """
    Endpoint de verification de sante du systeme.
    Verifie DB + cache actif, et expose la RAM RSS aux admins authentifies uniquement.
    UTILISATION : GET /api/health/ ou /healthz/
    """
    from django.db import connection
    from django.core.cache import cache
    from .services.observability_service import get_process_ram_mb

    status = {"status": "ok", "checks": {}}

    # Check DB
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        status["checks"]["database"] = "ok"
    except Exception:
        logger.exception("Health check database failed")
        status["checks"]["database"] = "unavailable"
        status["status"] = "error"

    # Check Cache (Redis ou LocMem)
    try:
        cache.set("health_check_key", "ok", 10)
        if cache.get("health_check_key") == "ok":
            status["checks"]["cache"] = "ok"
        else:
            status["checks"]["cache"] = "unavailable"
            status["status"] = "error"
    except Exception:
        logger.exception("Health check cache failed")
        status["checks"]["cache"] = "unavailable"
        status["status"] = "error"

    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and (user.is_staff or user.is_superuser):
        status["metrics"] = {"ram_mb": get_process_ram_mb()}

    http_status = 200 if status["status"] == "ok" else 503
    return JsonResponse(status, status=http_status)


# ---------------------------------------------------------------------------
# Reçus / Factures PDF
# ---------------------------------------------------------------------------

@require_api_auth(["client", "admin"])
@require_GET
def api_client_invoice_pdf(request, reference):
    """GET /api/client/invoices/<reference>/pdf/  :  Télécharger le reçu PDF (disponible seulement après paiement complet)."""
    user_id = request.api_user_id

    try:
        payment = (
            Payment.objects.select_related("reservation__client_user")
            .filter(
                reservation__reference=reference,
                reservation__client_user_id=user_id,
                etat=Payment.State.COMPLETE,
            )
            .order_by("-id")
            .first()
        )
    except Exception:
        payment = None

    if not payment:
        return JsonResponse({"error": "Reçu introuvable ou accès refusé"}, status=404)

    res = payment.reservation
    # Le reçu n'est disponible qu'après paiement intégral
    if res.payment_type == "MOBILE_MONEY" and not res.solde_valide:
        return JsonResponse(
            {"error": "Le solde restant doit d'abord être payé avant d'obtenir le reçu."},
            status=400,
        )
    if res.payment_type == "ESPECES" and not res.solde_valide:
        # Pour espèces, le reçu est disponible après confirmation du cash (solde_valide = True)
        return JsonResponse(
            {"error": "Le paiement en espèces doit être confirmé par le prestataire avant d'obtenir le reçu."},
            status=400,
        )

    try:
        from adminpanel.services.invoice_service import InvoiceService

        pdf_bytes = InvoiceService.generate_pdf(payment, is_client_view=True)
        invoice_number = InvoiceService.generate_invoice_number(payment)
    except Exception as exc:
        logger.error("Erreur génération PDF reçu ref=%s: %s", reference, exc)
        return JsonResponse({"error": "Erreur génération PDF"}, status=500)

    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="recu_{invoice_number}.pdf"'
    return response


@require_api_auth(["prestataire", "admin"])
@require_GET
def api_prestataire_invoice_pdf(request, reference):
    """GET /api/prestataire/invoices/<reference>/pdf/ : Telecharger le recu PDF prestataire."""
    from django.db.models import Q

    user_id = request.api_user_id

    try:
        payment = (
            Payment.objects.select_related("reservation__prestataire_user", "reservation__assigned_provider")
            .filter(
                Q(reservation__prestataire_user_id=user_id) | Q(reservation__assigned_provider__user_id=user_id),
                reservation__reference=reference,
                etat=Payment.State.COMPLETE,
            )
            .order_by("-id")
            .first()
        )
    except Exception:
        payment = None

    if not payment:
        return JsonResponse({"error": "Recu introuvable ou acces refuse"}, status=404)

    try:
        from adminpanel.services.invoice_service import InvoiceService

        pdf_bytes = InvoiceService.generate_pdf(payment, is_client_view=False)
        invoice_number = InvoiceService.generate_invoice_number(payment)
    except Exception as exc:
        logger.error("Erreur generation PDF recu prestataire ref=%s: %s", reference, exc)
        return JsonResponse({"error": "Erreur generation PDF"}, status=500)

    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="recu_{invoice_number}.pdf"'
    return response


@require_api_auth(["client", "admin"])
@require_GET
def api_client_invoices_list(request):
    """GET /api/client/invoices/  :  Liste des reçus du client."""
    from django.contrib.auth.models import User
    user_id = request.api_user_id

    user = User.objects.filter(pk=user_id).first()
    if not user:
        return JsonResponse({"error": "user_not_found"}, status=404)

    try:
        from adminpanel.services.invoice_service import InvoiceService

        invoices = InvoiceService.get_client_invoices(user)
        return JsonResponse({"invoices": invoices}, status=200)
    except Exception as exc:
        logger.error("Erreur liste reçus client: %s", exc)
        return JsonResponse({"invoices": []}, status=200)


# =============================================================================
# WALLET PRESTATAIRE
# =============================================================================

@csrf_exempt
@require_api_auth(["prestataire", "admin"])
@require_GET
def api_prestataire_wallet(request):
    """GET /api/prestataire/wallet/  :  Solde + historique transactions."""
    user_id = request.api_user_id

    provider = Provider.objects.filter(user_id=user_id).first()
    if not provider:
        return JsonResponse({"error": "Profil prestataire introuvable"}, status=404)

    from adminpanel.services.wallet_service import WalletService
    from adminpanel.views_verify import build_wallet_qr_url

    summary = WalletService.get_wallet_summary(provider.pk)
    summary["verify_qr_url"] = build_wallet_qr_url("pro", provider.pk, request=request)
    summary["kyc_verified"] = bool(
        provider.kyc_status == "approved"
        or (
            provider.statut == Provider.Status.VALID
            and any(
                bool((getattr(provider, a, "") or "").strip())
                for a in ("cni_recto_url", "kyc_cni_recto_url", "cni_url", "selfie_url", "kyc_selfie_url")
            )
        )
    )
    return JsonResponse(summary, status=200)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_wallet_withdraw(request):
    """
    POST /api/prestataire/wallet/withdraw/
    Body JSON : {amount_fcfa, phone, operator}
    """
    # Anti-abus : limiter les demandes de retrait (action financière).
    from .throttle import check_rate_limit, rate_limited_response
    if check_rate_limit(request, "wallet_withdraw", max_requests=5, window=60):
        return rate_limited_response()

    user_id = request.api_user_id

    provider = Provider.objects.filter(user_id=user_id).first()
    if not provider:
        return JsonResponse({"error": "Profil prestataire introuvable"}, status=404)

    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"error": "JSON invalide"}, status=400)

    try:
        from decimal import Decimal
        amount = Decimal(str(body.get("amount_fcfa", 0)))
    except Exception:
        return JsonResponse({"error": "amount_fcfa invalide"}, status=400)

    phone = (body.get("phone") or "").strip()
    operator = (body.get("operator") or "").strip().lower()

    if not phone:
        return JsonResponse({"error": "Numéro Mobile Money requis"}, status=400)

    from adminpanel.services.wallet_service import WalletService
    result = WalletService.request_withdrawal(provider.pk, amount, phone, operator)

    if "error" in result:
        return JsonResponse(result, status=400)
    return JsonResponse(result, status=200)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_wallet_update_info(request):
    """
    POST /api/prestataire/wallet/info/
    Body JSON : {phone, operator}
    Met à jour les infos Mobile Money du prestataire.
    """
    user_id = request.api_user_id

    provider = Provider.objects.filter(user_id=user_id).first()
    if not provider:
        return JsonResponse({"error": "Profil prestataire introuvable"}, status=404)

    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"error": "JSON invalide"}, status=400)

    def _norm_ci_phone(raw: str) -> str:
        """Numéro ivoirien : 10 chiffres (07/05/01…), indicatif +225 retiré."""
        digits = "".join(ch for ch in (raw or "") if ch.isdigit())
        if digits.startswith("225") and len(digits) == 13:
            digits = digits[3:]
        return digits

    phone = _norm_ci_phone(body.get("phone") or "")
    operator = (body.get("operator") or "").strip().lower()
    phone_2 = _norm_ci_phone(body.get("phone_2") or "")
    operator_2 = (body.get("operator_2") or "").strip().lower()

    valid_operators = {"mtn", "orange", "wave", "moov", ""}
    if operator not in valid_operators or operator_2 not in valid_operators:
        return JsonResponse({"error": "Opérateur invalide"}, status=400)

    # Numéros ivoiriens : exactement 10 chiffres.
    if phone and len(phone) != 10:
        return JsonResponse(
            {"error": "Le numéro principal doit comporter 10 chiffres."}, status=400
        )
    if phone_2 and len(phone_2) != 10:
        return JsonResponse(
            {"error": "Le numéro secondaire doit comporter 10 chiffres."}, status=400
        )

    # Les deux numéros ne peuvent pas être identiques (sinon retrait ambigu).
    if phone and phone_2 and phone == phone_2:
        return JsonResponse(
            {"error": "Les deux numéros doivent être différents."}, status=400
        )

    # Champs envoyés explicitement => on les met à jour (y compris vidage du
    # 2e numéro si l'utilisateur l'efface). On ne touche qu'aux clés présentes.
    update_fields = []
    if "phone" in body:
        provider.wallet_phone = phone
        update_fields.append("wallet_phone")
    if "operator" in body:
        provider.wallet_operator = operator
        update_fields.append("wallet_operator")
    if "phone_2" in body:
        provider.wallet_phone_2 = phone_2
        update_fields.append("wallet_phone_2")
    if "operator_2" in body:
        provider.wallet_operator_2 = operator_2
        update_fields.append("wallet_operator_2")

    if update_fields:
        provider.save(update_fields=update_fields)

    return JsonResponse({
        "status": "ok",
        "wallet_phone": provider.wallet_phone,
        "wallet_operator": provider.wallet_operator,
        "wallet_phone_2": provider.wallet_phone_2,
        "wallet_operator_2": provider.wallet_operator_2,
    }, status=200)


# ─── Contrat / Charte prestataire ────────────────────────────────────────────
# Version du contrat. À INCRÉMENTER dès qu'une clause change matériellement :
# `contrat_signe` compare cette valeur à celle signée par le prestataire, donc
# un changement de version force une NOUVELLE signature.
#
# v2.0  :  ajout des clauses qui manquaient alors que le code les appliquait déjà :
#        visite/transport, séquestre, interdiction de contourner la plateforme,
#        score de fiabilité et SUSPENSION AUTOMATIQUE. On ne peut pas suspendre
#        un compte sur une règle absente du contrat signé.
CONTRAT_VERSION = "2.0"


def _platform_config():
    """Config plateforme (seuils réels). Best-effort : None si indisponible."""
    try:
        from .models import PlatformConfig
        return PlatformConfig.get_solo()
    except Exception:
        return None


def _commission_effective_pct(provider) -> int:
    """Taux RÉELLEMENT prélevé, en % entier.

    Délègue à la même source que le devis (`_get_effective_commission_rate`) pour
    que le contrat affiche EXACTEMENT ce qui est facturé.
    """
    try:
        from decimal import Decimal
        from .services.wallet_service import _get_effective_commission_rate
        frac = _get_effective_commission_rate(provider)
        return int((Decimal(str(frac)) * Decimal("100")).quantize(Decimal("1")))
    except Exception:
        return 18


def _commission_base_pct(provider) -> int:
    """Taux de base (avant réduction d'abonnement), pour l'affichage pédagogique."""
    try:
        from .services.referral_service import CATEGORY_COMMISSIONS
        if provider.category:
            slug = (provider.category.icone_slug or provider.category.nom or "").lower()
            return int(CATEGORY_COMMISSIONS.get(slug, CATEGORY_COMMISSIONS["default"]))
        return int(CATEGORY_COMMISSIONS["default"])
    except Exception:
        return 18


@require_api_auth(["prestataire"])
@require_GET
def api_prestataire_contrat(request):
    """
    GET /api/prestataire/contrat/
    Retourne la charte BABIFIX, le taux de commission et les statistiques du prestataire.
    """
    from django.contrib.auth.models import User

    user_id = request.api_user_id
    try:
        provider = Provider.objects.select_related("user", "category").get(user_id=user_id)
    except Provider.DoesNotExist:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    # Taux commission : MÊME source que le devis (source unique de vérité).
    # AVANT : le contrat recalculait le taux depuis CATEGORY_COMMISSIONS sans la
    # remise dégressive par volume → il pouvait AFFICHER un taux différent de
    # celui réellement prélevé. Un contrat ne doit jamais mentir sur le prix.
    commission_effective = _commission_effective_pct(provider)
    commission_rate = _commission_base_pct(provider)
    premium_reduction = max(0, commission_rate - commission_effective)

    # Seuils réels lus depuis la config : le contrat ne peut plus diverger du code.
    cfg = _platform_config()
    frais_mer = int(getattr(cfg, "frais_mise_en_relation_fcfa", 500) or 500)
    seuil_suspension = int(getattr(cfg, "suspension_score_seuil", 20) or 20)
    max_visites_suspectes = int(getattr(cfg, "suspension_visites_suspectes", 3) or 3)

    # Stats prestataire
    nb_missions = Reservation.objects.filter(
        prestataire_user_id=user_id, statut="Terminee"
    ).count()
    nb_demandes = Reservation.objects.filter(prestataire_user_id=user_id).count()

    from .models import DigitalContract
    from .services.digital_contract_service import ensure_contract, serialize_contract

    b2c_ctr = ensure_contract(DigitalContract.ContractType.B2C_ARTISAN, provider=provider)
    tf_ctr = (
        ensure_contract(DigitalContract.ContractType.B2B_TASK_FORCE, provider=provider)
        if getattr(provider, "is_task_force_b2b", False)
        else None
    )
    signed_contracts = [
        serialize_contract(c, request=request)
        for c in DigitalContract.objects.filter(
            provider=provider, status=DigitalContract.Status.SIGNED
        ).order_by("-signed_at")[:10]
    ]

    return JsonResponse({
        "nom": provider.nom,
        "specialite": provider.specialite,
        "ville": provider.ville,
        "commission_rate": commission_effective,
        "commission_base": commission_rate,
        "premium_reduction": premium_reduction,
        "is_premium": provider.is_premium,
        "premium_tier": provider.premium_tier or "standard",
        "is_certified": provider.is_certified,
        "is_task_force_b2b": bool(getattr(provider, "is_task_force_b2b", False)),
        "certified_at": provider.certified_at.isoformat() if provider.certified_at else None,
        "nb_missions": nb_missions,
        "nb_demandes": nb_demandes,
        "average_rating": provider.average_rating,
        "rating_count": provider.rating_count,
        "clauses": b2c_ctr.clauses_snapshot or [],
        "contrat_version": CONTRAT_VERSION,
        "contrat_accepte_at": provider.contrat_accepte_at.isoformat() if provider.contrat_accepte_at else None,
        "contrat_signe": (
            provider.contrat_accepte_at is not None
            and (provider.contrat_version or "") == CONTRAT_VERSION
        ),
        "contrat_version_signee": provider.contrat_version or "",
        "resignature_requise": (
            provider.contrat_accepte_at is not None
            and (provider.contrat_version or "") != CONTRAT_VERSION
        ),
        "active_contract": serialize_contract(b2c_ctr, request=request),
        "task_force_avenant": serialize_contract(tf_ctr, request=request) if tf_ctr else None,
        "signed_contracts": signed_contracts,
        "assistants_policy": provider.get_assistant_policy(),
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_contrat_sign(request):
    """
    POST /api/prestataire/contrat/sign/
    Enregistre l'acceptation du contrat BABIFIX côté serveur.

    La version signée est celle du SERVEUR (CONTRAT_VERSION), jamais celle
    envoyée par le client : sinon une app obsolète (ou modifiée) pourrait
    « signer » une ancienne version et échapper aux clauses en vigueur.
    """
    from django.utils import timezone

    user_id = request.api_user_id
    try:
        provider = Provider.objects.get(user_id=user_id)
    except Provider.DoesNotExist:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    version = CONTRAT_VERSION
    now = timezone.now()
    import hashlib as _hashlib
    from .models import DigitalContract
    from .services.digital_contract_service import (
        ensure_contract,
        extract_client_ip,
        serialize_contract,
        verify_and_sign_contract,
    )

    try:
        body = json.loads((request.body or b"").decode("utf-8") or "{}")
    except Exception:
        body = {}

    contract_type = str(body.get("contract_type") or DigitalContract.ContractType.B2C_ARTISAN).strip().upper()
    if contract_type not in (DigitalContract.ContractType.B2C_ARTISAN, DigitalContract.ContractType.B2B_TASK_FORCE):
        contract_type = DigitalContract.ContractType.B2C_ARTISAN
    if contract_type == DigitalContract.ContractType.B2B_TASK_FORCE and not getattr(provider, "is_task_force_b2b", False):
        return JsonResponse(
            {"error": "task_force_required", "detail": "Cet avenant est reserve aux artisans selectionnes en interne dans la Task Force B2B."},
            status=403,
        )

    contract = ensure_contract(contract_type, provider=provider)
    res_sign = verify_and_sign_contract(
        contract,
        otp_code=str(body.get("otp_code") or body.get("code") or ""),
        signature_strokes=body.get("signature_strokes") or body.get("strokes"),
        signature_png_b64=str(body.get("signature_png_b64") or ""),
        signer_name=str(body.get("signer_name") or provider.nom),
        raw_phone=str(body.get("phone") or ""),
        ip_address=extract_client_ip(request),
        request=request,
        skip_otp_compat=False,
    )
    if not res_sign.get("ok"):
        return JsonResponse(res_sign, status=400)

    provider.refresh_from_db()
    ip_addr = extract_client_ip(request)
    proof_payload = f"{provider.id}|{user_id}|{version}|{now.isoformat()}|{ip_addr}"
    signature_hash = res_sign["contract"].get("document_hash") or _hashlib.sha256(proof_payload.encode("utf-8")).hexdigest()

    return JsonResponse({
        "ok": True,
        "contrat_accepte_at": (provider.contrat_accepte_at or now).isoformat(),
        "contrat_version": version if contract_type == DigitalContract.ContractType.B2C_ARTISAN else contract.version,
        "contrat_hash": signature_hash,
        "ip_address": ip_addr,
        "contract": res_sign["contract"],
    })


# =============================================================================
# KYC  :  Vérification identité prestataire
# =============================================================================
@csrf_exempt
@require_http_methods(["GET"])
@require_api_auth(["prestataire"])
def api_prestataire_kyc_status(request):
    """
    GET /api/prestataire/kyc/status/
    Retourne le statut KYC du prestataire connecté.
    Réponse : { "status": "...", "rejection_reason": "..." }
    """
    from django.contrib.auth.models import User

    try:
        user = User.objects.get(id=request.api_user_id)
        provider = Provider.objects.select_related("category").get(user=user)
    except (User.DoesNotExist, Provider.DoesNotExist):
        return JsonResponse({"error": "provider_not_found"}, status=404)

    profile = getattr(user, "profile", None)
    regime_kyc = (
        getattr(provider.category, "regime_kyc", "STANDARD_TERRAIN")
        if provider.category_id
        else "STANDARD_TERRAIN"
    ) or "STANDARD_TERRAIN"
    phone_val = (getattr(profile, "phone_e164", "") if profile else "") or provider.wallet_phone or ""

    return JsonResponse({
        "status": provider.kyc_status,
        "provider_status": provider.statut,
        "rejection_reason": provider.kyc_rejection_reason or provider.refusal_reason or None,
        "regime_kyc": regime_kyc,
        "category_nom": provider.category.nom if provider.category_id else (provider.specialite or ""),
        "nom": provider.nom or "",
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
        "email": user.email or "",
        "phone_e164": phone_val,
        "ville": provider.ville or "",
        "artisan_tier": provider.artisan_tier,
        "is_task_force_b2b": bool(getattr(provider, "is_task_force_b2b", False)),
        "commune_rattachement": provider.commune_rattachement or "",
        "whatsapp_interview_requested": provider.whatsapp_interview_requested,
        "tools_check_passed": provider.tools_check_passed,
        "supervisor_verified_at": provider.supervisor_verified_at.isoformat() if provider.supervisor_verified_at else None,
        "cnmci_number": provider.cnmci_number or "",
        "rccm_number": provider.rccm_number or "",
        "compte_contribuable": provider.compte_contribuable or "",
        "cni_number": provider.kyc_cni_number or "",
        "cni_expiry": provider.kyc_cni_expiry.isoformat() if provider.kyc_cni_expiry else None,
        "kyc_cni_mrz": provider.kyc_cni_mrz or "",
        "has_cni_recto": bool(provider.kyc_cni_recto_url or provider.cni_recto_url or provider.cni_url),
        "has_cni_verso": bool(provider.kyc_cni_verso_url or provider.cni_verso_url),
        "has_selfie": bool(provider.kyc_selfie_url or provider.selfie_url),
        "has_casier": bool(provider.casier_judiciaire_url),
        "casier_date_emission": provider.casier_date_emission.isoformat() if provider.casier_date_emission else None,
        "reference_contact_nom": provider.reference_contact_nom or "",
        "reference_contact_tel": provider.reference_contact_tel or "",
        "reference_contact_2_nom": provider.reference_contact_2_nom or "",
        "reference_contact_2_tel": provider.reference_contact_2_tel or "",
        "entretien_physique_rdv_at": provider.entretien_physique_rdv_at.isoformat() if provider.entretien_physique_rdv_at else None,
        "entretien_physique_lieu": provider.entretien_physique_lieu or "",
        "auto_check_score": provider.auto_check_score,
        "auto_check_result": provider.auto_check_result or {},
        "plafond_intervention_fcfa": float(provider.plafond_intervention_fcfa or 100000),
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_kyc_submit(request):
    """
    POST /api/prestataire/kyc/submit/
    Soumet le dossier KYC du prestataire.
    Body JSON : {
        "cni_number": "...",
        "cni_expiry": "YYYY-MM-DD",
        "cni_recto_b64": "data:image/jpeg;base64,...",
        "cni_verso_b64": "...",
        "selfie_b64": "..."
    }
    """
    from datetime import datetime
    from django.utils import timezone
    from django.contrib.auth.models import User

    try:
        user = User.objects.get(id=request.api_user_id)
        provider = Provider.objects.get(user=user)
    except (User.DoesNotExist, Provider.DoesNotExist):
        return JsonResponse({"error": "provider_not_found"}, status=404)

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "invalid_json", "message": "Corps JSON invalide"}, status=400)

    # Extraction et validation
    artisan_tier = (payload.get("artisan_tier") or "palier_1_proximite").strip()
    if artisan_tier == "palier_3_entreprise" and not getattr(provider, "is_task_force_b2b", False):
        # Les missions corporate/B2B Task Force relevent de la selection interne admin
        artisan_tier = "palier_2_maitre"
    if artisan_tier not in ("palier_1_proximite", "palier_2_maitre", "palier_3_entreprise"):
        artisan_tier = "palier_1_proximite"
    commune_rattachement = (payload.get("commune_rattachement") or "").strip()
    ville_val = (payload.get("ville") or commune_rattachement or "").strip()[:120]
    first_name_in = (payload.get("first_name") or payload.get("prenom") or "").strip()[:80]
    last_name_in = (payload.get("last_name") or payload.get("nom_famille") or "").strip()[:80]
    full_name_in = (payload.get("nom") or "").strip()[:160]
    if not full_name_in and (first_name_in or last_name_in):
        full_name_in = f"{first_name_in} {last_name_in}".strip()
    whatsapp_interview_requested = bool(payload.get("whatsapp_interview_requested", False))
    cnmci_number = (payload.get("cnmci_number") or "").strip()
    cnmci_card = (payload.get("cnmci_card_b64") or "").strip()
    rccm_number = (payload.get("rccm_number") or "").strip()
    rccm_document = (payload.get("rccm_document_b64") or "").strip()
    compte_contribuable = (payload.get("compte_contribuable") or "").strip()
    dfe_document = (payload.get("dfe_document_b64") or "").strip()

    cni_number = (payload.get("cni_number") or provider.kyc_cni_number or "").strip()
    cni_expiry = (payload.get("cni_expiry") or (provider.kyc_cni_expiry.isoformat() if provider.kyc_cni_expiry else "")).strip()
    cni_mrz = (payload.get("cni_mrz") or provider.kyc_cni_mrz or "").strip()[:120]
    cni_recto = (payload.get("cni_recto_b64") or "").strip()
    cni_verso = (payload.get("cni_verso_b64") or "").strip()
    selfie = (payload.get("selfie_b64") or "").strip()
    existing_recto_url = (provider.kyc_cni_recto_url or provider.cni_recto_url or provider.cni_url or "").strip()
    existing_verso_url = (provider.kyc_cni_verso_url or provider.cni_verso_url or "").strip()
    existing_selfie_url = (provider.kyc_selfie_url or provider.selfie_url or "").strip()
    casier_doc = (payload.get("casier_judiciaire_b64") or "").strip()
    casier_date_raw = (payload.get("casier_date_emission") or (provider.casier_date_emission.isoformat() if provider.casier_date_emission else "")).strip()
    casier_date_obj = None
    if casier_date_raw:
        try:
            casier_date_obj = datetime.strptime(casier_date_raw, "%Y-%m-%d").date()
        except ValueError:
            casier_date_obj = None
    cert_med_doc = (payload.get("certificat_medical_b64") or "").strip()
    ref_nom = (payload.get("reference_contact_nom") or "").strip()[:120]
    ref_tel = (payload.get("reference_contact_tel") or "").strip()[:32]
    ref2_nom = (payload.get("reference_contact_2_nom") or "").strip()[:120]
    ref2_tel = (payload.get("reference_contact_2_tel") or "").strip()[:32]
    rdv_raw = (payload.get("entretien_physique_rdv_at") or "").strip()
    rdv_lieu = (payload.get("entretien_physique_lieu") or "").strip()[:160]
    rdv_dt = None
    if rdv_raw:
        try:
            rdv_dt = datetime.fromisoformat(rdv_raw.replace("Z", "+00:00"))
            if timezone.is_naive(rdv_dt):
                rdv_dt = timezone.make_aware(rdv_dt, timezone.get_current_timezone())
        except ValueError:
            rdv_dt = None

    regime_kyc = (
        getattr(provider.category, "regime_kyc", "STANDARD_TERRAIN")
        if provider.category_id
        else "STANDARD_TERRAIN"
    ) or "STANDARD_TERRAIN"
    is_sensitive = regime_kyc == "SENSIBLE_CASIER"

    errors = {}
    if not cni_number:
        errors["cni_number"] = ["Ce champ est requis."]
    elif len(cni_number) < 5:
        errors["cni_number"] = ["Numero de CNI trop court."]
    if not cni_recto and not existing_recto_url:
        errors["cni_recto_b64"] = ["Photo recto requise."]
    if not cni_verso and not existing_verso_url:
        errors["cni_verso_b64"] = ["Photo verso requise."]
    if not selfie and not existing_selfie_url:
        errors["selfie_b64"] = ["Selfie requis."]

    if is_sensitive:
        if not casier_doc and not getattr(provider, "casier_judiciaire_url", ""):
            errors["casier_judiciaire_b64"] = [
                "Extrait ou recepisse de casier judiciaire requis pour ce metier sensible."
            ]
        if not casier_date_obj:
            errors["casier_date_emission"] = [
                "Date d'emission du casier judiciaire requise (moins de 3 mois)."
            ]
        elif (timezone.now().date() - casier_date_obj).days > 92:
            errors["casier_date_emission"] = [
                "Ce casier judiciaire date de plus de 3 mois. Fournissez un extrait recent."
            ]
        if not ref_nom and not getattr(provider, "reference_contact_nom", ""):
            errors["reference_contact_nom"] = [
                "Nom du 1er contact de reference (ancien employeur / tuteur) requis."
            ]
        if not ref_tel and not getattr(provider, "reference_contact_tel", ""):
            errors["reference_contact_tel"] = [
                "Telephone du 1er contact de reference requis."
            ]
        if not ref2_nom and not getattr(provider, "reference_contact_2_nom", ""):
            errors["reference_contact_2_nom"] = [
                "Nom du 2e contact de reference terrain requis."
            ]
        if not ref2_tel and not getattr(provider, "reference_contact_2_tel", ""):
            errors["reference_contact_2_tel"] = [
                "Telephone du 2e contact de reference terrain requis."
            ]
        whatsapp_interview_requested = True

    # Date d'expiration : requise, valide, et NON expirée (KYC strict).
    expiry_date = None
    if not cni_expiry:
        errors["cni_expiry"] = ["Cette date est requise."]
    else:
        try:
            expiry_date = datetime.strptime(cni_expiry, "%Y-%m-%d").date()
            if expiry_date <= timezone.now().date():
                errors["cni_expiry"] = [
                    "Cette pièce d'identité est expirée. Fournissez une CNI valide."
                ]
        except ValueError:
            errors["cni_expiry"] = ["Date invalide (format attendu : AAAA-MM-JJ)."]

    # Les photos doivent être de vraies images base64 (ou PDF pour casier/certificat).
    for key, val in (
        ("cni_recto_b64", cni_recto),
        ("cni_verso_b64", cni_verso),
        ("selfie_b64", selfie),
    ):
        if val and not val.startswith("data:image/"):
            errors[key] = ["Image invalide."]

    for key, val in (
        ("casier_judiciaire_b64", casier_doc),
        ("certificat_medical_b64", cert_med_doc),
    ):
        if val and not (val.startswith("data:image/") or val.startswith("data:application/pdf")):
            errors[key] = ["Document image ou PDF invalide."]

    if errors:
        return JsonResponse({"error": "validation_failed", "fields": errors}, status=400)

    # Stockage robuste : on envoie les pièces sur Cloudinary (URL persistante)
    # plutôt que de garder le base64 brut en base. Repli base64 si l'upload
    # échoue (on ne perd jamais le document).
    from .views import _decode_and_save_media

    def _store(b64: str, prefix: str) -> str:
        try:
            url = _decode_and_save_media(b64, "kyc", prefix)
            return url or ""
        except Exception:
            return ""

    # Mise a jour identite si renseignee
    user_updates = []
    if first_name_in and first_name_in != (user.first_name or ""):
        user.first_name = first_name_in
        user_updates.append("first_name")
    if last_name_in and last_name_in != (user.last_name or ""):
        user.last_name = last_name_in
        user_updates.append("last_name")
    if user_updates:
        user.save(update_fields=user_updates)
    if full_name_in:
        provider.nom = full_name_in
    if ville_val:
        provider.ville = ville_val

    # Mise à jour fournisseur selon son palier (plafond reste protege jusqu'a approbation admin)
    provider.artisan_tier = artisan_tier
    if commune_rattachement:
        provider.commune_rattachement = commune_rattachement
    provider.whatsapp_interview_requested = whatsapp_interview_requested
    if cnmci_number:
        provider.cnmci_number = cnmci_number
    if cnmci_card:
        saved_cnmci = _store(cnmci_card, "cnmci_card")
        if saved_cnmci:
            provider.cnmci_card_url = saved_cnmci
    if rccm_number:
        provider.rccm_number = rccm_number
    if rccm_document:
        saved_rccm = _store(rccm_document, "rccm_doc")
        if saved_rccm:
            provider.rccm_document_url = saved_rccm
    if compte_contribuable:
        provider.compte_contribuable = compte_contribuable
    if dfe_document:
        saved_dfe = _store(dfe_document, "dfe_doc")
        if saved_dfe:
            provider.dfe_document_url = saved_dfe
    if casier_date_obj:
        provider.casier_date_emission = casier_date_obj

    # Ne pas augmenter le plafond d'intervention tant que l'admin n'a pas valide
    if provider.statut == Provider.Status.VALID:
        if artisan_tier == "palier_3_entreprise" and getattr(provider, "is_task_force_b2b", False):
            provider.plafond_intervention_fcfa = 10000000
        elif artisan_tier == "palier_2_maitre":
            provider.plafond_intervention_fcfa = 500000
        else:
            provider.plafond_intervention_fcfa = 100000
    else:
        provider.plafond_intervention_fcfa = 100000

    # Execution reelle et deterministe du moteur Smart KYC & ONECI-MRZ
    from .kyc_engine import run_kyc_verification

    verification = run_kyc_verification(
        cni_number=cni_number,
        cni_recto_b64=cni_recto,
        cni_verso_b64=cni_verso,
        selfie_b64=selfie,
        hash_recto="",
        hash_verso="",
        hash_selfie="",
        cni_expiry=expiry_date,
        mrz_text=cni_mrz,
        provider_id=provider.pk,
        provider_name=provider.nom or "",
        expected_first_name=first_name_in or user.first_name or "",
        expected_last_name=last_name_in or user.last_name or "",
    )
    if verification.auto_decision == "rejected":
        blocking_details = [
            c.detail for c in verification.checks if c.is_blocking and not c.passed
        ]
        msg = (
            blocking_details[0]
            if blocking_details
            else "Verification automatique echouee. Corrigez les photos ou la piece soumise."
        )
        provider.auto_check_score = verification.score
        provider.auto_check_result = verification.to_dict()
        provider.auto_check_at = timezone.now()
        provider.kyc_status = "rejected"
        provider.kyc_rejection_reason = " | ".join(blocking_details)[:500] or msg
        provider.statut = Provider.Status.REFUSED
        provider.refusal_reason = provider.kyc_rejection_reason
        provider.save(update_fields=[
            "auto_check_score", "auto_check_result", "auto_check_at",
            "kyc_status", "kyc_rejection_reason", "statut", "refusal_reason",
        ])
        return JsonResponse(
            {
                "error": "kyc_auto_rejected",
                "status": "rejected",
                "message": msg,
                "score": verification.score,
                "auto_check_score": verification.score,
                "hints": verification.hints,
                "verification": verification.to_dict(),
                "auto_check_result": verification.to_dict(),
            },
            status=400,
        )

    provider.kyc_cni_number = cni_number
    provider.kyc_cni_mrz = cni_mrz
    recto_url = _store(cni_recto, "cni_recto") if cni_recto else existing_recto_url
    verso_url = _store(cni_verso, "cni_verso") if cni_verso else existing_verso_url
    selfie_url = _store(selfie, "selfie") if selfie else existing_selfie_url
    if not recto_url or not verso_url or not selfie_url:
        return JsonResponse(
            {
                "error": "media_save_failed",
                "message": "Impossible d'enregistrer une des photos KYC. Verifiez le format (JPEG/PNG) et reessayez.",
            },
            status=400,
        )
    provider.kyc_cni_recto_url = recto_url
    provider.kyc_cni_verso_url = verso_url
    provider.kyc_selfie_url = selfie_url
    # Synchronise les champs d affichage Admin (utile pour les inscrits Express 60s)
    provider.cni_recto_url = recto_url
    provider.cni_url = recto_url
    provider.cni_verso_url = verso_url
    provider.selfie_url = selfie_url
    if casier_doc:
        saved_casier = _store(casier_doc, "casier")
        if saved_casier:
            provider.casier_judiciaire_url = saved_casier
    if cert_med_doc:
        saved_cert = _store(cert_med_doc, "cert_medical")
        if saved_cert:
            provider.certificat_medical_url = saved_cert
    if ref_nom:
        provider.reference_contact_nom = ref_nom
    if ref_tel:
        provider.reference_contact_tel = ref_tel
    if ref2_nom:
        provider.reference_contact_2_nom = ref2_nom
    if ref2_tel:
        provider.reference_contact_2_tel = ref2_tel
    if rdv_dt is not None:
        provider.entretien_physique_rdv_at = rdv_dt
    if rdv_lieu:
        provider.entretien_physique_lieu = rdv_lieu
    provider.kyc_status = "under_review" if verification.auto_decision == "under_review" else "pending"
    provider.kyc_rejection_reason = ""
    if provider.statut == Provider.Status.REFUSED:
        provider.statut = Provider.Status.PENDING
        provider.refusal_reason = ""
    provider.kyc_submitted_at = timezone.now()
    provider.kyc_cni_expiry = expiry_date
    provider.auto_check_score = verification.score
    provider.auto_check_result = verification.to_dict()
    provider.auto_check_at = timezone.now()
    provider.kyc_image_hashes = verification.image_hashes

    provider.save(update_fields=[
        "nom", "ville", "statut", "refusal_reason",
        "artisan_tier", "commune_rattachement", "whatsapp_interview_requested",
        "cnmci_number", "cnmci_card_url", "rccm_number", "rccm_document_url",
        "compte_contribuable", "dfe_document_url", "plafond_intervention_fcfa",
        "kyc_cni_number", "kyc_cni_mrz", "kyc_cni_recto_url", "kyc_cni_verso_url",
        "kyc_selfie_url", "cni_recto_url", "cni_url", "cni_verso_url", "selfie_url",
        "kyc_status", "kyc_rejection_reason", "kyc_submitted_at", "kyc_cni_expiry",
        "casier_judiciaire_url", "casier_date_emission", "certificat_medical_url",
        "reference_contact_nom", "reference_contact_tel",
        "reference_contact_2_nom", "reference_contact_2_tel",
        "entretien_physique_rdv_at", "entretien_physique_lieu",
        "auto_check_score", "auto_check_result", "auto_check_at", "kyc_image_hashes",
    ])

    return JsonResponse({
        "status": provider.kyc_status,
        "score": verification.score,
        "auto_check_score": verification.score,
        "confidence": verification.confidence,
        "hints": verification.hints,
        "verification": verification.to_dict(),
        "auto_check_result": verification.to_dict(),
        "message": (
            f"Dossier KYC analyse (score {verification.score}/100) et transmis a l'equipe BABIFIX. "
            "Validation finale sous 24h."
        ),
    }, status=200)


# =============================================================================
# PAIEMENTS SÉCURISÉS (Acompte / Solde)
# =============================================================================
from django.utils import timezone

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_reservation_paiement_acompte(request):
    """
    POST /api/reservation/paiement-acompte/
    Désactivé hors DEBUG (les paiements passent par GeniusPay / webhook HMAC).
    """
    from django.conf import settings as _dj_settings

    if not getattr(_dj_settings, "DEBUG", False):
        return JsonResponse(
            {"error": "payment_gateway_required", "detail": "Utilisez GeniusPay pour régler l'acompte."},
            status=410,
        )
    try:
        data = json.loads(request.body)
        reservation = Reservation.objects.get(
            id=data['reservation_id'],
            client_user__id=request.api_user_id,
            statut=Reservation.Status.DEVIS_ACCEPTE  # Doit être accepté
        )
    except (Reservation.DoesNotExist, KeyError):
        return JsonResponse({"error": "reservation_invalide"}, status=404)

    if reservation.acompte_valide:
        return JsonResponse({"error": "acompte_deja_verse"}, status=400)

    # Calcul de l'acompte (30% ici, ajustable selon le métier)
    taux_acompte = Decimal('0.30')
    acompte = (reservation.montant * taux_acompte).quantize(Decimal('0.01'))

    # --- SIMULATION PAIEMENT (CinetPay / GeniusPay) ---
    # Ici, vous appelez votre fournisseur de paiement.
    # Ex: succes = genius_pay.debiter(acompte, reservation.client_user)
    succes_paiement = True  # Simulé pour MVP/Démo

    if succes_paiement:
        reservation.montant_verse = acompte
        reservation.montant_restant = reservation.montant - acompte
        reservation.acompte_valide = True
        reservation.statut = Reservation.Status.DEVIS_ACCEPTE  # On garde le nommage mais logique métier OK
        reservation.save()

        # Notification au Prestataire : il peut commencer
        if reservation.assigned_provider and reservation.assigned_provider.user:
            send_push_notification(
                reservation.assigned_provider.user.id,
                "Acompte reçu - Travail autorisé",
                f"L'acompte de {acompte} FCFA est bloqué. Vous pouvez démarrer l'intervention.",
                "success"
            )

        return JsonResponse({
            "ok": True,
            "acompte": str(acompte),
            "restant": str(reservation.montant_restant),
            "statut": reservation.statut
        })
    else:
        return JsonResponse({"error": "echec_paiement"}, status=402)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_reservation_paiement_solde(request):
    """
    POST /api/reservation/paiement-solde/
    Désactivé hors DEBUG (les paiements passent par GeniusPay / webhook HMAC).
    """
    from django.conf import settings as _dj_settings

    if not getattr(_dj_settings, "DEBUG", False):
        return JsonResponse(
            {"error": "payment_gateway_required", "detail": "Utilisez GeniusPay pour régler le solde."},
            status=410,
        )
    try:
        data = json.loads(request.body)
        reservation = Reservation.objects.get(
            id=data['reservation_id'],
            client_user__id=request.api_user_id,
            statut=Reservation.Status.EN_ATTENTE_CLIENT  # Le presta a terminé
        )
    except (Reservation.DoesNotExist, KeyError):
        return JsonResponse({"error": "reservation_invalide"}, status=404)

    if not reservation.acompte_valide:
        return JsonResponse({"error": "versez_acompte_dabord"}, status=400)

    if reservation.solde_valide:
        return JsonResponse({"error": "deja_regle"}, status=400)

    montant_solde = reservation.montant_restant

    # --- SIMULATION PAIEMENT SOLDE ---
    succes_paiement = True  # Simulé

    if succes_paiement:
        reservation.montant_verse = reservation.montant
        reservation.montant_restant = 0
        reservation.solde_valide = True
        reservation.statut = Reservation.Status.TERMINEE
        reservation.save()

        # ICI : VRAI TRANSFERT VERS LE PRESTATAIRE (Banque/Génius/CinetPay)
        # transferer_fonds(reservation.assigned_provider, reservation.montant)

        # Notifier le Prestataire : il reçoit son argent
        if reservation.assigned_provider and reservation.assigned_provider.user:
            send_push_notification(
                reservation.assigned_provider.user.id,
                "Paiement final reçu",
                f"Félicitations ! Le solde de {montant_solde} FCFA a été payé. Fonds transférés.",
                "success"
            )

        return JsonResponse({
            "ok": True,
            "message": "Transaction totalement finalisée.",
            "statut": reservation.statut
        })
    else:
        return JsonResponse({"error": "echec_paiement_solde"}, status=402)


# =============================================================================
# RATINGS  :  Avis clients sur prestataire
# =============================================================================
@csrf_exempt
@require_http_methods(["GET"])
@require_api_auth(["prestataire"])
def api_prestataire_ratings(request):
    """
    GET /api/prestataire/ratings/
    Retourne la liste des avis/notes laissés par les clients pour ce prestataire.
    Réponse : { "ratings": [ { "reference", "rating", "comment", "date", "client_name" } ] }
    """
    try:
        provider = Provider.objects.get(user_id=request.api_user_id)
    except Provider.DoesNotExist:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    # Récupérer tous les ratings du prestataire (via related_name='ratings' sur Rating.provider)
    ratings_qs = provider.ratings.select_related('reservation', 'client').order_by('-created_at')

    ratings_list = []
    for r in ratings_qs:
        ratings_list.append({
            "reference": r.reservation.reference if r.reservation else "",
            "rating": r.note,
            "comment": r.commentaire or "",
            "date": r.created_at.isoformat() if r.created_at else None,
            "client_name": r.client.get_full_name() if r.client else "Client",
        })

    return JsonResponse({"ratings": ratings_list})


# =============================================================================
# RATINGS  :  Avis clients sur prestataire
# =============================================================================
# PRESTATAIRE  :  Historique des paiements
# =============================================================================
@csrf_exempt
@require_api_auth(["prestataire", "admin"])
@require_GET
def api_prestataire_payments_history(request):
    """
    GET /api/prestataire/payments/history/
    Retourne tous les paiements du prestataire avec détails (réservation, client, etc.).
    """
    user_id = request.api_user_id
    provider = Provider.objects.filter(user_id=user_id).first()
    if not provider:
        return JsonResponse({"error": "Profil prestataire introuvable"}, status=404)

    payments = (
        Payment.objects.filter(
            Q(reservation__assigned_provider=provider) | Q(prestataire=provider.nom)
        )
        .exclude(reference__startswith="PREMIUM-")
        .exclude(reference__startswith="CAUTION-")
        .select_related("reservation", "reservation__client_user")
        .distinct()
        .order_by("-created_at", "-id")[:100]
    )
    result = []
    for pay in payments:
        res = pay.reservation
        client_name = ""
        service_title = ""
        reference = ""
        if res:
            reference = res.reference
            service_title = getattr(res, "titre", None) or getattr(res, "title", "") or ""
            if res.client_user:
                client_name = res.client_user.get_full_name() or res.client_user.username
            elif res.client:
                client_name = res.client

        raw_montant = str(pay.montant or "0").replace("€", "").replace("FCFA", "").strip()
        try:
            gross_val = float(raw_montant)
        except ValueError:
            gross_val = 0.0

        raw_commission = str(pay.commission or "0").replace("€", "").replace("FCFA", "").strip()
        try:
            commission_val = float(raw_commission)
        except ValueError:
            commission_val = 0.0

        net_val = gross_val - commission_val

        result.append({
            "id": pay.pk,
            "reference": pay.reference,
            "reservation_reference": reference,
            "client_name": client_name,
            "service_title": service_title,
            "montant_brut": int(gross_val),
            "commission": int(commission_val),
            "net": int(net_val),
            "etat": pay.etat,
            "type_paiement": pay.type_paiement,
            "date": pay.created_at.isoformat() if pay.created_at else None,
        })

    return JsonResponse({"payments": result})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def api_run_reminders(request):
    """Déclenche les relances email (prestataires inactifs, devis/demandes en
    attente). À appeler par un cron externe gratuit (ex. cron-job.org) une fois
    par jour : GET /api/internal/run-reminders/?key=<CRON_SECRET>.
    Protégé par la variable d'environnement CRON_SECRET."""
    import os
    from io import StringIO
    from django.core.management import call_command

    expected = (os.getenv("CRON_SECRET", "") or "").strip()
    key = (request.GET.get("key") or request.POST.get("key") or "").strip()
    if not expected or key != expected:
        return JsonResponse({"error": "forbidden"}, status=403)
    out = StringIO()
    try:
        call_command("send_reminders", stdout=out)
    except Exception as exc:  # noqa: BLE001
        logger.exception("run-reminders a échoué")
        return JsonResponse({"error": "command_failed", "detail": str(exc)}, status=500)
    return JsonResponse({"ok": True, "result": out.getvalue().strip()})


# ---------------------------------------------------------------------------
# VIVACITE BIOMETRIQUE ACTIVE (Liveness Challenge Instagram / Banking)
# ---------------------------------------------------------------------------
@csrf_exempt
@require_http_methods(["GET"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_kyc_liveness_challenge(request):
    """
    GET /api/prestataire/kyc/liveness/challenge/
    Delivre un defi aleatoire de vivacite (mouvements de tete) signe et horodate.
    """
    from .kyc_liveness import generate_liveness_challenge
    challenge = generate_liveness_challenge(request.api_user_id)
    return JsonResponse(challenge, status=200)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_kyc_liveness_verify(request):
    """
    POST /api/prestataire/kyc/liveness/verify/
    Verifie les 3 captures de mouvement de tete soumises pour le defi de vivacite.
    Body JSON : {
        "token": "...",
        "frames": [ "data:image/jpeg;base64,...", "...", "..." ]
    }
    """
    from .kyc_liveness import verify_challenge_token, evaluate_liveness_frames
    from django.contrib.auth.models import User

    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "invalid_json"}, status=400)

    token = (data.get("token") or "").strip()
    frames = data.get("frames") or []

    is_valid, payload = verify_challenge_token(token, request.api_user_id)
    if not is_valid:
        return JsonResponse({
            "error": "invalid_or_expired_challenge",
            "message": "Defi de vivacite invalide ou expire. Veuillez regenerer un defi.",
        }, status=400)

    sequence = payload.get("sequence", ["face_front", "turn_left", "turn_right"])
    result = evaluate_liveness_frames(frames, sequence)

    if result.passed:
        try:
            user = User.objects.get(id=request.api_user_id)
            provider = Provider.objects.get(user=user)
            auto_res = provider.auto_check_result or {}
            already_verified = bool((auto_res.get("liveness") or {}).get("verified"))
            auto_res["liveness"] = {
                "verified": True,
                "score": result.score,
                "details": result.details,
                "verified_at": timezone.now().isoformat(),
            }
            provider.auto_check_result = auto_res
            if not already_verified:
                provider.auto_check_score = min(100, (provider.auto_check_score or 0) + 30)
            if len(frames) > 0:
                from .views import _decode_and_save_media
                front_url = _decode_and_save_media(frames[0], "kyc", "liveness_verified")
                if front_url:
                    provider.photo_portrait_url = front_url
            provider.save(update_fields=["auto_check_result", "auto_check_score", "photo_portrait_url"])
        except Exception as e:
            logger.warning("Erreur mise a jour liveness provider : %s", e)

    return JsonResponse({
        "passed": result.passed,
        "score": result.score,
        "details": result.details,
        "rejection_reason": result.rejection_reason,
        "message": "Vivacite biometrique certifiee avec succes !" if result.passed else "Epreuve de vivacite non concluante.",
    }, status=200 if result.passed else 400)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_supervisor_request_call(request):
    """
    POST /api/prestataire/supervisor/request-call/
    Permet à l'artisan de planifier ou solliciter son micro-entretien WhatsApp de 5 minutes
    avec le superviseur officiel Babifix de sa commune.
    """
    from django.contrib.auth.models import User
    from django.utils import timezone

    try:
        user = User.objects.get(id=request.api_user_id)
        provider = Provider.objects.get(user=user)
    except (User.DoesNotExist, Provider.DoesNotExist):
        return JsonResponse({"error": "provider_not_found"}, status=404)

    try:
        data = json.loads(request.body or "{}")
    except Exception:
        data = {}

    commune = (data.get("commune") or provider.commune_rattachement or "Abidjan").strip()
    provider.whatsapp_interview_requested = True
    provider.commune_rattachement = commune
    provider.save(update_fields=["whatsapp_interview_requested", "commune_rattachement"])

    import os as _os
    import urllib.parse
    phone_superviseur = "".join(ch for ch in (_os.getenv("SUPERVISOR_WHATSAPP_PHONE", "") or "") if ch.isdigit())
    message_preformatte = (
        f"Bonjour Superviseur Babifix ({commune}), je suis {provider.nom} "
        f"({provider.specialite}). Je souhaite planifier mon entretien de verification."
    )
    whatsapp_url = (
        f"https://wa.me/{phone_superviseur}?text={urllib.parse.quote(message_preformatte)}"
        if phone_superviseur
        else ""
    )

    return JsonResponse({
        "ok": True,
        "message": (
            "Demande d'entretien enregistree. Notre superviseur vous recontactera."
            if not whatsapp_url
            else "Demande d'entretien enregistree."
        ),
        "whatsapp_url": whatsapp_url,
        "superviseur_commune": commune,
        "consignes": [
            "Avoir ses outils de travail a portee de main",
            "Etre dans un endroit calme avec une bonne connexion",
            "Avoir sa piece d'identite physique (CNI ou passeport)"
        ]
    }, status=200)
