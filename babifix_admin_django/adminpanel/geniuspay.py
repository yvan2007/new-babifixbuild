"""
GeniusPay : Passerelle de paiement Mobile Money (Côte d'Ivoire)
https://pay.genius.ci/docs/api

Opérateurs supportés (CI) : Orange Money, MTN MoMo, Wave, PawaPay
Flux : initiate → payment_url/checkout_url → webhook (HMAC-SHA256)
"""

import hashlib
import hmac
import json
import logging
import os
import uuid

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from .auth import require_api_auth
from .throttle import check_rate_limit, rate_limited_response
from .models import Payment, Reservation

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config (env vars : à renseigner dans .env ou settings.py)
# ---------------------------------------------------------------------------
GENIUSPAY_PUBLIC_KEY  = os.getenv("GENIUSPAY_PUBLIC_KEY",  getattr(settings, "GENIUSPAY_PUBLIC_KEY", ""))
GENIUSPAY_SECRET_KEY  = os.getenv("GENIUSPAY_SECRET_KEY",  getattr(settings, "GENIUSPAY_SECRET_KEY", ""))
GENIUSPAY_BASE_URL    = "https://geniuspay.ci/api/v1/merchant"   # new_Version (old: pay.genius.ci)
GENIUSPAY_WEBHOOK_URL = os.getenv("GENIUSPAY_WEBHOOK_URL", getattr(settings, "GENIUSPAY_WEBHOOK_URL", ""))
GENIUSPAY_SUCCESS_URL = os.getenv("GENIUSPAY_SUCCESS_URL", getattr(settings, "GENIUSPAY_SUCCESS_URL", ""))
GENIUSPAY_ERROR_URL   = os.getenv("GENIUSPAY_ERROR_URL",   getattr(settings, "GENIUSPAY_ERROR_URL", ""))

# Interrupteur explicite : GENIUSPAY_SIMULATE=true|1|yes force le mode
# simulation (auto-validation) quelles que soient les clés. Indispensable pour
# tester en ligne (Render) avec de vraies clés mais sans confirmation USSD
# réelle. Mettre la variable à false en production réelle.
GENIUSPAY_SIMULATE = os.getenv("GENIUSPAY_SIMULATE", "").strip().lower() in ("1", "true", "yes", "on")

# Mode SIMULATION : interrupteur explicite, OU clés sandbox (pk_sandbox/
# sk_sandbox), OU clés absentes → on auto-valide les paiements sans dépendre de
# l'API temps réel (utile en démo et sur Render). En clés LIVE, vrai flux + webhook.
GENIUSPAY_SANDBOX = (
    GENIUSPAY_SIMULATE
    or (GENIUSPAY_PUBLIC_KEY or "").startswith("pk_sandbox")
    or (GENIUSPAY_SECRET_KEY or "").startswith("sk_sandbox")
    or not GENIUSPAY_PUBLIC_KEY
    or not GENIUSPAY_SECRET_KEY
)

# Mapping opérateurs BABIFIX → codes GeniusPay
_OPERATOR_MAP = {
    "ORANGE_MONEY": "orange_money",
    "MTN_MOMO":     "mtn_money",
    "WAVE":         "wave",
    "PAWAPAY":      "pawapay",
    "MOOV":         "pawapay",   # PawaPay gère Moov via auto-routing
}

# Statuts antérieurs à la confirmation : passables à « Confirmee » au paiement
# de l'acompte. Au-delà, on ne régresse jamais le statut.
_PRE_CONFIRM_STATUSES = {
    "En attente", "PENDING", "DEMANDE_ENVOYEE", "DEVIS_ENVOYE", "DEVIS_ACCEPTE",
}


def _apply_caution_payment(reservation, payment) -> str:
    """Applique de facon idempotente le paiement d'une caution de visite de diagnostic.

    Debloque l'adresse exacte, fait passer la reservation a DEVIS_EN_COURS,
    enregistre les frais fixes de mise en relation en PlatformRevenue, et
    notifie le prestataire. Retourne 'caution'.
    """
    from decimal import Decimal
    from .models import PlatformConfig, PlatformRevenue
    from .views import transition_reservation

    cfg = PlatformConfig.get_solo()
    frais = Decimal(str(cfg.frais_mise_en_relation_fcfa or 0))
    montant_caution = reservation.caution_montant or Decimal("0")

    with transaction.atomic():
        res = Reservation.objects.select_for_update().get(pk=reservation.pk)
        if not res.caution_payee:
            if res.statut == Reservation.Status.VISITE_DIAGNOSTIC:
                transition_reservation(
                    res,
                    Reservation.Status.DEVIS_EN_COURS,
                    extra_fields={
                        "caution_payee": True,
                        "address_is_approximate": False,
                    },
                )
            else:
                res.caution_payee = True
                res.address_is_approximate = False
                res.save(update_fields=["caution_payee", "address_is_approximate"])
        if frais > 0 and not PlatformRevenue.objects.filter(payment=payment).exists():
            PlatformRevenue.objects.create(
                amount_fcfa=frais,
                source=PlatformRevenue.Source.COMMISSION,
                reference=res.reference,
                description=f"Frais de mise en relation (visite) {res.reference}",
                payment=payment,
            )

    try:
        from .push_dispatch import _schedule

        _schedule(
            [reservation.prestataire_user_id] if reservation.prestataire_user_id else [],
            "Caution reglee",
            (
                f"Le transport de {int(montant_caution)} FCFA est regle pour {reservation.reference}. "
                "Vous pouvez organiser la visite puis envoyer le devis."
            ),
            {"type": "caution.paid", "reference": reservation.reference},
        )
    except Exception:
        pass
    return "caution"


def _apply_payment_phase(reservation, payment) -> str:
    """Applique un paiement à la réservation SELON LA PHASE (acompte/solde).

    1er paiement (acompte non validé) = acompte ; 2e = solde. On se base sur
    ``acompte_valide`` pour ne PAS réécraser l'acompte au paiement du solde
    (sinon le client « repaie » le reste indéfiniment). Utilisé par l'init
    (simulation/sandbox) ET par le webhook. Retourne 'acompte' ou 'solde'.
    """
    from decimal import Decimal
    total = reservation.montant or Decimal("0")
    paid_now = Decimal(str(payment.montant or 0))
    if not reservation.acompte_valide:
        reservation.acompte_valide = True
        reservation.montant_verse = paid_now
        reservation.montant_restant = max(Decimal("0"), total - paid_now)
        fields = ["acompte_valide", "montant_verse", "montant_restant"]
        if reservation.statut in _PRE_CONFIRM_STATUSES:
            reservation.statut = Reservation.Status.CONFIRMED
            fields.append("statut")
        reservation.save(update_fields=fields)
        try:
            from .services.escrow_service import EscrowService
            EscrowService.ensure_hardware_pickup_order(reservation)
        except Exception:
            pass
        return "acompte"
    new_verse = (reservation.montant_verse or Decimal("0")) + paid_now
    if new_verse > total:
        new_verse = total
    reservation.montant_verse = new_verse
    reservation.montant_restant = max(Decimal("0"), total - new_verse)
    fields = ["montant_verse", "montant_restant"]
    solde_complet = reservation.montant_restant <= 0
    if solde_complet:
        reservation.solde_valide = True
        fields.append("solde_valide")
    # ORDRE MÉTIER (Mobile Money) : le client confirme les travaux AVANT de payer
    # le solde. Si la confirmation est déjà faite et que le solde vient d'être
    # complété, on finalise ICI : passage « Terminee » + libération des fonds au
    # prestataire. (Si pas encore confirmé, on attend la confirmation.)
    if (
        solde_complet
        and reservation.client_confirme_prestation_at
        and reservation.statut not in ("Terminee", "Annulee")
    ):
        reservation.statut = Reservation.Status.DONE
        fields.append("statut")
    reservation.save(update_fields=fields)
    if solde_complet and reservation.client_confirme_prestation_at:
        try:
            from .services.escrow_service import EscrowService
            EscrowService.release_funds(reservation)
        except Exception:
            pass
        try:
            from .services.fidelite_service import FideliteService
            from .services.referral_service import ReferralService
            FideliteService.award_for_reservation(reservation)
            if reservation.client_user_id:
                ReferralService.validate_first_booking_reward(reservation.client_user)
            if reservation.assigned_provider_id and getattr(reservation.assigned_provider, "user_id", None):
                ReferralService.validate_first_booking_reward(reservation.assigned_provider.user)
        except Exception:
            pass
    return "solde"


def _send_receipt_email(payment) -> None:
    """Genere le recu PDF client et l'envoie par e-mail (silencieux si echec)."""
    try:
        from .services.email_service import format_fcfa, format_french_date, send_babifix_html_email
        from .services.invoice_service import InvoiceService

        res = getattr(payment, "reservation", None)
        client_user = getattr(res, "client_user", None) if res else None
        if not (client_user and client_user.email):
            return
        pdf_bytes = InvoiceService.generate_pdf(payment, is_client_view=True)
        if not pdf_bytes:
            return
        invoice_number = InvoiceService.generate_invoice_number(payment)
        send_babifix_html_email(
            to_email=client_user.email,
            subject=f"BABIFIX : Recu de paiement {invoice_number}",
            template_name="emails/receipt_email.html",
            context={
                "invoice_number": invoice_number,
                "reference": res.reference,
                "service_title": getattr(res, "title", None) or res.reference,
                "montant": format_fcfa(payment.montant),
                "operateur": (
                    getattr(res, "mobile_money_operator", "") or getattr(payment, "type_paiement", "") or "Mobile Money CI"
                ).replace("_", " "),
                "date_emission": format_french_date(getattr(payment, "created_at", None), with_time=True),
                "client_name": (client_user.get_full_name() or client_user.username),
            },
            attachments=[(f"recu_{invoice_number}.pdf", pdf_bytes, "application/pdf")],
            async_send=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Erreur envoi recu PDF pour paiement %s: %s",
            getattr(payment, "reference", "?"), exc,
        )


# ---------------------------------------------------------------------------
# HTTP helper : stdlib urllib (aucune dépendance externe)
# ---------------------------------------------------------------------------
def _genius_request(method: str, path: str, payload: dict | None = None) -> dict:
    """Appel REST vers l'API GeniusPay via cloudscraper (bypass Cloudflare)."""
    import cloudscraper

    scraper = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "desktop": True})
    url = GENIUSPAY_BASE_URL + path
    headers = {
        "Authorization":    f"Bearer {GENIUSPAY_PUBLIC_KEY}",
        "Accept":           "application/json, text/plain, */*",
        "Accept-Language":  "fr-FR,fr;q=0.9",
    }
    try:
        resp = scraper.request(method.upper(), url, json=payload, headers=headers, timeout=20)
        if resp.status_code >= 400:
            logger.error("GeniusPay HTTP %d %s %s : %s", resp.status_code, method, path, resp.text[:500])
            return {"success": False, "error": resp.text, "status_code": resp.status_code}
        return resp.json()
    except Exception as exc:
        logger.error("GeniusPay network error: %s", exc)
        return {"success": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# Vérification signature webhook
# Formula : HMAC-SHA256(timestamp + "." + json_body_string, secret_key)
# ---------------------------------------------------------------------------
def _verify_webhook_signature(raw_body: bytes, timestamp: str, received_sig: str) -> bool:
    # Lu à CHAQUE appel (pas GENIUSPAY_SECRET_KEY, figée une fois pour toutes à
    # l'import du module) : @override_settings dans les tests ne modifie que
    # django.conf.settings, jamais une constante déjà liée ailleurs : sans ça
    # la vérif utilisait toujours la valeur au démarrage du process, rendant
    # tout test de signature impossible à isoler (et masquant tout bug réel
    # dans cette fonction elle-même).
    # settings.GENIUSPAY_SECRET_KEY (pas os.getenv) : Django lit déjà la
    # variable d'environnement UNE fois dans config/settings.py, et c'est
    # SEULEMENT l'attribut sur l'objet settings qu'@override_settings peut
    # patcher : os.getenv relit l'environnement brut du process et ignore
    # toujours ce patch (c'est ce qui masquait ce chemin aux tests).
    secret = getattr(settings, "GENIUSPAY_SECRET_KEY", "")
    if not secret:
        if getattr(settings, "DEBUG", False):
            logger.warning("GENIUSPAY_SECRET_KEY non configuree : signature toleree en DEV uniquement.")
            return True
        logger.error("SECURITE : GENIUSPAY_SECRET_KEY absente en production, webhook rejete.")
        return False

    # Protection anti-rejeu (replay attack) : le timestamp ne doit pas dater de plus de 5 minutes
    if timestamp:
        try:
            import time
            ts_float = float(timestamp)
            if abs(time.time() - ts_float) > 300:
                logger.warning("GeniusPay webhook replay attack suspectee : timestamp hors fenetre de 5 min (%s)", timestamp)
                return False
        except (ValueError, TypeError):
            logger.warning("GeniusPay webhook timestamp invalide : %s", timestamp)
            return False

    try:
        body_str = raw_body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    message = (timestamp + "." + body_str).encode("utf-8")
    expected = hmac.new(
        secret.encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, received_sig or "")


# ---------------------------------------------------------------------------
# PAYOUT : versement SORTANT (retrait prestataire / remboursement client)
# ---------------------------------------------------------------------------
# Cette fonction manquait purement et simplement : WalletService.process_withdrawal
# et EscrowService.process_client_refund l'importaient toutes les deux, d'où un
# ImportError -> retraits prestataire et remboursements client cassés.
#
# Chemin de l'endpoint configurable SANS redéploiement (les agrégateurs le
# nomment diversement : /payouts, /transfers, /disbursements...). À ajuster via
# la variable d'env GENIUSPAY_PAYOUT_PATH selon la doc GeniusPay.
GENIUSPAY_PAYOUT_PATH = os.getenv("GENIUSPAY_PAYOUT_PATH", "/payouts")

# Opérateurs tels que STOCKÉS dans le wallet prestataire (minuscules) → GeniusPay.
# Le wallet enregistre 'mtn'/'orange'/'wave'/'moov', alors que _OPERATOR_MAP
# utilise les codes BABIFIX ('MTN_MOMO'…) : on accepte les DEUX conventions.
_PAYOUT_OPERATOR_MAP = {
    "mtn":    "mtn_money",
    "orange": "orange_money",
    "wave":   "wave",
    "moov":   "pawapay",   # PawaPay route Moov
}


def _normalize_payout_operator(operator: str) -> str:
    """Renvoie le code GeniusPay, quelle que soit la convention d'entrée."""
    raw = (operator or "").strip()
    if not raw:
        return ""
    if raw.upper() in _OPERATOR_MAP:
        return _OPERATOR_MAP[raw.upper()]
    return _PAYOUT_OPERATOR_MAP.get(raw.lower(), "")


def geniuspay_send_payout(
    *,
    amount,
    phone: str,
    operator: str,
    recipient_name: str = "",
    reference: str = "",
    description: str = "",
) -> dict:
    """Verse de l'argent VERS un bénéficiaire Mobile Money.

    Utilisée par les RETRAITS prestataire et les REMBOURSEMENTS client.

    Contrat de retour attendu par les appelants :
      succès → {"ok": True, "status": "completed"|"pending", "external_reference": str}
      échec  → {"ok": False, "error": str}

    ⚠️ SÉCURITÉ ARGENT : l'appelant a DÉJÀ débité le solde et recrédite
    immédiatement si on renvoie ok=False. On ne renvoie donc JAMAIS ok=True sans
    confirmation de l'agrégateur (sauf mode simulation explicite) : en cas de
    doute, on échoue → l'argent revient au prestataire, jamais l'inverse.
    """
    from decimal import Decimal

    try:
        montant = int(Decimal(str(amount or 0)))
    except Exception:
        return {"ok": False, "error": "montant_invalide"}
    if montant <= 0:
        return {"ok": False, "error": "montant_invalide"}

    tel = (phone or "").strip()
    if not tel:
        return {"ok": False, "error": "telephone_manquant"}

    op = _normalize_payout_operator(operator)
    if not op:
        return {"ok": False, "error": f"operateur_non_supporte:{operator}"}

    ext_ref = reference or ("PAYOUT-" + uuid.uuid4().hex[:10].upper())

    # Mode SIMULATION (DEBUG / clés sandbox / GENIUSPAY_SIMULATE) : versement
    # auto-validé, exactement comme l'encaissement. Permet la démo de bout en
    # bout (retrait → solde à jour) sans virement réel.
    if settings.DEBUG or GENIUSPAY_SANDBOX:
        logger.info(
            "GeniusPay payout: SIMULATION : %s | %s XOF → %s (%s)",
            ext_ref, montant, tel, op,
        )
        return {
            "ok": True,
            "status": "completed",
            "external_reference": ext_ref,
            "simulated": True,
        }

    payload = {
        "amount": montant,
        "currency": "XOF",
        "payment_method": op,
        "reference": ext_ref,
        "description": description or "Versement BABIFIX",
        "recipient": {
            "name":    recipient_name or "Beneficiaire BABIFIX",
            "phone":   tel,
            "country": "CI",
        },
        "webhook_url": GENIUSPAY_WEBHOOK_URL or "",
        "metadata": {"reference": ext_ref},
    }

    resp = _genius_request("POST", GENIUSPAY_PAYOUT_PATH, payload)

    if not resp.get("success"):
        err = resp.get("message") or resp.get("error") or "erreur_geniuspay"
        logger.error("GeniusPay payout ECHEC %s : %s", ext_ref, err)
        return {"ok": False, "error": str(err)[:300]}

    data = resp.get("data") or {}
    remote_ref = data.get("reference") or data.get("transaction_id") or ext_ref
    raw_status = str(data.get("status") or resp.get("status") or "pending").lower()
    # Seuls les statuts explicitement finaux valent "completed" ; tout le reste
    # reste "pending" et sera confirmé par le webhook payout.*.
    status = (
        "completed"
        if raw_status in ("completed", "success", "successful", "paid", "done")
        else "pending"
    )
    logger.info(
        "GeniusPay payout OK %s → %s (%s)", ext_ref, remote_ref, status
    )
    return {"ok": True, "status": status, "external_reference": remote_ref}


# ---------------------------------------------------------------------------
# POST /api/paiements/geniuspay/initiate/
# ---------------------------------------------------------------------------
@csrf_exempt
@require_api_auth(["client", "prestataire", "admin"])
def geniuspay_initiate(request):
    """
    Initie un paiement GeniusPay pour une réservation.

    Body JSON :
      reservation    (int)    : ID de la réservation
      montant        (int)    : Montant en XOF (min 200)
      payment_method (str)    : ORANGE_MONEY | MTN_MOMO | WAVE | PAWAPAY | MOOV
                                Omettre → page de paiement hébergée (checkout_url)
      phone          (str)    : Téléphone du client (format international +225…)
      customer_name  (str)    : Nom affiché sur la passerelle
      customer_email (str)    : Email du client (optionnel)

    Réponse :
      transaction_id  : Référence GeniusPay (MTX-…)
      payment_url     : URL de paiement direct (si opérateur spécifié)
      checkout_url    : URL page hébergée (si pas d'opérateur)
      payment_id      : ID local du paiement
      status          : "pending"
    """
    if check_rate_limit(request, "geniuspay", max_requests=10, window=60):
        return rate_limited_response()

    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "invalid_json"}, status=400)

    reservation_id  = payload.get("reservation")
    montant         = payload.get("montant")
    payment_kind    = str(payload.get("kind") or "").strip().lower()
    operator_raw    = str(payload.get("payment_method", "")).upper().strip()
    phone           = str(payload.get("phone", "")).strip()
    customer_name   = str(payload.get("customer_name", "Client BABIFIX")).strip()
    customer_email  = str(payload.get("customer_email", "")).strip()

    if not reservation_id or (payment_kind != "caution" and not montant):
        return JsonResponse({"error": "missing_fields", "detail": "reservation et montant sont requis"}, status=400)

    # Accepte un ID numerique OU une reference (RES-... / E2E-...) sans jamais planter.
    try:
        if str(reservation_id).isdigit():
            reservation = Reservation.objects.get(pk=int(reservation_id))
        else:
            reservation = Reservation.objects.get(reference=str(reservation_id))
    except (Reservation.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"error": "reservation_not_found"}, status=404)

    # C3 - Verification d'ownership : la reservation doit appartenir a
    # l'utilisateur authentifie (ou etre assignee au prestataire).
    role = getattr(request, 'api_role', '')
    uid = int(request.api_user_id)
    is_owner = False
    if role == 'admin':
        is_owner = True
    elif role == 'client':
        is_owner = (getattr(reservation, 'client_user_id', None) == uid)
    elif role == 'prestataire':
        is_owner = (getattr(reservation, 'assigned_provider', None) is not None
                    and getattr(reservation.assigned_provider, 'user_id', None) == uid)
    if not is_owner:
        logger.warning('GeniusPay initiate - IDOR attempt: user %s tried reservation %s', uid, reservation.pk)
        return JsonResponse({'error': 'forbidden'}, status=403)

    from decimal import Decimal
    is_caution = payment_kind == "caution"
    if is_caution:
        if reservation.statut != Reservation.Status.VISITE_DIAGNOSTIC:
            return JsonResponse({"error": "invalide", "detail": "Aucune visite en attente de caution."}, status=400)
        if reservation.caution_payee:
            return JsonResponse({"error": "deja_paye", "detail": "La caution a deja ete reglee."}, status=409)
        from .models import PlatformConfig

        cfg = PlatformConfig.get_solo()
        caution_base = reservation.caution_montant or Decimal("0")
        if caution_base <= 0:
            return JsonResponse({"error": "caution_absente", "detail": "Aucun montant de caution defini."}, status=400)
        frais = Decimal(str(cfg.frais_mise_en_relation_fcfa or 0))
        montant_int = int((caution_base + frais).quantize(Decimal("1")))
        total = caution_base + frais
    else:
        try:
            montant_int = int(float(montant))
        except (TypeError, ValueError):
            return JsonResponse({"error": "invalid_amount"}, status=400)
        if montant_int < 200:
            return JsonResponse({"error": "amount_too_low", "detail": "Montant minimum : 200 XOF"}, status=400)
        # C2 - Validation du montant cote serveur.
        # Le montant ne doit pas depasser le reste a payer (montant - montant_verse).
        total = reservation.montant or Decimal('0')
        verse = reservation.montant_verse or Decimal('0')
        restant = max(Decimal('0'), total - verse)
        if restant <= 0:
            return JsonResponse({'error': 'already_paid', 'detail': 'Cette reservation est deja soldee.'}, status=400)
        if montant_int > int(restant) + 1:  # tolerance 1 FCFA pour arrondis
            logger.warning('GeniusPay initiate - amount tampering: requested %s, max %s', montant_int, restant)
            return JsonResponse({'error': 'amount_exceeds_balance', 'detail': 'Le montant depasse le solde restant (%s FCFA).' % int(restant)}, status=400)
        if montant_int < 200:
            return JsonResponse({'error': 'amount_too_low', 'detail': 'Montant minimum : 200 XOF'}, status=400)

    # Accepte un ID numérique OU une référence (RES-… / E2E-…) sans jamais planter.
    try:
        if str(reservation_id).isdigit():
            reservation = Reservation.objects.get(pk=int(reservation_id))
        else:
            reservation = Reservation.objects.get(reference=str(reservation_id))
    except (Reservation.DoesNotExist, ValueError, TypeError):
        return JsonResponse({"error": "reservation_not_found"}, status=404)

    # Persiste l'opérateur choisi AU PAIEMENT sur la réservation (l'opérateur
    # n'est plus demandé à la réservation : seulement le mode). Sert aussi de
    # cible pour un éventuel remboursement Mobile Money.
    if operator_raw in {"ORANGE_MONEY", "MTN_MOMO", "WAVE", "MOOV"}:
        if reservation.mobile_money_operator != operator_raw:
            reservation.mobile_money_operator = operator_raw
            try:
                reservation.save(update_fields=["mobile_money_operator"])
            except Exception:
                pass

    # Idempotence : paiement PENDING déjà existant ?
    existing = Payment.objects.filter(
        reservation=reservation,
        etat=Payment.State.PENDING,
    ).first()
    if existing:
        # En mode simulation (sandbox/dev), un pending périmé bloquerait
        # l'auto-validation → on le supprime pour repartir proprement.
        if GENIUSPAY_SANDBOX or settings.DEBUG:
            existing.delete()
        else:
            return JsonResponse({
                "transaction_id": existing.reference_externe,
                "payment_id":     existing.pk,
                "status":         "pending",
                "message":        "Paiement déjà en cours.",
            })

    if is_caution:
        payment_commission = Decimal("0")
        payment_ref = f"CAUTION-{reservation.reference}-{uuid.uuid4().hex[:6].upper()}"
        # Stocker montant_int (caution + frais de mise en relation) afin que la
        # verification webhook _finalize_completed_payment ne rejette pas en 400 amount_mismatch.
        payment_montant_saved = str(montant_int)
    else:
        # Commission alignee sur EscrowService / Devis.
        from .services.escrow_service import EscrowService
        from .services.wallet_service import _get_effective_commission_rate
        if reservation.payment_type == Reservation.PaymentType.ESPECES:
            # En mode ESPECES, le paiement en ligne regle la commission plateforme
            # (et eventuellement un surplus jusqu'au minimum 500 FCFA reverse au presta).
            _eq = EscrowService.quote(reservation)
            _expected_comm = (
                _eq.commission_montant
                if _eq.devis_id
                else Decimal(str(reservation.commission or montant_int))
            )
            payment_commission = min(Decimal(str(montant_int)), _expected_comm).quantize(Decimal("1"))
        else:
            devis = (
                reservation.devis_set.filter(statut="ACCEPTE").order_by("-created_at").first()
                or reservation.devis_set.filter(statut="ENVOYE").order_by("-created_at").first()
            )
            if devis and devis.commission_rate is not None:
                comm_rate = Decimal(str(devis.commission_rate)) / Decimal("100")
            elif reservation.assigned_provider:
                comm_rate = _get_effective_commission_rate(reservation.assigned_provider)
            elif total > 0 and reservation.commission:
                comm_rate = Decimal(str(reservation.commission)) / total
            else:
                comm_rate = Decimal("0.18")
            payment_commission = (Decimal(str(montant_int)) * comm_rate).quantize(Decimal("1"))
        payment_ref = "GPAY-" + uuid.uuid4().hex[:10].upper()
        payment_montant_saved = str(montant_int)

    # Creer le paiement local en PENDING
    payment = Payment.objects.create(
        reference=payment_ref,
        client=str(reservation.client) if reservation.client else "",
        prestataire=str(reservation.prestataire) if reservation.prestataire else "",
        montant=payment_montant_saved,
        commission=str(payment_commission),
        etat=Payment.State.PENDING,
        reservation=reservation,
        type_paiement=Payment.TypePaiement.MOBILE_MONEY,
        valide_par_admin=False,
        reference_externe="",
    )

    # Tentative reelle vers l'API GeniusPay
    def _do_fake_validation(ref: str) -> JsonResponse:
        """Simulation de validation : fallback quand l'API est indisponible."""
        payment.reference_externe = ref
        payment.etat = Payment.State.COMPLETE
        payment.save(update_fields=["reference_externe", "etat"])
        if is_caution:
            phase = _apply_caution_payment(reservation, payment)
        else:
            phase = _apply_payment_phase(reservation, payment)
        _send_receipt_email(payment)
        return JsonResponse({
            "ok":             True,
            "transaction_id": ref,
            "payment_id":     payment.pk,
            "amount":         montant_int,
            "payment_url":    "",
            "checkout_url":   "",
            "status":         "valide",
            "phase":          phase,
            "message": (
                "Caution de visite reglee !"
                if phase == "caution"
                else (
                    "Solde paye !"
                    if phase == "solde"
                    else "Acompte valide (simulation, API indisponible)."
                )
            ),
        })

    # Construire le payload GeniusPay
    genius_payload: dict = {
        "amount":   montant_int,
        "currency": "XOF",
        "customer": {
            "name":    customer_name,
            "email":   customer_email or f"client_{payment.pk}@babifix.ci",
            "phone":   phone or "",
            "country": "CI",
        },
        "metadata": {
            "reservation_id":  str(reservation.pk),
            "reservation_ref": str(reservation.reference),
            "payment_ref":     payment_ref,
        },
        "success_url": GENIUSPAY_SUCCESS_URL or "",
        "error_url":   GENIUSPAY_ERROR_URL   or "",
    }

    # Opérateur spécifié → paiement direct
    if operator_raw and operator_raw in _OPERATOR_MAP:
        genius_payload["payment_method"] = _OPERATOR_MAP[operator_raw]

    # Mode SIMULATION (dev / clés sandbox) → auto-validation immédiate, sans
    # dépendre de la réponse temps réel de l'agrégateur (qui renvoie "pending"
    # et ferait afficher « Erreur de paiement »). En clés LIVE → API réelle.
    if settings.DEBUG or GENIUSPAY_SANDBOX:
        logger.info("GeniusPay: mode simulation : auto-validation %s", payment_ref)
        return _do_fake_validation("MTX-SANDBOX-" + uuid.uuid4().hex[:8].upper())

    genius_resp = _genius_request("POST", "/payments", genius_payload)

    if not genius_resp.get("success"):
        # Fallback simulation si en dev ou pas de clés
        if settings.DEBUG or not GENIUSPAY_PUBLIC_KEY or not GENIUSPAY_SECRET_KEY:
            mode = "DEBUG" if settings.DEBUG else "clés API manquantes"
            logger.warning("GeniusPay API échouée, fallback simulation (%s) : %s", mode, genius_resp)
            return _do_fake_validation("MTX-SIMUL-" + uuid.uuid4().hex[:8].upper())
        payment.delete()
        error_msg = (
            genius_resp.get("message")
            or genius_resp.get("error")
            or "Erreur GeniusPay"
        )
        logger.error("GeniusPay initiate error: %s", genius_resp)
        return JsonResponse(
            {"error": "geniuspay_error", "message": error_msg},
            status=502,
        )

    data = genius_resp.get("data", {})
    genius_reference = data.get("reference", "")

    payment.reference_externe = genius_reference
    payment.save(update_fields=["reference_externe"])

    status = data.get("status", "pending")

    # Auto-validation sandbox : pas de checkout_url ouvert par le mobile
    is_sandbox = str(genius_reference).startswith("SANDBOX_")
    if is_sandbox or status.lower() in ("success", "valide"):
        # Marquer le paiement complet
        payment.etat = Payment.State.COMPLETE
        payment.save(update_fields=["etat"])

        # Appliquer le paiement a la reservation selon la phase (caution/acompte/solde)
        phase = "acompte"
        if payment.reservation:
            if is_caution:
                phase = _apply_caution_payment(payment.reservation, payment)
            else:
                phase = _apply_payment_phase(payment.reservation, payment)
            _send_receipt_email(payment)

        # Notifier le prestataire selon la phase (caution deja notifiee dans _apply_caution_payment)
        if not is_caution and payment.reservation:
            try:
                from .push_dispatch import _schedule
                if phase == "solde":
                    _schedule(
                        [payment.reservation.prestataire_user_id],
                        "BABIFIX · Solde recu",
                        f"Le client a paye le solde pour {payment.reservation.reference}.",
                        {"type": "solde.valide", "reference": payment.reservation.reference},
                    )
                else:
                    _schedule(
                        [payment.reservation.prestataire_user_id],
                        "BABIFIX · Acompte recu",
                        f"Le client a paye l'acompte pour {payment.reservation.reference}. Reservation confirmee.",
                        {"type": "acompte.valide", "reference": payment.reservation.reference},
                    )
            except Exception as exc:
                logger.warning("Push notification failed: %s", exc)

        logger.info("GeniusPay sandbox auto-validee (%s): %s", phase, genius_reference)
        return JsonResponse({
            "ok":             True,
            "transaction_id": genius_reference,
            "payment_id":     payment.pk,
            "payment_url":    data.get("payment_url", ""),
            "checkout_url":   data.get("checkout_url", ""),
            "status":         "COMPLETE",
            "phase":          phase,
            "message":        "Caution de visite reglee !" if phase == "caution" else ("Solde paye !" if phase == "solde" else "Acompte valide !"),
        })

    return JsonResponse({
        "transaction_id": genius_reference,
        "payment_id":     payment.pk,
        "payment_url":    data.get("payment_url", ""),
        "checkout_url":   data.get("checkout_url", ""),
        "status":         status,
        "message":        "Paiement initié. Suivez les instructions sur votre téléphone.",
    })


# ---------------------------------------------------------------------------
# Abonnement premium prestataire payé via Mobile Money (GeniusPay)
# ---------------------------------------------------------------------------
def _activate_premium_from_payment(payment) -> bool:
    """Active l'abonnement premium à partir d'un Payment 'PREMIUM-…' complété.

    La référence encode tout le contexte : PREMIUM-{provider_id}-{tier}-{A|M}-{hex}.
    Utilisé par la simulation (auto-validation) ET par le webhook réel.
    """
    ref = payment.reference or ""
    if not ref.startswith("PREMIUM-"):
        return False
    parts = ref.split("-")
    if len(parts) < 4:
        return False
    try:
        provider_id = int(parts[1])
    except (ValueError, TypeError):
        return False
    tier = parts[2].lower()
    is_annual = parts[3].upper() == "A"

    from .models import Provider
    from .services.provider_subscription_service import (
        ProviderSubscriptionService,
        PREMIUM_TIERS,
    )

    if tier not in PREMIUM_TIERS:
        return False
    provider = Provider.objects.filter(pk=provider_id).first()
    if not provider:
        return False

    duration = 365 if is_annual else 30
    result = ProviderSubscriptionService.subscribe(
        provider, tier, duration_days=duration, is_annual=is_annual
    )
    if not result.success:
        return False
    # Enregistrer le revenu premium + notifier le prestataire.
    try:
        from .services.wallet_service import WalletService
        WalletService.credit_provider_premium(provider, tier, payment.montant)
    except Exception as exc:
        logger.warning("credit_provider_premium failed: %s", exc)
    try:
        from .views_finance import _notify_premium_activated
        _notify_premium_activated(provider, tier, trial=False)
    except Exception:
        pass
    logger.info("Premium activé via GeniusPay pour provider=%s tier=%s", provider_id, tier)
    return True


@require_api_auth(["prestataire", "admin"])
def geniuspay_premium_initiate(request):
    """
    POST → payer un abonnement premium via Mobile Money (GeniusPay).

    Body JSON : tier ('silver'|'gold'), billing_period ('monthly'|'annual'),
                mobile_money_operator (ORANGE_MONEY|MTN_MOMO|WAVE|MOOV).

    Au succès (simulation, sandbox, ou webhook réel), l'abonnement est activé
    directement : sans transiter par le wallet.
    """
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    if check_rate_limit(request, "geniuspay", max_requests=10, window=60):
        return rate_limited_response()
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "invalid_json"}, status=400)

    from .models import Provider
    from .services.provider_subscription_service import PREMIUM_TIERS, annual_price, get_tier_config

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    tier = str(payload.get("tier") or "").lower()
    if tier not in PREMIUM_TIERS:
        return JsonResponse(
            {"error": "tier_invalide", "valid": list(PREMIUM_TIERS.keys())}, status=400
        )
    billing_period = str(payload.get("billing_period") or "monthly").lower()
    is_annual = billing_period == "annual"
    monthly = int(get_tier_config(tier)["price"])
    montant_int = annual_price(monthly) if is_annual else monthly

    operator_raw = str(
        payload.get("mobile_money_operator") or payload.get("payment_method") or ""
    ).upper().strip()
    phone = str(payload.get("phone", "")).strip()
    customer_name = str(
        payload.get("customer_name", provider.nom or "Prestataire BABIFIX")
    ).strip()

    payment_ref = (
        f"PREMIUM-{provider.id}-{tier}-{'A' if is_annual else 'M'}-"
        f"{uuid.uuid4().hex[:6].upper()}"
    )
    payment = Payment.objects.create(
        reference=payment_ref,
        client="",
        prestataire=provider.nom or "",
        montant=str(montant_int),
        commission="0",
        etat=Payment.State.PENDING,
        reservation=None,
        type_paiement=Payment.TypePaiement.MOBILE_MONEY,
        valide_par_admin=False,
        reference_externe="",
    )

    def _fake_validate(extref: str) -> JsonResponse:
        payment.reference_externe = extref
        payment.etat = Payment.State.COMPLETE
        payment.save(update_fields=["reference_externe", "etat"])
        _activate_premium_from_payment(payment)
        return JsonResponse({
            "ok": True,
            "transaction_id": extref,
            "payment_id": payment.pk,
            "checkout_url": "",
            "payment_url": "",
            "status": "valide",
            "tier": tier,
            "is_annual": is_annual,
            "message": "Abonnement premium activé (simulation).",
        })

    # Mode simulation (dev / sandbox / clés absentes) → activation immédiate.
    if settings.DEBUG or GENIUSPAY_SANDBOX:
        return _fake_validate("MTX-SANDBOX-" + uuid.uuid4().hex[:8].upper())

    genius_payload = {
        "amount": montant_int,
        "currency": "XOF",
        "customer": {
            "name": customer_name,
            "email": f"presta_{provider.id}@babifix.ci",
            "phone": phone or "",
            "country": "CI",
        },
        "metadata": {
            "premium": True,
            "provider_id": str(provider.id),
            "tier": tier,
            "billing": "annual" if is_annual else "monthly",
            "payment_ref": payment_ref,
        },
        "success_url": GENIUSPAY_SUCCESS_URL or "",
        "error_url": GENIUSPAY_ERROR_URL or "",
    }
    if operator_raw in _OPERATOR_MAP:
        genius_payload["payment_method"] = _OPERATOR_MAP[operator_raw]

    genius_resp = _genius_request("POST", "/payments", genius_payload)
    if not genius_resp.get("success"):
        if settings.DEBUG or not GENIUSPAY_PUBLIC_KEY or not GENIUSPAY_SECRET_KEY:
            return _fake_validate("MTX-SIMUL-" + uuid.uuid4().hex[:8].upper())
        payment.delete()
        return JsonResponse(
            {
                "error": "geniuspay_error",
                "message": genius_resp.get("message") or genius_resp.get("error") or "Erreur GeniusPay",
            },
            status=502,
        )

    data = genius_resp.get("data", {})
    genius_reference = data.get("reference", "")
    payment.reference_externe = genius_reference
    payment.save(update_fields=["reference_externe"])
    status = data.get("status", "pending")

    if str(genius_reference).startswith("SANDBOX_") or status.lower() in ("success", "valide"):
        payment.etat = Payment.State.COMPLETE
        payment.save(update_fields=["etat"])
        _activate_premium_from_payment(payment)
        return JsonResponse({
            "ok": True,
            "transaction_id": genius_reference,
            "payment_id": payment.pk,
            "checkout_url": data.get("checkout_url", ""),
            "payment_url": data.get("payment_url", ""),
            "status": "COMPLETE",
            "tier": tier,
            "is_annual": is_annual,
            "message": "Abonnement premium activé !",
        })

    return JsonResponse({
        "transaction_id": genius_reference,
        "payment_id": payment.pk,
        "checkout_url": data.get("checkout_url", ""),
        "payment_url": data.get("payment_url", ""),
        "status": status,
        "message": "Paiement initié. Suivez les instructions sur votre téléphone.",
    })


def _finalize_completed_payment(payment_pk: int, verify_amount=None) -> tuple[bool, str, str]:
    """Finalise de facon atomique et idempotente un paiement GeniusPay complete.

    Utilise a la fois par `geniuspay_status` (polling) et `geniuspay_webhook` pour
    eliminer toute condition de course entre les deux canaux.
    Retourne (newly_processed, phase, error_code).
    """
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_pk)
        if payment.etat == Payment.State.COMPLETE:
            return False, "", "already_processed"

        if verify_amount is not None:
            try:
                if int(float(payment.montant)) != int(float(verify_amount)):
                    logger.warning(
                        "GeniusPay finalize: montant mismatch ref=%s attendu=%s recu=%s",
                        payment.reference_externe, payment.montant, verify_amount,
                    )
                    return False, "", "amount_mismatch"
            except (TypeError, ValueError):
                pass

        payment.etat = Payment.State.COMPLETE
        payment.valide_par_admin = False
        payment.save(update_fields=["etat", "valide_par_admin"])

    phase = "acompte"
    if payment.reservation:
        res = payment.reservation
        if (payment.reference or "").startswith("CAUTION-"):
            phase = _apply_caution_payment(res, payment)
        else:
            phase = _apply_payment_phase(res, payment)
            try:
                from .push_dispatch import _schedule
                if phase == "solde":
                    _schedule(
                        [res.prestataire_user_id],
                        "BABIFIX · Solde recu",
                        f"Le client a paye le solde pour {res.reference}.",
                        {"type": "solde.valide", "reference": res.reference},
                    )
                else:
                    _schedule(
                        [res.prestataire_user_id],
                        "BABIFIX · Acompte recu",
                        f"Le client a paye l'acompte pour {res.reference}. Reservation confirmee.",
                        {"type": "acompte.valide", "reference": res.reference},
                    )
            except Exception as exc:
                logger.warning("Push notification failed: %s", exc)

        _send_receipt_email(payment)

    if not payment.reservation and (payment.reference or "").startswith("PREMIUM-"):
        try:
            _activate_premium_from_payment(payment)
        except Exception as exc:
            logger.warning("Premium activation failed: %s", exc)

    return True, phase, ""


# ---------------------------------------------------------------------------
# GET /api/paiements/geniuspay/status/<reference>/
# ---------------------------------------------------------------------------
@require_api_auth(["client", "prestataire", "admin"])
@require_GET
def geniuspay_status(request, reference: str):
    """Retourne le statut local et distant d'un paiement GeniusPay."""
    try:
        payment = Payment.objects.get(reference_externe=reference)
    except Payment.DoesNotExist:
        return JsonResponse({"error": "not_found"}, status=404)

    local_status_map = {
        Payment.State.PENDING:  "pending",
        Payment.State.COMPLETE: "completed",
        Payment.State.DISPUTE:  "failed",
    }

    # Interroger GeniusPay uniquement si paiement encore PENDING
    remote_status = None
    if payment.etat == Payment.State.PENDING and GENIUSPAY_PUBLIC_KEY:
        remote_resp = _genius_request("GET", f"/payments/{reference}")
        if remote_resp.get("success"):
            remote_status = remote_resp.get("data", {}).get("status")
            # Synchroniser si le statut a changé côté GeniusPay via la finalisation atomique
            if remote_status == "completed" and payment.etat != Payment.State.COMPLETE:
                _finalize_completed_payment(payment.pk)
                payment.refresh_from_db()
            elif remote_status in ("failed", "cancelled", "expired"):
                payment.etat = Payment.State.DISPUTE
                payment.save(update_fields=["etat"])

    return JsonResponse({
        "reference":     reference,
        "payment_id":    payment.pk,
        "status":        local_status_map.get(payment.etat, "pending"),
        "remote_status": remote_status,
        "amount":        str(payment.montant),
        "payment_ref":   payment.reference,
    })


# ---------------------------------------------------------------------------
# POST /api/paiements/geniuspay/webhook/
# ---------------------------------------------------------------------------
@csrf_exempt
def geniuspay_webhook(request):
    """
    Réception des événements GeniusPay (payment.success, payment.failed, etc.).
    Vérification HMAC-SHA256 : HMAC(timestamp + "." + body, secret_key)
    """
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)

    raw_body  = request.body
    timestamp = request.headers.get("X-Webhook-Timestamp", "")
    received_sig = request.headers.get("X-Webhook-Signature", "")
    event_type   = request.headers.get("X-Webhook-Event", "")
    environment  = request.headers.get("X-Webhook-Environment", "")

    logger.info("GeniusPay webhook : event=%s env=%s", event_type, environment)

    # webhook.test = vérification de connectivité envoyée par le dashboard GeniusPay.
    # Pas de signature valide en sandbox : répondre 200 immédiatement.
    if event_type == "webhook.test":
        logger.info("GeniusPay webhook : test reçu OK")
        return JsonResponse({"message": "OK"})

    # Vérifier que le timestamp n'a pas plus de 5 minutes (replay protection)
    if timestamp:
        try:
            import time
            age = abs(time.time() - int(timestamp))
            if age > 300:
                logger.warning("GeniusPay webhook : timestamp trop ancien (%ds)", age)
                return JsonResponse({"error": "timestamp_expired"}, status=400)
        except (TypeError, ValueError):
            pass

    # Vérification signature HMAC : ignorée en debug (sandbox local)
    if settings.DEBUG:
        logger.info("GeniusPay webhook : DEBUG, signature non vérifiée")
    elif environment.lower() == "sandbox":
        logger.info("GeniusPay webhook : sandbox, signature non vérifiée")
    elif not _verify_webhook_signature(raw_body, timestamp, received_sig):
        logger.warning("GeniusPay webhook : signature invalide pour event=%s", event_type)
        return JsonResponse({"error": "invalid_signature"}, status=403)

    try:
        event_data = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return JsonResponse({"error": "invalid_payload"}, status=400)

    transaction_data = event_data.get("data", {})
    reference = transaction_data.get("reference", "")

    if not reference:
        logger.warning("GeniusPay webhook : référence manquante dans payload")
        return JsonResponse({"message": "OK"})  # Toujours 200 pour éviter les retries

    # Retrouver le paiement local
    try:
        payment = Payment.objects.get(reference_externe=reference)
    except Payment.DoesNotExist:
        logger.warning("GeniusPay webhook : paiement introuvable ref=%s", reference)
        return JsonResponse({"message": "OK"})

    if event_type == "payment.success":
        webhook_amount = transaction_data.get("amount")
        newly_processed, phase, err_code = _finalize_completed_payment(
            payment.pk, verify_amount=webhook_amount
        )
        if err_code == "already_processed":
            logger.info(
                "GeniusPay webhook  :  paiement %s déjà traité (retry ignoré)",
                reference,
            )
            return JsonResponse({"message": "OK", "already_processed": True})
        if err_code == "amount_mismatch":
            return JsonResponse({"error": "amount_mismatch"}, status=400)

        payment.refresh_from_db()
        logger.info("GeniusPay webhook  :  paiement %s SUCCÈS (%s) pour %s",
                    payment.reference, phase,
                    payment.reservation.reference if payment.reservation else "?")

    elif event_type in ("payment.failed", "payment.cancelled", "payment.expired"):
        payment.etat = Payment.State.DISPUTE
        payment.save(update_fields=["etat"])
        logger.info("GeniusPay webhook : paiement %s %s", payment.reference, event_type.upper())

    elif event_type == "webhook.test":
        logger.info("GeniusPay webhook : test reçu OK")

    return JsonResponse({"message": "OK"})
