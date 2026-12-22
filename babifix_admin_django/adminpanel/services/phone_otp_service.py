"""Service OTP Telephone (SMS / WhatsApp) securise pour BABIFIX.

Securite (threat-model-lite & Loi 2013-450) :
- Code OTP 6 chiffres hache via HMAC-SHA256 avec cle serveur (jamais stocke en clair).
- TTL strict 5 minutes, maximum 5 tentatives avant invalidation immediate.
- Preuve cryptographique signee (`django.core.signing`, valide 15 min) delivree apres
  verification reussie pour finaliser une inscription sans re-authentification faible.
- Aucun code OTP retourne dans les reponses HTTP (journalisation serveur console en dev).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta
from typing import Optional

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

OTP_TTL_SECONDS = 300
OTP_MAX_ATTEMPTS = 5
PROOF_MAX_AGE_SECONDS = 900
PROOF_SALT = "babifix.phone_otp_proof.v1"


def normalize_phone_e164(raw_phone: str) -> str:
    """Normalise un numero ivoirien ou international au format E.164 ('+225...')."""
    s = (raw_phone or "").strip()
    digits = re.sub(r"\D+", "", s)
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("0"):
        return f"+225{digits}"
    if digits.startswith("225") and len(digits) >= 13:
        return f"+{digits}"
    if len(digits) == 8:
        # Ne plus inventer arbitrairement un prefixe operateur 07 sur un numero incomplet
        return ""
    if len(digits) >= 9:
        return f"+{digits}"
    return ""


def phone_lookup_variants(phone: str) -> list[str]:
    """Variantes acceptees pour retrouver un compte existant sans doublon."""
    norm = normalize_phone_e164(phone)
    if not norm:
        return []
    digits = norm.lstrip("+")
    variants = [norm, digits]
    if digits.startswith("225") and len(digits) == 13:
        local10 = digits[3:]
        variants.extend([local10, f"00{digits}"])
    return list(dict.fromkeys(v for v in variants if v))


def hash_otp(phone_e164: str, code: str) -> str:
    """Calcule un condensat HMAC-SHA256 non reversible du code OTP lie au numero."""
    key = (settings.SECRET_KEY or "babifix-dev-otp-key").encode("utf-8")
    msg = f"{phone_e164}:{(code or '').strip()}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _cache_key(phone_e164: str) -> str:
    digest = hashlib.sha256(phone_e164.encode("utf-8")).hexdigest()[:32]
    return f"bfx_phone_otp:{digest}"


def build_phone_proof(phone_e164: str, channel: str = "sms") -> str:
    """Emet un jeton signe attestant la verification recente du numero."""
    return signing.dumps(
        {"p": phone_e164, "c": channel, "v": 1},
        salt=PROOF_SALT,
    )


def verify_phone_proof(token: str, expected_phone: str) -> bool:
    """Verifie que le jeton de preuve signe correspond au numero normalise."""
    norm = normalize_phone_e164(expected_phone)
    if not token or not norm:
        return False
    try:
        data = signing.loads(token, salt=PROOF_SALT, max_age=PROOF_MAX_AGE_SECONDS)
        return hmac.compare_digest(str(data.get("p") or ""), norm)
    except signing.BadSignature:
        return False
    except Exception:
        return False


def send_phone_otp(
    raw_phone: str,
    *,
    channel: str = "sms",
    profile=None,
    expected_role: Optional[str] = None,
) -> dict:
    """Genere et envoie un OTP 6 chiffres par SMS ou WhatsApp (hybride .env)."""
    from adminpanel.models import UserProfile
    from adminpanel.services.sms_service import send_verification_code
    from adminpanel.services.whatsapp_service import (
        send_whatsapp_utility_template,
        whatsapp_cloud_configured,
    )

    phone = normalize_phone_e164(raw_phone)
    if not phone or len(phone) < 10:
        return {"ok": False, "error": "invalid_phone", "message": "Numero de telephone invalide."}

    ch = (channel or "sms").strip().lower()
    if ch not in ("sms", "whatsapp"):
        ch = "sms"

    code = f"{secrets.randbelow(900000) + 100000}"
    otp_digest = hash_otp(phone, code)
    expires_at = timezone.now() + timedelta(seconds=OTP_TTL_SECONDS)

    if profile is None:
        variants = phone_lookup_variants(phone)
        qs = UserProfile.objects.filter(phone_e164__in=variants, active=True, is_deleted=False)
        if expected_role:
            qs = qs.filter(role=expected_role)
        profile = qs.select_related("user").first()

    if profile is not None:
        profile.phone_otp_hash = otp_digest
        profile.phone_otp_expires_at = expires_at
        profile.phone_otp_attempts = 0
        profile.phone_otp_channel = ch
        profile.save(update_fields=[
            "phone_otp_hash",
            "phone_otp_expires_at",
            "phone_otp_attempts",
            "phone_otp_channel",
        ])

    cache.set(
        _cache_key(phone),
        {
            "hash": otp_digest,
            "exp_ts": expires_at.timestamp(),
            "attempts": 0,
            "channel": ch,
        },
        timeout=OTP_TTL_SECONDS,
    )

    dispatch_res = {"ok": False, "channel": ch, "reason": "pending"}
    if ch == "whatsapp" and whatsapp_cloud_configured():
        dispatch_res = send_whatsapp_utility_template(
            phone,
            "babifix_otp_code",
            [code],
        )
    if not dispatch_res.get("ok"):
        dispatch_res = send_verification_code(
            code,
            phone=phone,
            prefer=ch,
        )

    ch_used = dispatch_res.get("channel", ch)
    if not dispatch_res.get("ok"):
        logger.warning(
            "Echec envoi OTP telephone pour %s***%s via %s (%s)",
            phone[:6],
            phone[-2:],
            ch_used,
            dispatch_res.get("reason", "unknown"),
        )
        return {
            "ok": False,
            "error": "otp_dispatch_failed",
            "channel": ch_used,
            "message": "Impossible d'envoyer le code de verification pour le moment. Reessayez ou choisissez un autre canal.",
        }

    logger.info("OTP telephone genere pour %s***%s via %s", phone[:6], phone[-2:], ch_used)
    return {
        "ok": True,
        "phone_e164": phone,
        "channel": ch_used,
        "is_console_test": ch_used == "console",
        "expires_in": OTP_TTL_SECONDS,
        "existing_account": profile is not None,
    }


def verify_phone_otp(raw_phone: str, code: str, *, expected_role: Optional[str] = None) -> dict:
    """Verifie un OTP SMS/WhatsApp avec protection anti-brute-force et preuve signee."""
    from adminpanel.models import UserProfile

    phone = normalize_phone_e164(raw_phone)
    otp = (code or "").strip()
    if not phone or not otp or not otp.isdigit() or len(otp) != 6:
        return {"ok": False, "error": "invalid_otp", "message": "Code OTP a 6 chiffres invalide."}

    variants = phone_lookup_variants(phone)
    qs = UserProfile.objects.filter(
        phone_e164__in=variants,
        active=True,
        is_deleted=False,
    ).select_related("user")
    if expected_role:
        qs = qs.filter(role=expected_role)
    profile = qs.first()

    now = timezone.now()
    cand_hash = hash_otp(phone, otp)

    # 1. Verification sur UserProfile si compte lie
    if profile is not None and profile.phone_otp_hash:
        if profile.phone_otp_attempts >= OTP_MAX_ATTEMPTS:
            return {"ok": False, "error": "otp_locked", "message": "Trop de tentatives. Demandez un nouveau code."}
        if not profile.phone_otp_expires_at or profile.phone_otp_expires_at < now:
            return {"ok": False, "error": "otp_expired", "message": "Code OTP expire. Demandez un nouveau code."}
        if not hmac.compare_digest(profile.phone_otp_hash, cand_hash):
            profile.phone_otp_attempts = int(profile.phone_otp_attempts or 0) + 1
            profile.save(update_fields=["phone_otp_attempts"])
            return {"ok": False, "error": "invalid_otp", "message": "Code OTP incorrect."}
        profile.phone_verified = True
        profile.phone_otp_hash = ""
        profile.phone_otp_expires_at = None
        profile.phone_otp_attempts = 0
        profile.save(update_fields=[
            "phone_verified",
            "phone_otp_hash",
            "phone_otp_expires_at",
            "phone_otp_attempts",
        ])
        cache.delete(_cache_key(phone))
        return {
            "ok": True,
            "phone_e164": phone,
            "profile": profile,
            "proof": build_phone_proof(phone, profile.phone_otp_channel or "sms"),
        }

    # 2. Verification pre-inscription depuis le cache serveur
    entry = cache.get(_cache_key(phone))
    if not entry:
        return {"ok": False, "error": "otp_expired", "message": "Code OTP expire ou inexistant."}
    if int(entry.get("attempts", 0)) >= OTP_MAX_ATTEMPTS:
        cache.delete(_cache_key(phone))
        return {"ok": False, "error": "otp_locked", "message": "Trop de tentatives. Demandez un nouveau code."}
    if float(entry.get("exp_ts", 0)) < now.timestamp():
        cache.delete(_cache_key(phone))
        return {"ok": False, "error": "otp_expired", "message": "Code OTP expire."}
    if not hmac.compare_digest(str(entry.get("hash") or ""), cand_hash):
        entry["attempts"] = int(entry.get("attempts", 0)) + 1
        cache.set(_cache_key(phone), entry, timeout=OTP_TTL_SECONDS)
        return {"ok": False, "error": "invalid_otp", "message": "Code OTP incorrect."}

    ch = str(entry.get("channel") or "sms")
    cache.delete(_cache_key(phone))
    return {
        "ok": True,
        "phone_e164": phone,
        "profile": profile,
        "proof": build_phone_proof(phone, ch),
    }
