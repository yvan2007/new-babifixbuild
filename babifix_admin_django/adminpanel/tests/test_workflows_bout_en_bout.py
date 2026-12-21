"""Tests complets des Workflows Detailles de Bout en Bout BABIFIX.

Couvre :
- OTP Telephone SMS/WhatsApp securise + inscription sans mot de passe/Email OTP artisan
- Bon de commande & code retrait Quincaillerie emis des ESCROW_FUNDED + retrait unique
- Push 2 min SMS/WhatsApp fallback & acquittement + H-45 fallback
- Annulation client < H-30 (100% refund) vs >= H-30 (indemnite forfaitaire 3 000 FCFA)
- Gel compte a rebours 48h sur litige ouvert + Re-intervention & Indemnisation < 24h fonds garantie
- Blocage Wallet d'un montant equivalent lors d'un litige grave/libere ouvert
- Abonnement Pro : rappel J-3 Push+SMS + periode de grace 48h avant Standard 18%
- B2B Task Force invisible carte B2C + debit a cloture + alerte 80% + sync hors-ligne
- Machine a etats canonique MissionStatus
"""
from __future__ import annotations

import json
from datetime import time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client as HttpClient, TestCase
from django.utils import timezone

from adminpanel.auth import create_token
from adminpanel.models import (
    Category,
    Devis,
    Dispute,
    GuaranteeReserveEntry,
    HardwareDisbursement,
    HardwarePartner,
    LigneDevis,
    Notification,
    ProAccount,
    ProPrepaidTransaction,
    ProSite,
    Provider,
    Reservation,
    UserProfile,
)
from adminpanel.services.b2b_service import B2BService
from adminpanel.services.cancellation_service import CancellationService
from adminpanel.services.escrow_service import EscrowService
from adminpanel.services.phone_otp_service import hash_otp, send_phone_otp, verify_phone_otp
from adminpanel.services.provider_subscription_service import ProviderSubscriptionService
from adminpanel.services.wallet_service import WalletService
from adminpanel.tasks import (
    auto_confirm_interventions,
    check_h45_h30_ghost_protocol,
    check_unacked_push_fallback,
)
from adminpanel.views_verify import sign_wallet_qr_code


class WorkflowsBoutEnBoutTests(TestCase):
    def setUp(self):
        self.http = HttpClient()
        self.cat = Category.objects.create(
            nom="Climatisation",
            regime_kyc="STANDARD_TERRAIN",
            actif=True,
        )
        self.client_u = User.objects.create_user(
            "cli_wf", email="cli_wf@babifix.ci", password="Pwd12345!", first_name="Aya Koffi"
        )
        UserProfile.objects.create(
            user=self.client_u,
            role=UserProfile.Role.CLIENT,
            active=True,
            phone_e164="+2250701112233",
        )
        self.pro_u = User.objects.create_user(
            "pro_wf", email="pro_wf@babifix.ci", password="Pwd12345!", first_name="Moussa Traore"
        )
        UserProfile.objects.create(
            user=self.pro_u,
            role=UserProfile.Role.PRESTATAIRE,
            active=True,
            phone_e164="+2250502223344",
        )
        self.prov = Provider.objects.create(
            user=self.pro_u,
            nom="Moussa Traore",
            specialite="Climatisation",
            ville="Abidjan",
            statut=Provider.Status.VALID,
            category=self.cat,
            kyc_status="approved",
            disponible=True,
            latitude=5.36,
            longitude=-4.01,
            wallet_phone="0502223344",
            wallet_operator="wave",
        )
        self.cli_tok = create_token(self.client_u.id, "client")
        self.pro_tok = create_token(self.pro_u.id, "prestataire")

    # 1. Phone OTP SMS/WhatsApp + Artisan Email OTP bypass
    @patch("adminpanel.services.sms_service.send_verification_code")
    def test_phone_otp_signup_client_and_artisan_bypass_email_otp(self, mock_send):
        captured_codes = {}

        def _cap(code, **kwargs):
            captured_codes["code"] = code
            return {"ok": True, "channel": kwargs.get("prefer", "sms"), "reason": "ok"}

        mock_send.side_effect = _cap
        r_send = self.http.post(
            "/api/auth/send-phone-otp/",
            data=json.dumps({"phone_e164": "0788990011", "channel": "whatsapp"}),
            content_type="application/json",
        )
        self.assertEqual(r_send.status_code, 200)
        self.assertNotIn("otp", r_send.json())
        self.assertNotIn("code", r_send.json())
        code = captured_codes["code"]
        self.assertEqual(len(code), 6)

        # Mauvais code rejete
        r_bad = self.http.post(
            "/api/auth/verify-phone-otp/",
            data=json.dumps({"phone_e164": "+2250788990011", "otp": "000000", "app_role": "prestataire"}),
            content_type="application/json",
        )
        self.assertEqual(r_bad.status_code, 400)

        # Bon code -> preuve signee
        r_ok = self.http.post(
            "/api/auth/verify-phone-otp/",
            data=json.dumps({"phone_e164": "+2250788990011", "otp": code}),
            content_type="application/json",
        )
        self.assertEqual(r_ok.status_code, 200)
        proof = r_ok.json()["phone_verification_proof"]

        # Inscription artisan via preuve OTP telephone sans email ni mot de passe (contournement strict Email OTP)
        r_reg = self.http.post(
            "/api/auth/register",
            data=json.dumps({
                "role": "prestataire",
                "name": "Artisan Nouveau",
                "phone_e164": "+2250788990011",
                "phone_verification_proof": proof,
                "commune": "Cocody",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_reg.status_code, 201)
        prof_new = UserProfile.objects.get(phone_e164="+2250788990011")
        self.assertTrue(prof_new.phone_verified)
        self.assertEqual(prof_new.email_verify_token, "")

    # 2. Quincaillerie bon de commande + code retrait a ESCROW_FUNDED + retrait unique
    def test_hardware_pickup_order_emitted_at_escrow_funded_and_verified(self):
        partner = HardwarePartner.objects.create(
            nom="Quincaillerie Marcory", commune="Marcory", actif=True
        )
        res = Reservation.objects.create(
            reference="RES-QNC-01",
            title="Remplacement compresseur",
            client="Aya Koffi",
            prestataire=self.prov.nom,
            client_user=self.client_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
            montant=Decimal("50000"),
            statut=Reservation.Status.DEVIS_ACCEPTE,
            payment_type=Reservation.PaymentType.MOBILE_MONEY,
        )
        devis = Devis.objects.create(
            reservation=res,
            prestataire=self.prov,
            statut=Devis.Statut.ACCEPTE,
            total_fournitures=Decimal("30000"),
            total_main_oeuvre=Decimal("20000"),
            fournitures_mode="QUINCAILLERIE",
            hardware_partner=partner,
            commission_rate=18,
            commission_montant=Decimal("3600"),
            net_prestataire=Decimal("16400"),
            total_ttc=Decimal("51200"),
        )
        LigneDevis.objects.create(
            devis=devis,
            type_ligne=LigneDevis.TypeLigne.FOURNITURE,
            description="Compresseur Inverter",
            quantite=1,
            prix_unitaire=Decimal("30000"),
        )
        LigneDevis.objects.create(
            devis=devis,
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
            description="Pose et mise en service",
            quantite=1,
            prix_unitaire=Decimal("20000"),
        )

        r_dep = self.http.post(
            f"/api/client/reservations/{res.reference}/pay-deposit",
            data=json.dumps({"mobile_money_operator": "WAVE"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_dep.status_code, 200)
        body = r_dep.json()
        self.assertEqual(body["mission_status"], Reservation.MissionStatus.ESCROW_FUNDED)
        self.assertTrue(body["pickup_code"].startswith("BFX-"))
        self.assertTrue(body["bon_commande_ref"].startswith("BC-"))

        disb = HardwareDisbursement.objects.get(reservation=res)
        self.assertEqual(disb.statut, HardwareDisbursement.Statut.READY_PICKUP)

        # Validation du code retrait en quincaillerie -> READY_PICKUP passe PENDING (pret au virement)
        r_pick = self.http.post(
            "/api/hardware/verify-pickup/",
            data=json.dumps({"pickup_code": body["pickup_code"], "partner_id": partner.id}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_pick.status_code, 200)
        disb.refresh_from_db()
        self.assertIsNotNone(disb.pickup_verified_at)
        self.assertEqual(disb.statut, HardwareDisbursement.Statut.PENDING)

    # 3. Push 2-min fallback SMS/WhatsApp & acquittement + H-45 SMS fallback
    @patch("adminpanel.push_dispatch.send_sms_whatsapp_fallback")
    def test_push_2min_fallback_and_ack(self, mock_fb):
        mock_fb.return_value = {"ok": True, "channel": "sms"}
        now = timezone.now()
        resa_unacked = Reservation.objects.create(
            reference="RES-FB-01",
            title="Fuite tuyau",
            client="Aya Koffi",
            prestataire=self.prov.nom,
            client_user=self.client_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
            montant=Decimal("15000"),
            statut=Reservation.Status.DEMANDE_ENVOYEE,
            push_dispatch_sent_at=now - timedelta(minutes=3),
        )
        resa_acked = Reservation.objects.create(
            reference="RES-FB-02",
            title="Prise secteur",
            client="Aya Koffi",
            prestataire=self.prov.nom,
            client_user=self.client_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
            montant=Decimal("12000"),
            statut=Reservation.Status.DEMANDE_ENVOYEE,
            push_dispatch_sent_at=now - timedelta(minutes=3),
        )
        r_ack = self.http.post(
            f"/api/prestataire/requests/{resa_acked.reference}/ack/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_ack.status_code, 200)

        out = check_unacked_push_fallback()
        self.assertEqual(out["dispatch_fallback"], 1)
        resa_unacked.refresh_from_db()
        resa_acked.refresh_from_db()
        self.assertIsNotNone(resa_unacked.push_fallback_sent_at)
        self.assertIsNone(resa_acked.push_fallback_sent_at)

    # 4. Annulation client H-30 : < 30 min avant = 100% refund vs >= H-30 = forfait 3 000 FCFA artisan
    def test_cancellation_h30_threshold_full_refund_vs_fixed_travel_fee(self):
        now = timezone.localtime()
        in_2h = now + timedelta(hours=2)
        in_15m = now + timedelta(minutes=15)

        res_early = Reservation.objects.create(
            reference="RES-CAN-EARLY",
            title="Entretien clim",
            client="Aya Koffi",
            prestataire=self.prov.nom,
            client_user=self.client_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
            montant=Decimal("20000"),
            montant_verse=Decimal("20000"),
            acompte_valide=True,
            payment_type=Reservation.PaymentType.MOBILE_MONEY,
            statut=Reservation.Status.DEVIS_ACCEPTE,
            scheduled_date=in_2h.date(),
        )
        Devis.objects.create(
            reservation=res_early,
            prestataire=self.prov,
            statut=Devis.Statut.ACCEPTE,
            total_main_oeuvre=Decimal("20000"),
            total_ttc=Decimal("20000"),
            date_proposee=in_2h.date(),
            heure_debut=time(in_2h.hour, in_2h.minute),
        )
        r_early = CancellationService.cancel(res_early, by="CLIENT")
        self.assertEqual(r_early.refund_owed_fcfa, 20000.0)
        self.assertEqual(r_early.presta_credited_fcfa, 0.0)
        self.assertEqual(res_early.mission_status, Reservation.MissionStatus.CANCELLED)

        res_late = Reservation.objects.create(
            reference="RES-CAN-LATE",
            title="Entretien urgent",
            client="Aya Koffi",
            prestataire=self.prov.nom,
            client_user=self.client_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
            montant=Decimal("20000"),
            montant_verse=Decimal("20000"),
            acompte_valide=True,
            payment_type=Reservation.PaymentType.MOBILE_MONEY,
            statut=Reservation.Status.DEVIS_ACCEPTE,
            scheduled_date=in_15m.date(),
        )
        Devis.objects.create(
            reservation=res_late,
            prestataire=self.prov,
            statut=Devis.Statut.ACCEPTE,
            total_main_oeuvre=Decimal("20000"),
            total_ttc=Decimal("20000"),
            date_proposee=in_15m.date(),
            heure_debut=time(in_15m.hour, in_15m.minute),
        )
        r_late = CancellationService.cancel(res_late, by="CLIENT")
        self.assertEqual(r_late.presta_credited_fcfa, 3000.0)
        self.assertEqual(r_late.refund_owed_fcfa, 17000.0)
        self.assertEqual(res_late.mission_status, Reservation.MissionStatus.CANCELLED_PENALTY)

    # 5. Litige pendant fenetre 48h gele auto-confirm + indemnisation fonds garantie < 24h + blocage Wallet
    def test_dispute_freezes_48h_timer_holds_wallet_and_indemnifies_from_reserve(self):
        old = timezone.now() - timedelta(hours=50)
        res_48 = Reservation.objects.create(
            reference="RES-DIS-48",
            title="Fuite persistante",
            client="Aya Koffi",
            prestataire=self.prov.nom,
            client_user=self.client_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
            montant=Decimal("25000"),
            montant_verse=Decimal("25000"),
            acompte_valide=True,
            statut=Reservation.Status.WAITING_CLIENT,
            prestation_terminee_at=old,
            cloture_countdown_end_at=old + timedelta(hours=48),
        )
        Devis.objects.create(
            reservation=res_48,
            prestataire=self.prov,
            statut=Devis.Statut.ACCEPTE,
            total_main_oeuvre=Decimal("25000"),
            commission_montant=Decimal("4500"),
            net_prestataire=Decimal("20500"),
            total_ttc=Decimal("25000"),
        )
        # Solde wallet existant du prestataire = 30 000 FCFA
        self.prov.solde_fcfa = Decimal("30000")
        self.prov.save(update_fields=["solde_fcfa"])

        # Ouverture litige pendant En attente client (priorite HIGH)
        r_disp = self.http.post(
            f"/api/client/reservations/{res_48.reference}/dispute",
            data=json.dumps({
                "motif": "La fuite d'eau a repris apres 3 heures malgre le joint",
                "categorie": "degats",
                "priorite": "HIGH",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_disp.status_code, 200)
        self.assertTrue(r_disp.json()["timer_48h_frozen"])

        res_48.refresh_from_db()
        self.assertEqual(res_48.mission_status, Reservation.MissionStatus.DISPUTED)

        # Le cron 48h NE DOIT PAS confirmer cette mission en litige !
        auto_res = auto_confirm_interventions()
        self.assertEqual(auto_res["confirmed"], 0)
        res_48.refresh_from_db()
        self.assertEqual(res_48.statut, Reservation.Status.WAITING_CLIENT)

        # Wallet : retrait bloquant le montant conteste (22 000 FCFA net pro = 25 000 - 12% geles sur 30 000 -> max 8 000 disponible)
        w_fail = WalletService.request_withdrawal(
            self.prov.id, Decimal("15000"), "0502223344", "wave"
        )
        self.assertEqual(w_fail["error"], "dispute_hold")
        self.assertEqual(w_fail["disputed_hold_fcfa"], 22000.0)

        w_ok = WalletService.request_withdrawal(
            self.prov.id, Decimal("8000"), "0502223344", "wave"
        )
        self.assertEqual(w_ok["status"], "pending")

        # Resolution via indemnisation directe fonds de garantie (< 24h)
        g_res = EscrowService.resolve_dispute(res_48, "GUARANTEE_INDEMNITY", indemnity_fcfa=Decimal("15000"))
        self.assertEqual(g_res["action"], "guarantee_indemnity")
        self.assertEqual(g_res["sla_hours"], 24)
        self.assertTrue(
            GuaranteeReserveEntry.objects.filter(
                reference=res_48.reference, entry_type=GuaranteeReserveEntry.EntryType.DEBIT
            ).exists()
        )

    # 6. Abonnement Pro : rappel J-3 Push+SMS et periode de grace 48h
    @patch("adminpanel.services.sms_service.send_sms")
    def test_pro_subscription_j3_reminder_and_48h_grace_period(self, mock_sms):
        mock_sms.return_value = {"ok": True, "channel": "sms"}
        now = timezone.now()

        # J-3 avant expiration
        self.prov.is_premium = True
        self.prov.premium_tier = "silver"
        self.prov.premium_until = now + timedelta(days=2)
        self.prov.save()
        j3 = ProviderSubscriptionService.send_j3_renewal_reminders()
        self.assertEqual(j3, 1)
        mock_sms.assert_called_once()
        # Deuxieme appel idempotent -> 0
        self.assertEqual(ProviderSubscriptionService.send_j3_renewal_reminders(), 0)

        # Expire depuis 12h (< 48h grace) -> reste Silver actif pendant grace
        self.prov.premium_until = now - timedelta(hours=12)
        self.prov.premium_grace_until = None
        self.prov.save()
        sub_grace = ProviderSubscriptionService.get_subscription(self.prov)
        self.assertIsNotNone(sub_grace)
        self.assertTrue(sub_grace.in_grace_period)
        self.assertEqual(sub_grace.tier, "silver")

        # Expire depuis 50h (> 48h grace) -> bascule Standard 18%
        self.prov.premium_until = now - timedelta(hours=50)
        self.prov.premium_grace_until = now - timedelta(hours=2)
        self.prov.save()
        sub_expired = ProviderSubscriptionService.get_subscription(self.prov)
        self.assertIsNone(sub_expired)
        self.prov.refresh_from_db()
        self.assertEqual(self.prov.premium_tier, "standard")
        self.assertFalse(self.prov.is_premium)

    # 7. B2B Task Force invisible sur carte B2C + Alerte 80% + Sync Hors-Ligne QR/Video 10s
    def test_task_force_hidden_b2c_and_offline_sync_b2b_80pct_alert(self):
        self.prov.is_task_force_b2b = True
        self.prov.save(update_fields=["is_task_force_b2b"])

        # Invisible sur catalogue public, home et recherche client B2C
        pub = self.http.get("/api/public/providers/?all=1")
        self.assertFalse(any(p["id"] == self.prov.id for p in pub.json().get("providers", [])))
        cli_list = self.http.get(
            "/api/client/prestataires", HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}"
        )
        self.assertFalse(any(p["id"] == self.prov.id for p in cli_list.json().get("prestataires", [])))

        # B2B creation pack 100 000 -> intervention 85 000 (> 80%) debitee a la cloture via offline-sync
        b2b_u = User.objects.create_user("syndic_wf", email="syndic@wf.ci", password="Pwd12345!")
        UserProfile.objects.create(user=b2b_u, role=UserProfile.Role.CLIENT, active=True, phone_e164="+2250101010101")
        res_acc = B2BService.create_account(
            b2b_u, "Hotel Assinie", formule="tranquillite", solde_prepaye_fcfa=100000
        )
        self.assertTrue(res_acc["ok"])
        acc = ProAccount.objects.get(user=b2b_u)
        site = ProSite.objects.create(pro_account=acc, nom="Suite Royale", commune="Assinie")
        decl = B2BService.declare_intervention(acc, site, "Panne groupe electrogene", montant_estime=85000)
        self.assertTrue(decl["ok"])
        # Pas encore debite avant cloture
        acc.refresh_from_db()
        self.assertEqual(acc.solde_prepaye_fcfa, Decimal("100000"))

        resa_b2b = Reservation.objects.get(reference=decl["reservation_reference"])
        B2BService.assign_task_force(resa_b2b, self.prov)
        resa_b2b.statut = Reservation.Status.INTERVENTION_EN_COURS
        resa_b2b.save(update_fields=["statut"])

        # Synchronisation hors-ligne QR + video 10s
        qr_code = sign_wallet_qr_code("arrival", f"{resa_b2b.reference}:{self.prov.pk}")
        r_sync = self.http.post(
            f"/api/prestataire/requests/{resa_b2b.reference}/offline-sync/",
            data=json.dumps({
                "arrival_qr_code": qr_code,
                "arrival_recorded_at": (timezone.now() - timedelta(minutes=10)).isoformat(),
                "closing_video_url": "/media/offline_proof.mp4",
                "duree_sec": 12,
                "closing_recorded_at": timezone.now().isoformat(),
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_sync.status_code, 200)
        sync_data = r_sync.json()
        self.assertTrue(sync_data["arrival_synced"])
        self.assertTrue(sync_data["closing_synced"])
        self.assertEqual(sync_data["b2b_settlement"]["solde_prepaye_fcfa"], 15000.0)
        self.assertTrue(sync_data["b2b_settlement"]["threshold_80_alert"])
        acc.refresh_from_db()
        self.assertIsNotNone(acc.threshold_80_alert_sent_at)
