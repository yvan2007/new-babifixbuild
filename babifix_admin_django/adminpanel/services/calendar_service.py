"""
Calendar Service : Gestion des disponibilites avec validation de conflit
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from django.contrib.auth.models import User
from django.db.models import Q

from ..models import Provider, Reservation

logger = logging.getLogger(__name__)


@dataclass
class TimeSlot:
    """Un creneau horaire."""
    date: date
    start_time: time
    end_time: time
    is_available: bool


@dataclass
class BookingRequest:
    """Requete de reservation pour validation."""
    provider_id: int
    date: date
    start_time: time
    end_time: time


class CalendarService:
    """Service de gestion du calendrier et des conflits."""
    
    # ✅ F5: Heures de travail par defaut
    DEFAULT_START_HOUR = 8
    DEFAULT_END_HOUR = 18
    SLOT_DURATION_MINUTES = 60
    
    @classmethod
    def get_available_slots(
        cls,
        provider: Provider,
        target_date: date,
    ) -> list[TimeSlot]:
        """Recupere les creneaux disponibles pour un prestataire.
        
        Args:
            provider: Prestataire
            date: Date cible
            
        Returns:
            Liste de TimeSlot avec disponibilite
        """
        slots = []
        
        # Heures de travail
        start_hour = cls.DEFAULT_START_HOUR
        end_hour = cls.DEFAULT_END_HOUR
        
        # Verifier les indisponibilites ce jour
        from ..models import PrestataireUnavailability
        unavail = PrestataireUnavailability.objects.filter(
            provider=provider,
            date_debut__lte=target_date,
            date_fin__gte=target_date,
        ).exists()
        
        if unavail:
            return []  # Pas de creneaux
        
        # Verifier les reservations existantes ce jour
        existing = Reservation.objects.filter(
            provider=provider,
            created_at__date=target_date,
            statut__in=[
                "Confirmee",
                "En cours",
                "DEVIS_ACCEPTE",
                "INTERVENTION_EN_COURS",
            ],
        )
        
        # Generer les creneaux
        current_hour = start_hour
        while current_hour < end_hour:
            slot_start = time(current_hour, 0)
            slot_end = time(current_hour + 1, 0)
            
            # Check si ce creneau est occupe
            is_available = not cls._is_slot_conflicted(
                existing, target_date, slot_start
            )
            
            slots.append(TimeSlot(
                date=target_date,
                start_time=slot_start,
                end_time=slot_end,
                is_available=is_available,
            ))
            
            current_hour += 1
        
        return slots
    
    @classmethod
    def _is_slot_conflicted(
        cls,
        reservations,
        target_date: date,
        slot_time: time,
    ) -> bool:
        """Check si un creneau est deja reserve."""
        from datetime import datetime as _dt
        from django.utils import timezone as _tz
        from ..models import CalendarBlock

        start_dt = _dt.combine(target_date, slot_time)
        if _tz.is_naive(start_dt):
            start_dt = _tz.make_aware(start_dt)
        end_dt = start_dt + timedelta(hours=1)
        for res in reservations:
            provider = getattr(res, "assigned_provider", None)
            if provider and cls.has_conflict_with_buffer(provider, start_dt, end_dt, exclude_reservation_id=res.pk):
                return True
        if reservations:
            prov_id = getattr(reservations[0], "assigned_provider_id", None)
            if prov_id and CalendarBlock.objects.filter(
                provider_id=prov_id,
                is_active=True,
                start_at__lt=end_dt,
                end_at__gt=start_dt,
            ).exists():
                return True
        return False

    @classmethod
    def validate_booking(cls, request: BookingRequest) -> tuple[bool, str]:
        """Valide une demande de reservation pour eviter les conflits avec buffer 30-45 min."""
        from datetime import datetime as _dt
        from django.utils import timezone as _tz

        provider = Provider.objects.filter(id=request.provider_id).first()
        if not provider:
            return False, "Prestataire introuvable"

        if not provider.disponible:
            return False, "Prestataire indisponible"

        from ..models import PrestataireUnavailability

        unavail = PrestataireUnavailability.objects.filter(
            provider=provider,
            date_debut__lte=request.date,
            date_fin__gte=request.date,
        ).exists()
        if unavail:
            return False, "Prestataire indisponible cette date"

        start_dt = _dt.combine(request.date, request.start_time)
        if _tz.is_naive(start_dt):
            start_dt = _tz.make_aware(start_dt)
        end_dt = start_dt + timedelta(hours=max(1, int(request.duration_hours or 1)))
        if cls.has_conflict_with_buffer(provider, start_dt, end_dt):
            return False, "Ce creneau (ou sa marge trajet 30-45 min) est deja reserve"

        return True, ""

    @classmethod
    def has_conflict_with_buffer(
        cls,
        provider: Provider,
        start_at,
        end_at,
        *,
        buffer_minutes: int = 30,
        exclude_reservation_id: int | None = None,
    ) -> bool:
        """Verifie la collision d'agenda en integrant la marge de trajet avant/apres (30-45 min)."""
        from ..models import CalendarBlock

        buf = timedelta(minutes=max(0, min(int(buffer_minutes or 30), 45)))
        qs = CalendarBlock.objects.filter(
            provider=provider,
            is_active=True,
        ).exclude(block_type=CalendarBlock.BlockType.BUFFER)
        if exclude_reservation_id:
            qs = qs.exclude(reservation_id=exclude_reservation_id)
        for blk in qs:
            b_buf = timedelta(minutes=max(0, min(int(blk.buffer_minutes or 0), 45)))
            effective_buf = max(buf, b_buf)
            if (start_at < (blk.end_at + effective_buf)) and (end_at > (blk.start_at - effective_buf)):
                return True
        return False

    @classmethod
    def create_manual_block(
        cls,
        provider: Provider,
        start_at,
        end_at,
        *,
        title: str = "Chantier personnel bloque",
        buffer_minutes: int = 30,
        notes: str = "",
    ):
        """Permet a l'artisan de bloquer manuellement un creneau personnel sans penalite."""
        from ..models import CalendarBlock

        if end_at <= start_at:
            raise ValueError("end_at doit etre posterieur a start_at")
        return CalendarBlock.objects.create(
            provider=provider,
            block_type=CalendarBlock.BlockType.MANUAL,
            color_code=CalendarBlock.ColorCode.RED,
            title=(title or "Creneau personnel bloque")[:160],
            start_at=start_at,
            end_at=end_at,
            buffer_minutes=max(0, min(int(buffer_minutes or 30), 45)),
            notes=(notes or "")[:255],
            is_active=True,
        )

    @classmethod
    def lock_quote_option_2h(cls, devis, *, buffer_minutes: int = 30):
        """Pose un verrou orange (Option 2h) quand un devis date est envoye au client."""
        from datetime import datetime as _dt
        from django.utils import timezone as _tz
        from ..models import CalendarBlock

        if not getattr(devis, "date_proposee", None) or not getattr(devis, "heure_debut", None):
            return None
        end_t = getattr(devis, "heure_fin", None) or (
            (_dt.combine(devis.date_proposee, devis.heure_debut) + timedelta(hours=2)).time()
        )
        start_at = _dt.combine(devis.date_proposee, devis.heure_debut)
        end_at = _dt.combine(devis.date_proposee, end_t)
        if _tz.is_naive(start_at):
            start_at = _tz.make_aware(start_at)
        if _tz.is_naive(end_at):
            end_at = _tz.make_aware(end_at)
        if end_at <= start_at:
            end_at = start_at + timedelta(hours=2)

        lock_until = _tz.now() + timedelta(hours=2)
        if getattr(devis, "option_locked_until", None) != lock_until:
            devis.option_locked_until = lock_until
            devis.save(update_fields=["option_locked_until"])

        CalendarBlock.objects.filter(
            devis=devis,
            block_type=CalendarBlock.BlockType.OPTION_2H,
            is_active=True,
        ).update(is_active=False)

        return CalendarBlock.objects.create(
            provider=devis.prestataire,
            reservation=devis.reservation,
            devis=devis,
            block_type=CalendarBlock.BlockType.OPTION_2H,
            color_code=CalendarBlock.ColorCode.ORANGE,
            title=f"Option devis {devis.reference} (2h)",
            start_at=start_at,
            end_at=end_at,
            buffer_minutes=max(30, min(int(buffer_minutes or 30), 45)),
            is_active=True,
        )

    @classmethod
    def confirm_mission_block(cls, reservation, devis=None, *, buffer_minutes: int = 35):
        """Convertit une option en mission confirmee B2C (bleu) ou B2B (violet/or) + marge trajet."""
        from datetime import datetime as _dt, time as _time
        from django.utils import timezone as _tz
        from ..models import CalendarBlock

        prov = getattr(reservation, "assigned_provider", None)
        if not prov:
            return None
        CalendarBlock.objects.filter(
            reservation=reservation,
            block_type=CalendarBlock.BlockType.OPTION_2H,
            is_active=True,
        ).update(is_active=False)

        if devis and getattr(devis, "date_proposee", None) and getattr(devis, "heure_debut", None):
            d_day = devis.date_proposee
            t_start = devis.heure_debut
            t_end = devis.heure_fin or (_dt.combine(d_day, t_start) + timedelta(hours=2)).time()
        elif getattr(reservation, "scheduled_date", None):
            d_day = reservation.scheduled_date
            t_start = _time(10, 0)
            t_end = _time(12, 0)
        else:
            return None

        start_at = _dt.combine(d_day, t_start)
        end_at = _dt.combine(d_day, t_end)
        if _tz.is_naive(start_at):
            start_at = _tz.make_aware(start_at)
        if _tz.is_naive(end_at):
            end_at = _tz.make_aware(end_at)
        if end_at <= start_at:
            end_at = start_at + timedelta(hours=2)

        is_b2b = bool(getattr(reservation, "pro_site_id", None))
        is_sav = bool(getattr(reservation, "parent_mission_id", None))
        if is_b2b:
            b_type = CalendarBlock.BlockType.CONFIRMED_B2B
            c_code = CalendarBlock.ColorCode.PURPLE_GOLD
        elif is_sav:
            b_type = CalendarBlock.BlockType.SAV
            c_code = CalendarBlock.ColorCode.RED
        else:
            b_type = CalendarBlock.BlockType.CONFIRMED_B2C
            c_code = CalendarBlock.ColorCode.BLUE

        return CalendarBlock.objects.create(
            provider=prov,
            reservation=reservation,
            devis=devis,
            block_type=b_type,
            color_code=c_code,
            title=f"Mission {reservation.reference} : {reservation.title}"[:160],
            start_at=start_at,
            end_at=end_at,
            buffer_minutes=max(30, min(int(buffer_minutes or 35), 45)),
            is_active=True,
        )

    @classmethod
    def release_expired_options(cls) -> int:
        """Libere les blocs OPTION_2H dont le verrouillage de 2h a expire sans paiement."""
        from django.utils import timezone as _tz
        from ..models import CalendarBlock

        now = _tz.now()
        qs = CalendarBlock.objects.filter(
            block_type=CalendarBlock.BlockType.OPTION_2H,
            is_active=True,
            devis__option_locked_until__lte=now,
        )
        return qs.update(is_active=False)

    @classmethod
    def ensure_ical_token(cls, provider: Provider) -> str:
        """Garantit un jeton prive stable pour le flux iCal (.ics) de l'artisan."""
        import secrets

        if not getattr(provider, "ical_token", ""):
            provider.ical_token = secrets.token_urlsafe(24)[:48]
            provider.save(update_fields=["ical_token"])
        return provider.ical_token

    @classmethod
    def get_colored_calendar(
        cls,
        provider: Provider,
        *,
        view_mode: str = "week",
        target_date: date | None = None,
    ) -> dict:
        """Retourne l'agenda Jour / Semaine / Mois avec codes couleur et tampons trajet."""
        from datetime import datetime as _dt
        from django.utils import timezone as _tz
        from ..models import CalendarBlock

        ref_day = target_date or _tz.localdate()
        mode = (view_mode or "week").lower()
        if mode == "day":
            range_start = ref_day
            range_end = ref_day + timedelta(days=1)
        elif mode == "month":
            range_start = date(ref_day.year, ref_day.month, 1)
            range_end = date(ref_day.year + 1, 1, 1) if ref_day.month == 12 else date(ref_day.year, ref_day.month + 1, 1)
        else:
            mode = "week"
            range_start = ref_day - timedelta(days=ref_day.weekday())
            range_end = range_start + timedelta(days=7)

        start_dt = _tz.make_aware(_dt.combine(range_start, time(0, 0)))
        end_dt = _tz.make_aware(_dt.combine(range_end, time(0, 0)))

        blocks = list(
            CalendarBlock.objects.filter(
                provider=provider,
                is_active=True,
                start_at__lt=end_dt,
                end_at__gt=start_dt,
            ).order_by("start_at")
        )
        events = []
        for b in blocks:
            events.append(
                {
                    "id": b.id,
                    "title": b.title,
                    "block_type": b.block_type,
                    "color_code": b.color_code,
                    "start_at": b.start_at.isoformat(),
                    "end_at": b.end_at.isoformat(),
                    "buffer_minutes": int(b.buffer_minutes or 0),
                    "buffer_before_at": (b.start_at - timedelta(minutes=int(b.buffer_minutes or 0))).isoformat(),
                    "buffer_after_at": (b.end_at + timedelta(minutes=int(b.buffer_minutes or 0))).isoformat(),
                    "reservation_id": b.reservation_id,
                    "notes": b.notes,
                }
            )

        return {
            "view_mode": mode,
            "range_start": range_start.isoformat(),
            "range_end": range_end.isoformat(),
            "is_urgent_online": bool(getattr(provider, "is_urgent_online", False)),
            "ical_token": cls.ensure_ical_token(provider),
            "events": events,
        }

    @classmethod
    def build_ical_feed(cls, provider: Provider) -> str:
        """Genere un flux iCal (.ics) compatible Google Calendar / Apple Calendar."""
        from ..models import CalendarBlock

        blocks = CalendarBlock.objects.filter(provider=provider, is_active=True).order_by("start_at")
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//BABIFIX//Agenda Artisan//FR",
            f"X-WR-CALNAME:BABIFIX Agenda {provider.nom}",
        ]
        for b in blocks:
            s_utc = b.start_at.strftime("%Y%m%dT%H%M%SZ")
            e_utc = b.end_at.strftime("%Y%m%dT%H%M%SZ")
            lines.extend([
                "BEGIN:VEVENT",
                f"UID:babifix-block-{b.id}@babifix.ci",
                f"DTSTART:{s_utc}",
                f"DTEND:{e_utc}",
                f"SUMMARY:{(b.title or b.block_type).replace(chr(10), ' ')}",
                f"DESCRIPTION:Type={b.block_type} Buffer={b.buffer_minutes}min",
                "END:VEVENT",
            ])
        lines.append("END:VCALENDAR")
        return "\r\n".join(lines) + "\r\n"

    @classmethod
    def get_provider_calendar(
        cls,
        provider: Provider,
        month: int,
        year: int,
    ) -> dict:
        """Recupere le calendrier mensuel.

        Returns:
            {date: {morning: bool, afternoon: bool}}
        """
        from datetime import date as date_class

        first_day = date_class(year, month, 1)
        if month == 12:
            last_day = date_class(year + 1, 1, 1)
        else:
            last_day = date_class(year, month + 1, 1)

        calendar = {}

        current = first_day
        while current < last_day:
            slots = cls.get_available_slots(provider, current)

            morning = any(
                s.is_available and s.start_time.hour < 12
                for s in slots
            )
            afternoon = any(
                s.is_available and s.start_time.hour >= 12
                for s in slots
            )

            calendar[str(current)] = {
                "morning": morning,
                "afternoon": afternoon,
            }

            current += timedelta(days=1)

        return calendar