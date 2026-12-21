"""
Services Lot 2B (Partie 2) : Smart IA, Temps Reel, Dispatch & Standards Grandes Boites / Diaspora.

Regroupe :
  1. Carnet de Sante Logement (PropertyEquipmentLog + rappels M+4/M+6)
  2. Diagnostic Vocal IA & fourchette indicative (AudioTranscriptionService + SmartDevisAdvisor)
  3. Suivi GPS Temps Reel (LiveTrackingSession EN_ROUTE -> QR arrivee, lien public ephemere + WS)
  4. Favori (15 min exclusif) & Dispatch Smart (Vagues B2C / 3 Devis Max PROJECT_MULTI_DAY / Elite Diaspora)
  5. Tiers PIN 4 chiffres, Photo Avant, Bouton SOS 3s, WalletVoucher 30j Ligne B, NotificationOrchestrator
  6. Option Haute Securite Diaspora (7 verrous, 72h sequestre, decharge cles, Pack Veille & Rapport PDF)
"""

import io
import logging
import secrets
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


# =============================================================================
# 1. CARNET DE SANTE DU LOGEMENT (PropertyEquipmentLog)
# =============================================================================


class PropertyHealthService:
    """Enregistre les equipements repares et planifie les rappels preventifs M+4 / M+6."""

    @staticmethod
    def record_on_settlement(reservation, equipment_label: str = "", parts_replaced: str = ""):
        from adminpanel.models import PropertyEquipmentLog

        if not reservation.client_user_id:
            return None
        existing = PropertyEquipmentLog.objects.filter(last_mission=reservation).first()
        if existing:
            return existing
        cat = getattr(getattr(reservation, "assigned_provider", None), "category", None)
        months = int(getattr(cat, "preventive_reminder_months", 6) or 6)
        months = max(4, min(months, 12))
        now = timezone.now()
        return PropertyEquipmentLog.objects.create(
            client_user_id=reservation.client_user_id,
            address_label=(reservation.address_label or "")[:255],
            category=cat,
            equipment_label=(equipment_label or reservation.title or "Equipement domicile")[:160],
            last_mission=reservation,
            favorite_provider=reservation.assigned_provider,
            parts_replaced=parts_replaced[:255],
            serviced_at=now,
            next_reminder_at=now + timedelta(days=30 * months),
        )

    @staticmethod
    def send_due_preventive_reminders() -> int:
        from adminpanel.models import PropertyEquipmentLog

        now = timezone.now()
        due = PropertyEquipmentLog.objects.select_related("favorite_provider").filter(
            next_reminder_at__lte=now,
            reminded_at__isnull=True,
        )
        sent = 0
        for log in due:
            art_name = log.favorite_provider.nom if log.favorite_provider else "un artisan certifie"
            NotificationOrchestrator.dispatch(
                criticality="standard",
                user_ids=[log.client_user_id],
                title=f"Entretien preventif : {log.equipment_label}",
                body=f"Votre equipement a ete entretenu il y a plusieurs mois. Reservez en 1 clic avec {art_name}.",
                data={"type": "property.preventive_reminder", "equipment_log_id": log.id},
            )
            log.reminded_at = now
            log.save(update_fields=["reminded_at"])
            sent += 1
        return sent


# =============================================================================
# 2. DIAGNOSTIC VOCAL IA & ESTIMATION INDICATIVE
# =============================================================================


class VoiceDiagnosticService:
    """Transcrit la note vocale (ou texte) et retourne categorie, sous-panne, urgence et fourchette."""

    KEYWORD_MAP = [
        (("clim", "climatiseur", "split", "froid", "gaz", "compresseur"), ("Climatisation", "Recharge gaz / entretien split", "high")),
        (("fuite", "eau", "robinet", "evier", "plomb", "tuyau", "douche", "wc"), ("Plomberie", "Fuite / debouchage", "urgent")),
        (("disjoncteur", "courant", "panne", "prise", "court", "electri", "tableau"), ("Electricite", "Panne circuit electrique", "urgent")),
    ]

    @classmethod
    def analyze(cls, *, audio_url: str = "", transcript_text: str = "", category_id: int | None = None, ville: str = "Abidjan") -> dict[str, Any]:
        from adminpanel.models import Category
        from adminpanel.services.audio_transcription_service import transcribe_audio_source
        from adminpanel.services.intelligence_service import SmartDevisAdvisor

        text = (transcript_text or "").strip()
        stt_meta: dict[str, Any] = {"configured": False}
        if audio_url and not text:
            stt_meta = transcribe_audio_source(audio_url)
            if stt_meta.get("ok") and stt_meta.get("transcript"):
                text = str(stt_meta["transcript"]).strip()

        low = text.lower()
        cat_label = "Maintenance generale"
        sub_fault = "Diagnostic technique"
        urgency = "normal"
        for kws, (c_name, fault, urg) in cls.KEYWORD_MAP:
            if any(k in low for k in kws):
                cat_label, sub_fault, urgency = c_name, fault, urg
                break
        if any(w in low for w in ("urgent", "inondation", "vite", "maintenant", "etincelle")):
            urgency = "urgent"

        cat_obj = Category.objects.filter(pk=category_id).first() if category_id else Category.objects.filter(nom__icontains=cat_label.split()[0]).first()
        cid = cat_obj.id if cat_obj else category_id
        bench = SmartDevisAdvisor.estimate_price_range(category_id=cid, description=text or sub_fault, ville=ville)
        if cat_obj and cat_obj.min_price_guardrail and cat_obj.max_price_guardrail:
            min_f = int(cat_obj.min_price_guardrail)
            max_f = int(cat_obj.max_price_guardrail)
        else:
            min_f = int(bench.get("min_fcfa") or 8000)
            max_f = int(bench.get("max_fcfa") or 20000)

        return {
            "ok": True,
            "transcript": text,
            "stt_used": bool(stt_meta.get("ok")),
            "category_id": cid,
            "category_label": cat_obj.nom if cat_obj else cat_label,
            "sub_fault": sub_fault,
            "urgency": urgency,
            "summary_for_artisan": f"[{urgency.upper()}] {sub_fault} : {text[:240]}" if text else sub_fault,
            "estimated_range": {
                "min_fcfa": min_f,
                "max_fcfa": max_f,
                "label": f"Estimation habituelle : {min_f} a {max_f} FCFA hors pieces",
            },
        }


# =============================================================================
# 3. SUIVI GPS TEMPS REEL BORNE (EN_ROUTE -> QR ARRIVEE)
# =============================================================================


class LiveTrackingService:
    """Active le suivi GPS temps reel entre EN_ROUTE et le scan QR d'arrivee."""

    @staticmethod
    def start_or_get(reservation) -> dict[str, Any]:
        from adminpanel.models import LiveTrackingSession

        if getattr(reservation, "arrival_qr_verified", False):
            return {"ok": False, "error": "tracking_stopped_after_arrival_qr"}
        if not getattr(reservation, "en_route_confirmed_at", None):
            return {"ok": False, "error": "tracking_requires_en_route_status"}
        if not reservation.assigned_provider_id:
            return {"ok": False, "error": "no_assigned_provider"}

        sess, _ = LiveTrackingSession.objects.get_or_create(
            reservation=reservation,
            defaults={
                "provider_id": reservation.assigned_provider_id,
                "public_share_token": secrets.token_urlsafe(24)[:48],
                "is_active": True,
            },
        )
        return {
            "ok": True,
            "public_share_token": sess.public_share_token,
            "public_share_path": f"/api/public/tracking/{sess.public_share_token}/",
            "is_active": sess.is_active,
        }

    @staticmethod
    def update_gps(reservation, lat: float, lon: float) -> dict[str, Any]:
        from adminpanel.models import LiveTrackingSession

        if getattr(reservation, "arrival_qr_verified", False):
            LiveTrackingSession.objects.filter(reservation=reservation, is_active=True).update(
                is_active=False, ended_at=timezone.now()
            )
            return {"ok": False, "error": "tracking_ended_at_arrival"}

        sess = LiveTrackingSession.objects.filter(reservation=reservation, is_active=True).first()
        if not sess:
            return {"ok": False, "error": "tracking_not_active"}

        sess.last_lat = float(lat)
        sess.last_lon = float(lon)
        sess.save(update_fields=["last_lat", "last_lon"])

        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer

            layer = get_channel_layer()
            if layer:
                async_to_sync(layer.group_send)(
                    f"tracking_{reservation.id}",
                    {
                        "type": "tracking_location",
                        "latitude": sess.last_lat,
                        "longitude": sess.last_lon,
                        "reference": reservation.reference,
                    },
                )
        except Exception:
            pass
        return {"ok": True, "latitude": sess.last_lat, "longitude": sess.last_lon}

    @staticmethod
    def stop_on_arrival(reservation) -> None:
        from adminpanel.models import LiveTrackingSession

        LiveTrackingSession.objects.filter(reservation=reservation, is_active=True).update(
            is_active=False, ended_at=timezone.now()
        )


# =============================================================================
# 4. DISPATCH SMART (FAVORI 15 MIN / VAGUES B2C / 3 DEVIS MAX / DIASPORA)
# =============================================================================


class SmartDispatchService:
    """Orchestre le dispatch sans spam et la selection d'artisans selon le contexte."""

    @staticmethod
    def eligible_diaspora_providers():
        from adminpanel.models import Category, Provider

        return Provider.objects.filter(
            statut=Provider.Status.VALID,
            disponible=True,
            is_task_force_b2b=True,
            en_periode_probatoire=False,
            average_rating__gte=4.7,
            category__regime_kyc=Category.RegimeKyc.SENSIBLE_CASIER,
        ).order_by("-average_rating", "-fiabilite_score")

    @staticmethod
    def configure_dispatch(
        *,
        reservation,
        favorite_provider=None,
        workflow_template: str = "TECH_REPAIR",
    ) -> dict[str, Any]:
        from adminpanel.models import Provider

        now = timezone.now()
        if getattr(reservation, "is_remote_owner", False):
            # Verrou 1 Diaspora : filtrage elite uniquement + 0 Cash
            reservation.dispatch_mode = "REMOTE_DIASPORA"
            if reservation.payment_type == reservation.PaymentType.ESPECES:
                reservation.payment_type = reservation.PaymentType.MOBILE_MONEY
            candidates = list(SmartDispatchService.eligible_diaspora_providers()[:5])
            reservation.save(update_fields=["dispatch_mode", "payment_type"])
            return {
                "mode": "REMOTE_DIASPORA",
                "candidates_count": len(candidates),
                "candidate_ids": [p.id for p in candidates],
            }

        if favorite_provider is not None:
            reservation.favorite_provider = favorite_provider
            reservation.favorite_exclusivity_until = now + timedelta(minutes=15)
            reservation.dispatch_mode = "FAVORITE_EXCLUSIVE"
            reservation.save(update_fields=["favorite_provider", "favorite_exclusivity_until", "dispatch_mode"])
            NotificationOrchestrator.dispatch(
                criticality="critical",
                user_ids=[favorite_provider.user_id] if favorite_provider.user_id else [],
                title=f"Mission prioritaire Favori ({reservation.reference})",
                body="Un client vous demande en exclusivite pendant 15 minutes.",
                data={"type": "mission.favorite_exclusive", "reference": reservation.reference},
            )
            return {"mode": "FAVORITE_EXCLUSIVE", "candidates_count": 1, "candidate_ids": [favorite_provider.id]}

        if workflow_template == "PROJECT_MULTI_DAY":
            reservation.dispatch_mode = "COMPETITIVE_3_QUOTES"
            reservation.max_competitive_quotes = 3
            reservation.save(update_fields=["dispatch_mode", "max_competitive_quotes"])
            pool = list(
                Provider.objects.filter(statut=Provider.Status.VALID, disponible=True, is_task_force_b2b=False)
                .order_by("-is_premium", "-average_rating")[:5]
            )
            return {"mode": "COMPETITIVE_3_QUOTES", "max_quotes": 3, "candidate_ids": [p.id for p in pool]}

        # Urgence & depannage classique : dispatch en vagues (Gold d'abord)
        reservation.dispatch_mode = "WAVE_B2C"
        reservation.dispatch_wave = 1
        reservation.wave_next_at = now + timedelta(minutes=2)
        reservation.save(update_fields=["dispatch_mode", "dispatch_wave", "wave_next_at"])
        wave1 = list(
            Provider.objects.filter(statut=Provider.Status.VALID, disponible=True, is_task_force_b2b=False)
            .order_by("-is_premium", "-average_rating")[:5]
        )
        return {"mode": "WAVE_B2C", "wave": 1, "candidate_ids": [p.id for p in wave1]}

    @staticmethod
    def advance_favorite_and_waves() -> dict[str, int]:
        from adminpanel.models import Reservation

        now = timezone.now()
        expired_fav = Reservation.objects.filter(
            dispatch_mode="FAVORITE_EXCLUSIVE",
            favorite_exclusivity_until__lte=now,
            statut=Reservation.Status.DEMANDE_ENVOYEE,
        ).update(dispatch_mode="WAVE_B2C", dispatch_wave=1, wave_next_at=now + timedelta(minutes=2))

        escalated_waves = Reservation.objects.filter(
            dispatch_mode="WAVE_B2C",
            dispatch_wave=1,
            wave_next_at__lte=now,
            statut=Reservation.Status.DEMANDE_ENVOYEE,
        ).update(dispatch_wave=2, wave_next_at=None)

        return {"favorite_expired_to_wave": expired_fav, "wave2_escalations": escalated_waves}


# =============================================================================
# 5. STANDARDS GRANDES BOITES (TIERS PIN, SOS, AVOIRS, NOTIFICATION ESCALADE)
# =============================================================================


class NotificationOrchestrator:
    """Escalade stricte : critique = Push T+0 -> WhatsApp T+2m -> SMS T+4m ; standard = Push/WA sans SMS."""

    @staticmethod
    def dispatch(
        *,
        criticality: str,
        user_ids: list[int],
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from adminpanel.push_dispatch import _schedule, send_sms_whatsapp_fallback

        clean_ids = [int(u) for u in user_ids if u]
        if not clean_ids:
            return {"channel": "none", "count": 0}
        _schedule(clean_ids, title, body, data or {})
        crit = (criticality or "standard").strip().lower()
        if crit == "critical":
            for uid in clean_ids:
                try:
                    send_sms_whatsapp_fallback(uid, f"{title} : {body}")
                except Exception:
                    pass
            return {"channel": "push_whatsapp_sms_escalation", "count": len(clean_ids)}
        return {"channel": "push_only_no_sms", "count": len(clean_ids)}


def setup_onsite_proxy(reservation, contact_name: str, contact_phone: str) -> str:
    """Configure le mode Tiers sur place et genere un PIN a 4 chiffres pour fallback QR."""
    pin = f"{secrets.randbelow(9000) + 1000}"
    reservation.onsite_contact_name = (contact_name or "").strip()[:120]
    reservation.onsite_contact_phone = (contact_phone or "").strip()[:32]
    reservation.onsite_pin_code = pin
    reservation.save(update_fields=["onsite_contact_name", "onsite_contact_phone", "onsite_pin_code"])

    if reservation.onsite_contact_phone:
        try:
            from adminpanel.services.sms_service import send_sms

            send_sms(
                reservation.onsite_contact_phone,
                f"BABIFIX ({reservation.reference}) : code PIN secret d'accueil artisan = {pin}.",
            )
        except Exception:
            pass
    return pin


def verify_onsite_pin(reservation, pin_code: str, *, selfie_url: str = "") -> dict[str, Any]:
    """Valide l'arrivee terrain via le PIN 4 chiffres remis par le Tiers sur place."""
    if not reservation.onsite_pin_code or str(pin_code).strip() != reservation.onsite_pin_code:
        return {"ok": False, "error": "invalid_onsite_pin"}
    if getattr(reservation, "is_remote_owner", False) and not (selfie_url or "").strip():
        return {"ok": False, "error": "diaspora_arrival_selfie_required"}

    now = timezone.now()
    reservation.onsite_pin_verified_at = now
    reservation.arrival_qr_verified = True
    reservation.arrival_qr_verified_at = now
    reservation.garantie_active = True
    fields = ["onsite_pin_verified_at", "arrival_qr_verified", "arrival_qr_verified_at", "garantie_active"]
    if selfie_url:
        reservation.arrival_selfie_url = selfie_url.strip()[:500]
        fields.append("arrival_selfie_url")
    reservation.save(update_fields=fields)
    LiveTrackingService.stop_on_arrival(reservation)

    if reservation.client_user_id:
        NotificationOrchestrator.dispatch(
            criticality="critical",
            user_ids=[reservation.client_user_id],
            title=f"Arrivee certifiee ({reservation.reference})",
            body="L'artisan a valide son entree avec le tiers sur place.",
            data={"type": "mission.proxy_checkin", "reference": reservation.reference},
        )
    return {"ok": True, "verified_at": now.isoformat(), "arrival_qr_verified": True}


def trigger_sos_panic(*, reservation, user, role: str, lat: float | None = None, lon: float | None = None):
    """Enregistre alerte SOS 3s + SMS contact d'urgence + diffusion WS canal sos_alerts."""
    from adminpanel.models import SOSPanicAlert, UserProfile

    up = UserProfile.objects.filter(user=user).first()
    emergency_phone = (up.emergency_contact_phone if up else "") or ""
    alert = SOSPanicAlert.objects.create(
        reservation=reservation,
        triggered_by_user=user,
        triggered_by_role=role,
        latitude=lat,
        longitude=lon,
        emergency_sms_sent_to=emergency_phone,
        status=SOSPanicAlert.Status.OPEN,
    )
    if emergency_phone:
        try:
            from adminpanel.services.sms_service import send_sms

            send_sms(
                emergency_phone,
                f"ALERTE URGENCE BABIFIX : {user.get_full_name() or user.username} a declenche SOS "
                f"sur mission {reservation.reference} (lat={lat}, lon={lon}).",
            )
        except Exception:
            pass

    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        layer = get_channel_layer()
        if layer:
            async_to_sync(layer.group_send)(
                "sos_alerts",
                {
                    "type": "sos_alert",
                    "alert_id": alert.id,
                    "reference": reservation.reference,
                    "triggered_by": user.username,
                    "role": role,
                    "latitude": lat,
                    "longitude": lon,
                },
            )
    except Exception:
        pass
    return alert


def apply_voucher_to_line_b(reservation, devis, voucher_code: str, client_user) -> dict[str, Any]:
    """Applique un avoir WalletVoucher valide (< 30j) STRICTEMENT sur Ligne B (Main-d'oeuvre)."""
    from adminpanel.models import WalletVoucher

    v = WalletVoucher.objects.filter(
        code=voucher_code.strip().upper(),
        client_user=client_user,
        is_used=False,
    ).first()
    if not v:
        return {"ok": False, "error": "voucher_not_found"}
    if v.expires_at < timezone.now():
        return {"ok": False, "error": "voucher_expired"}

    mo_cap = Decimal(str(getattr(devis, "total_main_oeuvre", 0) or 0))
    discount = min(Decimal(str(v.remaining_fcfa or 0)), mo_cap)
    if discount <= 0:
        return {"ok": False, "error": "no_line_b_eligible"}

    v.remaining_fcfa = max(Decimal("0"), Decimal(str(v.remaining_fcfa)) - discount)
    if v.remaining_fcfa == 0:
        v.is_used = True
    v.save(update_fields=["remaining_fcfa", "is_used"])

    reservation.voucher_discount_fcfa = Decimal(str(reservation.voucher_discount_fcfa or 0)) + discount
    reservation.montant = max(Decimal("0"), Decimal(str(reservation.montant or 0)) - discount)
    reservation.save(update_fields=["voucher_discount_fcfa", "montant"])
    return {"ok": True, "discount_fcfa": float(discount), "new_total": float(reservation.montant)}


# =============================================================================
# 6. OPTION HAUTE SECURITE DIASPORA (7 VERROUS & PACK VEILLE)
# =============================================================================


def get_effective_escrow_hours(reservation) -> int:
    """72h pour Diaspora (decalage horaire), sinon reglage standard 48h."""
    from adminpanel.models import PlatformConfig

    cfg = PlatformConfig.get_solo()
    if getattr(reservation, "is_remote_owner", False):
        return int(getattr(cfg, "remote_diaspora_escrow_hours", 72) or 72)
    return int(getattr(cfg, "escrow_auto_confirm_hours", 48) or 48)


def record_diaspora_key_event(
    *,
    reservation,
    event_type: str,
    photo_url: str,
    signature_b64: str,
    owner_otp_verified: bool = False,
) -> dict[str, Any]:
    """Enregistre remise ou restitution de cles (maison vide) avec consentement OTP proprietaire."""
    if not (photo_url or "").strip() or not (signature_b64 or "").strip():
        return {"ok": False, "error": "photo_and_signature_required"}

    now = timezone.now()
    if event_type == "handover":
        if reservation.access_mode == "EMPTY_KEY_HANDOVER" and not (
            owner_otp_verified or reservation.empty_house_consent_otp_verified_at
        ):
            return {"ok": False, "error": "empty_house_owner_otp_consent_required"}
        reservation.key_handover_photo_url = photo_url.strip()[:500]
        reservation.key_handover_signature_b64 = signature_b64.strip()
        reservation.key_handover_at = now
        fields = ["key_handover_photo_url", "key_handover_signature_b64", "key_handover_at"]
        if owner_otp_verified:
            reservation.empty_house_consent_otp_verified_at = now
            fields.append("empty_house_consent_otp_verified_at")
        reservation.save(update_fields=fields)
        return {"ok": True, "event": "handover", "at": now.isoformat()}

    if event_type == "return":
        if not reservation.key_handover_at:
            return {"ok": False, "error": "handover_must_precede_return"}
        reservation.key_return_photo_url = photo_url.strip()[:500]
        reservation.key_return_signature_b64 = signature_b64.strip()
        reservation.key_return_at = now
        reservation.save(update_fields=["key_return_photo_url", "key_return_signature_b64", "key_return_at"])
        return {"ok": True, "event": "return", "at": now.isoformat()}

    return {"ok": False, "error": "invalid_event_type"}


def generate_diaspora_watch_report_pdf(report_obj) -> str:
    """Genere le rapport mensuel PDF Pack Veille Diaspora en stockage MEDIA_ROOT prive."""
    from pathlib import Path
    from django.conf import settings
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    rel = f"diaspora_reports/watch_{report_obj.subscription_id}_{report_obj.id}.pdf"
    full = Path(settings.MEDIA_ROOT) / rel
    full.parent.mkdir(parents=True, exist_ok=True)

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(48, 790, f"BABIFIX VEILLE DIASPORA : {report_obj.subscription.property_label}")
    c.setFont("Helvetica", 10)
    c.drawString(48, 768, f"Adresse : {report_obj.subscription.address_label}")
    c.drawString(48, 750, f"Date visite : {report_obj.visited_at.isoformat()}")
    y = 720
    for key, val in (report_obj.checklist_json or {}).items():
        c.drawString(48, y, f"- {key} : {val}")
        y -= 18
    c.drawString(48, max(y - 10, 120), f"Resume : {(report_obj.summary or '')[:100]}")
    c.showPage()
    c.save()

    full.write_bytes(buf.getvalue())
    report_obj.pdf_relative_path = rel
    report_obj.save(update_fields=["pdf_relative_path"])
    return rel
