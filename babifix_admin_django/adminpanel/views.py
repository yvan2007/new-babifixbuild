import csv
import builtins
import json
import logging
import math
import os
import uuid
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

logger = logging.getLogger(__name__)

# JWT auth - nouveau systeme securise
from .jwt_auth import (
    create_access_token,
    create_refresh_token,
    verify_access_token,
    verify_refresh_token,
    refresh_access_token,
    require_jwt_auth,
    require_jwt_auth_or_refresh,
)
from .auth import require_api_auth  # Backward compat


def _safe_print(*args, **kwargs):
    cleaned = []
    for arg in args:
        text = str(arg)
        cleaned.append(text.encode("cp1252", errors="ignore").decode("cp1252"))
    builtins.print(*cleaned, **kwargs)


print = _safe_print

# Machine a etats stricte  :  utilisee dans tous les endpoints de changement de statut
RESERVATION_VALID_TRANSITIONS = {
    "En attente": {"Confirmee", "Annulee"},
    "DEMANDE_ENVOYEE": {"DEVIS_EN_COURS", "DEVIS_ENVOYE", "VISITE_DIAGNOSTIC", "Annulee"},
    "DEVIS_EN_COURS": {"DEVIS_ENVOYE", "VISITE_DIAGNOSTIC", "Annulee"},
    "VISITE_DIAGNOSTIC": {"DEVIS_EN_COURS", "DEVIS_ENVOYE", "Annulee"},
    "DEVIS_ENVOYE": {"DEVIS_ACCEPTE", "DEMANDE_ENVOYEE", "Annulee"},
    "DEVIS_ACCEPTE": {"INTERVENTION_EN_COURS", "Annulee"},
    "INTERVENTION_EN_COURS": {"En attente client", "Terminee", "Annulee"},
    "En attente client": {"Terminee", "Confirmee"},
    "Confirmee": {"En cours", "INTERVENTION_EN_COURS", "Annulee"},
    "En cours": {"En attente client", "Terminee", "Annulee"},
    "Terminee": {"Confirmee", "Annulee"},
}

# ✅ F3: Workflow annulation avec penalites
ANNULATION_RULES = {
    "ANNULE_CLIENT": {
        "before_devis": {"penalty_pct": 0, "refund": True},  # Pas de penalite avant devis
        "after_devis": {"penalty_pct": 0, "refund": True},  # Devis recu mais pas accepte
        "after_accept": {"penalty_pct": 10, "refund": True},  # 10% penalite si annule apres accept
        "after_start": {"penalty_pct": 50, "refund": False},  # 50% si intervention commencee
    },
    "ANNULE_PRESTATAIRE": {
        "before_devis": {"penalty_pct": 0, "refund": True},
        "after_devis": {"penalty_pct": 0, "refund": True},
        "after_accept": {"penalty_pct": 0, "refund": True},  # Pas de penalite prest
        "after_start": {"penalty_pct": 0, "refund": True},
    },
}

RESERVATION_STATUS_ALIASES = {
    "PENDING": "En attente",
    "EN ATTENTE": "En attente",
    "CONFIRMED": "Confirmee",
    "CONFIRMEE": "Confirmee",
    "IN_PROGRESS": "En cours",
    "WAITING_CLIENT": "En attente client",
    "DONE": "Terminee",
    "TERMINEE": "Terminee",
    "CANCELLED": "Annulee",
    "ANNULEE": "Annulee",
}


def normalize_reservation_status(status):
    raw = str(status or "").strip()
    if not raw:
        return raw
    return RESERVATION_STATUS_ALIASES.get(raw.upper(), raw)


def validate_reservation_transition(current_status, new_status):
    """Valide une transition de statut de réservation."""
    current = normalize_reservation_status(current_status)
    target = normalize_reservation_status(new_status)
    if current == target and current == "Terminee":
        return True, []
    valid_next = RESERVATION_VALID_TRANSITIONS.get(current, set())
    if target not in valid_next:
        return False, sorted(valid_next)
    return True, []


def _extract_client_ip(request) -> str:
    if not request:
        return ""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()[:64]
    return str(request.META.get("REMOTE_ADDR", "") or "")[:64]


def log_admin_action(
    request,
    action,
    target_type="",
    target_id=None,
    target_label="",
    before=None,
    after=None,
    extra=None,
):
    """Journalise une action d'administration avec IP et état avant/après."""
    try:
        actor = None
        if request is not None:
            if getattr(request, "user", None) and request.user.is_authenticated:
                actor = request.user
            elif getattr(request, "api_user_id", None):
                actor = User.objects.filter(id=request.api_user_id).first()
        details = dict(extra or {})
        ip_addr = _extract_client_ip(request)
        if ip_addr:
            details["ip_address"] = ip_addr
        if before is not None:
            details["before"] = before
        if after is not None:
            details["after"] = after
        return AdminAuditLog.objects.create(
            admin_user=actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            target_label=str(target_label or "")[:200],
            details=details,
        )
    except Exception:
        return None


def transition_reservation(
    res,
    new_status,
    actor=None,
    extra_fields=None,
    ip_address=None,
    request=None,
    motif="",
):
    """Transition centralisée d'une réservation.

    Valide la transition via la machine à états, verrouille la ligne
    (select_for_update), enregistre ReservationStatusHistory + AdminAuditLog,
    et sauvegarde un vocabulaire unique normalisé.

    Retourne (ok: bool, error_or_allowed).
    """
    from django.db import transaction

    old_status = normalize_reservation_status(res.statut)
    target_status = normalize_reservation_status(new_status)
    is_valid, allowed = validate_reservation_transition(old_status, target_status)
    if not is_valid:
        return False, allowed

    if request is not None and not ip_address:
        ip_address = _extract_client_ip(request)
    if actor is None and request is not None:
        if getattr(request, "user", None) and request.user.is_authenticated:
            actor = request.user
        elif getattr(request, "api_user_id", None):
            actor = User.objects.filter(id=request.api_user_id).first()

    with transaction.atomic():
        locked = Reservation.objects.select_for_update().get(pk=res.pk)
        locked.statut = target_status
        res.statut = target_status
        fields = ["statut"]
        if extra_fields:
            for k, v in extra_fields.items():
                setattr(locked, k, v)
                setattr(res, k, v)
                if k not in fields:
                    fields.append(k)
        locked.save(update_fields=fields)

        try:
            from .models import ReservationStatusHistory

            ReservationStatusHistory.objects.create(
                reservation=locked,
                statut_avant=old_status,
                statut_apres=target_status,
                changed_by=actor if (actor and getattr(actor, "is_authenticated", True)) else None,
                motif=str(motif or "")[:255],
            )
        except Exception:
            pass

        try:
            AdminAuditLog.objects.create(
                admin_user=actor if (actor and getattr(actor, "is_authenticated", True)) else None,
                action=AdminAuditLog.ActionType.OTHER,
                target_type="Reservation",
                target_id=locked.pk,
                target_label=locked.reference,
                details={
                    "from": old_status,
                    "to": target_status,
                    "before": {"statut": old_status},
                    "after": {"statut": target_status},
                    "ip_address": ip_address or "",
                },
            )
        except Exception:
            pass

    return True, []


def parse_money_amount(value, default="0") -> Decimal:
    raw = str(value if value not in (None, "") else default).strip()
    cleaned = (
        raw.replace("francs CFA", "")
        .replace("F CFA", "")
        .replace("FCFA", "")
        .replace(" ", "")
        .replace(",", ".")
        .strip()
    )
    if not cleaned:
        cleaned = str(default)
    try:
        return Decimal(cleaned)
    except Exception:
        return Decimal(str(default))


from .auth import create_refresh_token, create_token, require_api_auth, verify_token
from .category_catalog import import_categories_from_catalog
from .constants import CATEGORY_ICON_SLUGS, PAYMENT_METHOD_STATIC
from .push_dispatch import _schedule
from .forms import (
    ActualiteForm,
    CategoryForm,
    ClientForm,
    DisputeForm,
    NotificationForm,
    PaymentForm,
    ProviderForm,
    ReservationForm,
)

from .models import (
    Actualite,
    AdminAuditLog,
    Category,
    Client,
    Conversation,
    DeviceToken,
    Devis,
    Dispute,
    LigneDevis,
    Message,
    Notification,
    Payment,
    PlatformConfig,
    Provider,
    PrestataireUnavailability,
    Rating,
    Reservation,
    SiteContent,
    SystemEventLog,
    SystemSetting,
    UserProfile,
    WalletTransaction,
    recalc_provider_rating_stats,
)


def _parse_mobile_money_operator(payload: dict, payment_type: str) -> str:
    """Operateur Mobile Money (CI) : uniquement si paiement MOBILE_MONEY."""
    if payment_type != Reservation.PaymentType.MOBILE_MONEY:
        return ""
    raw = (
        str(payload.get("mobile_money_operator", "") or "")
        .upper()
        .replace(" ", "_")
        .replace("-", "_")
    )
    if raw in {"MTN", "MTN_MOBILE_MONEY", "MTN_MONEY"}:
        raw = Reservation.MobileMoneyOperator.MTN_MOMO
    allowed = {
        Reservation.MobileMoneyOperator.ORANGE_MONEY,
        Reservation.MobileMoneyOperator.MTN_MOMO,
        Reservation.MobileMoneyOperator.WAVE,
        Reservation.MobileMoneyOperator.MOOV,
    }
    return raw if raw in allowed else ""


def _demo_seed_enabled() -> bool:
    """
    Données factices (prestataires « Marie Dubois », réservations RES-001, etc.).
    Par défaut : **désactivé** (données 100 % réelles via apps + API).
    Activer uniquement pour tests locaux : BABIFIX_ENABLE_DEMO_SEED=1
    """
    v = (os.getenv("BABIFIX_ENABLE_DEMO_SEED") or "").strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off"}:
        return False
    # Sans variable : jamais de seed démo (même si DEBUG=True)
    return False


PROVIDER_HEAVY_B64_FIELDS = (
    "cni_url",
    "cni_recto_url",
    "cni_verso_url",
    "selfie_url",
    "video_intro_url",
    "auto_check_result",
    "before_photos",
    "after_photos",
    "refusal_reason",
    "portfolio_photos",
    "kyc_cni_recto_url",
    "kyc_cni_verso_url",
    "kyc_selfie_url",
    "kyc_image_hashes",
)


def _bootstrap_data():
    """Toujours : parametres systeme + contenu vitrine (mis en cache worker). Le reste = option demo."""
    import sys
    from django.conf import settings as _s
    from django.core.cache import cache

    is_testing = bool(getattr(_s, "TESTING", False)) or ("test" in sys.argv)
    try:
        if cache.get("babifix:bootstrapped:v1"):
            if not is_testing or SystemSetting.objects.filter(pk=1).exists():
                return
    except Exception:
        pass
    SystemSetting.objects.get_or_create(pk=1)
    _ensure_site_content_defaults()
    if not _demo_seed_enabled():
        try:
            cache.set("babifix:bootstrapped:v1", True, 300)
        except Exception:
            pass
        return
    if not Provider.objects.exists():
        Provider.objects.bulk_create(
            [
                Provider(nom="Konan Jean", specialite="Menage & Nettoyage", ville="Abidjan - Cocody", tarif_horaire=5000, statut="Valide", disponible=True, average_rating=4.8, rating_count=34, bio="Professionnel du ménage depuis 6 ans, matériel fourni."),
                Provider(nom="Kone Mariam", specialite="Menage & Nettoyage", ville="Abidjan - Abobo", tarif_horaire=4000, statut="Valide", disponible=True, average_rating=4.5, rating_count=22, bio="Spécialiste grand ménage et repassage."),
                Provider(nom="Bamba Seydou", specialite="Plomberie", ville="Abidjan - Plateau", tarif_horaire=8000, statut="Valide", disponible=True, average_rating=4.7, rating_count=19, bio="Plombier certifié, intervention rapide 7j/7."),
                Provider(nom="Fofana Ibrahim", specialite="Electricite", ville="Abidjan - Yopougon", tarif_horaire=7500, statut="Valide", disponible=True, average_rating=4.9, rating_count=41, bio="Électricien diplômé, installation et dépannage."),
                Provider(nom="Coulibaly Aminata", specialite="Peinture & Ravalement", ville="Abidjan - Marcory", tarif_horaire=6500, statut="Valide", disponible=False, average_rating=4.6, rating_count=15, bio="Peintre décorateur intérieur et extérieur."),
                Provider(nom="Diomande Oumar", specialite="Jardinage", ville="Abidjan - Riviera", tarif_horaire=4500, statut="Valide", disponible=True, average_rating=4.4, rating_count=28, bio="Jardinier paysagiste, entretien et création."),
                Provider(nom="Toure Fatoumata", specialite="Cuisine & Traiteur", ville="Abidjan - Treichville", tarif_horaire=9000, statut="Valide", disponible=True, average_rating=5.0, rating_count=52, bio="Traiteur événementiel, cuisine ivoirienne et internationale."),
                Provider(nom="Soro Lamine", specialite="Menuiserie", ville="Abidjan - Adjame", tarif_horaire=7000, statut="Valide", disponible=True, average_rating=4.3, rating_count=11, bio="Menuisier ébéniste, fabrication sur mesure."),
                Provider(nom="Gbagbo Arsene", specialite="Climatisation", ville="Abidjan - Cocody", tarif_horaire=12000, statut="Valide", disponible=True, average_rating=4.7, rating_count=38, bio="Technicien froid, installation et maintenance clim."),
                Provider(nom="Traore Nassira", specialite="Demenagement", ville="Abidjan - Port-Bouet", tarif_horaire=15000, statut="Valide", disponible=False, average_rating=4.2, rating_count=9, bio="Déménagements résidentiels et professionnels."),
            ]
        )
    if not Reservation.objects.exists():
        Reservation.objects.bulk_create(
            [
                Reservation(
                    reference="RES-001",
                    client="Akouabi Paul",
                    prestataire="Konan Jean",
                    montant="15000",
                    statut="Terminee",
                ),
                Reservation(
                    reference="RES-002",
                    client="Bamba Claire",
                    prestataire="Kone Mariam",
                    montant="25000",
                    statut="DEVIS_ACCEPTE",
                ),
                Reservation(
                    reference="RES-003",
                    client="Coulibaly Thomas",
                    prestataire="Fofana Ibrahim",
                    montant="20000",
                    statut="DEVIS_ENVOYE",
                ),
            ]
        )
    if not Dispute.objects.exists():
        Dispute.objects.bulk_create(
            [
                Dispute(
                    reference="LIT-001",
                    motif="Service non conforme",
                    client="Julie Rousseau",
                    prestataire="Lucas Petit",
                    priorite="Haute",
                ),
                Dispute(
                    reference="LIT-002",
                    motif="Prestataire non presente",
                    client="Marc Leroy",
                    prestataire="Emma Moreau",
                    priorite="Haute",
                ),
                Dispute(
                    reference="LIT-003",
                    motif="Retard important",
                    client="Anne Durand",
                    prestataire="Jean Martin",
                    priorite="Moyenne",
                ),
            ]
        )
    if not Client.objects.exists():
        Client.objects.bulk_create(
            [
                Client(
                    nom="Pierre Durand",
                    email="pierre@email.com",
                    ville="Paris",
                    reservations=24,
                    depense=Decimal("2450"),
                ),
                Client(
                    nom="Claire Rousseau",
                    email="claire@email.com",
                    ville="Lyon",
                    reservations=18,
                    depense=Decimal("1890"),
                ),
                Client(
                    nom="Thomas Blanc",
                    email="thomas@email.com",
                    ville="Marseille",
                    reservations=31,
                    depense=Decimal("3200"),
                ),
            ]
        )
    from decimal import Decimal

    if not Payment.objects.exists():
        Payment.objects.bulk_create(
            [
                Payment(
                    reference="PAY-2026-001",
                    client="Pierre Durand",
                    prestataire="Marie Dubois",
                    montant=Decimal("8950.00"),
                    commission=Decimal("895.00"),
                    etat=Payment.State.COMPLETE,
                ),
                Payment(
                    reference="PAY-2026-002",
                    client="Claire Rousseau",
                    prestataire="Jean Martin",
                    montant=Decimal("14500.00"),
                    commission=Decimal("1450.00"),
                    etat=Payment.State.PENDING,
                ),
                Payment(
                    reference="PAY-2026-003",
                    client="Thomas Blanc",
                    prestataire="Sophie Bernard",
                    montant=Decimal("21000.00"),
                    commission=Decimal("2100.00"),
                    etat=Payment.State.COMPLETE,
                ),
            ]
        )
    if not Category.objects.exists():
        Category.objects.bulk_create(
            [
                Category(nom="Menage & Nettoyage", icone_slug="nettoyage", services=24, reservations=856, actif=True, ordre_affichage=1),
                Category(nom="Plomberie", icone_slug="goutte", services=12, reservations=412, actif=True, ordre_affichage=2),
                Category(nom="Electricite", icone_slug="eclair", services=10, reservations=378, actif=True, ordre_affichage=3),
                Category(nom="Peinture & Ravalement", icone_slug="pinceau", services=8, reservations=211, actif=True, ordre_affichage=4),
                Category(nom="Jardinage", icone_slug="tondeuse", services=9, reservations=194, actif=True, ordre_affichage=5),
                Category(nom="Cuisine & Traiteur", icone_slug="traiteur", services=7, reservations=163, actif=True, ordre_affichage=6),
                Category(nom="Demenagement", icone_slug="demenagement", services=5, reservations=88, actif=True, ordre_affichage=7),
                Category(nom="Menuiserie", icone_slug="menuiserie", services=6, reservations=102, actif=True, ordre_affichage=8),
                Category(nom="Climatisation", icone_slug="climatisation", services=4, reservations=95, actif=True, ordre_affichage=9),
                Category(nom="Multiservices", icone_slug="multiservices", services=3, reservations=67, actif=True, ordre_affichage=10),
            ]
        )
    if not Notification.objects.exists():
        Notification.objects.bulk_create(
            [
                Notification(title="Nouveau litige ouvert", time="Il y a 5 min"),
                Notification(
                    title="Prestataire valide avec succes", time="Il y a 18 min"
                ),
                Notification(title="Demande de support client", time="Il y a 42 min"),
            ]
        )
    _bootstrap_users()
    _link_demo_providers()
    _link_demo_categories()


def _bootstrap_users():
    defaults = [
        ("client_demo", "client123", UserProfile.Role.CLIENT),
        ("prestataire_demo", "prest123", UserProfile.Role.PRESTATAIRE),
        ("admin_demo", "admin123", UserProfile.Role.ADMIN),
        ("admin", "admin123", UserProfile.Role.ADMIN),
    ]
    for username, password, role in defaults:
        is_admin = role == UserProfile.Role.ADMIN
        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "is_active": True,
                "is_staff": is_admin,
                "is_superuser": is_admin,
            },
        )
        if created:
            user.set_password(password)
            user.save(update_fields=["password"])
        elif is_admin and (not user.is_staff or not user.is_superuser):
            user.is_staff = True
            user.is_superuser = True
            user.save(update_fields=["is_staff", "is_superuser"])
        profile, _ = UserProfile.objects.get_or_create(
            user=user, defaults={"role": role, "active": True}
        )
        if profile.role != role:
            profile.role = role
            profile.save(update_fields=["role"])


def _link_demo_providers():
    u = User.objects.filter(username="prestataire_demo").first()
    if u:
        p = Provider.objects.filter(nom="Jean Martin").first()
        if p and p.user_id is None:
            p.user = u
            p.save(update_fields=["user"])
    marie = Provider.objects.filter(nom="Marie Dubois").first()
    if marie and marie.user_id is None:
        u2, created = User.objects.get_or_create(
            username="prestataire_marie",
            defaults={"is_active": True},
        )
        if created:
            u2.set_password("marie123")
            u2.save(update_fields=["password"])
        UserProfile.objects.get_or_create(
            user=u2,
            defaults={"role": UserProfile.Role.PRESTATAIRE, "active": True},
        )
        marie.user = u2
        marie.save(update_fields=["user"])


def _link_demo_categories():
    """Lie les prestataires a leur categorie (matching exact nom==specialite) et active is_approved."""
    # Correspondance exacte specialite → categorie
    cat_by_nom = {c.nom: c for c in Category.objects.all()}
    providers_without_cat = Provider.objects.filter(category__isnull=True).exclude(specialite="")
    for p in providers_without_cat:
        cat = cat_by_nom.get((p.specialite or "").strip())
        if cat:
            p.category = cat
            p.save(update_fields=["category"])
    # Synchroniser is_approved avec statut Valide
    Provider.objects.filter(statut=Provider.Status.VALID).update(is_approved=True)


def _static_absolute(request, relative_path: str) -> str:
    """URL absolue vers un fichier dans STATIC (ex. category-icons/maison.svg)."""
    if not relative_path:
        return ""
    p = relative_path.lstrip("/")
    url = f"{settings.STATIC_URL.rstrip('/')}/{p}"
    if request is not None:
        try:
            return request.build_absolute_uri(url)
        except Exception:
            pass
    return url


def _premium_badge_label(provider) -> str:
    """Libellé du badge premium ('' si standard). Lecture seule, sans écriture BDD."""
    try:
        from .services.provider_subscription_service import PREMIUM_TIERS
        if getattr(provider, "is_premium", False):
            until = getattr(provider, "premium_until", None)
            from django.utils import timezone as _tz
            if until and until < _tz.now():
                return ""
            return PREMIUM_TIERS.get(provider.premium_tier or "", {}).get("badge", "")
    except Exception:
        pass
    return ""


def _compute_provider_elite_profile(
    provider,
    distance_km=None,
    metrics=None,
    query_match_score=0.0,
    tier_configs=None,
) -> dict:
    """
    Calcule le profil d'elite et le score composite d'un prestataire via SmartProviderScorer :
    - Abonnement actif (Gold/Silver/Standard) et certification superviseur
    - Palier d'intervention unifie (artisan_tier / palier)
    - Note ponderee bayesienne et volume d'avis
    - Fiabilite reelle (fiabilite_score), charge active, rapidite de reponse et proximite
    - Raisons lisibles cote client (trust_reasons)
    """
    from .services.intelligence_service import SmartProviderScorer

    return SmartProviderScorer.compute_profile(
        provider=provider,
        distance_km=distance_km,
        metrics=metrics,
        query_match_score=query_match_score,
        tier_configs=tier_configs,
    )


def _category_icon_url(request, category):
    if not category:
        return ""
    if (category.icone_url or "").strip().startswith("http"):
        return category.icone_url.strip()
    slug = (category.icone_slug or "").strip()
    if slug:
        return _static_absolute(request, f"category-icons/{slug}.svg")
    return (category.icone_url or "").strip()


def _ensure_site_content_defaults():
    """Clés vitrine  :  valeurs vides par défaut (remplies par l’admin)."""
    pairs = [
        ("hero_title", ""),
        ("hero_subtitle", ""),
        ("store_ios_client", ""),
        ("store_android_client", ""),
        ("store_ios_prestataire", ""),
        ("store_android_prestataire", ""),
        ("contact_admin_email", "support@babifix.ci"),
    ]
    for key, val in pairs:
        SiteContent.objects.get_or_create(key=key, defaults={"value": val})


import unicodedata as _ud
import re as _re


def _normalize_category_key(s: str) -> str:
    """Normalise un nom de catégorie → clé filtre Flutter (UPPER + underscores, max 24)."""
    s = _ud.normalize("NFC", (s or "").strip()).upper()
    s = _re.sub(r"\s+", "_", s)
    return s[:24]


def _safe_photo_url(url: str, request=None) -> str:
    """
    Retourne l'URL normalisée.
    - Si HTTP/HTTPS → tel quel
    - Si /media/... → absolu si request fourni, sinon relatif
    - Si data:image (legacy) → tel quel
    """
    if not url:
        return ""
    s = url.strip()
    if s.startswith("http://") or s.startswith("https://"):
        return s
    if s.startswith("/media/") or s.startswith("media/"):
        if request is not None:
            return request.build_absolute_uri(s if s.startswith("/") else f"/{s}")
        return s
    if s.startswith("data:image"):
        return s
    return ""


def _decode_and_save_media(b64_data: str, subfolder: str, prefix: str) -> str:
    """
    Décode une data URL base64 et enregistre le fichier via le stockage Django
    par défaut.

    Quand CLOUDINARY_URL est défini, STORAGES["default"] pointe vers Cloudinary :
    le fichier est alors envoyé sur Cloudinary et l'URL retournée est PERSISTANTE
    (https://res.cloudinary.com/...). Sinon, on retombe sur le disque local
    (MEDIA_ROOT)  :  éphémère sur Render, OK en développement.

    Retourne l'URL du fichier, ou '' si les données sont invalides.
    """
    import base64 as _b64
    import re as _re

    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    if not b64_data or not b64_data.startswith("data:"):
        return ""
    # Extraire le MIME type et les données
    match = _re.match(r"data:(image/\w+|video/\w+);base64,(.+)", b64_data, _re.DOTALL)
    if not match:
        return ""
    mime_type = match.group(1).lower()
    raw_b64 = match.group(2).strip()
    # Déterminer l'extension (rejet strict de tout MIME hors whitelist)
    ext_map = {
        "image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png",
        "image/gif": "gif", "image/webp": "webp",
        "video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm",
    }
    ext = ext_map.get(mime_type)
    if not ext:
        return ""
    try:
        file_bytes = _b64.b64decode(raw_b64, validate=True)
    except Exception:
        try:
            file_bytes = _b64.b64decode(raw_b64)
        except Exception:
            return ""
    is_video = mime_type.startswith("video/")
    max_bytes = (25 * 1024 * 1024) if is_video else (8 * 1024 * 1024)
    if not file_bytes or len(file_bytes) > max_bytes:
        return ""
    if mime_type.startswith("image/"):
        try:
            import io
            from PIL import Image

            with Image.open(io.BytesIO(file_bytes)) as img:
                img.verify()
        except Exception:
            return ""

    name = f"providers/{subfolder}/{prefix}_{uuid.uuid4().hex[:12]}.{ext}"

    # Sécurité KYC / Loi 2013-450 : les pièces d'identité (CNI, selfie KYC)
    # sont stockées hors de MEDIA_ROOT public dans un répertoire privé servi
    # uniquement par l'endpoint admin authentifié `/api/admin/kyc-media/...`.
    if subfolder in ("kyc", "cni", "selfies"):
        private_dir = os.path.join(settings.BASE_DIR, "private_kyc", subfolder)
        os.makedirs(private_dir, exist_ok=True)
        filename = os.path.basename(name)
        filepath = os.path.join(private_dir, filename)
        try:
            with open(filepath, "wb") as f:
                f.write(file_bytes)
        except OSError:
            return ""
        return f"/api/admin/kyc-media/{subfolder}/{filename}"

    # Stockage par défaut = Cloudinary si configuré, sinon disque local.
    storage = default_storage
    using_cloudinary = "cloudinary" in type(storage).__module__.lower()
    # Cloudinary distingue images et vidéos : route les vidéos vers le bon backend.
    if is_video and using_cloudinary:
        try:
            from cloudinary_storage.storage import VideoMediaCloudinaryStorage

            storage = VideoMediaCloudinaryStorage()
        except Exception:
            storage = default_storage

    try:
        saved_name = storage.save(name, ContentFile(file_bytes))
        return storage.url(saved_name)
    except Exception as exc:
        logger.warning(
            "Echec enregistrement media via storage (%s)  :  repli sur disque local",
            exc,
        )
        # Repli : disque local (comportement historique).
        save_dir = os.path.join(settings.MEDIA_ROOT, "providers", subfolder)
        os.makedirs(save_dir, exist_ok=True)
        filename = os.path.basename(name)
        filepath = os.path.join(save_dir, filename)
        try:
            with open(filepath, "wb") as f:
                f.write(file_bytes)
        except OSError:
            return ""
        return f"{settings.MEDIA_URL}providers/{subfolder}/{filename}"


@require_GET
def api_admin_kyc_media(request, subfolder, filename):
    """Sert un document KYC privé uniquement aux administrateurs authentifiés."""
    from django.http import FileResponse, HttpResponseForbidden

    is_admin = bool(
        getattr(request, "user", None)
        and request.user.is_authenticated
        and (request.user.is_staff or request.user.is_superuser)
    )
    if not is_admin:
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if auth_header.startswith("Bearer "):
            from .auth import _is_user_active_and_role_ok

            tok = auth_header.split(" ", 1)[1].strip()
            claims = verify_token(tok)
            uid = (claims or {}).get("uid") or (claims or {}).get("user_id") or (claims or {}).get("sub")
            if claims and claims.get("role") == "admin" and _is_user_active_and_role_ok(uid, "admin"):
                is_admin = True
    if not is_admin:
        return HttpResponseForbidden("Accès réservé à l'administration.")

    if subfolder not in ("kyc", "cni", "selfies"):
        return JsonResponse({"error": "invalid_subfolder"}, status=400)
    safe_name = os.path.basename(filename)
    filepath = os.path.join(settings.BASE_DIR, "private_kyc", subfolder, safe_name)
    if not os.path.isfile(filepath):
        logger.info("KYC media absent du disque: %s/%s", subfolder, safe_name)
        resp = JsonResponse(
            {
                "error": "not_found",
                "message": "Document KYC introuvable sur le serveur (stockage persistant requis apres redeploy).",
            },
            status=404,
        )
        resp["Cache-Control"] = "no-store"
        return resp
    resp = FileResponse(open(filepath, "rb"))
    resp["Cache-Control"] = "private, max-age=60"
    return resp


def _is_in_cote_ivoire(lat, lon):
    """Pré-filtre bbox + ray-casting polygon pour vérifier si (lat, lon) est en CI."""
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return False
    if not (4.0 <= lat <= 11.0 and -9.0 <= lon <= -2.0):
        return False
    polygon = [
        (4.357, -7.540), (4.384, -7.683), (4.420, -7.917),
        (4.477, -8.194), (4.556, -8.424), (4.622, -8.537),
        (4.721, -8.584), (4.856, -8.600), (6.451, -8.660),
        (7.550, -8.500), (8.500, -8.600), (9.362, -8.536),
        (10.175, -7.985), (10.686, -6.832), (10.755, -5.928),
        (10.745, -5.190), (10.385, -4.430), (9.718, -4.241),
        (9.096, -3.805), (8.581, -3.000), (7.772, -2.590),
        (6.949, -2.659), (6.214, -3.086), (5.527, -2.674),
        (5.131, -2.586), (5.108, -3.147), (5.058, -3.550),
        (4.921, -3.997), (4.886, -4.498), (4.799, -5.249),
        (4.698, -5.755), (4.662, -6.754), (4.537, -7.192),
    ]
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        lat_i, lon_i = polygon[i]
        lat_j, lon_j = polygon[j]
        if (lon_i > lon) != (lon_j > lon):
            intersect_at = lat_j + (lat_i - lat_j) * (lon - lon_j) / (lon_i - lon_j)
            if lat < intersect_at:
                inside = not inside
        j = i
    return inside


def _provider_distance_km(client_lat, client_lon, provider):
    if client_lat is None or client_lon is None:
        return None
    if not _is_in_cote_ivoire(client_lat, client_lon):
        return None
    plat = getattr(provider, 'latitude', None)
    plon = getattr(provider, 'longitude', None)
    if plat is None or plon is None:
        plat = getattr(provider, 'service_latitude', None)
        plon = getattr(provider, 'service_longitude', None)
    if plat is None or plon is None or not _is_in_cote_ivoire(plat, plon):
        return None
    try:
        from math import asin, cos, radians, sin, sqrt
        lat1, lon1, lat2, lon2 = radians(float(client_lat)), radians(float(client_lon)), radians(float(plat)), radians(float(plon))
        dphi, dlmb = lat2 - lat1, lon2 - lon1
        a = sin(dphi / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlmb / 2) ** 2
        return round(6371 * 2 * asin(min(1.0, sqrt(a))), 1)
    except (TypeError, ValueError):
        return None


def _services_from_db(
    request=None,
    client_lat=None,
    client_lon=None,
    providers=None,
    tier_configs=None,
):
    """
    Prestataires valides uniquement : aucune donnee fictive.
    Prix = tarif_horaire (FCFA) saisi par le prestataire ; 0 si non defini.
    Note = moyenne reelle uniquement (sinon 0).
    Si client_lat/client_lon fournis, calcule et inclut distance_km.
    """
    if providers is not None:
        qs = [p for p in providers if getattr(p, "is_approved", True)]
    else:
        qs = (
            Provider.objects.filter(
                statut=Provider.Status.VALID,
                is_approved=True,
                is_deleted=False,
                is_task_force_b2b=False,
            )
            .select_related("category")
            .defer(*PROVIDER_HEAVY_B64_FIELDS)
        )
    if tier_configs is None:
        from .services.platform_config_service import get_dynamic_tier_configs
        tier_configs = get_dynamic_tier_configs()
    out = []
    colors = ["#244B5A", "#2A3340", "#3A2F43", "#303D2F"]
    for p in qs:
        cat_label = (p.category.nom if p.category_id else None) or (
            p.specialite or "Service"
        )
        spec = _normalize_category_key(cat_label)
        base_price = 0
        dist_km = _provider_distance_km(client_lat, client_lon, p)
        elite = _compute_provider_elite_profile(p, dist_km, tier_configs=tier_configs)
        stars = round(float(elite["average_rating_num"]), 1)
        out.append(
            {
                "title": f"{p.specialite} · {p.nom}",
                "category": spec,
                "category_filter_key": spec,
                "duration": elite["palier_label"],
                "price": int(base_price),
                "rating": stars,
                "rating_count": elite["rating_count"],
                "verified": True,
                "is_certified": elite["is_certified"],
                "palier": elite["palier"],
                "palier_label": elite["palier_label"],
                "premium_tier": elite["premium_tier"],
                "premium_badge": elite["premium_badge"],
                "elite_score": elite["elite_score"],
                "_eff_dist": elite["effective_distance_km"],
                "color": colors[p.id % len(colors)],
                "provider_id": int(p.id),
                "image_url": _safe_photo_url(p.photo_portrait_url or "", request),
                "disponible": p.disponible,
                "distance_km": dist_km,
                "category_nom": (p.category.nom if p.category_id else "") or "",
                "category_icone_slug": (p.category.icone_slug or "").strip()
                if p.category_id
                else "",
                "category_icone_url": _category_icon_url(
                    request, p.category if p.category_id else None
                )
                if p.category_id
                else "",
            }
        )
    out.sort(
        key=lambda item: (
            0 if item.get("disponible") else 1,
            -float(item.get("elite_score") or 0.0),
            float(item.get("_eff_dist") or 9999.0),
            -int(item.get("provider_id") or 0),
        )
    )
    for item in out:
        item.pop("_eff_dist", None)
    return out


def _prestataire_provider_for_user(uid):
    return Provider.objects.filter(user_id=uid).first()


def _prestataire_can_message(prestataire_user_id):
    return Provider.objects.filter(
        user_id=prestataire_user_id,
        statut=Provider.Status.VALID,
    ).exists()


def _msg_dict(request, m):
    img = ""
    if m.image:
        try:
            img = request.build_absolute_uri(m.image.url)
        except Exception:
            img = str(m.image)
    audio_url = ""
    audio_file = getattr(m, "audio", None)
    if audio_file:
        try:
            audio_url = request.build_absolute_uri(audio_file.url)
        except Exception:
            audio_url = str(audio_file)
    kind = getattr(m, "kind", "USER") or "USER"
    payload_json = getattr(m, "payload_json", None)
    if kind == "DEVIS_CARD" and isinstance(payload_json, dict):
        payload_json = dict(payload_json)
        devis_id = payload_json.get("devis_id")
        if devis_id:
            dv = Devis.objects.filter(pk=devis_id).only("statut", "total_ttc").first()
            if dv is not None:
                payload_json["statut"] = dv.statut
                payload_json["total_ttc"] = float(dv.total_ttc)
        if not payload_json.get("reservation_reference") and m.conversation and m.conversation.reservation_id:
            payload_json["reservation_reference"] = m.conversation.reservation.reference
    return {
        "id": int(m.id),
        "body": m.body or "",
        "image_url": img,
        "audio_url": audio_url,
        "audio_duration": int(getattr(m, "audio_duration", 0) or 0),
        "audio_transcript": getattr(m, "audio_transcript", "") or "",
        "sender_id": int(m.sender_id),
        "created_at": m.created_at.isoformat(),
        "reply_to_id": int(m.reply_to_id) if m.reply_to_id else None,
        "lu": bool(getattr(m, "lu", False)),
        "deleted": bool(getattr(m, "deleted", False)),
        # Phase C  :  type de message + données structurées (carte devis,
        # événement système). Permet au chat d'afficher la carte devis figée.
        "kind": kind,
        "payload_json": payload_json,
    }


def _mark_conversation_messages_read(conv: Conversation, reader_uid: int) -> None:
    """Marque comme lus les messages dont le destinataire est reader_uid."""
    Message.objects.filter(conversation=conv).exclude(sender_id=reader_uid).update(
        lu=True
    )


def _conversation_unread_for_user(conv: Conversation, uid: int) -> int:
    return (
        Message.objects.filter(conversation=conv)
        .exclude(sender_id=uid)
        .filter(lu=False)
        .count()
    )


def _unread_messages_total_for_user(uid: int) -> int:
    return (
        Message.objects.filter(
            Q(conversation__client_id=uid) | Q(conversation__prestataire_id=uid),
            lu=False,
        )
        .exclude(sender_id=uid)
        .count()
    )


def _notify_actualite_reach(request) -> None:
    """Affiche un message indiquant la portée réelle du push d'une actualité publiée."""
    try:
        from .fcm_backend import _ensure_firebase_app

        target_ids = UserProfile.objects.filter(
            role__in=(UserProfile.Role.CLIENT, UserProfile.Role.PRESTATAIRE),
            active=True,
        ).values_list("user_id", flat=True)
        nb_devices = (
            DeviceToken.objects.filter(user_id__in=target_ids)
            .values("token")
            .distinct()
            .count()
        )
        if not _ensure_firebase_app():
            messages.warning(
                request,
                "⚠️ Firebase non configuré : aucune notification push ne sera "
                "envoyée (la clé de service Firebase est absente).",
            )
        elif nb_devices == 0:
            messages.warning(
                request,
                "ℹ️ Aucun appareil enregistré pour le moment : personne ne recevra "
                "de notification. Les utilisateurs doivent ouvrir/rouvrir "
                "l'application (version récente) pour enregistrer leur appareil.",
            )
        else:
            messages.success(
                request,
                f"📲 Notification push envoyée à {nb_devices} appareil(s) enregistré(s).",
            )
    except Exception as exc:  # pragma: no cover - retour best-effort
        messages.warning(
            request,
            f"Impossible d'estimer la portée de la notification : {exc}",
        )


def _actualite_to_json(request, a: Actualite, summary: bool = False) -> dict:
    img = ""
    if a.image:
        try:
            img = request.build_absolute_uri(a.image.url)
        except Exception:
            img = ""
    desc = a.description or ""
    out = {
        "id": int(a.pk),
        "titre": a.titre,
        "description": desc
        if not summary
        else ((desc[:240] + "…") if len(desc) > 240 else desc),
        "image_url": img,
        "categorie_tag": a.categorie_tag,
        "icone_key": a.icone_key or "",
        "date_publication": a.date_publication.isoformat(),
        "cible": a.cible,
    }
    return out


def _build_kanban_reservations():
    # Pipeline COMPLET (les 11 statuts du modèle, dans l'ordre logique). Avant,
    # seuls 7 statuts étaient affichés → les réservations « Confirmee »,
    # « En attente », « En cours » ou « Annulee » n'apparaissaient dans AUCUNE
    # colonne, donnant un kanban vide (« rien ne vient »).
    statuses = [
        "En attente",
        "DEMANDE_ENVOYEE",
        "DEVIS_EN_COURS",
        "DEVIS_ENVOYE",
        "DEVIS_ACCEPTE",
        "Confirmee",
        "INTERVENTION_EN_COURS",
        "En cours",
        "En attente client",
        "Terminee",
        "Annulee",
    ]
    kanban = {}
    for s in statuses:
        kanban[s] = list(
            Reservation.objects.filter(statut=s)
            .select_related("client_user", "assigned_provider")
            .order_by("-id")[:20]
        )
    # Filet de sécurité : toute réservation dont le statut n'est PAS prévu
    # ci-dessus est regroupée dans une colonne « Autres »  :  on ne cache
    # jamais une réservation.
    autres = list(
        Reservation.objects.exclude(statut__in=statuses)
        .select_related("client_user", "assigned_provider")
        .order_by("-id")[:20]
    )
    if autres:
        kanban["Autres"] = autres
    return kanban


def _build_kanban_providers():
    statuses_labels = {k: v for k, v in Provider.Status.choices}
    kanban = {}
    for code, label in statuses_labels.items():
        kanban[label] = list(
            Provider.objects.filter(statut=code)[:20]
        )
    return kanban


def _build_kanban_paiements():
    """Colonnes du Kanban Paiements, groupées par état (les 3 états du modèle
    Payment) + une colonne « Autres » filet de sécurité."""
    etats = ["Pending", "Complete", "Litige"]
    kanban = {}
    for e in etats:
        kanban[e] = list(
            Payment.objects.filter(etat=e)
            .select_related("reservation")
            .order_by("-created_at", "-id")[:20]
        )
    autres = list(
        Payment.objects.exclude(etat__in=etats)
        .select_related("reservation")
        .order_by("-created_at", "-id")[:20]
    )
    if autres:
        kanban["Autres"] = autres
    return kanban


def _build_kanban_litiges():
    """Colonnes Kanban Litiges groupées par décision canonique."""
    mapping = [
        ("OPEN", Dispute.Decision.OPEN),
        ("REFUND", Dispute.Decision.REFUND),
        ("RELEASE", Dispute.Decision.RELEASE),
        ("SPLIT", Dispute.Decision.SPLIT),
    ]
    return {
        key: list(Dispute.objects.filter(decision=label).order_by("-id")[:30])
        for key, label in mapping
    }


def _build_kanban_clients():
    """Zones CRM clients groupées par ville."""
    zones = {}
    for c in Client.objects.all().order_by("ville", "-depense", "nom")[:120]:
        ville = (c.ville or "").strip() or "Autres zones"
        zones.setdefault(ville, []).append(c)
    if not zones:
        zones["Abidjan"] = []
    return zones


def _build_kanban_notifications():
    """Boîte split Notifications : Non lues vs Lues."""
    return {
        "Non lues": list(Notification.objects.filter(lu=False).order_by("-created_at")[:50]),
        "Lues": list(Notification.objects.filter(lu=True).order_by("-created_at")[:50]),
    }


def _build_kanban_actualites():
    """Newsroom Actualités : Publiées vs Brouillons."""
    return {
        "Publiées": list(Actualite.objects.filter(publie=True).order_by("-date_publication")[:40]),
        "Brouillons": list(Actualite.objects.filter(publie=False).order_by("-date_publication")[:40]),
    }


def _dashboard_forms_context(request, section):
    """Formulaires CRUD intégrés au dashboard (pas django-admin)."""
    ctx = {}
    if section == "prestataires":
        ctx["provider_view"] = request.GET.get("view", "table")
        ctx["kanban_providers"] = _build_kanban_providers() if ctx["provider_view"] == "kanban" else {}
        eid = request.GET.get("edit_provider")
        if eid and str(eid).isdigit():
            try:
                inst = Provider.objects.get(pk=int(eid))
                ctx["provider_form"] = ProviderForm(instance=inst)
                ctx["edit_provider_id"] = inst.pk
            except Provider.DoesNotExist:
                ctx["provider_form"] = ProviderForm()
        else:
            ctx["provider_form"] = ProviderForm()
    elif section == "clients":
        ctx["client_view"] = request.GET.get("view", "table")
        ctx["kanban_clients"] = _build_kanban_clients() if ctx["client_view"] == "kanban" else {}
        eid = request.GET.get("edit_client")
        if eid and str(eid).isdigit():
            try:
                inst = Client.objects.get(pk=int(eid))
                ctx["client_form"] = ClientForm(instance=inst)
                ctx["edit_client_id"] = inst.pk
            except Client.DoesNotExist:
                ctx["client_form"] = ClientForm()
        else:
            ctx["client_form"] = ClientForm()
    elif section == "reservations":
        eid = request.GET.get("edit_reservation")
        ctx["reservation_form"] = None
        ctx["reservation_view"] = request.GET.get("view", "table")
        if eid and str(eid).isdigit():
            try:
                inst = Reservation.objects.get(pk=int(eid))
                ctx["reservation_form"] = ReservationForm(instance=inst)
                ctx["edit_reservation_id"] = inst.pk
            except Reservation.DoesNotExist:
                pass
        _kb = _build_kanban_reservations() if ctx["reservation_view"] == "kanban" else {}
        ctx["kanban_reservations"] = _kb
        ctx["kanban_total"] = sum(len(v) for v in _kb.values())
    elif section == "kanban":
        ctx["reservation_view"] = "kanban"
        _kb = _build_kanban_reservations()
        ctx["kanban_reservations"] = _kb
        ctx["kanban_total"] = sum(len(v) for v in _kb.values())
    elif section == "litiges":
        ctx["litige_view"] = request.GET.get("view", "table")
        ctx["kanban_litiges"] = _build_kanban_litiges() if ctx["litige_view"] == "kanban" else {}
        eid = request.GET.get("edit_litige")
        if eid and str(eid).isdigit():
            try:
                inst = Dispute.objects.get(pk=int(eid))
                ctx["litige_form"] = DisputeForm(instance=inst)
                ctx["edit_litige_id"] = inst.pk
            except Dispute.DoesNotExist:
                ctx["litige_form"] = DisputeForm()
        else:
            ctx["litige_form"] = DisputeForm()
    elif section == "paiements":
        eid = request.GET.get("edit_paiement")
        if eid and str(eid).isdigit():
            try:
                inst = Payment.objects.get(pk=int(eid))
                ctx["paiement_form"] = PaymentForm(instance=inst)
                ctx["edit_paiement_id"] = inst.pk
            except Payment.DoesNotExist:
                ctx["paiement_form"] = PaymentForm()
        else:
            ctx["paiement_form"] = PaymentForm()
        # Toggle Tableau / Kanban de la section paiements. AVANT : la vue ne
        # définissait ni `paiement_view` ni `kanban_paiements` → cliquer
        # « Kanban » ne faisait rien (le board ne s'affichait jamais).
        ctx["paiement_view"] = request.GET.get("view", "table")
        ctx["kanban_paiements"] = (
            _build_kanban_paiements() if ctx["paiement_view"] == "kanban" else {}
        )
    elif section == "categories":
        ctx["category_icon_slugs"] = CATEGORY_ICON_SLUGS
        eid = request.GET.get("edit_category")
        if eid and str(eid).isdigit():
            try:
                inst = Category.objects.get(pk=int(eid))
                ctx["category_form"] = CategoryForm(instance=inst)
                ctx["edit_category_id"] = inst.pk
            except Category.DoesNotExist:
                ctx["category_form"] = CategoryForm()
        else:
            ctx["category_form"] = CategoryForm()
    elif section == "notifications":
        ctx["notification_view"] = request.GET.get("view", "table")
        ctx["kanban_notifications"] = _build_kanban_notifications() if ctx["notification_view"] == "kanban" else {}
        eid = request.GET.get("edit_notification")
        if eid:
            ctx["edit_notification_id"] = eid
            if str(eid).isdigit():
                try:
                    inst = Notification.objects.get(pk=int(eid))
                    ctx["notification_form"] = NotificationForm(instance=inst)
                except Notification.DoesNotExist:
                    ctx["notification_form"] = NotificationForm()
            else:
                ctx["notification_form"] = NotificationForm()
        else:
            ctx["notification_form"] = NotificationForm()
    elif section == "actualites":
        ctx["actualite_view"] = request.GET.get("view", "table")
        ctx["kanban_actualites"] = _build_kanban_actualites() if ctx["actualite_view"] == "kanban" else {}
        eid = request.GET.get("edit_actualite")
        if eid:
            ctx["edit_actualite_id"] = eid
            if str(eid).isdigit():
                try:
                    inst = Actualite.objects.get(pk=int(eid))
                    ctx["actualite_form"] = ActualiteForm(instance=inst)
                except Actualite.DoesNotExist:
                    ctx["actualite_form"] = ActualiteForm()
            else:
                ctx["actualite_form"] = ActualiteForm()
        else:
            ctx["actualite_form"] = ActualiteForm()
    elif section == "payouts":
        # Retraits prestataires a traiter (en attente d'abord, puis recents) + remboursements clients.
        from django.db.models import Case, When, Value, IntegerField

        po_status = (request.GET.get("pstatus") or "").strip()
        base_qs = WalletTransaction.objects.filter(tx_type="debit")
        ctx["payout_status_filter"] = po_status
        ctx["payout_stats"] = {
            "count": base_qs.count(),
            "pending": base_qs.filter(status="pending").count(),
            "paid": base_qs.filter(status="success").count(),
            "failed": base_qs.filter(status="failed").count(),
            "total_paid": base_qs.filter(status="success").aggregate(
                s=Sum("amount_fcfa"))["s"] or 0,
        }
        po_qs = base_qs.select_related("provider")
        if po_status:
            po_qs = po_qs.filter(status=po_status)
        ctx["payout_withdrawals"] = list(
            po_qs.order_by(
                Case(When(status="pending", then=Value(0)), default=Value(1),
                     output_field=IntegerField()),
                "-created_at",
                "-id",
            )[:100]
        )
        ctx["payout_refunds"] = list(
            Reservation.objects.filter(refund_owed_fcfa__gt=0)
            .exclude(refund_status="paid")
            .order_by("-created_at", "-id")[:100]
        )
    elif section == "finances":
        # Vue financiere complete (commissions, versements, soldes, remboursements).
        ctx["finance"] = _finance_overview()
        ctx["finance_refunds"] = list(
            Reservation.objects.filter(refund_owed_fcfa__gt=0)
            .exclude(refund_status="paid")
            .order_by("-created_at", "-id")[:100]
        )
        # Detail horodate des derniers paiements encaisses (brut / commission / net).
        finance_payments = []
        for p in Payment.objects.select_related("reservation").order_by("-created_at", "-id")[:50]:
            brut = _safe_decimal(p.montant)
            comm = _safe_decimal(p.commission)
            if comm <= 0 and p.reservation_id and getattr(p.reservation, "commission", None):
                comm = _safe_decimal(p.reservation.commission)
            finance_payments.append({
                "reference": p.reference,
                "client": p.client,
                "prestataire": p.prestataire,
                "brut": brut,
                "commission": comm,
                "net": max(_D_ZERO, brut - comm) if "_D_ZERO" in globals() else max(Decimal("0"), brut - comm),
                "type_paiement": p.type_paiement,
                "etat": p.etat,
                "created_at": p.created_at,
            })
        ctx["finance_payments"] = finance_payments
        # Détail horodaté des versements (retraits) prestataires.
        ctx["finance_versements"] = list(
            WalletTransaction.objects.filter(tx_type="debit")
            .select_related("provider")
            .order_by("-created_at", "-id")[:50]
        )
    return ctx


def _finance_overview():
    """Vue financière complète pour l'admin : commissions (revenus BABIFIX),
    versements prestataires, soldes wallet, remboursements + réconciliation."""
    from decimal import Decimal as _D
    from django.db.models import Sum

    Z = _D("0")

    def _wt(**f):
        return WalletTransaction.objects.filter(**f).aggregate(
            s=Sum("amount_fcfa")
        )["s"] or Z

    # ── Versements prestataires (retraits = débits du wallet) ──
    withdrawals_paid = _wt(tx_type="debit", status="success")
    withdrawals_inflight = _wt(tx_type="debit", status="pending")
    alert_withdrawals_failed = WalletTransaction.objects.filter(
        tx_type="debit", status="failed"
    ).count()
    alert_withdrawals_inflight = WalletTransaction.objects.filter(
        tx_type="debit", status="pending"
    ).count()

    # ── Mouvements wallet (crédits/remboursements) ──
    wallet_credits = _wt(tx_type="credit", status="success")
    wallet_refunds = _wt(tx_type="refund", status="success")
    wallet_balances = Provider.objects.aggregate(s=Sum("solde_fcfa"))["s"] or Z
    wallet_expected = wallet_credits + wallet_refunds - withdrawals_paid - withdrawals_inflight
    wallet_ecart = wallet_balances - wallet_expected
    wallet_ok = abs(wallet_ecart) <= _D("1")

    # Commission BABIFIX = revenu reel unifie (PlatformRevenue non rembourse, sinon Payment.commission).
    from .models import PlatformRevenue

    rev_comm = PlatformRevenue.objects.filter(
        source=PlatformRevenue.Source.COMMISSION, refunded_at__isnull=True
    ).aggregate(s=Sum("amount_fcfa"))["s"] or Z
    pay_comm = Payment.objects.filter(etat=Payment.State.COMPLETE).aggregate(
        s=Sum("commission")
    )["s"] or Z
    commission_total = rev_comm if rev_comm > 0 else pay_comm
    completed_payments = Payment.objects.filter(etat="Complete").count()

    # ── Remboursements clients (depuis Reservation) ──
    refunds_owed_qs = Reservation.objects.filter(refund_owed_fcfa__gt=0).exclude(
        refund_status="paid"
    )
    refunds_owed_total = refunds_owed_qs.aggregate(s=Sum("refund_owed_fcfa"))["s"] or Z
    refunds_paid_qs = Reservation.objects.filter(
        refund_status="paid", refund_owed_fcfa__gt=0
    )
    refunds_paid_total = refunds_paid_qs.aggregate(s=Sum("refund_owed_fcfa"))["s"] or Z

    return {
        "revenue_total": commission_total,
        "commission_total": commission_total,
        "commission_count": completed_payments,
        "withdrawals_paid": withdrawals_paid,
        "withdrawals_inflight": withdrawals_inflight,
        "wallet_balances": wallet_balances,
        "wallet_credits": wallet_credits,
        "wallet_refunds": wallet_refunds,
        "wallet_expected": wallet_expected,
        "wallet_ecart": wallet_ecart,
        "wallet_ok": wallet_ok,
        "refunds_owed_total": refunds_owed_total,
        "refunds_owed_count": refunds_owed_qs.count(),
        "refunds_paid_total": refunds_paid_total,
        "refunds_paid_count": refunds_paid_qs.count(),
        "alert_withdrawals_failed": alert_withdrawals_failed,
        "alert_withdrawals_inflight": alert_withdrawals_inflight,
        "alert_refunds_failed": Reservation.objects.filter(refund_status="failed").count(),
        "alert_refunds_manual": Reservation.objects.filter(refund_status="manual").count(),
        "revenue_by_source": [
            {
                "source": "Commissions (Mobile Money)",
                "total": commission_total,
                "count": completed_payments,
            },
        ],
    }


def _dashboard_kpi_payload():
    """KPI pour le tableau de bord (cache 45s invalide par signaux ORM)."""
    from django.core.cache import cache as _kpi_cache

    _cache_key = "babifix:admin:kpi_payload:v1"
    try:
        _cached = _kpi_cache.get(_cache_key)
        if isinstance(_cached, tuple) and len(_cached) == 4:
            return _cached
        if isinstance(_cached, list) and len(_cached) == 4:
            return tuple(_cached)
    except Exception:
        pass

    conv_n = Conversation.objects.count()

    # Réservation « active » = toute réservation NON terminale (toutes les
    # demandes en cours comptent : DEMANDE_ENVOYEE, DEVIS_*, En cours, etc.).
    # L'ancien filtre ["En attente","Confirmee"] ratait les nouvelles demandes
    # (statut par défaut DEMANDE_ENVOYEE) → le compteur restait à 0.
    _TERMINAL = ["Terminee", "Annulee"]
    # Source de vérité = UserProfile (tout compte créé par les apps). Les tables
    # Provider/Client sont secondaires : un prestataire n'a une ligne Provider
    # qu'après le KYC, donc les compter raterait les inscrits récents (→ 0).
    # On prend le maximum entre les deux pour rester juste dans tous les cas.
    profiles_providers = UserProfile.objects.filter(
        role=UserProfile.Role.PRESTATAIRE,
        is_deleted=False,
    ).count()
    profiles_clients = UserProfile.objects.filter(
        role=UserProfile.Role.CLIENT,
        is_deleted=False,
    ).count()
    active_providers_qs = Provider.objects.filter(is_deleted=False)
    total_providers = max(active_providers_qs.count(), profiles_providers)
    pending_providers = active_providers_qs.filter(statut="En attente").count()
    # Inclure aussi les UserProfile prestataire pas encore synchronises dans Provider
    linked_prov_user_ids = active_providers_qs.exclude(user_id=None).values_list("user_id", flat=True)
    unlinked_pending_providers = UserProfile.objects.filter(
        role=UserProfile.Role.PRESTATAIRE,
        is_deleted=False,
    ).exclude(user_id__in=linked_prov_user_ids).count()
    pending_providers += unlinked_pending_providers
    total_reservations = Reservation.objects.count()
    active_reservations = Reservation.objects.exclude(statut__in=_TERMINAL).count()
    done_reservations = Reservation.objects.filter(statut="Terminee").count()
    total_clients = max(Client.objects.count(), profiles_clients)
    payments_count = Payment.objects.count()
    open_disputes = Dispute.objects.filter(decision="En cours").count()

    # warn=True → carte avec indicateur orange « traitement requis » (éléments
    # qui demandent une action admin : prestataires en attente, litiges).
    stats = [
        {"label": "Prestataires (total)", "value": total_providers, "icon": "user", "warn": False},
        {"label": "Prestataires en attente", "value": pending_providers, "icon": "clock", "warn": True},
        {"label": "Clients inscrits", "value": total_clients, "icon": "users", "warn": False},
        {"label": "Réservations (total)", "value": total_reservations, "icon": "calendar", "warn": False},
        {"label": "Réservations actives", "value": active_reservations, "icon": "activity", "warn": False},
        {"label": "Réservations terminées", "value": done_reservations, "icon": "check", "warn": False},
        {"label": "Paiements enregistrés", "value": payments_count, "icon": "card", "warn": False},
        {"label": "Litiges ouverts", "value": open_disputes, "icon": "alert", "warn": True},
        {"label": "Conversations actives", "value": conv_n, "icon": "chat", "warn": False},
    ]
    kpi = {
        "total_providers": total_providers,
        "pending_providers": pending_providers,
        "total_clients": total_clients,
        "total_reservations": total_reservations,
        "active_reservations": active_reservations,
        "done_reservations": done_reservations,
        "open_disputes": open_disputes,
        "payments_count": payments_count,
        "conversations": conv_n,
    }
    # ── Finances & Trésorerie Séquestre (Escrow & GMV réels) ─────────────────
    # Fonds réellement détenus en séquestre : montants versés non encore libérés
    # + cautions de visite payées en cours de mission.
    escrow_qs = (
        Reservation.objects.filter(funds_released_at__isnull=True)
        .filter(Q(montant_verse__gt=0) | Q(caution_payee=True))
        .exclude(statut__in=_TERMINAL)
    )
    escrow_agg = escrow_qs.aggregate(
        verse=Sum("montant_verse"),
        cautions=Sum("caution_montant", filter=Q(caution_payee=True, caution_deduite=False)),
    )
    escrow_total = float(escrow_agg["verse"] or 0) + float(escrow_agg["cautions"] or 0)
    escrow_count = escrow_qs.count()

    # GMV Total Réel (Volume d'affaires brut sur les missions terminées uniquement)
    gmv_qs = Reservation.objects.filter(statut="Terminee")
    gmv_total = float(gmv_qs.aggregate(s=Sum("montant"))["s"] or 0)

    # Commissions réelles encaissées (PlatformRevenue non remboursées), sinon somme paiements complets
    from .models import PlatformRevenue as _PRev
    rev_comm = float(
        _PRev.objects.filter(
            source=_PRev.Source.COMMISSION, refunded_at__isnull=True
        ).aggregate(s=Sum("amount_fcfa"))["s"]
        or 0
    )
    pay_comm = float(
        Payment.objects.filter(etat=Payment.State.COMPLETE).aggregate(s=Sum("commission"))["s"]
        or 0
    )
    commission_total = rev_comm if rev_comm > 0 else pay_comm

    # Take-rate effectif reel (si GMV > 0) ou moyenne ponderee dynamique des paliers actifs
    if gmv_total > 0:
        take_rate_pct = round((commission_total / gmv_total) * 100.0, 1)
    else:
        from .services.platform_config_service import get_dynamic_tier_configs

        std_cfg, prem_cfgs = get_dynamic_tier_configs()
        r_std = float(std_cfg["commission_effective_pct"])
        r_sil = float(prem_cfgs["silver"]["commission_effective_pct"])
        r_gld = float(prem_cfgs["gold"]["commission_effective_pct"])
        total_valid_prov = Provider.objects.filter(statut="Valide", is_deleted=False).count()
        if total_valid_prov > 0:
            gold_n = Provider.objects.filter(
                statut="Valide", is_deleted=False, is_premium=True, premium_tier="gold"
            ).count()
            silver_n = Provider.objects.filter(
                statut="Valide", is_deleted=False, is_premium=True, premium_tier="silver"
            ).count()
            std_n = max(0, total_valid_prov - gold_n - silver_n)
            take_rate_pct = round((std_n * r_std + silver_n * r_sil + gold_n * r_gld) / total_valid_prov, 1)
        else:
            take_rate_pct = r_std

    payouts_total = float(
        WalletTransaction.objects.filter(tx_type="debit", status="success").aggregate(
            s=Sum("amount_fcfa")
        )["s"]
        or max(0.0, gmv_total - commission_total)
    )

    # Répartition réelle des modes de paiement (zéro ratio inventé)
    total_mm = Reservation.objects.filter(payment_type__in=["MOBILE_MONEY", "CARTE"]).count()
    total_cash = Reservation.objects.filter(payment_type="ESPECES").count()

    finance_kpis = {
        "escrow_total": escrow_total,
        "escrow_count": escrow_count,
        "gmv_total": gmv_total,
        "commission_total": commission_total,
        "payouts_total": payouts_total,
        "total_mm": total_mm,
        "total_cash": total_cash,
        "take_rate_pct": take_rate_pct,
    }

    # Répartition réelle par catégorie / corps d'état + intelligence croisée
    all_res_list = list(
        Reservation.objects.select_related("assigned_provider", "assigned_provider__category").only(
            "id",
            "statut",
            "montant",
            "commission",
            "montant_verse",
            "caution_payee",
            "mobile_money_operator",
            "payment_type",
            "address_quartier",
            "address_ville",
            "address_label",
            "title",
            "description_probleme",
            "assigned_provider_id",
            "assigned_provider__category_id",
            "assigned_provider__category__nom",
            "assigned_provider__specialite",
        )
    )
    all_prov_list = list(
        Provider.objects.filter(is_deleted=False)
        .select_related("category")
        .only("id", "statut", "ville", "specialite", "category_id", "category__nom")
    )
    all_cli_list = list(Client.objects.only("id", "ville", "depense"))

    def _norm_city(raw_val: str) -> str:
        raw = (raw_val or "").strip()
        if not raw:
            return "Abidjan (Autre)"
        low = raw.lower()
        canonical = [
            ("cocody", "Cocody"),
            ("riviera", "Cocody · Riviera"),
            ("angre", "Cocody · Angré"),
            ("angré", "Cocody · Angré"),
            ("deux plateaux", "Cocody · 2 Plateaux"),
            ("2 plateaux", "Cocody · 2 Plateaux"),
            ("marcory", "Marcory"),
            ("zone 4", "Marcory · Zone 4"),
            ("yopougon", "Yopougon"),
            ("plateau", "Le Plateau"),
            ("abobo", "Abobo"),
            ("treichville", "Treichville"),
            ("koumassi", "Koumassi"),
            ("port-bouet", "Port-Bouët"),
            ("port-bouët", "Port-Bouët"),
            ("port bouet", "Port-Bouët"),
            ("adjame", "Adjamé"),
            ("adjamé", "Adjamé"),
            ("bingerville", "Bingerville"),
            ("bassam", "Grand-Bassam"),
            ("anyama", "Anyama"),
            ("songon", "Songon"),
            ("bouake", "Bouaké"),
            ("bouaké", "Bouaké"),
            ("yamoussoukro", "Yamoussoukro"),
            ("san-pedro", "San-Pédro"),
            ("san pedro", "San-Pédro"),
        ]
        for needle, label in canonical:
            if needle in low:
                return label
        cleaned = raw.replace("Abidjan -", "").replace("Abidjan,", "").strip(" -·,")
        return cleaned[:28] if cleaned else "Abidjan"

    active_cats = list(Category.objects.filter(actif=True).order_by("ordre_affichage", "nom"))
    cat_intel = []
    for c in active_cats:
        c_low = (c.nom or "").lower()
        matched_res = [
            r
            for r in all_res_list
            if (r.assigned_provider and r.assigned_provider.category_id == c.id)
            or (c_low and c_low in (r.title or "").lower())
            or (c_low and c_low in (r.description_probleme or "").lower())
        ]
        m_cnt = len(matched_res)
        done_cnt = sum(
            1 for r in matched_res if (r.statut or "") in ("Terminee", "DONE", "Confirmee")
        )
        dep_sum = sum(float(r.montant or 0) for r in matched_res)
        comm_sum = sum(float(r.commission or 0) for r in matched_res)
        prov_cnt = sum(
            1
            for p in all_prov_list
            if p.category_id == c.id or (c_low and c_low in (p.specialite or "").lower())
        )
        by_city_map = {}
        for r in matched_res:
            cname = _norm_city(
                getattr(r, "address_quartier", "")
                or getattr(r, "address_ville", "")
                or getattr(r, "address_label", "")
            )
            bucket = by_city_map.setdefault(cname, {"missions": 0, "depenses": 0.0})
            bucket["missions"] += 1
            bucket["depenses"] += float(r.montant or 0)
        cat_intel.append(
            {
                "id": c.id,
                "nom": c.nom,
                "slug": getattr(c, "icone_slug", "") or getattr(c, "slug", ""),
                "missions": m_cnt,
                "completed": done_cnt,
                "depenses_fcfa": round(dep_sum),
                "commission_fcfa": round(comm_sum),
                "panier_moyen": round(dep_sum / m_cnt) if m_cnt > 0 else 0,
                "artisans": prov_cnt,
                "conversion_pct": round((done_cnt / m_cnt) * 100, 1) if m_cnt > 0 else 0.0,
                "by_city": by_city_map,
            }
        )

    cat_intel.sort(key=lambda x: (-x["missions"], -x["depenses_fcfa"], -x["artisans"], x["nom"]))
    top_cats = cat_intel[:8]
    cat_names = [x["nom"] for x in top_cats]
    cat_counts = [x["missions"] for x in top_cats]
    cat_depenses = [x["depenses_fcfa"] for x in top_cats]
    cat_artisans = [x["artisans"] for x in top_cats]

    # Intelligence géographique par Ville / Commune d'Abidjan
    city_buckets = {}
    for r in all_res_list:
        cname = _norm_city(
            getattr(r, "address_quartier", "")
            or getattr(r, "address_ville", "")
            or getattr(r, "address_label", "")
        )
        b = city_buckets.setdefault(
            cname,
            {
                "city": cname,
                "missions": 0,
                "depenses_fcfa": 0.0,
                "commissions_fcfa": 0.0,
                "artisans": 0,
                "clients": 0,
                "cat_counts": {},
            },
        )
        b["missions"] += 1
        b["depenses_fcfa"] += float(r.montant or 0)
        b["commissions_fcfa"] += float(r.commission or 0)
        cat_label = (
            r.assigned_provider.category.nom
            if (r.assigned_provider and r.assigned_provider.category)
            else (getattr(r.assigned_provider, "specialite", "") or "Général")
        )
        if cat_label:
            b["cat_counts"][cat_label] = b["cat_counts"].get(cat_label, 0) + 1

    for p in all_prov_list:
        cname = _norm_city(getattr(p, "ville", ""))
        b = city_buckets.setdefault(
            cname,
            {
                "city": cname,
                "missions": 0,
                "depenses_fcfa": 0.0,
                "commissions_fcfa": 0.0,
                "artisans": 0,
                "clients": 0,
                "cat_counts": {},
            },
        )
        b["artisans"] += 1
        spec_label = (p.category.nom if p.category else (p.specialite or "")).strip()
        if spec_label and b["missions"] == 0:
            b["cat_counts"][spec_label] = b["cat_counts"].get(spec_label, 0) + 1

    for cl in all_cli_list:
        cname = _norm_city(getattr(cl, "ville", ""))
        b = city_buckets.setdefault(
            cname,
            {
                "city": cname,
                "missions": 0,
                "depenses_fcfa": 0.0,
                "commissions_fcfa": 0.0,
                "artisans": 0,
                "clients": 0,
                "cat_counts": {},
            },
        )
        b["clients"] += 1
        if b["depenses_fcfa"] == 0 and float(getattr(cl, "depense", 0) or 0) > 0:
            b["depenses_fcfa"] += float(cl.depense or 0)

    total_city_weight = max(
        1,
        sum(v["missions"] * 3 + v["artisans"] + v["clients"] for v in city_buckets.values()),
    )
    cities_intel = []
    for cname, b in city_buckets.items():
        top_cat = "Multi-services"
        if b["cat_counts"]:
            top_cat = max(b["cat_counts"].items(), key=lambda kv: kv[1])[0]
        weight = b["missions"] * 3 + b["artisans"] + b["clients"]
        cities_intel.append(
            {
                "city": cname,
                "missions": b["missions"],
                "depenses_fcfa": round(b["depenses_fcfa"]),
                "commissions_fcfa": round(b["commissions_fcfa"]),
                "artisans": b["artisans"],
                "clients": b["clients"],
                "panier_moyen": round(b["depenses_fcfa"] / b["missions"]) if b["missions"] > 0 else 0,
                "share_pct": round((weight / total_city_weight) * 100, 1),
                "top_category": top_cat,
                "cat_counts": b["cat_counts"],
            }
        )
    cities_intel.sort(
        key=lambda x: (-x["depenses_fcfa"], -x["missions"], -x["artisans"], -x["clients"], x["city"])
    )
    top_cities = cities_intel[:8]

    # Répartition par opérateur Mobile Money & Espèces
    op_labels = ["Wave", "Orange Money", "MTN MoMo", "Moov Money", "Espèces"]
    op_keys = ["WAVE", "ORANGE_MONEY", "MTN_MOMO", "MOOV", "ESPECES"]
    op_counts = []
    op_volumes = []
    for k in op_keys:
        if k == "ESPECES":
            qs_op = [r for r in all_res_list if r.payment_type == "ESPECES"]
        else:
            qs_op = [r for r in all_res_list if getattr(r, "mobile_money_operator", "") == k]
        op_counts.append(len(qs_op))
        op_volumes.append(round(sum(float(r.montant or 0) for r in qs_op)))

    # Entonnoir opérationnel réel
    devis_res_ids = set(Devis.objects.exclude(statut="BROUILLON").values_list("reservation_id", flat=True))
    escrow_or_paid_cnt = sum(
        1
        for r in all_res_list
        if float(r.montant_verse or 0) > 0 or r.caution_payee or r.statut in ("Terminee", "DONE")
    )
    ratings_cnt = Rating.objects.count()
    funnel_data = {
        "labels": [
            "Demandes créées",
            "Devis proposés",
            "Séquestre / Paiement",
            "Missions terminées",
            "Avis certifiés",
        ],
        "counts": [
            len(all_res_list),
            len(devis_res_ids),
            escrow_or_paid_cnt,
            done_reservations,
            ratings_cnt,
        ],
    }

    # Radar de performance opérationnelle (0-100)
    valid_prov_cnt = sum(1 for p in all_prov_list if p.statut == "Valide")
    cov_score = round((valid_prov_cnt / max(1, len(all_prov_list))) * 100)
    escrow_ratio = round((total_mm / max(1, total_mm + total_cash)) * 100)
    comp_score = round((done_reservations / max(1, total_reservations)) * 100)
    avg_note_global = float(Rating.objects.aggregate(a=Avg("note"))["a"] or 4.6)
    sat_score = round(min(100.0, (avg_note_global / 5.0) * 100))
    no_dispute_score = round(max(0.0, 100.0 - (open_disputes / max(1, total_reservations)) * 100.0))
    devis_cov_score = round(min(100.0, (len(devis_res_ids) / max(1, total_reservations)) * 100.0))

    radar_data = {
        "labels": [
            "Artisans Validés",
            "Part Séquestre MM",
            "Taux Complétion",
            "Satisfaction Client",
            "Couverture Devis",
            "Maîtrise Litiges",
        ],
        "scores": [cov_score, escrow_ratio, comp_score, sat_score, devis_cov_score, no_dispute_score],
    }

    # Activite reelle sur 7 jours et 30 jours en 2 requetes SQL agregees (au lieu de 111)
    from datetime import timedelta
    from django.db.models.functions import TruncDate

    today = timezone.localdate() if hasattr(timezone, "localdate") else timezone.now().date()
    start_30 = today - timedelta(days=29)

    res_by_day = {
        row["day"]: row
        for row in Reservation.objects.filter(created_at__date__gte=start_30)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(cnt=Count("id"), vol=Sum("montant"), comm=Sum("commission"))
    }
    pay_by_day = {
        row["day"]: row["cnt"]
        for row in Payment.objects.filter(created_at__date__gte=start_30)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(cnt=Count("id"))
    }

    def _build_timeline(num_days: int):
        lbls, r_arr, p_arr, g_arr, c_arr = [], [], [], [], []
        for i in range(num_days - 1, -1, -1):
            d = today - timedelta(days=i)
            lbls.append(d.strftime("%d/%m") if num_days > 10 else d.strftime("%a %d"))
            r_row = res_by_day.get(d)
            r_arr.append(int(r_row["cnt"]) if r_row else 0)
            p_arr.append(int(pay_by_day.get(d, 0) or 0))
            g_arr.append(float(r_row["vol"] or 0) if r_row else 0.0)
            c_arr.append(float(r_row["comm"] or 0) if r_row else 0.0)
        return {
            "labels": lbls,
            "reservations": r_arr,
            "payments": p_arr,
            "gmv": g_arr,
            "commissions": c_arr,
        }

    act_7d = _build_timeline(7)
    act_30d = _build_timeline(30)

    kpi_chart = {
        "labels": [
            "Prestataires",
            "Clients",
            "Reservations actives",
            "Terminees",
            "Paiements",
            "Litiges",
        ],
        "data": [
            total_providers,
            total_clients,
            active_reservations,
            done_reservations,
            payments_count,
            open_disputes,
        ],
        "activity_7d": act_7d,
        "activity_30d": act_30d,
        "payment_split": {
            "labels": ["Sequestre Mobile Money (Garanti)", "Especes sur place"],
            "data": [total_mm, total_cash],
        },
        "operators_split": {
            "labels": op_labels,
            "counts": op_counts,
            "volumes": op_volumes,
        },
        "categories_split": {
            "labels": cat_names,
            "data": cat_counts,
            "depenses": cat_depenses,
            "artisans": cat_artisans,
        },
        "categories_intelligence": top_cats,
        "cities_intelligence": top_cities,
        "funnel": funnel_data,
        "radar": radar_data,
        "summary": {
            "top_city": top_cities[0]["city"] if top_cities else "Abidjan",
            "top_city_depenses": top_cities[0]["depenses_fcfa"] if top_cities else 0,
            "top_city_missions": top_cities[0]["missions"] if top_cities else 0,
            "top_category": top_cats[0]["nom"] if top_cats else "Multi-services",
            "top_category_missions": top_cats[0]["missions"] if top_cats else 0,
            "top_category_depenses": top_cats[0]["depenses_fcfa"] if top_cats else 0,
            "panier_moyen_global": round(
                sum(float(r.montant or 0) for r in all_res_list) / max(1, len(all_res_list))
            )
            if all_res_list
            else 0,
        },
    }
    _out = (stats, kpi, kpi_chart, finance_kpis)
    try:
        from django.core.cache import cache as _kpi_cache

        _kpi_cache.set(_cache_key, _out, 45)
    except Exception:
        pass
    return _out


def _sync_missing_clients():
    """Crée les enregistrements Client manquants pour les UserProfile de rôle CLIENT.
    Appelé à chaque chargement de la liste clients pour rattraper les inscriptions passées.
    """
    existing_emails = set(Client.objects.values_list("email", flat=True))
    profiles = UserProfile.objects.filter(role=UserProfile.Role.CLIENT).select_related(
        "user"
    )
    to_create = []
    for profile in profiles:
        user = profile.user
        client_email = user.email or f"{user.username}"
        if client_email not in existing_emails:
            nb_res = Reservation.objects.filter(client_user=user).count()
            total_fcfa = (
                Reservation.objects.filter(
                    client_user=user, statut=Reservation.Status.DONE
                ).aggregate(t=Sum("montant"))["t"]
                or 0
            )
            to_create.append(
                Client(
                    nom=user.username,
                    email=client_email,
                    ville=profile.country_code or "",
                    reservations=nb_res,
                    depense=total_fcfa,
                )
            )
            existing_emails.add(client_email)  # éviter les doublons intra-batch
    if to_create:
        Client.objects.bulk_create(to_create, ignore_conflicts=True)


def _sync_missing_providers():
    """Crée une ligne Provider minimale pour chaque UserProfile prestataire qui
    n'en a pas encore (inscrit mais KYC non commencé).

    Statut « En attente » → le prestataire reste invisible aux clients (seuls les
    « Valide » s'affichent), mais il apparaît dans l'admin et est compté
    correctement. Le KYC mettra ensuite à jour cette même ligne (pas de doublon).
    """
    existing_user_ids = set(
        Provider.objects.exclude(user_id=None).values_list("user_id", flat=True)
    )
    profiles = UserProfile.objects.filter(
        role=UserProfile.Role.PRESTATAIRE
    ).select_related("user")
    to_create = []
    for profile in profiles:
        if not profile.user_id or profile.user_id in existing_user_ids:
            continue
        user = profile.user
        to_create.append(
            Provider(
                user=user,
                nom=user.username,
                specialite="",
                ville=profile.country_code or "",
                statut=Provider.Status.PENDING,
            )
        )
        existing_user_ids.add(profile.user_id)
    if to_create:
        Provider.objects.bulk_create(to_create, ignore_conflicts=True)


def _filter_lists_for_section(section, search_q):
    """
    Filtre les listes selon la section courante et le paramètre GET q=.
    Ne charge que le QuerySet reellement utilise par la section active.
    """
    q = (search_q or "").strip()
    if section in ("dashboard", "prestataires", "clients"):
        from django.core.cache import cache as _sync_cache

        if not _sync_cache.get("babifix:sync_missing_done:v1"):
            _sync_missing_providers()
            _sync_missing_clients()
            _sync_cache.set("babifix:sync_missing_done:v1", True, 300)

    from django.db.models import Case, When, Value, IntegerField

    providers = Provider.objects.none()
    reservations = Reservation.objects.none()
    litiges = Dispute.objects.none()
    clients = Client.objects.none()
    paiements = Payment.objects.none()
    categories = Category.objects.none()
    notifications = Notification.objects.none()

    if section in ("dashboard", "prestataires"):
        providers = (
            Provider.objects.filter(is_deleted=False)
            .select_related("user", "category")
            .defer(*PROVIDER_HEAVY_B64_FIELDS)
            .order_by(
                Case(
                    When(statut="En attente", then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                ),
                "-id",
            )
        )
    if section in ("dashboard", "reservations"):
        reservations = Reservation.objects.select_related(
            "client_user", "assigned_provider", "assigned_provider__category"
        ).order_by("-created_at", "-id")
    if section in ("dashboard", "litiges"):
        litiges = Dispute.objects.order_by("-id")
    if section == "clients":
        clients = Client.objects.order_by("-id")
    if section in ("dashboard", "paiements"):
        paiements = Payment.objects.select_related("reservation").order_by("-created_at", "-id")
    if section == "categories":
        categories = Category.objects.all()
    if section == "notifications":
        notifications = Notification.objects.all()[:20]

    if not q:
        if section == "dashboard":
            providers = providers[:8]
            reservations = reservations[:8]
            litiges = litiges[:8]
            paiements = paiements[:8]
        return (
            providers,
            reservations,
            litiges,
            clients,
            paiements,
            categories,
            notifications,
        )

    if section == "dashboard":
        providers = providers.filter(
            Q(nom__icontains=q)
            | Q(specialite__icontains=q)
            | Q(ville__icontains=q)
            | Q(bio__icontains=q)
        )
        paiements = paiements.filter(
            Q(reference__icontains=q)
            | Q(client__icontains=q)
            | Q(prestataire__icontains=q)
            | Q(montant__icontains=q)
        )
    elif section == "prestataires":
        providers = providers.filter(
            Q(nom__icontains=q)
            | Q(specialite__icontains=q)
            | Q(ville__icontains=q)
            | Q(bio__icontains=q)
        )
    elif section == "reservations":
        reservations = reservations.filter(
            Q(reference__icontains=q)
            | Q(client__icontains=q)
            | Q(prestataire__icontains=q)
            | Q(title__icontains=q)
            | Q(montant__icontains=q)
            | Q(statut__icontains=q)
        )
    elif section == "litiges":
        litiges = litiges.filter(
            Q(reference__icontains=q)
            | Q(motif__icontains=q)
            | Q(client__icontains=q)
            | Q(prestataire__icontains=q)
            | Q(decision__icontains=q)
            | Q(priorite__icontains=q)
        )
    elif section == "clients":
        clients = clients.filter(
            Q(nom__icontains=q) | Q(email__icontains=q) | Q(ville__icontains=q)
        )
    elif section == "paiements":
        paiements = paiements.filter(
            Q(reference__icontains=q)
            | Q(client__icontains=q)
            | Q(prestataire__icontains=q)
            | Q(montant__icontains=q)
            | Q(commission__icontains=q)
            | Q(etat__icontains=q)
        )
    elif section == "categories":
        categories = categories.filter(
            Q(nom__icontains=q) | Q(description__icontains=q)
        )
    elif section == "notifications":
        notifications = Notification.objects.filter(
            Q(title__icontains=q) | Q(time__icontains=q)
        )[:20]

    return (
        providers,
        reservations,
        litiges,
        clients,
        paiements,
        categories,
        notifications,
    )


def _csv_safe_cell(val) -> str:
    """Prévient CSV/Formula Injection (=, +, -, @, tab, CR) dans Excel/LibreOffice."""
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@login_required(login_url="/admin/login/")
@require_GET
def export_dashboard_csv(request, kind):
    """Export CSV (UTF-8 avec BOM pour Excel)  :  listes filtrées possibles via q=."""
    if not (request.user.is_staff or request.user.is_superuser):
        return render(request, "403.html", status=403)
    allowed = {
        "reservations",
        "payments",
        "providers",
        "clients",
        "litiges",
        "categories",
    }
    if kind not in allowed:
        return HttpResponse("Type d’export inconnu", status=404)

    _bootstrap_data()
    search_q = request.GET.get("q", "").strip()
    kind_section = {
        "reservations": "reservations",
        "payments": "paiements",
        "providers": "prestataires",
        "clients": "clients",
        "litiges": "litiges",
        "categories": "categories",
    }
    providers, reservations, litiges, clients, paiements, categories, _notifications = (
        _filter_lists_for_section(
            kind_section[kind],
            search_q,
        )
    )

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="babifix_{kind}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")

    def _row(vals):
        writer.writerow([_csv_safe_cell(v) for v in vals])

    if kind == "reservations":
        writer.writerow(
            [
                "reference",
                "client",
                "prestataire",
                "montant",
                "statut",
                "paiement",
                "operateur_mm",
                "flux_especes",
            ]
        )
        for r in reservations.order_by("-id"):
            op = (
                r.get_mobile_money_operator_display()
                if r.payment_type == Reservation.PaymentType.MOBILE_MONEY
                else ""
            )
            _row(
                [
                    r.reference,
                    r.client,
                    r.prestataire,
                    r.montant,
                    r.statut,
                    r.get_payment_type_display(),
                    op,
                    r.get_cash_flow_status_display()
                    if r.payment_type == Reservation.PaymentType.ESPECES
                    else "",
                ]
            )
    elif kind == "payments":
        writer.writerow(
            [
                "reference",
                "client",
                "prestataire",
                "montant",
                "commission",
                "etat",
                "type_paiement",
            ]
        )
        for p in paiements.order_by("-created_at", "-id"):
            _row(
                [
                    p.reference,
                    p.client,
                    p.prestataire,
                    p.montant,
                    p.commission,
                    p.etat,
                    p.get_type_paiement_display(),
                ]
            )
    elif kind == "providers":
        writer.writerow(
            ["nom", "specialite", "ville", "statut", "tarif_horaire", "disponible"]
        )
        for p in providers.order_by("nom"):
            _row(
                [
                    p.nom,
                    p.specialite,
                    p.ville,
                    p.statut,
                    str(p.tarif_horaire) if p.tarif_horaire is not None else "",
                    "oui" if p.disponible else "non",
                ]
            )
    elif kind == "clients":
        writer.writerow(["nom", "email", "ville", "reservations", "depense"])
        for c in clients.order_by("nom"):
            _row([c.nom, c.email, c.ville, c.reservations, c.depense])
    elif kind == "litiges":
        writer.writerow(
            ["reference", "motif", "client", "prestataire", "priorite", "decision"]
        )
        for l in litiges.order_by("-id"):
            _row(
                [l.reference, l.motif, l.client, l.prestataire, l.priorite, l.decision]
            )
    elif kind == "categories":
        writer.writerow(["nom", "description", "services", "reservations", "actif"])
        for c in categories.order_by("ordre_affichage", "nom"):
            _row(
                [
                    c.nom,
                    c.description,
                    c.services,
                    c.reservations,
                    "oui" if c.actif else "non",
                ]
            )

    return response


@csrf_exempt
@require_api_auth(["admin"])
def api_admin_bulk_action(request):
    """Actions en masse sur les prestataires (approve, refuse, suspend)."""
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    action = str(payload.get("action", "")).strip().lower()
    ids = payload.get("ids", [])
    if not ids or not isinstance(ids, list):
        return JsonResponse({"error": "ids_required"}, status=400)

    try:
        ids = [int(i) for i in ids]
    except (ValueError, TypeError):
        return JsonResponse({"error": "invalid_ids"}, status=400)

    providers = Provider.objects.filter(id__in=ids)
    count = 0

    if action == "approve":
        from .kyc_engine import can_approve_provider_for_regime
        approved_ids = []
        blocked = []
        force_without_kyc = bool(payload.get("force_without_kyc") is True)
        for p in providers:
            ok_reg, err_reg = can_approve_provider_for_regime(p, force_without_kyc=force_without_kyc)
            if not ok_reg:
                blocked.append({"id": p.id, "nom": p.nom, "detail": err_reg})
                continue
            approved_ids.append(p.id)
        if blocked and not approved_ids:
            return JsonResponse(
                {"error": "kyc_regime_incomplete", "blocked": blocked, "detail": blocked[0]["detail"]},
                status=400,
            )
        qs_ok = Provider.objects.filter(id__in=approved_ids)
        qs_ok.update(statut=Provider.Status.VALID, is_approved=True, refusal_reason="")
        user_ids = list(qs_ok.exclude(user_id__isnull=True).values_list("user_id", flat=True))
        if user_ids:
            User.objects.filter(id__in=user_ids).update(is_active=True)
        count = qs_ok.count()
        for p in qs_ok:
            AdminAuditLog.objects.create(
                admin_user=request.user if request.user.is_authenticated else None,
                action=AdminAuditLog.ActionType.PROVIDER_ACCEPTED,
                target_type="Provider",
                target_id=p.id,
                target_label=p.nom,
                details={"bulk": True},
            )
    elif action == "refuse":
        reason = str(payload.get("reason", "") or "")[:500]
        providers.update(statut=Provider.Status.REFUSED, is_approved=False, refusal_reason=reason)
        count = providers.count()
        for p in providers:
            AdminAuditLog.objects.create(
                admin_user=request.user if request.user.is_authenticated else None,
                action=AdminAuditLog.ActionType.PROVIDER_REFUSED,
                target_type="Provider",
                target_id=p.id,
                target_label=p.nom,
                details={"bulk": True, "reason": reason},
            )
    elif action == "suspend":
        providers.update(statut=Provider.Status.SUSPENDED, is_approved=False)
        count = providers.count()
        for p in providers:
            AdminAuditLog.objects.create(
                admin_user=request.user if request.user.is_authenticated else None,
                action=AdminAuditLog.ActionType.PROVIDER_SUSPENDED,
                target_type="Provider",
                target_id=p.id,
                target_label=p.nom,
                details={"bulk": True},
            )
    else:
        return JsonResponse({"error": "invalid_action"}, status=400)

    return JsonResponse({"ok": True, "action": action, "count": count})



@require_http_methods(["GET"])
@login_required(login_url="/admin/login/")
def export_dashboard_pdf(request, kind):
    """Exporte les données en PDF (rapport administrateur uniquement)."""
    if not (request.user.is_staff or request.user.is_superuser):
        return render(request, "403.html", status=403)
    allowed = {"reservations", "providers", "payments", "clients"}
    if kind not in allowed:
        return HttpResponse("Type d'export inconnu", status=404)

    import html as _html
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    from io import BytesIO
    from django.http import HttpResponse

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    styles = getSampleStyleSheet()
    elements = []

    title = f"Rapport BABIFIX - {_html.escape(kind.capitalize())}"
    elements.append(Paragraph(title, styles["Title"]))
    elements.append(Spacer(1, 12))

    # Get data based on kind
    if kind == "reservations":
        from .models import Reservation
        qs = Reservation.objects.all().order_by("-pk")[:200]
        data = [["Reference", "Client", "Prestataire", "Montant", "Statut"]]
        for r in qs:
            data.append([str(r.reference), str(r.client)[:20], str(r.prestataire)[:20], str(r.montant), str(r.statut)])
    elif kind == "providers":
        from .models import Provider
        qs = Provider.objects.all().order_by("-pk")[:200]
        data = [["Nom", "Specialite", "Ville", "Statut", "Tarif"]]
        for p in qs:
            data.append([str(p.nom)[:20], str(p.specialite)[:20], str(p.ville)[:15], str(p.statut), str(p.tarif_horaire)])
    elif kind == "payments":
        from .models import Payment
        qs = Payment.objects.all().order_by("-created_at", "-id")[:200]
        data = [["Reference", "Client", "Montant", "Etat", "Date"]]
        for p in qs:
            data.append([str(p.reference)[:15], str(p.client)[:20], str(p.montant), str(p.etat), str(p.created_at)[:10] if p.created_at else ""])
    elif kind == "clients":
        from .models import Client
        qs = Client.objects.all().order_by("-pk")[:200]
        data = [["Nom", "Email", "Ville", "Reservations", "Depense"]]
        for c in qs:
            data.append([str(c.nom)[:20], str(c.email)[:25], str(c.ville)[:15], str(c.reservations), str(c.depense)])
    else:
        data = [["Aucune donnee"]]

    table = Table(data)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0B1B34")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 10),
        ("FONTSIZE", (0, 1), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F6F8FC")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(table)

    doc.build(elements)
    buf.seek(0)
    response = HttpResponse(buf.read(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="babifix_{kind}.pdf"'
    return response


@login_required(login_url="/admin/login/")
def dashboard(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return render(request, "403.html", status=403)
    section = request.GET.get("section", "dashboard")
    allowed_sections = {
        "dashboard",
        "kpis",
        "prestataires",
        "reservations",
        "kanban",
        "litiges",
        "clients",
        "paiements",
        "categories",
        "catalogue",
        "finances",
        "payouts",
        "ecosysteme",
        "notifications",
        "actualites",
        "parametres",
        "audit",
        "observability",
    }
    if section not in allowed_sections:
        section = "dashboard"

    _bootstrap_data()
    settings_obj = SystemSetting.objects.get(pk=1)

    if request.method == "POST":
        action = request.POST.get("action")
        # Audit log centralise : toute action admin est tracee avec IP
        if action and action not in ("", None, "provider_status", "provider_refuse"):
            log_admin_action(
                request,
                action=AdminAuditLog.ActionType.OTHER,
                target_type="Dashboard",
                target_label=f"action={action}",
                extra={"action": action, "post_keys": list(request.POST.keys())},
            )
        if action in ("provider_status", "approve"):
            try:
                provider_id = int(request.POST.get("provider_id") or "0")
            except ValueError:
                provider_id = 0
            next_status = Provider.Status.VALID if action == "approve" else request.POST.get("next_status", "")
            force_no_kyc = request.POST.get("force_without_kyc") == "1"
            provider = Provider.objects.filter(id=provider_id).first()
            if provider and next_status:
                has_kyc = any(
                    bool((getattr(provider, attr, "") or "").strip())
                    for attr in (
                        "cni_recto_url",
                        "kyc_cni_recto_url",
                        "cni_url",
                        "selfie_url",
                        "kyc_selfie_url",
                    )
                ) or getattr(provider, "kyc_status", "") in ("pending", "under_review", "approved")
                from .kyc_engine import can_approve_provider_for_regime
                ok_regime, err_regime = (
                    can_approve_provider_for_regime(provider, force_without_kyc=force_no_kyc)
                    if next_status == Provider.Status.VALID
                    else (True, "")
                )
                if next_status == Provider.Status.VALID and not ok_regime:
                    messages.warning(
                        request,
                        f"Validation differee pour {provider.nom} : {err_regime}",
                    )
                    if provider.user_id:
                        Notification.objects.create(
                            user_id=provider.user_id,
                            title="Pieces KYC requises pour finaliser votre dossier",
                            body=err_regime[:250],
                            notif_type=Notification.NotifType.VALIDATION,
                            reference=f"KYC-REQ-{provider.id}",
                        )
                    section = "prestataires"
                else:
                    prev_status = provider.statut
                    provider.statut = next_status
                    update_fields = ["statut"]
                    if next_status == Provider.Status.VALID:
                        provider.refusal_reason = ""
                        provider.is_approved = True
                        update_fields += ["refusal_reason", "is_approved"]
                        if has_kyc and provider.kyc_status in ("pending", "under_review"):
                            provider.kyc_status = "approved"
                            provider.kyc_reviewed_at = timezone.now()
                            provider.kyc_reviewed_by = request.user
                            update_fields += ["kyc_status", "kyc_reviewed_at", "kyc_reviewed_by"]
                        # Activation hybride directe sans blocage Email OTP
                        if provider.user_id:
                            User.objects.filter(pk=provider.user_id).update(is_active=True)
                    elif next_status in (Provider.Status.REFUSED, Provider.Status.SUSPENDED):
                        provider.is_approved = False
                        update_fields.append("is_approved")
                    provider.save(update_fields=update_fields)
                    Notification.objects.create(
                        title=f"Statut prestataire mis a jour: {provider.nom} ({next_status})"
                    )
                    log_admin_action(
                        request,
                        action=(
                            AdminAuditLog.ActionType.PROVIDER_ACCEPTED
                            if next_status == Provider.Status.VALID
                            else AdminAuditLog.ActionType.PROVIDER_SUSPENDED
                        ),
                        target_type="Provider",
                        target_id=provider.id,
                        target_label=provider.nom,
                        before={"statut": prev_status},
                        after={"statut": next_status},
                        extra={"next_status": next_status},
                    )
                    messages.success(request, f"Prestataire {provider.nom} mis a jour ({next_status}).")
                    section = "prestataires"
        elif action == "provider_request_kyc":
            try:
                provider_id = int(request.POST.get("provider_id") or "0")
            except ValueError:
                provider_id = 0
            provider = Provider.objects.filter(id=provider_id).first()
            if provider and provider.user_id:
                Notification.objects.create(
                    user_id=provider.user_id,
                    title="Completez vos pieces d'identite (KYC)",
                    body="Ajoutez votre CNI recto/verso et votre selfie dans BABIFIX PRO pour debloquer votre compte.",
                    notif_type=Notification.NotifType.VALIDATION,
                    reference=f"KYC-REQ-{provider.id}",
                )
                messages.success(request, f"Rappel de depot KYC envoye a {provider.nom}.")
            section = "prestataires"
        elif action in ("provider_refuse", "reject"):
            try:
                provider_id = int(request.POST.get("provider_id") or "0")
            except ValueError:
                provider_id = 0
            reason = (
                request.POST.get("reason")
                or request.POST.get("refusal_reason")
                or ""
            ).strip()[:2000]
            provider = Provider.objects.filter(id=provider_id).first()
            if provider:
                prev_status = provider.statut
                provider.statut = Provider.Status.REFUSED
                provider.is_approved = False
                provider.refusal_reason = reason
                provider.save(update_fields=["statut", "is_approved", "refusal_reason"])
                Notification.objects.create(title=f"Prestataire refuse: {provider.nom}")
                log_admin_action(
                    request,
                    action=AdminAuditLog.ActionType.PROVIDER_REFUSED,
                    target_type="Provider",
                    target_id=provider.id,
                    target_label=provider.nom,
                    before={"statut": prev_status},
                    after={"statut": Provider.Status.REFUSED, "refusal_reason": reason},
                    extra={"reason": reason},
                )
                messages.warning(request, f"Dossier de {provider.nom} refuse.")
            section = "prestataires"
        elif action == "provider_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = Provider.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            form = ProviderForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Prestataire enregistré.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "provider_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Provider.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Prestataire supprimé.")
        elif action == "client_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = Client.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            form = ClientForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Client enregistré.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "client_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Client.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Client supprimé.")
        elif action == "reservation_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = (
                Reservation.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            )
            form = ReservationForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Réservation enregistrée.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "reservation_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Reservation.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Réservation supprimée.")
        elif action == "litige_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = Dispute.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            form = DisputeForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Litige enregistré.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "litige_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Dispute.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Litige supprimé.")
        elif action == "litige_decision":
            litige_id = request.POST.get("litige_id", "")
            decision = request.POST.get("decision", "")
            dispute = Dispute.objects.filter(reference=litige_id).first()
            if dispute:
                # L'UI envoie les codes anglais (REFUND/RELEASE/SPLIT/OPEN). On
                # normalise vers le libellé canonique français de l'enum pour que
                # le badge s'affiche bien et que la donnée reste cohérente.
                _norm = (decision or "").strip().upper()
                _canon = {
                    "REFUND": Dispute.Decision.REFUND,
                    "REMBOURSER CLIENT": Dispute.Decision.REFUND,
                    "RELEASE": Dispute.Decision.RELEASE,
                    "LIBERER PAIEMENT": Dispute.Decision.RELEASE,
                    "LIBÉRER PAIEMENT": Dispute.Decision.RELEASE,
                    "SPLIT": Dispute.Decision.SPLIT,
                    "PARTAGE PARTIEL": Dispute.Decision.SPLIT,
                    "PARTAGE": Dispute.Decision.SPLIT,
                    "REINTERVENTION": Dispute.Decision.REINTERVENTION,
                    "REINTERVENTION GRATUITE": Dispute.Decision.REINTERVENTION,
                    "RE-INTERVENTION": Dispute.Decision.REINTERVENTION,
                    "GUARANTEE_INDEMNITY": Dispute.Decision.GUARANTEE_INDEMNITY,
                    "INDEMNISATION GARANTIE": Dispute.Decision.GUARANTEE_INDEMNITY,
                    "GUARANTEE": Dispute.Decision.GUARANTEE_INDEMNITY,
                    "OPEN": Dispute.Decision.OPEN,
                    "EN COURS": Dispute.Decision.OPEN,
                }.get(_norm, decision)
                dispute.decision = _canon
                dispute.decided_at = timezone.now()
                if getattr(request, "user", None) and request.user.is_authenticated:
                    dispute.decided_by = request.user
                dispute.save(update_fields=["decision", "decided_at", "decided_by"])
                actionable = _canon in (
                    Dispute.Decision.REFUND,
                    Dispute.Decision.RELEASE,
                    Dispute.Decision.SPLIT,
                    Dispute.Decision.REINTERVENTION,
                    Dispute.Decision.GUARANTEE_INDEMNITY,
                )
                if dispute.reservation_id and actionable:
                    try:
                        from .services.escrow_service import EscrowService

                        res = EscrowService.resolve_dispute(
                            dispute.reservation, decision
                        )
                        if res.get("error"):
                            messages.error(
                                request,
                                f"Litige {litige_id} : décision enregistrée mais "
                                f"non appliquée ({res['error']}).",
                            )
                        else:
                            act = res.get("action", "")
                            if act == "release":
                                messages.success(
                                    request,
                                    f"Litige {litige_id} : fonds libérés au prestataire.",
                                )
                            elif act == "refund":
                                messages.success(
                                    request,
                                    f"Litige {litige_id} : remboursement de "
                                    f"{int(res.get('refund_owed', 0))} F CFA dû au client "
                                    f"(à verser depuis Finances).",
                                )
                            elif act == "reintervention":
                                messages.success(
                                    request,
                                    f"Litige {litige_id} : re-intervention gratuite sous garantie ordonnee (< 24h).",
                                )
                            elif act == "guarantee_indemnity":
                                messages.success(
                                    request,
                                    f"Litige {litige_id} : indemnisation {int(res.get('indemnity_fcfa', 0))} F CFA prelevee sur fonds de garantie (< 24h).",
                                )
                            elif act == "split":
                                messages.success(
                                    request,
                                    f"Litige {litige_id} : partage appliqué : "
                                    f"{int(res.get('to_provider', 0))} F CFA au prestataire, "
                                    f"{int(res.get('refund_owed', 0))} F CFA dû au client.",
                                )
                    except Exception as _disp_err:  # noqa: BLE001
                        messages.error(
                            request,
                            f"Litige {litige_id} : erreur lors de l'application "
                            f"de la décision ({_disp_err}).",
                        )
                elif actionable and not dispute.reservation_id:
                    messages.warning(
                        request,
                        f"Litige {litige_id} : aucune réservation liée  :  "
                        f"décision enregistrée mais à traiter manuellement.",
                    )
            Notification.objects.create(
                title=f"Decision litige {litige_id}: {decision}"
            )
        elif action == "paiement_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = Payment.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            form = PaymentForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Paiement enregistré.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "paiement_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Payment.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Paiement supprimé.")
        elif action == "payment_validate":
            # Valider un paiement en attente (bouton « Valider » du tableau/kanban
            #  :  jusque-là sans effet faute de handler).
            pid = request.POST.get("payment_id") or request.POST.get("pk")
            if pid and str(pid).isdigit():
                pay = Payment.objects.filter(pk=int(pid)).first()
                if pay:
                    pay.etat = Payment.State.COMPLETE
                    pay.valide_par_admin = True
                    pay.save(update_fields=["etat", "valide_par_admin"])
                    messages.success(request, f"Paiement {pay.reference} validé.")
        elif action == "category_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = Category.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            form = CategoryForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Catégorie enregistrée.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "category_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Category.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Catégorie supprimée.")
        elif action == "notification_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = (
                Notification.objects.filter(pk=int(pk)).first()
                if pk.isdigit()
                else None
            )
            form = NotificationForm(request.POST, instance=inst)
            if form.is_valid():
                form.save()
                messages.success(request, "Notification enregistrée.")
            else:
                messages.error(request, form.errors.as_text())
        elif action == "notification_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Notification.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Notification supprimée.")
        elif action == "notification_create":
            title = request.POST.get("title", "").strip()
            if title:
                Notification.objects.create(title=title)
        elif action == "actualite_save":
            pk = (request.POST.get("pk") or "").strip()
            inst = (
                Actualite.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            )
            form = ActualiteForm(request.POST, request.FILES, instance=inst)
            if form.is_valid():
                obj = form.save(commit=False)
                obj.created_by = request.user
                try:
                    obj.save()
                except Exception as exc:  # noqa: BLE001
                    # Échec de l'upload média (ex. Cloudinary mal configuré /
                    # signature invalide) : on enregistre quand même l'actualité
                    # SANS l'image plutôt que de planter (500).
                    logger.warning("Actualité : échec save avec image (%s)  :  sauvegarde sans image", exc)
                    if obj.image:
                        obj.image = None
                    obj.save()
                    messages.warning(
                        request,
                        "Actualité enregistrée, mais l'image n'a pas pu être "
                        "envoyée (vérifiez la clé Cloudinary CLOUDINARY_URL). "
                        "Réessayez l'image une fois la clé corrigée.",
                    )
                messages.success(request, "Actualité enregistrée.")
                # Retour visuel immédiat : portée réelle de la notification push.
                if obj.publie:
                    _notify_actualite_reach(request)
                else:
                    messages.info(
                        request,
                        "Actualité enregistrée en brouillon (non publiée) : "
                        "aucune notification n'est envoyée tant que « Publié » "
                        "n'est pas coché.",
                    )
            else:
                messages.error(request, form.errors.as_text())
        elif action == "actualite_toggle_publish":
            pk = (request.POST.get("pk") or "").strip()
            inst = (
                Actualite.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
            )
            if inst is None:
                messages.error(request, "Actualité introuvable.")
            else:
                inst.publie = not inst.publie
                inst.save(update_fields=["publie"])
                if inst.publie:
                    messages.success(request, "Actualité publiée.")
                    _notify_actualite_reach(request)
                else:
                    messages.info(request, "Actualité repassée en brouillon.")
            section = "actualites"
        elif action == "actualite_delete":
            pk = request.POST.get("pk")
            if pk and str(pk).isdigit():
                Actualite.objects.filter(pk=int(pk)).delete()
                messages.success(request, "Actualité supprimée.")
        elif action == "category_toggle":
            cat_name = request.POST.get("category_name", "")
            category = Category.objects.filter(nom=cat_name).first()
            if category:
                category.actif = not category.actif
                category.save(update_fields=["actif"])
        elif action == "category_import_catalog":
            if not request.user.is_staff:
                messages.error(
                    request, "Import réservé aux comptes administrateur (staff)."
                )
            else:
                try:
                    result = import_categories_from_catalog(dry_run=False)
                    messages.success(
                        request,
                        f"Catalogue BABIFIX : {result['created']} catégorie(s) créée(s), "
                        f"{result['updated']} mise(s) à jour (ordre + descriptions + icônes).",
                    )
                    for w in result.get("warnings") or []:
                        messages.warning(request, w)
                except OSError as exc:
                    messages.error(
                        request, f"Lecture du fichier catalogue impossible : {exc}"
                    )
                except (ValueError, KeyError) as exc:
                    messages.error(request, f"Import catalogue : {exc}")
            section = "categories"
        elif action == "category_clear_icons_active":
            if not request.user.is_staff:
                messages.error(
                    request, "Action réservée aux comptes administrateur (staff)."
                )
            else:
                n = Category.objects.filter(actif=True).update(
                    icone_slug="", icone_url=""
                )
                messages.success(
                    request,
                    f"Icônes effacées (slug + URL) pour {n} catégorie(s) marquée(s) active(s).",
                )
            section = "categories"
        elif action == "category_delete_all":
            if not request.user.is_staff:
                messages.error(
                    request, "Action réservée aux comptes administrateur (staff)."
                )
            else:
                with transaction.atomic():
                    n = Category.objects.count()
                    Category.objects.all().delete()
                messages.success(
                    request,
                    f"{n} catégorie(s) supprimée(s). Les prestataires liés n’ont plus de catégorie "
                    "(réassignation ou réimport du catalogue JSON possible).",
                )
            section = "categories"
        elif action in ("params_update", "toggle_maintenance"):
            from .views_admin_cockpit import handle_cockpit_post_action
            _, section = handle_cockpit_post_action(request, action, settings_obj)
        elif action == "withdrawal_relance":
            # Declenche le vrai versement Mobile Money via WalletService (GeniusPay payout).
            try:
                tx_id = int(request.POST.get("tx_id") or "0")
            except ValueError:
                tx_id = 0
            tx = WalletTransaction.objects.filter(
                pk=tx_id, tx_type="debit", status="pending"
            ).select_related("provider").first()
            if tx:
                from .services.wallet_service import WalletService

                out = WalletService.process_withdrawal(tx.pk)
                if out.get("ok"):
                    messages.success(
                        request,
                        f"Retrait #{tx.pk} ({tx.amount_fcfa:,.0f} FCFA) envoye vers Mobile Money ({out.get('status')}).",
                    )
                else:
                    messages.error(
                        request,
                        f"Echec du virement pour le retrait #{tx.pk} : {out.get('detail') or out.get('error')}. Solde recredite.",
                    )
            else:
                messages.error(request, "Retrait introuvable ou deja traite.")
            section = "payouts"
        elif action == "withdrawal_reject":
            # Admin rejette un retrait -> on recrédite le solde du prestataire.
            try:
                tx_id = int(request.POST.get("tx_id") or "0")
            except ValueError:
                tx_id = 0
            with transaction.atomic():
                tx = WalletTransaction.objects.select_for_update().filter(
                    pk=tx_id, tx_type="debit", status="pending"
                ).select_related("provider").first()
                if tx:
                    prov = Provider.objects.select_for_update().get(pk=tx.provider_id)
                    from decimal import Decimal as _D
                    prov.solde_fcfa = (prov.solde_fcfa or _D("0")) + tx.amount_fcfa
                    prov.save(update_fields=["solde_fcfa"])
                    tx.status = "failed"
                    tx.save(update_fields=["status"])
                    try:
                        from .push_dispatch import _schedule
                        if prov.user_id:
                            _schedule(
                                [prov.user_id],
                                "BABIFIX : Retrait refuse",
                                f"Votre demande de retrait de {tx.amount_fcfa:,.0f} FCFA "
                                "a ete refusee. Le montant a ete recredite sur votre solde.",
                                {"type": "wallet.withdrawal_rejected", "tx_id": str(tx.pk)},
                            )
                    except Exception:
                        pass
            messages.success(request, "Retrait rejete et solde recredite.")
            section = "payouts"
        elif action == "refund_relance":
            raw_res_id = (request.POST.get("reservation_id") or "").strip()
            ref = (request.POST.get("reference") or "").strip()
            res = None
            if raw_res_id.isdigit():
                res = Reservation.objects.filter(pk=int(raw_res_id)).first()
            elif ref:
                res = Reservation.objects.filter(reference=ref).first()
            if not res:
                messages.error(request, "Reservation introuvable pour ce remboursement.")
            else:
                try:
                    from .services.escrow_service import EscrowService

                    out = EscrowService.process_client_refund(res)
                    if out.get("error"):
                        messages.warning(
                            request,
                            f"Remboursement {res.reference} : {out['error']}. "
                            f"{'A traiter manuellement.' if out.get('manual') else ''}",
                        )
                    elif out.get("skip"):
                        messages.info(request, f"Remboursement {res.reference} : {out['skip']}.")
                    else:
                        messages.success(
                            request,
                            f"Remboursement {res.reference} : virement declenche vers le client.",
                        )
                except Exception as _ref_err:  # noqa: BLE001
                    messages.error(request, f"Remboursement {res.reference} : erreur ({_ref_err}).")
            section = "payouts"
        elif action == "bulk_delete":
            model_key = (request.POST.get("model") or "").strip().lower()
            raw_ids = [i for i in request.POST.getlist("ids") if str(i).isdigit()]
            ids = [int(i) for i in raw_ids]
            model_map = {
                "provider": (Provider, "prestataires"),
                "reservation": (Reservation, "reservations"),
                "litige": (Dispute, "litiges"),
                "client": (Client, "clients"),
                "paiement": (Payment, "paiements"),
                "notification": (Notification, "notifications"),
                "actualite": (Actualite, "actualites"),
            }
            entry = model_map.get(model_key)
            if not request.user.is_staff:
                messages.error(request, "Action reservee aux administrateurs.")
            elif not entry or not ids:
                messages.warning(request, "Aucun element valide selectionne.")
            else:
                mdl, target_sec = entry
                with transaction.atomic():
                    qs = mdl.objects.filter(pk__in=ids)
                    deleted_count, _ = qs.delete()
                log_admin_action(
                    request,
                    action=AdminAuditLog.ActionType.OTHER,
                    target_type=mdl.__name__,
                    target_label=f"Suppression groupee ({len(ids)})",
                    details={"bulk_delete": True, "ids": ids, "deleted_rows": deleted_count},
                )
                messages.success(request, f"{len(ids)} element(s) selectionne(s) supprime(s).")
                section = target_sec
        elif action == "refund_process":
            # Admin déclenche le virement de remboursement au client (payout MM).
            ref = (request.POST.get("reference") or "").strip()
            res = Reservation.objects.filter(reference=ref).first()
            if not res:
                messages.error(request, "Réservation introuvable.")
            else:
                try:
                    from .services.escrow_service import EscrowService

                    out = EscrowService.process_client_refund(res)
                    if out.get("error"):
                        messages.warning(
                            request,
                            f"Remboursement {ref} : {out['error']}. "
                            f"{'À traiter manuellement.' if out.get('manual') else ''}",
                        )
                    elif out.get("skip"):
                        messages.info(request, f"Remboursement {ref} : {out['skip']}.")
                    else:
                        messages.success(
                            request,
                            f"Remboursement {ref} : virement déclenché vers le client.",
                        )
                except Exception as _ref_err:  # noqa: BLE001
                    messages.error(
                        request, f"Remboursement {ref} : erreur ({_ref_err})."
                    )
            section = "finances"
        elif action == "refund_mark_paid":
            # Admin confirme un remboursement réglé hors ligne (cash / virement manuel).
            ref = (request.POST.get("reference") or "").strip()
            res = Reservation.objects.filter(reference=ref).first()
            if res:
                res.refund_status = "paid"
                res.refund_paid_at = timezone.now()
                res.save(update_fields=["refund_status", "refund_paid_at"])
                messages.success(
                    request, f"Remboursement {ref} marqué comme payé."
                )
            else:
                messages.error(request, "Réservation introuvable.")
            section = "finances"
        else:
            from .views_admin_cockpit import handle_cockpit_post_action
            _handled, _next_sec = handle_cockpit_post_action(request, action or "", settings_obj)
            if _handled and _next_sec:
                section = _next_sec
        try:
            from django.core.cache import cache as _kpi_cache

            _kpi_cache.delete("babifix:admin:kpi_payload:v1")
        except Exception:
            pass
        return redirect(f"/?section={section}")

    search_q = request.GET.get("q", "").strip()
    if section in ("dashboard", "reservations", "paiements", "prestataires", "clients"):
        stats, kpi, kpi_chart, finance_kpis = _dashboard_kpi_payload()
    else:
        stats, kpi, kpi_chart, finance_kpis = [], {}, {}, {}
    providers, reservations, litiges, clients, paiements, categories, notifications = (
        _filter_lists_for_section(
            section,
            search_q,
        )
    )
    if section in ("actualites", "dashboard"):
        actualites = Actualite.objects.all().order_by("-date_publication")
        if section == "actualites" and search_q:
            actualites = actualites.filter(
                Q(titre__icontains=search_q) | Q(description__icontains=search_q)
            )
    else:
        actualites = Actualite.objects.none()

    # ── Paiements : filtres avancés + mini-stats (section « pro ») ──────────
    # Filtres : état, opérateur Mobile Money, plage de dates (date_start/end,
    # jusque-là inertes), montant min/max. Stats calculées sur la sélection.
    paiement_stats = None
    paiement_filters = {}
    if section == "paiements":
        from django.utils.dateparse import parse_date
        from decimal import InvalidOperation

        f_etat = (request.GET.get("etat") or "").strip()
        f_op = (request.GET.get("operator") or "").strip()
        f_ds = (request.GET.get("date_start") or "").strip()
        f_de = (request.GET.get("date_end") or "").strip()
        f_min = (request.GET.get("amount_min") or "").strip()
        f_max = (request.GET.get("amount_max") or "").strip()
        paiement_filters = {
            "etat": f_etat, "operator": f_op, "date_start": f_ds,
            "date_end": f_de, "amount_min": f_min, "amount_max": f_max,
        }
        if f_etat:
            paiements = paiements.filter(etat=f_etat)
        if f_op:
            paiements = paiements.filter(reservation__mobile_money_operator=f_op)
        if f_ds and parse_date(f_ds):
            paiements = paiements.filter(created_at__date__gte=parse_date(f_ds))
        if f_de and parse_date(f_de):
            paiements = paiements.filter(created_at__date__lte=parse_date(f_de))
        if f_min:
            try:
                paiements = paiements.filter(montant__gte=Decimal(f_min))
            except (InvalidOperation, ValueError):
                pass
        if f_max:
            try:
                paiements = paiements.filter(montant__lte=Decimal(f_max))
            except (InvalidOperation, ValueError):
                pass
        # La commission n'est pas stockée sur Payment mais sur la Réservation :
        # on somme la commission des réservations DISTINCTES des paiements filtrés
        # (Payment.commission vaut 0 → une somme dessus donnerait un faux 0).
        _resa_ids = paiements.exclude(reservation__isnull=True).values_list(
            "reservation_id", flat=True).distinct()
        paiement_stats = {
            "encaisse": paiements.filter(etat="Complete").aggregate(
                s=Sum("montant"))["s"] or 0,
            "commission": Reservation.objects.filter(id__in=_resa_ids).aggregate(
                s=Sum("commission"))["s"] or 0,
            "count": paiements.count(),
            "pending": paiements.filter(etat="Pending").count(),
            "litige": paiements.filter(etat="Litige").count(),
        }

    # ── Réservations : filtres avancés + mini-stats ────────────────────────
    reservation_stats = None
    reservation_filters = {}
    if section == "reservations":
        from django.utils.dateparse import parse_date as _pd

        r_statut = (request.GET.get("statut") or "").strip()
        r_pay = (request.GET.get("payment") or "").strip()
        r_op = (request.GET.get("operator") or "").strip()
        r_ds = (request.GET.get("date_start") or "").strip()
        r_de = (request.GET.get("date_end") or "").strip()
        r_urgent = (request.GET.get("urgent") or "").strip()
        reservation_filters = {
            "statut": r_statut, "payment": r_pay, "operator": r_op,
            "date_start": r_ds, "date_end": r_de, "urgent": r_urgent,
        }
        if r_statut:
            reservations = reservations.filter(statut=r_statut)
        if r_pay:
            reservations = reservations.filter(payment_type=r_pay)
        if r_op:
            reservations = reservations.filter(mobile_money_operator=r_op)
        if r_ds and _pd(r_ds):
            reservations = reservations.filter(created_at__date__gte=_pd(r_ds))
        if r_de and _pd(r_de):
            reservations = reservations.filter(created_at__date__lte=_pd(r_de))
        if r_urgent == "1":
            reservations = reservations.filter(is_urgent=True)
        reservation_stats = {
            "count": reservations.count(),
            "active": reservations.exclude(
                statut__in=["Terminee", "Annulee"]).count(),
            "done": reservations.filter(statut="Terminee").count(),
            "urgent": reservations.filter(is_urgent=True).count(),
            "montant": reservations.aggregate(s=Sum("montant"))["s"] or 0,
        }

    # ── Prestataires : filtres avancés + mini-stats ────────────────────────
    provider_stats = None
    provider_filters = {}
    if section == "prestataires":
        p_statut = (request.GET.get("statut") or "").strip()
        p_tier = (request.GET.get("tier") or "").strip()
        p_kyc = (request.GET.get("kyc") or "").strip()
        p_ville = (request.GET.get("ville") or "").strip()
        provider_filters = {
            "statut": p_statut, "tier": p_tier, "kyc": p_kyc, "ville": p_ville,
        }
        if p_statut:
            providers = providers.filter(statut=p_statut)
        if p_tier == "premium":
            providers = providers.filter(is_premium=True)
        elif p_tier in ("gold", "silver", "bronze"):
            providers = providers.filter(premium_tier=p_tier, is_premium=True)
        if p_kyc:
            providers = providers.filter(kyc_status=p_kyc)
        if p_ville:
            providers = providers.filter(ville__icontains=p_ville)
        provider_stats = {
            "count": providers.count(),
            "pending": providers.filter(statut="En attente").count(),
            "valides": providers.filter(statut="Valide").count(),
            "premium": providers.filter(is_premium=True).count(),
        }

    # ── Litiges : filtres + mini-stats ─────────────────────────────────────
    litige_stats = None
    litige_filters = {}
    if section == "litiges":
        from django.utils.dateparse import parse_date as _pd

        l_prio = (request.GET.get("priorite") or "").strip()
        l_dec = (request.GET.get("decision") or "").strip()
        l_ds = (request.GET.get("date_start") or "").strip()
        l_de = (request.GET.get("date_end") or "").strip()
        litige_filters = {
            "priorite": l_prio, "decision": l_dec,
            "date_start": l_ds, "date_end": l_de,
        }
        if l_prio:
            litiges = litiges.filter(priorite=l_prio)
        # « Ouvert » = décision encore « En cours » (valeur par défaut du modèle).
        if l_dec == "__open__":
            litiges = litiges.filter(decision="En cours")
        elif l_dec:
            litiges = litiges.filter(decision=l_dec)
        if l_ds and _pd(l_ds):
            litiges = litiges.filter(created_at__date__gte=_pd(l_ds))
        if l_de and _pd(l_de):
            litiges = litiges.filter(created_at__date__lte=_pd(l_de))
        litige_stats = {
            "count": litiges.count(),
            "open": litiges.filter(decision="En cours").count(),
            "resolved": litiges.exclude(decision="En cours").count(),
            "urgent": litiges.filter(priorite="Haute").count(),
        }

    # ── Clients : filtres + mini-stats (Client n'a pas de date : on s'appuie
    #    sur ville, nb de réservations et dépense cumulée). ─────────────────
    client_stats = None
    client_filters = {}
    if section == "clients":
        c_ville = (request.GET.get("ville") or "").strip()
        client_filters = {"ville": c_ville}
        if c_ville:
            clients = clients.filter(ville__icontains=c_ville)
        client_stats = {
            "count": clients.count(),
            "villes": clients.exclude(ville="").values("ville").distinct().count(),
            "reservations": clients.aggregate(s=Sum("reservations"))["s"] or 0,
            "depense": clients.aggregate(s=Sum("depense"))["s"] or 0,
        }

    # ── Catégories : filtre (actif) + mini-stats ──────────────────────────
    category_stats = None
    category_filters = {}
    if section == "categories":
        cat_actif = (request.GET.get("actif") or "").strip()
        category_filters = {"actif": cat_actif}
        if cat_actif == "1":
            categories = categories.filter(actif=True)
        elif cat_actif == "0":
            categories = categories.filter(actif=False)
        category_stats = {
            "count": categories.count(),
            "actives": categories.filter(actif=True).count(),
            "services": categories.aggregate(s=Sum("services"))["s"] or 0,
            "reservations": categories.aggregate(s=Sum("reservations"))["s"] or 0,
        }

    # ── Actualités : filtres (publié, cible, date) + mini-stats ────────────
    actualite_stats = None
    actualite_filters = {}
    if section == "actualites":
        from django.utils.dateparse import parse_date as _pd

        a_pub = (request.GET.get("publie") or "").strip()
        a_cible = (request.GET.get("cible") or "").strip()
        a_ds = (request.GET.get("date_start") or "").strip()
        a_de = (request.GET.get("date_end") or "").strip()
        actualite_filters = {
            "publie": a_pub, "cible": a_cible,
            "date_start": a_ds, "date_end": a_de,
        }
        if a_pub == "1":
            actualites = actualites.filter(publie=True)
        elif a_pub == "0":
            actualites = actualites.filter(publie=False)
        if a_cible:
            actualites = actualites.filter(cible=a_cible)
        if a_ds and _pd(a_ds):
            actualites = actualites.filter(date_publication__date__gte=_pd(a_ds))
        if a_de and _pd(a_de):
            actualites = actualites.filter(date_publication__date__lte=_pd(a_de))
        actualite_stats = {
            "count": actualites.count(),
            "publiees": actualites.filter(publie=True).count(),
            "brouillons": actualites.filter(publie=False).count(),
        }

    # ── Notifications : filtres (type, lu) + mini-stats ────────────────────
    notification_stats = None
    notification_filters = {}
    if section == "notifications":
        n_type = (request.GET.get("ntype") or "").strip()
        n_lu = (request.GET.get("lu") or "").strip()
        notification_filters = {"ntype": n_type, "lu": n_lu}
        _n_qs = Notification.objects.select_related("user", "user__profile").all()
        if n_type:
            _n_qs = _n_qs.filter(notif_type=n_type)
        if n_lu == "1":
            _n_qs = _n_qs.filter(lu=True)
        elif n_lu == "0":
            _n_qs = _n_qs.filter(lu=False)
        notifications = list(_n_qs.order_by("-created_at")[:100])
        _all_notif = Notification.objects.all()
        notification_stats = {
            "count": _all_notif.count(),
            "non_lues": _all_notif.filter(lu=False).count(),
            "affichees": len(notifications),
        }

    if request.GET.get("partial") == "stats" and section == "dashboard":
        return render(
            request,
            "adminpanel/partials/dashboard_stats.html",
            {"stats": stats, "kpi_chart": kpi_chart, "finance_kpis": finance_kpis},
        )

    _headings = {
        "dashboard": (
            "Tableau de bord",
            "Vue d'ensemble : montants en FCFA (Côte d'Ivoire). Les comptes clients/prestataires viennent des apps ; vous validez et pilotez.",
        ),
        "kpis": (
            "KPIs Business & Santé Apps",
            "Indicateurs exécutifs (GMV, take-rate effectif, rétention M+1, NPS) et diagnostic infrastructure temps réel.",
        ),
        "prestataires": (
            "Prestataires",
            "Dossiers KYC biométriques, certification superviseur, file d'appels terrain et paliers d'intervention.",
        ),
        "reservations": (
            "Réservations & Matching",
            "Suivi des missions, transcription complète, radar anti-fuite et moteur de dispatch intelligent.",
        ),
        "kanban": (
            "Kanban Réservations",
            "Vue drag & drop du pipeline de réservations : glissez pour changer le statut.",
        ),
        "litiges": ("Litiges", "Médiation et décisions enregistrées côté plateforme."),
        "clients": (
            "Clients & Fidélité",
            "Fiches clients issues des apps mobiles, scores de fiabilité, points fidélité et parrainages.",
        ),
        "paiements": (
            "Paiements & Abonnements",
            "Commissions par réservation, paiements Mobile Money / espèces et abonnements actifs.",
        ),
        "categories": (
            "Catégories",
            "Services affichés sur la vitrine et dans les apps.",
        ),
        "catalogue": (
            "Fournitures & Catalogue",
            "Articles, main d'oeuvre et prix indicatifs synchronisés en temps réel sur l'app prestataire.",
        ),
        "finances": (
            "Finances & Séquestre",
            "Réconciliation wallet temps réel, cartes Wallets par palier (18% / 13% / 8%) et remboursements.",
        ),
        "payouts": (
            "Versements & Retraits",
            "Validation des demandes de retraits Mobile Money prestataires et remboursements clients.",
        ),
        "ecosysteme": (
            "Croissance, B2B & Avis",
            "BABIFIX Pro multi-sites, validation des métiers proposés, avis clients et notes vocales.",
        ),
        "notifications": ("Centre Notifications & Push FCM", "Broadcasts ciblés Android/iOS et historique alertes."),
        "actualites": (
            "Actualités",
            "Annonces publiques pour les apps client et prestataire : publication instantanée (WebSocket + push).",
        ),
        "parametres": (
            "Paramètres",
            "Commission, frais de mise en relation, seuils anti-contournement et mode maintenance.",
        ),
        "audit": (
            "Journal d'audit",
            "Historique de toutes les actions administrateurs sur la plateforme.",
        ),
        "observability": (
            "Sante & Erreurs Live",
            "Journal centralise des erreurs exactes, latences serveur, crashs mobiles et RAM.",
        ),
    }
    page_heading, page_subtitle = _headings.get(section, _headings["dashboard"])

    audit_logs = []
    audit_stats = {}
    audit_filter_action = ""
    audit_filter_type = ""
    if section == "audit":
        from datetime import timedelta as _aud_td

        audit_filter_action = (request.GET.get("audit_action") or "").strip()
        audit_filter_type = (request.GET.get("audit_type") or "").strip()
        base_aud_qs = AdminAuditLog.objects.select_related("admin_user").order_by("-created_at")
        now_ts = timezone.now()
        audit_stats = {
            "total": base_aud_qs.count(),
            "last_24h": base_aud_qs.filter(created_at__gte=now_ts - _aud_td(hours=24)).count(),
            "admins_count": base_aud_qs.exclude(admin_user__isnull=True).values("admin_user_id").distinct().count(),
            "providers_count": base_aud_qs.filter(
                action__in=["provider_accepted", "provider_refused", "provider_suspended", "bulk_accept", "bulk_refuse"]
            ).count(),
            "finance_litige_count": base_aud_qs.filter(
                action__in=["litige_resolved", "payment_validated"]
            ).count(),
            "critical_count": base_aud_qs.filter(
                action__in=["provider_refused", "provider_suspended", "bulk_refuse", "litige_resolved"]
            ).count(),
        }
        qs = base_aud_qs
        if audit_filter_action:
            qs = qs.filter(action=audit_filter_action)
        if audit_filter_type:
            qs = qs.filter(
                Q(target_type__icontains=audit_filter_type)
                | Q(target_label__icontains=audit_filter_type)
                | Q(admin_user__username__icontains=audit_filter_type)
            )
        raw_audit = list(
            qs[:120].values(
                "id",
                "action",
                "target_type",
                "target_id",
                "target_label",
                "details",
                "created_at",
                "admin_user__username",
                "admin_user__email",
            )
        )
        action_meta = {
            "provider_accepted": ("Prestataire accepté", "Prestataires & KYC", "ok"),
            "provider_refused": ("Prestataire refusé", "Prestataires & KYC", "danger"),
            "provider_suspended": ("Prestataire suspendu", "Prestataires & KYC", "warn"),
            "litige_resolved": ("Litige arbitré", "Médiation & Litiges", "info"),
            "payment_validated": ("Paiement validé", "Finance & Séquestre", "ok"),
            "bulk_accept": ("Validation en masse", "Opérations groupées", "ok"),
            "bulk_refuse": ("Refus en masse", "Opérations groupées", "danger"),
            "other": ("Action système / Config", "Gouvernance & Système", "neutral"),
        }
        for row in raw_audit:
            act_code = row.get("action") or "other"
            lbl, cat_lbl, sev = action_meta.get(act_code, (act_code, "Système", "neutral"))
            ttype = (row.get("target_type") or "").strip()
            tid = row.get("target_id")
            tlabel = (row.get("target_label") or "").strip()
            det = row.get("details") if isinstance(row.get("details"), dict) else {}

            if ttype.lower() == "platformconfig" or "maintenance" in det:
                lbl = "Bascule Maintenance / Config"
                cat_lbl = "Configuration & Maintenance"
                sev = "warn" if det.get("maintenance") else "info"

            target_url = ""
            focus_ref = ""
            focus_person = tlabel
            if ttype.lower() in ("provider", "prestataire") and tid:
                focus_ref = f"PROV-{tid}"
                target_url = f"/?section=prestataires&focus={focus_ref}"
            elif ttype.lower() in ("dispute", "litige"):
                focus_ref = tlabel.split()[0] if tlabel.startswith("LIT-") else (f"LIT-{tid}" if tid else tlabel)
                target_url = f"/?section=litiges&focus={focus_ref}"
            elif ttype.lower() in ("reservation",):
                focus_ref = tlabel.split()[0] if tlabel.startswith("RES-") else tlabel
                target_url = f"/?section=reservations&focus={focus_ref}"
            elif ttype.lower() in ("payment", "paiement"):
                focus_ref = tlabel.split()[0] if tlabel.startswith("PAY-") else tlabel
                target_url = f"/?section=paiements&focus={focus_ref}"
            elif ttype.lower() in ("client",):
                focus_ref = f"CLI-{tid}" if tid else tlabel
                target_url = f"/?section=clients&focus={focus_ref}"
            elif ttype.lower() in ("platformconfig", "systemsetting"):
                target_url = "/?section=parametres"

            det_items = []
            for k, v in det.items():
                if v is None or v == "":
                    continue
                if isinstance(v, (dict, list)):
                    val_str = json.dumps(v, ensure_ascii=False)
                elif isinstance(v, bool):
                    val_str = "Activé (Oui)" if v else "Désactivé (Non)"
                else:
                    val_str = str(v)
                det_items.append({"key": str(k).replace("_", " ").capitalize(), "val": val_str})

            uname = row.get("admin_user__username") or "Système"
            row["action_label"] = lbl
            row["category_label"] = cat_lbl
            row["severity"] = sev
            row["target_url"] = target_url
            row["focus_ref"] = focus_ref
            row["focus_person"] = focus_person
            row["details_items"] = det_items
            row["details_json"] = json.dumps(det, ensure_ascii=False, indent=2) if det else ""
            row["ip_address"] = str(det.get("ip_address") or "")
            row["admin_initials"] = uname[:2].upper()
            audit_logs.append(row)

    obs_events = []
    obs_stats = {}
    obs_filter_source = ""
    obs_filter_level = ""
    obs_filter_status = "open"
    obs_filter_q = ""
    if section == "observability":
        from datetime import timedelta as _obs_td
        from django.db.models import Avg as _ObsAvg, Max as _ObsMax
        from .services.observability_service import get_process_ram_mb

        obs_filter_source = (request.GET.get("obs_source") or "").strip()
        obs_filter_level = (request.GET.get("obs_level") or "").strip()
        obs_filter_status = (request.GET.get("obs_status") or "open").strip()
        obs_filter_q = (request.GET.get("obs_q") or "").strip()

        since_24h = timezone.now() - _obs_td(hours=24)
        agg = SystemEventLog.objects.filter(last_seen_at__gte=since_24h).aggregate(
            open_errors=Count("id", filter=Q(resolved=False, level__in=["critical", "error"])),
            slow_count=Count("id", filter=Q(level="slow")),
            mobile_count=Count("id", filter=Q(source__in=["mobile_client", "mobile_pro"])),
            vitrine_count=Count("id", filter=Q(source="vitrine")),
            avg_ms=_ObsAvg("duration_ms", filter=Q(duration_ms__isnull=False)),
            max_ms=_ObsMax("duration_ms"),
        )
        obs_stats = {
            "open_errors": agg["open_errors"] or 0,
            "slow_count": agg["slow_count"] or 0,
            "mobile_count": agg["mobile_count"] or 0,
            "vitrine_count": agg["vitrine_count"] or 0,
            "avg_ms": round(agg["avg_ms"] or 0.0, 1),
            "max_ms": round(agg["max_ms"] or 0.0, 1),
            "ram_mb": get_process_ram_mb(),
            "slow_threshold_ms": getattr(settings, "BABIFIX_SLOW_REQUEST_MS", 800),
        }

        obs_qs = SystemEventLog.objects.all()
        if obs_filter_source:
            obs_qs = obs_qs.filter(source=obs_filter_source)
        if obs_filter_level:
            obs_qs = obs_qs.filter(level=obs_filter_level)
        if obs_filter_status == "open":
            obs_qs = obs_qs.filter(resolved=False)
        elif obs_filter_status == "resolved":
            obs_qs = obs_qs.filter(resolved=True)
        if obs_filter_q:
            obs_qs = obs_qs.filter(
                Q(endpoint__icontains=obs_filter_q)
                | Q(message__icontains=obs_filter_q)
                | Q(exception_type__icontains=obs_filter_q)
                | Q(source_file__icontains=obs_filter_q)
                | Q(user_label__icontains=obs_filter_q)
                | Q(request_id__icontains=obs_filter_q)
            )
        obs_events = list(obs_qs.order_by("-last_seen_at", "-id")[:100])

    # Score de fiabilité client (Phase 4) : le modèle Client legacy n'a pas le
    # score (il est sur UserProfile) → on le rattache par e-mail pour l'affichage.
    if section == "clients":
        try:
            emails = [c.email for c in clients if getattr(c, "email", "")]
            score_by_email = {}
            if emails:
                for u in User.objects.filter(email__in=emails).select_related("profile"):
                    prof = getattr(u, "profile", None)
                    if prof is not None and u.email:
                        score_by_email[u.email] = int(prof.fiabilite_score or 100)
            for c in clients:
                c.fiabilite_score = score_by_email.get(getattr(c, "email", ""), 100)
        except Exception:
            for c in clients:
                c.fiabilite_score = 100

    # Regroupement des paiements PAR RÉSERVATION : un bloc par réservation
    # rassemble tout ce qui est lié (caution, acompte, solde, commissions) avec
    # ses sous-totaux, au lieu d'une liste éclatée où l'on ne sait plus quoi va
    # avec quoi. Les paiements sans réservation forment leur propre bloc.
    paiements_groupes = []
    if section == "paiements":
        from collections import OrderedDict as _OD

        _grp = _OD()
        for _p in paiements:
            _res = _p.reservation
            _key = _res.reference if _res else (_p.reference or "-")
            _g = _grp.get(_key)
            if _g is None:
                _g = {
                    "reference": _key,
                    "reservation": _res,
                    "client": _p.client,
                    "prestataire": _p.prestataire,
                    "payments": [],
                    "total_montant": 0.0,
                    "total_commission": 0.0,
                    "total_net": 0.0,
                }
                _grp[_key] = _g
            # Payment n'expose PAS d'attribut `net_prestataire` (le template le
            # référençait, mais Django avale silencieusement les attributs
            # manquants → colonne toujours vide). On le CALCULE ici et on
            # l'attache à l'objet pour l'affichage.
            _net_p = float(_p.montant or 0) - float(_p.commission or 0)
            _p.net_calcule = _net_p
            _g["payments"].append(_p)
            _g["total_montant"] += float(_p.montant or 0)
            _g["total_commission"] += float(_p.commission or 0)
            _g["total_net"] += _net_p
        paiements_groupes = list(_grp.values())

    # ── Radar anti-fuite : visites suspectes (caution payée + visite faite mais
    # aucun devis → probable arrangement hors plateforme). On remonte à l'admin
    # les cas DÉJÀ flaggés + ceux « à risque » (sans devis depuis > X jours).
    radar_visites = []
    if section in ("dashboard", "reservations"):
        try:
            from datetime import timedelta as _td
            from django.db.models import Exists as _Exists, OuterRef as _OuterRef
            # PlatformConfig n'est PAS dans l'import module de ce fichier.
            from .models import PlatformConfig as _PCfg

            _cfgr = _PCfg.get_solo()
            _jours = int(getattr(_cfgr, "radar_visite_sans_devis_jours", 3) or 3)
            _limite = timezone.now() - _td(days=_jours)
            _devis_qs = Devis.objects.filter(reservation=_OuterRef("pk")).exclude(
                statut="BROUILLON"
            )
            _base = Reservation.objects.annotate(_has_devis=_Exists(_devis_qs))
            _flagged = _base.filter(visite_suspecte=True).order_by("-visite_suspecte_at")
            _at_risk = (
                _base.filter(
                    caution_payee=True,
                    visite_effectuee=True,
                    _has_devis=False,
                    visite_effectuee_at__lt=_limite,
                )
                .exclude(visite_suspecte=True)
                .exclude(statut__in=["Terminee", "DONE", "Annulee", "CANCELLED"])
                .order_by("-visite_effectuee_at")
            )
            for _r in list(_flagged[:50]):
                radar_visites.append({
                    "reference": _r.reference,
                    "client": _r.client,
                    "prestataire": _r.prestataire,
                    "statut": _r.statut,
                    "flagged": True,
                    "motif": _r.visite_suspecte_motif or "Visite suspecte.",
                    "date": _r.visite_suspecte_at or _r.visite_effectuee_at,
                })
            for _r in list(_at_risk[:50]):
                radar_visites.append({
                    "reference": _r.reference,
                    "client": _r.client,
                    "prestataire": _r.prestataire,
                    "statut": _r.statut,
                    "flagged": False,
                    "motif": f"Caution payée + visite faite, aucun devis depuis plus de {_jours} j.",
                    "date": _r.visite_effectuee_at,
                })
        except Exception:
            # On ne casse jamais le dashboard pour le radar, mais on TRACE :
            # un except muet avait masqué un NameError (radar toujours vide).
            logger.warning("radar visites suspectes indisponible", exc_info=True)
            radar_visites = []

    smart_risk_radar = None
    if section == "dashboard":
        try:
            from .services.intelligence_service import AdminRiskRadar

            smart_risk_radar = AdminRiskRadar.build_summary()
        except Exception:
            smart_risk_radar = None

    context = {
        "section": section,
        "page_heading": page_heading,
        "page_subtitle": page_subtitle,
        "stats": stats,
        "kpi": kpi,
        "kpi_chart": kpi_chart,
        "finance_kpis": finance_kpis,
        "smart_risk_radar": smart_risk_radar,
        "search_q": search_q,
        "providers": providers,
        "reservations": reservations,
        "litiges": litiges,
        "clients": clients,
        "paiements": paiements,
        "paiements_groupes": paiements_groupes,
        "radar_visites": radar_visites,
        "paiement_stats": paiement_stats,
        "paiement_filters": paiement_filters,
        "reservation_stats": reservation_stats,
        "reservation_filters": reservation_filters,
        "provider_stats": provider_stats,
        "provider_filters": provider_filters,
        "litige_stats": litige_stats,
        "litige_filters": litige_filters,
        "client_stats": client_stats,
        "client_filters": client_filters,
        "category_stats": category_stats,
        "category_filters": category_filters,
        "actualite_stats": actualite_stats,
        "actualite_filters": actualite_filters,
        "notification_stats": notification_stats,
        "notification_filters": notification_filters,
        "categories": categories,
        "notifications": notifications,
        "unified_notifications": notifications,
        "admin_unread_notifications": list(
            Notification.objects.filter(Q(user__isnull=True) | Q(user=request.user), lu=False)
            .order_by("-created_at")[:12]
        ),
        "admin_unread_count": Notification.objects.filter(
            Q(user__isnull=True) | Q(user=request.user), lu=False
        ).count(),
        "actualites": actualites,
        "params": settings_obj,
        "audit_logs": audit_logs,
        "audit_stats": audit_stats,
        "audit_filter_action": audit_filter_action,
        "audit_filter_type": audit_filter_type,
        "obs_events": obs_events,
        "obs_stats": obs_stats,
        "obs_filter_source": obs_filter_source,
        "obs_filter_level": obs_filter_level,
        "obs_filter_status": obs_filter_status,
        "obs_filter_q": obs_filter_q,
    }
    context.update(_dashboard_forms_context(request, section))
    from .views_admin_cockpit import compute_cockpit_extras
    context.update(compute_cockpit_extras(section, request))
    if request.GET.get("partial") == "section":
        return render(request, "adminpanel/partials/dashboard_section_fragment.html", context)
    return render(request, "adminpanel/dashboard.html", context)


_CI_VITRINE_CITIES = [
    {
        "key": "abidjan",
        "name": "Abidjan",
        "svg_x": 755,
        "svg_y": 864,
        "label_x": 784,
        "label_y": 875,
        "anchor": "start",
        "color": "#4CC9F0",
        "is_hub": True,
        "aliases": (
            "abidjan", "cocody", "plateau", "marcory", "yopougon", "abobo",
            "treichville", "koumassi", "adjame", "attecoube", "port-bouet",
            "port bouet", "bingerville", "anyama", "songon", "deux plateaux",
            "deux-plateaux", "angre", "riviera", "vallons",
        ),
    },
    {
        "key": "yamoussoukro",
        "name": "Yamoussoukro",
        "svg_x": 554,
        "svg_y": 627,
        "label_x": 583,
        "label_y": 638,
        "anchor": "start",
        "color": "#E87722",
        "is_hub": True,
        "aliases": ("yamoussoukro", "yakro"),
    },
    {
        "key": "bouake",
        "name": "Bouaké",
        "svg_x": 594,
        "svg_y": 488,
        "label_x": 623,
        "label_y": 499,
        "anchor": "start",
        "color": "#10B981",
        "is_hub": True,
        "aliases": ("bouake",),
    },
    {
        "key": "korhogo",
        "name": "Korhogo",
        "svg_x": 498,
        "svg_y": 205,
        "label_x": 527,
        "label_y": 216,
        "anchor": "start",
        "color": "#4CC9F0",
        "is_hub": True,
        "aliases": ("korhogo",),
    },
    {
        "key": "man",
        "name": "Man",
        "svg_x": 191,
        "svg_y": 533,
        "label_x": 220,
        "label_y": 544,
        "anchor": "start",
        "color": "#E87722",
        "is_hub": True,
        "aliases": ("man",),
    },
    {
        "key": "san-pedro",
        "name": "San-Pédro",
        "svg_x": 286,
        "svg_y": 896,
        "label_x": 314,
        "label_y": 906,
        "anchor": "start",
        "color": "#4CC9F0",
        "is_hub": False,
        "aliases": ("san-pedro", "san pedro"),
    },
    {
        "key": "daloa",
        "name": "Daloa",
        "svg_x": 346,
        "svg_y": 652,
        "label_x": 374,
        "label_y": 662,
        "anchor": "start",
        "color": "#10B981",
        "is_hub": False,
        "aliases": ("daloa",),
    },
    {
        "key": "gagnoa",
        "name": "Gagnoa",
        "svg_x": 412,
        "svg_y": 742,
        "label_x": 440,
        "label_y": 752,
        "anchor": "start",
        "color": "#E87722",
        "is_hub": False,
        "aliases": ("gagnoa",),
    },
    {
        "key": "abengourou",
        "name": "Abengourou",
        "svg_x": 825,
        "svg_y": 642,
        "label_x": 798,
        "label_y": 636,
        "anchor": "end",
        "color": "#10B981",
        "is_hub": False,
        "aliases": ("abengourou",),
    },
    {
        "key": "grand-bassam",
        "name": "Grand-Bassam",
        "svg_x": 815,
        "svg_y": 878,
        "label_x": 842,
        "label_y": 888,
        "anchor": "start",
        "color": "#10B981",
        "is_hub": False,
        "aliases": ("grand-bassam", "grand bassam", "bassam", "assinie"),
    },
]


def _norm_ci_text(val: str) -> str:
    import unicodedata

    raw = unicodedata.normalize("NFKD", str(val or ""))
    return "".join(ch for ch in raw if not unicodedata.combining(ch)).lower().strip()


def _match_ci_city(raw_text: str) -> str:
    import re

    norm = _norm_ci_text(raw_text)
    if not norm:
        return ""
    for city in _CI_VITRINE_CITIES:
        for alias in city["aliases"]:
            if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", norm):
                return city["key"]
    return ""


def _fmt_int_fr(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")


def _relative_fr(dt) -> str:
    if not dt:
        return "récemment"
    delta = timezone.now() - dt
    secs = max(0, int(delta.total_seconds()))
    if secs < 90:
        return "à l'instant"
    if secs < 3600:
        return f"il y a {secs // 60} min"
    if secs < 86400:
        return f"il y a {secs // 3600} h"
    days = secs // 86400
    if days <= 30:
        return f"il y a {days} j"
    return "récemment"


def _build_vitrine_live_metrics() -> dict:
    """Agrege en temps reel les vraies statistiques, villes actives et flux anonymises pour la Vitrine."""
    from django.core.cache import cache as _cache

    ckey = "babifix:public_vitrine_live_metrics:v1"
    cached = _cache.get(ckey)
    if cached is not None:
        return cached

    valid_provs = list(
        Provider.objects.filter(statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False)
        .values("id", "ville", "commune_rattachement", "average_rating", "rating_count")
    )
    providers_count = len(valid_provs)

    all_res = list(
        Reservation.objects.select_related("assigned_provider__category")
        .order_by("-created_at", "-id")
        .values(
            "id",
            "title",
            "statut",
            "address_ville",
            "address_quartier",
            "address_label",
            "created_at",
            "assigned_provider__ville",
            "assigned_provider__commune_rattachement",
            "assigned_provider__category__nom",
        )
    )
    active_res = [r for r in all_res if r["statut"] not in ("Annulee", "CANCELLED")]
    reservations_total = len(active_res)
    reservations_completed = sum(1 for r in active_res if r["statut"] in ("Terminee", "DONE"))
    reservations_in_progress = sum(
        1
        for r in active_res
        if r["statut"] not in ("Terminee", "DONE", "Litige")
    )
    disputes_count = Dispute.objects.count()
    categories_count = Category.objects.filter(actif=True, is_deleted=False).count()

    # Calcul note moyenne reelle (Rating, puis repli notes agregées Provider)
    r_agg = Rating.objects.aggregate(avg=Avg("note"), cnt=Count("id"))
    rating_count = int(r_agg.get("cnt") or 0)
    if rating_count > 0:
        rating_avg = round(float(r_agg.get("avg") or 0.0), 1)
        satisfied_cnt = Rating.objects.filter(note__gte=4).count()
        satisfaction_pct = int(round((satisfied_cnt / rating_count) * 100))
    else:
        rated_provs = [p for p in valid_provs if int(p.get("rating_count") or 0) > 0]
        if rated_provs:
            total_rc = sum(int(p["rating_count"]) for p in rated_provs)
            rating_avg = round(
                sum(float(p["average_rating"] or 0) * int(p["rating_count"]) for p in rated_provs) / total_rc,
                1,
            )
            rating_count = total_rc
            satisfaction_pct = int(round(min(100, (rating_avg / 5.0) * 100)))
        else:
            rating_avg = None
            satisfaction_pct = None

    # Comptage par ville sur la carte CI
    city_buckets = {
        c["key"]: {
            "key": c["key"],
            "name": c["name"],
            "svg_x": c["svg_x"],
            "svg_y": c["svg_y"],
            "label_x": c["label_x"],
            "label_y": c["label_y"],
            "anchor": c["anchor"],
            "color": c["color"],
            "is_hub": c["is_hub"],
            "providers_count": 0,
            "reservations_count": 0,
            "active_count": 0,
        }
        for c in _CI_VITRINE_CITIES
    }

    for p in valid_provs:
        ck = _match_ci_city(f"{p.get('ville') or ''} {p.get('commune_rattachement') or ''}")
        if ck and ck in city_buckets:
            city_buckets[ck]["providers_count"] += 1

    for r in active_res:
        ck = _match_ci_city(
            f"{r.get('address_ville') or ''} {r.get('address_quartier') or ''} "
            f"{r.get('address_label') or ''} {r.get('assigned_provider__ville') or ''} "
            f"{r.get('assigned_provider__commune_rattachement') or ''}"
        )
        if ck and ck in city_buckets:
            city_buckets[ck]["reservations_count"] += 1
            if r["statut"] not in ("Terminee", "DONE"):
                city_buckets[ck]["active_count"] += 1

    cities_out = []
    for c in _CI_VITRINE_CITIES:
        b = city_buckets[c["key"]]
        score = b["providers_count"] * 2 + b["reservations_count"]
        has_act = score > 0
        if not b["is_hub"] and not has_act:
            continue
        if score >= 15:
            intensity = "high"
            pulse_sec = 1.6
        elif score >= 4:
            intensity = "medium"
            pulse_sec = 2.2
        elif score >= 1:
            intensity = "low"
            pulse_sec = 2.8
        else:
            intensity = "standby"
            pulse_sec = 0
        b["has_activity"] = has_act
        b["intensity"] = intensity
        b["pulse_sec"] = pulse_sec
        cities_out.append(b)

    active_cities_count = sum(1 for c in cities_out if c["has_activity"])

    # Taux de fiabilite sans litige reel si aucun avis client en base
    if satisfaction_pct is not None:
        kpi4_label = "Clients satisfaits"
        kpi4_value = f"{satisfaction_pct} %"
        kpi4_gauge = satisfaction_pct
        kpi4_sub = f"Basé sur {rating_count} avis vérifié(s)"
    else:
        no_dispute_pct = (
            max(0, min(100, int(round(((reservations_total - disputes_count) / reservations_total) * 100))))
            if reservations_total > 0
            else 100
        )
        kpi4_label = "Missions sans litige"
        kpi4_value = f"{no_dispute_pct} %"
        kpi4_gauge = no_dispute_pct
        kpi4_sub = f"{max(0, reservations_total - disputes_count)} / {reservations_total} dossiers conformes"

    if rating_avg is not None:
        kpi3_value = f"{rating_avg:.1f} / 5".replace(".", ",")
        kpi3_stars = max(1, min(5, int(round(rating_avg))))
        kpi3_sub = f"{rating_count} avis client(s)"
    else:
        kpi3_value = "-- / 5"
        kpi3_stars = 0
        kpi3_sub = "Avis ouverts après mission"

    kpis = [
        {
            "label": "Prestataires vérifiés",
            "value": _fmt_int_fr(providers_count),
            "numeric": providers_count,
            "kind": "providers",
            "sub": f"Identité CNI contrôlée · {active_cities_count} ville(s)",
        },
        {
            "label": "Missions & demandes",
            "value": _fmt_int_fr(reservations_total),
            "numeric": reservations_total,
            "kind": "services",
            "sub": f"{reservations_completed} terminée(s) · {reservations_in_progress} en suivi",
        },
        {
            "label": "Note moyenne client",
            "value": kpi3_value,
            "numeric": rating_avg or 0,
            "kind": "rating",
            "stars": kpi3_stars,
            "sub": kpi3_sub,
        },
        {
            "label": kpi4_label,
            "value": kpi4_value,
            "numeric": kpi4_gauge,
            "kind": "satisfaction",
            "gauge_pct": kpi4_gauge,
            "sub": kpi4_sub,
        },
    ]

    # Flux d'activite anonymise (Loi CI 2013-450 : aucun nom personnel ni rue)
    _status_fr = {
        "Terminee": "Terminée",
        "DONE": "Terminée",
        "Confirmee": "Confirmée",
        "INTERVENTION_EN_COURS": "Intervention en cours",
        "En cours": "En cours",
        "DEVIS_ACCEPTE": "Devis accepté",
        "DEVIS_ENVOYE": "Devis envoyé",
        "DEVIS_EN_COURS": "Devis en préparation",
        "VISITE_DIAGNOSTIC": "Visite programmée",
        "DEMANDE_ENVOYEE": "Demandée",
        "En attente": "Demandée",
    }
    _communes_label = (
        ("cocody", "Cocody"), ("plateau", "Plateau"), ("marcory", "Marcory"),
        ("yopougon", "Yopougon"), ("abobo", "Abobo"), ("treichville", "Treichville"),
        ("koumassi", "Koumassi"), ("adjame", "Adjamé"), ("bingerville", "Bingerville"),
        ("port-bouet", "Port-Bouët"), ("yamoussoukro", "Yamoussoukro"),
        ("bouake", "Bouaké"), ("korhogo", "Korhogo"), ("san-pedro", "San-Pédro"),
        ("man", "Man"), ("daloa", "Daloa"), ("gagnoa", "Gagnoa"),
    )
    live_feed = []
    for r in active_res[:10]:
        cat_nom = (r.get("assigned_provider__category__nom") or "").strip()
        if not cat_nom:
            raw_t = (r.get("title") or "").split("·")[0].strip()
            low_t = _norm_ci_text(raw_t)
            if raw_t and "e2e" not in low_t and len(raw_t) <= 44:
                cat_nom = raw_t
            else:
                cat_nom = "Intervention à domicile"
        loc_blob = _norm_ci_text(
            f"{r.get('address_quartier') or ''} {r.get('address_ville') or ''} "
            f"{r.get('address_label') or ''} {r.get('assigned_provider__ville') or ''}"
        )
        zone_lbl = ""
        for alias, nice in _communes_label:
            if alias in loc_blob:
                zone_lbl = nice
                break
        city_key = _match_ci_city(loc_blob) or "abidjan"
        city_name = next((c["name"] for c in _CI_VITRINE_CITIES if c["key"] == city_key), "Côte d'Ivoire")
        if zone_lbl and zone_lbl != city_name:
            place = f"{zone_lbl} ({city_name})"
        else:
            place = zone_lbl or city_name
        st_lbl = _status_fr.get(r["statut"], "En suivi")
        age_lbl = _relative_fr(r.get("created_at"))
        live_feed.append(
            {
                "text": f"{cat_nom} · {place} · {st_lbl} {age_lbl}",
                "city_key": city_key,
                "city_name": city_name,
                "status": st_lbl,
            }
        )

    if not live_feed:
        live_feed = [
            {
                "text": f"Réseau actif en Côte d'Ivoire · {_fmt_int_fr(providers_count)} prestataire(s) vérifié(s) prêts à intervenir",
                "city_key": "abidjan",
                "city_name": "Abidjan",
                "status": "Actif",
            }
        ]

    payload = {
        "stats": {
            "providers_count": providers_count,
            "reservations_total": reservations_total,
            "reservations_completed": reservations_completed,
            "reservations_in_progress": reservations_in_progress,
            "categories_count": categories_count,
            "rating_avg": rating_avg,
            "rating_count": rating_count,
            "satisfaction_pct": satisfaction_pct,
            "active_cities_count": active_cities_count,
        },
        "kpis": kpis,
        "cities": cities_out,
        "live_feed": live_feed,
        "updated_at": timezone.now().isoformat(),
    }
    _cache.set(ckey, payload, 15)
    return payload


@require_GET
def api_public_vitrine(request):
    _bootstrap_data()

    def g(key):
        o = SiteContent.objects.filter(key=key).first()
        return (o.value if o else "") or ""

    faq_obj = SiteContent.objects.filter(key="faq").first()
    faq = faq_obj.json_value if faq_obj and faq_obj.json_value else []
    live = _build_vitrine_live_metrics()

    return JsonResponse(
        {
            "hero_title": g("hero_title"),
            "hero_subtitle": g("hero_subtitle"),
            "store_ios_url": g("store_ios_client"),
            "store_android_url": g("store_android_client"),
            "store_prestataire_ios_url": g("store_ios_prestataire"),
            "store_prestataire_android_url": g("store_android_prestataire"),
            "contact_admin_email": g("contact_admin_email"),
            "faq": faq,
            "content": {},
            "stats": live["stats"],
            "kpis": live["kpis"],
            "cities": live["cities"],
            "live_feed": live["live_feed"],
            "updated_at": live["updated_at"],
        }
    )


@require_GET
@require_api_auth(["client", "admin"])
def api_client_home(request):
    _bootstrap_data()
    clat = request.GET.get("lat")
    clon = request.GET.get("lon")
    from .services.platform_config_service import get_dynamic_tier_configs

    _tier_cfgs = get_dynamic_tier_configs()
    _all_valid_providers = list(
        Provider.objects.filter(statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False)
        .select_related("category", "user")
        .defer(*PROVIDER_HEAVY_B64_FIELDS)
    )
    services = _services_from_db(
        request,
        client_lat=clat,
        client_lon=clon,
        providers=_all_valid_providers,
        tier_configs=_tier_cfgs,
    )
    uid = request.api_user_id
    user = User.objects.filter(id=uid).first()
    client_name = (user.get_full_name() or user.username) if user else ""
    reservations = []
    # Gating fiabilité (Phase 4)  :  calculé une fois (même client pour toutes
    # les lignes). False si gating désactivé (défaut).
    try:
        from .services.reliability_service import ReliabilityService
        _prepaiement_requis = ReliabilityService.client_prepaiement_requis(uid)
    except Exception:
        _prepaiement_requis = False

    # Scope strict au client authentifie (client_user_id) pour eviter toute
    # fuite de reservations d'autres comptes partageant le meme libelle "client".
    _res_list = list(
        Reservation.objects.filter(
            Q(client_user_id=uid)
            | (Q(client_user_id__isnull=True) & Q(client=client_name))
        )
        .select_related("assigned_provider")
        .distinct()
        .order_by("-id")[:50]
    )
    _res_ids = [r.id for r in _res_list]
    _rated_res_ids = (
        set(Rating.objects.filter(reservation_id__in=_res_ids).values_list("reservation_id", flat=True))
        if _res_ids
        else set()
    )
    _paid_res_ids = (
        set(
            Payment.objects.filter(
                reservation_id__in=_res_ids, etat=Payment.State.COMPLETE
            ).values_list("reservation_id", flat=True)
        )
        if _res_ids
        else set()
    )
    _devis_by_res_id = {}
    if _res_ids:
        for _dv in (
            Devis.objects.filter(reservation_id__in=_res_ids, est_estimation=False)
            .exclude(statut=Devis.Statut.REFUSE)
            .order_by("reservation_id", "-created_at")
        ):
            if _dv.reservation_id not in _devis_by_res_id:
                _devis_by_res_id[_dv.reservation_id] = _dv

    def _push_reservation_row(item):
        has_rating = item.id in _rated_res_ids
        can_rate = (
            item.statut == "Terminee" and item.client_user_id == uid and not has_rating
        )
        # « Quand » = créneau/disponibilité choisi par le client. Repli propre
        # selon l'état (terminée → date de fin, sinon « Dès que possible »).
        _when_label = (item.disponibilites_client or "").strip()
        if not _when_label:
            if item.prestation_terminee_at:
                _when_label = "Terminée le " + item.prestation_terminee_at.strftime(
                    "%d/%m/%Y"
                )
            else:
                _when_label = "Dès que possible"
        _display_amount = item.montant
        _devis_montant = None
        _active_devis = _devis_by_res_id.get(item.id)
        if _active_devis is not None and (_active_devis.total_ttc or 0) > 0:
            _devis_montant = _active_devis.total_ttc
            if not _display_amount or Decimal(str(_display_amount)) <= 0:
                _display_amount = _devis_montant
        reservations.append(
            {
                "id": int(item.id),
                "reference": item.reference,
                "title": item.reference,
                # Vrai intitulé de la prestation + nom du prestataire affecté →
                # affichés sur la carte client (avant on ne voyait que la réf).
                "service_title": (item.title or "").strip(),
                "provider_name": (
                    (item.assigned_provider.nom if item.assigned_provider else None)
                    or item.prestataire
                    or ""
                ),
                "when_label": _when_label,
                # Date prévue choisie par le client (affichée sur la carte).
                "scheduled_date": (
                    item.scheduled_date.isoformat()
                    if item.scheduled_date
                    else None
                ),
                "amount": _display_amount,
                "devis_montant": _devis_montant,
                "status": item.statut,
                "payment_type": item.payment_type,
                "mobile_money_operator": item.mobile_money_operator or "",
                "cash_flow_status": item.cash_flow_status,
                # Montant réellement en séquestre (payé en ligne, pas encore
                # libéré) → permet d'afficher « Bloqué » exact côté client.
                "montant_verse": float(item.montant_verse or 0),
                "funds_released": bool(item.funds_released_at),
                "can_rate": can_rate,
                "rated": has_rating,
                "client_message": (item.client_message or "")[:500],
                "demande_type": item.demande_type or "",
                "demande_type_label": item.get_demande_type_display() if item.demande_type else "",
                "audio_probleme": item.audio_probleme or "",
                "audio_probleme_transcript": getattr(item, "audio_probleme_transcript", "") or "",
                "video_probleme": item.video_probleme or "",
                "reponses_exigences": item.reponses_exigences or {},
                "caution_montant": float(item.caution_montant or 0),
                "caution_motif": item.caution_motif or "",
                "caution_payee": bool(item.caution_payee),
                "visite_effectuee": bool(item.visite_effectuee),
                "intervention_started_at": item.intervention_started_at.isoformat()
                if item.intervention_started_at
                else None,
                "prestation_terminee_at": item.prestation_terminee_at.isoformat()
                if item.prestation_terminee_at
                else None,
                "client_confirme_prestation_at": item.client_confirme_prestation_at.isoformat()
                if item.client_confirme_prestation_at
                else None,
                "dispute_ouverte": bool(item.dispute_ouverte),
                # ORDRE MÉTIER : le client CONFIRME les travaux D'ABORD (il vérifie
                # que c'est bien fait), PUIS il paie le solde. « Confirmer » apparaît
                # donc dès que le presta a terminé, tant que le client n'a pas encore
                # confirmé  :  y compris si un solde Mobile Money reste dû.
                "can_confirm_service": item.statut in ("En attente client", "Terminee")
                and item.client_user_id == uid
                and not item.client_confirme_prestation_at,
                "can_pay": item.statut == "Terminee"
                and bool(item.client_confirme_prestation_at)
                and item.id not in _paid_res_ids,
                "can_view_devis": item.statut == "DEVIS_ENVOYE"
                and item.client_user_id == uid,
                "can_accept_devis": item.statut == "DEVIS_ENVOYE"
                and item.client_user_id == uid,
                "can_pay_deposit": item.statut == "DEVIS_ACCEPTE"
                and item.client_user_id == uid
                and not item.acompte_valide,
                # Caution de visite de diagnostic (Phase 3).
                "caution_montant": float(item.caution_montant or 0),
                "caution_motif": item.caution_motif or "",
                "caution_payee": bool(item.caution_payee),
                "visite_effectuee": bool(item.visite_effectuee),
                "can_pay_caution": item.statut == "VISITE_DIAGNOSTIC"
                and item.client_user_id == uid
                and (item.caution_montant or 0) > 0
                and not item.caution_payee,
                # Gating fiabilité (Phase 4)  :  surface uniquement (non bloquant
                # tant que l'app n'en tient pas compte). False si gating inactif.
                "prepaiement_requis": _prepaiement_requis,
                # MM : le solde 70 % se paie APRÈS la confirmation des travaux
                # (ordre métier : vérifier puis payer). Le paiement du solde
                # déclenche la libération des fonds au prestataire.
                "can_pay_remainder": item.statut in ("En attente client", "Terminee")
                and item.client_user_id == uid
                and bool(item.client_confirme_prestation_at)
                and item.acompte_valide
                and not item.solde_valide
                and (item.montant_restant or 0) > 0
                and item.payment_type == "MOBILE_MONEY",
                "need_cash_remainder": item.statut in ("En attente client", "Terminee")
                and item.client_user_id == uid
                and item.acompte_valide
                and not item.solde_valide
                and item.payment_type == "ESPECES",
                "receipt_available": item.solde_valide,
                "latitude": item.latitude,
                "longitude": item.longitude,
                "address_label": (item.address_label or "")[:500],
                "address_street": (item.address_street or "")[:200],
                "address_quartier": (item.address_quartier or "")[:120],
                "address_ville": (item.address_ville or "")[:120],
                "address_pays": (item.address_pays or "")[:80],
                "address_repere": (item.address_repere or "")[:300],
                "address_is_approximate": item.address_is_approximate,
            }
        )

    for item in _res_list:
        _push_reservation_row(item)
    news = [
        {"title": item.title, "subtitle": item.time}
        for item in Notification.objects.all()[:6]
    ]
    actualites = [
        _actualite_to_json(request, a, summary=True)
        for a in Actualite.objects.filter(
            publie=True, cible__in=["client", "tous"]
        ).order_by("-date_publication")[:12]
    ]
    payment_methods = [
        {"id": mid, "label": label, "logo_url": _static_absolute(request, path)}
        for mid, path, label in PAYMENT_METHOD_STATIC
    ]
    recent_providers = []
    _scored_providers = []
    for p in _all_valid_providers:
        dist_km = _provider_distance_km(clat, clon, p)
        elite = _compute_provider_elite_profile(p, dist_km, tier_configs=_tier_cfgs)
        _scored_providers.append((p, dist_km, elite))

    # Tri intelligent : Disponibles en premier, puis Score d'Elite decroissant
    # (Abonnement Gold/Silver + Certification + Palier + Note ★ + Proximite bonifiee)
    _scored_providers.sort(
        key=lambda row: (
            0 if row[0].disponible else 1,
            -row[2]["elite_score"],
            row[2]["effective_distance_km"],
            -int(row[0].id),
        )
    )

    for p, dist_km, elite in _scored_providers[:12]:
        recent_providers.append(
            {
                "id": int(p.id),
                "nom": p.nom,
                "specialite": p.specialite,
                "ville": p.ville,
                "image_url": _safe_photo_url(p.photo_portrait_url or "", request),
                "category_nom": (p.category.nom if p.category_id else "") or "",
                "category_icone_url": _category_icon_url(
                    request, p.category if p.category_id else None
                )
                if p.category_id
                else "",
                "tarif_horaire": float(p.tarif_horaire)
                if p.tarif_horaire is not None
                else None,
                "disponible": p.disponible,
                "distance_km": dist_km,
                "premium_tier": elite["premium_tier"],
                "premium_badge": elite["premium_badge"],
                "average_rating": elite["average_rating"],
                "rating_count": elite["rating_count"],
                "is_certified": elite["is_certified"],
                "palier": elite["palier"],
                "palier_label": elite["palier_label"],
                "plafond_intervention_fcfa": elite["plafond_intervention_fcfa"],
                "elite_score": elite["elite_score"],
            }
        )
    site = SiteContent.objects.filter(key="contact_admin_email").first()
    contact_admin = (site.value or "").strip() if site else ""
    from .views_verify import build_wallet_qr_url
    from .models import DigitalContract as _DC_me, PlatformConfig as _PC_me

    verify_qr = build_wallet_qr_url("client", uid, request=request) if uid else ""
    return JsonResponse(
        {
            "services": services,
            "reservations": reservations,
            "news": news,
            "actualites": actualites,
            "payment_methods": payment_methods,
            "recent_providers": recent_providers,
            "contact_admin_email": contact_admin,
            "verify_qr_url": verify_qr,
        }
    )


@require_GET
@require_api_auth(["client", "prestataire", "admin"])
def api_client_actualites(request):
    _bootstrap_data()
    audience = (request.GET.get("cible") or "").strip().lower()
    qs = Actualite.objects.filter(publie=True)
    if audience == "client":
        qs = qs.filter(cible__in=["client", "tous"])
    elif audience == "prestataire":
        qs = qs.filter(cible__in=["prestataire", "tous"])
    rows = [
        _actualite_to_json(request, a, summary=True)
        for a in qs.order_by("-date_publication")
    ]
    return JsonResponse({"items": rows})


@require_GET
def api_public_actualites(request):
    """
    Variante publique (sans authentification)  :  retourne uniquement les
    actualités à cible 'tous' qui n'ont pas vocation à être réservées
    aux clients/prestataires inscrits. Permet aux visiteurs anonymes
    de voir les annonces publiques de BABIFIX sur l'écran « À la une ».
    """
    _bootstrap_data()
    qs = Actualite.objects.filter(publie=True, cible__in=["tous", ""])
    rows = [
        _actualite_to_json(request, a, summary=True)
        for a in qs.order_by("-date_publication")[:30]
    ]
    return JsonResponse({"items": rows})


@require_GET
@require_api_auth(["client", "prestataire", "admin"])
def api_client_actualite_detail(request, pk: int):
    _bootstrap_data()
    a = Actualite.objects.filter(pk=pk, publie=True).first()
    if not a:
        return JsonResponse({"error": "not_found"}, status=404)
    return JsonResponse({"item": _actualite_to_json(request, a, summary=False)})


@require_GET
def api_public_actualite_detail(request, pk: int):
    """
    Variante publique (sans authentification) pour lire une actualité.
    Accessible aux visiteurs anonymes.
    """
    _bootstrap_data()
    a = Actualite.objects.filter(
        pk=pk, publie=True, cible__in=["tous", ""]
    ).first()
    if not a:
        return JsonResponse({"error": "not_found"}, status=404)
    return JsonResponse({"item": _actualite_to_json(request, a, summary=False)})


@require_GET
def api_public_provider_availability(request, provider_id):
    """Disponibilités publiques d'un prestataire (pour le calendrier client).

    Retourne les créneaux hebdomadaires, les périodes bloquées, et les
    21 prochains jours avec leur disponibilité (jour avec créneau + non bloqué).
    """
    from datetime import date, timedelta
    from .models import PrestataireAvailabilitySlot, PrestataireUnavailability

    prov = Provider.objects.filter(
        pk=provider_id, statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False
    ).first()
    if not prov:
        return JsonResponse({"error": "not_found"}, status=404)

    slots = list(
        PrestataireAvailabilitySlot.objects.filter(provider=prov, actif=True)
    )
    slots_by_day: dict[int, list] = {}
    for s in slots:
        slots_by_day.setdefault(s.jour_semaine, []).append(
            {
                "start": s.heure_debut.strftime("%H:%M"),
                "end": s.heure_fin.strftime("%H:%M"),
            }
        )
    for v in slots_by_day.values():
        v.sort(key=lambda x: x["start"])

    periods = list(PrestataireUnavailability.objects.filter(provider=prov))

    def _blocked(d):
        return any(p.date_debut <= d <= p.date_fin for p in periods)

    today = date.today()
    days = []
    for i in range(21):
        d = today + timedelta(days=i)
        wd = d.weekday()  # 0 = lundi
        day_slots = slots_by_day.get(wd, [])
        blocked = _blocked(d)
        days.append(
            {
                "date": d.isoformat(),
                "weekday": wd,
                "available": bool(day_slots) and not blocked,
                "blocked": blocked,
                "slots": day_slots,
            }
        )

    return JsonResponse(
        {
            "provider_id": prov.id,
            "provider_nom": prov.nom,
            "has_availability": bool(slots),
            "weekly_slots": {str(k): v for k, v in slots_by_day.items()},
            "days": days,
        }
    )


def _geocode_ci_city(ville: str):
    """Géocode une ville ivoirienne → (lat, lon). Mis en cache 30 j (par ville).
    Renvoie un tuple, ou False si introuvable. Best-effort (jamais d'exception)."""
    from django.core.cache import cache

    key = "geocode_ci:" + ville.strip().lower()
    cached = cache.get(key)
    if cached is not None:
        return cached  # tuple (lat, lon) OU False (déjà tenté, introuvable)
    result = False
    try:
        import requests as _req

        r = _req.get(
            "https://nominatim.openstreetmap.org/search",
            params={
                "q": f"{ville}, Côte d'Ivoire",
                "format": "json",
                "limit": 1,
                "countrycodes": "ci",
            },
            headers={"User-Agent": "BABIFIX/1.0 backend"},
            timeout=4,
        )
        if r.status_code == 200:
            data = r.json()
            if data:
                result = (float(data[0]["lat"]), float(data[0]["lon"]))
    except Exception:
        result = False
    cache.set(key, result, 60 * 60 * 24 * 30)
    return result


def _ensure_provider_coordinates(provider) -> bool:
    """Si le prestataire n'a pas de GPS mais une ville, on géocode la ville et
    on sauvegarde les coords (une seule fois). Retourne True si un appel réseau
    de géocodage a réellement été fait (pour borner le budget par requête)."""
    if provider.latitude is not None and provider.longitude is not None:
        return False
    ville = (provider.ville or "").strip()
    if not ville:
        return False
    from django.core.cache import cache

    did_network = cache.get("geocode_ci:" + ville.lower()) is None
    coords = _geocode_ci_city(ville)
    if coords:
        provider.latitude, provider.longitude = coords[0], coords[1]
        try:
            provider.save(update_fields=["latitude", "longitude"])
        except Exception:
            pass
    return did_network


@require_GET
def api_public_provider_reviews(request, pk):
    """Avis publics d'un prestataire (note + commentaire), du plus récent au plus ancien."""
    qs = (
        Rating.objects.filter(provider_id=pk)
        .select_related("client")
        .order_by("-created_at")[:150]
    )
    # Nombre total d'avis par client (pour indiquer « a noté N prestations »
    # sans répéter le même commentaire en boucle).
    from collections import defaultdict
    client_counts = defaultdict(int)
    for r in qs:
        client_counts[r.client_id] += 1

    # Déduplication : on saute les DOUBLONS EXACTS (même client + même texte)  : 
    # typiquement quand le presta est revenu plusieurs fois. On garde les
    # commentaires DIFFÉRENTS du même client (prestations différentes).
    seen = set()
    reviews = []
    for r in qs:
        u = r.client
        author = ""
        if u:
            author = (u.first_name or "").strip() or u.username
        text = (r.commentaire or "").strip()
        key = (r.client_id, text.lower())
        if key in seen:
            continue
        seen.add(key)
        reviews.append(
            {
                "author": author or "Client",
                "rate": int(r.note or 0),
                "text": text,
                "date": r.created_at.isoformat() if r.created_at else "",
                # Combien de prestations ce client a notées chez ce presta
                # (> 1 ⇒ l'app peut afficher « client fidèle · N avis »).
                "client_reviews": client_counts.get(r.client_id, 1),
            }
        )
        if len(reviews) >= 50:
            break
    return JsonResponse({"reviews": reviews, "count": len(reviews)})


@require_api_auth(["client", "admin"])
@require_GET
def api_client_check_duplicate(request):
    """Pré-vérifie un doublon de réservation AVANT création :
    - même prestataire, réservation active → blocage strict ;
    - même catégorie chez un autre prestataire → avertissement.
    """
    uid = request.api_user_id
    provider_id = request.GET.get("provider_id")
    _TERMINAL = ("Terminee", "Annulee")
    dup_provider = None
    dup_category = None
    if provider_id and str(provider_id).isdigit():
        prov = Provider.objects.filter(pk=int(provider_id)).select_related("category").first()
        if prov:
            existing = (
                Reservation.objects.filter(client_user_id=uid, assigned_provider=prov)
                .exclude(statut__in=_TERMINAL)
                .first()
            )
            if existing:
                dup_provider = {
                    "reference": existing.reference,
                    "provider": prov.nom,
                    "statut": existing.statut,
                }
            elif prov.category_id:
                other = (
                    Reservation.objects.filter(
                        client_user_id=uid,
                        assigned_provider__category_id=prov.category_id,
                    )
                    .exclude(statut__in=_TERMINAL)
                    .exclude(assigned_provider=prov)
                    .select_related("assigned_provider")
                    .first()
                )
                if other:
                    dup_category = {
                        "reference": other.reference,
                        "category": prov.category.nom if prov.category_id else "",
                        "provider": other.assigned_provider.nom
                        if other.assigned_provider_id
                        else (other.prestataire or ""),
                    }
    return JsonResponse(
        {"duplicate_provider": dup_provider, "duplicate_category": dup_category}
    )


def _geo_cap_km() -> float:
    """Retourne le plafond geographique strict (20 a 25 km, defaut 25 km)."""
    try:
        val = int(getattr(PlatformConfig.get_solo(), "matching_radius_km", 25) or 25)
    except Exception:
        val = 25
    return float(max(20, min(25, val)))


def _blur_provider_coords(lat, lon, provider_id, salt: str = "pub"):
    """Floute la position publique d'un prestataire dans un rayon de 300 a 500 m
    pour proteger son domicile sur les cartes publiques et pre-reservation.
    """
    if lat is None or lon is None:
        return None, None
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return None, None
    import hashlib
    digest = hashlib.sha256(
        f"bfx-blur:{provider_id}:{salt}:{timezone.localdate().isoformat()}".encode("utf-8")
    ).digest()
    raw_int = int.from_bytes(digest[:8], "big")
    dist_m = 300.0 + float(raw_int % 201)  # strictement dans [300, 500] metres
    angle_rad = math.radians((raw_int >> 12) % 360)
    d_lat = (dist_m * math.cos(angle_rad)) / 111320.0
    cos_lat = max(0.2, abs(math.cos(math.radians(lat_f))))
    d_lon = (dist_m * math.sin(angle_rad)) / (111320.0 * cos_lat)
    return round(lat_f + d_lat, 6), round(lon_f + d_lon, 6)


@require_GET
def api_public_providers(request):
    """
    Liste publique des prestataires (sans authentification).
    Recherche + filtres + cache O(1) versionne sur le catalogue standard.
    """
    from django.core.cache import cache
    from .perf_signals import get_catalog_cache_version

    q = (request.GET.get("q") or "").strip()
    category_id = request.GET.get("category")
    disponible_param = request.GET.get("disponible", "").lower()
    min_rating_param = request.GET.get("min_rating")
    lat = request.GET.get("lat")
    lon = request.GET.get("lon")
    radius = request.GET.get("radius")
    ville_param = (request.GET.get("ville") or "").strip()
    sort_param = (request.GET.get("sort", "rating") or "rating").strip().lower()

    pub_cache_key = None
    if not q and not ville_param:
        try:
            ver = get_catalog_cache_version()
            host = request.get_host()
            geo_key = "nogeo"
            if lat and lon:
                try:
                    geo_key = f"{round(float(lat), 2)}_{round(float(lon), 2)}_{radius or 'auto'}"
                except (ValueError, TypeError):
                    geo_key = "nogeo"
            pub_cache_key = (
                f"babifix:pub:prov:v{ver}:{host}:{category_id or 'all'}:"
                f"{disponible_param or 'any'}:{min_rating_param or '0'}:{sort_param}:{geo_key}"
            )
            cached_payload = cache.get(pub_cache_key)
            if cached_payload is not None:
                return JsonResponse(cached_payload)
        except Exception:
            pub_cache_key = None

    _bootstrap_data()
    qs = (
        Provider.objects.filter(statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False)
        .select_related("category")
        .defer(*PROVIDER_HEAVY_B64_FIELDS)
    )

    # Filtre catégorie
    if category_id and str(category_id).isdigit():
        qs = qs.filter(category_id=int(category_id))

    if ville_param:
        qs = qs.filter(Q(ville__icontains=ville_param))

    # Filtre disponibilité - PAR DÉFAUT: tous mais triés dispo'abord
    if disponible_param == "true":
        qs = qs.filter(disponible=True)
    elif disponible_param == "false":
        qs = qs.filter(disponible=False)
    else:
        # Par défaut: tous mais disponibles'abord (grisés en bas)
        qs = qs.order_by("-disponible")

    # Filtre note minimale
    if min_rating_param:
        try:
            min_r = float(min_rating_param)
            qs = qs.filter(average_rating__gte=min_r)
        except ValueError:
            pass

    # Filtre geographique strict (rayon max 20-25 km).
    max_cap_km = _geo_cap_km()
    PUB_RADIUS_STEPS = [5, 10, 15, 20, int(max_cap_km)]
    pub_is_adaptive = bool(lat and lon and (not radius or str(radius).lower() == "auto"))
    lat_f = lon_f = None

    if lat and lon and not ville_param:
        try:
            lat_f = float(lat)
            lon_f = float(lon)
            if pub_is_adaptive:
                approx_deg = max_cap_km / 111.0
                qs = qs.filter(
                    latitude__isnull=False,
                    longitude__isnull=False,
                    latitude__gte=lat_f - approx_deg,
                    latitude__lte=lat_f + approx_deg,
                    longitude__gte=lon_f - approx_deg,
                    longitude__lte=lon_f + approx_deg,
                )
            else:
                radius_km = min(float(radius), max_cap_km)
                lat_delta = radius_km / 111.0
                lon_delta = radius_km / (111.0 * abs(math.cos(math.radians(lat_f))))
                qs = qs.filter(
                    latitude__isnull=False,
                    longitude__isnull=False,
                    latitude__gte=lat_f - lat_delta,
                    latitude__lte=lat_f + lat_delta,
                    longitude__gte=lon_f - lon_delta,
                    longitude__lte=lon_f + lon_delta,
                )
        except (ValueError, TypeError):
            lat_f = lon_f = None

    # Tri  :  on ne fait `order_by` ici QUE pour les modes non-distance, car le
    # tri par distance se fait après calcul Haversine en Python.
    # Boost de visibilité Abonnements (Gold ×1.6 -> rang 2, Silver ×1.3 -> rang 1, Standard -> rang 0).
    from django.db.models import Case, IntegerField, Value, When
    qs = qs.annotate(
        premium_rank=Case(
            When(is_premium=True, premium_tier="gold", then=Value(2)),
            When(is_premium=True, premium_tier="silver", then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        )
    )
    sort_param = (request.GET.get("sort", "rating") or "rating").strip().lower()
    if sort_param == "tarif_asc":
        qs = qs.order_by("tarif_horaire")
    elif sort_param == "tarif_desc":
        qs = qs.order_by("-tarif_horaire")
    elif sort_param == "distance":
        # Tri en Python plus bas. SQL : on garde l'ordre dispo'abord puis rating
        # comme stable secondary key au cas où la distance est nulle.
        qs = qs.order_by("-disponible", "-premium_rank", "-average_rating")
    else:
        qs = qs.order_by("-premium_rank", "-average_rating", "-rating_count")

    def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Distance Haversine en kilomètres entre deux points GPS."""
        r = 6371.0
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        dphi = math.radians(lat2 - lat1)
        dlmb = math.radians(lon2 - lon1)
        a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
        c = 2 * math.asin(min(1.0, math.sqrt(a)))
        return round(r * c, 2)

    from .services.intelligence_service import (
        SmartProviderScorer,
        compute_provider_query_match,
    )

    provider_list = list(qs)
    if q:
        matched = []
        for p in provider_list:
            qm = compute_provider_query_match(p, q)
            if qm >= 22.0:
                matched.append((p, qm))
        provider_list = [p for p, _ in matched]
        q_scores = {p.id: qm for p, qm in matched}
    else:
        q_scores = {}

    metrics_map = SmartProviderScorer.collect_operational_metrics(
        [p.id for p in provider_list]
    )

    from .services.platform_config_service import get_dynamic_tier_configs

    _tier_cfgs = get_dynamic_tier_configs()
    items = []
    # Pas d appel reseau Nominatim bloquant dans le catalogue public :
    # si des coordonnees sont deja en cache local pour la ville, on les applique en O(1).
    for p in provider_list:
        if (p.latitude is None or p.longitude is None) and (p.ville or "").strip():
            cached_geo = cache.get("geocode_ci:" + p.ville.strip().lower())
            if isinstance(cached_geo, (list, tuple)) and len(cached_geo) == 2:
                p.latitude, p.longitude = cached_geo[0], cached_geo[1]

        uid = p.user_id

        # Distance client -> prestataire (None si l'un des deux n'a pas de GPS).
        distance_km = None
        if (
            lat_f is not None
            and lon_f is not None
            and p.latitude is not None
            and p.longitude is not None
        ):
            try:
                distance_km = _haversine_km(
                    lat_f, lon_f, float(p.latitude), float(p.longitude)
                )
            except (TypeError, ValueError):
                distance_km = None

        qm_score = q_scores.get(p.id, 0.0)
        elite = _compute_provider_elite_profile(
            p,
            distance_km,
            metrics=metrics_map.get(p.id),
            query_match_score=qm_score,
            tier_configs=_tier_cfgs,
        )
        items.append(
            {
                "id": int(p.id),
                "nom": p.nom,
                "specialite": p.specialite,
                "ville": p.ville,
                "bio": p.bio[:200] if p.bio else "",
                "years_experience": int(p.years_experience or 0),
                "user_id": int(uid) if uid else None,
                "can_message": uid is not None,
                "average_rating": elite["average_rating"],
                "bayesian_rating": elite["bayesian_rating"],
                "rating_count": elite["rating_count"],
                "tarif_horaire": float(p.tarif_horaire)
                if p.tarif_horaire is not None
                else None,
                "disponible": p.disponible,
                "category_nom": (p.category.nom if p.category_id else "") or "",
                "category_icone_slug": (p.category.icone_slug or "").strip()
                if p.category_id
                else "",
                "category_icone_url": _category_icon_url(
                    request, p.category if p.category_id else None
                )
                if p.category_id
                else "",
                "has_portfolio": bool(p.portfolio_photos),
                "photo_portrait_url": _safe_photo_url(p.photo_portrait_url or "", request),
                "image_url": _safe_photo_url(p.photo_portrait_url or "", request),
                "premium_tier": elite["premium_tier"],
                "premium_badge": elite["premium_badge"],
                "is_certified": elite["is_certified"],
                "palier": elite["palier"],
                "palier_label": elite["palier_label"],
                "plafond_intervention_fcfa": elite["plafond_intervention_fcfa"],
                "elite_score": elite["elite_score"],
                "fiabilite_score": elite["fiabilite_score"],
                "active_jobs": elite["active_jobs"],
                "completed_jobs": elite["completed_jobs"],
                "avg_response_min": elite["avg_response_min"],
                "trust_reasons": elite["trust_reasons"],
                "query_match_score": qm_score,
                "_eff_dist": elite["effective_distance_km"],
                # Coordonnees floutees (300-500 m) pour proteger le domicile.
                "latitude": _blur_provider_coords(p.latitude, p.longitude, p.id, "pub")[0],
                "longitude": _blur_provider_coords(p.latitude, p.longitude, p.id, "pub")[1],
                "coords_blurred": bool(p.latitude is not None and p.longitude is not None),
                "blur_radius_m": 400 if (p.latitude is not None and p.longitude is not None) else 0,
                "distance_km": distance_km,
                "regime_kyc": (getattr(p.category, "regime_kyc", "STANDARD_TERRAIN") if p.category_id else "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
                "casier_verifie": bool(
                    getattr(p, "casier_judiciaire_url", "")
                    and (p.statut == Provider.Status.VALID or p.kyc_status == "approved")
                ),
            }
        )

    # Tri intelligent :
    # - Si distance : distance effective (incluant bonus rayon Gold 5km / Silver 3km) puis score d'élite
    # - Si tarif_asc / tarif_desc : conserve l'ordre SQL par tarif
    # - Par défaut (rating / elite / recommended) : disponibles d'abord, puis score d'élite composite
    if sort_param == "distance" and lat_f is not None and lon_f is not None:
        items.sort(
            key=lambda it: (
                0 if it.get("disponible") else 1,
                it.get("_eff_dist", 9999.0),
                -1 * float(it.get("elite_score") or 0.0),
            )
        )
    elif sort_param not in ("tarif_asc", "tarif_desc"):
        items.sort(
            key=lambda it: (
                0 if it.get("disponible") else 1,
                -1 * float(it.get("elite_score") or 0.0),
                it.get("_eff_dist", 9999.0),
            )
        )
    for it in items:
        it.pop("_eff_dist", None)

    # Rayon strict 20-25 km : si aucun artisan dans les 25 km, declencher capture differee.
    radius_used = None
    out_of_zone = False
    if pub_is_adaptive and lat_f is not None and lon_f is not None and not ville_param:
        gps_items = [
            it for it in items
            if it.get("distance_km") is not None and it["distance_km"] <= max_cap_km
        ]
        for step in PUB_RADIUS_STEPS:
            within = [it for it in gps_items if it["distance_km"] <= step]
            if within:
                radius_used = step
                items = within
                break
        if radius_used is None:
            radius_used = int(max_cap_km)
            items = []
            out_of_zone = True
    elif lat_f is not None and lon_f is not None:
        try:
            radius_used = min(float(radius), max_cap_km) if radius else max_cap_km
        except (ValueError, TypeError):
            radius_used = max_cap_km
        if not ville_param:
            items = [
                it for it in items
                if it.get("distance_km") is not None and it["distance_km"] <= radius_used
            ]
            out_of_zone = len(items) == 0

    payload_out = {
        "providers": items,
        "count": len(items),
        "radius_used": radius_used,
        "radius_adaptive": pub_is_adaptive,
        "radius_steps": PUB_RADIUS_STEPS,
        "max_radius_km": int(max_cap_km),
        "out_of_zone": out_of_zone,
        "deferred_capture": out_of_zone,
    }
    if pub_cache_key:
        try:
            cache.set(pub_cache_key, payload_out, 30)
        except Exception:
            pass
    return JsonResponse(payload_out)


@require_GET
@require_api_auth(["client", "admin"])
def api_client_prestataires(request):
    """
    Recherche + filtres prestataires.
    Params GET :
      q           :  recherche textuelle (nom, spécialité, ville)
      category    :  id catégorie
      disponible  :  true/false
      min_rating  :  note minimale (0.0 : 5.0)
      max_tarif   :  tarif horaire maximum
      sort        :  'rating' | 'tarif_asc' | 'tarif_desc' (défaut : rating desc)
    """
    _bootstrap_data()
    qs = (
        Provider.objects.filter(statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False)
        .select_related("category")
        .defer(*PROVIDER_HEAVY_B64_FIELDS)
    )
    # Filtre textuel intelligent (sans filtrer strictement en SQL si fautes/symptomes)
    q = (request.GET.get("q") or "").strip()
    ville_param = (request.GET.get("ville") or "").strip()
    if ville_param:
        qs = qs.filter(Q(ville__icontains=ville_param))
    # Filtre geolocalisation strict : rayon borne entre 20 et 25 km max (defaut 25 km).
    lat = request.GET.get("lat")
    lon = request.GET.get("lon")
    radius_km = request.GET.get("radius_km")
    max_cap_km = _geo_cap_km()
    RADIUS_STEPS_KM = [5, 10, 15, 20, int(max_cap_km)]
    is_adaptive = bool(lat and lon and (not radius_km or str(radius_km).lower() == "auto"))
    if lat and lon and not ville_param:
        try:
            client_lat = float(lat)
            client_lon = float(lon)
            effective_cap = max_cap_km if is_adaptive else min(float(radius_km), max_cap_km)
            approx_deg = effective_cap / 111.0
            qs = qs.filter(
                latitude__isnull=False,
                longitude__isnull=False,
                latitude__gte=client_lat - approx_deg,
                latitude__lte=client_lat + approx_deg,
                longitude__gte=client_lon - approx_deg,
                longitude__lte=client_lon + approx_deg,
            )
        except (ValueError, TypeError):
            pass

    # Filtre catégorie
    category_id = request.GET.get("category")
    if category_id and str(category_id).isdigit():
        qs = qs.filter(category_id=int(category_id))
    # Filtre disponibilité
    disponible_param = request.GET.get("disponible", "").lower()
    if disponible_param == "true":
        qs = qs.filter(disponible=True)
    elif disponible_param == "false":
        qs = qs.filter(disponible=False)
    # Filtre note minimale
    min_rating_param = request.GET.get("min_rating")
    if min_rating_param:
        try:
            min_r = float(min_rating_param)
            qs = qs.filter(average_rating__gte=min_r)
        except ValueError:
            pass
    # Filtre tarif maximum
    max_tarif_param = request.GET.get("max_tarif")
    if max_tarif_param:
        try:
            max_t = float(max_tarif_param)
            qs = qs.filter(tarif_horaire__lte=max_t)
        except ValueError:
            pass
    # Rang premium : Gold (2) > Silver (1) > Standard (0)  :  mise en avant des abonnés
    from django.db.models import Case, When, Value, IntegerField
    qs = qs.annotate(
        premium_rank=Case(
            When(is_premium=True, premium_tier="gold", then=Value(2)),
            When(is_premium=True, premium_tier="silver", then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        )
    )
    # Tri (le premium est toujours mis en avant en tête de tri)
    sort_param = request.GET.get("sort", "rating")
    if sort_param == "tarif_asc":
        qs = qs.order_by("-premium_rank", "tarif_horaire")
    elif sort_param == "tarif_desc":
        qs = qs.order_by("-premium_rank", "-tarif_horaire")
    else:
        qs = qs.order_by("-premium_rank", "-average_rating", "-rating_count")

    # Préparer le calcul de distance Haversine
    import math as _math

    client_lat_f = None
    client_lon_f = None
    max_radius_f = None
    if lat and lon:
        try:
            client_lat_f = float(lat)
            client_lon_f = float(lon)
            # En mode adaptatif, ne jamais couper avant les paliers Python ;
            # sinon respecter le rayon explicite demande.
            max_radius_f = None if is_adaptive else float(radius_km)
        except (ValueError, TypeError):
            pass

    def haversine_km(lat1, lon1, lat2, lon2):
        R = 6371.0
        dlat = _math.radians(lat2 - lat1)
        dlon = _math.radians(lon2 - lon1)
        a = (
            _math.sin(dlat / 2) ** 2
            + _math.cos(_math.radians(lat1))
            * _math.cos(_math.radians(lat2))
            * _math.sin(dlon / 2) ** 2
        )
        return R * 2 * _math.atan2(_math.sqrt(a), _math.sqrt(1 - a))

    from .services.intelligence_service import (
        SmartProviderScorer,
        compute_provider_query_match,
    )

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(50, max(1, int(request.GET.get("page_size", 20))))
    except ValueError:
        page = 1
        page_size = 20

    provider_list = list(qs)
    if q:
        matched = []
        for p in provider_list:
            qm = compute_provider_query_match(p, q)
            if qm >= 22.0:
                matched.append((p, qm))
        provider_list = [p for p, _ in matched]
        q_scores = {p.id: qm for p, qm in matched}
    else:
        q_scores = {}

    metrics_map = SmartProviderScorer.collect_operational_metrics(
        [p.id for p in provider_list]
    )

    from django.core.cache import cache as _geo_cache

    items = []
    # Lookup O(1) depuis le cache geocode sans appel reseau Nominatim bloquant
    for p in provider_list:
        if (p.latitude is None or p.longitude is None) and (p.ville or "").strip():
            cached_geo = _geo_cache.get("geocode_ci:" + p.ville.strip().lower())
            if isinstance(cached_geo, (list, tuple)) and len(cached_geo) == 2:
                p.latitude, p.longitude = cached_geo[0], cached_geo[1]

        uid = p.user_id
        # Calcul distance si position dispo
        dist_km = None
        if client_lat_f is not None and client_lon_f is not None and p.latitude is not None and p.longitude is not None:
            try:
                dist_km = haversine_km(
                    client_lat_f, client_lon_f, float(p.latitude), float(p.longitude)
                )
                if max_radius_f and dist_km > max_radius_f:
                    continue
            except (ValueError, TypeError):
                pass

        qm_score = q_scores.get(p.id, 0.0)
        elite = _compute_provider_elite_profile(
            p,
            dist_km,
            metrics=metrics_map.get(p.id),
            query_match_score=qm_score,
        )
        items.append(
            {
                "id": int(p.id),
                "nom": p.nom,
                "specialite": p.specialite,
                "ville": p.ville,
                "bio": p.bio[:200] if p.bio else "",
                "years_experience": int(p.years_experience or 0),
                "user_id": int(uid) if uid else None,
                "can_message": uid is not None,
                "average_rating": elite["average_rating"],
                "bayesian_rating": elite["bayesian_rating"],
                "rating_count": elite["rating_count"],
                "tarif_horaire": float(p.tarif_horaire)
                if p.tarif_horaire is not None
                else None,
                "disponible": p.disponible,
                "latitude": _blur_provider_coords(p.latitude, p.longitude, p.id, "cli")[0],
                "longitude": _blur_provider_coords(p.latitude, p.longitude, p.id, "cli")[1],
                "coords_blurred": bool(p.latitude is not None and p.longitude is not None),
                "blur_radius_m": 400 if (p.latitude is not None and p.longitude is not None) else 0,
                "distance_km": round(dist_km, 1) if dist_km is not None else None,
                "category_nom": (p.category.nom if p.category_id else "") or "",
                "category_icone_slug": (p.category.icone_slug or "").strip()
                if p.category_id
                else "",
                "category_icone_url": _category_icon_url(
                    request, p.category if p.category_id else None
                )
                if p.category_id
                else "",
                "has_portfolio": bool(p.portfolio_photos),
                "is_certified": elite["is_certified"],
                "palier": elite["palier"],
                "palier_label": elite["palier_label"],
                "plafond_intervention_fcfa": elite["plafond_intervention_fcfa"],
                "elite_score": elite["elite_score"],
                "fiabilite_score": elite["fiabilite_score"],
                "active_jobs": elite["active_jobs"],
                "completed_jobs": elite["completed_jobs"],
                "avg_response_min": elite["avg_response_min"],
                "trust_reasons": elite["trust_reasons"],
                "query_match_score": qm_score,
                "_eff_dist": elite["effective_distance_km"],
                "photo_portrait_url": _safe_photo_url(p.photo_portrait_url or "", request),
                "premium_tier": elite["premium_tier"],
                "premium_badge": elite["premium_badge"],
                "regime_kyc": (getattr(p.category, "regime_kyc", "STANDARD_TERRAIN") if p.category_id else "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
                "casier_verifie": bool(
                    getattr(p, "casier_judiciaire_url", "")
                    and (p.statut == Provider.Status.VALID or p.kyc_status == "approved")
                ),
            }
        )

    # Tri intelligent unifie avant pagination
    if sort_param == "distance" and client_lat_f is not None and client_lon_f is not None:
        items.sort(
            key=lambda it: (
                0 if it.get("disponible") else 1,
                it.get("_eff_dist", 9999.0),
                -1 * float(it.get("elite_score") or 0.0),
            )
        )
    elif sort_param == "tarif_asc":
        items.sort(
            key=lambda it: (
                0 if it.get("disponible") else 1,
                float(it["tarif_horaire"]) if it.get("tarif_horaire") is not None else 1e12,
                -1 * float(it.get("elite_score") or 0.0),
            )
        )
    elif sort_param == "tarif_desc":
        items.sort(
            key=lambda it: (
                0 if it.get("disponible") else 1,
                -1 * (float(it["tarif_horaire"]) if it.get("tarif_horaire") is not None else -1.0),
                -1 * float(it.get("elite_score") or 0.0),
            )
        )
    else:
        items.sort(
            key=lambda it: (
                0 if it.get("disponible") else 1,
                -1 * float(it.get("elite_score") or 0.0),
                it.get("_eff_dist", 9999.0),
            )
        )
    for it in items:
        it.pop("_eff_dist", None)

    # Rayon adaptatif borne a 20-25 km : si vide dans les 25 km, capture besoin differe.
    radius_used = None
    out_of_zone = False
    if is_adaptive and not ville_param:
        gps_items = [
            it for it in items
            if it.get("distance_km") is not None and it["distance_km"] <= max_cap_km
        ]
        for step in RADIUS_STEPS_KM:
            within = [it for it in gps_items if it["distance_km"] <= step]
            if within:
                radius_used = step
                items = within
                break
        if radius_used is None:
            radius_used = int(max_cap_km)
            items = []
            out_of_zone = True
    elif lat and lon and not ville_param:
        try:
            radius_used = min(float(radius_km), max_cap_km) if radius_km else max_cap_km
        except (ValueError, TypeError):
            radius_used = max_cap_km
        items = [
            it for it in items
            if it.get("distance_km") is not None and it["distance_km"] <= radius_used
        ]
        out_of_zone = len(items) == 0
    elif max_radius_f:
        radius_used = min(max_radius_f, max_cap_km)

    total_filtered = len(items)
    offset = (page - 1) * page_size
    paged_items = items[offset:offset + page_size]

    return JsonResponse({
        "items": paged_items,
        "total": total_filtered,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total_filtered + page_size - 1) // page_size),
        "radius_used": radius_used,
        "radius_adaptive": is_adaptive,
        "radius_steps": RADIUS_STEPS_KM,
        "max_radius_km": int(max_cap_km),
        "out_of_zone": out_of_zone,
        "deferred_capture": out_of_zone,
    })


@require_GET
@require_api_auth(["client", "admin"])
def api_client_conversations(request):
    uid = request.api_user_id
    convs = (
        Conversation.objects.filter(client_id=uid)
        .select_related("prestataire", "reservation")
        .order_by("-updated_at")  # plus récentes d'abord
    )
    grouped = {}
    order = []
    for c in convs:
        last = c.messages.order_by("-created_at").first()
        if last is None:
            continue
        unread_here = _conversation_unread_for_user(c, uid)
        peer_id = int(c.prestataire_id)
        if peer_id in grouped:
            grouped[peer_id]["unread_count"] += unread_here
            grouped[peer_id]["threads_count"] += 1
            if c.reservation and grouped[peer_id]["threads_count"] > 1:
                grouped[peer_id]["conversation_title"] = (
                    f"{grouped[peer_id]['prestataire_name']} · {grouped[peer_id]['threads_count']} prestations"
                )
            continue
        preview = (last.body[:120] if last.body else "") or (
            "[Photo]" if last.image else ""
        )
        res = c.reservation
        prov_obj = getattr(res, "assigned_provider", None) if res else None
        if prov_obj is None:
            prov_obj = Provider.objects.filter(user_id=c.prestataire_id).first()
        display_name = (
            (prov_obj.nom if prov_obj and prov_obj.nom else None)
            or (c.prestataire.get_full_name() or "").strip()
            or (res.prestataire if res and res.prestataire else None)
            or c.prestataire.username
        )
        entry = {
            "id": int(c.id),
            "prestataire_name": display_name,
            "prestataire_username": c.prestataire.username,
            "prestataire_id": peer_id,
            "last_message": preview,
            "updated_at": c.updated_at.isoformat(),
            "last_date": c.updated_at.isoformat(),
            "unread_count": unread_here,
            "threads_count": 1,
            "reservation_reference": res.reference if res else "",
            "conversation_title": (
                f"{res.title or res.reference} · {res.reference}"
                if res
                else display_name
            ),
        }
        grouped[peer_id] = entry
        order.append(peer_id)
    data = [grouped[pid] for pid in order]
    return JsonResponse({"conversations": data})


@require_GET
def api_client_prestataire_detail(request, pk):
    """API client: get single provider detail (avec avis + photos de travaux)."""
    try:
        p = Provider.objects.filter(
            pk=int(pk), statut="Valide", is_deleted=False, is_task_force_b2b=False
        ).first()
    except ValueError:
        return JsonResponse({"error": "invalid_provider_id"}, status=400)
    if not p:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    # ── Avis reçus (note, commentaire, client, date, photos jointes) ──────────
    avis = []
    ratings = (
        Rating.objects.filter(provider=p)
        .select_related("client", "reservation")
        .order_by("-created_at")[:50]
    )
    for r in ratings:
        client_name = "Client"
        if r.client:
            client_name = (r.client.get_full_name() or r.client.username or "Client").strip()
        _photos = [_safe_photo_url(u, request) for u in (r.photo_attachments or [])]
        avis.append(
            {
                "note": r.note,
                "commentaire": r.commentaire or "",
                # alias multiples pour compat UI
                "client": client_name,
                "auteur": client_name,
                "client_name": client_name,
                "date": r.created_at.strftime("%d/%m/%Y") if r.created_at else "",
                "photos": _photos,
                "photo_proof": _photos,
            }
        )

    # ── Photos des travaux réalisés (avis + preuves de prestations terminées) ──
    travaux = []
    for r in ratings:
        for u in (r.photo_attachments or []):
            travaux.append(_safe_photo_url(u, request))
    done_res = (
        Reservation.objects.filter(
            assigned_provider=p, statut=Reservation.Status.DONE
        )
        .order_by("-prestation_terminee_at")[:30]
    )
    for res in done_res:
        for field in (res.preuve_photos, res.photos_apres, res.photos_avant):
            for u in (field or []):
                travaux.append(_safe_photo_url(u, request))
    # Dédoublonnage en gardant l'ordre, limite raisonnable
    seen = set()
    travaux = [u for u in travaux if u and not (u in seen or seen.add(u))][:24]

    detail_dist_km = None
    q_lat = request.GET.get("lat")
    q_lon = request.GET.get("lon")
    if q_lat and q_lon and p.latitude is not None and p.longitude is not None:
        try:
            import math as _dm
            lat1, lon1 = _dm.radians(float(q_lat)), _dm.radians(float(q_lon))
            lat2, lon2 = _dm.radians(float(p.latitude)), _dm.radians(float(p.longitude))
            a = _dm.sin((lat2 - lat1) / 2) ** 2 + _dm.cos(lat1) * _dm.cos(lat2) * _dm.sin((lon2 - lon1) / 2) ** 2
            detail_dist_km = round(6371.0 * 2 * _dm.atan2(_dm.sqrt(a), _dm.sqrt(max(0.0, 1.0 - a))), 1)
        except (TypeError, ValueError):
            detail_dist_km = None

    return JsonResponse(
        {
            "id": p.id,
            # Compte utilisateur lié : indispensable pour que les boutons
            # « Message » et « Appel » de la fiche fonctionnent (sinon no-op).
            "user_id": p.user_id,
            "nom": p.nom,
            "specialite": p.specialite,
            "ville": p.ville,
            "distance_km": detail_dist_km,
            "tarif_horaire": float(p.tarif_horaire) if p.tarif_horaire else None,
            "disponible": p.disponible,
            "rating_count": p.rating_count or 0,
            "nb_avis": p.rating_count or 0,
            "average_rating": float(p.average_rating) if p.average_rating else 0.0,
            "bio": p.bio or "",
            "years_experience": p.years_experience or 0,
            "is_certified": p.is_certified,
            "is_premium": bool(p.is_premium),
            "premium_tier": (p.premium_tier if p.is_premium else "standard"),
            "premium_badge": _premium_badge_label(p),
            "latitude": _blur_provider_coords(p.latitude, p.longitude, p.id, "detail")[0],
            "longitude": _blur_provider_coords(p.latitude, p.longitude, p.id, "detail")[1],
            "coords_blurred": bool(p.latitude is not None and p.longitude is not None),
            "blur_radius_m": 400 if (p.latitude is not None and p.longitude is not None) else 0,
            "photo_portrait_url": _safe_photo_url(p.photo_portrait_url or "", request),
            "portfolio_photos": p.portfolio_photos or [],
            "avis": avis,
            "travaux": travaux,
            "regime_kyc": (getattr(p.category, "regime_kyc", "STANDARD_TERRAIN") if p.category else "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
            "casier_verifie": bool(
                getattr(p, "casier_judiciaire_url", "")
                and (p.statut == Provider.Status.VALID or p.kyc_status == "approved")
            ),
            "category": {
                "id": p.category.id,
                "nom": p.category.nom,
                "regime_kyc": getattr(p.category, "regime_kyc", "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
            }
            if p.category
            else None,
        }
    )


@require_GET
@require_api_auth(["client", "prestataire", "admin"])
def api_messages_by_reservation(request, reservation_reference):
    """Récupère les messages pour une réservation spécifique."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reservation_reference).first()
    if not res:
        return JsonResponse({"error": "reservation_not_found"}, status=404)

    uid = int(request.api_user_id)
    if request.api_role == "client" and res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)
    if (
        request.api_role == "prestataire"
        and res.assigned_provider_id
        and res.prestataire_user_id != uid
    ):
        return JsonResponse({"error": "forbidden"}, status=403)

    conv = Conversation.objects.filter(reservation=res).first()
    if not conv:
        return JsonResponse({"messages": []})

    messages = (
        Message.objects.filter(conversation=conv)
        .select_related("sender")
        .order_by("created_at")
    )

    messages_data = []
    for m in messages:
        sender_type = "client" if m.sender_id == res.client_user_id else "prestataire"
        messages_data.append(
            {
                "id": m.id,
                "message": m.body,
                "sender_type": sender_type,
                "sender_name": m.sender.username if m.sender else "",
                "created_at": m.created_at.isoformat() if m.created_at else "",
            }
        )

    return JsonResponse({"messages": messages_data})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "prestataire", "admin"])
def api_messages_send_by_reservation(request):
    """Envoie un message pour une réservation spécifique."""
    _bootstrap_data()
    try:
        payload_data = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    reservation_ref = payload_data.get("reservation_reference")
    message_text = payload_data.get("message", "").strip()

    if not reservation_ref:
        return JsonResponse({"error": "reservation_reference_required"}, status=400)
    if not message_text:
        return JsonResponse({"error": "message_required"}, status=400)

    res = Reservation.objects.filter(reference=reservation_ref).first()
    if not res:
        return JsonResponse({"error": "reservation_not_found"}, status=404)

    uid = int(request.api_user_id)
    if request.api_role == "client" and res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)
    if (
        request.api_role == "prestataire"
        and res.prestataire_user_id
        and res.prestataire_user_id != uid
    ):
        return JsonResponse({"error": "forbidden"}, status=403)

    if request.api_role != "admin":
        if not res.contact_allowed():
            return JsonResponse(
                {
                    "error": "contact_not_allowed",
                    "detail": (
                        "Vous pourrez échanger des messages une fois que le "
                        "prestataire aura accepté la demande."
                    ),
                },
                status=403,
            )
        if (
            normalize_reservation_status(res.statut) == "Terminee"
            and not getattr(res, "dispute_ouverte", False)
        ):
            return JsonResponse(
                {
                    "error": "prestation_terminee",
                    "detail": (
                        "La prestation est terminée : la messagerie est clôturée."
                    ),
                },
                status=403,
            )

    conv = Conversation.objects.filter(reservation=res).first()
    if not conv:
        # Conversation.prestataire est une FK vers User → utiliser le User id
        # du prestataire (prestataire_user_id), PAS l'id du Provider
        # (assigned_provider_id), sinon mauvais destinataire / violation FK.
        conv = Conversation.objects.create(
            client_id=res.client_user_id,
            prestataire_id=res.prestataire_user_id,
            reservation=res,
        )

    sender = User.objects.filter(pk=uid).first()
    from .text_utils import mask_contacts

    message = Message.objects.create(
        conversation=conv,
        sender=sender,
        body=mask_contacts(message_text),
    )

    _schedule(
        [
            res.client_user_id
            if request.api_role != "client"
            else res.prestataire_user_id
        ],
        "Nouveau message BABIFIX",
        f"Vous avez un nouveau message concernant {reservation_ref}",
        {"type": "chat.message", "reference": reservation_ref},
    )

    # Broadcast WebSocket : les 2 apps reçoivent le nouveau message en live
    # (bannière toast + son si l'app est ouverte sur l'écran chat ou même
    # ailleurs  :  le service WS global déclenche la notif overlay).
    try:
        from . import realtime
        realtime.broadcast_chat_message(
            conv.id,
            {
                "id": message.id,
                "conversation_id": conv.id,
                "sender_id": sender.id,
                "sender_role": request.api_role,
                "body": message.body,
                "created_at": message.created_at.isoformat() if hasattr(message, "created_at") and message.created_at else "",
                "reservation_reference": reservation_ref,
            },
        )
    except Exception as exc:
        logger.warning("WS broadcast chat_message failed: %s", exc)

    return JsonResponse(
        {
            "ok": True,
            "message_id": message.id,
        }
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["client", "prestataire", "admin"])
def api_messages(request):
    # POST = envoi d'un message. Sans ce dispatch, /api/messages était GET-only
    # et tout envoi renvoyait 405 (« erreur » côté client/prestataire).
    if request.method == "POST":
        return _api_messages_send(request)
    uid = int(request.api_user_id)
    prestataire_id = request.GET.get("prestataire_id")
    client_id = request.GET.get("client_id")
    reservation_id = request.GET.get("reservation_id")
    conv_id = request.GET.get("conversation_id") or request.GET.get("conv_id")
    conv = None
    if conv_id and str(conv_id).isdigit():
        conv = (
            Conversation.objects.filter(id=int(conv_id))
            .select_related("reservation")
            .first()
        )
    elif reservation_id and str(reservation_id).isdigit():
        rid = int(reservation_id)
        res = Reservation.objects.filter(pk=rid).first()
        if not res:
            return JsonResponse({"error": "not_found"}, status=404)
        if (
            res.client_user_id != uid
            and res.prestataire_user_id != uid
            and request.api_role != "admin"
        ):
            return JsonResponse({"error": "forbidden"}, status=403)
        conv = (
            Conversation.objects.filter(reservation_id=rid)
            .select_related("reservation")
            .first()
        )
        if conv is None and res.client_user_id and res.prestataire_user_id:
            conv = Conversation.objects.create(
                client_id=res.client_user_id,
                prestataire_id=res.prestataire_user_id,
                reservation_id=rid,
            )
            conv = (
                Conversation.objects.filter(pk=conv.pk)
                .select_related("reservation")
                .first()
            )
    elif prestataire_id and request.api_role == "client":
        return JsonResponse(
            {
                "error": "reservation_required",
                "detail": "Le chat BABIFIX est ouvert uniquement après une réservation (passer reservation_id).",
            },
            status=400,
        )
    elif client_id and request.api_role == "prestataire":
        return JsonResponse(
            {
                "error": "reservation_required",
                "detail": "Le chat BABIFIX est ouvert uniquement après une réservation (passer reservation_id).",
            },
            status=400,
        )
    else:
        return JsonResponse({"error": "conversation_or_peer_required"}, status=400)

    if conv is None:
        return JsonResponse({"error": "not_found"}, status=404)
    if (
        conv.client_id != uid
        and conv.prestataire_id != uid
        and request.api_role != "admin"
    ):
        return JsonResponse({"error": "forbidden"}, status=403)
    if conv_id and str(conv_id).isdigit() and request.GET.get("single_thread") != "1":
        peer_convs = list(
            Conversation.objects.filter(
                client_id=conv.client_id,
                prestataire_id=conv.prestataire_id,
            )
        )
        for pc in peer_convs:
            _mark_conversation_messages_read(pc, uid)
        peer_conv_ids = [pc.id for pc in peer_convs] or [conv.id]
        msgs_qs = (
            Message.objects.filter(conversation_id__in=peer_conv_ids, deleted=False)
            .select_related("sender", "reply_to")
            .order_by("created_at", "id")
        )
        msgs = [_msg_dict(request, m) for m in msgs_qs]
    else:
        _mark_conversation_messages_read(conv, uid)
        msgs = [_msg_dict(request, m) for m in conv.messages.filter(deleted=False)]
    res_ref = ""
    res_title = ""
    if conv.reservation_id:
        r0 = conv.reservation
        if r0:
            res_ref = r0.reference
            res_title = r0.title or r0.reference
    return JsonResponse(
        {
            "conversation_id": int(conv.id),
            "reservation_reference": res_ref,
            "reservation_title": res_title,
            "messages": msgs,
        }
    )


def _api_messages_send(request):
    uid = int(request.api_user_id)
    conv_id = None
    body = ""
    reply_to_id = None
    image = None
    audio = None
    audio_duration = 0

    ct = request.content_type or ""
    if "multipart/form-data" in ct:
        try:
            conv_id = int(request.POST.get("conversation_id") or "0")
        except ValueError:
            conv_id = 0
        body = request.POST.get("body", "") or ""
        rt = request.POST.get("reply_to_id")
        if rt:
            try:
                reply_to_id = int(rt)
            except ValueError:
                reply_to_id = None
        image = request.FILES.get("image")
        if image is not None:
            from .secure_uploads import SafeUploadError, validate_image_upload
            try:
                image = validate_image_upload(image, max_mb=8)
            except SafeUploadError as exc:
                return JsonResponse({"error": str(exc)}, status=400)
        audio = request.FILES.get("audio")
        if audio is not None:
            from .secure_uploads import SafeUploadError, validate_audio_upload
            try:
                audio = validate_audio_upload(audio, max_mb=12)
            except SafeUploadError as exc:
                return JsonResponse({"error": str(exc)}, status=400)
        try:
            audio_duration = int(request.POST.get("audio_duration") or 0)
        except (TypeError, ValueError):
            audio_duration = 0
    else:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
        try:
            conv_id = int(payload.get("conversation_id") or 0)
        except (TypeError, ValueError):
            conv_id = 0
        body = str(payload.get("body", "") or "")
        rt = payload.get("reply_to_id")
        if rt is not None:
            try:
                reply_to_id = int(rt)
            except (TypeError, ValueError):
                reply_to_id = None

    if not conv_id:
        return JsonResponse({"error": "conversation_id_required"}, status=400)

    conv = Conversation.objects.filter(id=conv_id).first()
    if not conv:
        return JsonResponse({"error": "not_found"}, status=404)
    if (
        conv.client_id != uid
        and conv.prestataire_id != uid
        and request.api_role != "admin"
    ):
        return JsonResponse({"error": "forbidden"}, status=403)

    # Règle métier : pas de message avant accord. Les messages SYSTEM/DEVIS_CARD
    # (générés par le serveur, sender = système) ne sont pas concernés ; ici on
    # bloque les messages utilisateurs tant que le prestataire n'a pas accepté.
    if request.api_role != "admin":
        if not conv.reservation_id:
            return JsonResponse(
                {
                    "error": "reservation_required",
                    "detail": "Le chat est ouvert uniquement pour une réservation active.",
                },
                status=403,
            )
        res_link = conv.reservation
        if res_link and not res_link.contact_allowed():
            return JsonResponse(
                {
                    "error": "contact_not_allowed",
                    "detail": (
                        "Vous pourrez échanger des messages une fois que le "
                        "prestataire aura accepté la demande."
                    ),
                },
                status=403,
            )
        # Après la prestation terminée, la messagerie est clôturée  :  SAUF si un
        # litige est ouvert (pour échanger sur le problème). Pour signaler un
        # souci, on passe par « Signaler un problème » (avec preuves).
        if (
            res_link
            and normalize_reservation_status(res_link.statut) == "Terminee"
            and not getattr(res_link, "dispute_ouverte", False)
        ):
            return JsonResponse(
                {
                    "error": "prestation_terminee",
                    "detail": (
                        "La prestation est terminée : la messagerie est clôturée. "
                        "En cas de problème, utilisez « Signaler un problème » "
                        "(avec photos à l'appui)."
                    ),
                },
                status=403,
            )

    msg = Message(
        conversation=conv,
        sender_id=uid,
        body=body,
        reply_to_id=reply_to_id,
    )
    if image:
        msg.image = image
    if audio:
        msg.audio = audio
        msg.audio_duration = max(0, min(audio_duration, 600))  # plafonné à 10 min
    msg.save()
    conv.save(update_fields=[])  # bump updated_at
    Conversation.objects.filter(pk=conv.pk).update(updated_at=timezone.now())
    payload_out = _msg_dict(request, msg)
    try:
        from . import realtime
        realtime.broadcast_chat_message(conv.pk, payload_out)
    except Exception:
        pass
    return JsonResponse({"ok": True, "message": payload_out}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "admin"])
def api_client_create_reservation(request):
    _bootstrap_data()
    sys_cfg = SystemSetting.objects.first()
    if sys_cfg and sys_cfg.maintenance:
        return JsonResponse(
            {
                "error": "maintenance_active",
                "message": "Maintenance en cours : les nouvelles reservations sont temporairement desactivees. Seules vos interventions en cours restent accessibles.",
            },
            status=503,
        )
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    title = str(payload.get("title", "")).strip()
    amount_raw = payload.get("amount", payload.get("montant", "0"))
    amount_numeric = float(parse_money_amount(amount_raw, default="0"))
    if not title:
        return JsonResponse({"error": "title_required"}, status=400)

    user = User.objects.filter(id=request.api_user_id).first()
    client_label = (user.get_full_name() or user.username) if user else "Client Mobile"

    _is_remote_req = bool(payload.get("is_remote_owner", False))
    prov = None
    pid = payload.get("provider_id")
    if pid is not None and str(pid).strip() != "":
        if not str(pid).isdigit():
            return JsonResponse({"error": "invalid_provider_id"}, status=400)
        if _is_remote_req:
            prov = Provider.objects.filter(
                id=int(pid),
                statut=Provider.Status.VALID,
                is_task_force_b2b=True,
                en_periode_probatoire=False,
                average_rating__gte=4.7,
                category__regime_kyc=Category.RegimeKyc.SENSIBLE_CASIER,
            ).first()
        else:
            prov = Provider.objects.filter(
                id=int(pid), statut=Provider.Status.VALID, is_task_force_b2b=False
            ).first()
        if not prov:
            return JsonResponse(
                {
                    "error": "provider_not_valid",
                    "message": "Ce prestataire n'est pas valide ou ne repond pas aux criteres de securite de la demande.",
                },
                status=400,
            )

    # Vérifier si le prestataire est disponible
    if prov and not prov.disponible:
        return JsonResponse(
            {
                "error": "provider_unavailable",
                "message": "Ce prestataire n'est pas disponible actuellement.",
            },
            status=400,
        )

    # NOTE : on NE bloque PAS la réservation selon les indisponibilités « du
    # jour ». Une réservation est une DEMANDE dont la date réelle est négociée
    # ensuite (devis + créneau choisi). Bloquer sur la date du jour empêchait à
    # tort toute réservation (même pour une date future) → « impossible
    # aujourd'hui ». La disponibilité par date est gérée via le calendrier de
    # créneaux (le client choisit un créneau réellement libre).

    # Règle métier : un client ne peut pas avoir 2 réservations EN COURS avec le
    # même prestataire. Tant qu'une n'est pas « Terminee » ou « Annulee », on
    # bloque la création d'une nouvelle (message clair côté app).
    if prov:
        _TERMINAL_STATUSES = ("Terminee", "Annulee")
        has_active = (
            Reservation.objects.filter(
                client_user_id=request.api_user_id,
                assigned_provider=prov,
            )
            .exclude(statut__in=_TERMINAL_STATUSES)
            .exists()
        )
        if has_active:
            return JsonResponse(
                {
                    "error": "reservation_already_active",
                    "message": (
                        "Vous avez déjà une réservation en cours avec ce "
                        "prestataire. Terminez-la avant d'en créer une nouvelle."
                    ),
                },
                status=409,
            )

    prest_label = prov.nom if prov else "A affecter"
    prest_user_id = prov.user_id if prov else None

    lat = payload.get("latitude")
    lon = payload.get("longitude")
    try:
        lat_f = float(lat) if lat is not None and lat != "" else None
    except (TypeError, ValueError):
        lat_f = None
    try:
        lon_f = float(lon) if lon is not None and lon != "" else None
    except (TypeError, ValueError):
        lon_f = None

    address_label = str(payload.get("address_label", "") or "")[:500]
    # Champs structurés (peut être envoyés explicitement par le client).
    address_street = str(payload.get("address_street", "") or "")[:200]
    address_quartier = str(payload.get("address_quartier", "") or "")[:120]
    address_ville = str(payload.get("address_ville", "") or "")[:120]
    address_pays = str(payload.get("address_pays", "") or "Côte d'Ivoire")[:80]
    address_repere = str(payload.get("address_repere", "") or "")[:300]

    # Fallback : si aucune adresse texte n'a été fournie mais qu'on a des
    # coordonnées GPS, le backend fait lui-même un reverse geocoding
    # Nominatim et remplit les 5 champs structurés + le label résumé.
    _need_geocode = (
        not (address_label.strip() or address_street.strip()
             or address_quartier.strip() or address_ville.strip())
        and lat_f is not None and lon_f is not None
    )
    if _need_geocode:
        try:
            import requests as _req
            nom = _req.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "lat": lat_f,
                    "lon": lon_f,
                    "format": "json",
                    "addressdetails": 1,
                    "accept-language": "fr",
                    "zoom": 16,
                },
                headers={"User-Agent": "BABIFIX/1.0 backend"},
                timeout=4,
            )
            if nom.status_code == 200:
                jd = nom.json()
                ad = jd.get("address") or {}
                # Rue (+ numéro si dispo)
                house = (ad.get("house_number") or "").strip()
                road = (ad.get("road") or ad.get("street")
                        or ad.get("pedestrian") or "").strip()
                if road:
                    address_street = (f"{house} {road}".strip())[:200]
                # Quartier
                q = (ad.get("suburb") or ad.get("neighbourhood")
                     or ad.get("quarter") or ad.get("city_district")
                     or ad.get("hamlet") or "").strip()
                if q:
                    address_quartier = q[:120]
                # Ville
                v = (ad.get("city") or ad.get("town")
                     or ad.get("municipality") or ad.get("village")
                     or ad.get("county") or "").strip()
                if v:
                    address_ville = v[:120]
                # Pays
                p = (ad.get("country") or "").strip()
                if p:
                    address_pays = p[:80]
                # Résumé compact
                pieces = [x for x in [address_street, address_quartier, address_ville] if x]
                if pieces:
                    address_label = ", ".join(pieces)[:500]
                elif jd.get("display_name"):
                    parts = [p.strip() for p in str(jd["display_name"]).split(",")][:3]
                    address_label = ", ".join([p for p in parts if p])[:500]
        except Exception:
            # Échec silencieux : la résa est créée quand même avec lat/lon
            # seuls. L'app prestataire pourra ouvrir Google Maps avec les
            # coordonnées brutes.
            pass
    # Si address_label vide mais champs structurés remplis (cas où le client
    # envoie déjà la décomposition), on reconstruit le résumé compact.
    if not address_label.strip():
        pieces = [x for x in [address_street, address_quartier, address_ville] if x.strip()]
        if pieces:
            address_label = ", ".join(pieces)[:500]
    loc_time = timezone.now() if (lat_f is not None and lon_f is not None) else None

    pt_raw = str(payload.get("payment_type", "") or "").upper().replace(" ", "_")
    payment_type = Reservation.PaymentType.ESPECES
    if pt_raw in {Reservation.PaymentType.MOBILE_MONEY, "MOBILE_MONEY"}:
        payment_type = Reservation.PaymentType.MOBILE_MONEY
    elif pt_raw in {Reservation.PaymentType.CARTE, "CARTE"}:
        payment_type = Reservation.PaymentType.CARTE
    elif pt_raw in {Reservation.PaymentType.AUTRE, "AUTRE"}:
        payment_type = Reservation.PaymentType.AUTRE
    client_message = str(
        payload.get("message", "") or payload.get("client_message", "") or ""
    )[:2000]
    from .services.lot2a_terrain_service import ClientRiskService
    _risk_flags = ClientRiskService.get_risk_flags(user)
    if _risk_flags.get("suspended"):
        return JsonResponse(
            {
                "error": "client_account_suspended",
                "message": "Ce compte client est temporairement suspendu suite a un incident grave signale.",
            },
            status=403,
        )
    if _risk_flags.get("cash_disabled") and payment_type == Reservation.PaymentType.ESPECES:
        return JsonResponse(
            {
                "error": "cash_disabled_risk_profile",
                "message": "Le paiement en especes est desactive sur ce compte. Veuillez regler par Mobile Money ou Carte bancaire.",
            },
            status=403,
        )
    is_remote_owner = bool(payload.get("is_remote_owner", False))
    access_mode = str(payload.get("access_mode", "") or "").strip()[:24]
    if access_mode not in ("", "ONSITE_PROXY", "EMPTY_KEY_HANDOVER"):
        access_mode = ""
    if is_remote_owner and payment_type == Reservation.PaymentType.ESPECES:
        # Verrou Diaspora : paiement 100 % digital (zero cash)
        payment_type = Reservation.PaymentType.MOBILE_MONEY

    fav_provider_obj = None
    _fav_raw = payload.get("favorite_provider_id")
    if _fav_raw and str(_fav_raw).isdigit():
        fav_qs = Provider.objects.filter(
            pk=int(_fav_raw), statut=Provider.Status.VALID, is_deleted=False
        )
        if not is_remote_owner:
            fav_qs = fav_qs.filter(is_task_force_b2b=False)
        else:
            fav_qs = fav_qs.filter(
                is_task_force_b2b=True,
                en_periode_probatoire=False,
                average_rating__gte=4.7,
                category__regime_kyc=Category.RegimeKyc.SENSIBLE_CASIER,
            )
        fav_provider_obj = fav_qs.first()
        if fav_provider_obj and prov is None:
            prov = fav_provider_obj
            prest_user_id = prov.user_id
            prest_label = prov.nom

    mobile_money_operator = _parse_mobile_money_operator(payload, payment_type)
    # Prix proposé par le client (optionnel)
    prix_propose_raw = payload.get("prix_propose")
    try:
        prix_propose = (
            float(prix_propose_raw)
            if prix_propose_raw not in (None, "", 0, "0")
            else None
        )
    except (TypeError, ValueError):
        prix_propose = None

    preuve_list: list[str] = []
    raw_photos = payload.get("photo_attachments") or payload.get("preuve_photos") or []
    if isinstance(raw_photos, list):
        for entry in raw_photos[:6]:
            s = str(entry).strip()
            if not s:
                continue
            if s.startswith("http://") or s.startswith("https://") or s.startswith("/media/") or s.startswith("media/"):
                preuve_list.append(s[:500])
                continue
            if s.startswith("data:image/"):
                saved_url = ""
                try:
                    saved_url = _decode_and_save_media(s, "reservations", "proof")
                except Exception:
                    saved_url = ""
                if saved_url:
                    preuve_list.append(saved_url[:500])
                elif len(s) <= 600_000:
                    preuve_list.append(s)

    use_quote_flow = bool(payload.get("use_devis", False)) or any(
        [
            bool(str(payload.get("description_probleme", "") or "").strip()),
            bool(str(payload.get("disponibilites_client", "") or "").strip()),
            bool(preuve_list),
            prix_propose is not None,
            bool(payload.get("is_urgent", False)),
        ]
    )
    initial_status = (
        Reservation.Status.DEMANDE_ENVOYEE
        if use_quote_flow
        else Reservation.Status.PENDING
    )

    # Génération de la référence. ATTENTION : ne PAS utiliser
    # `select_for_update().count()` → PostgreSQL interdit FOR UPDATE avec une
    # fonction d'agrégat (COUNT) → « FOR UPDATE is not allowed with aggregate
    # functions » → 500 à CHAQUE création de réservation. On compte simplement
    # et la boucle `while` règle les collisions de référence.
    existing_count = Reservation.objects.count() + 1
    while Reservation.objects.filter(
        reference=f"RES-{existing_count:03d}"
    ).exists():
        existing_count += 1
    reference = f"RES-{existing_count:03d}"

    # Générer clé d'idempotence pour éviter double paiement
    idem_key = str(uuid.uuid4())

    # BABIFIX SOS 24/7 (Prioritaire par secteur, calcul tarif cote serveur)
    sos_mode = bool(payload.get("sos_mode", False))
    sos_is_night = False
    sos_fee_fcfa = Decimal("0")
    sos_sector = ""
    sos_expires_at = None
    sos_cat_obj = None
    alerted_providers_count = 0

    if sos_mode:
        from datetime import timedelta
        from .services.sos_service import check_sos_eligibility, resolve_sos_category
        cat_id_raw = payload.get("category_id") or (prov.category_id if prov else None)
        sos_check = check_sos_eligibility(category_id=cat_id_raw, title=title)
        if not sos_check.get("eligible"):
            return JsonResponse(
                {
                    "error": "sos_not_eligible",
                    "detail": "Le mode SOS 24/7 est reserve aux depannages critiques (plomberie, electricite, serrurerie, climatisation).",
                },
                status=400,
            )
        sos_cat_obj = resolve_sos_category(category_id=sos_check.get("category_id"), title=title)
        sos_is_night = bool(sos_check["is_night"])
        sos_fee_fcfa = Decimal(str(sos_check["fee_fcfa"]))
        sos_sector = ", ".join(x for x in [address_quartier.strip(), address_ville.strip()] if x)[:120]
        sos_expires_at = timezone.now() + timedelta(seconds=int(sos_check.get("ttl_seconds") or 300))
        use_quote_flow = True
        initial_status = Reservation.Status.DEMANDE_ENVOYEE

    # Surcharge urgence classique desactivee si sos_mode actif
    is_urgent = bool(payload.get("is_urgent", False)) or sos_mode
    urgence_surcharge_pct = 0
    if not sos_mode and is_urgent and amount_numeric > 0:
        urgence_surcharge_pct = 20
        amount_numeric = round(amount_numeric * 1.20, 2)

    # Date prévue de l'intervention choisie par le client (ISO yyyy-mm-dd).
    scheduled_date_val = None
    _sd_raw = str(payload.get("scheduled_date", "") or "").strip()
    if _sd_raw:
        try:
            from datetime import date as _date
            scheduled_date_val = _date.fromisoformat(_sd_raw[:10])
        except ValueError:
            scheduled_date_val = None

    try:
      res_obj = Reservation.objects.create(
        scheduled_date=scheduled_date_val,
        reference=reference,
        title=title or "Demande de service",
        client=client_label,
        prestataire=prest_label,
        montant=amount_numeric,
        statut=initial_status,
        latitude=lat_f,
        longitude=lon_f,
        address_label=address_label,
        address_street=address_street,
        address_quartier=address_quartier,
        address_ville=address_ville,
        address_pays=address_pays,
        address_repere=address_repere,
        location_captured_at=loc_time,
        client_user=user,
        prestataire_user_id=prest_user_id,
        assigned_provider=prov,
        payment_type=payment_type,
        mobile_money_operator=mobile_money_operator,
        client_message=client_message,
        preuve_photos=preuve_list,
        prix_propose=prix_propose,
        description_probleme=str(payload.get("description_probleme", "") or "")[:2000],
        demande_type=str(payload.get("demande_type", "") or "")[:20],
        audio_probleme=str(payload.get("audio_probleme", "") or "")[:500],
        video_probleme=str(payload.get("video_probleme", "") or "")[:500],
        reponses_exigences=(
            payload.get("reponses_exigences")
            if isinstance(payload.get("reponses_exigences"), dict)
            else {}
        ),
        disponibilites_client=str(payload.get("disponibilites_client", "") or "")[:255],
        is_urgent=is_urgent,
        urgence_surcharge_pct=urgence_surcharge_pct,
        sos_mode=sos_mode,
        sos_is_night=sos_is_night,
        sos_fee_fcfa=sos_fee_fcfa,
        sos_sector=sos_sector,
        sos_expires_at=sos_expires_at,
        push_dispatch_sent_at=timezone.now() if prov else None,
        idempotency_key=idem_key,
        appel_masque=True,  # Activer masquage par defaut
        # Privacy : adresse fine masquee jusqu'au paiement de caution ou acceptation devis.
        address_is_approximate=True,
        is_remote_owner=is_remote_owner,
        access_mode=access_mode,
        favorite_provider=fav_provider_obj,
      )
    except Exception:  # Filet de sécurité : on logue la vraie cause, message neutre côté client.
        import traceback as _tb
        logger.error("create_reservation FAILED:\n%s", _tb.format_exc())
        return JsonResponse(
            {
                "error": "create_failed",
                "message": "La création de la réservation a échoué. Réessayez.",
            },
            status=500,
        )
    if res_obj.client_user_id and res_obj.prestataire_user_id:
        Conversation.objects.get_or_create(
            reservation=res_obj,
            defaults={
                "client_id": res_obj.client_user_id,
                "prestataire_id": res_obj.prestataire_user_id,
            },
        )
    Notification.objects.create(title=f"Nouvelle reservation creee: {title}")

    # Notification WhatsApp urgence au prestataire
    if is_urgent and prov and prov.user_id:
        try:
            from adminpanel.services.whatsapp_service import notify_user_if_opted_in, send_urgent_request
            from django.contrib.auth.models import User as DjUser
            prest_user = DjUser.objects.filter(pk=prov.user_id).first()
            if prest_user:
                notify_user_if_opted_in(
                    prest_user,
                    message="",
                    template_fn=send_urgent_request,
                    nom_prestataire=prov.nom,
                    reference=reference,
                    adresse=address_label or "Non précisée",
                )
        except Exception:
            pass

    # Lot 2B : Tiers sur place (PIN 4 chiffres), Code Gardien (Affilie) & Dispatch Smart
    _onsite_name = str(payload.get("onsite_contact_name", "") or "").strip()
    _onsite_phone = str(payload.get("onsite_contact_phone", "") or "").strip()
    if _onsite_name or _onsite_phone:
        try:
            from .services.lot2b_smart_diaspora_service import setup_onsite_proxy

            setup_onsite_proxy(res_obj, _onsite_name, _onsite_phone)
        except Exception:
            logger.warning("setup_onsite_proxy failed for %s", reference, exc_info=True)

    _aff_code = str(payload.get("affiliate_code", "") or "").strip()
    if _aff_code:
        try:
            from .services.lot2b_monetisation_service import AffiliateService

            cli_prof = UserProfile.objects.filter(user=user).first()
            AffiliateService.bind_to_reservation(
                reservation=res_obj,
                short_code=_aff_code,
                client_user=user,
                client_phone=getattr(cli_prof, "telephone", "") or "",
                device_id=str(payload.get("device_fingerprint", "") or ""),
            )
        except Exception:
            logger.warning("AffiliateService.bind_to_reservation failed for %s", reference, exc_info=True)

    try:
        from .services.lot2b_smart_diaspora_service import SmartDispatchService

        _wf_cat = None
        if payload.get("category_id") and str(payload.get("category_id")).isdigit():
            _wf_cat = Category.objects.filter(pk=int(payload["category_id"])).first()
        elif prov and getattr(prov, "category_id", None):
            _wf_cat = prov.category
        _wf_tpl = getattr(_wf_cat, "workflow_template", "TECH_REPAIR") if _wf_cat else "TECH_REPAIR"
        if is_remote_owner or fav_provider_obj is not None or prov is None or _wf_tpl == "PROJECT_MULTI_DAY":
            SmartDispatchService.configure_dispatch(
                reservation=res_obj,
                favorite_provider=fav_provider_obj,
                workflow_template=_wf_tpl,
            )
    except Exception:
        logger.warning("SmartDispatchService.configure_dispatch failed for %s", reference, exc_info=True)

    # Diffusion Radar SOS 24/7 a tous les artisans du secteur si non assigne
    if sos_mode and prov is None:
        try:
            from .services.sos_service import dispatch_sos_radar
            alerted_uids = dispatch_sos_radar(res_obj, category=sos_cat_obj)
            alerted_providers_count = len(alerted_uids)
        except Exception:
            logger.warning("dispatch_sos_radar failed for %s", reference, exc_info=True)

    return JsonResponse({
        "ok": True,
        "id": res_obj.id,
        "reference": reference,
        "statut": res_obj.statut,
        "status": res_obj.statut,
        "montant_final": float(amount_numeric),
        "urgence_surcharge_pct": urgence_surcharge_pct,
        "is_urgent": is_urgent,
        "sos_mode": sos_mode,
        "sos_is_night": sos_is_night,
        "sos_fee_fcfa": int(sos_fee_fcfa),
        "sos_sector": sos_sector,
        "sos_expires_at": sos_expires_at.isoformat() if sos_expires_at else None,
        "alerted_providers_count": alerted_providers_count,
    }, status=201)


@csrf_exempt
@require_http_methods(["POST"])
def api_prestataire_register(request):
    """
    Crée ou met à jour le dossier prestataire (Provider).
    Recommandé : JWT rôle prestataire (compte créé via POST /api/auth/register) pour lier user_id
    (FCM, /api/prestataire/me, notifications).
    Sans JWT : dossier orphelin (visible admin)  :  déconseillé pour l’app mobile.
    """
    _bootstrap_data()
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    nom = str(payload.get("nom", "")).strip()
    specialite = str(payload.get("specialite", "")).strip()
    ville_raw = (
        str(payload.get("service_city") or "").strip()
        or str(payload.get("ville") or "").strip()
        or str(payload.get("service_address_label") or "").strip()
    )
    if "," in ville_raw and not str(payload.get("service_city") or payload.get("ville") or "").strip():
        ville_raw = ville_raw.split(",", 1)[0].strip()
    ville = (ville_raw or "Non precisee")[:80]
    reg_lat = None
    reg_lon = None
    try:
        _raw_lat = payload.get("service_latitude") if payload.get("service_latitude") not in (None, "") else payload.get("latitude")
        _raw_lon = payload.get("service_longitude") if payload.get("service_longitude") not in (None, "") else payload.get("longitude")
        if _raw_lat not in (None, "") and _raw_lon not in (None, ""):
            _plat, _plon = float(_raw_lat), float(_raw_lon)
            if -90.0 <= _plat <= 90.0 and -180.0 <= _plon <= 180.0:
                reg_lat, reg_lon = _plat, _plon
    except (TypeError, ValueError):
        reg_lat = reg_lon = None
    category_id = payload.get("category_id")
    cat_obj = None
    if category_id is not None and str(category_id).strip() != "":
        try:
            cid = int(category_id)
            cat_obj = Category.objects.filter(pk=cid, actif=True).first()
        except (TypeError, ValueError):
            cat_obj = None
        if cat_obj:
            specialite = (cat_obj.nom or specialite or "").strip()

    # Option A : metier manquant propose directement a l'inscription
    metier_propose_raw = str(payload.get("metier_propose") or "").strip()[:120]
    metier_propose_obj = None
    if not cat_obj and metier_propose_raw:
        from .models import MetierPropose

        if not specialite:
            specialite = metier_propose_raw
        norm_mp = _normalize_metier(metier_propose_raw) or metier_propose_raw.lower()[:120]
        metier_propose_obj, mp_created = MetierPropose.objects.get_or_create(
            nom_normalise=norm_mp,
            defaults={"nom": metier_propose_raw, "emails": []},
        )
        proposer_email = str(payload.get("email") or "").strip().lower()
        emails_list = list(metier_propose_obj.emails or [])
        if proposer_email and proposer_email not in emails_list:
            emails_list.append(proposer_email)
            metier_propose_obj.emails = emails_list
            metier_propose_obj.save(update_fields=["emails"])
        if mp_created or metier_propose_obj.votes == MetierPropose.SEUIL:
            Notification.objects.create(
                title=f"Option A · Nouveau metier propose a l'inscription : {metier_propose_obj.nom} ({metier_propose_obj.votes} vote(s))"
            )

    raw_spec_answers = payload.get("spec_answers")
    spec_answers = raw_spec_answers if isinstance(raw_spec_answers, dict) else {}

    if not nom or not specialite:
        return JsonResponse({"error": "nom_specialite_required"}, status=400)

    try:
        years_exp = int(payload.get("years_experience", 0))
    except (TypeError, ValueError):
        years_exp = 0
    years_exp = max(0, min(years_exp, 60))

    bio = str(payload.get("bio", "") or "")[:2000]
    phone_e164 = str(payload.get("phone_e164", "") or "")[:24]
    email = str(payload.get("email", "") or "").strip()[:254]
    def _safe_media_url(raw_url: str) -> str:
        val = str(raw_url or "").strip()[:600]
        if not val:
            return ""
        if val.startswith(("/media/", "/api/admin/kyc-media/", "https://", "http://")):
            return val
        return ""

    # Photo portrait  :  base64 → fichier sur disque
    photo_portrait_url = _safe_media_url(payload.get("photo_portrait_url", ""))
    if not photo_portrait_url:
        b64 = payload.get("photo_portrait_b64") or ""
        if isinstance(b64, str) and b64.startswith("data:"):
            photo_portrait_url = _decode_and_save_media(b64, "portraits", "portrait")
    # CNI  :  base64 → fichier sur disque
    cni_url = _safe_media_url(
        payload.get("cni_url", "") or payload.get("kyc_document_url", "")
    )
    if not cni_url:
        b64 = payload.get("cni_b64") or ""
        if isinstance(b64, str) and b64.startswith("data:"):
            cni_url = _decode_and_save_media(b64, "cni", "cni")
    cni_recto_url = _safe_media_url(payload.get("cni_recto_url", ""))
    if not cni_recto_url:
        b64 = payload.get("cni_recto_b64") or ""
        if isinstance(b64, str) and b64.startswith("data:"):
            cni_recto_url = _decode_and_save_media(b64, "cni", "cni_recto")
    cni_verso_url = _safe_media_url(payload.get("cni_verso_url", ""))
    if not cni_verso_url:
        b64 = payload.get("cni_verso_b64") or ""
        if isinstance(b64, str) and b64.startswith("data:"):
            cni_verso_url = _decode_and_save_media(b64, "cni", "cni_verso")
    selfie_url = _safe_media_url(payload.get("selfie_url", ""))
    if not selfie_url:
        b64 = payload.get("selfie_b64") or ""
        if isinstance(b64, str) and b64.startswith("data:"):
            selfie_url = _decode_and_save_media(b64, "selfies", "selfie")
    video_intro_url = _safe_media_url(payload.get("video_intro_url", ""))
    if not video_intro_url:
        b64 = payload.get("video_intro_b64") or ""
        if isinstance(b64, str) and b64.startswith("data:"):
            video_intro_url = _decode_and_save_media(b64, "videos", "video_intro")
    # Si recto fourni, on l'utilise aussi comme cni_url pour rétrocompatibilité
    if cni_recto_url and not cni_url:
        cni_url = cni_recto_url

    casier_url = _safe_media_url(payload.get("casier_judiciaire_url", ""))
    if not casier_url:
        _cas_b64 = payload.get("casier_judiciaire_b64") or ""
        if isinstance(_cas_b64, str) and _cas_b64.startswith("data:"):
            casier_url = _decode_and_save_media(_cas_b64, "casiers", "casier")
    ref_nom = str(payload.get("reference_contact_nom") or "").strip()[:120]
    ref_tel = str(payload.get("reference_contact_tel") or "").strip()[:32]
    ref2_nom = str(payload.get("reference_contact_2_nom") or "").strip()[:120]
    ref2_tel = str(payload.get("reference_contact_2_tel") or "").strip()[:32]
    rdv_raw = str(payload.get("entretien_physique_rdv_at") or "").strip()
    rdv_lieu = str(payload.get("entretien_physique_lieu") or "").strip()[:160]
    rdv_dt = None
    if rdv_raw:
        try:
            from datetime import datetime as _dt_rdv
            rdv_dt = _dt_rdv.fromisoformat(rdv_raw.replace("Z", "+00:00"))
            if timezone.is_naive(rdv_dt):
                rdv_dt = timezone.make_aware(rdv_dt, timezone.get_current_timezone())
        except ValueError:
            rdv_dt = None
    _cni_expiry_raw = str(payload.get("cni_expiry") or "").strip()
    _cni_expiry_date = None
    if _cni_expiry_raw:
        try:
            from datetime import date as _reg_date
            _cni_expiry_date = _reg_date.fromisoformat(_cni_expiry_raw)
        except ValueError:
            _cni_expiry_date = None
    _casier_date_raw = str(payload.get("casier_date_emission") or "").strip()
    _casier_date_obj = None
    if _casier_date_raw:
        try:
            from datetime import date as _cas_date
            _casier_date_obj = _cas_date.fromisoformat(_casier_date_raw)
        except ValueError:
            _casier_date_obj = None
    _cni_mrz_text = str(payload.get("cni_mrz") or "").strip()[:120]
    _reg_mode_check = str(payload.get("mode") or "full").strip().lower()
    _regime_kyc_cat = (getattr(cat_obj, "regime_kyc", "STANDARD_TERRAIN") if cat_obj else "STANDARD_TERRAIN") or "STANDARD_TERRAIN"
    if _regime_kyc_cat == "SENSIBLE_CASIER" and _reg_mode_check != "express" and (_cni_recto_url or cni_url or selfie_url):
        if not casier_url:
            return JsonResponse(
                {
                    "error": "casier_judiciaire_required",
                    "message": "Metier sensible : le casier judiciaire (< 3 mois) est obligatoire.",
                },
                status=400,
            )
        from datetime import date as _d_chk, timedelta as _td_chk
        if not _casier_date_obj:
            return JsonResponse(
                {
                    "error": "casier_date_required",
                    "message": "Metier sensible : la date d'emission du casier judiciaire est obligatoire (< 3 mois).",
                },
                status=400,
            )
        if _casier_date_obj < (_d_chk.today() - _td_chk(days=92)):
            return JsonResponse(
                {
                    "error": "casier_expired",
                    "message": "Metier sensible : ce casier judiciaire date de plus de 3 mois.",
                },
                status=400,
            )
        if not ref_nom or not ref_tel:
            return JsonResponse(
                {
                    "error": "reference_contact_required",
                    "message": "Metier sensible : nom et telephone du 1er contact de reference obligatoires.",
                },
                status=400,
            )
        if not ref2_nom or not ref2_tel:
            return JsonResponse(
                {
                    "error": "reference_contact_2_required",
                    "message": "Metier sensible : nom et telephone du 2e contact de reference terrain obligatoires.",
                },
                status=400,
            )

    auth_header = request.headers.get("Authorization", "")
    user_id = None
    pl = None
    if auth_header.startswith("Bearer "):
        tok = auth_header.split(" ", 1)[1].strip()
        pl = verify_token(tok)
        if pl and pl.get("role") == UserProfile.Role.PRESTATAIRE:
            user_id = pl.get("uid")

    if user_id:
        provider = Provider.objects.filter(user_id=user_id).first()
        if provider:
            if provider.statut == Provider.Status.VALID:
                return JsonResponse(
                    {
                        "error": "already_validated",
                        "message": "Votre compte prestataire est deja valide. Modifiez vos informations depuis Mon profil.",
                    },
                    status=409,
                )
            provider.nom = nom
            provider.specialite = specialite
            provider.ville = ville
            if reg_lat is not None and reg_lon is not None:
                provider.latitude = reg_lat
                provider.longitude = reg_lon
            provider.years_experience = years_exp
            provider.bio = bio
            if cat_obj:
                provider.category = cat_obj
            if metier_propose_obj:
                provider.metier_propose = metier_propose_obj
            if spec_answers:
                provider.spec_answers = spec_answers
            if photo_portrait_url:
                provider.photo_portrait_url = photo_portrait_url
            if cni_url:
                provider.cni_url = cni_url
            if cni_recto_url:
                provider.cni_recto_url = cni_recto_url
                provider.kyc_cni_recto_url = cni_recto_url
            if cni_verso_url:
                provider.cni_verso_url = cni_verso_url
                provider.kyc_cni_verso_url = cni_verso_url
            if selfie_url:
                provider.selfie_url = selfie_url
                provider.kyc_selfie_url = selfie_url
            if video_intro_url:
                provider.video_intro_url = video_intro_url
            if provider.statut == Provider.Status.REFUSED:
                provider.statut = Provider.Status.PENDING
                provider.refusal_reason = ""
            provider.save()
        else:
            provider = Provider.objects.create(
                user_id=user_id,
                nom=nom,
                specialite=specialite,
                ville=ville,
                latitude=reg_lat,
                longitude=reg_lon,
                statut=Provider.Status.PENDING,
                years_experience=years_exp,
                bio=bio,
                photo_portrait_url=photo_portrait_url,
                cni_url=cni_url,
                cni_recto_url=cni_recto_url,
                kyc_cni_recto_url=cni_recto_url,
                cni_verso_url=cni_verso_url,
                kyc_cni_verso_url=cni_verso_url,
                selfie_url=selfie_url,
                kyc_selfie_url=selfie_url,
                video_intro_url=video_intro_url,
                category=cat_obj,
                metier_propose=metier_propose_obj,
                spec_answers=spec_answers,
            )
        prof = UserProfile.objects.filter(user_id=user_id).first()
        if prof and phone_e164:
            prof.phone_e164 = phone_e164
            prof.save(update_fields=["phone_e164"])
    else:
        provider = Provider.objects.create(
            nom=nom,
            specialite=specialite,
            ville=ville,
            latitude=reg_lat,
            longitude=reg_lon,
            statut=Provider.Status.PENDING,
            years_experience=years_exp,
            bio=bio,
            photo_portrait_url=photo_portrait_url,
            cni_url=cni_url,
            cni_recto_url=cni_recto_url,
            cni_verso_url=cni_verso_url,
            selfie_url=selfie_url,
            video_intro_url=video_intro_url,
            category=cat_obj,
            metier_propose=metier_propose_obj,
            spec_answers=spec_answers,
        )

    # ── Moteur KYC automatique ────────────────────────────────────────────────
    # Sauvegarder les champs KYC complementaires (CNI, MRZ, casier, references)
    _kyc_extra_fields = []
    if casier_url:
        provider.casier_judiciaire_url = casier_url
        _kyc_extra_fields.append("casier_judiciaire_url")
    if _casier_date_obj:
        provider.casier_date_emission = _casier_date_obj
        _kyc_extra_fields.append("casier_date_emission")
    if ref_nom:
        provider.reference_contact_nom = ref_nom
        _kyc_extra_fields.append("reference_contact_nom")
    if ref_tel:
        provider.reference_contact_tel = ref_tel
        _kyc_extra_fields.append("reference_contact_tel")
    if ref2_nom:
        provider.reference_contact_2_nom = ref2_nom
        _kyc_extra_fields.append("reference_contact_2_nom")
    if ref2_tel:
        provider.reference_contact_2_tel = ref2_tel
        _kyc_extra_fields.append("reference_contact_2_tel")
    if rdv_dt is not None:
        provider.entretien_physique_rdv_at = rdv_dt
        _kyc_extra_fields.append("entretien_physique_rdv_at")
    if rdv_lieu:
        provider.entretien_physique_lieu = rdv_lieu
        _kyc_extra_fields.append("entretien_physique_lieu")
    if str(payload.get("cni_number") or "").strip():
        provider.kyc_cni_number = str(payload.get("cni_number") or "").strip()[:80]
        _kyc_extra_fields.append("kyc_cni_number")
    if _cni_expiry_date:
        provider.kyc_cni_expiry = _cni_expiry_date
        _kyc_extra_fields.append("kyc_cni_expiry")
    if _cni_mrz_text:
        provider.kyc_cni_mrz = _cni_mrz_text
        _kyc_extra_fields.append("kyc_cni_mrz")
    if _regime_kyc_cat == "SENSIBLE_CASIER":
        provider.whatsapp_interview_requested = True
        _kyc_extra_fields.append("whatsapp_interview_requested")
    if _kyc_extra_fields:
        provider.save(update_fields=_kyc_extra_fields)

    _cni_recto_b64  = payload.get("cni_recto_b64") or payload.get("cni_b64") or ""
    _cni_verso_b64  = payload.get("cni_verso_b64") or ""
    _selfie_b64     = payload.get("photo_portrait_b64") or payload.get("selfie_b64") or ""
    _cni_number     = str(payload.get("cni_number") or "").strip()

    if _cni_recto_b64 or _selfie_b64:
        try:
            import hashlib as _hashlib
            import base64 as _b64mod

            def _sha256_b64(s: str) -> str:
                raw = s.split(",", 1)[-1].strip()
                try:
                    return _hashlib.sha256(_b64mod.b64decode(raw)).hexdigest()
                except Exception:
                    return _hashlib.sha256(s.encode()).hexdigest()

            from .kyc_engine import run_kyc_verification
            reg_user = User.objects.filter(pk=user_id).first() if user_id else None
            verification = run_kyc_verification(
                cni_number=_cni_number,
                cni_recto_b64=_cni_recto_b64,
                cni_verso_b64=_cni_verso_b64,
                selfie_b64=_selfie_b64,
                hash_recto=_sha256_b64(_cni_recto_b64) if _cni_recto_b64 else "",
                hash_verso=_sha256_b64(_cni_verso_b64) if _cni_verso_b64 else "",
                hash_selfie=_sha256_b64(_selfie_b64) if _selfie_b64 else "",
                cni_expiry=_cni_expiry_date,
                mrz_text=_cni_mrz_text,
                provider_id=provider.id,
                provider_name=provider.nom,
                expected_first_name=(reg_user.first_name if reg_user else "") or "",
                expected_last_name=(reg_user.last_name if reg_user else "") or "",
            )
            provider.auto_check_score  = verification.score
            provider.auto_check_result = verification.to_dict()
            provider.auto_check_at     = timezone.now()

            if verification.auto_decision == "rejected":
                blocking_reasons = [
                    c.detail for c in verification.checks
                    if c.is_blocking and not c.passed
                ]
                provider.statut = Provider.Status.REFUSED
                provider.kyc_status = "rejected"
                provider.refusal_reason = (
                    " | ".join(blocking_reasons)
                    or "Verification automatique echouee (score insuffisant)."
                )
                provider.kyc_rejection_reason = provider.refusal_reason[:500]
                provider.save(update_fields=[
                    "auto_check_score", "auto_check_result", "auto_check_at",
                    "statut", "kyc_status", "refusal_reason", "kyc_rejection_reason",
                ])
                # Notifier le prestataire du rejet automatique
                if user_id:
                    from .push_dispatch import _schedule as _push_schedule
                    _push_schedule(
                        [user_id],
                        "Dossier KYC refusé",
                        f"Votre dossier n'a pas passé la vérification automatique. "
                        f"Motif : {provider.refusal_reason[:200]}",
                    )
            else:
                provider.save(update_fields=[
                    "auto_check_score", "auto_check_result", "auto_check_at",
                ])
                score_label = f"score auto : {verification.score}/100"
                Notification.objects.filter(
                    user__isnull=True,
                    notif_type=Notification.NotifType.VALIDATION,
                    reference=f"PROV-{provider.id}",
                    lu=False,
                ).update(
                    title=f"Nouvelle demande prestataire : {provider.nom} ({score_label})"[:200]
                )
        except Exception as _kyc_err:
            import logging as _log
            _log.getLogger(__name__).error(
                f"KYC engine error for provider {provider.id}: {_kyc_err}"
            )

    _reg_mode = str(payload.get("mode") or "full").strip().lower()
    is_express_prereg = _reg_mode == "express" and not (_cni_recto_b64 or _selfie_b64)
    if is_express_prereg and getattr(provider, "kyc_status", "") in ("", "not_submitted"):
        provider.kyc_status = "not_submitted"
        provider.save(update_fields=["kyc_status"])

    return JsonResponse(
        {
            "ok": True,
            "provider_id": int(provider.id),
            "status": provider.statut,
            "statut": provider.statut,
            "kyc_status": provider.kyc_status or "not_submitted",
            "pre_registered": bool(is_express_prereg),
            "can_explore_app": True,
            "kyc_required_to_operate": provider.statut != Provider.Status.VALID,
            "kyc_score": provider.auto_check_score,
            "linked_user": bool(user_id),
            "email_hint": email[:80] if email else "",
            "regime_kyc": (getattr(cat_obj, "regime_kyc", "STANDARD_TERRAIN") if cat_obj else "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
            "metier_propose": {
                "id": metier_propose_obj.id,
                "nom": metier_propose_obj.nom,
                "votes": metier_propose_obj.votes,
                "statut": metier_propose_obj.statut,
            }
            if metier_propose_obj
            else None,
        },
        status=201,
    )


@require_GET
@require_api_auth(["prestataire", "admin"])
def api_prestataire_requests(request):
    _bootstrap_data()
    status = request.GET.get("status")
    uid = request.api_user_id
    prov = _prestataire_provider_for_user(uid)

    # Compte suspendu : plus aucune demande (ni consultation, ni acceptation).
    if prov and prov.statut == Provider.Status.SUSPENDED:
        return JsonResponse({
            "items": [],
            "suspended": True,
            "message": (prov.refusal_reason or "Compte suspendu.").strip(),
        })

    queryset = Reservation.objects.select_related("assigned_provider").defer(
        *[f"assigned_provider__{f}" for f in PROVIDER_HEAVY_B64_FIELDS]
    )
    if prov:
        from .services.sos_service import find_sector_sos_providers
        now_sos = timezone.now()
        open_sos_ids: list[int] = []
        if not status or status == Reservation.Status.DEMANDE_ENVOYEE:
            open_sos_qs = list(
                Reservation.objects.filter(
                    sos_mode=True,
                    assigned_provider__isnull=True,
                    statut=Reservation.Status.DEMANDE_ENVOYEE,
                )
                .filter(Q(sos_expires_at__isnull=True) | Q(sos_expires_at__gte=now_sos))
                .order_by("-id")[:25]
            )
            for sres in open_sos_qs:
                sector_provs = [p.id for p, _ in find_sector_sos_providers(sres)]
                if prov.id in sector_provs:
                    open_sos_ids.append(sres.id)

        queryset = queryset.filter(
            Q(prestataire_user_id=uid)
            | Q(prestataire=prov.nom)
            | Q(assigned_provider_id=prov.id)
            | Q(id__in=open_sos_ids)
        )
    if status:
        queryset = queryset.filter(statut=status)
    statut_in = (request.GET.get("statut_in") or "").strip()
    if statut_in:
        allowed_st = [s.strip() for s in statut_in.split(",") if s.strip()]
        if allowed_st:
            queryset = queryset.filter(statut__in=allowed_st)
    # Filtre optionnel par reference (recuperation fiable d'une resa precise,
    # ex. ecran « En attente de paiement » : evite le faux 404 du a la pagination).
    ref_filter = request.GET.get("reference")
    if ref_filter:
        queryset = queryset.filter(reference=ref_filter)
    # SOS actifs non reclames en priorite tout en haut, puis plus recentes d'abord
    queryset = queryset.order_by("-sos_mode", "-id")

    # Pre-fetch des reservations deja noteed par le prestataire (evite N+1)
    from .models import ClientRating as _ClientRating

    page_items = list(queryset[:100])
    page_ids = [it.id for it in page_items]
    _rated_ids = set(
        _ClientRating.objects.filter(reservation_id__in=page_ids).values_list(
            "reservation_id", flat=True
        )
    )
    data = []
    for item in page_items:
        prov_obj = item.assigned_provider
        ravg = (
            round(float(prov_obj.average_rating), 1)
            if prov_obj and prov_obj.rating_count
            else 0.0
        )
        client_text = (
            item.description_probleme or item.client_message or ""
        ).strip()
        client_photos = [
            url
            for url in (
                _safe_photo_url(str(p).strip(), request)
                for p in (item.preuve_photos or item.photos_probleme or [])
                if str(p).strip()
            )
            if url
        ]
        # Privacy : tant que le prestataire n'a pas accepté la demande, on
        # cache la rue, le repère et on dégrade lat/lon à ~1 km (2 décimales).
        # Le quartier/ville/pays restent visibles pour qu'il puisse décider.
        # On révèle l'adresse EXACTE dès que la demande est ACCEPTÉE (devis
        # accepté ou au-delà) : le prestataire doit pouvoir s'y rendre. Avant
        # l'acceptation, on masque (rue/repère cachés, lat/lon dégradés ~1 km)
        # pour la vie privée du client.
        _ACCEPTED_STATUSES = {
            "DEVIS_ACCEPTE",
            "Confirmee",
            "INTERVENTION_EN_COURS",
            "En attente client",
            "Terminee",
            "DONE",
        }
        # L'adresse exacte se débloque aussi dès que la caution de visite est
        # réglée (le presta doit pouvoir s'y rendre pour le diagnostic).
        accepted = item.statut in _ACCEPTED_STATUSES or bool(item.caution_payee)
        approx = bool(item.address_is_approximate) and not accepted
        if approx:
            street_out = ""
            repere_out = ""
            label_out = (
                ", ".join(
                    p for p in [item.address_quartier, item.address_ville] if p
                )
                or item.address_quartier
                or item.address_ville
                or "Zone approximative"
            )
            lat_out = round(item.latitude, 2) if item.latitude is not None else None
            lon_out = round(item.longitude, 2) if item.longitude is not None else None
        else:
            street_out = item.address_street or ""
            repere_out = item.address_repere or ""
            label_out = item.address_label or " : "
            lat_out = item.latitude
            lon_out = item.longitude

        # Motif du dernier devis refusé par le client (affiché au presta).
        _last_refused = (
            Devis.objects.filter(reservation=item, statut=Devis.Statut.REFUSE)
            .order_by("-id")
            .first()
        )
        _refus_motif = (_last_refused.refus_motif if _last_refused else "") or ""

        data.append(
            {
                "id": item.id,
                "reference": item.reference,
                "client": item.client,
                "devis_refus_motif": _refus_motif,
                "service": item.title or "Intervention domiciliaire",
                "date": item.location_captured_at.strftime("%d %b %Y")
                if item.location_captured_at
                else " : ",
                "hour": item.location_captured_at.strftime("%H:%M")
                if item.location_captured_at
                else " : ",
                "address": label_out,
                # Adresse structurée  :  affichage pro côté prestataire avec une
                # icône par champ (rue / quartier / ville / pays / repère).
                "address_street": street_out,
                "address_quartier": item.address_quartier or "",
                "address_ville": item.address_ville or "",
                "address_pays": item.address_pays or "",
                "address_repere": repere_out,
                "address_lat": lat_out,
                "address_lon": lon_out,
                "address_is_approximate": approx,
                # Distance réservation ↔ prestataire (km) : permet au presta de
                # juger le trajet AVANT d'accepter, sans dévoiler l'adresse exacte.
                "distance_km": _provider_distance_km(
                    item.latitude, item.longitude, prov
                ),
                # Réponses du client aux questions dynamiques de la catégorie.
                "reponses_exigences": item.reponses_exigences or {},
                # Caution de visite de diagnostic (Phase 3).
                "caution_montant": float(item.caution_montant or 0),
                "caution_motif": item.caution_motif or "",
                "caution_payee": bool(item.caution_payee),
                "visite_effectuee": bool(item.visite_effectuee),
                "description": (
                    client_text or f"Detail de la demande {item.reference}"
                )[:500],
                "client_message": client_text,
                "client_photos": client_photos,
                # Note vocale du client (URL). Sans ça, le lecteur ne s'affichait
                # jamais côté presta (liste ET détail).
                "audio_probleme": item.audio_probleme or "",
                "video_probleme": item.video_probleme or "",
                "disponibilites_client": item.disponibilites_client or "",
                "is_urgent": item.is_urgent,
                "urgence_surcharge_pct": item.urgence_surcharge_pct or 0,
                "sos_mode": bool(getattr(item, "sos_mode", False)),
                "sos_is_night": bool(getattr(item, "sos_is_night", False)),
                "sos_fee_fcfa": int(getattr(item, "sos_fee_fcfa", 0) or 0),
                "sos_sector": getattr(item, "sos_sector", "") or "",
                "sos_expires_at": item.sos_expires_at.isoformat() if getattr(item, "sos_expires_at", None) else None,
                "sos_unclaimed": bool(getattr(item, "sos_mode", False) and item.assigned_provider_id is None),
                "amount": float(item.montant) if item.montant else 0,
                "status": item.statut,
                "payment_type": item.payment_type,
                "mobile_money_operator": item.mobile_money_operator or "",
                "cash_flow_status": item.cash_flow_status,
                # Acompte / solde valides ? Permet de griser Demarrer et de garder
                # les missions especes actives tant que la reception n'est pas confirmee.
                "acompte_valide": bool(item.acompte_valide),
                "solde_valide": bool(item.solde_valide),
                "cash_client_declared_at": item.cash_client_declared_at.isoformat()
                if item.cash_client_declared_at
                else None,
                "cash_prestataire_confirmed_at": item.cash_prestataire_confirmed_at.isoformat()
                if item.cash_prestataire_confirmed_at
                else None,
                "client_confirme_prestation_at": item.client_confirme_prestation_at.isoformat()
                if item.client_confirme_prestation_at
                else None,
                # Date prévue choisie par le client (créneau). Sert à afficher
                # « Disponible dans X jours » et à n'autoriser « Démarrer » que le
                # jour J.
                "scheduled_date": (
                    item.scheduled_date.isoformat()
                    if item.scheduled_date
                    else None
                ),
                "rating": ravg,
                "client_rated": item.id in _rated_ids,
                "prix_propose": float(item.prix_propose) if item.prix_propose else None,
                # Chrono de la prestation : début (Démarrer) + fin (Terminé).
                # Permet d'afficher la durée  :  preuve horodatée côté presta/client.
                "intervention_started_at": item.intervention_started_at.isoformat()
                if item.intervention_started_at
                else None,
                "prestation_terminee_at": item.prestation_terminee_at.isoformat()
                if item.prestation_terminee_at
                else None,
                "arrival_qr_verified": bool(getattr(item, "arrival_qr_verified", False)),
                "garantie_active": bool(getattr(item, "garantie_active", False)),
                "en_route_notified_at": item.en_route_notified_at.isoformat()
                if getattr(item, "en_route_notified_at", None)
                else None,
                "en_route_confirmed_at": item.en_route_confirmed_at.isoformat()
                if getattr(item, "en_route_confirmed_at", None)
                else None,
                "preuve_video_cloture_url": getattr(item, "preuve_video_cloture_url", "") or "",
                "cloture_countdown_end_at": item.cloture_countdown_end_at.isoformat()
                if getattr(item, "cloture_countdown_end_at", None)
                else None,
                "mission_status": item.mission_status,
                "push_acked_at": item.push_acked_at.isoformat()
                if getattr(item, "push_acked_at", None)
                else None,
                "hardware_pickup": (lambda d: {
                    "bon_commande_ref": d.bon_commande_ref,
                    "pickup_code": d.pickup_code,
                    "partner_nom": getattr(d.partner, "nom", ""),
                    "partner_commune": getattr(d.partner, "commune", ""),
                    "amount_fcfa": float(d.amount_fcfa or 0),
                    "statut": d.statut,
                    "pickup_verified_at": d.pickup_verified_at.isoformat() if d.pickup_verified_at else None,
                } if d else None)(item.hardware_disbursements.select_related("partner").first()),
                "bookingId": item.id,
            }
        )
    return JsonResponse({"items": data})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_location_update(request):
    """Met à jour la position GPS ACTUELLE du prestataire connecté.

    Appelé par l'app (LocationReporter) au démarrage et à chaque retour en
    foreground → la position "suit" le prestataire quand il se déplace, au lieu
    de rester figée sur un point d'inscription. Diffuse aussi le changement aux
    clients (temps réel) pour que la carte reflète la nouvelle position.
    """
    prov = _prestataire_provider_for_user(request.api_user_id)
    if not prov:
        return JsonResponse({"error": "provider_not_found"}, status=404)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    try:
        lat = float(payload.get("latitude"))
        lon = float(payload.get("longitude"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid_coordinates"}, status=400)
    # Bornes plausibles (évite d'enregistrer des coordonnées aberrantes).
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return JsonResponse({"error": "coordinates_out_of_range"}, status=400)
    # Défense en profondeur : BABIFIX opère en Côte d'Ivoire. On REFUSE toute
    # position hors CIV (ex. GPS d'émulateur à Shanghai)  :  sinon la position du
    # prestataire serait écrasée par une localisation étrangère. On ignore
    # silencieusement (ok=True) pour ne pas faire échouer l'app.
    if not (4.0 <= lat <= 11.0 and -9.0 <= lon <= -2.0):
        return JsonResponse({"ok": True, "ignored": "out_of_country"})

    fields = ["latitude", "longitude"]
    prov.latitude = lat
    prov.longitude = lon
    ville = str(payload.get("ville", "") or "").strip()[:80]
    # Ne jamais ecraser la ville choisie par le prestataire avec un ping auto "Abidjan"
    explicit_city = bool(payload.get("explicit_city", False))
    current_city = (prov.ville or "").strip()
    if ville and (explicit_city or not current_city or current_city.lower() in ("non precisee", "non précisée")):
        prov.ville = ville
        fields.append("ville")
    prov.save(update_fields=fields)

    # Temps réel : informer les clients que la position a changé (best-effort).
    try:
        from . import realtime
        realtime.broadcast_client_event(
            "provider.location_changed",
            {"provider_id": prov.id, "latitude": lat, "longitude": lon},
        )
    except Exception:
        pass

    return JsonResponse({"ok": True, "latitude": lat, "longitude": lon})


def _saved_address_json(a):
    return {
        "id": a.id,
        "label": a.label,
        "latitude": a.latitude,
        "longitude": a.longitude,
        "address_label": a.address_label,
        "address_repere": a.address_repere,
        "is_default": a.is_default,
    }


@csrf_exempt
@require_http_methods(["GET", "POST", "PATCH", "DELETE"])
@require_api_auth(["client", "admin"])
def api_client_saved_addresses(request, addr_id=None):
    """Carnet d'adresses du client.

    GET    /api/client/addresses              → liste
    POST   /api/client/addresses              → créer {label, latitude, longitude, ...}
    PATCH  /api/client/addresses/<id>         → définir par défaut / renommer
    DELETE /api/client/addresses/<id>         → supprimer
    """
    from .models import ClientSavedAddress

    uid = int(request.api_user_id)

    if request.method == "GET":
        items = ClientSavedAddress.objects.filter(user_id=uid)
        return JsonResponse({"addresses": [_saved_address_json(a) for a in items]})

    if request.method == "DELETE":
        if not addr_id:
            return JsonResponse({"error": "id_required"}, status=400)
        ClientSavedAddress.objects.filter(id=addr_id, user_id=uid).delete()
        return JsonResponse({"ok": True})

    if request.method == "PATCH":
        if not addr_id:
            return JsonResponse({"error": "id_required"}, status=400)
        addr = ClientSavedAddress.objects.filter(id=addr_id, user_id=uid).first()
        if not addr:
            return JsonResponse({"error": "not_found"}, status=404)
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
        fields = []
        if "label" in payload:
            new_label = str(payload.get("label") or "").strip()[:60]
            if new_label:
                addr.label = new_label
                fields.append("label")
        if payload.get("is_default") is True:
            ClientSavedAddress.objects.filter(user_id=uid, is_default=True).update(
                is_default=False
            )
            addr.is_default = True
            fields.append("is_default")
        if fields:
            addr.save(update_fields=fields)
        return JsonResponse({"ok": True, "address": _saved_address_json(addr)})

    # POST  :  créer / mettre à jour
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    label = str(payload.get("label", "") or "").strip()[:60]
    if not label:
        return JsonResponse({"error": "label_required"}, status=400)
    try:
        lat = float(payload.get("latitude"))
        lon = float(payload.get("longitude"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid_coordinates"}, status=400)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return JsonResponse({"error": "coordinates_out_of_range"}, status=400)

    is_default = bool(payload.get("is_default", False))
    if is_default:
        # Une seule adresse par défaut à la fois.
        ClientSavedAddress.objects.filter(user_id=uid, is_default=True).update(
            is_default=False
        )
    addr = ClientSavedAddress.objects.create(
        user_id=uid,
        label=label,
        latitude=lat,
        longitude=lon,
        address_label=str(payload.get("address_label", "") or "")[:255],
        address_repere=str(payload.get("address_repere", "") or "")[:300],
        is_default=is_default,
    )
    return JsonResponse({"ok": True, "address": _saved_address_json(addr)}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_decide_request(request, reference):
    _bootstrap_data()
    reservation = Reservation.objects.filter(reference=reference).first()
    if not reservation:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = request.api_user_id
    prov = _prestataire_provider_for_user(uid)
    if (
        prov
        and reservation.assigned_provider_id
        and reservation.assigned_provider_id != prov.id
    ):
        if reservation.prestataire_user_id and reservation.prestataire_user_id != uid:
            return JsonResponse({"error": "forbidden"}, status=403)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    decision = str(payload.get("decision", "")).strip().lower()
    if decision == "accept":
        sys_cfg = SystemSetting.objects.first()
        if sys_cfg and sys_cfg.maintenance:
            return JsonResponse(
                {
                    "error": "maintenance_active",
                    "message": "Maintenance en cours : l'acceptation de nouvelles demandes est suspendue. Vos interventions deja acceptees restent accessibles.",
                },
                status=503,
            )
    current_status = normalize_reservation_status(reservation.statut)
    new_status = None
    if decision == "accept":
        if current_status == Reservation.Status.PENDING:
            new_status = Reservation.Status.CONFIRMED
        else:
            new_status = Reservation.Status.DEVIS_EN_COURS
    elif decision == "refuse":
        new_status = Reservation.Status.CANCELLED
        reservation.motif_refus_demande = str(payload.get("motif", "") or "")[:500]
    else:
        return JsonResponse({"error": "invalid_decision"}, status=400)

    extra_fields = {"motif_refus_demande": reservation.motif_refus_demande}
    # Privacy : on ne deverrouille PAS address_is_approximate sur un simple accept ;
    # l'adresse fine est debloquee uniquement au paiement de la caution ou a
    # l'acceptation du devis par le client.
    is_valid, allowed = transition_reservation(
        reservation,
        new_status,
        request=request,
        extra_fields=extra_fields,
        motif=reservation.motif_refus_demande,
    )
    if not is_valid:
        return JsonResponse(
            {
                "error": "invalid_transition",
                "current": reservation.statut,
                "allowed": allowed,
            },
            status=400,
        )
    return JsonResponse({"ok": True, "status": reservation.statut, "statut": reservation.statut})


@require_GET
@require_api_auth(["prestataire", "admin"])
def api_prestataire_ratings(request):
    """Avis reçus par le prestataire connecté (avec commentaires et photos)."""
    _bootstrap_data()
    prov = _prestataire_provider_for_user(request.api_user_id)
    if not prov:
        return JsonResponse({"error": "no_provider"}, status=404)
    ratings = (
        Rating.objects.filter(provider=prov)
        .select_related("client", "reservation")
        .order_by("-created_at")[:60]
    )
    items = []
    for r in ratings:
        client_name = r.client.get_full_name() or r.client.username if r.client else " : "
        items.append(
            {
                "id": r.id,
                "note": r.note,
                "commentaire": r.commentaire,
                "photo_attachments": r.photo_attachments or [],
                "client": client_name,
                "service": r.reservation.title if r.reservation else "",
                "reference": r.reservation.reference if r.reservation else "",
                "date": r.created_at.strftime("%d/%m/%Y") if r.created_at else "",
            }
        )
    return JsonResponse(
        {
            "items": items,
            "results": items,
            "average_rating": float(prov.average_rating or 0),
            "rating_count": prov.rating_count or 0,
        }
    )


# ── Vérification disponibilité prestataire ───────────────────────────────────
@require_GET
@require_api_auth(["client"])
def api_client_check_provider_availability(request):
    """Vérifie si un prestataire est disponible à une date/heure donnée."""
    provider_id = request.GET.get("provider_id")
    date_str = request.GET.get("date")
    time_str = request.GET.get("time")

    if not provider_id or not date_str:
        return JsonResponse({"error": "provider_id and date required"}, status=400)

    try:
        prov = Provider.objects.filter(
            id=int(provider_id), statut=Provider.Status.VALID
        ).first()
    except (ValueError, TypeError):
        return JsonResponse({"error": "invalid_provider_id"}, status=400)

    if not prov:
        return JsonResponse({"error": "provider_not_found"}, status=404)

    if not prov.disponible:
        return JsonResponse(
            {
                "available": False,
                "reason": "prestataire_indisponible",
                "message": "Ce prestataire n'est pas disponible actuellement.",
            }
        )

    from datetime import date, time as dt_time
    from .models import PrestataireAvailabilitySlot

    try:
        check_date = date.fromisoformat(date_str)
    except ValueError:
        return JsonResponse({"error": "invalid_date_format"}, status=400)

    unavail = PrestataireUnavailability.objects.filter(
        provider=prov,
        date_debut__lte=check_date,
        date_fin__gte=check_date,
    ).exists()

    if unavail:
        return JsonResponse(
            {
                "available": False,
                "reason": "conge",
                "message": "Ce prestataire est en congés cette journée.",
            }
        )

    slots = PrestataireAvailabilitySlot.objects.filter(
        provider=prov,
        jour_semaine=check_date.weekday(),
        actif=True,
    )

    if not slots.exists():
        return JsonResponse(
            {
                "available": False,
                "reason": "pas_creneau",
                "message": "Ce prestataire ne travaille pas ce jour.",
                "available_days": list(
                    PrestataireAvailabilitySlot.objects.filter(
                        provider=prov,
                        actif=True,
                    )
                    .values_list("jour_semaine", flat=True)
                    .distinct()
                ),
            }
        )

    if time_str:
        try:
            time_str_clean = time_str.strip().replace(".", ":")
            check_time = dt_time.fromisoformat(time_str_clean)
            check_time_minutes = check_time.hour * 60 + check_time.minute

            for slot in slots:
                debut_minutes = slot.heure_debut.hour * 60 + slot.heure_debut.minute
                fin_minutes = slot.heure_fin.hour * 60 + slot.heure_fin.minute

                if debut_minutes <= check_time_minutes <= fin_minutes:
                    return JsonResponse(
                        {
                            "available": True,
                            "provider": {
                                "id": prov.id,
                                "nom": prov.nom,
                                "specialite": prov.specialite,
                            },
                        }
                    )

            return JsonResponse(
                {
                    "available": False,
                    "reason": "hors_creneau",
                    "message": "Ce prestataire n'est pas disponible à cette heure.",
                    "creneaux": [
                        {"debut": str(s.heure_debut), "fin": str(s.heure_fin)}
                        for s in slots
                    ],
                }
            )
        except ValueError:
            pass

    # Avis de conflit NON BLOQUANT (#9) : si le presta a déjà une intervention
    # prévue ce jour-là, on le signale et on propose les prochains jours libres.
    # Le client reste libre de réserver quand même (optionnel).
    _TERMINAL = ("Terminee", "Annulee", "CANCELLED")
    busy_count = (
        Reservation.objects.filter(assigned_provider=prov, scheduled_date=check_date)
        .exclude(statut__in=_TERMINAL)
        .count()
    )
    suggested = []
    notice = ""
    if busy_count > 0:
        from datetime import timedelta as _td
        work_days = set(
            PrestataireAvailabilitySlot.objects.filter(provider=prov, actif=True)
            .values_list("jour_semaine", flat=True)
        )
        d = check_date
        for _ in range(45):
            d = d + _td(days=1)
            if work_days and d.weekday() not in work_days:
                continue
            if PrestataireUnavailability.objects.filter(
                provider=prov, date_debut__lte=d, date_fin__gte=d
            ).exists():
                continue
            taken = (
                Reservation.objects.filter(assigned_provider=prov, scheduled_date=d)
                .exclude(statut__in=_TERMINAL)
                .exists()
            )
            if taken:
                continue
            suggested.append(d.isoformat())
            if len(suggested) >= 3:
                break
        notice = (
            "Ce prestataire a déjà une intervention prévue ce jour-là. "
            "Vous pouvez réserver quand même, ou choisir un autre jour."
        )

    return JsonResponse(
        {
            "available": True,
            "busy_that_day": busy_count > 0,
            "notice": notice,
            "suggested_dates": suggested,
            "provider": {
                "id": prov.id,
                "nom": prov.nom,
                "specialite": prov.specialite,
            },
            "creneaux": [
                {
                    "jour": s.get_jour_semaine_display(),
                    "debut": str(s.heure_debut),
                    "fin": str(s.heure_fin),
                }
                for s in slots
            ],
        }
    )


def _safe_decimal(value) -> Decimal:
    """Convertit une valeur Payment.montant/commission en Decimal."""
    if value is None:
        return Decimal("0")
    try:
        if isinstance(value, (int, float)):
            return Decimal(str(value))
        if hasattr(value, "__float__"):
            return Decimal(str(float(value)))
        raw = str(value).replace("€", "").replace("FCFA", "").replace("XOF", "").strip()
        return Decimal(raw or "0")
    except (ValueError, TypeError):
        return Decimal("0")


@require_GET
@require_api_auth(["prestataire", "admin"])
def api_prestataire_earnings(request):
    _bootstrap_data()
    prov = _prestataire_provider_for_user(request.api_user_id)
    name = prov.nom if prov else ""

    # Détection route /monthly/ : retourne le graphique 6 mois
    if request.path.rstrip("/").endswith("/monthly"):
        return _earnings_monthly_chart(name, prov=prov)

    period = request.GET.get("period", "month")
    if prov is not None:
        qs = Payment.objects.filter(
            Q(reservation__assigned_provider=prov) | Q(prestataire=name),
            etat=Payment.State.COMPLETE,
        ).distinct()
    elif name:
        qs = Payment.objects.filter(prestataire=name, etat=Payment.State.COMPLETE)
    else:
        qs = Payment.objects.none()

    # Exclure les frais d'abonnement Premium et les cautions de visite :
    # seuls les paiements de prestations comptent dans les gains du prestataire.
    qs = qs.exclude(reference__startswith="PREMIUM-").exclude(reference__startswith="CAUTION-")

    # Filtrage par periode via created_at
    from datetime import timedelta
    now = timezone.now()
    if period == "day":
        since = now - timedelta(days=1)
    elif period == "week":
        since = now - timedelta(weeks=1)
    elif period == "all":
        since = None
    else:  # month (default)
        since = now - timedelta(days=30)
    if since is not None:
        qs = qs.filter(created_at__gte=since)

    # Agregation complete (non tronquee aux 20 derniers elements)
    all_rows = list(
        qs.select_related("reservation").order_by("-created_at", "-id")
    )
    gross_total = Decimal("0")
    commission_total = Decimal("0")
    net_total = Decimal("0")

    transactions = []
    for idx, x in enumerate(all_rows):
        m = _safe_decimal(x.montant)
        c = _safe_decimal(x.commission)
        net = max(Decimal("0"), m - c)
        gross_total += m
        commission_total += c
        net_total += net
        if idx < 50:
            res_obj = getattr(x, "reservation", None)
            svc_title = (
                getattr(res_obj, "title", "") or getattr(res_obj, "reference", "") or "Prestation"
                if res_obj
                else "Prestation"
            )
            net_int = int(net.quantize(Decimal("1")))
            transactions.append(
                {
                    "date": x.created_at.strftime("%Y-%m-%d") if x.created_at else "",
                    "client": x.client or "Client",
                    "service": svc_title,
                    "gross": str(int(m.quantize(Decimal("1")))),
                    "commission": str(int(c.quantize(Decimal("1")))),
                    "net": str(net_int),
                    "amount": str(net_int),
                    "status": "Paye" if x.etat == Payment.State.COMPLETE else x.etat,
                }
            )

    # Courbe mensuelle exacte (6 derniers mois calendaires) pour EarningsScreen
    chart_points = _compute_monthly_chart_points(name, prov=prov)

    return JsonResponse({
        "summary": {
            "gross": int(gross_total.quantize(Decimal("1"))),
            "commission": int(commission_total.quantize(Decimal("1"))),
            "net": int(net_total.quantize(Decimal("1"))),
            "count": len(all_rows),
        },
        "chart": [
            {"label": item["label"], "value": item["total_amount"]}
            for item in chart_points
        ],
        "transactions": transactions,
    })


def _shift_month_start(dt, months_back: int):
    """Decale exactement d'un nombre entier de mois calendaires (sans derive 30j)."""
    total_months = (dt.year * 12 + (dt.month - 1)) - months_back
    year = total_months // 12
    month = (total_months % 12) + 1
    return dt.replace(year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0)


def _compute_monthly_chart_points(prestataire_nom: str, prov=None) -> list[dict]:
    """Calcule les gains nets des 6 derniers mois calendaires en 1 requete SQL."""
    now = timezone.now()
    starts = [_shift_month_start(now, i) for i in range(5, -1, -1)]
    oldest = starts[0]
    buckets = {(s.year, s.month): Decimal("0") for s in starts}

    if prov is not None:
        qs = (
            Payment.objects.filter(
                Q(reservation__assigned_provider=prov) | Q(prestataire=prestataire_nom),
                etat=Payment.State.COMPLETE,
                created_at__gte=oldest,
            )
            .exclude(reference__startswith="PREMIUM-")
            .exclude(reference__startswith="CAUTION-")
            .distinct()
        )
    elif prestataire_nom:
        qs = (
            Payment.objects.filter(
                prestataire=prestataire_nom,
                etat=Payment.State.COMPLETE,
                created_at__gte=oldest,
            )
            .exclude(reference__startswith="PREMIUM-")
            .exclude(reference__startswith="CAUTION-")
        )
    else:
        qs = Payment.objects.none()

    for p in qs.only("montant", "commission", "created_at"):
        if not p.created_at:
            continue
        dt_local = timezone.localtime(p.created_at) if timezone.is_aware(p.created_at) else p.created_at
        key = (dt_local.year, dt_local.month)
        if key in buckets:
            net = max(Decimal("0"), _safe_decimal(p.montant) - _safe_decimal(p.commission))
            buckets[key] += net

    return [
        {
            "label": _month_label(s),
            "total_amount": int(buckets[(s.year, s.month)].quantize(Decimal("1"))),
        }
        for s in starts
    ]


def _earnings_monthly_chart(prestataire_nom: str, prov=None) -> JsonResponse:
    """Retourne les 6 derniers mois de revenus complets pour le graphique du dashboard."""
    return JsonResponse({"months": _compute_monthly_chart_points(prestataire_nom, prov=prov)})


def _month_label(dt) -> str:
    """Retourne 'Janv.', 'Févr.', … selon la locale."""
    mois = [
        "", "Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin",
        "Juill.", "Août", "Sept.", "Oct.", "Nov.", "Déc.",
    ]
    return mois[dt.month]


@require_GET
@require_api_auth(["admin"])
def api_admin_financial_summary(request):
    """Resume financier global pour l admin (agregation SQL pure sans boucle N+1)."""
    _bootstrap_data()
    from django.db.models import Sum, Count
    from decimal import Decimal

    all_payments = Payment.objects.all()
    all_reservations = Reservation.objects.all()

    total_montant = all_payments.aggregate(Sum("montant"))["montant__sum"] or Decimal("0")
    total_commission = Decimal("0")
    for raw_comm in all_payments.exclude(commission="").values_list("commission", flat=True):
        if raw_comm:
            try:
                total_commission += Decimal(str(raw_comm).replace(",", "."))
            except Exception:
                pass

    status_counts_map = {
        row["statut"]: row["cnt"]
        for row in all_reservations.values("statut").annotate(cnt=Count("id"))
    }
    reservations_by_status = {
        status_choice[0]: status_counts_map.get(status_choice[0], 0)
        for status_choice in Reservation.Status.choices
    }

    pending_payments = all_reservations.filter(
        statut__in=[Reservation.Status.DONE, Reservation.Status.INTERVENTION_EN_COURS],
        cash_flow_status__in=[
            Reservation.CashFlowStatus.PENDING_PRESTATAIRE,
            Reservation.CashFlowStatus.PENDING_ADMIN,
        ],
    ).count()

    return JsonResponse(
        {
            "total_revenu": float(total_montant),
            "total_commission": float(total_commission),
            "total_net": float(total_montant - total_commission),
            "reservations_count": sum(status_counts_map.values()),
            "payments_count": all_payments.count(),
            "pending_payments": pending_payments,
            "reservations_by_status": reservations_by_status,
        }
    )


@require_GET
@require_api_auth(["client", "prestataire", "admin"])
def api_messages_unread_total(request):
    """Nombre total de messages non lus (badge apps client / prestataire)."""
    uid = int(request.api_user_id)
    return JsonResponse({"total": _unread_messages_total_for_user(uid)})


def _contrat_version() -> str:
    """Version en cours du contrat prestataire (source unique : views_extra)."""
    try:
        from .views_extra import CONTRAT_VERSION
        return CONTRAT_VERSION
    except Exception:
        return "2.0"


def _commission_rate_pct_for(provider) -> int:
    """Taux de commission EFFECTIF en % (entier) pour un prestataire, en
    déléguant à la même source que le devis (_get_effective_commission_rate)."""
    try:
        from .services.wallet_service import _get_effective_commission_rate
        frac = _get_effective_commission_rate(provider)
        return int((Decimal(str(frac)) * Decimal("100")).quantize(Decimal("1")))
    except Exception:
        return 18


def _merit_progress_safe(prov) -> dict:
    try:
        from .services.intelligence_service import get_merit_progress

        return get_merit_progress(prov)
    except Exception:
        return {
            "current_tier": getattr(prov, "artisan_tier", "palier_1_proximite") or "palier_1_proximite",
            "plafond_fcfa": float(getattr(prov, "plafond_intervention_fcfa", 100000) or 100000),
            "completed_jobs": 0,
            "required_jobs": 10,
            "average_rating": float(getattr(prov, "average_rating", 0) or 0),
            "required_rating": 4.5,
            "open_or_lost_disputes": 0,
            "eligible_for_tier2": False,
            "already_tier2_or_higher": False,
        }


def _is_preregistered_blocked(prov) -> bool:
    """True si le prestataire est en pre-inscription express sans KYC valide."""
    return bool(
        prov
        and prov.statut == Provider.Status.PENDING
        and (prov.kyc_status or "not_submitted") in ("", "not_submitted")
    )


@require_GET
@require_api_auth(["prestataire", "admin"])
def api_prestataire_me(request):
    """Profil prestataire + stats reelles (sans donnees de demo)."""
    _bootstrap_data()
    uid = request.api_user_id
    prov = (
        Provider.objects.select_related("category", "user")
        .defer(
            "cni_verso_url",
            "video_intro_url",
            "auto_check_result",
            "before_photos",
            "after_photos",
            "portfolio_photos",
            "kyc_cni_verso_url",
            "kyc_image_hashes",
        )
        .filter(user_id=uid)
        .first()
    )
    if not prov:
        return JsonResponse(
            {"error": "no_provider_profile", "provider": None}, status=404
        )
    qs = Reservation.objects.filter(
        Q(prestataire_user_id=uid)
        | Q(assigned_provider_id=prov.id)
        | Q(prestataire=prov.nom)
    )
    from datetime import timedelta
    from django.db.models import Count, Sum

    month_ago = timezone.now() - timedelta(days=30)
    # Paiements de prestations uniquement (COMPLETE, hors abonnements PREMIUM-*
    # et cautions de visite CAUTION-*). Matching par assigned_provider ou nom.
    base_mission_payments = (
        Payment.objects.filter(
            Q(reservation__assigned_provider=prov) | Q(prestataire=prov.nom),
            etat=Payment.State.COMPLETE,
        )
        .exclude(reference__startswith="PREMIUM-")
        .exclude(reference__startswith="CAUTION-")
        .distinct()
    )
    monthly_payments = base_mission_payments.filter(created_at__gte=month_ago)
    pay_agg = monthly_payments.aggregate(
        gross=Sum("montant"),
        comm=Sum("commission"),
        cnt=Count("id"),
    )
    pay_sum = max(
        Decimal("0"),
        _safe_decimal(pay_agg.get("gross")) - _safe_decimal(pay_agg.get("comm")),
    )
    monthly_payments_count = int(pay_agg.get("cnt") or 0)

    all_pay_agg = base_mission_payments.aggregate(
        gross=Sum("montant"),
        comm=Sum("commission"),
    )
    gains_total = max(
        Decimal("0"),
        _safe_decimal(all_pay_agg.get("gross")) - _safe_decimal(all_pay_agg.get("comm")),
    )
    cat = prov.category

    # Comptages reservations agreges en 1 seule requete SQL (zero N+1)
    _active_statuses = [
        "DEMANDE_ENVOYEE",
        "VISITE_DIAGNOSTIC",
        "DEVIS_EN_COURS",
        "DEVIS_ENVOYE",
        "DEVIS_ACCEPTE",
        "En attente",
        "Confirmee",
        "En cours",
        "INTERVENTION_EN_COURS",
        "En attente client",
    ]
    _cash_pending_q = (
        Q(statut="Terminee", payment_type=Reservation.PaymentType.ESPECES, solde_valide=False)
        & ~Q(cash_flow_status=Reservation.CashFlowStatus.VALIDATED)
    )
    res_agg = qs.aggregate(
        total_non_cancelled=Count("id", filter=~Q(statut="Annulee")),
        actives=Count("id", filter=Q(statut__in=_active_statuses) | _cash_pending_q),
        terminees=Count(
            "id",
            filter=Q(statut="Terminee") & ~_cash_pending_q,
        ),
        suspectes=Count("id", filter=Q(visite_suspecte=True)),
    )
    _reservations_total = int(res_agg.get("total_non_cancelled") or 0)
    _reservations_actives = int(res_agg.get("actives") or 0)
    _prestations_terminees = int(res_agg.get("terminees") or 0)
    _taux_completion = (
        round((_prestations_terminees * 100) / _reservations_total)
        if _reservations_total > 0
        else 100
    )

    # Fiabilite + avertissement anti-contournement (Phase 5)
    from .services.platform_config_service import get_runtime_configs
    _, _rt_cfg = get_runtime_configs()
    _seuil = int(getattr(_rt_cfg, "fiabilite_seuil", 40) or 40)
    _score = int(getattr(prov, "fiabilite_score", 100) or 100)
    _suspectes = int(res_agg.get("suspectes") or 0)

    if _score >= 80:
        _niveau, _niveau_code = "Excellent", "excellent"
    elif _score >= 60:
        _niveau, _niveau_code = "Bon", "bon"
    elif _score >= _seuil:
        _niveau, _niveau_code = "Moyen", "moyen"
    else:
        _niveau, _niveau_code = "À risque", "risque"

    _suspendu = prov.statut == Provider.Status.SUSPENDED

    if _suspendu:
        _avert_actif = True
        _avert_niveau = "suspendu"
        _avert_titre = "Compte suspendu"
        _avert_msg = (
            prov.refusal_reason
            or "Votre compte a été suspendu suite à des contournements répétés "
            "ou une fiabilité trop basse. Contactez l'administrateur pour le "
            "réactiver."
        )
    else:
        _avert_actif = (_score < _seuil) or (_suspectes >= 1)
        _avert_niveau = (
            "critique" if (_score < _seuil or _suspectes >= 2) else "attention"
        )
        if _suspectes >= 1:
            _avert_titre = "Contournement détecté"
            _avert_msg = (
                f"Nous avons repéré {_suspectes} visite(s) où la caution a été "
                "payée mais aucun devis n'a été envoyé via BABIFIX. Traiter un "
                "client en dehors de la plateforme après une visite est interdit "
                "et fait chuter votre fiabilité. Envoyez toujours vos devis dans "
                "l'application. En cas de récidive, votre compte sera suspendu."
            )
        elif _score < _seuil:
            _avert_titre = "Votre fiabilité est basse"
            _avert_msg = (
                "Votre score est passé sous le seuil. Honorez vos rendez-vous et "
                "envoyez vos devis via BABIFIX pour le remonter. Un score trop "
                "bas entraîne une suspension automatique de votre compte."
            )
        else:
            _avert_titre = ""
            _avert_msg = ""

    _fiabilite = {
        "score": _score,
        "seuil": _seuil,
        "niveau": _niveau,
        "niveau_code": _niveau_code,
        "visites_suspectes": _suspectes,
        "suspendu": _suspendu,
        "avertissement": {
            "actif": _avert_actif,
            "niveau": _avert_niveau,
            "titre": _avert_titre,
            "message": _avert_msg,
        },
    }

    from .views_verify import build_wallet_qr_url
    from .models import DigitalContract as _DC_me, PlatformConfig as _PC_me

    return JsonResponse(
        {
            "provider": {
                "id": int(prov.id),
                "verify_qr_url": build_wallet_qr_url("pro", prov.id, request=request),
                "nom": prov.nom,
                # Email du compte : sans lui l'app prestataire enregistrait un
                # email vide dans le profil local (ecran Profil sans adresse).
                "email": (prov.user.email or "") if prov.user_id else "",
                "specialite": prov.specialite,
                "ville": prov.ville,
                "statut": prov.statut,
                "refusal_reason": prov.refusal_reason,
                "photo_url": _safe_photo_url(
                    prov.photo_portrait_url or prov.cni_url or "", request
                ),
                "bio": prov.bio,
                "average_rating": float(prov.average_rating or 0),
                "rating_count": int(prov.rating_count or 0),
                "fiabilite_score": int(getattr(prov, "fiabilite_score", 100) or 100),
                "tarif_horaire": float(prov.tarif_horaire)
                if prov.tarif_horaire is not None
                else None,
                "disponible": prov.disponible,
                "category_nom": (cat.nom if cat else "") or "",
                "category_id": int(cat.id) if cat else None,
                "category_icone_url": (cat.icone_url or "").strip() if cat else "",
                "years_experience": int(prov.years_experience or 0),
                # Champs lus par l'app prestataire au boot pour décider de la
                # route (contrat obligatoire / dashboard / KYC / premium).
                # Signé = accepté ET dans la version EN COURS. Sans le contrôle
                # de version, un changement matériel de clause (ex. suspension
                # automatique) s'appliquerait à des prestataires qui ne l'ont
                # jamais signée → l'app redemande la signature.
                "contrat_signe": bool(prov.contrat_accepte_at)
                and (prov.contrat_version or "") == _contrat_version(),
                "a_numero_retrait": bool((prov.wallet_phone or "").strip()),
                "contrat_accepte_at": prov.contrat_accepte_at.isoformat()
                    if prov.contrat_accepte_at else None,
                "contrat_version": prov.contrat_version or "",
                "kyc_status": prov.kyc_status or "not_submitted",
                "kyc_verified": bool(
                    prov.kyc_status == "approved"
                    or (
                        prov.statut == Provider.Status.VALID
                        and any(
                            bool((getattr(prov, a, "") or "").strip())
                            for a in ("cni_recto_url", "kyc_cni_recto_url", "cni_url", "selfie_url", "kyc_selfie_url")
                        )
                    )
                ),
                "pre_registered": bool(
                    prov.statut == Provider.Status.PENDING
                    and (prov.kyc_status or "not_submitted") in ("", "not_submitted")
                ),
                "can_operate": prov.statut == Provider.Status.VALID,
                "artisan_tier": getattr(prov, "artisan_tier", "palier_1_proximite") or "palier_1_proximite",
                "plafond_intervention_fcfa": float(getattr(prov, "plafond_intervention_fcfa", 100000) or 100000),
                "auto_check_score": getattr(prov, "auto_check_score", None),
                "merit_progress": _merit_progress_safe(prov),
                "premium_tier": prov.premium_tier or "standard",
                "is_premium": bool(prov.is_premium),
                "is_premium_annual": bool(getattr(prov, "is_premium_annual", False)),
                "is_task_force_b2b": bool(getattr(prov, "is_task_force_b2b", False)),
                "b2b_payout_mode": getattr(prov, "b2b_payout_mode", "on_demand") or "on_demand",
                "assistants_policy": prov.get_assistant_policy(),
                "pending_avenant_task_force": (
                    _DC_me.objects.filter(
                        provider=prov,
                        contract_type=_DC_me.ContractType.B2B_TASK_FORCE,
                        status=_DC_me.Status.PENDING,
                    ).exists()
                    if getattr(prov, "is_task_force_b2b", False)
                    else False
                ),
                # Taux de commission EFFECTIF (réduction premium incluse)  :  le
                # même que celui réellement appliqué au devis → l'éditeur de
                # devis l'affiche au lieu d'un 18% figé.
                "commission_rate_effective": _commission_rate_pct_for(prov),
                "solde_wallet_fcfa": int(_safe_decimal(getattr(prov, "solde_fcfa", 0)).quantize(Decimal("1"))),
                "en_periode_probatoire": bool(getattr(prov, "en_periode_probatoire", False)),
                "probation_missions_validees": int(getattr(prov, "probation_missions_validees", 0) or 0),
                "probation_missions_requises": int(getattr(_PC_me.get_solo(), "probation_missions_requises", 5) or 5),
                "bonus_reduction_fcfa": int(_safe_decimal(getattr(prov, "bonus_reduction_fcfa", 0)).quantize(Decimal("1"))),
                "premium_grace_until": (
                    prov.premium_grace_until.isoformat()
                    if getattr(prov, "premium_grace_until", None)
                    else None
                ),
                "premium_in_grace": bool(
                    prov.is_premium
                    and prov.premium_until
                    and prov.premium_until < timezone.now()
                    and prov.premium_grace_until
                    and prov.premium_grace_until > timezone.now()
                ),
                "disputed_hold_fcfa": int(
                    (lambda _ws: _ws.disputed_hold_fcfa(prov))(
                        __import__("adminpanel.services.wallet_service", fromlist=["WalletService"]).WalletService
                    )
                ),
            },
            "stats": {
                "reservations_total": _reservations_total,
                "reservations_actives": _reservations_actives,
                "prestations_terminees": _prestations_terminees,
                "taux_completion": _taux_completion,
                "chiffre_paiements": int(pay_sum.quantize(Decimal("1"))),
                "gains_total_fcfa": int(gains_total.quantize(Decimal("1"))),
                "solde_wallet_fcfa": int(_safe_decimal(getattr(prov, "solde_fcfa", 0)).quantize(Decimal("1"))),
                "nb_paiements": monthly_payments_count,
            },
            "fiabilite": _fiabilite,
            "unread_chat_messages": _unread_messages_total_for_user(uid),
        }
    )


def _ensure_social_profile_entity(user, profile: UserProfile, display_name: str) -> None:
    """Garantit l'existence de la fiche Client ou Provider associee au compte social."""
    if profile.role == UserProfile.Role.PRESTATAIRE:
        Provider.objects.get_or_create(
            user=user,
            defaults={
                "nom": (display_name or user.username)[:120],
                "specialite": "",
                "ville": "Abidjan",
                "statut": Provider.Status.PENDING,
                "kyc_status": "not_submitted",
            },
        )
    elif profile.role == UserProfile.Role.CLIENT:
        Client.objects.get_or_create(
            email=user.email or user.username,
            defaults={"nom": (user.first_name or display_name or user.username)[:120], "ville": "Abidjan"},
        )


def _check_expected_app_role_and_active(profile: UserProfile | None, expected_role: str) -> JsonResponse | None:
    """Refuse un compte desactive ou connecte depuis la mauvaise app mobile."""
    if not profile or not profile.active:
        return JsonResponse({"error": "account_disabled"}, status=403)
    req_role = (expected_role or "").strip().lower()
    if (
        req_role in (UserProfile.Role.CLIENT, UserProfile.Role.PRESTATAIRE)
        and profile.role != req_role
        and profile.role != UserProfile.Role.ADMIN
    ):
        label = "Prestataire" if profile.role == UserProfile.Role.PRESTATAIRE else "Client"
        target_app = "Babifix Pro" if profile.role == UserProfile.Role.PRESTATAIRE else "BABIFIX Client"
        return JsonResponse(
            {
                "error": "wrong_app_role",
                "account_role": profile.role,
                "message": f"Ce compte est enregistré comme {label}. Utilisez l'application {target_app}.",
            },
            status=403,
        )
    return None


@csrf_exempt
@require_http_methods(["POST"])
def api_auth_login(request):
    from .throttle import check_rate_limit, rate_limited_response

    if check_rate_limit(request, "login", max_requests=10, window=60):
        return rate_limited_response()
    _bootstrap_data()
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    username = str(payload.get("username", "")).strip()
    email = str(payload.get("email", "")).strip()
    password = str(payload.get("password", "")).strip()
    if not password:
        return JsonResponse({"error": "username_password_required"}, status=400)

    # Login par email ou username
    login_field = email or username
    if not login_field:
        return JsonResponse({"error": "username_password_required"}, status=400)

    # On accepte comme identifiant : l'email, le nom d'utilisateur, OU le nom
    # complet choisi à l'inscription (Provider.nom / prénom+nom). On rassemble
    # tous les comptes candidats puis on valide le mot de passe sur chacun.
    ident = (email or username).strip()
    ident_l = ident.lower()
    candidates: list = []

    def _add(qs):
        for u in qs:
            if u and all(u.pk != c.pk for c in candidates):
                candidates.append(u)

    if email:
        _add(User.objects.filter(email__iexact=email))
    if username:
        _add(User.objects.filter(username__iexact=username))
        if "@" in username:
            _add(User.objects.filter(email__iexact=username))
    # Par email complet quand l'identifiant en est un (champ générique côté app).
    if "@" in ident:
        _add(User.objects.filter(email__iexact=ident))
    # Par nom complet : prestataires (Provider.nom) puis prénom + nom.
    if ident:
        try:
            prov_uids = [
                uid
                for uid in Provider.objects.filter(nom__iexact=ident)
                .values_list("user_id", flat=True)
                if uid
            ]
            if prov_uids:
                _add(User.objects.filter(id__in=prov_uids))
        except Exception:
            pass
        parts = ident.split()
        if len(parts) >= 2:
            _add(
                User.objects.filter(
                    first_name__iexact=parts[0],
                    last_name__iexact=" ".join(parts[1:]),
                )
            )
        # Nom d'utilisateur exact insensible à la casse (repli).
        _add(User.objects.filter(username__iexact=ident_l))
        # Telephone CI/E.164 -> recherche sur UserProfile.phone_e164
        try:
            from .services.phone_otp_service import phone_lookup_variants
            p_vars = phone_lookup_variants(ident)
            if p_vars:
                p_uids = list(
                    UserProfile.objects.filter(phone_e164__in=p_vars, active=True)
                    .values_list("user_id", flat=True)
                )
                if p_uids:
                    _add(User.objects.filter(id__in=p_uids))
        except Exception:
            pass

    # Anti-timing-attack : on hash TOUJOURS un mot de passe  :  même si user inconnu  : 
    # pour que la durée de la réponse ne révèle pas l'existence d'un compte.
    from django.contrib.auth.hashers import check_password as _hasher_check
    _DUMMY_HASH = (
        "argon2$argon2id$v=19$m=102400,t=2,p=8$"
        "ZHVtbXktc2FsdC1iYWJpZml4$KW5fF3nq3a3WZ9o/9c8Z4w"
    )
    user = None
    for c in candidates:
        if c.check_password(password):
            user = c
            break
    if not user:
        _hasher_check(password, _DUMMY_HASH)
        return JsonResponse({"error": "invalid_credentials"}, status=401)
    if not user.is_active:
        return JsonResponse({"error": "account_disabled"}, status=403)
    profile = UserProfile.objects.filter(user=user, active=True).first()
    if not profile:
        return JsonResponse({"error": "user_role_not_found"}, status=403)
    expected_role = str(payload.get("app_role") or payload.get("expected_role") or "").strip().lower()
    role_err = _check_expected_app_role_and_active(profile, expected_role)
    if role_err is not None:
        return role_err
    token = create_token(user.id, profile.role)
    refresh = create_refresh_token(user.id, profile.role)
    # Mémoriser la dernière connexion (utile pour audits / detection compromise).
    try:
        from django.utils import timezone
        User.objects.filter(pk=user.pk).update(last_login=timezone.now())
    except Exception:
        pass
    return JsonResponse(
        {
            "token": token,
            "access": token,
            "refresh": refresh,
            "role": profile.role,
            "username": user.username,
        }
    )


@csrf_exempt
@require_http_methods(["POST"])
def api_auth_register(request):
    from .throttle import check_rate_limit, rate_limited_response

    if check_rate_limit(request, "register", max_requests=5, window=300):
        return rate_limited_response()
    _bootstrap_data()
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    email = str(payload.get("email", "")).strip().lower()
    email_prefix = email.split("@", 1)[0] if "@" in email else email
    username = str(payload.get("username", "")).strip() or email_prefix
    password = str(payload.get("password", "")).strip()
    role = str(payload.get("role", "")).strip()
    from .services.phone_otp_service import normalize_phone_e164, verify_phone_proof, verify_phone_otp

    raw_phone_e164 = str(payload.get("phone_e164") or payload.get("phone") or "").strip()[:24]
    phone_e164 = normalize_phone_e164(raw_phone_e164) or raw_phone_e164
    phone_proof = str(payload.get("phone_verification_proof") or "").strip()
    phone_otp_code = str(payload.get("phone_otp") or payload.get("otp") or "").strip()
    skip_email_otp = bool(payload.get("skip_email_otp", False))
    country_code = str(payload.get("country_code", "CI") or "CI")[:5]
    # Sécurité : l'auto-inscription publique ne peut JAMAIS attribuer un rôle administrateur
    if role.lower() in ("admin", "super_admin", "moderator", "staff"):
        return JsonResponse({"error": "role_forbidden"}, status=403)
    if role not in {
        UserProfile.Role.CLIENT,
        UserProfile.Role.PRESTATAIRE,
    }:
        return JsonResponse({"error": "invalid_role"}, status=400)

    # Verification OTP telephone si preuve ou code fourni (obligatoire si inscription sans mot de passe)
    phone_verified_flag = False
    if phone_e164 and phone_proof:
        if not verify_phone_proof(phone_proof, phone_e164):
            return JsonResponse({"error": "invalid_phone_proof", "message": "Preuve OTP telephone invalide ou expiree."}, status=400)
        phone_verified_flag = True
    elif phone_e164 and phone_otp_code:
        otp_chk = verify_phone_otp(phone_e164, phone_otp_code)
        if not otp_chk.get("ok"):
            return JsonResponse(otp_chk, status=400)
        phone_verified_flag = True

    # Username auto-genere depuis telephone si absent
    if not username and email:
        username = email_prefix
    if not username and phone_e164:
        digits_u = "".join(ch for ch in phone_e164 if ch.isdigit())
        base_u = f"bfx_{digits_u[-10:]}" if digits_u else "bfx_user"
        username = base_u
        suffix_n = 1
        while User.objects.filter(username__iexact=username).exists():
            suffix_n += 1
            username = f"{base_u}_{suffix_n}"
    if not username:
        return JsonResponse({"error": "username_required"}, status=400)

    import secrets as _secrets
    if not password and phone_verified_flag:
        password = _secrets.token_urlsafe(18)
    if not password:
        return JsonResponse({"error": "password_required"}, status=400)
    if len(password) < 6:
        return JsonResponse({"error": "password_too_short"}, status=400)
    if User.objects.filter(username__iexact=username).exists():
        return JsonResponse({"error": "username_exists"}, status=400)

    # Nom complet choisi à l'inscription (stocké dans first_name pour persister
    # côté serveur  :  sinon le nom serait perdu à la reconnexion / réinstallation).
    full_name = str(payload.get("name") or payload.get("full_name") or "").strip()[:150]
    commune_client = str(payload.get("commune") or payload.get("ville") or "").strip()[:80]
    user = User.objects.create_user(
        username=username,
        password=password,
        email=email if email else None,
    )
    if full_name:
        user.first_name = full_name
        user.save(update_fields=["first_name"])
    # Code de vérification OTP à 6 chiffres lisible et simple pour l'application mobile
    email_token = f"{_secrets.randbelow(900000) + 100000}"
    profile = UserProfile.objects.create(
        user=user,
        role=role,
        active=True,
        phone_e164=phone_e164,
        phone_verified=phone_verified_flag,
        country_code=country_code,
        email_verify_token="" if (role == UserProfile.Role.PRESTATAIRE or phone_verified_flag or skip_email_otp) else email_token,
    )
    # Contournement strict Email OTP pour les artisans ou comptes verifies par Telephone OTP
    should_send_email_otp = (
        bool(user.email)
        and role != UserProfile.Role.PRESTATAIRE
        and not phone_verified_flag
        and not skip_email_otp
    )
    if should_send_email_otp:
        try:
            from .views_v2 import _send_verification_email

            _send_verification_email(user.email, email_token)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "Email de vérification non envoyé pour %s: %s", user.email, e
            )

    # Email de bienvenue  :  EN ARRIÈRE-PLAN (thread daemon). Sur Render, le SMTP
    # peut être lent/bloqué : un envoi synchrone faisait traîner la réponse
    # jusqu'à ce que l'app coupe (timeout 45 s) → CancelledError + inscription
    # qui « n'aboutit pas ». Le compte est déjà créé : l'email ne doit JAMAIS
    # bloquer ni faire échouer l'inscription.
    def _send_welcome_async(u, r):
        try:
            from .views_extra import email_welcome

            email_welcome(u, r)
        except Exception as _e:  # noqa: BLE001
            logger.warning("email_welcome échoué pour %s: %s", getattr(u, "email", "?"), _e)

    try:
        import threading

        threading.Thread(
            target=_send_welcome_async, args=(user, role), daemon=True
        ).start()
    except Exception:
        pass

    # Synchroniser le Client ou le Prestataire dans les tables admin des l'inscription
    if role == UserProfile.Role.CLIENT:
        try:
            client_email = user.email or username
            Client.objects.create(
                nom=full_name or username,
                email=client_email,
                ville=commune_client or country_code,
                reservations=0,
                depense=Decimal("0"),
            )
        except Exception:
            pass  # Ne pas bloquer l'inscription si la synchro échoue
        if commune_client:
            try:
                from .models import ClientSavedAddress
                raw_lat = payload.get("latitude")
                raw_lon = payload.get("longitude")
                try:
                    lat_f = float(raw_lat) if raw_lat not in (None, "") else 5.3600
                    lon_f = float(raw_lon) if raw_lon not in (None, "") else -4.0083
                except (TypeError, ValueError):
                    lat_f, lon_f = 5.3600, -4.0083
                ClientSavedAddress.objects.update_or_create(
                    user=user,
                    is_default=True,
                    defaults={
                        "label": "Domicile",
                        "address_label": commune_client,
                        "latitude": lat_f,
                        "longitude": lon_f,
                    },
                )
            except Exception:
                pass
    elif role == UserProfile.Role.PRESTATAIRE:
        try:
            Provider.objects.get_or_create(
                user=user,
                defaults={
                    "nom": full_name or username,
                    "specialite": "",
                    "ville": commune_client or country_code or "",
                    "wallet_phone": phone_e164[:20] if phone_e164 else "",
                    "statut": Provider.Status.PENDING,
                    "is_approved": False,
                },
            )
        except Exception:
            pass

    try:
        from .perf_signals import invalidate_admin_dashboard_cache
        invalidate_admin_dashboard_cache()
    except Exception:
        pass

    token = create_token(user.id, role)
    refresh = create_refresh_token(user.id, role)
    return JsonResponse(
        {
            "token": token,
            "access": token,
            "refresh": refresh,
            "role": role,
            "username": user.username,
            "name": full_name,
            "phone_e164": phone_e164,
        },
        status=201,
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth()
def api_auth_me(request):
    user = User.objects.filter(id=request.api_user_id).first()
    if not user:
        return JsonResponse({"error": "user_not_found"}, status=404)
    profile = UserProfile.objects.filter(user=user).first()

    # POST : mise à jour du numéro enregistré (réutilisé pour paiement/retraits).
    if request.method == "POST":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, TypeError):
            return JsonResponse({"error": "invalid_json"}, status=400)
        if not profile:
            profile = UserProfile.objects.create(
                user=user, role=request.api_role or "client", active=True
            )
        phone_e164 = str(payload.get("phone_e164") or payload.get("phone") or "").strip()[:24]
        country = str(payload.get("country_code") or "").strip()[:5]
        # Nom complet + email modifiables depuis l'écran « Mon profil ».
        name = str(payload.get("name") or payload.get("full_name") or "").strip()[:150]
        new_email = str(payload.get("email") or "").strip()[:254]
        user_fields = []
        if name and name != user.first_name:
            user.first_name = name
            user_fields.append("first_name")
        if new_email and new_email != (user.email or ""):
            user.email = new_email
            user_fields.append("email")
        if user_fields:
            user.save(update_fields=user_fields)
        fields = []
        if phone_e164:
            profile.phone_e164 = phone_e164
            fields.append("phone_e164")
        if country:
            profile.country_code = country
            fields.append("country_code")
        # Photo de profil (avatar)  :  base64 data:image → fichier (Cloudinary).
        # Ne JAMAIS faire échouer la requête à cause de l'avatar : on isole.
        photo = str(
            payload.get("photo_b64") or payload.get("avatar_b64") or ""
        )
        if photo.startswith("data:image/"):
            try:
                saved = _decode_and_save_media(photo, "avatars", "avatar")
                if saved:
                    profile.avatar_url = saved
                    fields.append("avatar_url")
                else:
                    logger.warning("Avatar non enregistré (données invalides) user=%s", user.id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Echec enregistrement avatar user=%s: %s", user.id, exc)
        # Adresse principale du profil client (persistee dans ClientSavedAddress)
        addr_label = str(payload.get("address") or payload.get("address_label") or payload.get("commune") or "").strip()[:255]
        raw_lat = payload.get("latitude")
        raw_lon = payload.get("longitude")
        if addr_label:
            from .models import ClientSavedAddress
            try:
                lat_f = float(raw_lat) if raw_lat not in (None, "") else 5.3600
                lon_f = float(raw_lon) if raw_lon not in (None, "") else -4.0083
            except (TypeError, ValueError):
                lat_f, lon_f = 5.3600, -4.0083
            default_addr = ClientSavedAddress.objects.filter(user=user, is_default=True).first()
            if default_addr:
                default_addr.address_label = addr_label
                default_addr.latitude = lat_f
                default_addr.longitude = lon_f
                default_addr.save(update_fields=["address_label", "latitude", "longitude", "updated_at"])
            else:
                ClientSavedAddress.objects.create(
                    user=user,
                    label="Domicile",
                    address_label=addr_label,
                    latitude=lat_f,
                    longitude=lon_f,
                    is_default=True,
                )
        if fields:
            profile.save(update_fields=fields)

    from .models import ClientSavedAddress
    def_addr = ClientSavedAddress.objects.filter(user=user, is_default=True).first()
    full_name = (user.first_name or "").strip() or (
        f"{user.first_name} {user.last_name}".strip()
    )
    return JsonResponse(
        {
            "id": int(user.id),
            "username": user.username,
            "name": full_name,
            "email": user.email or "",
            "role": request.api_role,
            "phone_e164": profile.phone_e164 if profile else "",
            "country_code": profile.country_code if profile else "CI",
            "address": def_addr.address_label if def_addr else "",
            "latitude": def_addr.latitude if def_addr else None,
            "longitude": def_addr.longitude if def_addr else None,
            "avatar_url": _safe_photo_url(
                (profile.avatar_url if profile else "") or "", request
            ),
        }
    )


@csrf_exempt
@require_http_methods(["POST", "DELETE"])
@require_api_auth(["client", "prestataire"])
def api_auth_fcm_token(request):
    """Enregistre ou supprime un jeton FCM pour l’utilisateur JWT courant."""
    uid = request.api_user_id
    if request.method == "DELETE":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}
        token = (payload.get("token") or "").strip()
        if not token:
            return JsonResponse({"error": "token_required"}, status=400)
        DeviceToken.objects.filter(user_id=uid, token=token).delete()
        return JsonResponse({"ok": True})
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    token = (payload.get("token") or "").strip()
    if not token or len(token) > 512:
        return JsonResponse({"error": "token_required"}, status=400)
    platform = (payload.get("platform") or "android").strip().lower()[:16]
    if platform not in {"android", "ios", "web"}:
        platform = DeviceToken.Platform.ANDROID
    # App d'origine du jeton : 'client' (BABIFIX) ou 'pro' (BABIFIX PRO).
    app = (payload.get("app") or "client").strip().lower()
    if app not in {"client", "pro"}:
        app = "client"
    DeviceToken.objects.update_or_create(
        token=token,
        defaults={"user_id": uid, "platform": platform, "app": app},
    )
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
def api_auth_google(request):
    from django.conf import settings
    from urllib.parse import quote as _url_quote
    import urllib.request

    from .throttle import check_rate_limit, rate_limited_response

    if check_rate_limit(request, "oauth_google", max_requests=10, window=60):
        return rate_limited_response()

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    id_token = str(payload.get("id_token") or payload.get("idToken") or "").strip()
    requested_role = str(payload.get("role") or "").strip()
    role = requested_role if requested_role in (UserProfile.Role.CLIENT, UserProfile.Role.PRESTATAIRE) else UserProfile.Role.CLIENT

    primary_google_id = str(getattr(settings, "GOOGLE_CLIENT_ID", "") or "").strip()
    allowed_google_ids = (
        [
            cid
            for cid in [
                primary_google_id,
                *(getattr(settings, "GOOGLE_EXTRA_CLIENT_IDS", []) or []),
            ]
            if cid
        ]
        if primary_google_id
        else []
    )
    if not allowed_google_ids:
        return JsonResponse(
            {
                "error": "google_auth_not_configured",
                "message": "GOOGLE_CLIENT_ID non configuré sur le serveur.",
            },
            status=500,
        )

    if not id_token:
        return JsonResponse({"error": "id_token_required"}, status=400)

    try:
        url = f"https://oauth2.googleapis.com/tokeninfo?id_token={_url_quote(id_token, safe='')}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            raw = resp.read()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            token_data = json.loads(raw)
    except Exception:
        return JsonResponse({"error": "invalid_google_token"}, status=401)

    aud = str(token_data.get("aud") or "")
    azp = str(token_data.get("azp") or "")
    if not aud or (aud not in allowed_google_ids and azp not in allowed_google_ids):
        return JsonResponse({"error": "invalid_audience"}, status=401)
    if str(token_data.get("email_verified")).lower() not in ("true", "1"):
        return JsonResponse({"error": "email_not_verified"}, status=401)

    email = str(token_data.get("email") or "").strip().lower()
    if not email:
        return JsonResponse({"error": "email_required"}, status=400)

    name = str(token_data.get("name") or email.split("@")[0]).strip()
    user = User.objects.filter(email__iexact=email).first()
    if user and not user.is_active:
        return JsonResponse({"error": "account_disabled"}, status=403)
    is_new = False
    if not user:
        is_new = True
        base_username = email.split("@")[0][:30] or "google_user"
        username = base_username
        idx = 1
        while User.objects.filter(username=username).exists():
            username = f"{base_username}_{idx}"
            idx += 1
        user = User.objects.create_user(
            username=username,
            email=email,
            first_name=name[:150],
        )
        user.set_unusable_password()
        user.save()

    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={"role": role, "active": True, "email_verified": True},
    )
    role_err = _check_expected_app_role_and_active(profile, requested_role)
    if role_err is not None:
        return role_err
    _ensure_social_profile_entity(user, profile, name)
    token = create_token(user.id, profile.role)
    refresh = create_refresh_token(user.id, profile.role)
    return JsonResponse(
        {
            "ok": True,
            "is_new": is_new,
            "token": token,
            "access_token": token,
            "refresh_token": refresh,
            "role": profile.role,
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "name": user.first_name or name,
                "role": profile.role,
            },
        }
    )


@csrf_exempt
@require_http_methods(["POST"])
def api_auth_apple(request):
    from django.conf import settings
    import jwt as _pyjwt

    from .throttle import check_rate_limit, rate_limited_response

    if check_rate_limit(request, "oauth_apple", max_requests=10, window=60):
        return rate_limited_response()

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    identity_token = str(
        payload.get("identity_token") or payload.get("identityToken") or ""
    ).strip()
    requested_role = str(payload.get("role") or "").strip()
    role = (
        requested_role
        if requested_role in (UserProfile.Role.CLIENT, UserProfile.Role.PRESTATAIRE)
        else UserProfile.Role.CLIENT
    )

    if not (
        settings.APPLE_BUNDLE_ID
        and settings.APPLE_TEAM_ID
        and settings.APPLE_KEY_ID
        and settings.APPLE_PRIVATE_KEY
    ):
        return JsonResponse(
            {
                "error": "apple_auth_not_configured",
                "message": "Apple Sign-In non configuré sur le serveur.",
            },
            status=500,
        )

    if not identity_token:
        return JsonResponse({"error": "identity_token_required"}, status=400)

    try:
        jwk_client = _pyjwt.PyJWKClient("https://appleid.apple.com/auth/keys", cache_keys=True)
        signing_key = jwk_client.get_signing_key_from_jwt(identity_token)
        apple_audiences = list(
            getattr(settings, "APPLE_ALLOWED_BUNDLE_IDS", None)
            or [settings.APPLE_BUNDLE_ID]
        )
        claims = _pyjwt.decode(
            identity_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=apple_audiences,
            issuer="https://appleid.apple.com",
            options={"require": ["iss", "aud", "exp", "sub"]},
        )
    except Exception:
        return JsonResponse({"error": "invalid_apple_token"}, status=401)

    email = str(
        claims.get("email") or payload.get("email") or ""
    ).strip().lower()
    sub = str(claims.get("sub") or "").strip()
    if not email and sub:
        email = f"{sub[:24]}@privaterelay.appleid.com"
    if not email:
        return JsonResponse({"error": "email_required"}, status=400)

    full_name = str(payload.get("full_name") or email.split("@")[0]).strip()
    user = User.objects.filter(email__iexact=email).first()
    if user and not user.is_active:
        return JsonResponse({"error": "account_disabled"}, status=403)
    is_new = False
    if not user:
        is_new = True
        base_username = email.split("@")[0][:30] or "apple_user"
        username = base_username
        idx = 1
        while User.objects.filter(username=username).exists():
            username = f"{base_username}_{idx}"
            idx += 1
        user = User.objects.create_user(
            username=username,
            email=email,
            first_name=full_name[:150],
        )
        user.set_unusable_password()
        user.save()

    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={"role": role, "active": True, "email_verified": True},
    )
    role_err = _check_expected_app_role_and_active(profile, requested_role)
    if role_err is not None:
        return role_err
    _ensure_social_profile_entity(user, profile, full_name)
    token = create_token(user.id, profile.role)
    refresh = create_refresh_token(user.id, profile.role)
    return JsonResponse(
        {
            "ok": True,
            "is_new": is_new,
            "token": token,
            "access_token": token,
            "refresh_token": refresh,
            "role": profile.role,
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "name": user.first_name or full_name,
                "role": profile.role,
            },
        }
    )


@require_GET
@require_api_auth(["prestataire", "admin"])
def api_prestataire_conversations(request):
    uid = request.api_user_id
    convs = (
        Conversation.objects.filter(prestataire_id=uid)
        .select_related("client", "reservation")
        .order_by("-updated_at")  # plus récentes d'abord
    )
    grouped = {}
    order = []
    for c in convs:
        last = c.messages.order_by("-created_at").first()
        if last is None:
            continue
        unread_here = _conversation_unread_for_user(c, uid)
        peer_id = int(c.client_id)
        if peer_id in grouped:
            grouped[peer_id]["unread_count"] += unread_here
            grouped[peer_id]["threads_count"] += 1
            if grouped[peer_id]["threads_count"] > 1:
                grouped[peer_id]["conversation_title"] = (
                    f"{grouped[peer_id]['client_username']} · {grouped[peer_id]['threads_count']} prestations"
                )
            continue
        preview = (last.body[:120] if last.body else "") or (
            "[Photo]" if last.image else ""
        )
        res = c.reservation
        client_label = (c.client.get_full_name() or "").strip() or c.client.username
        entry = {
            "id": int(c.id),
            "client_username": client_label,
            "client_id": peer_id,
            "last_message": preview,
            "updated_at": c.updated_at.isoformat(),
            "last_date": c.updated_at.isoformat(),
            "unread_count": unread_here,
            "threads_count": 1,
            "reservation_reference": res.reference if res else "",
            "conversation_title": (
                f"{res.title or res.reference} · {res.reference}"
                if res
                else client_label
            ),
        }
        grouped[peer_id] = entry
        order.append(peer_id)
    data = [grouped[cid] for cid in order]
    return JsonResponse({"conversations": data})


def _get_reservation_for_ref(reference):
    return (
        Reservation.objects.filter(reference=reference)
        .select_related("assigned_provider")
        .first()
    )


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "admin"])
def api_client_rate_reservation(request, reference):
    """Notation 1 : 5 après prestation terminée (diagramme d'activité notation)."""
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = request.api_user_id
    if res.client_user_id != uid and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)
    _done = (
        res.statut in ("Terminee", "En attente client")
        or bool(getattr(res, "prestation_terminee_at", None))
        or bool(getattr(res, "client_confirme_prestation_at", None))
    )
    if not _done:
        return JsonResponse({"error": "reservation_not_completed"}, status=400)
    if Rating.objects.filter(reservation=res).exists():
        return JsonResponse({"error": "already_rated"}, status=400)
    prov = res.assigned_provider
    if not prov:
        return JsonResponse({"error": "no_provider"}, status=400)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    try:
        note = int(payload.get("note", 0))
    except (TypeError, ValueError):
        note = 0
    if note < 1 or note > 5:
        return JsonResponse({"error": "note_1_to_5"}, status=400)
    commentaire = str(payload.get("commentaire", "") or "")[:2000]
    photo_rows: list[str] = []
    raw_avis = payload.get("photo_attachments") or payload.get("avis_photos") or []
    if isinstance(raw_avis, list):
        for entry in raw_avis[:5]:
            s = str(entry).strip()
            if not s.startswith("data:image/"):
                continue
            if len(s) > 600_000:
                s = s[:600_000]
            photo_rows.append(s)
    Rating.objects.create(
        reservation=res,
        client_id=uid,
        provider=prov,
        note=note,
        commentaire=commentaire,
        photo_attachments=photo_rows,
    )
    recalc_provider_rating_stats(prov)
    return JsonResponse(
        {
            "ok": True,
            "average_rating": prov.average_rating,
            "rating_count": prov.rating_count,
        }
    )


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "admin"])
def api_client_declare_cash(request, reference):
    """Client déclare avoir payé en espèces (séquence paiement espèces)."""
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = request.api_user_id
    if res.client_user_id != uid and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)
    if res.payment_type != Reservation.PaymentType.ESPECES:
        return JsonResponse({"error": "not_cash_reservation"}, status=400)
    # Ordre STRICT : on ne peut déclarer le paiement espèces qu'APRÈS que le
    # prestataire a terminé ET que le client a confirmé la prestation (statut
    # « Terminee » + confirmation). Sinon le cash se bouclerait dès l'acompte,
    # avant même que le presta démarre (« logique bizarre »).
    if res.statut != "Terminee" or not res.client_confirme_prestation_at:
        return JsonResponse(
            {
                "error": "prestation_not_confirmed",
                "message": "Confirmez d'abord la prestation terminée avant de régler en espèces.",
            },
            status=400,
        )
    if res.cash_client_declared_at:
        return JsonResponse({"error": "already_declared"}, status=400)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        body = {}
    from .services.escrow_service import EscrowService
    _q_cash = EscrowService.quote(res)
    expected_cash = (
        _q_cash.cash_remainder
        if _q_cash.devis_id
        else (res.montant_restant or parse_money_amount(res.montant))
    )
    amount_raw = body.get("amount_fcfa")
    if amount_raw is None:
        amount_raw = body.get("montant_fcfa") if "montant_fcfa" in body else body.get("amount")
    if _q_cash.devis_id and amount_raw is None:
        return JsonResponse(
            {
                "error": "amount_fcfa_required",
                "expected_cash_fcfa": int(expected_cash),
                "message": "Veuillez confirmer le montant exact en especes prevu au devis.",
            },
            status=400,
        )
    submitted_dec = None
    if amount_raw is not None:
        try:
            submitted_dec = Decimal(str(amount_raw))
        except Exception:
            return JsonResponse({"error": "invalid_amount_fcfa"}, status=400)
        if abs(submitted_dec - expected_cash) > Decimal("1"):
            return JsonResponse(
                {
                    "error": "cash_amount_mismatch",
                    "expected_cash_fcfa": int(expected_cash),
                    "submitted_fcfa": str(submitted_dec),
                    "message": "Le montant saisi doit correspondre exactement au montant prevu au devis.",
                },
                status=400,
            )
    with transaction.atomic():
        res.cash_client_declared_at = timezone.now()
        res.cash_client_declared_amount = submitted_dec if submitted_dec is not None else expected_cash
        res.cash_flow_status = Reservation.CashFlowStatus.PENDING_PRESTATAIRE
        res.save(
            update_fields=[
                "cash_client_declared_at",
                "cash_client_declared_amount",
                "cash_flow_status",
            ]
        )
        Notification.objects.create(title=f"Client a declare paiement especes: {reference}")
        prov_user_id = (
            res.assigned_provider.user_id
            if res.assigned_provider_id and getattr(res.assigned_provider, "user_id", None)
            else None
        )
        if prov_user_id:
            Notification.objects.create(
                user_id=prov_user_id,
                title=f"Paiement especes declare ({reference})",
                body="Le client a declare vous avoir remis les especes. Glissez pour confirmer la reception.",
                notif_type=Notification.NotifType.PAYMENT,
                reference=res.reference,
            )
            try:
                from .realtime import broadcast_prestataire_user
                broadcast_prestataire_user(
                    prov_user_id,
                    "reservation.cash_declared",
                    {
                        "reference": res.reference,
                        "cash_flow_status": res.cash_flow_status,
                        "status": res.statut,
                    },
                )
            except Exception:
                pass
    return JsonResponse({
        "ok": True,
        "cash_flow_status": res.cash_flow_status,
        "expected_cash_fcfa": int(expected_cash),
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_confirm_cash(request, reference):
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = request.api_user_id
    prov = _prestataire_provider_for_user(uid)
    if request.api_role != "admin":
        if not prov or res.assigned_provider_id != prov.id:
            if res.prestataire_user_id != uid:
                return JsonResponse({"error": "forbidden"}, status=403)
    # HANDSHAKE : le client déclare « j'ai remis l'argent » D'ABORD, puis le
    # prestataire confirme « j'ai reçu ». Si la réservation a été initialisée
    # directement en PENDING_PRESTATAIRE sans timestamp client (workflow 3 étapes
    # avec validation admin), on bascule en PENDING_ADMIN.
    if not res.cash_client_declared_at and res.cash_flow_status != Reservation.CashFlowStatus.PENDING_PRESTATAIRE:
        return JsonResponse(
            {
                "error": "client_not_declared",
                "message": "En attente : le client doit d'abord confirmer avoir remis l'argent.",
            },
            status=400,
        )
    if res.cash_prestataire_confirmed_at:
        return JsonResponse({"error": "already_confirmed"}, status=400)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        body = {}
    from .services.escrow_service import EscrowService
    _q_cash = EscrowService.quote(res)
    expected_cash = (
        _q_cash.cash_remainder
        if _q_cash.devis_id
        else (res.montant_restant or parse_money_amount(res.montant))
    )
    amount_raw = body.get("amount_fcfa")
    if amount_raw is None:
        amount_raw = body.get("montant_fcfa") if "montant_fcfa" in body else body.get("amount")
    if _q_cash.devis_id and amount_raw is None:
        return JsonResponse(
            {
                "error": "amount_fcfa_required",
                "expected_cash_fcfa": int(expected_cash),
                "message": "Veuillez confirmer le montant exact recu en especes prevu au devis.",
            },
            status=400,
        )
    submitted_dec = None
    if amount_raw is not None:
        try:
            submitted_dec = Decimal(str(amount_raw))
        except Exception:
            return JsonResponse({"error": "invalid_amount_fcfa"}, status=400)
        if abs(submitted_dec - expected_cash) > Decimal("1"):
            return JsonResponse(
                {
                    "error": "cash_amount_mismatch",
                    "expected_cash_fcfa": int(expected_cash),
                    "submitted_fcfa": str(submitted_dec),
                    "message": "Le montant confirme differe du montant exact prevu au devis.",
                },
                status=400,
            )
        if (
            res.cash_client_declared_amount is not None
            and abs(submitted_dec - res.cash_client_declared_amount) > Decimal("1")
        ):
            return JsonResponse(
                {
                    "error": "cash_amount_mismatch",
                    "expected_cash_fcfa": int(expected_cash),
                    "client_declared_fcfa": str(res.cash_client_declared_amount),
                    "submitted_fcfa": str(submitted_dec),
                },
                status=400,
            )
    confirmed_amount = submitted_dec if submitted_dec is not None else expected_cash
    if not res.cash_client_declared_at and res.cash_flow_status == Reservation.CashFlowStatus.PENDING_PRESTATAIRE:
        res.cash_prestataire_confirmed_at = timezone.now()
        res.cash_prestataire_confirmed_amount = confirmed_amount
        res.cash_flow_status = Reservation.CashFlowStatus.PENDING_ADMIN
        res.save(update_fields=[
            "cash_prestataire_confirmed_at",
            "cash_prestataire_confirmed_amount",
            "cash_flow_status",
        ])
        return JsonResponse({
            "ok": True,
            "cash_flow_status": res.cash_flow_status,
            "expected_cash_fcfa": int(expected_cash),
        })
    # Les deux parties ont confirme (client a remis, presta a recu) avec montant exact.
    with transaction.atomic():
        res.cash_prestataire_confirmed_at = timezone.now()
        res.cash_prestataire_confirmed_amount = confirmed_amount
        res.cash_admin_validated_at = timezone.now()
        res.cash_flow_status = Reservation.CashFlowStatus.VALIDATED
        res.solde_valide = True
        ref_pay = f"PAY-CASH-{res.reference}"
        commission_val = _q_cash.commission_montant if _q_cash.devis_id else (res.commission or Decimal("0"))
        if _q_cash.devis_id:
            net_cash = _q_cash.cash_remainder
        elif res.montant_restant:
            net_cash = res.montant_restant
        else:
            net_cash = max(Decimal("0"), (res.montant or Decimal("0")) - commission_val)
        res.commission = commission_val
        payment, created = Payment.objects.get_or_create(
            reference=ref_pay,
            defaults={
                "client": res.client,
                "prestataire": res.prestataire,
                "montant": net_cash,
                "commission": Decimal("0"),
                "etat": Payment.State.COMPLETE,
                "reservation": res,
                "type_paiement": Payment.TypePaiement.ESPECES,
                "valide_par_admin": True,
            },
        )
        if not created:
            payment.etat = Payment.State.COMPLETE
            payment.valide_par_admin = True
            payment.save(update_fields=["etat", "valide_par_admin"])
        res.save(update_fields=[
            "cash_prestataire_confirmed_at", "cash_prestataire_confirmed_amount",
            "cash_admin_validated_at", "cash_flow_status", "solde_valide", "commission",
        ])
        # Enregistrer la commission en PlatformRevenue et crediter
        # le surplus eventuel dans le wallet du prestataire
        try:
            from .services.escrow_service import EscrowService
            EscrowService.release_funds(res)
        except Exception as exc:
            logger.exception("release_funds auto-cash %s: %s", res.reference, exc)
        # Attribuer points fidelite client + bonus parrainage 1ere prestation
        try:
            from .services.fidelite_service import FideliteService
            from .services.referral_service import ReferralService
            FideliteService.award_for_reservation(res)
            if res.client_user_id:
                ReferralService.validate_first_booking_reward(res.client_user, reservation=res)
            if res.assigned_provider_id and getattr(res.assigned_provider, "user_id", None):
                ReferralService.validate_first_booking_reward(res.assigned_provider.user, reservation=res)
        except Exception:
            logger.warning("fidelite/referral award cash %s failed", res.reference, exc_info=True)
    # Reçu détaillé au prestataire : preuve + traçabilité (montant total,
    # commission BABIFIX déjà prélevée en ligne, net reçu en espèces).
    _schedule(
        [res.prestataire_user_id] if res.prestataire_user_id else [],
        "BABIFIX  :  Paiement espèces confirmé",
        f"Net reçu {net_cash:.0f} FCFA · commission BABIFIX {commission_val:.0f} FCFA "
        f"(prélevée en ligne) · total {(res.montant or 0):.0f} FCFA  :  {res.reference}.",
        {
            "type": "cash.confirmed",
            "reference": res.reference,
            "gross": str(res.montant or 0),
            "commission": str(commission_val),
            "net": str(net_cash),
        },
    )
    return JsonResponse({
        "ok": True,
        "cash_flow_status": res.cash_flow_status,
        "gross": str(res.montant or 0),
        "commission": str(commission_val),
        "net": str(net_cash),
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_reservation_status(request, reference):
    """Met à jour le statut métier (En cours / Terminee)  :  aligné UML statuts réservation."""
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = request.api_user_id
    prov = _prestataire_provider_for_user(uid)
    if request.api_role != "admin":
        if not prov or (
            res.assigned_provider_id and res.assigned_provider_id != prov.id
        ):
            if res.prestataire_user_id != uid:
                return JsonResponse({"error": "forbidden"}, status=403)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    new_status = normalize_reservation_status(payload.get("status", ""))

    current = normalize_reservation_status(res.statut)
    extra_fields = {}
    if new_status == "En attente client":
        extra_fields["prestation_terminee_at"] = timezone.now()
    is_valid, allowed = transition_reservation(
        res, new_status, request=request, extra_fields=extra_fields
    )
    if not is_valid:
        return JsonResponse(
            {
                "error": "invalid_transition",
                "current": current,
                "allowed": allowed,
            },
            status=400,
        )
    if new_status == "En attente client":
        _schedule(
            [res.client_user_id],
            "BABIFIX  :  Prestation terminée",
            f"Confirmez la prestation {res.reference} avant paiement.",
            {"type": "prestation.terminee", "reference": res.reference},
        )
    return JsonResponse({"ok": True, "status": res.statut})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["admin"])
def api_admin_validate_cash(request, reference):
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if res.cash_flow_status != Reservation.CashFlowStatus.PENDING_ADMIN:
        return JsonResponse({"error": "not_pending_admin"}, status=400)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    action = str(payload.get("action", "validate")).strip().lower()
    prev_cash = res.cash_flow_status
    if action == "validate":
        res.cash_admin_validated_at = timezone.now()
        res.cash_flow_status = Reservation.CashFlowStatus.VALIDATED
        res.solde_valide = True
        res.save(update_fields=["cash_admin_validated_at", "cash_flow_status", "solde_valide"])
        log_admin_action(
            request,
            action=AdminAuditLog.ActionType.PAYMENT_VALIDATED,
            target_type="Reservation",
            target_id=res.id,
            target_label=res.reference,
            before={"cash_flow_status": prev_cash},
            after={"cash_flow_status": res.cash_flow_status},
        )
        return JsonResponse({"ok": True, "cash_flow_status": res.cash_flow_status})
    if action == "refuse":
        motif = str(payload.get("motif", "") or "")[:500]
        res.cash_flow_status = Reservation.CashFlowStatus.REFUSED
        res.cash_refusal_motif = motif
        res.save(update_fields=["cash_flow_status", "cash_refusal_motif"])
        log_admin_action(
            request,
            action=AdminAuditLog.ActionType.OTHER,
            target_type="Reservation",
            target_id=res.id,
            target_label=res.reference,
            before={"cash_flow_status": prev_cash},
            after={"cash_flow_status": res.cash_flow_status, "motif": motif},
        )
        return JsonResponse({"ok": True, "cash_flow_status": res.cash_flow_status})
    return JsonResponse({"error": "invalid_action"}, status=400)


@csrf_exempt
@require_http_methods(["GET", "PATCH", "POST"])
@require_api_auth(["admin"])
def api_admin_provider_detail(request, provider_id):
    """Détail et mise à jour du statut d'un prestataire par l'admin (avec audit)."""
    prov = Provider.objects.filter(
        pk=provider_id, statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False
    ).first()
    if not prov:
        return JsonResponse({"error": "not_found"}, status=404)
    if request.method == "GET":
        return JsonResponse(
            {
                "id": prov.id,
                "nom": prov.nom,
                "statut": prov.statut,
                "specialite": prov.specialite,
                "ville": prov.ville,
                "refusal_reason": prov.refusal_reason,
            }
        )
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    prev_status = prov.statut
    next_status = str(payload.get("statut") or payload.get("status") or "").strip()
    reason = str(payload.get("refusal_reason") or payload.get("reason") or "").strip()[:2000]
    fields = []
    if next_status:
        if next_status == Provider.Status.VALID:
            from .kyc_engine import can_approve_provider_for_regime
            force_no_kyc = bool(payload.get("force_without_kyc") is True)
            ok_reg, err_reg = can_approve_provider_for_regime(prov, force_without_kyc=force_no_kyc)
            if not ok_reg:
                return JsonResponse({"error": "kyc_regime_incomplete", "detail": err_reg}, status=400)
        prov.statut = next_status
        fields.append("statut")
        if next_status == Provider.Status.VALID:
            prov.is_approved = True
            prov.refusal_reason = ""
            fields += ["is_approved", "refusal_reason"]
            if prov.user_id:
                User.objects.filter(pk=prov.user_id).update(is_active=True)
        elif next_status == Provider.Status.REFUSED:
            prov.is_approved = False
            fields.append("is_approved")
    if reason or "refusal_reason" in payload:
        prov.refusal_reason = reason
        if "refusal_reason" not in fields:
            fields.append("refusal_reason")
    if fields:
        prov.save(update_fields=fields)
    action_type = (
        AdminAuditLog.ActionType.PROVIDER_ACCEPTED
        if prov.statut == Provider.Status.VALID
        else (
            AdminAuditLog.ActionType.PROVIDER_REFUSED
            if prov.statut == Provider.Status.REFUSED
            else AdminAuditLog.ActionType.PROVIDER_SUSPENDED
        )
    )
    log_admin_action(
        request,
        action=action_type,
        target_type="Provider",
        target_id=prov.id,
        target_label=prov.nom,
        before={"statut": prev_status},
        after={"statut": prov.statut, "refusal_reason": prov.refusal_reason},
    )
    return JsonResponse({"ok": True, "id": prov.id, "statut": prov.statut})


@require_GET
def api_public_payment_methods(request):
    """5 moyens de paiement (Espèces + 4 Mobile Money CI) avec logos static."""
    rows = [
        {"id": mid, "label": label, "logo_url": _static_absolute(request, path)}
        for mid, path, label in PAYMENT_METHOD_STATIC
    ]
    return JsonResponse({"payment_methods": rows})


@require_GET
def api_public_categories(request):
    """Categories pour vitrine / apps (UML Categorie) avec cache O(1) versionne.

    - Sans parametre (CLIENT) : seules les categories ayant au moins 1
      prestataire valide sont renvoyees (pas de categorie vide cote client).
    - Avec ?all=1 (PRESTATAIRE, a l inscription) : TOUTES les categories,
      car c est la qu il choisit son metier.
    """
    from django.core.cache import cache
    from .perf_signals import get_catalog_cache_version

    include_all = request.GET.get("all") == "1"
    ver = get_catalog_cache_version()
    host = request.get_host()
    cache_key = (
        f"babifix:public:categories:v{ver}:{host}:all"
        if include_all
        else f"babifix:public:categories:v{ver}:{host}:client"
    )
    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)
    except Exception:
        pass

    _bootstrap_data()
    rows = []
    cats = (
        Category.objects.filter(actif=True, is_deleted=False)
        .annotate(
            providers_count=Count(
                "providers",
                filter=Q(providers__statut=Provider.Status.VALID, providers__is_deleted=False),
            )
        )
        .order_by("ordre_affichage", "nom")
    )
    for cat in cats:
        # Côté client : on masque les catégories sans aucun prestataire validé.
        if not include_all and cat.providers_count == 0:
            continue
        icon_url = ""
        if (cat.icone_url or "").strip().startswith("http"):
            icon_url = cat.icone_url.strip()
        elif (cat.icone_slug or "").strip():
            slug = cat.icone_slug.strip()
            relative = f"/{settings.STATIC_URL.strip('/')}/category-icons/{slug}.svg"
            try:
                icon_url = request.build_absolute_uri(relative)
            except Exception:
                icon_url = relative
        rows.append({
            "id": cat.id,
            "nom": cat.nom,
            "icone_slug": cat.icone_slug or "",
            "icone_url": icon_url,
            "icon_emoji": "",
            "services": cat.services,
            "reservations": cat.reservations,
            "providers_count": cat.providers_count,
            # Devis intelligent (Phase 2) : profil + questions dynamiques.
            # STANDARD + liste vide = formulaire actuel (rétrocompatible).
            "profil_devis": cat.profil_devis or "STANDARD",
            "template_exigences": cat.template_exigences or [],
            "regime_kyc": getattr(cat, "regime_kyc", "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
            "groupe": getattr(cat, "groupe", "Maison & BTP") or "Maison & BTP",
            "search_keywords": getattr(cat, "search_keywords", "") or "",
            "registration_questions": getattr(cat, "registration_questions", None) or [],
        })
    payload_out = {
        "categories": rows,
        "icon_library": [{"slug": s, "label": lb} for s, lb in CATEGORY_ICON_SLUGS],
    }
    try:
        cache.set(cache_key, payload_out, 300)
    except Exception:
        pass
    return JsonResponse(payload_out)


@require_GET
def api_provider_requirements(request, provider_id):
    """Profil de devis + questions dynamiques de la catégorie d'un prestataire.

    L'app client appelle cet endpoint avec l'id du prestataire choisi (qu'elle
    possède déjà) pour savoir quelles questions afficher au moment de la demande.
    Réponse par défaut (prestataire/catégorie introuvable, ou catégorie STANDARD
    non configurée) : profil STANDARD + liste vide → l'app garde son formulaire
    actuel (rétrocompatible).
    """
    prov = (
        Provider.objects.select_related("category")
        .filter(pk=provider_id)
        .first()
    )
    cat = prov.category if prov else None
    if not cat:
        return JsonResponse({
            "profil_devis": "STANDARD",
            "template_exigences": [],
            "regime_kyc": "STANDARD_TERRAIN",
            "groupe": "Maison & BTP",
            "registration_questions": [],
        })
    return JsonResponse({
        "profil_devis": cat.profil_devis or "STANDARD",
        "template_exigences": cat.template_exigences or [],
        "regime_kyc": getattr(cat, "regime_kyc", "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
        "groupe": getattr(cat, "groupe", "Maison & BTP") or "Maison & BTP",
        "registration_questions": getattr(cat, "registration_questions", None) or [],
        "category_id": cat.id,
        "category_nom": cat.nom,
    })


def _payment_complete_exists(res: Reservation) -> bool:
    return Payment.objects.filter(reservation=res, etat=Payment.State.COMPLETE).exists()


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "admin"])
def api_client_confirm_prestation(request, reference):
    """Client confirme la prestation terminée par le prestataire (avant paiement)."""
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    if res.client_user_id != uid and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)
    if res.statut not in ("En attente client", "Terminee"):
        return JsonResponse(
            {"error": "invalid_state", "detail": "Statut attendu: En attente client ou Terminee"},
            status=400,
        )
    if res.dispute_ouverte:
        return JsonResponse({"error": "dispute_open"}, status=400)
    now_ts = timezone.now()
    _ok, _err = transition_reservation(
        res,
        "Terminee",
        request=request,
        extra_fields={"client_confirme_prestation_at": now_ts},
    )
    if not _ok:
        return JsonResponse({"error": "transition_invalide", "detail": _err}, status=400)
    # Programme de fidélité : créditer les points au client
    points_gagnes = 0
    try:
        from .services.fidelite_service import FideliteService
        points_gagnes = FideliteService.award_for_reservation(res)
    except Exception:
        logger.exception("fidélité: échec attribution points %s", res.reference)
    # Progression au merite prestataire : deblocage automatique Niveau 2 (500 000 FCFA)
    try:
        if res.assigned_provider_id:
            from .services.intelligence_service import check_and_apply_merit_upgrade
            check_and_apply_merit_upgrade(res.assigned_provider)
    except Exception:
        logger.warning("merit upgrade check failed for %s", res.reference, exc_info=True)
    _schedule(
        [res.prestataire_user_id],
        "BABIFIX  :  Client a confirmé",
        f"Réservation {res.reference}  :  vous pouvez demander le paiement.",
        {"type": "client.confirmed", "reference": res.reference},
    )
    # Reçu FINAL par e-mail à la confirmation (fin du parcours). On envoie le
    # reçu du dernier paiement complété (le PDF récapitule le total de la
    # prestation). Silencieux en cas d'échec  :  ne bloque jamais la confirmation.
    try:
        from .geniuspay import _send_receipt_email
        last_pay = (
            Payment.objects.filter(reservation=res, etat=Payment.State.COMPLETE)
            .order_by("-id")
            .first()
        )
        if last_pay:
            _send_receipt_email(last_pay)
    except Exception:
        logger.warning("Reçu final: échec envoi pour %s", res.reference, exc_info=True)
    return JsonResponse({"ok": True, "status": res.statut, "points_fidelite_gagnes": points_gagnes})


from django.db import transaction

@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "admin"])
def api_client_pay_post_prestation(request, reference):
    """Enregistre le paiement après prestation (MVP : statut + historique, pas agrégateur)."""
    _bootstrap_data()
    res = _get_reservation_for_ref(reference)
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    if res.client_user_id != uid and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)
    if res.statut != "Terminee" or not res.client_confirme_prestation_at:
        return JsonResponse({"error": "invalid_state"}, status=400)
    if res.dispute_ouverte:
        return JsonResponse({"error": "dispute_open"}, status=400)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    mid = str(payload.get("payment_method_id", "") or "").strip().upper()
    valid_ids = {x[0] for x in PAYMENT_METHOD_STATIC}
    if mid not in valid_ids:
        return JsonResponse(
            {"error": "invalid_payment_method", "allowed": list(valid_ids)}, status=400
        )
    note = str(payload.get("message", "") or "")[:2000]
    ref_pay = f"PAY-{res.reference}-{int(timezone.now().timestamp())}"
    commission = res.commission or Decimal("0")
    # Utiliser le payment_type déjà choisi par le client lors de la création
    # (ne pas le redemander ici)
    if res.payment_type == Reservation.PaymentType.ESPECES:
        tp = Payment.TypePaiement.ESPECES
    else:
        tp = Payment.TypePaiement.MOBILE_MONEY
    idem_key = payload.get("idempotency_key", "")
    try:
        with transaction.atomic():
            res.payment_client_note = note
            # Ne pas ré-écrire payment_type  :  il a été choisi à la création
            # Seulement mettre à jour l'opérateur si Mobile Money
            if res.payment_type != Reservation.PaymentType.ESPECES:
                op_map = {
                    "ORANGE_MONEY": Reservation.MobileMoneyOperator.ORANGE_MONEY,
                    "MTN_MOMO": Reservation.MobileMoneyOperator.MTN_MOMO,
                    "WAVE": Reservation.MobileMoneyOperator.WAVE,
                    "MOOV": Reservation.MobileMoneyOperator.MOOV,
                }
                op = op_map.get(str(payload.get("mobile_money_operator", "")).strip().upper())
                if op:
                    res.mobile_money_operator = op
            res.save(update_fields=["payment_client_note", "mobile_money_operator"])
            Payment.objects.create(
                reference=ref_pay,
                client=res.client,
                prestataire=res.prestataire,
                montant=res.montant,
                commission=str(commission),
                etat=Payment.State.COMPLETE,
                reservation=res,
                type_paiement=tp,
                valide_par_admin=False,
                idempotency_key=idem_key,
            )
    except Exception as e:
        return JsonResponse({"error": "transaction_failed", "detail": str(e)}, status=500)
    _schedule(
        [res.prestataire_user_id],
        "BABIFIX - Paiement enregistre",
        f"{res.reference} - {mid}",
        {"type": "payment.recorded", "reference": res.reference},
    )
    return JsonResponse({"ok": True, "payment_reference": ref_pay})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_pay_deposit(request, reference):
    """Le client paie l'acompte après acceptation du devis.

    L'acompte est TOUJOURS payé par mobile money (c'est la commission BABIFIX).
    Le pourcentage dépend du mode global choisi :
      - MOBILE_MONEY global → 30% d'acompte, solde 70% aussi en mobile money
      - ESPECES global      → 18% d'acompte, solde 82% en cash au prestataire
    """
    from decimal import Decimal
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    if res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)
    if res.statut != Reservation.Status.DEVIS_ACCEPTE:
        return JsonResponse({"error": "invalide", "detail": "Le devis doit d'abord être accepté."}, status=400)
    if res.acompte_valide:
        return JsonResponse({"error": "deja_paye", "detail": "L'acompte a déjà été payé."}, status=409)

    montant_total = res.montant or Decimal("0")

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        payload = {}

    # Opérateur mobile money pour le paiement de l'acompte (obligatoire)
    operator = str(payload.get("mobile_money_operator", "") or "").strip().upper()
    valid_operators = {"ORANGE_MONEY", "MTN_MOMO", "WAVE", "MOOV"}
    if operator not in valid_operators:
        return JsonResponse(
            {"error": "operateur_invalide", "allowed": list(valid_operators)},
            status=400,
        )

    # Mode global (espèces ou mobile money)  :  déduit de la réservation
    overall = res.payment_type
    if not overall:
        overall = str(payload.get("overall_type", "")).strip().upper()
    if overall not in ("ESPECES", "MOBILE_MONEY"):
        return JsonResponse(
            {"error": "type_global_invalide", "detail": "Précisez overall_type : ESPECES ou MOBILE_MONEY."},
            status=400,
        )

    # Acompte = part payée en ligne. Pour ESPECES, l'acompte EST la commission
    # BABIFIX : on utilise d'abord le taux figé du devis accepté (s'il existe),
    # sinon le taux effectif du prestataire (réductions premium incluses).
    if overall == "ESPECES":
        pct = Decimal("0.18")
        accepted_devis = (
            Devis.objects.filter(reservation=res, statut=Devis.Statut.ACCEPTE)
            .order_by("-created_at")
            .first()
        )
        if accepted_devis is not None and getattr(accepted_devis, "commission_rate", None) is not None:
            pct = (Decimal(str(accepted_devis.commission_rate)) / Decimal("100")).quantize(Decimal("0.0001"))
        else:
            prov_for_rate = res.assigned_provider
            if prov_for_rate is not None:
                try:
                    from .services.wallet_service import _get_effective_commission_rate
                    pct = _get_effective_commission_rate(prov_for_rate)
                except Exception:
                    pct = Decimal("0.18")
    else:
        pct = Decimal("0.30")
    acompte = (montant_total * pct).quantize(Decimal("1"))
    if acompte < Decimal("500"):
        acompte = Decimal("500")
    if acompte > montant_total:
        acompte = montant_total
    restant = montant_total - acompte

    with transaction.atomic():
        res = Reservation.objects.select_for_update().get(pk=res.pk)
        if res.acompte_valide:
            return JsonResponse({"error": "deja_paye", "detail": "L'acompte a déjà été payé."}, status=409)
        res.montant_verse = acompte
        res.montant_restant = restant
        res.acompte_valide = True
        # N'écrase pas payment_type  :  il a été choisi à la création
        res.mobile_money_operator = operator
        res.save(update_fields=[
            "montant_verse", "montant_restant", "acompte_valide",
            "mobile_money_operator",
        ])
        # Pour ESPECES, l'acompte payé en ligne EST la commission BABIFIX : on
        # l'enregistre comme telle (commission = montant ⇒ net 0 pour le presta).
        # Ainsi les gains du presta ne comptent PAS l'acompte (pas de double
        # comptage), et la commission est comptée une seule fois.
        # Pour MOBILE_MONEY, l'acompte fait partie du séquestre destiné au
        # prestataire → commission = 0.
        acompte_commission = acompte if overall == "ESPECES" else Decimal("0")
        Payment.objects.create(
            reference=f"ACOMPTE-{res.reference}-{int(timezone.now().timestamp())}",
            client=res.client,
            prestataire=res.prestataire,
            montant=acompte,
            commission=acompte_commission,
            etat=Payment.State.COMPLETE,
            reservation=res,
            type_paiement=Payment.TypePaiement.MOBILE_MONEY,
            valide_par_admin=False,
        )

    hardware_order = None
    try:
        from .services.escrow_service import EscrowService
        hardware_order = EscrowService.ensure_hardware_pickup_order(res)
    except Exception:
        hardware_order = None

    _schedule(
        [res.prestataire_user_id],
        "BABIFIX  :  Acompte reçu",
        f"L'acompte de {acompte} FCFA a été payé pour {res.reference}. Vous pouvez démarrer.",
        {
            "type": "deposit.paid",
            "reference": res.reference,
            "pickup_code": hardware_order.pickup_code if hardware_order else "",
        },
    )
    return JsonResponse({
        "ok": True,
        "acompte": str(acompte),
        "restant": str(restant),
        "overall_type": overall,
        "pct": str(pct),
        "mission_status": res.mission_status,
        "bon_commande_ref": hardware_order.bon_commande_ref if hardware_order else "",
        "pickup_code": hardware_order.pickup_code if hardware_order else "",
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_pay_caution(request, reference):
    """Le client règle la caution de visite de diagnostic.

    Suit le même modèle que l'acompte (enregistre un Payment + une commission
    de plateforme). La caution débloque l'adresse exacte et fait repartir la
    demande vers le devis. Elle sera déduite du prix final si le devis est
    accepté.
    """
    from decimal import Decimal
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if res.client_user_id != int(request.api_user_id):
        return JsonResponse({"error": "forbidden"}, status=403)
    if res.statut != Reservation.Status.VISITE_DIAGNOSTIC:
        return JsonResponse(
            {"error": "invalide", "detail": "Aucune visite en attente de caution."},
            status=400,
        )
    if res.caution_payee:
        return JsonResponse(
            {"error": "deja_paye", "detail": "La caution a déjà été réglée."},
            status=409,
        )
    montant = res.caution_montant or Decimal("0")
    if montant <= 0:
        return JsonResponse({"error": "caution_absente"}, status=400)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        payload = {}
    operator = str(payload.get("mobile_money_operator", "") or "").strip().upper()
    valid_operators = {"ORANGE_MONEY", "MTN_MOMO", "WAVE", "MOOV"}
    if operator not in valid_operators:
        return JsonResponse(
            {"error": "operateur_invalide", "allowed": list(valid_operators)},
            status=400,
        )

    from .models import PlatformRevenue, PlatformConfig
    cfg = PlatformConfig.get_solo()
    # Phase 5  :  le TRANSPORT (caution) revient à 100 % au prestataire : BABIFIX ne
    # prélève plus aucun pourcentage sur la caution. À la place, un FRAIS FIXE de
    # mise en relation est payé EN PLUS par le client (revenu BABIFIX garanti sur
    # la visite, sans grignoter le défraiement du presta). Le client règle donc
    # « caution (transport) + frais » par mobile.
    frais = Decimal(str(cfg.frais_mise_en_relation_fcfa or 0))
    total_client = montant + frais

    with transaction.atomic():
        res = Reservation.objects.select_for_update().get(pk=res.pk)
        if res.caution_payee:
            return JsonResponse(
                {"error": "deja_paye", "detail": "La caution a déjà été réglée."},
                status=409,
            )
        # La caution reglee debloque l'adresse exacte et relance le devis.
        _ok, _err = transition_reservation(
            res,
            Reservation.Status.DEVIS_EN_COURS,
            request=request,
            extra_fields={
                "caution_payee": True,
                "address_is_approximate": False,
                "mobile_money_operator": operator,
            },
        )
        if not _ok:
            return JsonResponse({"error": "invalid_transition", "allowed": _err}, status=400)
        # Caution = transport, 100 % prestataire → commission 0.
        pay = Payment.objects.create(
            reference=f"CAUTION-{res.reference}-{int(timezone.now().timestamp())}",
            client=res.client,
            prestataire=res.prestataire,
            montant=montant,
            commission=Decimal("0"),
            etat=Payment.State.COMPLETE,
            reservation=res,
            type_paiement=Payment.TypePaiement.MOBILE_MONEY,
            valide_par_admin=False,
        )
        # Frais fixe de mise en relation → revenu BABIFIX (payé en plus).
        if frais > 0:
            PlatformRevenue.objects.create(
                amount_fcfa=frais,
                source=PlatformRevenue.Source.COMMISSION,
                reference=res.reference,
                description=f"Frais de mise en relation (visite) {res.reference}",
                payment=pay,
            )

    _schedule(
        [res.prestataire_user_id] if res.prestataire_user_id else [],
        "Caution réglée",
        (
            f"Le transport de {int(montant)} FCFA est réglé pour {res.reference}. "
            "Vous pouvez organiser la visite puis envoyer le devis."
        ),
        {"type": "caution.paid", "reference": res.reference},
    )
    return JsonResponse({
        "ok": True,
        "caution": str(int(montant)),
        "frais_mise_en_relation": str(int(frais)),
        "total": str(int(total_client)),
        "statut": res.statut,
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_pay_remainder(request, reference):
    """Le client paie le solde restant par mobile money (uniquement si mode global MOBILE_MONEY).

    Si le mode global est ESPECES, le solde est payé en cash au prestataire (pas via cette API).
    """
    from decimal import Decimal
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    if res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)
    if res.statut not in ("Terminee", "En attente client"):
        return JsonResponse({"error": "invalide", "detail": "Le prestataire doit d'abord terminer l'intervention."}, status=400)
    if not res.acompte_valide:
        return JsonResponse({"error": "acompte_requis", "detail": "L'acompte doit d'abord être payé."}, status=400)
    if res.solde_valide:
        return JsonResponse({"error": "deja_paye", "detail": "Le solde a déjà été payé."}, status=409)
    if res.payment_type != "MOBILE_MONEY":
        return JsonResponse(
            {"error": "pas_en_ligne", "detail": "Paiement en espèces  :  réglez le solde directement au prestataire."},
            status=400,
        )

    montant_restant = res.montant_restant or Decimal("0")
    if montant_restant <= Decimal("0"):
        return JsonResponse({"error": "rien_a_payer", "detail": "Aucun solde restant dû."}, status=400)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        payload = {}
    operator = str(payload.get("mobile_money_operator", "") or "").strip().upper()
    valid_operators = {"ORANGE_MONEY", "MTN_MOMO", "WAVE", "MOOV"}
    if operator not in valid_operators:
        return JsonResponse({"error": "operateur_invalide", "allowed": list(valid_operators)}, status=400)

    with transaction.atomic():
        res = Reservation.objects.select_for_update().get(pk=res.pk)
        if res.solde_valide:
            return JsonResponse({"error": "deja_paye", "detail": "Le solde a déjà été payé."}, status=409)
        res.montant_verse = (res.montant_verse or Decimal("0")) + montant_restant
        res.montant_restant = Decimal("0")
        res.solde_valide = True
        res.mobile_money_operator = operator
        res.save(update_fields=["montant_verse", "montant_restant", "solde_valide", "mobile_money_operator"])
        Payment.objects.create(
            reference=f"SOLDE-{res.reference}-{int(timezone.now().timestamp())}",
            client=res.client,
            prestataire=res.prestataire,
            montant=montant_restant,
            commission=Decimal("0"),
            etat=Payment.State.COMPLETE,
            reservation=res,
            type_paiement=Payment.TypePaiement.MOBILE_MONEY,
            valide_par_admin=False,
        )

    try:
        from .services.escrow_service import EscrowService
        EscrowService.release_funds(res)
    except Exception as e:
        logger.exception("release_funds %s: %s", res.reference, e)

    _schedule(
        [res.prestataire_user_id],
        "BABIFIX  :  Paiement final reçu",
        f"Le solde de {montant_restant} FCFA a été payé pour {res.reference}.",
        {"type": "remainder.paid", "reference": res.reference},
    )
    return JsonResponse({"ok": True, "montant": str(montant_restant), "solde_valide": True})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "prestataire", "admin"])
def api_client_message_delete(request, message_id):
    """Suppression logique d’un message (auteur ou destinataire de la conversation)."""
    _bootstrap_data()
    try:
        mid = int(message_id)
    except ValueError:
        return JsonResponse({"error": "invalid_id"}, status=400)
    msg = Message.objects.filter(pk=mid).select_related("conversation").first()
    if not msg:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    conv = msg.conversation
    if uid not in (conv.client_id, conv.prestataire_id) and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)
    msg.deleted = True
    msg.save(update_fields=["deleted"])
    return JsonResponse({"ok": True})


def _authorize_admin_session_or_jwt(request):
    """Autorise soit un compte Django staff/superuser en session (+ CSRF sur écriture), soit un Bearer JWT admin actif."""
    from .auth import _is_user_active_and_role_ok, enforce_session_csrf

    if getattr(request, "user", None) and request.user.is_authenticated:
        if request.user.is_active and (request.user.is_staff or request.user.is_superuser):
            csrf_err = enforce_session_csrf(request)
            if csrf_err is not None:
                return False, JsonResponse({"error": "csrf_failed"}, status=403)
            return True, None
        return False, JsonResponse({"error": "admin_required"}, status=403)
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        from .auth import verify_token
        token = auth_header.split(" ", 1)[1].strip()
        payload = verify_token(token)
        if not payload:
            return False, JsonResponse({"error": "invalid_token"}, status=401)
        if payload.get("role") != "admin":
            return False, JsonResponse({"error": "admin_required"}, status=403)
        raw_uid = payload.get("uid") or payload.get("user_id") or payload.get("sub")
        try:
            uid_val = int(raw_uid) if raw_uid is not None else None
        except (ValueError, TypeError):
            return False, JsonResponse({"error": "invalid_token"}, status=401)
        if not _is_user_active_and_role_ok(uid_val, "admin"):
            return False, JsonResponse({"error": "account_disabled"}, status=403)
        request.api_user_id = uid_val
        request.api_role = "admin"
        return True, None
    return False, JsonResponse({"error": "unauthorized"}, status=401)


def _wants_json_error(request) -> bool:
    accept = (request.headers.get("Accept") or "").lower()
    return request.path.startswith("/api/") or (
        "application/json" in accept and "text/html" not in accept
    )


_ADMIN_ERROR_CATALOG = {
    400: (
        "400.html",
        "400",
        "Requête invalide.",
        "Requête invalide",
        "Les paramètres transmis ne sont pas valides ou sont incomplets.",
    ),
    403: (
        "403.html",
        "403",
        "Accès refusé.",
        "Accès refusé",
        "Vous n'avez pas l'autorisation d'accéder à cette ressource. Vérifiez vos droits ou contactez un administrateur.",
    ),
    404: (
        "404.html",
        "404",
        "Page introuvable.",
        "Page introuvable",
        "La page demandée n'existe pas ou a été déplacée. Revenez au cockpit ou contactez l'équipe BABIFIX.",
    ),
    500: (
        "500.html",
        "500",
        "Incident serveur.",
        "Erreur serveur temporaire",
        "Une erreur interne s'est produite. Notre équipe technique a été alertée, veuillez réessayer dans quelques instants.",
    ),
    502: (
        "505.html",
        "502",
        "Passerelle HS.",
        "Passerelle temporairement indisponible",
        "La passerelle applicative n'a pas répondu à temps. Veuillez réessayer dans quelques secondes.",
    ),
    503: (
        "505.html",
        "503",
        "Maintenance.",
        "Service momentanément indisponible",
        "Le cockpit ou l'API est en maintenance planifiée. Retour en ligne très prochainement.",
    ),
    505: (
        "505.html",
        "505",
        "Version HTTP 505.",
        "Version HTTP non prise en charge",
        "Le protocole HTTP utilisé par votre client n'est pas pris en charge par ce serveur.",
    ),
}


def _render_admin_error(request, status_code: int):
    tpl, code_str, svg_txt, title, message = _ADMIN_ERROR_CATALOG.get(
        status_code, _ADMIN_ERROR_CATALOG[404]
    )
    return render(
        request,
        tpl,
        {
            "error_code": code_str,
            "error_svg_text": svg_txt,
            "error_title": title,
            "error_message": message,
        },
        status=status_code,
    )


def error_400(request, exception=None):
    if _wants_json_error(request):
        return JsonResponse({"error": "bad_request"}, status=400)
    return _render_admin_error(request, 400)


def error_403(request, exception=None):
    if _wants_json_error(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    return _render_admin_error(request, 403)


# ── Gestionnaires d'erreurs HTTP ──────────────────────────────────────────────
def error_404(request, exception=None):
    if _wants_json_error(request):
        return JsonResponse({"error": "not_found"}, status=404)
    return _render_admin_error(request, 404)


# ── Devis API ───────────────────────────────────────────────────────────────────


# Prestataire : accepter de faire un devis
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_accept_demande(request, reference):
    """Le prestataire accepte de préparer un devis pour cette demande."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)
    if _is_preregistered_blocked(provider):
        return JsonResponse(
            {
                "error": "kyc_required_to_operate",
                "detail": "Completez votre verification KYC (CNI) avant d'accepter des missions.",
            },
            status=403,
        )

    if res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)

    _ok, _err = transition_reservation(
        res,
        Reservation.Status.DEVIS_EN_COURS,
        request=request,
        extra_fields={"push_acked_at": res.push_acked_at or timezone.now()},
    )
    if not _ok:
        return JsonResponse({"error": "invalid_state", "allowed": _err}, status=400)

    _schedule(
        [res.client_user_id] if res.client_user_id else [],
        "Demande acceptée",
        f"{provider.nom} va vous envoyer un devis détaillé.",
        {"type": "demande.accepted", "reference": res.reference},
    )

    return JsonResponse({"ok": True, "statut": res.statut})


# Prestataire : demander une VISITE de diagnostic (avec caution)
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_request_visit(request, reference):
    """Le prestataire demande une visite de diagnostic avec caution.

    Alternative au devis direct : quand une visite sur place est nécessaire
    pour chiffrer (gros chantier, accès, mesures), le presta fixe une caution
    (déductible du prix final). Le client la règle AVANT le déblocage de
    l'adresse exacte. Reste 100% optionnel : le devis direct fonctionne comme
    avant.
    """
    _bootstrap_data()
    from decimal import Decimal
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)
    if _is_preregistered_blocked(provider):
        return JsonResponse(
            {
                "error": "kyc_required_to_operate",
                "detail": "Completez votre verification KYC (CNI) avant de proposer une visite.",
            },
            status=403,
        )

    if res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)

    if res.statut not in (
        Reservation.Status.DEMANDE_ENVOYEE,
        Reservation.Status.DEVIS_EN_COURS,
    ):
        return JsonResponse({"error": "invalid_state"}, status=400)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    raw_caution = payload.get("caution_montant")
    montant = parse_money_amount(raw_caution if raw_caution is not None else -1)
    motif = str(payload.get("caution_motif", "") or "")[:300]
    explicit_zero = raw_caution is not None and str(raw_caution).strip() in ("0", "0.0", "0.00")
    if montant < 0 or (montant == 0 and not explicit_zero):
        return JsonResponse(
            {"error": "caution_invalide", "detail": "Indiquez un montant de caution (0 pour visite gratuite, 1500 ou 2500 FCFA)."},
            status=400,
        )
    # Garde-fou : caution de visite plafonnee a 5 000 FCFA (regle metier).
    if montant > Decimal("5000"):
        return JsonResponse(
            {
                "error": "caution_trop_elevee",
                "detail": "La caution de visite ne peut pas depasser 5 000 FCFA.",
            },
            status=400,
        )

    is_free_visit = montant == Decimal("0")
    extra_visit = {
        "caution_montant": montant,
        "caution_motif": motif or ("Visite diagnostique gratuite" if is_free_visit else ""),
        "caution_payee": is_free_visit,
        "caution_deduite": False,
    }
    if is_free_visit:
        extra_visit["address_is_approximate"] = False

    _ok, _err = transition_reservation(
        res,
        Reservation.Status.VISITE_DIAGNOSTIC,
        request=request,
        extra_fields=extra_visit,
        motif=motif,
    )
    if not _ok:
        return JsonResponse({"error": "invalid_state", "allowed": _err}, status=400)

    _schedule(
        [res.client_user_id] if res.client_user_id else [],
        "Visite de diagnostic proposée",
        (
            f"{provider.nom} propose une visite pour évaluer votre demande "
            f"(caution {int(montant)} FCFA, déductible du devis)."
        ),
        {"type": "visit.requested", "reference": res.reference},
    )

    return JsonResponse({
        "ok": True,
        "statut": res.statut,
        "caution_montant": float(montant),
        "caution_motif": motif,
    })


# Annuler une demande de VISITE tant que la caution n'a pas été réglée.
# Accessible au prestataire (il se rétracte / modifie) ET au client (il refuse).
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "client"])
def api_cancel_visit_request(request, reference):
    from decimal import Decimal
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    uid = int(request.api_user_id)
    is_client = res.client_user_id == uid
    prov = Provider.objects.filter(user_id=uid).first()
    is_presta = bool(prov and res.assigned_provider_id == prov.id)
    if not (is_client or is_presta):
        return JsonResponse({"error": "not_authorized"}, status=403)
    if res.caution_payee:
        return JsonResponse(
            {"error": "deja_paye",
             "detail": "La caution est déjà réglée : passez par un signalement/remboursement."},
            status=409,
        )
    if res.statut != Reservation.Status.VISITE_DIAGNOSTIC:
        return JsonResponse(
            {"error": "invalid_state", "detail": "Aucune demande de visite en attente."},
            status=400,
        )
    # Retour à l'état « en cours » : le presta peut envoyer un devis direct.
    _ok, _err = transition_reservation(
        res,
        Reservation.Status.DEVIS_EN_COURS,
        request=request,
        extra_fields={
            "caution_montant": Decimal("0"),
            "caution_motif": "",
            "caution_payee": False,
            "caution_deduite": False,
        },
    )
    if not _ok:
        return JsonResponse({"error": "invalid_state", "allowed": _err}, status=400)
    who = "Le client" if is_client else "Le prestataire"
    target = ([res.prestataire_user_id] if is_client else
              ([res.client_user_id] if res.client_user_id else []))
    _schedule(
        [t for t in target if t],
        "Visite annulée",
        f"{who} a annulé la demande de visite pour {res.reference}.",
        {"type": "visit.cancelled", "reference": res.reference},
    )
    return JsonResponse({"ok": True, "statut": res.statut})


# Prestataire : marquer la visite de diagnostic comme effectuée
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_visite_done(request, reference):
    """Le prestataire déclare avoir effectué la visite de diagnostic.

    Détermine qui garde la caution en cas d'annulation : une fois la visite
    faite, le presta la conserve (compensation du déplacement).
    """
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)
    _is_competitive = getattr(res, "dispatch_mode", "") == "COMPETITIVE_3_QUOTES"
    if not _is_competitive and res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)
    if _is_competitive and res.assigned_provider_id not in (None, provider.id):
        # Si deja attribuee a un autre artisan apres choix client
        if res.statut not in (Reservation.Status.DEMANDE_ENVOYEE, Reservation.Status.DEVIS_EN_COURS):
            return JsonResponse({"error": "not_authorized"}, status=403)
    if not res.caution_payee:
        return JsonResponse(
            {"error": "caution_non_payee", "detail": "La caution n'est pas encore réglée."},
            status=400,
        )
    if res.visite_effectuee:
        return JsonResponse({"ok": True, "visite_effectuee": True})

    from decimal import Decimal
    from .models import WalletTransaction

    # Phase 5  :  le TRANSPORT (caution) revient à 100 % au prestataire : payé par
    # mobile, on lui crédite l'INTÉGRALITÉ sur son solde (plus de commission sur
    # la caution ; BABIFIX se rémunère via le frais fixe de mise en relation payé
    # par le client). Distinct du règlement du devis (qui porte sur le reste au
    # complètement) → aucun double paiement. Le garde `visite_effectuee` ci-dessus
    # rend l'opération idempotente (une seule fois).
    caution = res.caution_montant or Decimal("0")
    part_presta = Decimal("0")
    with transaction.atomic():
        res.visite_effectuee = True
        res.visite_effectuee_at = timezone.now()
        res.save(update_fields=["visite_effectuee", "visite_effectuee_at"])

        if caution > 0:
            part_presta = caution
            prov = Provider.objects.select_for_update().get(pk=provider.pk)
            prov.solde_fcfa = (prov.solde_fcfa or Decimal("0")) + part_presta
            prov.save(update_fields=["solde_fcfa"])
            WalletTransaction.objects.create(
                provider=prov,
                tx_type="credit",
                amount_fcfa=part_presta,
                reference=res.reference,
                description=f"Transport de visite (caution)  :  {res.reference}",
                status="success",
            )

    # Notifie le presta du crédit (rafraîchit son solde en temps réel).
    if part_presta > 0:
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer
            channel_layer = get_channel_layer()
            async_to_sync(channel_layer.group_send)(
                f"prestataire_{provider.user_id}",
                {
                    "type": "prestataire_notify",
                    "event_type": "wallet.credited",
                    "payload": {
                        "net": float(part_presta),
                        "reference": res.reference,
                        "motif": "caution_visite",
                    },
                },
            )
        except Exception:
            pass

    _schedule(
        [res.client_user_id] if res.client_user_id else [],
        "Visite effectuée",
        f"{provider.nom} a effectué la visite. Vous recevrez le devis sous peu.",
        {"type": "visit.done", "reference": res.reference},
    )
    return JsonResponse({
        "ok": True,
        "visite_effectuee": True,
        "caution_versee_presta": float(part_presta),
    })


# Prestataire : refuser la demande
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_refuse_demande(request, reference):
    """Le prestataire refuse la demande avec un motif."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)

    if res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    motif = str(payload.get("motif", "") or "")[:500]

    _ok, _err = transition_reservation(
        res,
        Reservation.Status.CANCELLED,
        request=request,
        extra_fields={"motif_refus_demande": motif},
        motif=motif,
    )
    if not _ok:
        return JsonResponse({"error": "transition_invalide", "detail": _err}, status=400)

    _schedule(
        [res.client_user_id] if res.client_user_id else [],
        "Demande refusée",
        f"{provider.nom} a refusé votre demande. Motif: {motif}",
        {"type": "demande.refused", "reference": res.reference},
    )

    return JsonResponse({"ok": True, "statut": res.statut})


# Prestataire : démarrer l'intervention
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_demarrer_intervention(request, reference):
    """Le prestataire démarre l'intervention sur place."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)

    if res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)

    if not res.acompte_valide:
        return JsonResponse(
            {"error": "acompte_requis", "detail": "Le client n'a pas encore payé l'acompte."},
            status=400,
        )

    # On ne peut pas démarrer DEUX prestations en même temps : si une autre est
    # déjà INTERVENTION_EN_COURS pour ce prestataire, on refuse (message clair).
    other_active = (
        Reservation.objects.filter(
            assigned_provider_id=provider.id,
            statut=Reservation.Status.INTERVENTION_EN_COURS,
        )
        .exclude(pk=res.pk)
        .first()
    )
    if other_active:
        return JsonResponse(
            {
                "error": "another_in_progress",
                "message": (
                    "Vous avez déjà une prestation en cours "
                    f"({other_active.reference}). Terminez-la avant d'en "
                    "démarrer une autre."
                ),
                "reference": other_active.reference,
            },
            status=409,
        )

    # On ne peut pas démarrer AVANT le jour prévu de l'intervention.
    if res.scheduled_date and res.scheduled_date > timezone.localdate():
        return JsonResponse(
            {
                "error": "too_early",
                "message": (
                    "Cette prestation est prévue le "
                    f"{res.scheduled_date.strftime('%d/%m/%Y')}. Vous pourrez la "
                    "démarrer le jour même, pas avant."
                ),
                "scheduled_date": res.scheduled_date.isoformat(),
            },
            status=409,
        )

    # Validation transition de statut + horodatage début unique
    extra_start = {}
    if not res.intervention_started_at:
        extra_start["intervention_started_at"] = timezone.now()
    is_valid, allowed = transition_reservation(
        res,
        Reservation.Status.INTERVENTION_EN_COURS,
        request=request,
        extra_fields=extra_start,
    )
    if not is_valid:
        return JsonResponse(
            {"error": "invalid_transition", "current": res.statut, "allowed": allowed},
            status=400,
        )

    _schedule(
        [res.client_user_id] if res.client_user_id else [],
        "Intervention démarrée",
        f"{provider.nom} a démarré l'intervention.",
        {"type": "intervention.started", "reference": res.reference},
    )

    return JsonResponse({"ok": True, "statut": res.statut})


# Prestataire : déclarer travaux terminés
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_terminer_intervention(request, reference):
    """Le prestataire declare que les travaux sont termines."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)

    if res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)

    # Vérifier que l'acompte a été payé (indépendant du mode de paiement)
    if not res.acompte_valide:
        return JsonResponse(
            {
                "error": "acompte_required",
                "message": "Le client doit d'abord payer l'acompte pour démarrer l'intervention.",
            },
            status=400,
        )

    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        body = {}

    video_url = (
        body.get("preuve_video_url")
        or body.get("video_after_url")
        or res.preuve_video_cloture_url
        or getattr(res, "video_after_url", "")
        or ""
    ).strip()
    try:
        duree_sec = int(body.get("duree_sec") or res.preuve_video_cloture_duree_sec or 0)
    except (TypeError, ValueError):
        duree_sec = 0
    photos_apres = body.get("photos_apres")
    if isinstance(photos_apres, list) and photos_apres:
        res.photos_apres = [str(u).strip() for u in photos_apres if isinstance(u, str) and str(u).strip()][:20]

    has_video = bool(video_url)
    has_photos = bool(res.photos_apres or res.preuve_photos)
    if not has_video and not has_photos:
        return JsonResponse(
            {
                "error": "preuve_cloture_requise",
                "message": "Veuillez joindre une video (10s min.) ou des photos de cloture avant de terminer.",
            },
            status=400,
        )
    if has_video and duree_sec and duree_sec < 10:
        return JsonResponse(
            {
                "error": "video_trop_courte",
                "message": "La video de preuve de cloture doit durer au moins 10 secondes.",
            },
            status=400,
        )

    old_part_shown = bool(body.get("old_part_shown_in_video", res.old_part_shown_in_video))
    old_part_url = str(body.get("old_part_proof_url") or res.old_part_proof_url or "").strip()[:500]
    _latest_dev = Devis.objects.filter(reservation=res, est_estimation=False).order_by("-created_at").first()
    _has_parts_line = bool(_latest_dev and Decimal(str(_latest_dev.total_fournitures or 0)) > 0)
    _tpl_cat = getattr(getattr(res, "assigned_provider", None), "category", None)
    _is_time_svc = bool(_tpl_cat and getattr(_tpl_cat, "workflow_template", "") == "TIME_SERVICE")
    if _has_parts_line and not _is_time_svc and not old_part_shown and not old_part_url:
        return JsonResponse(
            {
                "error": "old_part_proof_required",
                "message": "Mission avec Ligne A (pieces) : montrez obligatoirement l'ancienne piece defectueuse remise au client.",
            },
            status=400,
        )

    _vb_url = str(body.get("video_before_url") or getattr(res, "video_before_url", "") or "").strip()[:500]
    _va_url = str(body.get("video_after_url") or video_url or getattr(res, "video_after_url", "") or "").strip()[:500]
    if getattr(res, "is_remote_owner", False):
        if not _vb_url or not _va_url:
            return JsonResponse(
                {
                    "error": "diaspora_video_360_required",
                    "message": "Mode Haute Securite Diaspora : les videos 360 Avant et Apres sont obligatoires pour clore.",
                },
                status=400,
            )

    from .services.lot2b_smart_diaspora_service import get_effective_escrow_hours
    countdown_hours = get_effective_escrow_hours(res)
    now = timezone.now()
    countdown_end = now + timezone.timedelta(hours=countdown_hours)

    extra_done = {
        "prestation_terminee_at": now,
        "cloture_countdown_end_at": countdown_end,
        "old_part_shown_in_video": old_part_shown,
        "old_part_proof_url": old_part_url,
    }
    if _vb_url:
        extra_done["video_before_url"] = _vb_url
    if _va_url:
        extra_done["video_after_url"] = _va_url
    if video_url:
        extra_done["preuve_video_cloture_url"] = video_url[:500]
        extra_done["preuve_video_cloture_duree_sec"] = max(10, duree_sec) if video_url else duree_sec
    if isinstance(photos_apres, list) and photos_apres:
        extra_done["photos_apres"] = res.photos_apres

    is_valid, allowed = transition_reservation(
        res,
        "En attente client",
        request=request,
        extra_fields=extra_done,
    )
    if not is_valid:
        return JsonResponse(
            {"error": "invalid_transition", "current": res.statut, "allowed": allowed},
            status=400,
        )

    b2b_settlement = None
    if getattr(res, "pro_site_id", None) and (has_video or getattr(res, "arrival_qr_verified", False)):
        try:
            from .services.b2b_service import B2BService
            b2b_settlement = B2BService.settle_intervention_at_closing(res)
        except Exception:
            logger.warning("B2B closing settle failed %s", res.reference, exc_info=True)

    _schedule(
        [res.client_user_id] if res.client_user_id else [],
        "Travaux termines",
        f"{provider.nom} a termine l'intervention (compte a rebours {countdown_hours}h actif).",
        {
            "type": "intervention.finished",
            "reference": res.reference,
            "cloture_countdown_end_at": countdown_end.isoformat(),
        },
    )

    return JsonResponse({
        "ok": True,
        "statut": res.statut,
        "mission_status": res.mission_status,
        "cloture_countdown_end_at": countdown_end.isoformat(),
        "countdown_hours": countdown_hours,
        "preuve_video_cloture_url": res.preuve_video_cloture_url or "",
        "b2b_settlement": b2b_settlement,
    })


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_confirm_en_route(request, reference):
    """Confirme la mise en route de l'artisan (filet anti-abandon H-45 / H-30)."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)
    if request.api_role != "admin":
        provider = _prestataire_provider_for_user(request.api_user_id)
        if not provider or res.assigned_provider_id != provider.id:
            return JsonResponse({"error": "not_authorized"}, status=403)
    if not res.en_route_confirmed_at:
        res.en_route_confirmed_at = timezone.now()
        res.save(update_fields=["en_route_confirmed_at"])
    if res.client_user_id:
        _schedule(
            [res.client_user_id],
            "Artisan en route",
            f"Votre artisan {res.prestataire or ''} a confirme son depart.",
            {"type": "provider.en_route", "reference": res.reference},
        )
    return JsonResponse({
        "ok": True,
        "reference": res.reference,
        "en_route_confirmed_at": res.en_route_confirmed_at.isoformat(),
    })


@csrf_exempt
@require_http_methods(["POST"])
def api_client_deferred_demand(request):
    """Enregistre un besoin differe lorsque le client est hors rayon strict 20-25 km."""
    from .models import DeferredDemand
    from .auth import verify_token

    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    user_id = None
    auth_h = request.META.get("HTTP_AUTHORIZATION", "")
    if auth_h.startswith("Bearer "):
        tok = auth_h[7:].strip()
        payload_tok = verify_token(tok)
        if payload_tok and payload_tok.get("uid"):
            user_id = payload_tok["uid"]

    ville = (body.get("ville") or "").strip()[:120]
    commune = (body.get("commune") or "").strip()[:120]
    from .text_utils import mask_contacts
    description = mask_contacts((body.get("description") or "").strip())[:1000]
    contact_phone = (body.get("contact_phone") or body.get("telephone") or "").strip()[:30]
    cat_id = body.get("category_id")
    if not description and not ville and not commune:
        return JsonResponse({"error": "description_ou_ville_requise"}, status=400)

    def _flt(val):
        try:
            return float(val) if val is not None else None
        except (TypeError, ValueError):
            return None

    demand = DeferredDemand.objects.create(
        client_user_id=user_id,
        category_id=int(cat_id) if str(cat_id).isdigit() else None,
        ville=ville,
        commune=commune,
        latitude=_flt(body.get("latitude")),
        longitude=_flt(body.get("longitude")),
        distance_min_km=_flt(body.get("distance_min_km")),
        description=description,
        contact_phone=contact_phone,
    )
    return JsonResponse({"ok": True, "id": demand.id, "ville": demand.ville, "commune": demand.commune}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["prestataire"])
def api_prestataire_upload_photos(request, reference):
    """Upload des photos avant/après intervention par le prestataire."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider or res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)

    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    photos_avant = data.get("photos_avant", [])
    photos_apres = data.get("photos_apres", [])
    type_photo = data.get("type", "avant")  # "avant" ou "apres"

    def _clean_photo_urls(items):
        if not isinstance(items, list) or len(items) > 20:
            return None
        cleaned = []
        for item in items:
            if not isinstance(item, str):
                return None
            url = item.strip()
            if not url or len(url) > 2048:
                return None
            low = url.lower()
            if not (low.startswith("https://") or low.startswith("http://") or (url.startswith("/") and not url.startswith("//"))):
                return None
            cleaned.append(url)
        return cleaned

    clean_avant = _clean_photo_urls(photos_avant)
    clean_apres = _clean_photo_urls(photos_apres)
    if clean_avant is None or clean_apres is None:
        return JsonResponse({"error": "invalid_photo_urls"}, status=400)

    if type_photo == "avant" and clean_avant:
        current = res.photos_avant or []
        res.photos_avant = current + clean_avant
    elif type_photo == "apres" and clean_apres:
        current = res.photos_apres or []
        res.photos_apres = current + clean_apres
    elif clean_avant:
        current = res.photos_avant or []
        res.photos_avant = current + clean_avant
    elif clean_apres:
        current = res.photos_apres or []
        res.photos_apres = current + clean_apres

    res.save(update_fields=["photos_avant", "photos_apres"])

    return JsonResponse(
        {
            "ok": True,
            "photos_avant": res.photos_avant,
            "photos_apres": res.photos_apres,
        }
    )


# Client : confirmer les travaux et ouvrir le paiement
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_confirmer_travaux(request, reference):
    """Le client confirme que les travaux sont termines conformement au devis."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    uid = int(request.api_user_id)
    if res.client_user_id != uid and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)

    # ORDRE MÉTIER : le client confirme les travaux AVANT de payer le solde.
    # Mobile Money avec un solde encore dû → on enregistre juste la confirmation
    # et on RESTE « En attente client » : le bouton « Payer le solde » apparaît
    # ensuite, et c'est le paiement du solde qui libère les fonds + passe Terminee.
    montant_restant = Decimal(str(res.montant_restant or 0))
    solde_du_mm = (
        res.payment_type != Reservation.PaymentType.ESPECES
        and res.acompte_valide
        and montant_restant > 0
        and not res.solde_valide
    )

    if solde_du_mm:
        res.client_confirme_prestation_at = timezone.now()
        res.save(update_fields=["client_confirme_prestation_at"])
        return JsonResponse(
            {
                "ok": True,
                "statut": res.statut,
                "solde_du": True,
                "montant_restant": float(montant_restant),
                "payment_type": res.payment_type,
            }
        )

    # Sinon (espèces, ou MM déjà soldé) → on passe « Terminee ».
    target_status = Reservation.Status.DONE
    is_valid, allowed = transition_reservation(
        res,
        target_status,
        request=request,
        extra_fields={"client_confirme_prestation_at": timezone.now()},
    )
    if not is_valid:
        return JsonResponse(
            {"error": "invalid_transition", "current": res.statut, "allowed": allowed},
            status=400,
        )

    if getattr(res, "pro_site_id", None) and not getattr(res, "b2b_prepaid_debited", False):
        try:
            from .services.b2b_service import B2BService
            B2BService.settle_intervention_at_closing(res)
        except Exception:
            logger.warning("B2B confirm settle failed %s", res.reference, exc_info=True)

    # Mobile Money déjà soldé : la confirmation libère les fonds bloqués en escrow.
    # ESPÈCES : on NE libère RIEN ici  :  c'est le handshake qui s'applique
    # (le client déclare « j'ai payé en espèces », PUIS le prestataire confirme
    # « j'ai reçu » → seulement là la commission est reconnue).
    if res.payment_type != Reservation.PaymentType.ESPECES:
        try:
            from .services.escrow_service import EscrowService

            escrow_result = EscrowService.release_funds(res)
            logger.info("release_funds %s: %s", res.reference, escrow_result)
        except Exception as exc:
            logger.exception("release_funds %s: %s", res.reference, exc)
        try:
            from .services.fidelite_service import FideliteService
            from .services.referral_service import ReferralService

            FideliteService.award_for_reservation(res)
            if res.client_user_id:
                ReferralService.validate_first_booking_reward(res.client_user, reservation=res)
            if res.assigned_provider_id and getattr(res.assigned_provider, "user_id", None):
                ReferralService.validate_first_booking_reward(res.assigned_provider.user, reservation=res)
        except Exception:
            logger.warning("fidelite/referral award %s failed", res.reference, exc_info=True)

    return JsonResponse(
        {
            "ok": True,
            "statut": res.statut,
            "montant": float(res.montant) if res.montant else 0,
            "payment_type": res.payment_type,
        }
    )


# Client : annuler la demande
@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_annuler_demande(request, reference):
    """Le client annule sa demande (si pas encore accepted)."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    uid = int(request.api_user_id)
    if res.client_user_id != uid and request.api_role != "admin":
        return JsonResponse({"error": "forbidden"}, status=403)

    if res.statut in [
        Reservation.Status.INTERVENTION_EN_COURS,
        Reservation.Status.DONE,
    ]:
        return JsonResponse({"error": "cannot_cancel"}, status=400)

    _ok, _err = transition_reservation(
        res, Reservation.Status.CANCELLED, request=request
    )
    if not _ok:
        return JsonResponse({"error": "transition_invalide", "detail": _err}, status=400)

    if res.assigned_provider and res.assigned_provider.user_id:
        _schedule(
            [res.assigned_provider.user_id],
            "Demande annulée",
            f"Le client a annulé la demande {res.reference}",
            {"type": "demande.cancelled", "reference": res.reference},
        )

    return JsonResponse({"ok": True, "statut": res.statut})


# Client : lister ses demandes
@require_GET
@require_api_auth(["client"])
def api_client_demandes_list(request):
    """Liste toutes les demandes du client."""
    uid = request.api_user_id
    statut_filter = request.GET.get("statut", "")

    qs = (
        Reservation.objects.filter(client_user_id=uid)
        .select_related("assigned_provider")
        .order_by("-pk")
    )

    if statut_filter:
        qs = qs.filter(statut=statut_filter)

    total = qs.count()
    page = max(int(request.GET.get("page", 1) or 1), 1)
    page_size = int(request.GET.get("page_size", 20) or 20)
    page_size = max(1, min(page_size, 100))
    start = (page - 1) * page_size
    qs = qs[start : start + page_size]

    results = []
    for res in qs:
        provider = res.assigned_provider
        results.append(
            {
                "id": res.pk,
                "reference": res.reference,
                "title": res.title or "Demande de service",
                "prestataire": provider.nom if provider else None,
                "prestataire_id": provider.id if provider else None,
                "prestataire_specialite": provider.specialite if provider else None,
                "prestataire_rating": float(provider.average_rating) if provider else 0,
                "montant": float(res.montant) if res.montant else None,
                "statut": res.statut,
                "description_probleme": res.description_probleme or "",
                "address_label": res.address_label or "",
                "address_street": res.address_street or "",
                "address_quartier": res.address_quartier or "",
                "address_ville": res.address_ville or "",
                "address_pays": res.address_pays or "",
                "address_repere": res.address_repere or "",
                "address_is_approximate": res.address_is_approximate,
                "latitude": res.latitude,
                "longitude": res.longitude,
                "disponibilites_client": res.disponibilites_client or "",
                "is_urgent": res.is_urgent,
                "created_at": str(res.location_captured_at)
                if res.location_captured_at
                else None,
            }
        )

    return JsonResponse({
        "demandes": results,
        "total": total,
        "page": page,
        "has_next": start + page_size < total,
    })


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["prestataire"])
def api_prestataire_create_devis(request, reference):
    """Créer un devis pour une demande de réservation (ou lire le brouillon en GET)."""
    _bootstrap_data()
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider:
        return JsonResponse({"error": "provider_not_found"}, status=403)
    _is_competitive = getattr(res, "dispatch_mode", "") == "COMPETITIVE_3_QUOTES"
    if not _is_competitive and res.assigned_provider_id != provider.id:
        return JsonResponse({"error": "not_authorized"}, status=403)
    if _is_competitive and res.assigned_provider_id not in (None, provider.id):
        # Si deja attribuee a un autre artisan apres choix client
        if res.statut not in (Reservation.Status.DEMANDE_ENVOYEE, Reservation.Status.DEVIS_EN_COURS):
            return JsonResponse({"error": "not_authorized"}, status=403)

    if request.method == "GET":
        existing = Devis.objects.filter(reservation=res).order_by("-created_at").first()
        if not existing:
            return JsonResponse({"draft": None}, status=200)
        return JsonResponse(
            {
                "draft": {
                    "id": existing.id,
                    "diagnostic": existing.diagnostic or "",
                    "lignes": existing.lignes or [],
                    "total_fcfa": int(existing.total_fcfa or 0),
                    "statut": existing.statut,
                }
            },
            status=200,
        )

    if _is_preregistered_blocked(provider):
        return JsonResponse(
            {
                "error": "kyc_required_to_operate",
                "detail": "Completez votre verification KYC (CNI) avant d'envoyer un devis.",
            },
            status=403,
        )

    _allowed_devis_states = [
        Reservation.Status.DEMANDE_ENVOYEE,
        Reservation.Status.DEVIS_EN_COURS,
    ]
    if _is_competitive:
        _allowed_devis_states.append(Reservation.Status.DEVIS_ENVOYE)
    if res.statut not in _allowed_devis_states:
        return JsonResponse({"error": "invalid_state"}, status=400)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    diagnostic = str(payload.get("diagnostic", "")).strip()[:2000]
    date_proposee = payload.get("date_proposee")
    heure_debut = payload.get("heure_debut")
    heure_fin = payload.get("heure_fin")
    try:
        validite_jours = int(payload.get("validite_jours", 7))
    except (TypeError, ValueError):
        validite_jours = 7
    if validite_jours <= 0:
        validite_jours = 7
    note_prestataire = str(payload.get("note_prestataire", "")).strip()[:1000]
    lignes_data = payload.get("lignes", [])
    if not isinstance(lignes_data, list):
        lignes_data = []

    # Devis en 2 temps : une ESTIMATION est une fourchette indicative, non
    # payable. Le presta enverra ensuite un devis ferme (montant exact).
    est_estimation = bool(payload.get("est_estimation"))
    prix_min = parse_money_amount(payload.get("prix_min", 0))
    prix_max = parse_money_amount(payload.get("prix_max", 0))
    if est_estimation and prix_max > 0 and prix_min > prix_max:
        prix_min, prix_max = prix_max, prix_min  # tolère l'inversion

    # Photos jointes au devis (data:image base64)  :  visibles par le client.
    raw_devis_photos = payload.get("photos") or payload.get("photos_prestataire") or []
    devis_photos = []
    if isinstance(raw_devis_photos, list):
        for entry in raw_devis_photos[:6]:
            s = str(entry).strip()
            if not s.startswith("data:image/"):
                continue
            if len(s) > 600_000:
                s = s[:600_000]
            devis_photos.append(s)

    if not diagnostic:
        return JsonResponse({"error": "diagnostic_required"}, status=400)

    # Seul un devis FERME déjà envoyé/accepté bloque un nouveau devis. Une
    # estimation (indicative) ne bloque pas : elle sera suivie d'un devis ferme.
    # En mode COMPETITIVE_3_QUOTES, jusqu'a 3 prestataires distincts peuvent soumettre un devis ferme.
    if _is_competitive and not est_estimation:
        if Devis.objects.filter(
            reservation=res,
            prestataire=provider,
            est_estimation=False,
            statut__in=[Devis.Statut.ENVOYE, Devis.Statut.ACCEPTE],
        ).exists():
            return JsonResponse({"error": "devis_already_exists"}, status=400)
        firm_count = Devis.objects.filter(
            reservation=res,
            est_estimation=False,
            statut__in=[Devis.Statut.ENVOYE, Devis.Statut.ACCEPTE],
        ).count()
        max_q = int(getattr(res, "max_competitive_quotes", 3) or 3)
        if firm_count >= max_q:
            return JsonResponse(
                {
                    "error": "competitive_quote_limit_reached",
                    "max_quotes": max_q,
                    "detail": f"Le plafond de {max_q} devis comparatifs pour ce chantier est atteint.",
                },
                status=409,
            )
    else:
        existing_devis = Devis.objects.filter(
            reservation=res,
            est_estimation=False,
            statut__in=[Devis.Statut.ENVOYE, Devis.Statut.ACCEPTE],
        ).first()
        if existing_devis:
            return JsonResponse({"error": "devis_already_exists"}, status=400)

    # Quota de devis actifs selon le palier (Standard 3, Silver 15, Gold illimité)
    from .services.provider_subscription_service import ProviderSubscriptionService
    quota = ProviderSubscriptionService.devis_quota(provider)
    if quota is not None:
        active_count = Devis.objects.filter(
            prestataire=provider,
            statut__in=[Devis.Statut.BROUILLON, Devis.Statut.ENVOYE],
        ).count()
        if active_count >= quota:
            return JsonResponse({
                "error": "devis_quota_reached",
                "quota": quota,
                "active": active_count,
                "message": (
                    f"Vous avez atteint votre quota de {quota} devis actifs. "
                    "Passez à un palier supérieur (Silver/Gold) pour en créer davantage."
                ),
            }, status=403)

    from datetime import date, time
    from decimal import Decimal

    parsed_date = None
    if date_proposee:
        try:
            parsed_date = date.fromisoformat(date_proposee)
        except (ValueError, TypeError):
            pass

    def _parse_time(val):
        if not val:
            return None
        try:
            return time.fromisoformat(val)
        except (ValueError, TypeError):
            pass
        # Support HH:mm (sans secondes) pour Python <3.11
        if isinstance(val, str) and val.count(":") == 1:
            try:
                return time.fromisoformat(f"{val}:00")
            except (ValueError, TypeError):
                pass
        return None

    parsed_heure_debut = _parse_time(heure_debut)
    parsed_heure_fin = _parse_time(heure_fin)

    from .services.wallet_service import _get_effective_commission_rate
    eff = _get_effective_commission_rate(provider)
    commission_rate = int((eff * Decimal("100")).quantize(Decimal("1")))

    # Validation transition de statut  :  seulement pour un devis FERME (qui fait
    # passer la demande à DEVIS_ENVOYE, état payable). Une estimation ne change
    # pas l'état payable : on ne valide donc pas cette transition.
    if not est_estimation and not (_is_competitive and res.statut == Reservation.Status.DEVIS_ENVOYE):
        is_valid, allowed = validate_reservation_transition(res.statut, "DEVIS_ENVOYE")
        if not is_valid:
            return JsonResponse(
                {"error": "invalid_transition", "current": res.statut, "allowed": allowed},
                status=400,
            )

    guardrail_justif = str(payload.get("guardrail_justification", "") or "").strip()[:1000]
    # Garde-fou Prix (+60 % max au-dessus du referentiel sans justification detaillee)
    if not est_estimation:
        valid_lines_preview = []
        preview_total = Decimal("0")
        for ld in lignes_data:
            if not isinstance(ld, dict):
                continue
            desc_p = str(ld.get("description", "")).strip()
            try:
                qty_p = max(1, int(ld.get("quantite", 1)))
            except (TypeError, ValueError):
                qty_p = 1
            pu_p = parse_money_amount(ld.get("prix_unitaire", 0))
            if not desc_p and pu_p <= 0:
                continue
            valid_lines_preview.append((desc_p, qty_p, pu_p))
            preview_total += Decimal(qty_p) * pu_p
        remise_preview = parse_money_amount(payload.get("remise", 0))
        if remise_preview < Decimal("0"):
            remise_preview = Decimal("0")
        if remise_preview > preview_total:
            remise_preview = preview_total
        net_preview = preview_total - remise_preview

        try:
            from .services.intelligence_service import SmartDevisAdvisor

            bench_pre = SmartDevisAdvisor.estimate_price_range(
                category_id=provider.category_id,
                description=diagnostic or res.title or "",
                ville=provider.ville or "Abidjan",
            )
            median_ref = float(bench_pre.get("median_fcfa") or 0)
            if (
                float(net_preview) >= 30000.0
                and median_ref > 0
                and float(net_preview) > median_ref * 2.0
                and len(valid_lines_preview) < 2
                and len(note_prestataire) < 15
            ):
                return JsonResponse(
                    {
                        "error": "detail_required_high_amount",
                        "median_fcfa": int(median_ref),
                        "detail": (
                            "Ce montant est nettement superieur aux references habituelles. "
                            "Ajoutez au moins 2 lignes detaillees (ex. Main-d'oeuvre + Fournitures/Details) "
                            "ou une note explicative pour rassurer le client."
                        ),
                    },
                    status=400,
                )
        except Exception:
            pass

        from .services.lot2a_terrain_service import evaluate_price_guardrail
        _gr_probe = evaluate_price_guardrail(
            category_id=provider.category_id,
            total_ttc=net_preview,
            description=diagnostic or res.title or "",
            justification=guardrail_justif,
            ville=provider.ville or "Abidjan",
        )
        # Si aucune borne explicite categorie n'est fixee, note_prestataire detaillee vaut justification ;
        # si la categorie porte max_price_guardrail explicite, guardrail_justification est strictement exigee.
        _effective_justif = guardrail_justif or (
            note_prestataire if not _gr_probe.get("has_category_guardrail") else ""
        )
        _gr_check = evaluate_price_guardrail(
            category_id=provider.category_id,
            total_ttc=net_preview,
            description=diagnostic or res.title or "",
            justification=_effective_justif,
            ville=provider.ville or "Abidjan",
        )
        if _gr_check.get("blocked"):
            return JsonResponse(
                {
                    "error": "price_guardrail_justification_required",
                    "guardrail": _gr_check,
                    "detail": _gr_check["message"],
                },
                status=400,
            )

    above_ceiling_escrow_enforced = False
    ceiling_notice = ""
    try:
        devis = Devis.objects.create(
            reference="",
            reservation=res,
            prestataire=provider,
            diagnostic=diagnostic,
            date_proposee=parsed_date,
            heure_debut=parsed_heure_debut,
            heure_fin=parsed_heure_fin,
            validite_jours=validite_jours,
            note_prestataire=note_prestataire,
            guardrail_justification=guardrail_justif,
            photos_prestataire=devis_photos,
            commission_rate=commission_rate,
        )

        valid_types = {c[0] for c in LigneDevis.TypeLigne.choices}
        sous_total = Decimal("0")
        for ligne_data in lignes_data:
            if not isinstance(ligne_data, dict):
                continue
            type_ligne = str(ligne_data.get("type_ligne", "AUTRE")).strip().upper()
            if type_ligne not in valid_types:
                type_ligne = "AUTRE"
            description = str(ligne_data.get("description", "")).strip()[:255]
            try:
                quantite = int(ligne_data.get("quantite", 1))
            except (TypeError, ValueError):
                quantite = 1
            if quantite <= 0:
                quantite = 1
            prix_unitaire = parse_money_amount(ligne_data.get("prix_unitaire", 0))
            if not description and prix_unitaire <= 0:
                continue

            ligne = LigneDevis.objects.create(
                devis=devis,
                type_ligne=type_ligne,
                description=description or "Prestation",
                quantite=quantite,
                prix_unitaire=prix_unitaire,
            )
            sous_total += ligne.total

        if est_estimation:
            # Estimation indicative : pas de lignes / pas de total payable.
            devis.est_estimation = True
            devis.prix_min = prix_min
            devis.prix_max = prix_max
            devis.sous_total = Decimal("0")
            devis.commission_montant = Decimal("0")
            devis.total_ttc = Decimal("0")
            devis.statut = Devis.Statut.ENVOYE
            devis.save()
            # La demande reste « en cours de devis » (NON payable) pour que le
            # presta puisse ensuite envoyer un devis ferme.
            if res.statut == Reservation.Status.DEMANDE_ENVOYEE:
                res.statut = Reservation.Status.DEVIS_EN_COURS
                res.save(update_fields=["statut"])
        else:
            remise_val = parse_money_amount(payload.get("remise", 0))
            if remise_val < Decimal("0"):
                remise_val = Decimal("0")
            if remise_val > sous_total:
                remise_val = sous_total
            f_mode = str(payload.get("fournitures_mode") or "SEQUESTRE").strip().upper()
            if f_mode not in ("SEQUESTRE", "QUINCAILLERIE"):
                f_mode = "SEQUESTRE"
            hp_id = payload.get("hardware_partner_id")
            if hp_id and str(hp_id).isdigit():
                from .models import HardwarePartner
                devis.hardware_partner = HardwarePartner.objects.filter(pk=int(hp_id), actif=True).first()
                if devis.hardware_partner:
                    f_mode = "QUINCAILLERIE"
            devis.fournitures_mode = f_mode
            devis.remise = remise_val
            devis.statut = Devis.Statut.ENVOYE
            # `devis.save()` applique la regle d'or Devis Scinde (0% sur FOURNITURE,
            # commission split 12% pro + 6% frais garantie client sur MAIN_OEUVRE).
            devis.save()
            devis.refresh_from_db()
            net_ttc = devis.total_ttc
            try:
                from .services.calendar_service import CalendarService
                CalendarService.lock_quote_option_2h(devis)
            except Exception:
                logger.warning("lock_quote_option_2h failed for %s", devis.reference, exc_info=True)
            # Un devis ferme périme les estimations antérieures (évite le doublon
            # côté client).
            Devis.objects.filter(
                reservation=res,
                est_estimation=True,
                statut=Devis.Statut.ENVOYE,
            ).exclude(pk=devis.pk).update(statut=Devis.Statut.EXPIRE)

            res.statut = Reservation.Status.DEVIS_ENVOYE
            update_res_fields = ["statut"]
            # Regle plafond KYC non bloquante : au-dessus du plafond artisan, on ne bloque pas
            # le devis mais on impose le paiement 100 % Mobile Money sous sequestre + alerte Admin.
            plafond_prov = Decimal(str(getattr(provider, "plafond_intervention_fcfa", 100000) or 100000))
            if plafond_prov > 0 and net_ttc > plafond_prov:
                above_ceiling_escrow_enforced = True
                ceiling_notice = (
                    f"Montant ({int(net_ttc)} FCFA) superieur a votre plafond ({int(plafond_prov)} FCFA) : "
                    "devis autorise avec sequestre Mobile Money integral obligatoire. "
                    "Passez gratuitement au Niveau 2 (500 000 FCFA) apres 10 missions reussies ou via carte CNMCI."
                )
                if res.payment_type != Reservation.PaymentType.MOBILE_MONEY:
                    res.payment_type = Reservation.PaymentType.MOBILE_MONEY
                    update_res_fields.append("payment_type")
                try:
                    Notification.objects.create(
                        user=None,
                        title=f"Alerte plafond : devis {devis.reference} ({int(net_ttc)} FCFA > {int(plafond_prov)} FCFA)",
                        body=(
                            f"Prestataire {provider.nom} ({provider.artisan_tier}) : "
                            f"sequestre Mobile Money integral active automatiquement sur {res.reference}."
                        ),
                        notif_type=Notification.NotifType.RESERVATION,
                        reference=res.reference,
                    )
                except Exception:
                    pass
            res.save(update_fields=update_res_fields)
    except Exception as exc:  # noqa: BLE001  :  on évite toute 500 brute côté app
        logger.exception("api_prestataire_create_devis: échec création devis %s", reference)
        return JsonResponse(
            {"error": "devis_creation_failed", "detail": str(exc)[:300]},
            status=400,
        )

    # Carte devis figée dans le fil de chat : le client la consulte comme un
    # aperçu professionnel et peut l'ouvrir/accepter directement.
    try:
        from .services.conversation_service import post_devis_card
        post_devis_card(res, devis)
    except Exception:
        logger.warning("post_devis_card échoué pour %s", res.reference, exc_info=True)

    _schedule(
        [res.client_user_id],
        "Nouveau devis reçu",
        f"Prestataire {provider.nom} a envoyé un devis pour {res.reference}",
        {"type": "devis.received", "reference": res.reference},
    )

    # Envoi email transactionnel client pour tout devis ferme
    if not est_estimation and res.client_user and res.client_user.email:
        try:
            from .services.email_service import format_fcfa, format_french_date, send_babifix_html_email
            email_items = [
                {
                    "description": li.description,
                    "amount": format_fcfa(li.total),
                }
                for li in devis.lignes.all()
            ]
            send_babifix_html_email(
                to_email=res.client_user.email,
                subject=f"BABIFIX : Nouveau devis de {provider.nom} ({res.reference})",
                template_name="emails/devis_received.html",
                context={
                    "client_name": (res.client_user.get_full_name() or res.client_user.username or "Client").strip(),
                    "provider_name": provider.nom,
                    "reservation_ref": res.reference,
                    "quote_date": format_french_date(devis.created_at, with_time=False),
                    "description": devis.diagnostic or devis.note_prestataire or "",
                    "items": email_items,
                    "total": format_fcfa(devis.total_ttc),
                    "quote_id": devis.id,
                },
                async_send=True,
            )
        except Exception:
            logger.warning("Email devis_received echoue pour %s", res.reference, exc_info=True)

    return JsonResponse(
        {
            "ok": True,
            "above_ceiling_escrow_enforced": above_ceiling_escrow_enforced,
            "ceiling_notice": ceiling_notice,
            "devis": {
                "id": devis.id,
                "reference": devis.reference,
                "diagnostic": devis.diagnostic,
                "date_proposee": str(devis.date_proposee)
                if devis.date_proposee
                else None,
                "heure_debut": str(devis.heure_debut) if devis.heure_debut else None,
                "heure_fin": str(devis.heure_fin) if devis.heure_fin else None,
                "sous_total": float(devis.sous_total),
                "total_fournitures": float(getattr(devis, "total_fournitures", 0) or 0),
                "total_main_oeuvre": float(getattr(devis, "total_main_oeuvre", 0) or 0),
                "remise": float(getattr(devis, "remise", 0) or 0),
                "commission_rate": devis.commission_rate,
                "commission_part_pro_pct": float(getattr(devis, "commission_part_pro_pct", 12) or 12),
                "frais_garantie_client_pct": float(getattr(devis, "frais_garantie_client_pct", 6) or 6),
                "commission_pro_montant": float(getattr(devis, "commission_pro_montant", 0) or 0),
                "frais_garantie_client_montant": float(getattr(devis, "frais_garantie_client_montant", 0) or 0),
                "commission_montant": float(devis.commission_montant),
                "fournitures_mode": getattr(devis, "fournitures_mode", "SEQUESTRE") or "SEQUESTRE",
                "total_ttc": float(devis.total_ttc),
                "net_prestataire": float(devis.net_prestataire),
                "statut": devis.statut,
                "est_estimation": devis.est_estimation,
                "prix_min": float(devis.prix_min),
                "prix_max": float(devis.prix_max),
                "lignes": [
                    {
                        "id": l.id,
                        "type_ligne": l.type_ligne,
                        "description": l.description,
                        "quantite": l.quantite,
                        "prix_unitaire": float(l.prix_unitaire),
                        "total": float(l.total),
                    }
                    for l in devis.lignes.all()
                ],
            },
        }
    )


@csrf_exempt
@require_http_methods(["GET"])
@require_api_auth(["prestataire", "client"])
def api_reservation_devis(request, reference):
    """Récupérer le devis associé à une réservation."""
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    uid = int(request.api_user_id)
    is_client = res.client_user_id == uid
    is_prest = bool(
        res.assigned_provider
        and res.assigned_provider.user_id
        and res.assigned_provider.user_id == uid
    )

    if request.api_role != "admin" and not is_client and not is_prest:
        return JsonResponse({"error": "forbidden"}, status=403)

    devis = Devis.objects.filter(reservation=res).order_by("-created_at").first()
    if not devis:
        return JsonResponse({"devis": None})

    price_vigilance = {"is_high": False, "message": ""}
    above_ceiling_escrow = False
    prov_plafond = float(getattr(devis.prestataire, "plafond_intervention_fcfa", 100000) or 100000)
    try:
        from .services.intelligence_service import SmartDevisAdvisor

        coh = SmartDevisAdvisor.check_devis_coherence(
            total_ttc=float(devis.total_ttc or 0),
            category_id=devis.prestataire.category_id if devis.prestataire_id else None,
            description=devis.diagnostic or res.title or "",
            est_estimation=bool(devis.est_estimation),
            plafond_fcfa=prov_plafond,
        )
        above_ceiling_escrow = bool(coh.get("exceeds_ceiling"))
        if coh.get("price_vigilance") and not devis.est_estimation:
            price_vigilance = {
                "is_high": True,
                "message": (
                    "Tarif superieur aux depannages courants : verifiez le detail des lignes "
                    "ou demandez un second devis si besoin."
                ),
            }
    except Exception:
        pass

    from .services.lot2a_terrain_service import format_client_price_breakdown
    client_breakdown = format_client_price_breakdown(res, devis)
    devis_payload = {
        "id": devis.id,
        "reference": devis.reference,
        "prestataire": {
            "id": devis.prestataire.id,
            "nom": devis.prestataire.nom,
            "specialite": devis.prestataire.specialite,
            "artisan_tier": getattr(devis.prestataire, "artisan_tier", "palier_1_proximite"),
            "plafond_intervention_fcfa": prov_plafond,
        },
        "above_ceiling_escrow_enforced": above_ceiling_escrow,
        "price_vigilance": price_vigilance,
        "client_price_breakdown": client_breakdown,
        "diagnostic": devis.diagnostic,
        "date_proposee": str(devis.date_proposee) if devis.date_proposee else None,
        "heure_debut": str(devis.heure_debut) if devis.heure_debut else None,
        "heure_fin": str(devis.heure_fin) if devis.heure_fin else None,
        "option_locked_until": devis.option_locked_until.isoformat() if getattr(devis, "option_locked_until", None) else None,
        "guardrail_justification": getattr(devis, "guardrail_justification", "") or "",
        "sous_total": float(devis.sous_total),
        "total_fournitures": float(getattr(devis, "total_fournitures", 0) or 0),
        "total_main_oeuvre": float(getattr(devis, "total_main_oeuvre", 0) or 0),
        "remise": float(devis.remise or 0),
        "frais_garantie_client_pct": float(getattr(devis, "frais_garantie_client_pct", 6) or 6),
        "frais_garantie_client_montant": float(getattr(devis, "frais_garantie_client_montant", 0) or 0),
        "fournitures_mode": getattr(devis, "fournitures_mode", "SEQUESTRE") or "SEQUESTRE",
        "total_ttc": float(devis.total_ttc),
        "note_prestataire": devis.note_prestataire,
        "photos_prestataire": devis.photos_prestataire or [],
        "refus_motif": devis.refus_motif or "",
        "validite_jours": devis.validite_jours,
        "statut": devis.statut,
        "est_estimation": devis.est_estimation,
        "prix_min": float(devis.prix_min),
        "prix_max": float(devis.prix_max),
        "created_at": str(devis.created_at),
        "lignes": [
            {
                "id": l.id,
                "type_ligne": l.type_ligne,
                "description": l.description,
                "quantite": l.quantite,
                "prix_unitaire": float(l.prix_unitaire),
                "total": float(l.total),
            }
            for l in devis.lignes.all()
        ],
    }
    if is_prest or request.api_role == "admin":
        devis_payload.update({
            "commission_rate": devis.commission_rate,
            "commission_part_pro_pct": float(getattr(devis, "commission_part_pro_pct", 12) or 12),
            "commission_pro_montant": float(getattr(devis, "commission_pro_montant", 0) or 0),
            "commission_montant": float(devis.commission_montant),
            "net_prestataire": float(devis.net_prestataire),
        })

    return JsonResponse({"devis": devis_payload})


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_accept_devis(request, reference):
    """Le client accepte un devis."""
    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    uid = int(request.api_user_id)
    if res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)

    # On n'accepte QUE des devis fermes. Une estimation n'est pas payable :
    # le client doit attendre le devis ferme.
    devis = Devis.objects.filter(
        reservation=res, est_estimation=False, statut=Devis.Statut.ENVOYE
    ).first()
    if not devis:
        if Devis.objects.filter(
            reservation=res, est_estimation=True, statut=Devis.Statut.ENVOYE
        ).exists():
            return JsonResponse(
                {
                    "error": "estimation_only",
                    "detail": (
                        "Vous avez reçu une estimation. Le prestataire vous "
                        "enverra ensuite un devis ferme à accepter."
                    ),
                },
                status=409,
            )
        return JsonResponse({"error": "devis_introuvable", "detail": "Aucun devis en attente d'acceptation."}, status=404)
    if res.statut == Reservation.Status.DEVIS_ACCEPTE:
        return JsonResponse({"error": "deja_accepte", "detail": "Ce devis a déjà été accepté."}, status=409)

    is_valid, allowed = validate_reservation_transition(res.statut, "DEVIS_ACCEPTE")
    if not is_valid:
        return JsonResponse(
            {"error": "transition_invalide", "detail": f"Impossible d'accepter le devis (statut actuel : {res.statut})."},
            status=400,
        )

    with transaction.atomic():
        res = Reservation.objects.select_for_update().get(pk=res.pk)
        if res.statut == Reservation.Status.DEVIS_ACCEPTE:
            return JsonResponse({"error": "deja_accepte", "detail": "Ce devis a déjà été accepté."}, status=409)
        devis = Devis.objects.select_for_update().filter(pk=devis.pk, statut=Devis.Statut.ENVOYE).first()
        if not devis:
            return JsonResponse({"error": "devis_introuvable", "detail": "Aucun devis en attente d'acceptation."}, status=409)

        devis.statut = Devis.Statut.ACCEPTE
        devis.save()

        res.statut = Reservation.Status.DEVIS_ACCEPTE
        res.address_is_approximate = False
        update_fields = ["statut", "montant", "commission", "address_is_approximate"]

        # 1. Plafond KYC d'intervention : bascule automatique en MOBILE_MONEY
        # AVANT le calcul des remises afin que tout le flux soit coherent.
        if devis.prestataire_id:
            from decimal import Decimal as _DecCeiling
            plaf_acc = _DecCeiling(str(getattr(devis.prestataire, "plafond_intervention_fcfa", 100000) or 100000))
            if plaf_acc > 0 and devis.total_ttc > plaf_acc and res.payment_type != Reservation.PaymentType.MOBILE_MONEY:
                res.payment_type = Reservation.PaymentType.MOBILE_MONEY
                if "payment_type" not in update_fields:
                    update_fields.append("payment_type")

        # 2. Caution deductible : si une caution de visite a ete reglee, on la
        # deduit une seule fois du montant a payer.
        from decimal import Decimal as _D2, ROUND_HALF_UP as _RHU
        from .services.escrow_service import _compute_devis_bases
        final_montant = _D2(str(devis.total_ttc or 0))
        if res.caution_payee and not res.caution_deduite and res.caution_montant:
            res.caution_deduite = True
            update_fields.append("caution_deduite")

        # 3. Bases scindees reconciliees (0% fournitures, split 12%+6% sur main d'oeuvre)
        _bases = _compute_devis_bases(res, devis)
        final_montant = _bases["total_client_brut"]
        reconciled_comm = _bases["commission_totale"]

        # 4. Fidelite & parrainage client (BABIFIX absorbe dans sa commission,
        # le net prestataire reste 100 % intact). Applique pour Mobile Money ET Especes.
        try:
            if not res.remise_fidelite and res.client_user_id and reconciled_comm > 0:
                prof = UserProfile.objects.select_for_update().filter(user_id=res.client_user_id).first()
                remise_totale = _D2("0")

                # 4a. Remise automatique de palier fidelite (Argent 5% / Or 10% / Platine 15% sur commission)
                from .views_finance import FIDELITE_NIVEAUX
                completed_cnt = Reservation.objects.filter(
                    client_user_id=res.client_user_id,
                    statut=Reservation.Status.DONE,
                ).count()
                tier_pct = 0
                for seuil_min, _nom_niv, _col_niv, red_pct in FIDELITE_NIVEAUX:
                    if completed_cnt >= seuil_min:
                        tier_pct = int(red_pct or 0)
                if tier_pct > 0:
                    tier_discount = (reconciled_comm * _D2(str(tier_pct)) / _D2("100")).quantize(_D2("1"), rounding=_RHU)
                    remise_totale += tier_discount

                # 4b. Credit fidelite / parrainage disponible dans le profil client
                credit = _D2(str(getattr(prof, "fidelite_credit_fcfa", 0) or 0)) if prof else _D2("0")
                max_cap = reconciled_comm if reconciled_comm < final_montant else final_montant
                remaining_room = max(_D2("0"), max_cap - remise_totale)
                credit_used = min(credit, remaining_room) if (credit > 0 and prof) else _D2("0")
                if credit_used > 0 and prof:
                    prof.fidelite_credit_fcfa = credit - credit_used
                    prof.save(update_fields=["fidelite_credit_fcfa"])
                    remise_totale += credit_used

                if remise_totale > max_cap:
                    remise_totale = max_cap
                if remise_totale > 0:
                    res.remise_fidelite = remise_totale
                    update_fields.append("remise_fidelite")
                    final_montant = max(_D2("0"), final_montant - remise_totale)
        except Exception:
            logger.warning("fidelite remise apply failed for %s", res.reference, exc_info=True)

        res.montant = final_montant
        res.commission = reconciled_comm
        res.save(update_fields=update_fields)

    try:
        from .services.calendar_service import CalendarService
        CalendarService.confirm_mission_block(res, devis)
    except Exception:
        logger.warning("confirm_mission_block failed for %s", res.reference, exc_info=True)

    # Met à jour la carte devis du fil + ajoute un événement système clair.
    try:
        from .services.conversation_service import post_devis_card, post_system_event
        post_devis_card(res, devis)  # idempotent : garde/raffraîchit la carte
        post_system_event(
            res,
            "devis.accepted",
            f"✅ Devis {devis.reference} accepté · {int(devis.total_ttc)} F CFA.",
        )
    except Exception:
        logger.warning("chat devis accept échoué pour %s", res.reference, exc_info=True)

    _schedule(
        [res.assigned_provider.user_id] if res.assigned_provider else [],
        "Devis accepté",
        f"Le client a accepté le devis {devis.reference}",
        {"type": "devis.accepted", "reference": res.reference},
    )

    return JsonResponse(
        {
            "ok": True,
            "statut": res.statut,
            "montant": float(res.montant),
            "reservation_id": res.id,
            "payment_type": res.payment_type,
        }
    )


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client"])
def api_client_refuse_devis(request, reference):
    """Le client refuse un devis."""
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    motif = str(payload.get("motif", "")).strip()[:500]

    res = Reservation.objects.filter(reference=reference).first()
    if not res:
        return JsonResponse({"error": "not_found"}, status=404)

    uid = int(request.api_user_id)
    if res.client_user_id != uid:
        return JsonResponse({"error": "forbidden"}, status=403)

    devis = Devis.objects.filter(reservation=res, statut=Devis.Statut.ENVOYE).first()
    if not devis:
        return JsonResponse({"error": "devis_not_found"}, status=404)

    devis.statut = Devis.Statut.REFUSE
    devis.refus_motif = motif
    devis.note_prestataire = (
        f"{devis.note_prestataire}\n\nRefusé par le client: {motif}".strip()[:1000]
    )
    devis.save()

    _ok, _err = transition_reservation(
        res, Reservation.Status.DEMANDE_ENVOYEE, request=request, motif=motif
    )
    if not _ok:
        return JsonResponse({"error": "transition_invalide", "detail": _err}, status=400)

    diag_forfeit = {}
    try:
        from .services.lot2a_terrain_service import DiagnosticForfeitService
        diag_forfeit = DiagnosticForfeitService.forfeit_to_provider(res, reason="refused_devis")
    except Exception:
        logger.warning("forfeit_to_provider failed on refuse_devis %s", res.reference, exc_info=True)

    _schedule(
        [res.assigned_provider.user_id] if res.assigned_provider else [],
        "Devis refusé",
        f"Le client a refusé le devis {devis.reference}. Motif: {motif}",
        {"type": "devis.refused", "reference": res.reference},
    )

    return JsonResponse({
        "ok": True,
        "statut": res.statut,
        "diagnostic_forfeited": bool(diag_forfeit.get("ok")),
        "diagnostic_forfeited_amount_fcfa": diag_forfeit.get("amount_fcfa", 0),
    })


def error_500(request):
    # Logue la traceback complète de l'exception non gérée (sinon les 500 sont
    # opaques côté Render  :  on ne voit que « server_error »). Indispensable pour
    # diagnostiquer (ex. crash de création de réservation).
    import sys
    import traceback as _tb

    exc = sys.exc_info()
    try:
        if exc and exc[0] is not None:
            logger.error(
                "HTTP 500 sur %s %s\n%s",
                request.method,
                request.get_full_path(),
                "".join(_tb.format_exception(*exc)),
            )
        else:
            logger.error("HTTP 500 sur %s %s (exception indisponible)",
                         request.method, request.get_full_path())
    except Exception:
        pass
    if _wants_json_error(request):
        return JsonResponse({"error": "server_error"}, status=500)
    return _render_admin_error(request, 500)


def error_preview(request, code: int):
    if code not in _ADMIN_ERROR_CATALOG:
        return _render_admin_error(request, 404)
    return _render_admin_error(request, code)


@csrf_exempt
@require_http_methods(["POST"])
def api_admin_reservation_move(request):
    """Deplace une reservation vers une nouvelle colonne Kanban (drag & drop)."""
    ok_auth, err_resp = _authorize_admin_session_or_jwt(request)
    if not ok_auth:
        return err_resp
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    reservation_id = data.get("id") or data.get("reservation_id")
    reference = (data.get("reference") or "").strip()
    new_status = data.get("status") or data.get("statut")

    if (not reservation_id and not reference) or not new_status:
        return JsonResponse({"error": "missing_fields"}, status=400)

    try:
        if reservation_id:
            res = Reservation.objects.get(pk=int(reservation_id))
        else:
            res = Reservation.objects.get(reference=reference)
    except (Reservation.DoesNotExist, ValueError):
        return JsonResponse({"error": "not_found"}, status=404)

    old_status = res.statut

    # Valider la transition et journaliser via transition_reservation
    is_valid, allowed = transition_reservation(res, new_status, request=request)
    if not is_valid:
        return JsonResponse(
            {
                "error": "invalid_transition",
                "from": old_status,
                "to": new_status,
                "allowed": allowed,
            },
            status=400,
        )

    return JsonResponse(
        {
            "ok": True,
            "from": old_status,
            "to": res.statut,
            "reference": res.reference,
        }
    )


@csrf_exempt
@require_http_methods(["POST"])
def api_admin_reservation_status(request, id):
    """Change le statut d'une reservation (depuis le drag & drop Kanban)."""
    ok_auth, err_resp = _authorize_admin_session_or_jwt(request)
    if not ok_auth:
        return err_resp
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    new_status = data.get("status") or data.get("statut")
    if not new_status:
        return JsonResponse({"error": "status_required"}, status=400)

    try:
        res = Reservation.objects.get(pk=id)
    except Reservation.DoesNotExist:
        return JsonResponse({"error": "not_found"}, status=404)

    old_status = res.statut
    is_valid, allowed = transition_reservation(res, new_status, request=request)
    if not is_valid:
        return JsonResponse(
            {
                "error": "invalid_transition",
                "from": old_status,
                "to": new_status,
                "allowed": allowed,
            },
            status=400,
        )

    return JsonResponse({"ok": True, "reference": res.reference, "statut": res.statut})


def _normalize_metier(nom: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", (nom or "").strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.split())


@csrf_exempt
@require_http_methods(["GET", "POST", "OPTIONS"])
def api_public_metiers(request):
    """Espace communautaire « Proposer un métier » (vitrine).

    GET  → liste des métiers proposés (nom, nb de demandes, seuil, statut).
    POST → {nom, email} : ajoute une demande (crée le métier si nouveau).

    CORS ouvert (*) : endpoint public, appelé par le site vitrine (autre domaine).
    """
    from .models import MetierPropose

    def _cors(resp):
        resp["Access-Control-Allow-Origin"] = "*"
        resp["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp["Access-Control-Allow-Headers"] = "Content-Type"
        return resp

    if request.method == "OPTIONS":  # préflight navigateur
        return _cors(JsonResponse({}))

    if request.method == "GET":
        items = []
        for m in MetierPropose.objects.all():
            items.append({
                "id": m.id,
                "nom": m.nom,
                "votes": m.votes,
                "seuil": MetierPropose.SEUIL,
                "statut": m.statut,
            })
        items.sort(key=lambda x: (-x["votes"], x["nom"]))
        return _cors(JsonResponse({"metiers": items, "seuil": MetierPropose.SEUIL}))

    # POST  :  proposer / rejoindre un métier
    from .throttle import check_rate_limit, rate_limited_response
    if check_rate_limit(request, "metier_propose", max_requests=10, window=300):
        return _cors(rate_limited_response())
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return _cors(JsonResponse({"error": "invalid_json"}, status=400))
    nom = str(payload.get("nom", "")).strip()[:120]
    email = str(payload.get("email", "")).strip().lower()[:200]
    if len(nom) < 2:
        return _cors(JsonResponse({"error": "nom_trop_court"}, status=400))
    if "@" not in email or "." not in email:
        return _cors(JsonResponse({"error": "email_invalide"}, status=400))

    norm = _normalize_metier(nom)
    m, created = MetierPropose.objects.get_or_create(
        nom_normalise=norm, defaults={"nom": nom}
    )
    emails = list(m.emails or [])
    already = email in emails
    if not already:
        emails.append(email)
        m.emails = emails
        m.save(update_fields=["emails"])
        # Notifie l'admin quand le seuil est atteint.
        if m.votes == MetierPropose.SEUIL:
            try:
                Notification.objects.create(
                    title=f"Métier « {m.nom} » a atteint {MetierPropose.SEUIL} demandes : à ajouter ?"
                )
            except Exception:
                pass
    return _cors(JsonResponse({
        "ok": True,
        "created": created,
        "already": already,
        "metier": {"id": m.id, "nom": m.nom, "votes": m.votes,
                   "seuil": MetierPropose.SEUIL, "statut": m.statut},
    }, status=201 if created else 200))


@require_GET
@require_api_auth(["client", "prestataire", "admin"])
def api_client_smart_price_estimate(request):
    """
    Estimation tarifaire indicative a Abidjan pour orienter le client avant reservation.
    Lecture seule sur les Categories (aucune mutation).
    """
    from .services.intelligence_service import SmartDevisAdvisor

    cat_raw = request.GET.get("category_id") or request.GET.get("category")
    category_id = int(cat_raw) if (cat_raw and str(cat_raw).isdigit()) else None
    description = (request.GET.get("description") or "").strip()[:800]
    ville = (request.GET.get("ville") or "Abidjan").strip()[:80]

    estimate = SmartDevisAdvisor.estimate_price_range(
        category_id=category_id,
        description=description,
        ville=ville,
    )
    return JsonResponse({"ok": True, "estimate": estimate})


@csrf_exempt
@require_http_methods(["GET", "POST"])
@require_api_auth(["prestataire", "admin"])
def api_prestataire_smart_devis_assist(request):
    """
    Assistant chiffrage pour l'artisan avant envoi de devis :
    - GET/POST : retourne la fourchette habituelle Abidjan + top lignes catalogue
    - POST avec total_ttc : verifie la coherence informative sans jamais bloquer.
    """
    from .services.intelligence_service import SmartDevisAdvisor

    provider = Provider.objects.filter(user_id=request.api_user_id).first()
    if not provider and getattr(request, "api_role", "") != "admin":
        return JsonResponse({"error": "provider_not_found"}, status=403)

    if request.method == "POST":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)
        cat_raw = payload.get("category_id")
        description = str(payload.get("description") or "").strip()[:1000]
        total_raw = payload.get("total_ttc")
        est_estimation = bool(payload.get("est_estimation"))
    else:
        cat_raw = request.GET.get("category_id")
        description = (request.GET.get("description") or "").strip()[:1000]
        total_raw = request.GET.get("total_ttc")
        est_estimation = str(request.GET.get("est_estimation", "")).lower() in ("1", "true", "yes")

    category_id = int(cat_raw) if (cat_raw and str(cat_raw).isdigit()) else (
        provider.category_id if provider else None
    )
    plafond_fcfa = float(getattr(provider, "plafond_intervention_fcfa", 0) or 0) if provider else None

    if total_raw not in (None, ""):
        try:
            total_val = float(total_raw)
        except (TypeError, ValueError):
            total_val = 0.0
        check = SmartDevisAdvisor.check_devis_coherence(
            total_ttc=total_val,
            category_id=category_id,
            description=description,
            est_estimation=est_estimation,
            plafond_fcfa=plafond_fcfa,
        )
        return JsonResponse({"ok": True, **check})

    benchmark = SmartDevisAdvisor.estimate_price_range(
        category_id=category_id,
        description=description,
        ville=getattr(provider, "ville", "") if provider else "Abidjan",
    )
    cat_obj = Category.objects.filter(pk=category_id).first() if category_id else None
    from .services.catalogue_service import CatalogueService
    return JsonResponse({
        "ok": True,
        "is_anomaly": False,
        "severity": "ok",
        "message": "",
        "benchmark": benchmark,
        "profil_devis": (getattr(cat_obj, "profil_devis", "STANDARD") if cat_obj else "STANDARD") or "STANDARD",
        "template_exigences": (getattr(cat_obj, "template_exigences", None) if cat_obj else None) or [],
        "regime_kyc": (getattr(cat_obj, "regime_kyc", "STANDARD_TERRAIN") if cat_obj else "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
        "category_nom": getattr(cat_obj, "nom", "") if cat_obj else "",
        "recommended_units": CatalogueService.get_recommended_units(category_id),
        "devis_ui_profile": CatalogueService.get_devis_ui_profile(category_id),
        "quick_templates": CatalogueService.get_quick_templates(category_id),
        "plafond_intervention_fcfa": plafond_fcfa or 100000.0,
        "artisan_tier": getattr(provider, "artisan_tier", "palier_1_proximite") if provider else "palier_1_proximite",
        "merit_progress": _merit_progress_safe(provider) if provider else None,
    })


@require_http_methods(["GET", "OPTIONS"])
def api_public_search(request):
    """Recherche publique unifiee (insensible aux accents et fautes) :
    couvre Categories, Mots-cles/Symptomes, Prestataires valides et Fournitures catalogue.
    """
    _bootstrap_data()
    if request.method == "OPTIONS":
        resp = HttpResponse(status=204)
        resp["Access-Control-Allow-Origin"] = "*"
        resp["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        resp["Access-Control-Allow-Headers"] = "Content-Type"
        return resp

    q_raw = (request.GET.get("q") or "").strip()[:120]
    q_norm = _normalize_metier(q_raw)

    from .services.catalogue_service import CatalogueService
    from .services.intelligence_service import compute_provider_query_match

    cats_out = []
    cats_list = list(
        Category.objects.filter(actif=True, is_deleted=False).order_by("ordre_affichage", "nom")
    )
    for c in cats_list:
        haystack = _normalize_metier(f"{c.nom} {c.description} {c.search_keywords} {c.groupe}")
        if not q_norm or all(tok in haystack for tok in q_norm.split()):
            icon_url = _category_icon_url(request, c)
            cats_out.append({
                "id": c.id,
                "nom": c.nom,
                "groupe": getattr(c, "groupe", "Maison & Services") or "Maison & Services",
                "regime_kyc": getattr(c, "regime_kyc", "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
                "icone_slug": c.icone_slug or "",
                "icone_url": icon_url,
                "profil_devis": c.profil_devis or "STANDARD",
                "search_keywords": getattr(c, "search_keywords", "") or "",
            })

    providers_out = []
    provs_qs = Provider.objects.filter(statut=Provider.Status.VALID, is_deleted=False, is_task_force_b2b=False).select_related("category")
    for p in provs_qs:
        if q_norm:
            hay_p = _normalize_metier(
                f"{p.nom} {p.specialite} {p.ville} {getattr(p.category, 'nom', '')} {getattr(p.category, 'search_keywords', '')}"
            )
            direct_hit = all(tok in hay_p for tok in q_norm.split())
            qm = compute_provider_query_match(p, q_raw)
            if not direct_hit and qm < 22.0:
                continue
        else:
            qm = 0.0
        providers_out.append({
            "id": p.id,
            "nom": p.nom,
            "specialite": p.specialite,
            "ville": p.ville,
            "average_rating": float(p.average_rating or 0.0),
            "rating_count": int(p.rating_count or 0),
            "disponible": bool(p.disponible),
            "premium_tier": (p.premium_tier if p.is_premium else "standard"),
            "casier_verifie": bool(getattr(p, "casier_judiciaire_url", "")),
            "regime_kyc": (getattr(p.category, "regime_kyc", "STANDARD_TERRAIN") if p.category_id else "STANDARD_TERRAIN") or "STANDARD_TERRAIN",
            "photo_portrait_url": _safe_photo_url(p.photo_portrait_url or "", request),
            "match_score": qm,
        })
    providers_out.sort(
        key=lambda it: (
            0 if it["disponible"] else 1,
            -2 if it["premium_tier"] == "gold" else (-1 if it["premium_tier"] == "silver" else 0),
            -it["match_score"],
            -it["average_rating"],
        )
    )

    supplies_out = []
    seen_sup = set()
    for c in cats_list:
        for cs in CatalogueService.get_catalogue_items_for_category(c):
            sup_key = (cs.get("nom") or "").lower()
            if not sup_key or sup_key in seen_sup:
                continue
            hay_s = _normalize_metier(f"{cs.get('nom', '')} {cs.get('description', '')} {c.nom}")
            if not q_norm or all(tok in hay_s for tok in q_norm.split()):
                seen_sup.add(sup_key)
                supplies_out.append({
                    "id": cs["id"],
                    "nom": cs["nom"],
                    "categorie_id": c.id,
                    "categorie_nom": c.nom,
                    "prix_indicatif": float(cs.get("prix_unitaire_indicatif") or 0),
                    "unite": cs.get("unite") or "u",
                })
                if len(supplies_out) >= 20:
                    break
        if len(supplies_out) >= 20:
            break

    resp = JsonResponse({
        "query": q_raw,
        "categories": cats_out[:40],
        "providers": providers_out[:25],
        "supplies": supplies_out[:20],
        "suggest_missing_url": "/proposer-metier/",
    })
    resp["Access-Control-Allow-Origin"] = "*"
    return resp


@csrf_exempt
@require_http_methods(["POST"])
@require_api_auth(["client", "prestataire", "admin"])
def api_transcribe_audio(request):
    """POST /api/audio/transcribe/
    Transcrit une note vocale de chat (`message_id`) ou de reservation (`reservation_reference`)
    avec mise en cache en base et verification stricte d'appartenance.
    """
    from .services.audio_transcription_service import transcribe_audio_source
    from .throttle import check_rate_limit, rate_limited_response

    if check_rate_limit(request, "audio_stt", max_requests=20, window=60):
        return rate_limited_response()

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    uid = int(request.api_user_id)
    role = getattr(request, "api_role", "")
    message_id = payload.get("message_id")
    res_ref = str(payload.get("reservation_reference") or "").strip()

    if message_id is not None:
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return JsonResponse({"error": "invalid_message_id"}, status=400)
        msg = Message.objects.select_related("conversation").filter(pk=mid).first()
        if not msg:
            return JsonResponse({"error": "message_not_found"}, status=404)
        conv = msg.conversation
        if role != "admin" and uid not in (conv.client_id, conv.prestataire_id):
            return JsonResponse({"error": "forbidden"}, status=403)
        if not msg.audio:
            return JsonResponse({"error": "no_audio_attached"}, status=400)
        if msg.audio_transcript:
            return JsonResponse({
                "ok": True,
                "cached": True,
                "configured": True,
                "transcript": msg.audio_transcript,
            })
        src = msg.audio.name or str(msg.audio)
        res_stt = transcribe_audio_source(src)
        if res_stt.get("ok") and res_stt.get("transcript"):
            msg.audio_transcript = res_stt["transcript"]
            msg.save(update_fields=["audio_transcript"])
        return JsonResponse(res_stt, status=200)

    if res_ref:
        res = Reservation.objects.select_related("assigned_provider").filter(reference=res_ref).first()
        if not res:
            return JsonResponse({"error": "reservation_not_found"}, status=404)
        is_part = (
            role == "admin"
            or res.client_user_id == uid
            or res.prestataire_user_id == uid
            or (res.assigned_provider_id and res.assigned_provider.user_id == uid)
        )
        if not is_part:
            return JsonResponse({"error": "forbidden"}, status=403)
        if not res.audio_probleme:
            return JsonResponse({"error": "no_audio_attached"}, status=400)
        if res.audio_probleme_transcript:
            return JsonResponse({
                "ok": True,
                "cached": True,
                "configured": True,
                "transcript": res.audio_probleme_transcript,
            })
        res_stt = transcribe_audio_source(res.audio_probleme)
        if res_stt.get("ok") and res_stt.get("transcript"):
            res.audio_probleme_transcript = res_stt["transcript"]
            res.save(update_fields=["audio_probleme_transcript"])
        return JsonResponse(res_stt, status=200)

    return JsonResponse({"error": "message_id_or_reservation_required"}, status=400)


def admin_login_view(request):
    """Connexion Admin securisee avec protection anti brute-force (CSRF actif)."""
    from django.contrib import admin
    from .throttle import check_rate_limit

    if request.method == "POST":
        if check_rate_limit(request, "admin_login", max_requests=5, window=300):
            return render(
                request,
                "admin/login.html",
                {
                    "rate_limited_message": "Trop de tentatives de connexion. Patientez 5 minutes avant de reessayer.",
                    "app_path": request.get_full_path(),
                    "next": request.POST.get("next") or request.GET.get("next") or "/admin/",
                    "site_header": getattr(admin.site, "site_header", "BABIFIX Administration"),
                },
                status=429,
            )

    return admin.site.login(
        request,
        extra_context={"next": request.GET.get("next") or "/admin/"},
    )
