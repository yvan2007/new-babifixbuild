"""Tests de non-regression Lot 2 :
- Filtrage chat anti-contournement (URLs, domaines, telephones, emails)
- Floutage GPS 300-500m + rayon strict 20-25km + capture besoin differe
- Double validation especes a montant exact verrouille
- Protocole Anti-Apprenti (QR arrivee + annulation garantie)
- Preuve cloture 10s video/photo + compte a rebours 48h
- Filet anti-abandon H-45 / H-30 (Artisan fantome + reassignation)
- Systeme B2B circuit ferme (Pack Tranquillite, zero credit 30/60j, TVA 18% commission, Task Force, Quincailleries)
"""
from datetime import date, time, timedelta
from decimal import Decimal
import json
import math

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone

from adminpanel.auth import create_token
from adminpanel.models import (
    Category,
    DeferredDemand,
    Devis,
    HardwareDisbursement,
    HardwarePartner,
    LigneDevis,
    Notification,
    PlatformConfig,
    ProAccount,
    ProPrepaidTransaction,
    Provider,
    Reservation,
    UserProfile,
)
from adminpanel.services.b2b_service import B2BService
from adminpanel.tasks import check_h45_h30_ghost_protocol
from adminpanel.text_utils import mask_contacts
from adminpanel.views_verify import sign_wallet_qr_code


def _haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


class Lot2TerrainAndB2BTests(TestCase):
    def setUp(self):
        self.http = Client()
        self.cat = Category.objects.create(
            nom="Climatisation",
            icone_slug="clim",
            regime_kyc=Category.RegimeKyc.STANDARD_TERRAIN,
        )
        self.cli_u = User.objects.create_user("cli_l2", email="clil2@babifix.ci", password="Pwd12345!")
        UserProfile.objects.create(user=self.cli_u, role=UserProfile.Role.CLIENT, active=True)
        self.cli_tok = create_token(self.cli_u.id, "client")

        self.pro_u = User.objects.create_user("pro_l2", email="prol2@babifix.ci", password="Pwd12345!")
        UserProfile.objects.create(user=self.pro_u, role=UserProfile.Role.PRESTATAIRE, active=True)
        self.prov = Provider.objects.create(
            user=self.pro_u,
            nom="Bamba Froid",
            specialite="Climatisation",
            category=self.cat,
            ville="Abidjan",
            statut=Provider.Status.VALID,
            disponible=True,
            latitude=5.3600,
            longitude=-3.9870,
            fiabilite_score=95,
        )
        self.pro_tok = create_token(self.pro_u.id, "prestataire")

        self.admin_u = User.objects.create_user(
            "admin_l2", email="adminl2@babifix.ci", password="Pwd12345!", is_staff=True, is_superuser=True
        )
        UserProfile.objects.create(user=self.admin_u, role=UserProfile.Role.ADMIN, active=True)

    # 1. Filtrage chat URL / domaines / telephones
    def test_mask_contacts_blocks_links_emails_phones_and_preserves_prices(self):
        raw = (
            "Appelez au 07 01 02 03 04 ou +2250504030201 ou mail test@gmail.com, "
            "lien https://wa.me/2250701020304 ou mon-site.ci ; devis 25 000 FCFA ok."
        )
        masked = mask_contacts(raw)
        self.assertNotIn("07 01 02 03 04", masked)
        self.assertNotIn("2250504030201", masked)
        self.assertNotIn("test@gmail.com", masked)
        self.assertNotIn("https://wa.me", masked)
        self.assertNotIn("mon-site.ci", masked)
        self.assertIn("[lien bloque]", masked)
        self.assertIn("25 000 FCFA", masked)

    # 2. Floutage GPS 300-500m + rayon strict 25 km + capture differee
    def test_gps_blurred_300_500m_and_strict_25km_deferred_demand(self):
        # Cocody client (a ~1 km de self.prov)
        r_near = self.http.get(
            "/api/client/prestataires?lat=5.355&lon=-3.990&radius_km=60",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_near.status_code, 200)
        d_near = r_near.json()
        self.assertEqual(d_near["max_radius_km"], 25)
        self.assertLessEqual(d_near["radius_used"], 25)
        self.assertFalse(d_near["out_of_zone"])
        it = d_near["items"][0]
        self.assertTrue(it["coords_blurred"])
        dist_m = _haversine_m(self.prov.latitude, self.prov.longitude, it["latitude"], it["longitude"])
        self.assertGreaterEqual(dist_m, 290.0)
        self.assertLessEqual(dist_m, 510.0)

        # Public detail aussi floute
        r_det = self.http.get(
            f"/api/client/prestataires/{self.prov.id}/",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_det.status_code, 200)
        det = r_det.json()
        det_m = _haversine_m(self.prov.latitude, self.prov.longitude, det["latitude"], det["longitude"])
        self.assertGreaterEqual(det_m, 290.0)
        self.assertLessEqual(det_m, 510.0)

        # Bassam/Yamoussoukro client > 25 km -> hors zone + deferred capture
        r_far = self.http.get(
            "/api/public/providers/?lat=6.8276&lon=-5.2893",
        )
        self.assertEqual(r_far.status_code, 200)
        d_far = r_far.json()
        self.assertEqual(d_far["providers"], [])
        self.assertTrue(d_far["out_of_zone"])
        self.assertTrue(d_far["deferred_capture"])

        # Enregistrement du besoin differe
        r_def = self.http.post(
            "/api/client/deferred-demands/",
            data=json.dumps({
                "ville": "Yamoussoukro",
                "commune": "220 Logements",
                "latitude": 6.8276,
                "longitude": -5.2893,
                "description": "Entretien 3 splits",
                "contact_phone": "+2250700001122",
                "category_id": self.cat.id,
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_def.status_code, 201)
        self.assertEqual(DeferredDemand.objects.filter(ville="Yamoussoukro").count(), 1)

    # 3. Cash exact verrouille (refus negociation a la baisse)
    def test_cash_double_verification_rejects_underpayment(self):
        resa = Reservation.objects.create(
            reference="RES-CASH-LOCK",
            title="Depannage clim",
            client="cli_l2",
            prestataire=self.prov.nom,
            montant=Decimal("20000"),
            statut=Reservation.Status.DONE,
            payment_type=Reservation.PaymentType.ESPECES,
            acompte_valide=True,
            client_confirme_prestation_at=timezone.now(),
            client_user=self.cli_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
        )
        devis = Devis.objects.create(
            reservation=resa,
            prestataire=self.prov,
            commission_rate=18,
            statut=Devis.Statut.ACCEPTE,
        )
        LigneDevis.objects.create(
            devis=devis,
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
            description="Main d oeuvre",
            quantite=1,
            prix_unitaire=Decimal("20000"),
        )
        devis.save()

        # Sans montant -> refuse
        r_missing = self.http.post(
            f"/api/client/reservations/{resa.reference}/cash-declare",
            data="{}",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_missing.status_code, 400)
        self.assertEqual(r_missing.json()["error"], "amount_fcfa_required")

        # Negociation a la baisse (15000 au lieu de ~17600) -> refuse
        r_low = self.http.post(
            f"/api/client/reservations/{resa.reference}/cash-declare",
            data=json.dumps({"amount_fcfa": 15000}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_low.status_code, 400)
        self.assertEqual(r_low.json()["error"], "cash_amount_mismatch")
        expected = r_low.json()["expected_cash_fcfa"]

        # Montant exact -> OK client puis OK prestataire
        r_ok_cli = self.http.post(
            f"/api/client/reservations/{resa.reference}/cash-declare",
            data=json.dumps({"amount_fcfa": expected}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_ok_cli.status_code, 200)

        r_ok_pro = self.http.post(
            f"/api/prestataire/requests/{resa.reference}/cash-confirm",
            data=json.dumps({"amount_fcfa": expected}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_ok_pro.status_code, 200)
        resa.refresh_from_db()
        self.assertEqual(resa.cash_flow_status, Reservation.CashFlowStatus.VALIDATED)
        self.assertEqual(int(resa.cash_client_declared_amount), expected)
        self.assertEqual(int(resa.cash_prestataire_confirmed_amount), expected)

    # 4. Protocole Anti-Apprenti QR Arrivee
    def test_arrival_qr_verification_anti_apprenti(self):
        resa = Reservation.objects.create(
            reference="RES-QR-ARR",
            title="Installation clim",
            client="cli_l2",
            prestataire=self.prov.nom,
            montant=Decimal("25000"),
            statut=Reservation.Status.CONFIRMED,
            client_user=self.cli_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
        )
        r_get = self.http.get(
            f"/api/prestataire/requests/{resa.reference}/arrival-qr/",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_get.status_code, 200)
        qr_data = r_get.json()
        self.assertTrue(qr_data["pro_card_code"])

        # Mauvais QR (apprenti) -> 403 + garantie desactivee
        fake_code = sign_wallet_qr_code("pro", self.prov.id + 999)
        r_bad = self.http.post(
            f"/api/client/reservations/{resa.reference}/verify-arrival-qr/",
            data=json.dumps({"code": fake_code}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_bad.status_code, 403)
        self.assertFalse(r_bad.json()["garantie_active"])

        # Bon QR -> 200 + garantie activee
        r_ok = self.http.post(
            f"/api/client/reservations/{resa.reference}/verify-arrival-qr/",
            data=json.dumps({"url": qr_data["verify_url"]}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_tok}",
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(r_ok.json()["arrival_qr_verified"])
        self.assertTrue(r_ok.json()["garantie_active"])

    # 5. Preuve cloture 10s + compte a rebours 48h
    def test_terminer_requires_10s_video_or_photo_and_sets_48h_countdown(self):
        PlatformConfig.objects.update_or_create(pk=1, defaults={"escrow_auto_confirm_hours": 48})
        resa = Reservation.objects.create(
            reference="RES-TERM-10S",
            title="Reparation fuite",
            client="cli_l2",
            prestataire=self.prov.nom,
            montant=Decimal("15000"),
            statut=Reservation.Status.IN_PROGRESS,
            acompte_valide=True,
            client_user=self.cli_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
        )
        # Sans preuve -> 400
        r_no = self.http.post(
            f"/api/prestataire/requests/{resa.reference}/terminer",
            data="{}",
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_no.status_code, 400)
        self.assertEqual(r_no.json()["error"], "preuve_cloture_requise")

        # Video trop courte (< 10s) -> 400
        r_short = self.http.post(
            f"/api/prestataire/requests/{resa.reference}/terminer",
            data=json.dumps({"preuve_video_url": "/media/uploads/proof.mp4", "duree_sec": 4}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_short.status_code, 400)
        self.assertEqual(r_short.json()["error"], "video_trop_courte")

        # Video >= 10s -> 200 + countdown 48h
        r_ok = self.http.post(
            f"/api/prestataire/requests/{resa.reference}/terminer",
            data=json.dumps({"preuve_video_url": "/media/uploads/proof10.mp4", "duree_sec": 12}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.pro_tok}",
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.json()["countdown_hours"], 48)
        resa.refresh_from_db()
        self.assertIsNotNone(resa.cloture_countdown_end_at)
        self.assertEqual(resa.preuve_video_cloture_duree_sec, 12)

    # 6. Filet anti-abandon H-45 / H-30
    def test_h45_notification_and_h30_ghost_reassignment(self):
        # Artisan de secours a 2 km
        bk_u = User.objects.create_user("pro_bk", email="bk@babifix.ci", password="Pwd12345!")
        UserProfile.objects.create(user=bk_u, role=UserProfile.Role.PRESTATAIRE, active=True)
        bk = Provider.objects.create(
            user=bk_u,
            nom="Secours Froid",
            specialite="Climatisation",
            category=self.cat,
            ville="Abidjan",
            statut=Provider.Status.VALID,
            disponible=True,
            latitude=5.3620,
            longitude=-3.9850,
        )
        now = timezone.now()
        target_h45 = now + timedelta(minutes=40)  # entre H-45 et H-30
        resa = Reservation.objects.create(
            reference="RES-GHOST-1",
            title="Maintenance",
            client="cli_l2",
            prestataire=self.prov.nom,
            montant=Decimal("25000"),
            statut=Reservation.Status.CONFIRMED,
            scheduled_date=target_h45.date(),
            latitude=5.3600,
            longitude=-3.9870,
            client_user=self.cli_u,
            prestataire_user=self.pro_u,
            assigned_provider=self.prov,
        )
        d = Devis.objects.create(
            reservation=resa,
            prestataire=self.prov,
            date_proposee=target_h45.date(),
            heure_debut=target_h45.time().replace(microsecond=0),
            statut=Devis.Statut.ACCEPTE,
        )

        # Passe 1 : H-45 notif
        out_45 = check_h45_h30_ghost_protocol()
        self.assertEqual(out_45["notified_h45"], 1)
        resa.refresh_from_db()
        self.assertIsNotNone(resa.en_route_notified_at)

        # Si heure passee a H-20 sans confirmation -> H-30 reassignation secours
        target_h20 = now + timedelta(minutes=20)
        d.date_proposee = target_h20.date()
        d.heure_debut = target_h20.time().replace(microsecond=0)
        d.save(update_fields=["date_proposee", "heure_debut"])
        resa.scheduled_date = target_h20.date()
        resa.save(update_fields=["scheduled_date"])

        out_30 = check_h45_h30_ghost_protocol()
        self.assertEqual(out_30["reassigned_h30"], 1)
        resa.refresh_from_db()
        self.prov.refresh_from_db()
        self.assertEqual(resa.assigned_provider_id, bk.id)
        self.assertEqual(resa.reassigned_ghost_count, 1)
        self.assertEqual(self.prov.fiabilite_score, 83)

        # Confirmation de mise en route par le nouvel artisan
        bk_tok = create_token(bk_u.id, "prestataire")
        r_route = self.http.post(
            f"/api/prestataire/requests/{resa.reference}/confirm-en-route/",
            HTTP_AUTHORIZATION=f"Bearer {bk_tok}",
        )
        self.assertEqual(r_route.status_code, 200)
        resa.refresh_from_db()
        self.assertIsNotNone(resa.en_route_confirmed_at)

    # 7. B2B circuit ferme + Pack Tranquillite + TVA 18% commission + Quincaillerie
    def test_b2b_prepaid_pack_tranquillite_tva_commission_and_task_force(self):
        b2b_u = User.objects.create_user("hotel_bassam", email="hotel@bassam.ci", password="Pwd12345!")
        UserProfile.objects.create(user=b2b_u, role=UserProfile.Role.CLIENT, active=True)
        b2b_tok = create_token(b2b_u.id, "client")

        r_acc = self.http.post(
            "/api/pro/account/",
            data=json.dumps({
                "raison_sociale": "Residence Grand-Bassam",
                "formule": "tranquillite",
            }),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {b2b_tok}",
        )
        self.assertEqual(r_acc.status_code, 200)
        acc_json = r_acc.json()["account"]
        self.assertEqual(acc_json["abonnement_mensuel_fcfa"], 100000.0)
        self.assertFalse(acc_json["credit_autorise"])

        r_site = self.http.post(
            "/api/pro/sites/",
            data=json.dumps({"nom": "Villa B12", "commune": "Grand-Bassam"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {b2b_tok}",
        )
        self.assertEqual(r_site.status_code, 200)
        site_id = r_site.json()["site"]["id"]

        # Intervention payee a credit sans solde prepaye -> bloquee
        r_fail = self.http.post(
            "/api/pro/interventions/",
            data=json.dumps({"site_id": site_id, "description": "Panne clim", "montant_estime": 40000}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {b2b_tok}",
        )
        self.assertEqual(r_fail.status_code, 400)
        self.assertEqual(r_fail.json()["error"], "credit_prepaye_insuffisant")

        # Recharge 150 000 FCFA puis intervention 40 000 FCFA -> solde verifie mais PAS encore debite avant cloture
        r_top = self.http.post(
            "/api/pro/topup/",
            data=json.dumps({"amount_fcfa": 150000}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {b2b_tok}",
        )
        self.assertEqual(r_top.status_code, 200)
        r_ok = self.http.post(
            "/api/pro/interventions/",
            data=json.dumps({"site_id": site_id, "description": "Panne clim", "montant_estime": 40000}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {b2b_tok}",
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.json()["solde_prepaye_fcfa"], 150000.0)
        self.assertTrue(r_ok.json()["prepaid_debited_at_closing"])
        ref_b2b = r_ok.json()["reservation_reference"]

        # Admin assignation Task Force B2B fermee : refuse artisan non Task Force
        self.http.force_login(self.admin_u)
        r_not_tf = self.http.post(
            "/api/admin/b2b/assign/",
            data=json.dumps({"reference": ref_b2b, "provider_id": self.prov.id}),
            content_type="application/json",
        )
        self.assertEqual(r_not_tf.status_code, 400)
        self.assertEqual(r_not_tf.json()["error"], "task_force_required")

        # Cooptation interne admin -> assignation valide
        r_tf = self.http.post(
            "/api/admin/b2b/task-force/",
            data=json.dumps({"provider_id": self.prov.id, "enable": True}),
            content_type="application/json",
        )
        self.assertEqual(r_tf.status_code, 200)
        r_ass = self.http.post(
            "/api/admin/b2b/assign/",
            data=json.dumps({"reference": ref_b2b, "provider_id": self.prov.id}),
            content_type="application/json",
        )
        self.assertEqual(r_ass.status_code, 200)

        # Cloture effective (QR + video) -> imputation reelle sur le solde prepaye + facture mensuelle TVA 18%
        from adminpanel.services.b2b_service import B2BService

        resa = Reservation.objects.get(reference=ref_b2b)
        resa.arrival_qr_verified = True
        resa.preuve_video_cloture_url = "/media/b2b_proof.mp4"
        resa.statut = Reservation.Status.DONE
        resa.prestation_terminee_at = timezone.now()
        resa.save(update_fields=[
            "arrival_qr_verified",
            "preuve_video_cloture_url",
            "statut",
            "prestation_terminee_at",
        ])
        settle_res = B2BService.settle_intervention_at_closing(resa)
        self.assertTrue(settle_res["ok"])
        self.assertEqual(settle_res["solde_prepaye_fcfa"], 110000.0)
        periode = resa.prestation_terminee_at.strftime("%Y-%m")
        r_inv = self.http.get(
            f"/api/pro/invoice/?periode={periode}",
            HTTP_AUTHORIZATION=f"Bearer {b2b_tok}",
        )
        self.assertEqual(r_inv.status_code, 200)
        inv = r_inv.json()
        # Commission = 10% de 40 000 = 4 000 + Abonnement 100 000 = 104 000 HT -> TVA 18% = 18 720
        self.assertEqual(inv["montant_ht_commission_fcfa"], 104000.0)
        self.assertEqual(inv["montant_tva_fcfa"], 18720.0)
        self.assertEqual(inv["total_fcfa"], 158720.0)

        # Quincaillerie partenaire & versement direct
        r_hp = self.http.post(
            "/api/admin/hardware-partners/",
            data=json.dumps({"nom": "Quincaillerie Plateau", "commune": "Plateau", "remise_volume_pct": 8}),
            content_type="application/json",
        )
        self.assertEqual(r_hp.status_code, 201)
        hp = HardwarePartner.objects.get(pk=r_hp.json()["id"])
        disb = HardwareDisbursement.objects.create(
            partner=hp, reservation=resa, amount_fcfa=Decimal("12000")
        )
        r_disb = self.http.post(
            "/api/admin/hardware-partners/disburse/",
            data=json.dumps({"disbursement_id": disb.id, "facture_ref": "FAC-QP-01"}),
            content_type="application/json",
        )
        self.assertEqual(r_disb.status_code, 200)
        self.assertEqual(r_disb.json()["statut"], "paid")
