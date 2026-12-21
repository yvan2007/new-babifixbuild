"""
B2B Service : BABIFIX Pro (syndics, entreprises, agences immobilières).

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

        init_solde = Decimal(str(extra.get("solde_prepaye_fcfa", 0) or 0))
        acc = ProAccount.objects.create(
            user=user,
            raison_sociale=raison_sociale.strip()[:200],
            formule=formule,
            commission_rate=cfg["commission"],
            sla_heures=cfg["sla_heures"],
            abonnement_mensuel_fcfa=Decimal(str(cfg["abonnement"])),
            mode_paiement=extra.get("mode_paiement", "prepaid") or "prepaid",
            credit_autorise=False,
            solde_prepaye_fcfa=init_solde,
            prepaid_cycle_initial_fcfa=init_solde,
            whatsapp_premium_channel=str(extra.get("whatsapp_premium_channel", "")).strip()[:120],
            contact_nom=str(extra.get("contact_nom", "")).strip()[:120],
            contact_telephone=str(extra.get("contact_telephone", "")).strip()[:30],
            contact_email=str(extra.get("contact_email", "")).strip()[:254],
        )
        from .digital_contract_service import ensure_contract, serialize_contract
        from ..models import DigitalContract

        contract = ensure_contract(
            DigitalContract.ContractType.B2B_CLIENT,
            pro_account=acc,
            notify=True,
        )
        return {
            "ok": True,
            "account": cls.serialize_account(acc),
            "contract": serialize_contract(contract),
            "contract_signing_token": contract.signing_token,
        }

    @classmethod
    def serialize_account(cls, acc) -> dict:
        solde_now = float(getattr(acc, "solde_prepaye_fcfa", 0) or 0)
        init_ref = float(getattr(acc, "prepaid_cycle_initial_fcfa", 0) or 0)
        consumed_pct = (
            round(max(0.0, min(100.0, ((init_ref - solde_now) / init_ref) * 100.0)), 1)
            if init_ref > 0
            else 0.0
        )
        from ..models import DigitalContract

        ctr = (
            DigitalContract.objects.filter(
                pro_account=acc,
                contract_type=DigitalContract.ContractType.B2B_CLIENT,
            )
            .order_by("-created_at")
            .first()
        )
        return {
            "id": acc.id,
            "raison_sociale": acc.raison_sociale,
            "formule": acc.formule,
            "formule_label": acc.get_formule_display(),
            "commission_rate": acc.commission_rate,
            "sla_heures": acc.sla_heures,
            "abonnement_mensuel_fcfa": float(acc.abonnement_mensuel_fcfa),
            "solde_prepaye_fcfa": solde_now,
            "prepaid_cycle_initial_fcfa": init_ref,
            "consumed_pct": consumed_pct,
            "threshold_80_alert_sent_at": (
                acc.threshold_80_alert_sent_at.isoformat()
                if getattr(acc, "threshold_80_alert_sent_at", None)
                else None
            ),
            "mode_paiement": getattr(acc, "mode_paiement", "prepaid") or "prepaid",
            "credit_autorise": False,
            "whatsapp_premium_channel": getattr(acc, "whatsapp_premium_channel", "") or "",
            "actif": acc.actif,
            "nb_sites": acc.sites.filter(actif=True).count(),
            "b2b_contract_signed": bool(ctr and ctr.status == DigitalContract.Status.SIGNED),
            "b2b_contract_reference": ctr.reference if ctr else "",
            "b2b_contract_signing_token": ctr.signing_token if (ctr and ctr.status == DigitalContract.Status.PENDING) else "",
        }

    @classmethod
    @transaction.atomic
    def topup_prepaid(
        cls,
        account,
        amount_fcfa,
        reference: str = "",
        description: str = "",
        require_contract_signed: bool = False,
    ) -> dict:
        """Credite le solde prepaye B2B (zero credit a 30/60 jours)."""
        from ..models import DigitalContract, ProPrepaidTransaction
        from .digital_contract_service import ensure_contract

        if require_contract_signed:
            ctr = ensure_contract(DigitalContract.ContractType.B2B_CLIENT, pro_account=account)
            if ctr.status != DigitalContract.Status.SIGNED:
                return {
                    "error": "b2b_contract_not_signed",
                    "detail": "Signez d'abord le contrat Pack Prepaye B2B par lien securise avant le premier paiement.",
                    "signing_token": ctr.signing_token,
                    "contract_reference": ctr.reference,
                }

        amt = Decimal(str(amount_fcfa or 0))
        if amt <= 0:
            return {"error": "invalid_amount", "detail": "Le montant de recharge doit etre positif."}
        account.solde_prepaye_fcfa = (account.solde_prepaye_fcfa or Decimal("0")) + amt
        account.prepaid_cycle_initial_fcfa = account.solde_prepaye_fcfa
        account.threshold_80_alert_sent_at = None
        account.credit_autorise = False
        account.save(update_fields=[
            "solde_prepaye_fcfa",
            "prepaid_cycle_initial_fcfa",
            "threshold_80_alert_sent_at",
            "credit_autorise",
        ])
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
            b2b_prepaid_debited=False,
        )
        return {
            "ok": True,
            "reservation_reference": resa.reference,
            "id": resa.id,
            "solde_prepaye_fcfa": float(account.solde_prepaye_fcfa or 0),
            "prepaid_debited_at_closing": True,
        }

    @classmethod
    @transaction.atomic
    def settle_intervention_at_closing(cls, reservation) -> dict:
        """Impute le montant B2B sur le solde prepaye uniquement a la cloture (QR + video) et declenche l'alerte 80 %."""
        from ..models import Notification, PlatformConfig, ProAccount, ProPrepaidTransaction
        from ..push_dispatch import _schedule
        from .sms_service import send_sms

        if not getattr(reservation, "pro_site_id", None):
            return {"ok": False, "reason": "not_b2b"}
        if getattr(reservation, "b2b_prepaid_debited", False):
            acc = reservation.pro_site.pro_account
            return {
                "ok": True,
                "already_debited": True,
                "solde_prepaye_fcfa": float(acc.solde_prepaye_fcfa or 0),
            }

        account = ProAccount.objects.select_for_update().get(pk=reservation.pro_site.pro_account_id)
        amt = Decimal(str(reservation.montant or 0))
        solde_before = Decimal(str(account.solde_prepaye_fcfa or 0))
        debited = Decimal("0")
        alert_80_triggered = False

        if amt > 0:
            account.solde_prepaye_fcfa = max(Decimal("0"), solde_before - amt)
            debited = min(solde_before, amt)
            account.save(update_fields=["solde_prepaye_fcfa"])
            ProPrepaidTransaction.objects.create(
                pro_account=account,
                tx_type=ProPrepaidTransaction.TxType.DEBIT,
                amount_fcfa=amt,
                reference=f"DEB-{reservation.reference}"[:60],
                description=f"Cloture B2B (QR + preuve) {reservation.pro_site.nom}",
                reservation=reservation,
            )

        reservation.b2b_prepaid_debited = True
        reservation.save(update_fields=["b2b_prepaid_debited"])

        squad_payouts = []
        if amt > 0 and getattr(reservation, "team_mode", "solo") == "escouade" and reservation.squad_members.filter(wallet_credited_at__isnull=True).exists():
            from .team_squad_service import distribute_squad_earnings

            comm_rate = Decimal(str(account.commission_rate or 10))
            comm_val = (amt * comm_rate / Decimal("100")).quantize(Decimal("1"))
            net_squad = max(Decimal("0"), amt - comm_val)
            squad_payouts = distribute_squad_earnings(
                reservation,
                net_squad,
                comm_val,
                tx_description_prefix="Mission B2B Escouade",
            )

        # Verification du seuil de consommation 80 %
        try:
            cfg = PlatformConfig.get_solo()
            threshold_pct = Decimal(str(getattr(cfg, "b2b_prepaid_alert_pct", 80) or 80))
        except Exception:
            threshold_pct = Decimal("80")

        base_cycle = Decimal(str(getattr(account, "prepaid_cycle_initial_fcfa", 0) or 0))
        if base_cycle <= 0:
            base_cycle = Decimal(str(account.abonnement_mensuel_fcfa or 0))
        if base_cycle > 0 and account.threshold_80_alert_sent_at is None:
            consumed_pct = ((base_cycle - account.solde_prepaye_fcfa) / base_cycle) * Decimal("100")
            if consumed_pct >= threshold_pct:
                account.threshold_80_alert_sent_at = timezone.now()
                account.save(update_fields=["threshold_80_alert_sent_at"])
                alert_80_triggered = True
                alert_msg = (
                    f"Votre pack prepaye B2B {account.raison_sociale} a atteint "
                    f"{int(round(float(consumed_pct)))}% de consommation "
                    f"(solde restant : {int(account.solde_prepaye_fcfa)} FCFA)."
                )
                Notification.objects.create(
                    title=f"Alerte pack B2B {int(threshold_pct)}% : {account.raison_sociale}",
                    body=alert_msg,
                    notif_type=Notification.NotifType.PAYMENT,
                    reference=reservation.reference,
                )
                if account.user_id:
                    Notification.objects.create(
                        user_id=account.user_id,
                        title="Pack prepaye B2B : seuil 80 % atteint",
                        body=alert_msg,
                        notif_type=Notification.NotifType.PAYMENT,
                        reference=reservation.reference,
                    )
                    _schedule(
                        [account.user_id],
                        "Pack B2B : 80 % consommes",
                        alert_msg,
                        {"type": "b2b.prepaid_threshold_80", "solde": float(account.solde_prepaye_fcfa)},
                    )
                if account.contact_telephone:
                    try:
                        send_sms(account.contact_telephone, f"BABIFIX Pro : {alert_msg}")
                    except Exception:
                        pass

        return {
            "ok": True,
            "debited_fcfa": float(debited),
            "solde_prepaye_fcfa": float(account.solde_prepaye_fcfa or 0),
            "threshold_80_alert": alert_80_triggered,
            "squad_payouts": squad_payouts,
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
        if not getattr(provider, "task_force_convention_signed_at", None):
            return {
                "error": "task_force_avenant_unsigned",
                "detail": "Cet artisan doit d'abord signer l'avenant numerique Task Force B2B.",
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
            key = r.pro_site.nom if r.pro_site else "-"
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
