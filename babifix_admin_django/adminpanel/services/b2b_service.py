"""
B2B Service — BABIFIX Pro (syndics, entreprises, agences immobilières).

Offre hybride : abonnement mensuel récurrent (SaaS) + commission réduite sur
les interventions, facturation mensuelle groupée et SLA par formule.
"""
import logging
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum, Count
from django.utils import timezone

logger = logging.getLogger(__name__)


# Formules B2B (alignées sur la proposition « BABIFIX Pro »)
PRO_FORMULES = {
    "starter": {
        "name": "Starter",
        "abonnement": 25000,   # FCFA/mois
        "commission": 10,      # %
        "sla_heures": 24,
        "sites_max": 5,
        "cible": "1 à 5 sites (prépayé)",
        "mode_paiement": "prepaid",
    },
    "tranquillite": {
        "name": "Pack Tranquillité",
        "abonnement": 100000,  # FCFA/mois (prépayé en début de mois)
        "commission": 10,      # %
        "sla_heures": 4,       # SLA intervention rapide 2h-6h
        "sites_max": 10,
        "cible": "Résidences meublées & hôtels (SLA 2-6h, zéro crédit)",
        "mode_paiement": "prepaid",
    },
    "business": {
        "name": "Business",
        "abonnement": 75000,
        "commission": 8,
        "sla_heures": 6,
        "sites_max": 20,
        "cible": "5 à 20 sites (SLA 6h, prépayé)",
        "mode_paiement": "prepaid",
    },
    "enterprise": {
        "name": "Enterprise",
        "abonnement": 0,       # sur devis
        "commission": 6,       # négociée (valeur par défaut)
        "sla_heures": 2,
        "sites_max": None,     # illimité
        "cible": "20+ sites (SLA 2h, facturation bimensuelle/prépayée)",
        "mode_paiement": "prepaid",
    },
}


class B2BService:
    """Service métier pour l'offre professionnelle BABIFIX Pro."""

    @classmethod
    def formules(cls) -> list[dict]:
        return [
            {
                "id": fid,
                "name": cfg["name"],
                "abonnement_mensuel_fcfa": cfg["abonnement"],
                "commission_pct": cfg["commission"],
                "sla_heures": cfg["sla_heures"],
                "sites_max": cfg["sites_max"],
                "cible": cfg["cible"],
            }
            for fid, cfg in PRO_FORMULES.items()
        ]

    @classmethod
    @transaction.atomic
    def create_account(cls, user, raison_sociale: str, formule: str = "starter", **extra) -> dict:
        from ..models import ProAccount

        formule = (formule or "starter").lower()
        cfg = PRO_FORMULES.get(formule, PRO_FORMULES["starter"])

        if hasattr(user, "babifix_pro_account"):
            return {"error": "already_pro", "detail": "Ce compte est déjà un compte professionnel."}

        acc = ProAccount.objects.create(
            user=user,
            raison_sociale=raison_sociale.strip()[:200],
            formule=formule,
            commission_rate=cfg["commission"],
            sla_heures=cfg["sla_heures"],
            abonnement_mensuel_fcfa=Decimal(str(cfg["abonnement"])),
            mode_paiement=extra.get("mode_paiement", "prepaid") or "prepaid",
            credit_autorise=False,
            solde_prepaye_fcfa=Decimal(str(extra.get("solde_prepaye_fcfa", 0) or 0)),
            whatsapp_premium_channel=str(extra.get("whatsapp_premium_channel", "")).strip()[:120],
            contact_nom=str(extra.get("contact_nom", "")).strip()[:120],
            contact_telephone=str(extra.get("contact_telephone", "")).strip()[:30],
            contact_email=str(extra.get("contact_email", "")).strip()[:254],
        )
        return {"ok": True, "account": cls.serialize_account(acc)}

    @classmethod
    def serialize_account(cls, acc) -> dict:
        return {
            "id": acc.id,
            "raison_sociale": acc.raison_sociale,
            "formule": acc.formule,
            "formule_label": acc.get_formule_display(),
            "commission_rate": acc.commission_rate,
            "sla_heures": acc.sla_heures,
            "abonnement_mensuel_fcfa": float(acc.abonnement_mensuel_fcfa),
            "solde_prepaye_fcfa": float(getattr(acc, "solde_prepaye_fcfa", 0) or 0),
            "mode_paiement": getattr(acc, "mode_paiement", "prepaid") or "prepaid",
            "credit_autorise": False,
            "whatsapp_premium_channel": getattr(acc, "whatsapp_premium_channel", "") or "",
            "actif": acc.actif,
            "nb_sites": acc.sites.filter(actif=True).count(),
        }

    @classmethod
    @transaction.atomic
    def topup_prepaid(cls, account, amount_fcfa, reference: str = "", description: str = "") -> dict:
        """Credite le solde prepaye B2B (zero credit a 30/60 jours)."""
        from ..models import ProPrepaidTransaction
        amt = Decimal(str(amount_fcfa or 0))
        if amt <= 0:
            return {"error": "invalid_amount", "detail": "Le montant de recharge doit etre positif."}
        account.solde_prepaye_fcfa = (account.solde_prepaye_fcfa or Decimal("0")) + amt
        account.credit_autorise = False
        account.save(update_fields=["solde_prepaye_fcfa", "credit_autorise"])
        ref = reference or f"B2B-TOPUP-{account.id}-{int(timezone.now().timestamp())}"
        tx = ProPrepaidTransaction.objects.create(
            pro_account=account,
            tx_type=ProPrepaidTransaction.TxType.TOPUP,
            amount_fcfa=amt,
            reference=ref[:60],
            description=(description or "Recharge pack prepaye B2B")[:255],
        )
        return {"ok": True, "solde_prepaye_fcfa": float(account.solde_prepaye_fcfa), "transaction_id": tx.id}

    @classmethod
    @transaction.atomic
    def add_site(cls, account, nom: str, **extra) -> dict:
        from ..models import ProSite

        cfg = PRO_FORMULES.get(account.formule, {})
        sites_max = cfg.get("sites_max")
        if sites_max is not None and account.sites.filter(actif=True).count() >= sites_max:
            return {
                "error": "sites_limit_reached",
                "detail": f"Votre formule {cfg.get('name')} est limitée à {sites_max} sites. "
                          "Passez à une formule supérieure.",
            }

        site = ProSite.objects.create(
            pro_account=account,
            nom=nom.strip()[:200],
            adresse=str(extra.get("adresse", "")).strip()[:500],
            commune=str(extra.get("commune", "")).strip()[:120],
            latitude=extra.get("latitude"),
            longitude=extra.get("longitude"),
            contact_sur_site=str(extra.get("contact_sur_site", "")).strip()[:120],
            telephone_sur_site=str(extra.get("telephone_sur_site", "")).strip()[:30],
        )
        return {"ok": True, "site": cls.serialize_site(site)}

    @classmethod
    def serialize_site(cls, site) -> dict:
        return {
            "id": site.id,
            "nom": site.nom,
            "adresse": site.adresse,
            "commune": site.commune,
            "latitude": site.latitude,
            "longitude": site.longitude,
            "contact_sur_site": site.contact_sur_site,
            "telephone_sur_site": site.telephone_sur_site,
            "actif": site.actif,
        }

    @classmethod
    @transaction.atomic
    def declare_intervention(cls, account, site, description: str, montant_estime=0, require_prepaid: bool = True) -> dict:
        """Déclare une panne/intervention sur un site → circuit fermé B2B (zéro crédit 30/60j)."""
        from ..models import ProPrepaidTransaction, Reservation

        if site.pro_account_id != account.id:
            return {"error": "site_not_owned"}

        est_dec = Decimal(str(montant_estime or 0))
        solde_pre = Decimal(str(getattr(account, "solde_prepaye_fcfa", 0) or 0))
        if require_prepaid and est_dec > 0 and solde_pre < est_dec:
            return {
                "error": "credit_prepaye_insuffisant",
                "solde_prepaye_fcfa": float(solde_pre),
                "requis_fcfa": float(est_dec),
                "detail": "Zero credit client autorise. Rechargez le pack prepaye avant de declencher l'intervention.",
            }

        ref = f"PRO-{account.id}-{int(timezone.now().timestamp())}"
        resa = Reservation.objects.create(
            reference=ref,
            title=description.strip()[:200] or "Intervention B2B",
            client=account.raison_sociale[:120],
            prestataire="",
            montant=est_dec,
            statut=Reservation.Status.DEMANDE_ENVOYEE,
            payment_type=Reservation.PaymentType.AUTRE,
            pro_site=site,
            client_user=account.user,
            address_label=site.adresse or site.nom,
            latitude=site.latitude,
            longitude=site.longitude,
            description_probleme=description.strip()[:2000],
        )
        if est_dec > 0 and solde_pre >= est_dec:
            account.solde_prepaye_fcfa = solde_pre - est_dec
            account.save(update_fields=["solde_prepaye_fcfa"])
            ProPrepaidTransaction.objects.create(
                pro_account=account,
                tx_type=ProPrepaidTransaction.TxType.DEBIT,
                amount_fcfa=est_dec,
                reference=f"DEB-{resa.reference}"[:60],
                description=f"Intervention B2B {site.nom}",
                reservation=resa,
            )
        return {
            "ok": True,
            "reservation_reference": resa.reference,
            "id": resa.id,
            "solde_prepaye_fcfa": float(account.solde_prepaye_fcfa or 0),
        }

    @classmethod
    @transaction.atomic
    def assign_task_force(cls, reservation, provider, staff_user=None) -> dict:
        """Assigne manuellement une mission B2B a un membre selectionne de la Task Force B2B."""
        if not getattr(provider, "is_task_force_b2b", False):
            return {
                "error": "task_force_required",
                "detail": "Seuls les artisans recrutes en interne dans la Task Force B2B peuvent intervenir.",
            }
        reservation.assigned_provider = provider
        reservation.prestataire = provider.nom
        reservation.prestataire_user_id = provider.user_id
        reservation.save(update_fields=["assigned_provider", "prestataire", "prestataire_user"])
        return {"ok": True, "reference": reservation.reference, "provider_id": provider.id}

    @classmethod
    @transaction.atomic
    def generate_monthly_invoice(cls, account, periode: str) -> dict:
        """
        Génère (ou met à jour) la facture mensuelle groupée d'un compte B2B.

        periode : 'AAAA-MM'. Agrège les interventions terminées du mois sur tous
        les sites du compte + l'abonnement mensuel récurrent.
        """
        from ..models import ProInvoice, Reservation

        try:
            year, month = (int(x) for x in periode.split("-"))
        except (ValueError, AttributeError):
            return {"error": "invalid_periode", "detail": "Format attendu : AAAA-MM"}

        start = timezone.datetime(year, month, 1, tzinfo=timezone.get_current_timezone())
        end = timezone.datetime(
            year + (month // 12), (month % 12) + 1, 1, tzinfo=timezone.get_current_timezone()
        )

        resas = Reservation.objects.filter(
            pro_site__pro_account=account,
            statut=Reservation.Status.DONE,
            prestation_terminee_at__gte=start,
            prestation_terminee_at__lt=end,
        ).select_related("pro_site")

        nb = resas.count()
        montant_interventions = Decimal(str(sum((r.montant or Decimal("0")) for r in resas)))
        abonnement = Decimal(str(account.abonnement_mensuel_fcfa or 0))
        comm_rate = Decimal(str(account.commission_rate or 10))
        commission_interventions_ht = (montant_interventions * comm_rate / Decimal("100")).quantize(Decimal("1"))
        # Mandat fiscal DGI : la TVA (18 %) porte EXCLUSIVEMENT sur les honoraires BABIFIX (commission + abonnement).
        montant_ht_service = commission_interventions_ht + abonnement
        montant_tva = (montant_ht_service * Decimal("0.18")).quantize(Decimal("1"))
        total = montant_interventions + abonnement + montant_tva

        # Détail par site
        detail = {}
        for r in resas:
            key = r.pro_site.nom if r.pro_site else "—"
            row = detail.setdefault(key, {"site": key, "interventions": 0, "montant": 0.0})
            row["interventions"] += 1
            row["montant"] += float(r.montant or 0)

        invoice, _created = ProInvoice.objects.update_or_create(
            pro_account=account,
            periode=periode,
            defaults={
                "nombre_interventions": nb,
                "montant_interventions_fcfa": montant_interventions,
                "abonnement_fcfa": abonnement,
                "montant_ht_fcfa": montant_ht_service,
                "tva_taux": Decimal("18.00"),
                "montant_tva_fcfa": montant_tva,
                "total_fcfa": total,
                "statut": ProInvoice.Statut.EMISE,
                "detail": list(detail.values()),
            },
        )
        return {
            "ok": True,
            "reference": invoice.reference,
            "periode": periode,
            "nombre_interventions": nb,
            "montant_interventions_fcfa": float(montant_interventions),
            "abonnement_fcfa": float(abonnement),
            "montant_ht_commission_fcfa": float(montant_ht_service),
            "montant_tva_fcfa": float(montant_tva),
            "total_fcfa": float(total),
            "detail": list(detail.values()),
        }
