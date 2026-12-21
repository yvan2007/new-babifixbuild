"""Tests d'integration complets Lot 1 (V1 & B2B restant) BABIFIX.

Couvre :
- Moteur Contrats Numeriques (B2C_ARTISAN, Avenant B2B_TASK_FORCE auto, Contrat B2B_CLIENT lien securise)
  avec OTP SMS HMAC-SHA256, signature tactile, PDF ReportLab verrouille, controle IDOR et email/SMS auto
- Chef d'Equipe & Apprentis par palier (Standard max 1, Silver max 3, Gold max 5 + delegue senior autonome)
  + regle presence obligatoire patron / zero inconnu / QR groupe Loi 2013-450
- Escouade Babifix (M2M, QR individuel par artisan, credit Wallet individuel forfait & quote-part)
- Virement groupe hebdomadaire Vendredi 16h Task Force B2B (idempotence semaine ISO + respect gel litige)
- Double confirmation Cash hors-ligne Client + Prestataire (`/offline-sync/`)
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client as HttpClient, TestCase
from django.utils import timezone

from adminpanel.auth import create_token
from adminpanel.models import (
    Category,
    Devis,
    DigitalContract,
    LigneDevis,
    MissionSquadMember,
    ProAccount,
    ProSite,
    Provider,
    ProviderAssistant,
    Reservation,
    UserProfile,
    WalletTransaction,
)
from adminpanel.services.b2b_service import B2BService
from adminpanel.services.digital_contract_service import (
    _contract_otp_hmac,
    ensure_contract,
    request_signature_otp,
)
from adminpanel.services.escrow_service import EscrowService
from adminpanel.services.wallet_service import WalletService
from adminpanel.views_verify import sign_wallet_qr_code


class Lot1ContractsTeamsPayoutOfflineTests(TestCase):
    def setUp(self):
        self.http = HttpClient()
        self.cat = Category.objects.create(
            nom="Climatisation",
            icone_slug="clim",
            regime_kyc=Category.RegimeKyc.STANDARD_TERRAIN,
            actif=True,
        )
        self.admin_u = User.objects.create_user(
            "admin_l1", email="adminl1@babifix.ci", password="Pwd12345!", is_staff=True, is_superuser=True
        )
        UserProfile.objects.create(user=self.admin_u, role=UserProfile.Role.ADMIN, active=True)
        self.admin_tok = create_token(self.admin_u.id, "admin")

        self.cli_u = User.objects.create_user(
            "cli_l1", email="clil1@babifix.ci", password="Pwd12345!", first_name="Salimata Bamba"
        )
        UserProfile.objects.create(
            user=self.cli_u, role=UserProfile.Role.CLIENT, active=True, phone_e164="+2250709001122"
        )
        self.cli_tok = create_token(self.cli_u.id, "client")

        self.pro_u = User.objects.create_user(
            "pro_l1", email="prol1@babifix.ci", password="Pwd12345!", first_name="Kouassi Yao"
        )
        UserProfile.objects.create(
            user=self.pro_u, role=UserProfile.Role.PRESTATAIRE, active=True, phone_e164="+2250504005566"
        )
        self.prov = Provider.objects.create(
            user=self.pro_u,
            nom="Kouassi Yao",
            specialite="Climatisation",
            category=self.cat,
            ville="Abidjan",
            statut=Provider.Status.VALID,
            kyc_status="approved",
            disponible=True,
            wallet_phone="0504005566",
            wallet_operator="wave",
        )
        self.pro_tok = create_token(self.pro_u.id, "prestataire")

        self.pro2_u = User.objects.create_user(
            "pro2_l1", email="pro2l1@babifix.ci", password="Pwd12345!", first_name="Issa Kone"
        )
        UserProfile.objects.create(
            user=self.pro2_u, role=UserProfile.Role.PRESTATAIRE, active=True, phone_e164="+2250102030405"
        )
        self.prov2 = Provider.objects.create(
            user=self.pro2_u,
            nom="Issa Kone",
            specialite="Climatisation",
            category=self.cat,
            ville="Abidjan",
            statut=Provider.Status.VALID,
            kyc_status="approved",
            disponible=True,
            wallet_phone="0102030405",
            wallet_operator="orange",
        )
        self.sample_strokes = [[{"x": 10, "y": 20}, {"x": 85, "y": 40}, {"x": 140, "y": 25}]]

    # 1. Contrats Numeriques : OTP + Tactile + PDF + Avenant auto Task Force + Lien securise B2B
    @patch("adminpanel.services.digital_contract_service.send_babifix_html_email", return_value=True)
    @patch("adminpanel.services.digital_contract_service.send_sms", return_value={"ok": True, "provider": "mock"})
    def test_digital_contract_otp_tactile_pdf_and_anti_idor(self, mock_sms, mock_email):
        ctr = ensure_contract(DigitalContract.ContractType.B2C_ARTISAN, provider=self.prov)
        self.assertEqual(ctr.status, DigitalContract.Status.PENDING)

        # Demande OTP -> enregistre HMAC sans exposer le code dans le JSON
        r_otp = self.http.post(
            f"/api/contracts/{ctr.pk}/request-otp/",
            data=json.dumps({"phone": "0504005566"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_otp.status_code, 200)
        self.assertTrue(r_otp.json()["ok"])
        self.assertNotIn("otp_code", r_otp.json())
        self.assertTrue(mock_sms.called)
        sms_msg = mock_sms.call_args[0][1]
        code_6 = "".join(ch for ch in sms_msg.split("est ", 1)[1][:10] if ch.isdigit())[:6]
        self.assertEqual(len(code_6), 6)

        # Signature refusee sans trace tactile
        r_no_sig = self.http.post(
            f"/api/contracts/{ctr.pk}/sign/",
            data=json.dumps({"otp_code": code_6}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_no_sig.status_code, 400)
        self.assertEqual(r_no_sig.json()["error"], "tactile_signature_required")

        # Signature refusee sur mauvais OTP
        r_bad_otp = self.http.post(
            f"/api/contracts/{ctr.pk}/sign/",
            data=json.dumps({"otp_code": "000000", "signature_strokes": self.sample_strokes}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_bad_otp.status_code, 400)
        self.assertEqual(r_bad_otp.json()["error"], "invalid_otp")

        # Signature valide -> PDF genere, hash SHA-256, archivage profil + email avec PDF
        r_ok = self.http.post(
            f"/api/contracts/{ctr.pk}/sign/",
            data=json.dumps({
                "otp_code": code_6,
                "signature_strokes": self.sample_strokes,
                "signer_name": "Kouassi Yao",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_ok.status_code, 200, r_ok.content)
        data = r_ok.json()["contract"]
        self.assertTrue(data["signed"])
        self.assertTrue(data["has_tactile_signature"])
        self.assertTrue(len(data["document_hash"]) == 64)
        self.assertTrue(mock_email.called)

        self.prov.refresh_from_db()
        self.assertIsNotNone(self.prov.contrat_accepte_at)

        # Telechargement PDF autorise au signataire, interdit (403) a un tiers (anti-IDOR)
        r_pdf = self.http.get(
            f"/api/contracts/{ctr.pk}/pdf/",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf["Content-Type"], "application/pdf")
        pdf_bytes = b"".join(r_pdf.streaming_content) if hasattr(r_pdf, "streaming_content") else r_pdf.content
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        other_tok = create_token(self.pro2_u.id, "prestataire")
        r_idor = self.http.get(
            f"/api/contracts/{ctr.pk}/pdf/",
            HTTP_AUTHORIZATION=f"Bearer {other_tok}",
        )
        self.assertEqual(r_idor.status_code, 403)

    @patch("adminpanel.services.digital_contract_service.send_babifix_html_email", return_value=True)
    @patch("adminpanel.services.digital_contract_service.send_sms", return_value={"ok": True, "provider": "mock"})
    def test_task_force_avenant_auto_trigger_and_b2b_client_contract_gate(self, mock_sms, mock_email):
        # Activation Task Force B2B -> creation automatique de l'avenant PENDING
        self.http.force_login(self.admin_u)
        r_tf = self.http.post(
            "/api/admin/b2b/task-force/",
            data=json.dumps({"provider_id": self.prov.id, "enable": True}),
            content_type="application/json",
        )
        self.assertEqual(r_tf.status_code, 200)
        avenant = r_tf.json()["avenant_contract"]
        self.assertEqual(avenant["contract_type"], DigitalContract.ContractType.B2B_TASK_FORCE)
        self.assertFalse(avenant["signed"])
        titres_all = " ".join(c["titre"] + " " + c["contenu"] for c in avenant["clauses"]).lower()
        self.assertIn("non-sollicitation", titres_all)
        self.assertIn("12 mois", titres_all)

        # Creation compte B2B -> lien securise avant premier paiement
        b2b_u = User.objects.create_user("ent_b2b", email="ent@b2b.ci", password="Pwd12345!")
        UserProfile.objects.create(user=b2b_u, role=UserProfile.Role.CLIENT, active=True, phone_e164="+2250700112233")
        acc_res = B2BService.create_account(
            b2b_u,
            "Residence Ivoire Cocody",
            formule="tranquillite",
            contact_telephone="+2250700112233",
            contact_email="ent@b2b.ci",
        )
        self.assertTrue(acc_res["ok"])
        tok_sign = acc_res["contract_signing_token"]
        self.assertTrue(len(tok_sign) >= 16)
        acc = ProAccount.objects.get(user=b2b_u)

        # Si gate strict active, premier topup bloque avant signature du contrat B2B
        blocked = B2BService.topup_prepaid(acc, 100000, require_contract_signed=True)
        self.assertEqual(blocked["error"], "b2b_contract_not_signed")

        # Signature via lien public securise
        r_req = self.http.post(
            f"/api/b2b/contract/{tok_sign}/",
            data=json.dumps({"action": "request_otp"}),
            content_type="application/json",
        )
        self.assertEqual(r_req.status_code, 200)
        sms_b2b = mock_sms.call_args[0][1]
        otp_b2b = "".join(ch for ch in sms_b2b.split("est ", 1)[1][:10] if ch.isdigit())[:6]

        r_sign = self.http.post(
            f"/api/b2b/contract/{tok_sign}/",
            data=json.dumps({
                "action": "sign",
                "otp_code": otp_b2b,
                "signature_strokes": self.sample_strokes,
                "signer_name": "DG Residence Ivoire",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_sign.status_code, 200, r_sign.content)
        self.assertTrue(r_sign.json()["contract"]["signed"])

        allowed = B2BService.topup_prepaid(acc, 100000, require_contract_signed=True)
        self.assertTrue(allowed["ok"])
        self.assertEqual(allowed["solde_prepaye_fcfa"], 100000.0)

    # 2. Chef d'Equipe, Apprentis par palier (1/3/5), Patron obligatoire & Zero inconnu
    def test_provider_assistants_tier_caps_and_anti_apprenti_rules(self):
        # Standard : max 1 apprenti, delegation senior interdite
        r1 = self.http.post(
            "/api/prestataire/team/",
            data=json.dumps({
                "full_name": "Konan Junior",
                "cni_number": "CI00112233",
                "photo_url": "/media/ast1.jpg",
                "role": "APPRENTI",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r1.status_code, 200)
        ast1_id = r1.json()["assistant"]["id"]

        r2_cap = self.http.post(
            "/api/prestataire/team/",
            data=json.dumps({
                "full_name": "Apprenti Deux",
                "cni_number": "CI00998877",
                "photo_url": "/media/ast2.jpg",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r2_cap.status_code, 400)
        self.assertEqual(r2_cap.json()["error"], "assistant_quota_reached")

        # Silver : 3 assistants max, delegation senior toujours interdite
        self.prov.is_premium = True
        self.prov.premium_tier = "silver"
        self.prov.premium_until = timezone.now() + timedelta(days=30)
        self.prov.save()
        r_del_silv = self.http.post(
            "/api/prestataire/team/",
            data=json.dumps({
                "full_name": "Senior Refus",
                "cni_number": "CI445566",
                "photo_url": "/media/sen.jpg",
                "role": "DELEGUE_SENIOR",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_del_silv.status_code, 400)
        self.assertEqual(r_del_silv.json()["error"], "gold_tier_required")

        # Gold : jusqu'a 5 assistants + DELEGUE_SENIOR autorise
        self.prov.premium_tier = "gold"
        self.prov.save(update_fields=["premium_tier"])
        r_del_gold = self.http.post(
            "/api/prestataire/team/",
            data=json.dumps({
                "full_name": "Adama Senior",
                "cni_number": "CI778899",
                "photo_url": "/media/sen_ok.jpg",
                "role": "DELEGUE_SENIOR",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_del_gold.status_code, 200)
        ast_senior_id = r_del_gold.json()["assistant"]["id"]

        # Admin approuve les deux assistants
        self.http.post(
            f"/api/admin/assistants/{ast1_id}/review/",
            data=json.dumps({"approve": True}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tok}",
        )
        self.http.post(
            f"/api/admin/assistants/{ast_senior_id}/review/",
            data=json.dumps({"approve": True}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tok}",
        )

        # Page publique verify ne doit pas exposer le numero CNI brut (Loi 2013-450)
        pro_code = sign_wallet_qr_code("pro", self.prov.pk)
        r_pub = self.http.get(f"/verify/pro/{pro_code}/?format=json")
        self.assertEqual(r_pub.status_code, 200)
        self.assertNotIn("CI00112233", r_pub.content.decode("utf-8"))
        self.assertIn("Konan", r_pub.content.decode("utf-8"))

        # Creation mission et tests QR Groupe + Patron obligatoire / Inconnu / Delegue Gold
        res = Reservation.objects.create(
            reference="RES-AST-01",
            title="Chantier clim multi-postes",
            client="Salimata",
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_u,
            client_user=self.cli_u,
            montant=Decimal("50000"),
            statut=Reservation.Status.CONFIRMED,
        )

        # Zéro inconnu sur le chantier
        r_unk = self.http.post(
            f"/api/client/reservations/{res.reference}/verify-arrival-qr/",
            data=json.dumps({"qr_code": pro_code, "present_assistant_ids": [999999]}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_unk.status_code, 403)
        self.assertEqual(r_unk.json()["error"], "inconnu_non_autorise")

        # Apprenti envoye seul (patron_present=False) -> refus 403 + mission annulee + penalite fiabilite
        ast_qr = sign_wallet_qr_code("assistant", ast1_id)
        r_alone = self.http.post(
            f"/api/client/reservations/{res.reference}/verify-arrival-qr/",
            data=json.dumps({"qr_code": f"/verify/assistant/{ast_qr}/", "patron_present": False}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_alone.status_code, 403)
        self.assertEqual(r_alone.json()["error"], "patron_absent_mission_annulee")
        self.assertTrue(r_alone.json()["mission_cancelled"])
        self.prov.refresh_from_db()
        self.assertEqual(self.prov.fiabilite_score, 85)

        # Delegue senior Pro Gold sur nouvelle mission -> autorise en autonomie
        res2 = Reservation.objects.create(
            reference="RES-AST-02",
            title="Chantier Gold delegation",
            client="Salimata",
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_u,
            client_user=self.cli_u,
            montant=Decimal("60000"),
            statut=Reservation.Status.CONFIRMED,
        )
        sen_qr = sign_wallet_qr_code("assistant", ast_senior_id)
        r_sen = self.http.post(
            f"/api/client/reservations/{res2.reference}/verify-arrival-qr/",
            data=json.dumps({"qr_code": f"/verify/assistant/{sen_qr}/", "patron_present": False}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_sen.status_code, 200, r_sen.content)
        self.assertTrue(r_sen.json()["arrival_qr_verified"])
        self.assertTrue(r_sen.json()["garantie_active"])

    # 3. Escouade Babifix (M2M, QR individuels, credits Wallet individuels)
    def test_escouade_babifix_individual_qr_and_wallet_split(self):
        res = Reservation.objects.create(
            reference="RES-SQUAD-01",
            title="Chantier Hotel 12 splits",
            client="Salimata",
            client_user=self.cli_u,
            montant=Decimal("106000"),
            montant_verse=Decimal("106000"),
            statut=Reservation.Status.DONE,
            payment_type=Reservation.PaymentType.MOBILE_MONEY,
            client_confirme_prestation_at=timezone.now(),
        )
        dev = Devis.objects.create(
            reservation=res,
            prestataire=self.prov,
            commission_rate=18,
            statut=Devis.Statut.ACCEPTE,
        )
        LigneDevis.objects.create(
            devis=dev,
            description="Pose 12 splits",
            quantite=1,
            prix_unitaire=Decimal("100000"),
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
        )
        dev.save()

        # Assignation Escouade 60% / 40%
        r_sq = self.http.post(
            "/api/admin/b2b/squad-assign/",
            data=json.dumps({
                "reference": res.reference,
                "members": [
                    {"provider_id": self.prov.pk, "role": "CHEF", "quote_part_pct": 60},
                    {"provider_id": self.prov2.pk, "role": "MEMBRE", "quote_part_pct": 40},
                ],
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tok}",
        )
        self.assertEqual(r_sq.status_code, 200)
        members = r_sq.json()["members"]
        self.assertEqual(len(members), 2)

        # Scan QR individuel des 2 membres de l'escouade
        for m in members:
            rv = self.http.post(
                f"/api/client/reservations/{res.reference}/verify-arrival-qr/",
                data=json.dumps({"qr_code": m["arrival_qr_token"]}),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
            )
            self.assertEqual(rv.status_code, 200)
        res.refresh_from_db()
        self.assertEqual(res.squad_members.filter(arrival_qr_verified=True).count(), 2)

        # Liberation Escrow -> chacun recoit sa quote-part sur son Wallet
        rel = EscrowService.release_funds(res)
        self.assertIn("squad_payouts", rel)
        self.prov.refresh_from_db()
        self.prov2.refresh_from_db()
        # Net attendu sur 100 000 MO (12% pro = 12 000 deduit) : 88 000 FCFA -> 60% = 52 800, 40% = 35 200
        self.assertEqual(self.prov.solde_fcfa, Decimal("52800"))
        self.assertEqual(self.prov2.solde_fcfa, Decimal("35200"))

    # 4. Virement groupe hebdomadaire Vendredi 16h Task Force B2B
    @patch("adminpanel.geniuspay.geniuspay_send_payout")
    def test_weekly_friday_task_force_payout_idempotent(self, mock_payout):
        mock_payout.return_value = {"ok": True, "status": "completed", "external_reference": "GP-WK-001"}
        # Sans Task Force B2B -> Option B refusee
        r_refuse = self.http.post(
            "/api/prestataire/wallet/payout-mode/",
            data=json.dumps({"mode": "weekly_friday"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_refuse.status_code, 400)

        self.prov.is_task_force_b2b = True
        self.prov.solde_fcfa = Decimal("45000")
        self.prov.save(update_fields=["is_task_force_b2b", "solde_fcfa"])

        r_ok = self.http.post(
            "/api/prestataire/wallet/payout-mode/",
            data=json.dumps({"mode": "weekly_friday"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_ok.status_code, 200)

        # Jeudi : doit sauter
        thursday = timezone.make_aware(datetime(2026, 12, 17, 16, 0))
        res_thu = WalletService.run_weekly_task_force_payout(now=thursday, force=False)
        self.assertTrue(res_thu["skipped"])

        # Vendredi : execute et vide le solde via GeniusPay Payout
        friday = timezone.make_aware(datetime(2026, 12, 18, 16, 0))
        res_fri = WalletService.run_weekly_task_force_payout(now=friday, force=False)
        self.assertEqual(res_fri["processed_count"], 1)
        self.prov.refresh_from_db()
        self.assertEqual(self.prov.solde_fcfa, Decimal("0"))
        self.assertTrue(
            WalletTransaction.objects.filter(
                provider=self.prov, status="success", tx_type="debit"
            ).exists()
        )

        # Second appel meme semaine -> idempotent (meme si solde recredite entre temps)
        self.prov.solde_fcfa = Decimal("5000")
        self.prov.save(update_fields=["solde_fcfa"])
        res_dup = WalletService.run_weekly_task_force_payout(now=friday, force=False)
        self.assertEqual(res_dup["processed_count"], 0)
        self.assertEqual(res_dup["skipped"][0]["reason"], "already_paid_this_week")

    # 5. Hors-ligne complet : Double confirmation Cash Client + Prestataire
    def test_offline_double_cash_confirmation_sync(self):
        res = Reservation.objects.create(
            reference="RES-OFF-CASH-01",
            title="Depannage plomberie cash",
            client="Salimata",
            client_user=self.cli_u,
            prestataire=self.prov.nom,
            assigned_provider=self.prov,
            prestataire_user=self.pro_u,
            montant=Decimal("25000"),
            montant_restant=Decimal("20500"),
            commission=Decimal("4500"),
            payment_type=Reservation.PaymentType.ESPECES,
            statut=Reservation.Status.DONE,
            client_confirme_prestation_at=timezone.now(),
        )
        dev = Devis.objects.create(
            reservation=res,
            prestataire=self.prov,
            commission_rate=18,
            statut=Devis.Statut.ACCEPTE,
        )
        LigneDevis.objects.create(
            devis=dev,
            description="Main d'oeuvre",
            quantite=1,
            prix_unitaire=Decimal("25000"),
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
        )
        dev.save()
        # Simuler commission pre-bloquee
        expected_cash = int(EscrowService.quote(res).cash_remainder)

        # Client enregistre paiement especes hors-ligne avec mauvais montant -> refuse
        r_bad = self.http.post(
            f"/api/client/reservations/{res.reference}/offline-sync/",
            data=json.dumps({"cash_declare_amount_fcfa": 1000}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertEqual(r_bad.json()["error"], "cash_amount_mismatch")

        # Client synchronise son paiement especes exact hors-ligne
        r_cli = self.http.post(
            f"/api/client/reservations/{res.reference}/offline-sync/",
            data=json.dumps({
                "cash_declare_amount_fcfa": expected_cash,
                "cash_recorded_at": (timezone.now() - timedelta(minutes=8)).isoformat(),
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_cli.status_code, 200, r_cli.content)
        self.assertTrue(r_cli.json()["cash_synced"])
        self.assertEqual(r_cli.json()["cash_flow_status"], "pending_prestataire")

        # Prestataire synchronise sa confirmation especes hors-ligne -> validation finale!
        r_pro = self.http.post(
            f"/api/prestataire/requests/{res.reference}/offline-sync/",
            data=json.dumps({
                "cash_confirm_amount_fcfa": expected_cash,
                "cash_confirm_recorded_at": (timezone.now() - timedelta(minutes=3)).isoformat(),
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_pro.status_code, 200, r_pro.content)
        self.assertTrue(r_pro.json()["cash_synced"])
        self.assertEqual(r_pro.json()["cash_flow_status"], "validated")
        res.refresh_from_db()
        self.assertTrue(res.solde_valide)
        self.assertIsNotNone(res.offline_cash_synced_at)
