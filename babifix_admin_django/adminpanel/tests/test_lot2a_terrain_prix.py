"""Tests d'integration complets Lot 2A (Coeur Terrain & Prix) BABIFIX.

Couvre :
  1. Psychologie des prix (zero mention 'commission' client, net Wallet artisan) + Garde-fou +60 %
  2. Kanban dynamique par workflow_template (TECH_REPAIR, TIME_SERVICE, PROJECT_MULTI_DAY, B2B_SLA) & Check-out QR
  3. Calendrier Jour/Semaine/Mois, Tampons trajet 30-45 min, Verrou option 2h, Toggle urgence & Flux .ics
  4. Avenants sur place (MissionAmendment) pendant IN_PROGRESS + accord/refus + anti-IDOR
  5. Forfait diagnostic anti-tourisme (liberation auto Wallet sur refus devis & timeout 24h)
  6. Flux SAV / Garantie 7-14j (WarrantyClaim, priorite 4h, reassignation + Fonds de garantie + sanction)
  7. Score Risque Client bilaterale (2x mauvaise foi -> Cash retire ; 1x grave -> Suspension)
  8. Preuve ancienne piece obligatoire sur Ligne A > 0 (cloture normale & offline-sync)
"""
from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import Client as HttpClient, TestCase
from django.utils import timezone

from adminpanel.auth import create_token
from adminpanel.models import (
    CalendarBlock,
    Category,
    ClientRiskProfile,
    Devis,
    GuaranteeReserveEntry,
    HardwareDisbursement,
    HardwarePartner,
    LigneDevis,
    MissionAmendment,
    Provider,
    Reservation,
    UserProfile,
    WalletTransaction,
    WarrantyClaim,
)
from adminpanel.services.calendar_service import CalendarService
from adminpanel.services.lot2a_terrain_service import (
    DiagnosticForfeitService,
    WarrantyClaimService,
)
from adminpanel.tasks import (
    check_warranty_claim_deadlines,
    release_expired_diagnostic_fees_and_options,
)


def _auth_headers(user: User, role: str) -> dict[str, str]:
    tok = create_token(user.id, role)
    return {"HTTP_AUTHORIZATION": f"Bearer {tok}"}


class Lot2ATerrainPrixTestCase(TestCase):
    def setUp(self) -> None:
        self.http = HttpClient()
        self.cat_clim = Category.objects.create(
            nom="Climatisation Lot2A",
            workflow_template=Category.WorkflowTemplate.TECH_REPAIR,
            min_price_guardrail=Decimal("10000"),
            max_price_guardrail=Decimal("25000"),
        )
        self.cat_nounou = Category.objects.create(
            nom="Garde d'enfants Lot2A",
            workflow_template=Category.WorkflowTemplate.TIME_SERVICE,
        )
        self.client_user = User.objects.create_user(username="cli_lot2a", password="x")
        self.client_profile = UserProfile.objects.create(
            user=self.client_user,
            role="client",
            phone_e164="+2250700112233",
        )
        self.other_client = User.objects.create_user(username="cli_other2a", password="x")
        self.pro_user = User.objects.create_user(username="pro_lot2a", password="x")
        self.pro = Provider.objects.create(
            user=self.pro_user,
            nom="Koffi Froid Pro",
            specialite="Climatisation",
            ville="Abidjan",
            wallet_phone="+2250102030405",
            statut=Provider.Status.VALID,
            kyc_status="approved",
            category=self.cat_clim,
            disponible=True,
            solde_fcfa=Decimal("30000"),
        )
        self.backup_user = User.objects.create_user(username="pro_backup2a", password="x")
        self.backup_pro = Provider.objects.create(
            user=self.backup_user,
            nom="Bakary Froid Secours",
            specialite="Climatisation",
            ville="Abidjan",
            wallet_phone="+2250102030499",
            statut=Provider.Status.VALID,
            kyc_status="approved",
            category=self.cat_clim,
            disponible=True,
            average_rating=Decimal("4.9"),
        )
        self.hw_partner = HardwarePartner.objects.create(
            nom="Quincaillerie Centrale Abidjan",
            commune="Cocody",
            telephone="+2250709090909",
            actif=True,
        )

    def _create_res(
        self,
        ref: str = "RES-L2A-001",
        statut: str = Reservation.Status.DEMANDE_ENVOYEE,
        **extra,
    ) -> Reservation:
        defaults = dict(
            reference=ref,
            title="Entretien split 1.5 CV",
            client="Client Test",
            prestataire=self.pro.nom,
            montant=Decimal("20000"),
            statut=statut,
            client_user=self.client_user,
            prestataire_user=self.pro_user,
            assigned_provider=self.pro,
            arrival_qr_verified=True,
            arrival_qr_verified_at=timezone.now(),
        )
        defaults.update(extra)
        return Reservation.objects.create(**defaults)

    # 1. Psychologie des prix & Garde-fou +60 %
    def test_price_psychology_and_guardrail_60pct(self):
        res = self._create_res("RES-L2A-GR1")
        # > +60 % de 25000 = 40000 : 45000 bloque sans guardrail_justification (meme avec 2 lignes)
        r_block = self.http.post(
            f"/api/prestataire/requests/{res.reference}/devis",
            data=json.dumps({
                "diagnostic": "Compresseur HS",
                "lignes": [
                    {"type_ligne": "FOURNITURE", "description": "Gaz R32", "quantite": 1, "prix_unitaire": 15000},
                    {"type_ligne": "MAIN_OEUVRE", "description": "Remplacement", "quantite": 1, "prix_unitaire": 30000},
                ],
            }),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_block.status_code, 400)
        self.assertEqual(r_block.json()["error"], "price_guardrail_justification_required")

        # Avec justification >= 15 caracteres + date/heure -> accepte + verrou 2h agenda
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        r_ok = self.http.post(
            f"/api/prestataire/requests/{res.reference}/devis",
            data=json.dumps({
                "diagnostic": "Compresseur HS complet",
                "date_proposee": tomorrow,
                "heure_debut": "10:00",
                "heure_fin": "12:00",
                "guardrail_justification": "Remplacement complet compresseur inverter avec tirage au vide",
                "lignes": [
                    {"type_ligne": "FOURNITURE", "description": "Gaz R32", "quantite": 1, "prix_unitaire": 15000},
                    {"type_ligne": "MAIN_OEUVRE", "description": "Pose compresseur", "quantite": 1, "prix_unitaire": 30000},
                ],
            }),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(
            CalendarBlock.objects.filter(
                provider=self.pro,
                reservation=res,
                block_type=CalendarBlock.BlockType.OPTION_2H,
                is_active=True,
            ).exists()
        )

        # Vue Client : ZERO mot 'commission'
        r_cli_dev = self.http.get(
            f"/api/client/reservations/{res.reference}/devis",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_cli_dev.status_code, 200)
        dev_json = r_cli_dev.json()["devis"]
        self.assertIn("client_price_breakdown", dev_json)
        self.assertNotIn("commission", json.dumps(dev_json).lower())

        r_cli_quote = self.http.get(
            f"/api/reservations/{res.reference}/payment/quote",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_cli_quote.status_code, 200)
        q_json = r_cli_quote.json()
        self.assertIn("client_price_breakdown", q_json)
        self.assertNotIn("commission_montant", q_json)
        self.assertNotIn("commission_rate", q_json)

        # Apercu prix temps reel Prestataire
        r_prev = self.http.post(
            "/api/prestataire/price-preview/",
            data=json.dumps({"line_a_parts": 15000, "line_b_labor": 20000}),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_prev.status_code, 200)
        self.assertEqual(r_prev.json()["breakdown"]["net_garanti_wallet_fcfa"], 17600.0)

    # 2. Kanban dynamique & TIME_SERVICE Check-out QR
    def test_dynamic_kanban_and_time_service_checkout_qr(self):
        self.pro.category = self.cat_nounou
        self.pro.save(update_fields=["category"])
        r_k = self.http.get("/api/prestataire/kanban-config/", **_auth_headers(self.pro_user, "prestataire"))
        self.assertEqual(r_k.status_code, 200)
        spec = r_k.json()["spec"]
        self.assertEqual(spec["template"], "TIME_SERVICE")
        self.assertTrue(spec["hide_line_a"])
        self.assertTrue(spec["double_qr_checkout"])

        res = self._create_res(
            "RES-L2A-TIME",
            statut=Reservation.Status.INTERVENTION_EN_COURS,
            intervention_started_at=timezone.now() - timedelta(hours=9, minutes=20),
        )
        r_co = self.http.post(
            f"/api/client/reservations/{res.reference}/checkout-qr/",
            data=json.dumps({"expected_hours": 8}),
            content_type="application/json",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_co.status_code, 200)
        self.assertTrue(r_co.json()["checkout_qr_verified"])
        self.assertGreaterEqual(r_co.json()["overtime_minutes"], 75)

    # 3. Calendrier + Tampon 30-45 min + Toggle urgence + .ics
    def test_calendar_buffer_collision_urgent_toggle_and_ical(self):
        base_day = timezone.now() + timedelta(days=2)
        start_a = base_day.replace(hour=10, minute=0, second=0, microsecond=0)
        end_a = base_day.replace(hour=12, minute=0, second=0, microsecond=0)

        r1 = self.http.post(
            "/api/prestataire/calendar/blocks/",
            data=json.dumps({
                "start_at": start_a.isoformat(),
                "end_at": end_a.isoformat(),
                "title": "Chantier Cocody",
                "buffer_minutes": 30,
            }),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r1.status_code, 201)

        # Creneau 12:15-13:15 chevauche la marge trajet de 30 min (fin 12:00 + 30 min = 12:30)
        start_b = base_day.replace(hour=12, minute=15, second=0, microsecond=0)
        end_b = base_day.replace(hour=13, minute=15, second=0, microsecond=0)
        r2 = self.http.post(
            "/api/prestataire/calendar/blocks/",
            data=json.dumps({"start_at": start_b.isoformat(), "end_at": end_b.isoformat()}),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.json()["error"], "calendar_conflict_with_buffer")

        r_tog = self.http.post(
            "/api/prestataire/urgent-online/",
            data=json.dumps({"is_urgent_online": True}),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_tog.status_code, 200)
        self.assertTrue(r_tog.json()["is_urgent_online"])

        r_cal = self.http.get("/api/prestataire/calendar/?view=week", **_auth_headers(self.pro_user, "prestataire"))
        self.assertEqual(r_cal.status_code, 200)
        ical_path = r_cal.json()["ical_path"]

        r_ics = self.http.get(ical_path)
        self.assertEqual(r_ics.status_code, 200)
        self.assertIn("BEGIN:VCALENDAR", r_ics.content.decode("utf-8"))
        self.assertIn("Chantier Cocody", r_ics.content.decode("utf-8"))

        self.assertEqual(self.http.get("/api/prestataire/calendar/invalid_tok_1234567.ics").status_code, 404)

    # 4. Avenants sur place (MissionAmendment)
    def test_mission_amendment_lifecycle_and_idor(self):
        res = self._create_res("RES-L2A-AM", statut=Reservation.Status.INTERVENTION_EN_COURS)
        dev = Devis.objects.create(
            reservation=res,
            prestataire=self.pro,
            statut=Devis.Statut.ACCEPTE,
            hardware_partner=self.hw_partner,
            fournitures_mode="QUINCAILLERIE",
            commission_rate=18,
        )
        LigneDevis.objects.create(
            devis=dev,
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
            description="Intervention de base",
            quantite=1,
            prix_unitaire=Decimal("20000"),
        )
        dev.save()
        res.montant = dev.total_ttc
        res.save(update_fields=["montant"])

        # Exige preuve photo/video
        r_nop = self.http.post(
            f"/api/prestataire/requests/{res.reference}/amendment/",
            data=json.dumps({"line_a_parts": 5000, "description": "Condensateur"}),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_nop.status_code, 400)
        self.assertEqual(r_nop.json()["error"], "proof_media_required")

        r_ok = self.http.post(
            f"/api/prestataire/requests/{res.reference}/amendment/",
            data=json.dumps({
                "line_a_parts": 8000,
                "line_b_labor": 5000,
                "description": "Condensateur grille decouvert",
                "proof_media_url": "/media/condensateur.jpg",
            }),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_ok.status_code, 201)
        am_id = r_ok.json()["amendment"]["id"]

        # IDOR autre client interdit
        r_idor = self.http.post(
            f"/api/client/amendments/{am_id}/respond/",
            data=json.dumps({"decision": "approve"}),
            content_type="application/json",
            **_auth_headers(self.other_client, "client"),
        )
        self.assertEqual(r_idor.status_code, 403)

        # Approbation client -> maj Devis + Creation bon quincaillerie Ligne A
        r_app = self.http.post(
            f"/api/client/amendments/{am_id}/respond/",
            data=json.dumps({"decision": "approve"}),
            content_type="application/json",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_app.status_code, 200)
        self.assertEqual(r_app.json()["status"], MissionAmendment.Status.APPROVED)
        self.assertTrue(
            HardwareDisbursement.objects.filter(
                reservation=res, amount_fcfa=Decimal("8000")
            ).exists()
        )

    # 5. Forfait diagnostic anti-tourisme
    def test_diagnostic_forfeit_on_refusal_and_24h_timeout(self):
        res1 = self._create_res(
            "RES-L2A-D1",
            statut=Reservation.Status.DEVIS_ENVOYE,
            caution_montant=Decimal("5000"),
            caution_payee=True,
            visite_effectuee=True,
        )
        Devis.objects.create(
            reservation=res1,
            prestataire=self.pro,
            statut=Devis.Statut.ENVOYE,
            commission_rate=18,
            total_ttc=Decimal("18000"),
        )
        solde_before = self.pro.solde_fcfa
        r_ref = self.http.post(
            f"/api/client/reservations/{res1.reference}/devis/refuse",
            data=json.dumps({"motif": "Trop cher"}),
            content_type="application/json",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_ref.status_code, 200)
        self.assertTrue(r_ref.json()["diagnostic_forfeited"])
        self.pro.refresh_from_db()
        self.assertEqual(self.pro.solde_fcfa, solde_before + Decimal("5000"))

        # Timeout 24h via Cron
        res2 = self._create_res(
            "RES-L2A-D2",
            statut=Reservation.Status.DEVIS_ENVOYE,
            caution_montant=Decimal("4000"),
            caution_payee=True,
            visite_effectuee=True,
        )
        d2 = Devis.objects.create(
            reservation=res2,
            prestataire=self.pro,
            statut=Devis.Statut.ENVOYE,
            est_estimation=False,
            commission_rate=18,
        )
        Devis.objects.filter(pk=d2.pk).update(updated_at=timezone.now() - timedelta(hours=26))
        out = release_expired_diagnostic_fees_and_options()
        self.assertEqual(out["forfeited_diagnostic"], 1)
        self.pro.refresh_from_db()
        self.assertEqual(self.pro.solde_fcfa, solde_before + Decimal("9000"))

    # 6. Flux SAV / Garantie 7-14j + Reassignation + Pool + Sanction
    def test_warranty_claim_4h_timeout_reassign_and_penalty(self):
        orig_res = self._create_res(
            "RES-L2A-SAV0",
            statut=Reservation.Status.DONE,
            garantie_active=True,
            garantie_jours=14,
            garantie_expire_at=timezone.now() + timedelta(days=10),
        )
        r_wc = self.http.post(
            f"/api/client/reservations/{orig_res.reference}/warranty-claim/",
            data=json.dumps({
                "proof_video_url": "/media/sav_fuite.mp4",
                "description": "La clim coule encore apres 3 jours",
            }),
            content_type="application/json",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_wc.status_code, 201)
        wc_id = r_wc.json()["warranty_claim"]["id"]
        rep_ref = r_wc.json()["replacement_reference"]
        self.assertEqual(Reservation.objects.get(reference=rep_ref).montant, Decimal("0"))

        # Expiration 4h -> Cron reassignee vers backup + debit Fonds Garantie + penalite artisan initial
        WarrantyClaim.objects.filter(pk=wc_id).update(deadline_at=timezone.now() - timedelta(minutes=10))
        solde_init = self.pro.solde_fcfa
        fiab_init = self.pro.fiabilite_score
        cron_out = check_warranty_claim_deadlines()
        self.assertEqual(cron_out["reassigned"], 1)

        wc = WarrantyClaim.objects.get(pk=wc_id)
        self.assertEqual(wc.status, WarrantyClaim.Status.REASSIGNED)
        self.assertEqual(wc.assigned_provider_id, self.backup_pro.pk)
        self.assertTrue(wc.funded_by_guarantee_pool)
        self.assertTrue(GuaranteeReserveEntry.objects.filter(reference=f"SAV-POOL-{wc.id}").exists())

        self.pro.refresh_from_db()
        self.assertLess(self.pro.solde_fcfa, solde_init)
        self.assertLess(self.pro.fiabilite_score, fiab_init)

    # 7. Score Risque Client : 2x mauvaise foi -> Cash retire ; 1x grave -> Suspension
    def test_client_risk_score_cash_block_and_grave_suspension(self):
        r1 = self._create_res("RES-L2A-RK1", statut=Reservation.Status.DONE)
        r2 = self._create_res("RES-L2A-RK2", statut=Reservation.Status.DONE)
        r3 = self._create_res("RES-L2A-RK3", statut=Reservation.Status.DONE)

        for rx in (r1, r2):
            resp = self.http.post(
                f"/api/prestataire/reservations/{rx.reference}/rate-client",
                data=json.dumps({"note": 2, "tags": ["Mauvaise foi"], "severity": "bad_faith"}),
                content_type="application/json",
                **_auth_headers(self.pro_user, "prestataire"),
            )
            self.assertEqual(resp.status_code, 200)

        risk_resp = self.http.get("/api/client/risk-status/", **_auth_headers(self.client_user, "client"))
        self.assertTrue(risk_resp.json()["cash_disabled"])

        # Tentative creation commande ESPECES bloquee (403)
        r_cash_block = self.http.post(
            "/api/client/reservations",
            data=json.dumps({"title": "Test cash", "payment_type": "ESPECES"}),
            content_type="application/json",
            **_auth_headers(self.client_user, "client"),
        )
        self.assertEqual(r_cash_block.status_code, 403)
        self.assertEqual(r_cash_block.json()["error"], "cash_disabled_risk_profile")

        # 1 signalement grave -> suspension immediate du compte client
        r_grave = self.http.post(
            f"/api/prestataire/reservations/{r3.reference}/rate-client",
            data=json.dumps({
                "note": 1,
                "tags": ["Comportement abusif"],
                "severity": "grave",
                "commentaire": "Menace et refus d'acces",
            }),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_grave.status_code, 200)
        self.assertTrue(r_grave.json()["risk"]["suspended"])
        self.client_user.refresh_from_db()
        self.assertFalse(self.client_user.is_active)

    # 8. Preuve ancienne piece obligatoire sur Ligne A > 0
    def test_old_part_proof_required_on_close_and_offline_sync(self):
        res = self._create_res(
            "RES-L2A-OP",
            statut=Reservation.Status.INTERVENTION_EN_COURS,
            acompte_valide=True,
        )
        dev = Devis.objects.create(
            reservation=res,
            prestataire=self.pro,
            statut=Devis.Statut.ACCEPTE,
            commission_rate=18,
        )
        LigneDevis.objects.create(
            devis=dev,
            type_ligne=LigneDevis.TypeLigne.FOURNITURE,
            description="Condensateur",
            quantite=1,
            prix_unitaire=Decimal("10000"),
        )
        LigneDevis.objects.create(
            devis=dev,
            type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE,
            description="Pose",
            quantite=1,
            prix_unitaire=Decimal("15000"),
        )
        dev.save()

        r_fail = self.http.post(
            f"/api/prestataire/requests/{res.reference}/terminer",
            data=json.dumps({"preuve_video_url": "/media/close_10s.mp4", "duree_sec": 12}),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_fail.status_code, 400)
        self.assertEqual(r_fail.json()["error"], "old_part_proof_required")

        r_off_fail = self.http.post(
            f"/api/prestataire/requests/{res.reference}/offline-sync/",
            data=json.dumps({"closing_video_url": "/media/close_10s.mp4", "duree_sec": 12}),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_off_fail.status_code, 400)
        self.assertEqual(r_off_fail.json()["error"], "old_part_proof_required")

        r_pass = self.http.post(
            f"/api/prestataire/requests/{res.reference}/terminer",
            data=json.dumps({
                "preuve_video_url": "/media/close_10s.mp4",
                "duree_sec": 12,
                "old_part_shown_in_video": True,
            }),
            content_type="application/json",
            **_auth_headers(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_pass.status_code, 200)
        res.refresh_from_db()
        self.assertTrue(res.old_part_shown_in_video)
