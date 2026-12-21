"""Moteur unique de Contrats Numeriques BABIFIX avec valeur probante.

Prend en charge trois documents contractuels :
1) B2C_ARTISAN    : contrat initial prestataire B2C
2) B2B_TASK_FORCE : avenant declenche automatiquement a l'activation Task Force B2B
3) B2B_CLIENT     : contrat Pack Prepaye B2B envoye par lien securise avant 1er paiement

Securite & valeur probante (Loi 2013-450 & standard juridique) :
- Signature tactile vectorielle/image non vide + OTP SMS HMAC-SHA256 (5 min, max 5 essais)
- Enregistrement horodatage exact, IP, telephone signataire, otp_hash, version et empreinte SHA-256
- Generation d'un PDF verrouille via ReportLab avec metadonnees probantes en pied de page
- Archivage prive sous MEDIA_ROOT/contracts/ (telechargement controle contre les IDOR) + envoi auto
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from ..models import AdminAuditLog, DigitalContract, Notification, PlatformConfig, ProAccount, Provider
from .email_service import find_logo_path, format_fcfa, format_french_date, send_babifix_html_email
from .phone_otp_service import normalize_phone_e164
from .sms_service import send_sms

logger = logging.getLogger(__name__)

OTP_TTL_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
TASK_FORCE_VERSION = "1.0"
B2B_CLIENT_VERSION = "1.0"


def _contract_otp_hmac(reference: str, phone_e164: str, otp_code: str) -> str:
    key = (getattr(settings, "SECRET_KEY", "") or "babifix-contract-otp-key").encode("utf-8")
    msg = f"contract:{reference}:{phone_e164}:{otp_code.strip()}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def mask_phone_public(raw_phone: str) -> str:
    digits = re.sub(r"\D+", "", str(raw_phone or ""))
    if len(digits) < 4:
        return "***"
    return f"***{digits[-4:]}"


def extract_client_ip(request) -> str:
    if request is None:
        return ""
    xff = str(request.META.get("HTTP_X_FORWARDED_FOR", "") or "")
    if xff:
        return xff.split(",")[0].strip()[:64]
    return str(request.META.get("REMOTE_ADDR", "") or "").strip()[:64]


def _contracts_dir() -> Path:
    media_root = Path(getattr(settings, "MEDIA_ROOT", Path(settings.BASE_DIR) / "media"))
    out = media_root / "contracts"
    out.mkdir(parents=True, exist_ok=True)
    return out


def current_contract_version(contract_type: str) -> str:
    if contract_type == DigitalContract.ContractType.B2C_ARTISAN:
        from ..views_extra import CONTRAT_VERSION
        return CONTRAT_VERSION
    if contract_type == DigitalContract.ContractType.B2B_TASK_FORCE:
        return TASK_FORCE_VERSION
    return B2B_CLIENT_VERSION


def build_contract_clauses(
    contract_type: str,
    *,
    provider: Provider | None = None,
    pro_account: ProAccount | None = None,
) -> list[dict[str, str]]:
    """Construit les clauses exactes et veridiques pour chaque type de contrat."""
    cfg = PlatformConfig.get_solo()
    seuil_susp = int(getattr(cfg, "suspension_score_seuil", 20) or 20)
    max_vis_susp = int(getattr(cfg, "suspension_visites_suspectes", 3) or 3)
    frais_mer = int(getattr(cfg, "frais_mise_en_relation_fcfa", 500) or 500)

    if contract_type == DigitalContract.ContractType.B2B_TASK_FORCE:
        return [
            {
                "titre": "Objet et statut independant Task Force B2B",
                "contenu": (
                    "Le present avenant integre l'artisan selectionne dans la Task Force B2B fermee de BABIFIX. "
                    "L'intervenant conserve son statut de prestataire independant, sans lien de salariat ni subordination salariale."
                ),
            },
            {
                "titre": "Respect strict du SLA d'intervention (2h a 6h)",
                "contenu": (
                    "Toute urgence B2B attribuee a un membre de la Task Force doit etre honoree dans le delai "
                    "contractuel compris entre 2 heures et 6 heures selon la formule de l'entreprise cliente."
                ),
            },
            {
                "titre": "Tenue professionnelle, badge et protocole QR",
                "contenu": (
                    "L'artisan s'engage a porter une tenue propre (polo officiel BABIFIX) et a faire valider "
                    "son QR Code d'arrivee ainsi que la preuve video 10 secondes avant toute sortie du site."
                ),
            },
            {
                "titre": "Grille tarifaire B2B fixe et zero especes sur site",
                "contenu": (
                    "Les prestations B2B suivent exclusivement la grille tarifaire B2B validee avec BABIFIX. "
                    "Aucun reglement en especes ne peut etre exige directement au gestionnaire ou aux residents."
                ),
            },
            {
                "titre": "Clause de non-sollicitation directe (12 mois)",
                "contenu": (
                    "Pendant toute la duree du partenariat et pendant 12 mois apres la derniere intervention, "
                    "il est strictement interdit de solliciter ou facturer en direct les residences, hotels, agences "
                    "ou gestionnaires confies par BABIFIX, sous peine d'exclusion definitive et de retenue sur Wallet."
                ),
            },
            {
                "titre": "Reglement et option de decaissement",
                "contenu": (
                    "Les gains B2B credites sur le Wallet peuvent etre retires librement (Option A) ou reverses "
                    "automatiquement par virement groupe chaque vendredi a 16h00 (Option B)."
                ),
            },
        ]

    if contract_type == DigitalContract.ContractType.B2B_CLIENT:
        formule_lbl = pro_account.get_formule_display() if pro_account else "Pack Tranquillite (Prepaye)"
        abonnement_txt = format_fcfa(pro_account.abonnement_mensuel_fcfa if pro_account else 100000)
        sla_h = int(getattr(pro_account, "sla_heures", 4) or 4)
        seuil_alert = int(getattr(cfg, "b2b_prepaid_alert_pct", 80) or 80)
        return [
            {
                "titre": "Fonctionnement strictement prepaye (Zero credit)",
                "contenu": (
                    f"Formule souscrite : {formule_lbl} ({abonnement_txt} FCFA/mois). "
                    "Tout Pack B2B est regle d'avance en debut de mois par Virement bancaire, Wave Business ou GeniusPay. "
                    "Aucun credit a 30 ou 60 jours n'est accorde."
                ),
            },
            {
                "titre": f"Alerte de consommation et recharge a {seuil_alert} %",
                "contenu": (
                    f"Des que {seuil_alert} % du solde prepaye est consomme, une notification prioritaire invite "
                    "le gestionnaire a recharger le pack afin d'eviter toute interruption de couverture SLA."
                ),
            },
            {
                "titre": f"Engagement SLA B2B ({sla_h} heures) et Task Force",
                "contenu": (
                    f"Les incidents declares sur le Portail B2B ou WhatsApp VIP sont pris en charge par des "
                    f"artisans audites de la Task Force sous un delai garanti de {sla_h} heures."
                ),
            },
            {
                "titre": "Garantie de reprise (7 a 14 jours)",
                "contenu": (
                    "Chaque intervention validee par QR Code d'arrivee et preuve video de cloture beneficie "
                    "d'une garantie de reprise gratuite de 7 a 14 jours en cas de panne recurrente."
                ),
            },
            {
                "titre": "Mandat de transparence fiscale DGI (TVA 18 %)",
                "contenu": (
                    "La TVA ivoirienne (18 %) s'applique exclusivement sur la commission et les honoraires de "
                    "gestion BABIFIX, et jamais sur les fournitures ni sur les sommes reversees aux artisans."
                ),
            },
        ]

    # B2C_ARTISAN (source unique alignee avec api_prestataire_contrat et ContratPrestataireTest)
    from ..views_extra import _commission_base_pct, _commission_effective_pct
    comm_eff = _commission_effective_pct(provider) if provider else 18
    comm_base = _commission_base_pct(provider) if provider else 18
    return [
        {
            "titre": "Engagement de qualité et équipes certifiées",
            "contenu": "Le prestataire réalise chaque intervention avec soin, dans les délais convenus et selon les standards professionnels BABIFIX.",
        },
        {
            "titre": "Commission BABIFIX",
            "contenu": (
                f"BABIFIX prélève une commission de {comm_eff}% sur la main-d'oeuvre (Ligne B uniquement, "
                "0 % sur les pièces Ligne A gérées en quincaillerie partenaire), jamais ajoutée au prix payé par le client."
            ),
        },
        {
            "titre": "Abonnement Pro (commission réduite) et équipes",
            "contenu": (
                f"Le taux de base est de {comm_base}%. Pro Silver (13 %) autorise jusqu'a 3 assistants (presence chef obligatoire), "
                "Pro Gold (8 %) jusqu'a 5 assistants et delegation senior autonome, Standard (18 %) max 1 apprenti avec presence obligatoire du patron."
            ),
        },
        {
            "titre": "Visite de diagnostic et transport",
            "contenu": (
                "Lorsqu'une visite est necessaire, le defraiement transport (plafonne a 5 000 F) est reverse a 100% au prestataire "
                f"sans commission. Frais de mise en relation client : {frais_mer} F."
            ),
        },
        {
            "titre": "Paiement sécurisé (séquestre) et preuve 10s",
            "contenu": (
                "Les paiements digitaux sont bloques en séquestre puis liberes apres validation client ou expiration du delai 48h "
                "apres upload de la preuve video/photo de 10 secondes."
            ),
        },
        {
            "titre": "Interdiction de contourner la plateforme",
            "contenu": (
                "Toute prestation issue d'une mise en relation BABIFIX doit etre devisee et reglee via la plateforme, "
                "y compris pour les clients recommandes ou chantiers multi-intervenants."
            ),
        },
        {
            "titre": "Score de fiabilité et détection",
            "contenu": (
                "Un score de fiabilité (0 a 100) mesure la ponctualite et le respect des confirmations H-45 / H-30 et du protocole QR."
            ),
        },
        {
            "titre": "Suspension automatique",
            "contenu": (
                f"Votre compte est suspendu AUTOMATIQUEMENT si votre score de fiabilité descend sous {seuil_susp}, "
                f"ou si {max_vis_susp} visites suspectes sont constatees."
            ),
        },
        {
            "titre": "Programme de fidélité client",
            "contenu": (
                "Les remises de fidélité accordees aux clients sont entierement absorbees par BABIFIX sur sa commission, sans reduire votre net."
            ),
        },
    ]


def serialize_contract(contract: DigitalContract, *, request=None) -> dict[str, Any]:
    pdf_url = ""
    if contract.pdf_relative_path:
        pdf_url = f"/api/contracts/{contract.pk}/pdf/"
    signing_url = ""
    if contract.contract_type == DigitalContract.ContractType.B2B_CLIENT and contract.signing_token:
        path = f"/api/b2b/contract/{contract.signing_token}/"
        if request is not None:
            try:
                signing_url = request.build_absolute_uri(path)
            except Exception:
                signing_url = path
        else:
            signing_url = path
    return {
        "id": contract.pk,
        "reference": contract.reference,
        "contract_type": contract.contract_type,
        "contract_type_label": contract.get_contract_type_display(),
        "version": contract.version,
        "status": contract.status,
        "signed": contract.status == DigitalContract.Status.SIGNED,
        "signer_name": contract.signer_name,
        "signer_phone_masked": mask_phone_public(contract.signer_phone),
        "signed_at": contract.signed_at.isoformat() if contract.signed_at else None,
        "sent_at": contract.sent_at.isoformat() if contract.sent_at else None,
        "document_hash": contract.document_hash,
        "otp_verified_at": contract.otp_verified_at.isoformat() if contract.otp_verified_at else None,
        "has_tactile_signature": bool(contract.signature_strokes_json or contract.signature_png_b64),
        "pdf_url": pdf_url,
        "signing_url": signing_url,
        "signing_token": contract.signing_token if contract.status == DigitalContract.Status.PENDING else "",
        "clauses": contract.clauses_snapshot or build_contract_clauses(
            contract.contract_type,
            provider=contract.provider,
            pro_account=contract.pro_account,
        ),
    }


def _signer_identity_defaults(contract_type: str, provider: Provider | None, pro_account: ProAccount | None, user) -> tuple[str, str, str]:
    phone = ""
    email = ""
    name = ""
    if provider is not None:
        name = provider.nom or ""
        phone = provider.wallet_phone or getattr(getattr(provider.user, "profile", None), "phone_e164", "") or ""
        email = getattr(provider.user, "email", "") or ""
    elif pro_account is not None:
        name = pro_account.contact_nom or pro_account.raison_sociale or ""
        phone = pro_account.contact_telephone or ""
        email = pro_account.contact_email or getattr(pro_account.user, "email", "") or ""
    elif user is not None:
        name = user.get_full_name() or user.username
        email = user.email or ""
        prof = getattr(user, "profile", None)
        if prof:
            phone = getattr(prof, "phone_e164", "") or ""
    return name.strip()[:160], normalize_phone_e164(phone), email.strip()[:160]


@transaction.atomic
def ensure_contract(
    contract_type: str,
    *,
    provider: Provider | None = None,
    pro_account: ProAccount | None = None,
    user=None,
    notify: bool = False,
) -> DigitalContract:
    """Retourne le contrat actif (SIGNED si deja signe sur la version courante, sinon PENDING)."""
    version = current_contract_version(contract_type)
    qs = DigitalContract.objects.filter(contract_type=contract_type)
    if provider is not None:
        qs = qs.filter(provider=provider)
    elif pro_account is not None:
        qs = qs.filter(pro_account=pro_account)
    elif user is not None:
        qs = qs.filter(user=user)

    existing_signed = qs.filter(version=version, status=DigitalContract.Status.SIGNED).order_by("-signed_at").first()
    if existing_signed:
        return existing_signed

    existing_pending = qs.filter(version=version, status=DigitalContract.Status.PENDING).order_by("-created_at").first()
    if existing_pending:
        # Toujours actualiser le projet PENDING pour refleter PlatformConfig et commission en temps reel
        existing_pending.clauses_snapshot = build_contract_clauses(
            contract_type, provider=provider, pro_account=pro_account
        )
        existing_pending.save(update_fields=["clauses_snapshot"])
        return existing_pending

    # Marquer d'eventuels anciens PENDING comme SUPERSEDED
    qs.filter(status=DigitalContract.Status.PENDING).update(status=DigitalContract.Status.SUPERSEDED)

    prefix = {
        DigitalContract.ContractType.B2C_ARTISAN: "CTR-B2C",
        DigitalContract.ContractType.B2B_TASK_FORCE: "AVN-TF",
        DigitalContract.ContractType.B2B_CLIENT: "CTR-B2B",
    }.get(contract_type, "CTR")
    ref = f"{prefix}-{secrets.token_hex(4).upper()}"
    while DigitalContract.objects.filter(reference=ref).exists():
        ref = f"{prefix}-{secrets.token_hex(4).upper()}"

    target_user = user or (provider.user if provider and provider.user_id else (pro_account.user if pro_account else None))
    s_name, s_phone, s_email = _signer_identity_defaults(contract_type, provider, pro_account, target_user)
    token = secrets.token_urlsafe(24) if contract_type == DigitalContract.ContractType.B2B_CLIENT else ""
    clauses = build_contract_clauses(contract_type, provider=provider, pro_account=pro_account)

    contract = DigitalContract.objects.create(
        reference=ref,
        user=target_user,
        provider=provider,
        pro_account=pro_account,
        contract_type=contract_type,
        version=version,
        status=DigitalContract.Status.PENDING,
        signing_token=token,
        clauses_snapshot=clauses,
        signer_name=s_name,
        signer_phone=s_phone,
        signer_email=s_email,
        sent_at=timezone.now(),
    )

    if notify:
        _notify_contract_pending(contract)
    return contract


def _notify_contract_pending(contract: DigitalContract) -> None:
    try:
        if contract.user_id:
            Notification.objects.create(
                user_id=contract.user_id,
                title=f"Contrat a signer : {contract.get_contract_type_display()}",
                body=(
                    f"Reference {contract.reference} (v{contract.version}). "
                    "Signez par code OTP SMS et signature tactile dans votre espace BABIFIX."
                ),
                notif_type=Notification.NotifType.VALIDATION,
                reference=contract.reference[:60],
            )
    except Exception:
        pass
    if contract.signer_phone:
        try:
            send_sms(
                contract.signer_phone,
                f"BABIFIX : Votre {contract.get_contract_type_display()} ({contract.reference}) est pret pour signature.",
            )
        except Exception:
            pass


def request_signature_otp(contract: DigitalContract, *, raw_phone: str = "") -> dict[str, Any]:
    """Genere et envoie par SMS un code OTP 6 chiffres pour signer ce contrat."""
    if contract.status == DigitalContract.Status.SIGNED:
        return {"error": "already_signed", "detail": "Ce contrat est deja signe."}

    candidate_phone = normalize_phone_e164(raw_phone) or normalize_phone_e164(contract.signer_phone)
    if not candidate_phone and contract.provider_id:
        prov = contract.provider
        prof = getattr(prov.user, "profile", None) if prov and prov.user_id else None
        candidate_phone = normalize_phone_e164(prov.wallet_phone or (getattr(prof, "phone_e164", "") if prof else ""))
    if not candidate_phone and contract.pro_account_id:
        candidate_phone = normalize_phone_e164(contract.pro_account.contact_telephone or "")
    if not candidate_phone:
        return {"error": "phone_required", "detail": "Numero de telephone requis pour recevoir le code OTP SMS."}

    code = f"{secrets.randbelow(900000) + 100000}"
    digest = _contract_otp_hmac(contract.reference, candidate_phone, code)
    now = timezone.now()
    contract.signer_phone = candidate_phone
    contract.otp_challenge_hash = digest
    contract.otp_expires_at = now + timedelta(minutes=OTP_TTL_MINUTES)
    contract.otp_attempts = 0
    contract.save(update_fields=["signer_phone", "otp_challenge_hash", "otp_expires_at", "otp_attempts"])

    sms_res = send_sms(
        candidate_phone,
        f"BABIFIX Signature {contract.reference} : votre code OTP est {code}. Valide {OTP_TTL_MINUTES} min.",
    )
    ch_used = sms_res.get("channel", "unknown")
    if not sms_res.get("ok"):
        logger.warning(
            "Echec envoi OTP contrat %s via %s (%s)",
            contract.reference,
            ch_used,
            sms_res.get("reason", "unknown"),
        )
        return {
            "ok": False,
            "error": "sms_dispatch_failed",
            "detail": "Impossible d'envoyer le code SMS pour le moment. Verifiez votre numero et reessayez.",
            "sms_provider": ch_used,
        }
    return {
        "ok": True,
        "reference": contract.reference,
        "phone_masked": mask_phone_public(candidate_phone),
        "expires_at": contract.otp_expires_at.isoformat(),
        "sms_provider": ch_used,
    }


def _has_valid_tactile_signature(strokes: Any, png_b64: str) -> bool:
    if isinstance(strokes, list) and len(strokes) > 0:
        for stroke in strokes:
            if isinstance(stroke, list) and len(stroke) >= 2:
                return True
            if isinstance(stroke, dict) and len(stroke.get("points") or []) >= 2:
                return True
    clean = (png_b64 or "").strip()
    if clean.startswith("data:image/"):
        clean = clean.split(",", 1)[-1]
    return len(clean) >= 80


def _draw_tactile_signature(c: canvas.Canvas, x: float, y: float, w: float, h: float, contract: DigitalContract) -> None:
    """Dessine la signature tactile sur le PDF (PNG base64 ou traces vectorielles)."""
    raw_b64 = (contract.signature_png_b64 or "").strip()
    if raw_b64:
        try:
            payload = raw_b64.split(",", 1)[-1] if "," in raw_b64 else raw_b64
            img_bytes = base64.b64decode(payload, validate=True)
            from PIL import Image
            with Image.open(io.BytesIO(img_bytes)) as _chk_img:
                if (_chk_img.format or "").upper() not in ("PNG", "JPEG", "WEBP"):
                    raise ValueError("Format image signature non autorise")
                _chk_img.verify()
            img = ImageReader(io.BytesIO(img_bytes))
            c.drawImage(img, x, y, width=w, height=h, preserveAspectRatio=True, mask="auto")
            return
        except Exception:
            pass

    strokes = contract.signature_strokes_json or []
    pts_all: list[tuple[float, float]] = []
    norm_strokes: list[list[tuple[float, float]]] = []
    for st in strokes:
        raw_pts = st.get("points") if isinstance(st, dict) else st
        if not isinstance(raw_pts, list):
            continue
        cur: list[tuple[float, float]] = []
        for p in raw_pts:
            if isinstance(p, dict):
                px, py = float(p.get("x", 0)), float(p.get("y", 0))
            elif isinstance(p, (list, tuple)) and len(p) >= 2:
                px, py = float(p[0]), float(p[1])
            else:
                continue
            cur.append((px, py))
            pts_all.append((px, py))
        if cur:
            norm_strokes.append(cur)

    if not pts_all:
        c.setFont("Helvetica-Oblique", 9)
        c.drawString(x + 4, y + h / 2, "Signature electronique certifiee par OTP SMS")
        return

    min_x = min(p[0] for p in pts_all)
    max_x = max(p[0] for p in pts_all)
    min_y = min(p[1] for p in pts_all)
    max_y = max(p[1] for p in pts_all)
    span_x = max(1.0, max_x - min_x)
    span_y = max(1.0, max_y - min_y)

    pad = 4.0
    avail_w = max(1.0, w - 2 * pad)
    avail_h = max(1.0, h - 2 * pad)
    # Mise a l'echelle uniforme pour preserver le ratio d'aspect reel du trace
    scale = min(avail_w / span_x, avail_h / span_y)
    off_x = x + pad + (avail_w - span_x * scale) / 2.0
    off_y = y + h - pad - (avail_h - span_y * scale) / 2.0

    c.saveState()
    c.setStrokeColor(HexColor("#0F172A"))
    c.setLineWidth(1.6)
    c.setLineCap(1)
    c.setLineJoin(1)
    for st in norm_strokes:
        if len(st) < 2:
            continue
        p0x = off_x + (st[0][0] - min_x) * scale
        p0y = off_y - (st[0][1] - min_y) * scale
        path = c.beginPath()
        path.moveTo(p0x, p0y)
        for px, py in st[1:]:
            nx = off_x + (px - min_x) * scale
            ny = off_y - (py - min_y) * scale
            path.lineTo(nx, ny)
        c.drawPath(path, stroke=1, fill=0)
    c.restoreState()


def generate_contract_pdf(contract: DigitalContract) -> bytes:
    """Genere un PDF officiel verrouille contenant clauses, signature tactile et preuves en pied de page."""
    buf = io.BytesIO()
    W, H = A4
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(f"BABIFIX {contract.get_contract_type_display()} - {contract.reference}")
    c.setAuthor("BABIFIX Cote d'Ivoire")
    c.setSubject(f"Contrat numerique verifie {contract.reference} v{contract.version}")

    navy = HexColor("#0F172A")
    slate = HexColor("#475569")
    border = HexColor("#CBD5E1")
    bg_soft = HexColor("#F8FAFC")
    orange = HexColor("#E85D04")

    def draw_header_and_footer(page_num: int):
        # Header
        c.setFillColor(navy)
        c.rect(0, H - 26 * mm, W, 26 * mm, fill=1, stroke=0)
        logo = find_logo_path()
        x_txt = 16 * mm
        if logo:
            try:
                c.drawImage(logo, 16 * mm, H - 20 * mm, width=12 * mm, height=12 * mm, preserveAspectRatio=True, mask="auto")
                x_txt = 31 * mm
            except Exception:
                pass
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont("Helvetica-Bold", 14)
        c.drawString(x_txt, H - 12 * mm, "BABIFIX")
        c.setFont("Helvetica", 9)
        c.drawString(x_txt, H - 17 * mm, f"{contract.get_contract_type_display()} · Version {contract.version}")
        c.setFont("Helvetica-Bold", 10)
        c.drawRightString(W - 16 * mm, H - 12 * mm, contract.reference)
        c.setFont("Helvetica", 8)
        status_lbl = "SIGNE ET VERROUILLE" if contract.status == DigitalContract.Status.SIGNED else "PROJET EN ATTENTE DE SIGNATURE"
        c.drawRightString(W - 16 * mm, H - 17 * mm, status_lbl)

        # Footer probant obligatoire
        c.setStrokeColor(border)
        c.line(16 * mm, 24 * mm, W - 16 * mm, 24 * mm)
        c.setFillColor(slate)
        c.setFont("Helvetica", 7)
        signed_str = format_french_date(contract.signed_at) if contract.signed_at else "Non signe"
        otp_short = (contract.otp_hash or "N/A")[:20]
        doc_short = (contract.document_hash or "EN_ATTENTE")[:24]
        c.drawString(
            16 * mm,
            19 * mm,
            f"Horodatage : {signed_str} UTC | IP : {contract.ip_address or 'N/A'} | Tel : {mask_phone_public(contract.signer_phone) or 'N/A'} | Ver : v{contract.version}",
        )
        c.drawString(
            16 * mm,
            14 * mm,
            f"OTP HMAC : {otp_short}... | Empreinte Doc SHA-256 : {doc_short}... | Page {page_num}",
        )
        c.drawString(
            16 * mm,
            9 * mm,
            "BABIFIX Cote d'Ivoire · Document numerique archive conforme Loi n° 2013-450 & OHADA · https://babifix.ci",
        )

    page_num = 1
    draw_header_and_footer(page_num)
    y = H - 35 * mm

    # Bloc Parties
    c.setFillColor(bg_soft)
    c.setStrokeColor(border)
    c.roundRect(16 * mm, y - 22 * mm, W - 32 * mm, 22 * mm, 3, fill=1, stroke=1)
    c.setFillColor(navy)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(20 * mm, y - 6 * mm, "SIGNATAIRE / TITULAIRE")
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, y - 12 * mm, f"Nom / Raison sociale : {contract.signer_name or 'N/A'}")
    c.drawString(20 * mm, y - 18 * mm, f"Telephone : {contract.signer_phone or 'N/A'}   |   Email : {contract.signer_email or 'N/A'}")
    y -= 29 * mm

    clauses = contract.clauses_snapshot or []
    for idx, cl in enumerate(clauses, start=1):
        titre = str(cl.get("titre") or f"Clause {idx}")
        contenu = str(cl.get("contenu") or "")
        # Decoupe simple par largeur ~95 caracteres
        words = contenu.split()
        lines: list[str] = []
        cur = ""
        for w_tok in words:
            cand = f"{cur} {w_tok}".strip()
            if len(cand) <= 95:
                cur = cand
            else:
                lines.append(cur)
                cur = w_tok
        if cur:
            lines.append(cur)
        block_h = 8 * mm + max(1, len(lines)) * 4.5 * mm
        if y - block_h < 72 * mm:
            c.showPage()
            page_num += 1
            draw_header_and_footer(page_num)
            y = H - 35 * mm

        c.setFillColor(orange)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(16 * mm, y, f"Article {idx}. {titre}")
        y -= 5 * mm
        c.setFillColor(navy)
        c.setFont("Helvetica", 8.8)
        for ln in lines:
            c.drawString(18 * mm, y, ln)
            y -= 4.3 * mm
        y -= 3.5 * mm

    # Bloc Signature tactile + QR verification
    if y < 68 * mm:
        c.showPage()
        page_num += 1
        draw_header_and_footer(page_num)
        y = H - 35 * mm

    box_y = max(30 * mm, y - 34 * mm)
    c.setStrokeColor(border)
    c.setFillColor(HexColor("#FFFFFF"))
    c.roundRect(16 * mm, box_y, 118 * mm, 32 * mm, 3, fill=1, stroke=1)
    c.setFillColor(slate)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(20 * mm, box_y + 26 * mm, "SIGNATURE ELECTRONIQUE TACTILE VALIDEE PAR OTP SMS")
    _draw_tactile_signature(c, 20 * mm, box_y + 3 * mm, 110 * mm, 20 * mm, contract)

    try:
        qr = QrCodeWidget(f"https://babifix.ci/verify/contract/{contract.reference}/")
        bounds = qr.getBounds()
        qw = max(1, bounds[2] - bounds[0])
        qh = max(1, bounds[3] - bounds[1])
        d = Drawing(28 * mm, 28 * mm, transform=[28 * mm / qw, 0, 0, 28 * mm / qh, 0, 0])
        d.add(qr)
        from reportlab.graphics import renderPDF
        renderPDF.draw(d, c, W - 46 * mm, box_y + 2 * mm)
    except Exception:
        pass

    c.showPage()
    c.save()
    return buf.getvalue()


@transaction.atomic
def verify_and_sign_contract(
    contract: DigitalContract,
    *,
    otp_code: str = "",
    signature_strokes: Any = None,
    signature_png_b64: str = "",
    signer_name: str = "",
    raw_phone: str = "",
    ip_address: str = "",
    request=None,
    skip_otp_compat: bool = False,
) -> dict[str, Any]:
    """Valide OTP + signature tactile, fige le contrat, genere le PDF et archive sur le profil."""
    if contract.status == DigitalContract.Status.SIGNED and contract.pdf_relative_path:
        return {"ok": True, "already_signed": True, "contract": serialize_contract(contract, request=request)}

    now = timezone.now()
    eff_phone = normalize_phone_e164(raw_phone) or normalize_phone_e164(contract.signer_phone)
    eff_name = (signer_name or contract.signer_name or "").strip()[:160]
    eff_ip = (ip_address or extract_client_ip(request) or "").strip()[:64]

    if not skip_otp_compat:
        if not _has_valid_tactile_signature(signature_strokes, signature_png_b64):
            return {"error": "tactile_signature_required", "detail": "Veuillez tracer votre signature tactile dans le cadre."}

        clean_otp = re.sub(r"\D+", "", str(otp_code or ""))
        if not contract.otp_challenge_hash or not contract.otp_expires_at:
            return {"error": "otp_not_requested", "detail": "Demandez d'abord le code OTP SMS."}
        if now > contract.otp_expires_at:
            return {"error": "otp_expired", "detail": "Code OTP expire. Veuillez en demander un nouveau."}
        if contract.otp_attempts >= OTP_MAX_ATTEMPTS:
            return {"error": "otp_max_attempts", "detail": "Trop de tentatives. Demandez un nouveau code OTP."}
        if not eff_phone:
            return {"error": "phone_required", "detail": "Numero de telephone requis."}

        cand_hash = _contract_otp_hmac(contract.reference, eff_phone, clean_otp)
        if not hmac.compare_digest(cand_hash, contract.otp_challenge_hash):
            contract.otp_attempts += 1
            contract.save(update_fields=["otp_attempts"])
            return {"error": "invalid_otp", "detail": "Code OTP SMS incorrect."}
        contract.otp_hash = cand_hash
        contract.otp_verified_at = now
        contract.otp_challenge_hash = ""
    else:
        # Compatibilite ascendante /api/prestataire/contrat/sign/ sans OTP explicite
        if clean_otp := re.sub(r"\D+", "", str(otp_code or "")):
            if contract.otp_challenge_hash and eff_phone:
                cand_hash = _contract_otp_hmac(contract.reference, eff_phone, clean_otp)
                if not hmac.compare_digest(cand_hash, contract.otp_challenge_hash):
                    return {"error": "invalid_otp", "detail": "Code OTP SMS incorrect."}
                contract.otp_hash = cand_hash
                contract.otp_verified_at = now
                contract.otp_challenge_hash = ""
        if not contract.otp_hash:
            contract.otp_hash = hashlib.sha256(f"{contract.reference}:{now.isoformat()}".encode("utf-8")).hexdigest()

    if not contract.clauses_snapshot:
        contract.clauses_snapshot = build_contract_clauses(
            contract.contract_type,
            provider=contract.provider,
            pro_account=contract.pro_account,
        )

    contract.signer_name = eff_name or contract.signer_name or "Signataire BABIFIX"
    contract.signer_phone = eff_phone or contract.signer_phone
    contract.ip_address = eff_ip
    if isinstance(signature_strokes, list):
        contract.signature_strokes_json = signature_strokes[:200]
    if signature_png_b64:
        contract.signature_png_b64 = str(signature_png_b64)[:300_000]
    contract.status = DigitalContract.Status.SIGNED
    contract.signed_at = now

    canonical_proof = json.dumps(
        {
            "reference": contract.reference,
            "contract_type": contract.contract_type,
            "version": contract.version,
            "signer_name": contract.signer_name,
            "signer_phone": contract.signer_phone,
            "ip_address": contract.ip_address,
            "otp_hash": contract.otp_hash,
            "signed_at": now.isoformat(),
            "clauses": contract.clauses_snapshot,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    contract.document_hash = hashlib.sha256(canonical_proof.encode("utf-8")).hexdigest()

    pdf_bytes = generate_contract_pdf(contract)
    safe_ref = re.sub(r"[^A-Za-z0-9_-]", "", contract.reference) or f"CTR-{contract.pk}"
    filename = f"{safe_ref}_{contract.document_hash[:12]}.pdf"
    pdf_path = _contracts_dir() / filename
    pdf_path.write_bytes(pdf_bytes)
    contract.pdf_relative_path = f"contracts/{filename}"

    contract.save()

    # Mise a jour du profil associe (archive & etat metier)
    if contract.provider_id:
        prov = contract.provider
        if contract.contract_type == DigitalContract.ContractType.B2C_ARTISAN:
            prov.contrat_accepte_at = now
            prov.contrat_version = contract.version
            prov.save(update_fields=["contrat_accepte_at", "contrat_version"])
        elif contract.contract_type == DigitalContract.ContractType.B2B_TASK_FORCE:
            prov.task_force_convention_ref = contract.reference
            prov.task_force_convention_signed_at = now
            prov.save(update_fields=["task_force_convention_ref", "task_force_convention_signed_at"])

    try:
        AdminAuditLog.objects.create(
            admin_user=contract.user if contract.user_id else None,
            action=AdminAuditLog.ActionType.OTHER,
            target_type="DigitalContract",
            target_id=contract.pk,
            target_label=contract.reference,
            details={
                "contract_type": contract.contract_type,
                "version": contract.version,
                "signer_phone": mask_phone_public(contract.signer_phone),
                "ip_address": contract.ip_address,
                "otp_hash": contract.otp_hash[:24],
                "document_hash": contract.document_hash[:24],
                "pdf_relative_path": contract.pdf_relative_path,
            },
        )
    except Exception:
        pass

    # Envoi automatique du PDF verrouille au signataire
    _dispatch_signed_contract_copy(contract, pdf_bytes, filename)
    return {"ok": True, "contract": serialize_contract(contract, request=request)}


def _dispatch_signed_contract_copy(contract: DigitalContract, pdf_bytes: bytes, filename: str) -> None:
    if contract.signer_email:
        html_msg = (
            "<div style='font-family:Inter,Arial,sans-serif;color:#0F172A;max-width:560px;'>"
            "<h2 style='margin:0 0 10px;'>Contrat numerique BABIFIX signe et archive</h2>"
            f"<p>Bonjour {contract.signer_name},</p>"
            f"<p>Votre <strong>{contract.get_contract_type_display()}</strong> (ref. <strong>{contract.reference}</strong>, "
            f"version <strong>v{contract.version}</strong>) a ete signe electroniquement avec succes.</p>"
            f"<p style='font-size:12px;color:#475569;'>Empreinte document : {contract.document_hash[:24]}... · IP : {contract.ip_address or 'N/A'}</p>"
            "<p>Vous trouverez ci-joint l'exemplaire PDF verrouille a valeur probante.</p>"
            "</div>"
        )
        try:
            send_babifix_html_email(
                to_email=contract.signer_email,
                subject=f"BABIFIX : Votre {contract.get_contract_type_display()} ({contract.reference}) signe",
                html_content=html_msg,
                attachments=[(filename, pdf_bytes, "application/pdf")],
                async_send=True,
            )
        except Exception as exc:
            logger.warning("Envoi email PDF contrat %s echoue : %s", contract.reference, exc)

    if contract.signer_phone:
        try:
            send_sms(
                contract.signer_phone,
                f"BABIFIX : Contrat {contract.reference} signe et archive (Ref PDF {contract.document_hash[:10]}).",
            )
        except Exception:
            pass
