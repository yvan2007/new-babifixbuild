"""Tests de non-regression : KPIs prestataire, calculs financiers, parrainage, fidelite et observabilite."""
from decimal import Decimal
import json

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone

from adminpanel.auth import create_token
from adminpanel.models import Devis, LigneDevis, Payment, Provider, Reservation, UserProfile
from adminpanel.services.escrow_service import EscrowService
from adminpanel.services.observability_service import compute_fingerprint
from adminpanel.services.provider_subscription_service import ProviderSubscriptionService
from adminpanel.services.referral_service import ReferralService


class FinancesKpiCashAndObsFixesTests(TestCase):
    def setUp(self):
        self.http = Client()
        self.cli = User.objects.create_user(
            username="cli_fin", email="cli_fin@babifix.ci", password="Password123!"
        )
        UserProfile.objects.create(user=self.cli, role=UserProfile.Role.CLIENT)
        self.pro_user = User.objects.create_user(
            username="pro_fin", email="pro_fin@babifix.ci", password="Password123!"
        )
        UserProfile.objects.create(user=self.pro_user, role=UserProfile.Role.PRESTATAIRE)
        self.prov = Provider.objects.create(
            user=self.pro_user,
            nom="Kouassi Artisan",
            specialite="Plomberie",
            ville="Abidjan",
            statut=Provider.Status.VALID,
            is_approved=True,
            disponible=True,
            solde_fcfa=Decimal("12500"),
        )
        self.cli_tok = create_token(self.cli.id, "client")
        self.pro_tok = create_token(self.pro_user.id, "prestataire")

    def _auth(self, tok):
        return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}

    def test_prestataire_me_and_earnings_exclude_premium_and_caution_and_keep_cash_pending_active(self):
        # 1. Mission payee 22 400 net (28 000 brut - 5 600 comm)
        res_done = Reservation.objects.create(
            reference="RES-FIN-01",
            title="Reparation fuite",
            client="Client A",
            client_user=self.cli,
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_user,
            montant=Decimal("28000"),
            commission=Decimal("5600"),
            statut=Reservation.Status.DONE,
            payment_type=Reservation.PaymentType.MOBILE_MONEY,
            solde_valide=True,
        )
        Payment.objects.create(
            reference="GPAY-FIN-01",
            client="Client A",
            prestataire=self.prov.nom,
            montant="28000",
            commission="5600",
            etat=Payment.State.COMPLETE,
            reservation=res_done,
        )
        # 2. Paiement abonnement PREMIUM et CAUTION ne doivent PAS gonfler les gains
        Payment.objects.create(
            reference="PREMIUM-FIN-01",
            client=self.prov.nom,
            prestataire=self.prov.nom,
            montant="7500",
            commission="0",
            etat=Payment.State.COMPLETE,
        )
        Payment.objects.create(
            reference="CAUTION-RES-FIN-01",
            client="Client A",
            prestataire=self.prov.nom,
            montant="5500",
            commission="0",
            etat=Payment.State.COMPLETE,
            reservation=res_done,
        )
        # 3. Mission especes Terminee mais reception cash non encore confirmee -> doit rester active !
        Reservation.objects.create(
            reference="RES-CASH-WAIT",
            title="Depannage lavabo",
            client="Client A",
            client_user=self.cli,
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_user,
            montant=Decimal("10000"),
            statut=Reservation.Status.DONE,
            payment_type=Reservation.PaymentType.ESPECES,
            cash_flow_status=Reservation.CashFlowStatus.PENDING_PRESTATAIRE,
            solde_valide=False,
        )

        r_me = self.http.get("/api/prestataire/me", **self._auth(self.pro_tok))
        self.assertEqual(r_me.status_code, 200)
        stats = r_me.json()["stats"]
        self.assertEqual(stats["chiffre_paiements"], 22400)
        self.assertEqual(stats["gains_total_fcfa"], 22400)
        self.assertEqual(stats["solde_wallet_fcfa"], 12500)
        self.assertEqual(stats["reservations_total"], 2)
        self.assertEqual(stats["reservations_actives"], 1)
        self.assertEqual(stats["prestations_terminees"], 1)
        self.assertEqual(stats["taux_completion"], 50)

        r_earn = self.http.get("/api/prestataire/earnings?period=month", **self._auth(self.pro_tok))
        self.assertEqual(r_earn.status_code, 200)
        body = r_earn.json()
        self.assertEqual(body["summary"]["net"], 22400)
        self.assertEqual(body["summary"]["count"], 1)
        self.assertEqual(len(body["chart"]), 6)
        self.assertEqual(body["transactions"][0]["service"], "Reparation fuite")
        self.assertTrue(body["transactions"][0]["date"])

    def test_cash_loyalty_discount_absorbed_by_babifix_and_provider_net_intact(self):
        prof = UserProfile.objects.get(user=self.cli)
        prof.fidelite_credit_fcfa = Decimal("500")
        prof.save(update_fields=["fidelite_credit_fcfa"])

        res = Reservation.objects.create(
            reference="RES-CASH-FID",
            title="Pose robinet",
            client="Client A",
            client_user=self.cli,
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_user,
            montant=Decimal("0"),
            statut=Reservation.Status.DEVIS_ENVOYE,
            payment_type=Reservation.PaymentType.ESPECES,
        )
        devis = Devis.objects.create(
            reservation=res,
            prestataire=self.prov,
            diagnostic="Remplacement",
            statut=Devis.Statut.ENVOYE,
            commission_rate=18,
            remise=Decimal("0"),
        )
        LigneDevis.objects.create(
            devis=devis,
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
            description="Main d oeuvre",
            quantite=1,
            prix_unitaire=Decimal("10000"),
        )
        devis.save()

        r = self.http.post(
            f"/api/client/reservations/{res.reference}/devis/accept",
            data=json.dumps({}),
            content_type="application/json",
            **self._auth(self.cli_tok),
        )
        self.assertEqual(r.status_code, 200, r.content)
        res.refresh_from_db()
        self.assertEqual(res.remise_fidelite, Decimal("500"))
        # 10 000 MO + 600 (6% frais garantie client) - 500 remise fidelite = 10 100
        self.assertEqual(res.montant, Decimal("10100"))
        self.assertEqual(res.commission, Decimal("1800"))

        q = EscrowService.quote(res)
        # Client paie 1800 - 500 = 1300 en ligne ; presta recoit toujours 8800 net (88%) en cash
        self.assertEqual(q.amount_due, Decimal("1300"))
        self.assertEqual(q.net_prestataire, Decimal("8800"))
        self.assertEqual(q.cash_remainder, Decimal("8800"))

    def test_referral_pays_only_after_first_completed_booking_not_signup(self):
        ref_code = ReferralService.create_referral_code(self.pro_user).referral_code
        filleul = User.objects.create_user(
            username="filleul_cli", email="filleul@babifix.ci", password="Password123!"
        )
        UserProfile.objects.create(user=filleul, role=UserProfile.Role.CLIENT)

        solde_before = self.prov.solde_fcfa
        res_apply = ReferralService.apply_referral_code(ref_code, filleul)
        self.assertTrue(res_apply.success)

        # Anti-fraude : aucun paiement retirable a l'inscription
        self.prov.refresh_from_db()
        self.assertEqual(self.prov.solde_fcfa, solde_before)

        # Commande < 20 000 FCFA refusee pour le bonus
        small_res = Reservation.objects.create(
            reference="RES-REF-SMALL",
            title="Petit depannage",
            client="Filleul",
            client_user=filleul,
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_user,
            montant=Decimal("12000"),
            statut=Reservation.Status.DONE,
            prestation_terminee_at=timezone.now(),
        )
        self.assertFalse(ReferralService.validate_first_booking_reward(filleul, reservation=small_res))

        # Validation uniquement sur commande >= 20 000 FCFA -> bons NON retirables (jamais solde_fcfa)
        big_res = Reservation.objects.create(
            reference="RES-REF-20K",
            title="Intervention clim",
            client="Filleul",
            client_user=filleul,
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_user,
            montant=Decimal("22000"),
            statut=Reservation.Status.DONE,
            prestation_terminee_at=timezone.now(),
        )
        paid = ReferralService.validate_first_booking_reward(filleul, reservation=big_res)
        self.assertTrue(paid)
        self.prov.refresh_from_db()
        # solde_fcfa retirable reste strictement inchange ; bon non retirable credite
        self.assertEqual(self.prov.solde_fcfa, solde_before)
        self.assertEqual(self.prov.bonus_reduction_fcfa, Decimal("2000"))
        filleul_prof = UserProfile.objects.get(user=filleul)
        self.assertEqual(filleul_prof.fidelite_credit_fcfa, Decimal("1000"))

        # Idempotent : un 2e appel ne recredite pas
        self.assertFalse(ReferralService.validate_first_booking_reward(filleul, reservation=big_res))

    def test_premium_calculator_supports_simulated_ca_and_comparison_schema(self):
        r = self.http.get("/api/prestataire/premium/calculator/?ca=300000", **self._auth(self.pro_tok))
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["simulated_gmv"], 300000)
        self.assertIn("comparison", data)
        self.assertIn("silver", data["comparison"])
        self.assertIn("gold", data["comparison"])
        # Silver : 5% de 300 000 = 15 000 - 7 500 = +7 500 net
        self.assertEqual(data["comparison"]["silver"]["net_gain_vs_standard"], 7500)
        # Gold : 10% de 300 000 = 30 000 - 15 000 = +15 000 net
        self.assertEqual(data["comparison"]["gold"]["net_gain_vs_standard"], 15000)

    def test_slow_observability_fingerprint_deduplicates_across_durations(self):
        fp1 = compute_fingerprint("backend", "slow", "/api/prestataire/me", 200, "", "Latence elevee (1200 ms >= 800 ms)")
        fp2 = compute_fingerprint("backend", "slow", "/api/prestataire/me", 200, "", "Latence elevee (4850 ms >= 800 ms)")
        self.assertEqual(fp1, fp2)
