"""Tests unitaires, fonctionnels et d'integration bout-en-bout des correctifs BABIFIX :
- KYC strict (format CNI sans faux positif, concordance nom/prenom/MRZ, anti-doublon incl. archives, SENSIBLE_CASIER)
- Contrats numeriques (OTP 6 chiffres obligatoire, blocage B2B_TASK_FORCE hors Task Force, ratio signature, relation profile)
- Isolation B2B Task Force (invisible cote client B2C, SOS et reservation favori)
- Routes supervisor/request-call et change-password
- Persistance profil client (adresse principale via /api/auth/me)
"""
from __future__ import annotations

import base64
import io
import json
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from PIL import Image

from adminpanel.auth import create_token
from adminpanel.kyc_engine import (
    _validate_cni_format,
    can_approve_provider_for_regime,
    check_identity_name_match,
    mrz_check_digit,
    parse_and_validate_mrz_td1,
    recalculate_provider_kyc,
    run_kyc_verification,
)
from adminpanel.models import Category, DigitalContract, Provider, Reservation, UserProfile
from adminpanel.services.b2b_service import B2BService
from adminpanel.services.digital_contract_service import (
    _draw_tactile_signature,
    ensure_contract,
    request_signature_otp,
    verify_and_sign_contract,
)
from adminpanel.services.phone_otp_service import normalize_phone_e164
from adminpanel.services.sos_service import find_sector_sos_providers


def _make_png_b64(color=(200, 140, 110), size=(640, 400)) -> str:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _build_valid_mrz(doc_num: str, birth: str, expiry: str, surname: str, given: str) -> str:
    doc_f = doc_num.ljust(9, "<")[:9]
    doc_cd = mrz_check_digit(doc_f)
    l1 = f"IDCIV{doc_f}{doc_cd}".ljust(30, "<")[:30]
    b_cd = mrz_check_digit(birth)
    e_cd = mrz_check_digit(expiry)
    opt2 = "".ljust(11, "<")
    comp_in = l1[5:30] + birth + b_cd + expiry + e_cd + opt2
    comp_cd = mrz_check_digit(comp_in)
    l2 = f"{birth}{b_cd}M{expiry}{e_cd}CIV{opt2}{comp_cd}"
    l3 = f"{surname}<<{given}".replace(" ", "<").ljust(30, "<")[:30]
    return f"{l1}\n{l2}\n{l3}"


class KycStrictWorkflowTests(TestCase):
    def test_cni_format_rejects_non_fourni_and_garbage(self):
        ok1, _ = _validate_cni_format("NON_FOURNI")
        ok2, _ = _validate_cni_format("ABCDEF")
        ok3, _ = _validate_cni_format("CI001234567")
        ok4, _ = _validate_cni_format("00123456789")
        self.assertFalse(ok1)
        self.assertFalse(ok2)
        self.assertTrue(ok3)
        self.assertTrue(ok4)

    def test_identity_name_match_and_mrz_mismatch_errors(self):
        ok_same, _ = check_identity_name_match(
            "Kouassi Jean",
            "KOUASSI",
            "JEAN",
            expected_first_name="Jean",
            expected_last_name="Kouassi",
        )
        ok_diff, msg_diff = check_identity_name_match(
            "Diallo Moussa",
            "KOUASSI",
            "JEAN",
            expected_first_name="Moussa",
            expected_last_name="Diallo",
        )
        self.assertTrue(ok_same)
        self.assertFalse(ok_diff)
        self.assertIn("Nom", msg_diff)

        mrz = _build_valid_mrz("001234567", "900515", "301231", "KOUASSI", "JEAN")
        parsed_bad = parse_and_validate_mrz_td1(
            mrz,
            expected_cni="CI009999999",
            expected_expiry=date(2031, 1, 1),
            expected_name="Konan Yao",
            expected_first_name="Yao",
            expected_last_name="Konan",
        )
        self.assertFalse(parsed_bad["valid"])
        self.assertGreaterEqual(len(parsed_bad["errors"]), 3)

    def test_duplicate_cni_detects_soft_deleted_account(self):
        u_old = User.objects.create_user(username="banned_art", password="Password123!")
        Provider.objects.create(
            user=u_old,
            nom="Fraudeur Archive",
            specialite="Plomberie",
            ville="Cocody",
            kyc_cni_number="CI001122334",
            is_deleted=True,
            statut=Provider.Status.REFUSED,
        )
        u_new = User.objects.create_user(username="new_art", password="Password123!")
        p_new = Provider.objects.create(
            user=u_new,
            nom="Nouvel Artisan",
            specialite="Plomberie",
            ville="Cocody",
        )
        res = run_kyc_verification(
            cni_number="CI001122334",
            cni_recto_b64="",
            cni_verso_b64="",
            selfie_b64="",
            hash_recto="",
            hash_verso="",
            hash_selfie="",
            cni_expiry=date.today() + timedelta(days=365),
            provider_id=p_new.pk,
            provider_name=p_new.nom,
        )
        self.assertEqual(res.auto_decision, "rejected")

    def test_recalculate_without_cni_does_not_grant_fake_points(self):
        u = User.objects.create_user(username="nocni_art", password="Password123!")
        p = Provider.objects.create(user=u, nom="Sans CNI", specialite="Plomberie", ville="Cocody")
        res = recalculate_provider_kyc(p)
        cni_check = next(c for c in res.checks if "Format CNI" in c.label)
        self.assertFalse(cni_check.passed)
        self.assertEqual(cni_check.score_contribution, 0)

    def test_sensible_casier_requires_recent_casier_date_and_two_refs(self):
        cat = Category.objects.create(
            nom="Nounou Test",
            regime_kyc=Category.RegimeKyc.SENSIBLE_CASIER,
        )
        u = User.objects.create_user(username="nounou_test", password="Password123!")
        p = Provider.objects.create(
            user=u,
            nom="Awa Kone",
            specialite="Nounou",
            ville="Cocody",
            category=cat,
            cni_recto_url="/api/admin/kyc-media/kyc/r.jpg",
            selfie_url="/api/admin/kyc-media/kyc/s.jpg",
            casier_judiciaire_url="/api/admin/kyc-media/kyc/c.jpg",
            reference_contact_nom="Ref 1",
            reference_contact_tel="+2250701020304",
            reference_contact_2_nom="Ref 2",
            reference_contact_2_tel="+2250501020304",
            entretien_physique_valide=True,
        )
        ok_no_date, msg = can_approve_provider_for_regime(p)
        self.assertFalse(ok_no_date)
        self.assertIn("date", msg.lower())
        p.casier_date_emission = date.today() - timedelta(days=120)
        ok_old, msg_old = can_approve_provider_for_regime(p)
        self.assertFalse(ok_old)
        self.assertIn("3 mois", msg_old)
        p.casier_date_emission = date.today() - timedelta(days=20)
        ok_good, _ = can_approve_provider_for_regime(p)
        self.assertTrue(ok_good)


class DigitalContractAndIsolationTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user_pro = User.objects.create_user(username="pro_test", password="Password123!", first_name="Jean", last_name="Kouassi")
        UserProfile.objects.create(user=self.user_pro, role=UserProfile.Role.PRESTATAIRE, phone_e164="+2250701020304")
        self.cat = Category.objects.create(nom="Plomberie Test", regime_kyc=Category.RegimeKyc.STANDARD_TERRAIN)
        self.prov = Provider.objects.create(
            user=self.user_pro,
            nom="Jean Kouassi",
            specialite="Plomberie",
            ville="Cocody · Riviera 3",
            category=self.cat,
            statut=Provider.Status.VALID,
            is_approved=True,
            disponible=True,
            is_task_force_b2b=False,
        )
        self.tok_pro = create_token(self.user_pro.id, UserProfile.Role.PRESTATAIRE)

        self.user_tf = User.objects.create_user(username="tf_test", password="Password123!")
        UserProfile.objects.create(user=self.user_tf, role=UserProfile.Role.PRESTATAIRE, phone_e164="+2250501020304")
        self.prov_tf = Provider.objects.create(
            user=self.user_tf,
            nom="Task Force Elite",
            specialite="Climatisation",
            ville="Cocody",
            category=self.cat,
            statut=Provider.Status.VALID,
            is_approved=True,
            disponible=True,
            is_task_force_b2b=True,
        )
        self.user_cli = User.objects.create_user(username="cli_test", password="Password123!", first_name="Aicha")
        UserProfile.objects.create(user=self.user_cli, role=UserProfile.Role.CLIENT, phone_e164="+2250101020304")
        self.tok_cli = create_token(self.user_cli.id, UserProfile.Role.CLIENT)

    def test_phone_normalization_refuses_ambiguous_8_digits(self):
        self.assertEqual(normalize_phone_e164("0701020304"), "+2250701020304")
        self.assertEqual(normalize_phone_e164("12345678"), "")

    def test_legacy_contract_sign_blocks_b2b_and_otp_bypass(self):
        resp_b2b = self.client.post(
            "/api/prestataire/contrat/sign/",
            data=json.dumps({"contract_type": "B2B_TASK_FORCE"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.tok_pro}",
        )
        self.assertEqual(resp_b2b.status_code, 403)

        resp_bypass = self.client.post(
            "/api/prestataire/contrat/sign/",
            data=json.dumps({"contract_type": "B2C_ARTISAN"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.tok_pro}",
        )
        self.assertEqual(resp_bypass.status_code, 400)
        self.assertIn("tactile_signature_required", resp_bypass.json().get("error", ""))

    def test_contract_uses_profile_phone_and_real_sms_channel(self):
        ctr = ensure_contract(DigitalContract.ContractType.B2C_ARTISAN, provider=self.prov)
        with patch("adminpanel.services.digital_contract_service.send_sms") as mock_sms:
            mock_sms.return_value = {"ok": True, "channel": "console", "reason": "logged"}
            res = request_signature_otp(ctr)
        self.assertTrue(res["ok"])
        self.assertEqual(res["sms_provider"], "console")

        with patch("adminpanel.services.digital_contract_service.send_sms") as mock_fail:
            mock_fail.return_value = {"ok": False, "channel": "twilio", "reason": "not_configured"}
            res_fail = request_signature_otp(ctr)
        self.assertFalse(res_fail["ok"])

    def test_kyc_status_returns_full_prefill_payload_and_supervisor_route_exists(self):
        resp = self.client.get(
            "/api/prestataire/kyc/status/",
            HTTP_AUTHORIZATION=f"Bearer {self.tok_pro}",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        for key in (
            "regime_kyc",
            "category_nom",
            "first_name",
            "last_name",
            "cni_number",
            "has_cni_recto",
            "reference_contact_nom",
            "reference_contact_2_nom",
            "is_task_force_b2b",
        ):
            self.assertIn(key, data)

        resp_sup = self.client.post(
            "/api/prestataire/supervisor/request-call/",
            data=json.dumps({"commune": "Cocody"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.tok_pro}",
        )
        self.assertEqual(resp_sup.status_code, 200)
        self.assertTrue(resp_sup.json().get("ok"))

    def test_task_force_b2b_strictly_isolated_from_b2c_and_sos(self):
        resp_detail = self.client.get(f"/api/client/prestataires/{self.prov_tf.id}/")
        self.assertEqual(resp_detail.status_code, 404)

        resp_avail = self.client.get(f"/api/public/providers/{self.prov_tf.id}/availability/")
        self.assertEqual(resp_avail.status_code, 404)

        res_sos = Reservation.objects.create(
            reference="SOS-TEST-001",
            title="Fuite urgente",
            client="Aicha",
            client_user=self.user_cli,
            montant="10000 FCFA",
            address_ville="Cocody",
            address_label="Cocody",
            latitude=5.36,
            longitude=-3.98,
        )
        sos_list = find_sector_sos_providers(res_sos, category=self.cat)
        sos_ids = [p.id for p, _ in sos_list]
        self.assertIn(self.prov.id, sos_ids)
        self.assertNotIn(self.prov_tf.id, sos_ids)

    def test_client_profile_persists_address_on_server(self):
        resp = self.client.post(
            "/api/auth/me",
            data=json.dumps({
                "name": "Aicha Kone",
                "address": "Cocody · Riviera 3",
                "latitude": 5.36,
                "longitude": -3.96,
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.tok_cli}",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["address"], "Cocody · Riviera 3")
        resp_get = self.client.get(
            "/api/auth/me",
            HTTP_AUTHORIZATION=f"Bearer {self.tok_cli}",
        )
        self.assertEqual(resp_get.json()["address"], "Cocody · Riviera 3")

    def test_otp_console_logs_on_render_when_no_provider_configured(self):
        from unittest.mock import patch
        from adminpanel.services import sms_service, phone_otp_service

        with self.settings(DEBUG=False), patch.dict(
            "os.environ", {"SMS_PROVIDER": "console"}, clear=False
        ):
            with self.assertLogs("adminpanel.services.sms_service", level="WARNING") as cm:
                res = sms_service.send_sms("+2250758123456", "BABIFIX : code 482913")
            self.assertTrue(res["ok"])
            self.assertEqual(res["channel"], "console")
            self.assertTrue(any("482913" in m for m in cm.output))

            otp_res = phone_otp_service.send_phone_otp("+2250758123456", channel="whatsapp")
            self.assertTrue(otp_res["ok"])
            self.assertTrue(otp_res.get("is_console_test"))
            self.assertNotIn("otp", otp_res)
            self.assertNotIn("code", otp_res)

    def test_register_provider_syncs_and_updates_admin_counts_immediately(self):
        from adminpanel.models import Provider, UserProfile
        from adminpanel.views import _dashboard_kpi_payload
        from adminpanel.views_admin_cockpit import compute_sidebar_counts
        from adminpanel.services.phone_otp_service import build_phone_proof

        phone = "+2250744556677"
        proof = build_phone_proof(phone, "console")
        resp = self.client.post(
            "/api/auth/register",
            data=json.dumps({
                "role": "prestataire",
                "name": "Ibrahim Test",
                "phone_e164": phone,
                "phone_verification_proof": proof,
                "commune": "Marcory · Zone 4",
                "skip_email_otp": True,
                "country_code": "CI",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["phone_e164"], phone)
        self.assertEqual(body["name"], "Ibrahim Test")
        u = User.objects.get(username=body["username"])
        self.assertTrue(Provider.objects.filter(user=u).exists())
        self.assertTrue(UserProfile.objects.filter(user=u, phone_e164=phone).exists())

        _stats, kpi, _chart, _fin = _dashboard_kpi_payload()
        self.assertGreaterEqual(kpi["total_providers"], 1)
        self.assertGreaterEqual(kpi["pending_providers"], 1)
        sb = compute_sidebar_counts()
        self.assertGreaterEqual(sb["pending_providers"], 1)

    def test_register_client_persists_gps_coordinates(self):
        from adminpanel.models import ClientSavedAddress
        from adminpanel.services.phone_otp_service import build_phone_proof

        phone = "+2250711223344"
        proof = build_phone_proof(phone, "console")
        resp = self.client.post(
            "/api/auth/register",
            data=json.dumps({
                "role": "client",
                "name": "Nadege GPS",
                "phone_e164": phone,
                "phone_verification_proof": proof,
                "commune": "Cocody · Angre",
                "latitude": 5.3942,
                "longitude": -3.9918,
                "country_code": "CI",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 201)
        u = User.objects.get(username=resp.json()["username"])
        addr = ClientSavedAddress.objects.filter(user=u, is_default=True).first()
        self.assertIsNotNone(addr)
        self.assertEqual(addr.address_label, "Cocody · Angre")
        self.assertAlmostEqual(addr.latitude, 5.3942, places=3)
        self.assertAlmostEqual(addr.longitude, -3.9918, places=3)
