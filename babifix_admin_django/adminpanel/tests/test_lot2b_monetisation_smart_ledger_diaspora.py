"""Tests d'integration complets Lot 2B BABIFIX.

Couvre :
  1. Monetisation : retrocommission quincailleries (5-10 %, 0 surcout client) & rapprochement mensuel
  2. Tarification dynamique d'urgence (SurgePricingRule Nuit/Feries CI/Express sur Ligne B seule)
  3. Programme Gardiens & Concierges (Wave post-SETTLED, anti auto-parrainage, 1ere mission seule)
  4. Packs Saisonniers B2C (coupons heures creuses Mar-Jeu 09h-15h exclusivement)
  5. Carnet de Sante Logement (PropertyEquipmentLog M+4/M+6 & rappels Celery)
  6. Diagnostic Vocal IA & fourchette indicative hors pieces
  7. Suivi GPS Temps Reel (EN_ROUTE -> QR arrivee coupe instantanement, 410 token expire)
  8. Favori 15 min & Dispatch Smart (vagues B2C, plafond 3 devis comparatifs PROJECT_MULTI_DAY)
  9. Grand Livre immuable en partie double (extourne), reconciliation nocturne & gel >= 25k FCFA
 10. Matrice RBAC (5 roles) & Principe des 4 yeux (interdiction meme acteur / non SUPER_ADMIN)
 11. LeakageDetector hebdomadaire + text_utils anti-evasion (chiffres en lettres, points, WhatsApp)
 12. KYC prive URL signee 60s (expiration rejetee) & Anonymisation ARTCI compatible fiscalement
 13. Standards Grandes Boites : Tiers sur place PIN 4 chiffres, Photo Avant, SOS 3s, Avoir Ligne B seule
 14. Option Haute Securite Diaspora : 7 verrous (elite SENSIBLE_CASIER+TaskForce, 0 cash, 72h, video 360, cles, Pack Veille PDF)
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client as HttpClient, TestCase
from django.utils import timezone

from adminpanel.auth import create_token
from adminpanel.models import (
    Category,
    Conversation,
    Devis,
    DiasporaWatchSubscription,
    HardwareDisbursement,
    HardwarePartner,
    LedgerEntry,
    LigneDevis,
    LiveTrackingSession,
    Message,
    PlatformConfig,
    PlatformRevenue,
    PropertyEquipmentLog,
    Provider,
    Reservation,
    SeasonalBundle,
    SeasonalBundleSubscription,
    SOSPanicAlert,
    SurgePricingRule,
    UserProfile,
    WalletVoucher,
)
from adminpanel.services.lot2b_ledger_rbac_service import (
    LeakageDetectorService,
    LedgerService,
    RbacService,
    anonymize_user_artci,
    generate_signed_kyc_url,
    verify_signed_kyc_url,
)
from adminpanel.services.lot2b_monetisation_service import (
    AffiliateService,
    SeasonalBundleService,
    apply_surge_on_line_b,
    compute_active_surge_pct,
    compute_hardware_rebate,
    monthly_hardware_reconciliation,
)
from adminpanel.services.lot2b_smart_diaspora_service import (
    LiveTrackingService,
    PropertyHealthService,
    SmartDispatchService,
    get_effective_escrow_hours,
    verify_onsite_pin,
)
from adminpanel.services.wallet_service import WalletService
from adminpanel.tasks import (
    advance_favorite_and_waves,
    nightly_reconcile_and_health_reminders,
    weekly_leakage_audit,
)
from adminpanel.text_utils import detect_contact_evasion_hits, mask_contacts


def _auth(user: User, role: str) -> dict[str, str]:
    return {"HTTP_AUTHORIZATION": f"Bearer {create_token(user.id, role)}"}


class Lot2BMonetisationSmartLedgerDiasporaTestCase(TestCase):
    def setUp(self) -> None:
        self.http = HttpClient()
        self.cat_tech = Category.objects.create(
            nom="Climatisation Lot2B",
            workflow_template=Category.WorkflowTemplate.TECH_REPAIR,
            regime_kyc=Category.RegimeKyc.STANDARD_TERRAIN,
            min_price_guardrail=Decimal("10000"),
            max_price_guardrail=Decimal("30000"),
            preventive_reminder_months=6,
        )
        self.cat_proj = Category.objects.create(
            nom="Peinture Batiment Lot2B",
            workflow_template=Category.WorkflowTemplate.PROJECT_MULTI_DAY,
            regime_kyc=Category.RegimeKyc.STANDARD_TERRAIN,
        )
        self.cat_sens = Category.objects.create(
            nom="Froid Industriel Securite Lot2B",
            workflow_template=Category.WorkflowTemplate.TECH_REPAIR,
            regime_kyc=Category.RegimeKyc.SENSIBLE_CASIER,
        )

        self.client_user = User.objects.create_user(username="cli2b", password="x", first_name="Awa", last_name="Kone")
        self.client_prof = UserProfile.objects.create(
            user=self.client_user,
            role="client",
            phone_e164="+2250701020304",
            emergency_contact_phone="+2250799887766",
        )
        self.other_client = User.objects.create_user(username="cli2b_new", password="x")
        UserProfile.objects.create(user=self.other_client, role="client", phone_e164="+2250555667788")

        self.pro_user = User.objects.create_user(username="pro2b", password="x")
        UserProfile.objects.create(user=self.pro_user, role="prestataire", phone_e164="+2250101010101")
        self.provider = Provider.objects.create(
            user=self.pro_user,
            nom="Moussa Frigo",
            specialite="Climatisation",
            ville="Abidjan",
            wallet_phone="+2250101010101",
            category=self.cat_tech,
            statut=Provider.Status.VALID,
            kyc_status="approved",
            disponible=True,
            en_periode_probatoire=False,
            average_rating=Decimal("4.9"),
        )

        # Prestataires supplementaires pour 3 devis max & Diaspora Elite
        self.extra_pros = []
        for idx in range(1, 5):
            u = User.objects.create_user(username=f"pro_extra_{idx}", password="x")
            UserProfile.objects.create(user=u, role="prestataire", phone_e164=f"+225070000001{idx}")
            p = Provider.objects.create(
                user=u,
                nom=f"Artisan Multi {idx}",
                specialite="Peinture" if idx != 4 else "Froid Industriel",
                ville="Abidjan",
                wallet_phone=f"+225070000001{idx}",
                category=self.cat_sens if idx == 4 else self.cat_proj,
                statut=Provider.Status.VALID,
                kyc_status="approved",
                disponible=True,
                en_periode_probatoire=False,
                is_task_force_b2b=(idx == 4),
                average_rating=Decimal("4.85"),
            )
            self.extra_pros.append((u, p))

        # Admins RBAC
        self.finance_user = User.objects.create_user(username="adm_fin", password="x")
        UserProfile.objects.create(user=self.finance_user, role="admin", admin_rbac_role="FINANCE_COMPTA")
        self.ops_user = User.objects.create_user(username="adm_ops", password="x")
        UserProfile.objects.create(user=self.ops_user, role="admin", admin_rbac_role="OPS_SUPPORT")
        self.kyc_user = User.objects.create_user(username="adm_kyc", password="x")
        UserProfile.objects.create(user=self.kyc_user, role="admin", admin_rbac_role="KYC_AGENT")
        self.super_user = User.objects.create_user(username="adm_super", password="x", is_superuser=True)
        UserProfile.objects.create(user=self.super_user, role="admin", admin_rbac_role="SUPER_ADMIN")

    def test_01_hardware_retrocommission_and_monthly_report(self):
        partner = HardwarePartner.objects.create(
            nom="Quincaillerie Plateau Pro",
            commune="Plateau",
            remise_volume_pct=Decimal("8.00"),
            actif=True,
        )
        res = Reservation.objects.create(
            reference="RES-HW-2B",
            title="Compresseur Clim",
            client="cli2b",
            montant=Decimal("50000"),
            client_user=self.client_user,
            assigned_provider=self.provider,
        )
        disb = HardwareDisbursement.objects.create(
            partner=partner,
            reservation=res,
            amount_fcfa=Decimal("20000"),
            public_amount_fcfa=Decimal("20000"),
            pickup_code="PIN889",
            pickup_verified_at=timezone.now(),
        )
        out = compute_hardware_rebate(disb)
        self.assertEqual(out["public_amount_fcfa"], 20000.0)
        self.assertEqual(out["rebate_percent"], 8.0)
        self.assertEqual(out["rebate_margin_fcfa"], 1600.0)
        self.assertEqual(out["net_payable_store_fcfa"], 18400.0)

        now = timezone.localdate()
        r = self.http.get(
            f"/api/admin/hardware-reconciliation/?year={now.year}&month={now.month}",
            **_auth(self.finance_user, "admin"),
        )
        self.assertEqual(r.status_code, 200)
        rows = r.json()["partners"]
        self.assertEqual(rows[0]["rebate_margin_fcfa"], 1600.0)
        self.assertEqual(rows[0]["net_payable_store_fcfa"], 18400.0)

        # OPS_SUPPORT interdit sur rapprochement quincaillerie
        r_forb = self.http.get("/api/admin/hardware-reconciliation/", **_auth(self.ops_user, "admin"))
        self.assertEqual(r_forb.status_code, 403)

    def test_02_surge_pricing_line_b_only_and_holidays(self):
        SurgePricingRule.objects.create(
            name="Tarif Nuit",
            rule_type=SurgePricingRule.RuleType.NIGHT,
            start_hour=20,
            end_hour=7,
            multiplier_pct=30,
        )
        SurgePricingRule.objects.create(
            name="Feries CI",
            rule_type=SurgePricingRule.RuleType.HOLIDAY_CI,
            multiplier_pct=25,
        )
        # 7 Aout (Independance CI) a 22h -> 30% + 25% = 55% sur Ligne B seule
        dt_hol_night = timezone.make_aware(datetime(2026, 8, 7, 22, 15))
        info = compute_active_surge_pct(dt_hol_night)
        self.assertEqual(info["surge_pct"], 55)

        calc = apply_surge_on_line_b(Decimal("20000"), Decimal("10000"), info["surge_pct"])
        self.assertEqual(calc["line_a"], Decimal("20000"))
        self.assertEqual(calc["surge_amount"], Decimal("5500"))
        self.assertEqual(calc["line_b_total"], Decimal("15500"))

    def test_03_affiliate_gardien_wave_and_antifraud(self):
        r_reg = self.http.post(
            "/api/admin/affiliates/",
            data=json.dumps({
                "name": "Koffi Gardien",
                "phone_wave": "+2250788990011",
                "residence_name": "Residence Riviera Golf",
                "bonus_fcfa": 1500,
            }),
            content_type="application/json",
            **_auth(self.ops_user, "admin"),
        )
        self.assertEqual(r_reg.status_code, 201)
        code = r_reg.json()["short_code"]

        # Mission existante settled sur client_user -> bloque comme client non nouveau
        Reservation.objects.create(
            reference="RES-OLD-CLI",
            title="Ancienne",
            client="cli2b",
            montant=Decimal("10000"),
            client_user=self.client_user,
            statut=Reservation.Status.DONE,
        )
        res_repeat = Reservation.objects.create(
            reference="RES-REP-CLI",
            title="Nouvelle",
            client="cli2b",
            montant=Decimal("10000"),
            client_user=self.client_user,
        )
        res_fraud = AffiliateService.bind_to_reservation(
            reservation=res_repeat,
            short_code=code,
            client_user=self.client_user,
            client_phone="+2250701020304",
        )
        self.assertFalse(res_fraud["ok"])
        self.assertEqual(res_fraud["error"], "self_or_repeat_referral_blocked")

        # Nouveau locataire -> remise 1000 FCFA + versement Wave uniquement quand DONE
        res_new = Reservation.objects.create(
            reference="RES-NEW-LOC",
            title="Clim Locataire",
            client="cli2b_new",
            montant=Decimal("15000"),
            client_user=self.other_client,
            statut=Reservation.Status.DEMANDE_ENVOYEE,
        )
        bound = AffiliateService.bind_to_reservation(
            reservation=res_new,
            short_code=code,
            client_user=self.other_client,
            client_phone="+2250555667788",
            device_id="DEV-LOC-01",
        )
        self.assertTrue(bound["ok"])
        self.assertEqual(bound["discount_fcfa"], 1000.0)
        res_new.refresh_from_db()
        self.assertEqual(res_new.remise_fidelite, Decimal("1000"))

        # Avant DONE : pas de versement
        not_paid = AffiliateService.settle_on_mission_done(res_new)
        self.assertFalse(not_paid["paid"])

        res_new.statut = Reservation.Status.DONE
        res_new.save(update_fields=["statut"])
        paid = AffiliateService.settle_on_mission_done(res_new)
        self.assertTrue(paid["paid"])
        self.assertEqual(paid["amount_fcfa"], 1500.0)

    def test_04_seasonal_bundle_offpeak_tue_thu_09_15(self):
        bundle = SeasonalBundle.objects.create(
            title="Pack 3 Clims Avant Chaleur",
            category=self.cat_tech,
            price_fcfa=Decimal("35000"),
            normal_price_fcfa=Decimal("45000"),
            total_coupons=3,
            validity_months=6,
            offpeak_only=True,
        )
        r_buy = self.http.post(
            f"/api/client/seasonal-bundles/{bundle.id}/purchase/",
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_buy.status_code, 201)
        sub_id = r_buy.json()["subscription_id"]

        # Samedi 11h00 -> refuse (heures creuses uniquement)
        r_sat = self.http.post(
            "/api/client/seasonal-bundles/redeem/",
            data=json.dumps({"subscription_id": sub_id, "booking_datetime": "2026-12-19T11:00:00Z"}),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_sat.status_code, 400)
        self.assertEqual(r_sat.json()["error"], "offpeak_slot_required_tue_thu_09_15")

        # Mercredi 10h30 (2026-12-16) -> accepte
        r_wed = self.http.post(
            "/api/client/seasonal-bundles/redeem/",
            data=json.dumps({"subscription_id": sub_id, "booking_datetime": "2026-12-16T10:30:00Z"}),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_wed.status_code, 200)
        self.assertEqual(r_wed.json()["remaining_coupons"], 2)

    def test_05_property_health_voice_diagnostic_and_live_tracking(self):
        # Diagnostic vocal / texte + fourchette
        r_vd = self.http.post(
            "/api/client/voice-diagnostic/",
            data=json.dumps({"transcript": "Ma clim du salon ne refroidit plus, urgence fuite gaz"}),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_vd.status_code, 200)
        self.assertIn("Climatisation", r_vd.json()["category_label"])
        self.assertGreater(r_vd.json()["estimated_range"]["max_fcfa"], 0)

        # Carnet de sante + rappel preventif
        res = Reservation.objects.create(
            reference="RES-HLT-2B",
            title="Split Salon 1.5 CV",
            client="cli2b",
            montant=Decimal("20000"),
            client_user=self.client_user,
            assigned_provider=self.provider,
            address_label="Cocody Riviera 3",
            en_route_confirmed_at=timezone.now(),
        )
        log = PropertyHealthService.record_on_settlement(res, parts_replaced="Filtre + Condensateur")
        self.assertIsNotNone(log)
        log.next_reminder_at = timezone.now() - timedelta(days=1)
        log.save(update_fields=["next_reminder_at"])
        self.assertEqual(PropertyHealthService.send_due_preventive_reminders(), 1)

        r_hlt = self.http.get("/api/client/property-health/", **_auth(self.client_user, "client"))
        self.assertEqual(r_hlt.status_code, 200)
        self.assertEqual(len(r_hlt.json()["equipments"]), 1)

        # Live tracking EN_ROUTE -> QR arret instantane
        r_start = self.http.post(
            f"/api/prestataire/requests/{res.reference}/tracking/start/",
            content_type="application/json",
            **_auth(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_start.status_code, 200)
        tok = r_start.json()["public_share_token"]

        r_gps = self.http.post(
            f"/api/prestataire/requests/{res.reference}/tracking/gps/",
            data=json.dumps({"latitude": 5.348, "longitude": -4.012}),
            content_type="application/json",
            **_auth(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_gps.status_code, 200)

        r_pub = self.http.get(f"/api/public/tracking/{tok}/")
        self.assertEqual(r_pub.status_code, 200)
        self.assertEqual(r_pub.json()["latitude"], 5.348)

        # Scan QR d'arrivee coupe le tracking
        res.arrival_qr_verified = True
        res.arrival_qr_verified_at = timezone.now()
        res.save(update_fields=["arrival_qr_verified", "arrival_qr_verified_at"])
        LiveTrackingService.stop_on_arrival(res)

        r_pub_after = self.http.get(f"/api/public/tracking/{tok}/")
        self.assertEqual(r_pub_after.status_code, 410)
        self.assertEqual(r_pub_after.json()["error"], "tracking_expired_arrived")

    def test_06_smart_dispatch_waves_favorite_and_3_quotes_cap(self):
        # 1. Creation reservation PROJECT_MULTI_DAY -> mode COMPETITIVE_3_QUOTES
        r_proj = self.http.post(
            "/api/client/reservations",
            data=json.dumps({
                "title": "Peinture Villa Complete",
                "category_id": self.cat_proj.id,
                "description_probleme": "Repeindre 4 chambres",
                "amount": 120000,
                "payment_type": "MOBILE_MONEY",
            }),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_proj.status_code, 201)
        ref = r_proj.json()["reference"]
        res = Reservation.objects.get(reference=ref)
        self.assertEqual(res.dispatch_mode, "COMPETITIVE_3_QUOTES")

        # 3 artisans soumettent un devis ferme, le 4e est bloque (409)
        for idx, prov_pair in enumerate([(self.pro_user, self.provider)] + self.extra_pros[:3]):
            u_p, _ = prov_pair
            r_dev = self.http.post(
                f"/api/prestataire/requests/{ref}/devis",
                data=json.dumps({
                    "diagnostic": f"Devis complet chantier {idx+1}",
                    "note_prestataire": "Peinture complete 4 chambres et sejour, main-d'oeuvre incluse",
                    "guardrail_justification": "Chantier multi-etages avec preparation murs et sous-couche complete",
                    "lignes": [
                        {"type_ligne": "MAIN_OEUVRE", "description": "Peinture interieure", "quantite": 1, "prix_unitaire": 60000},
                        {"type_ligne": "MAIN_OEUVRE", "description": "Sous-couche facade", "quantite": 1, "prix_unitaire": 20000},
                    ],
                }),
                content_type="application/json",
                **_auth(u_p, "prestataire"),
            )
            if idx < 3:
                self.assertIn(r_dev.status_code, (200, 201), r_dev.content)
            else:
                self.assertEqual(r_dev.status_code, 409)
                self.assertEqual(r_dev.json()["error"], "competitive_quote_limit_reached")

        # 2. Exclusivite Favori 15 min -> expiration bascule vers WAVE_B2C
        res_fav = Reservation.objects.create(
            reference="RES-FAV-2B",
            title="Depannage Favori",
            client="cli2b",
            montant=Decimal("15000"),
            client_user=self.client_user,
            statut=Reservation.Status.DEMANDE_ENVOYEE,
        )
        SmartDispatchService.configure_dispatch(reservation=res_fav, favorite_provider=self.provider)
        res_fav.refresh_from_db()
        self.assertEqual(res_fav.dispatch_mode, "FAVORITE_EXCLUSIVE")
        res_fav.favorite_exclusivity_until = timezone.now() - timedelta(minutes=1)
        res_fav.save(update_fields=["favorite_exclusivity_until"])
        adv = advance_favorite_and_waves()
        self.assertEqual(adv["favorite_expired_to_wave"], 1)
        res_fav.refresh_from_db()
        self.assertEqual(res_fav.dispatch_mode, "WAVE_B2C")

    def test_07_ledger_immutability_reconciliation_freeze_and_4_eyes_rbac(self):
        # Partie double : ecriture equilibree vs desequilibree
        with self.assertRaises(ValueError):
            LedgerService.post_balanced(
                group_ref="BAD-1",
                lines=[("ESCROW_ACTIVE", Decimal("5000"), 0)],
            )
        entries = LedgerService.post_balanced(
            group_ref="OK-1",
            lines=[
                ("ESCROW_ACTIVE", Decimal("10000"), 0),
                ("PROVIDER_WALLET", 0, Decimal("8800")),
                ("BABIFIX_REVENUE", 0, Decimal("1200")),
            ],
        )
        # Immuabilite stricte : modif & suppression interdites
        e0 = entries[0]
        e0.note = "Fraude"
        with self.assertRaises(ValueError):
            e0.save()
        with self.assertRaises(ValueError):
            e0.delete()

        # Solde attendu = 0 (tables sources vides) mais banque = 30 000 FCFA -> ecart >= 25k -> gel retraits
        rec = nightly_reconcile_and_health_reminders()
        self.assertEqual(rec["reconcile"]["discrepancy_fcfa"], 0.0)
        rec_gap = LedgerService.reconcile_daily_finances(bank_balance_fcfa=Decimal("30000"))
        self.assertTrue(rec_gap["payouts_frozen"])

        # Wallet withdrawal bloque tant que payouts_frozen == True
        self.provider.solde_fcfa = Decimal("50000")
        self.provider.save(update_fields=["solde_fcfa"])
        w_out = WalletService.request_withdrawal(self.provider.id, Decimal("5000"), "0701010101", "wave")
        self.assertEqual(w_out["error"], "payouts_frozen_reconciliation")

        # 4 Yeux : FINANCE_COMPTA propose debloquer, ne peut pas s'auto-valider, SUPER_ADMIN distinct valide
        r_prop = self.http.post(
            "/api/admin/approvals/",
            data=json.dumps({
                "action_type": "UNFREEZE_PAYOUTS",
                "target_ref": "RECON-01",
                "amount_fcfa": 30000,
                "reason": "Justificatif bancaire verifie",
            }),
            content_type="application/json",
            **_auth(self.finance_user, "admin"),
        )
        self.assertEqual(r_prop.status_code, 201)
        ap_id = r_prop.json()["approval_id"]

        r_self = self.http.post(
            f"/api/admin/approvals/{ap_id}/decide/",
            data=json.dumps({"decision": "approve"}),
            content_type="application/json",
            **_auth(self.finance_user, "admin"),
        )
        self.assertEqual(r_self.status_code, 403)

        # Meme acteur SUPER_ADMIN interdit si propose par lui-meme
        ap_super = RbacService.propose_approval(
            user=self.super_user, action_type="WALLET_ADJUSTMENT", target_ref="P1", amount_fcfa=1000, reason="Test"
        )
        same_res = RbacService.decide_approval(approval=ap_super, decider_user=self.super_user, decision="approve")
        self.assertEqual(same_res["error"], "four_eyes_violation_same_actor")

        # SUPER_ADMIN distinct approuve -> debloque les retraits
        r_ok = self.http.post(
            f"/api/admin/approvals/{ap_id}/decide/",
            data=json.dumps({"decision": "approve"}),
            content_type="application/json",
            **_auth(self.super_user, "admin"),
        )
        self.assertEqual(r_ok.status_code, 200)
        cfg = PlatformConfig.get_solo()
        cfg.refresh_from_db()
        self.assertFalse(cfg.payouts_frozen)

    def test_08_leakage_detector_evasion_kyc_signed_url_and_artci(self):
        # Evasion regex : chiffres en toutes lettres + points + WhatsApp
        ev_text = "Appelle moi sur watsap zero sept zero huit 0.7.0.8"
        self.assertGreaterEqual(detect_contact_evasion_hits(ev_text), 2)
        masked_txt = mask_contacts("Mon num zero sept zero huit un deux")
        self.assertIn("bloque", masked_txt)

        res = Reservation.objects.create(
            reference="RES-LEAK-2B",
            title="Fuite test",
            client="cli2b",
            montant=Decimal("10000"),
            client_user=self.client_user,
            assigned_provider=self.provider,
            en_route_confirmed_at=timezone.now(),
            cancelled_at=timezone.now(),
        )
        conv = Conversation.objects.create(reservation=res, client=self.client_user, prestataire=self.pro_user)
        Message.objects.create(conversation=conv, sender=self.pro_user, body=ev_text)
        res2 = Reservation.objects.create(
            reference="RES-LEAK-2B-2",
            title="Fuite test 2",
            client="cli2b",
            montant=Decimal("10000"),
            client_user=self.client_user,
            assigned_provider=self.provider,
            en_route_confirmed_at=timezone.now(),
            cancelled_at=timezone.now(),
        )
        Message.objects.create(conversation=Conversation.objects.create(reservation=res2, client=self.client_user, prestataire=self.pro_user), sender=self.pro_user, body="Mon num wts svp")

        audit = weekly_leakage_audit()
        self.assertGreaterEqual(audit["flagged"], 1)

        # KYC URL signee 60s
        signed = generate_signed_kyc_url("kyc_docs/cni_test.jpg", ttl_seconds=60)
        from urllib.parse import urlparse, parse_qs
        q = parse_qs(urlparse(signed).query)
        self.assertTrue(verify_signed_kyc_url("kyc_docs/cni_test.jpg", q["exp"][0], q["sig"][0]))
        self.assertFalse(verify_signed_kyc_url("kyc_docs/cni_test.jpg", "1000", q["sig"][0]))

        # Anonymisation ARTCI fiscalement compatible
        PlatformRevenue.objects.create(amount_fcfa=Decimal("2400"), source=PlatformRevenue.Source.COMMISSION, reference="RES-ARTCI")
        r_anon = self.http.post(
            "/api/client/account/anonymize-artci/",
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_anon.status_code, 200)
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.username.startswith("DELETED_USER_"))
        self.assertFalse(self.client_user.is_active)
        # Revenu comptable reste preserve intact
        self.assertEqual(PlatformRevenue.objects.filter(reference="RES-ARTCI").count(), 1)

    def test_09_tiers_pin_before_photo_sos_and_voucher_line_b_only(self):
        r_res = self.http.post(
            "/api/client/reservations",
            data=json.dumps({
                "title": "Plomberie Maison Parents",
                "provider_id": self.provider.id,
                "onsite_contact_name": "Gardien Konan",
                "onsite_contact_phone": "+2250777889900",
                "access_mode": "ONSITE_PROXY",
                "payment_type": "MOBILE_MONEY",
                "amount": 18000,
            }),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_res.status_code, 201)
        ref = r_res.json()["reference"]
        res = Reservation.objects.get(reference=ref)
        self.assertEqual(len(res.onsite_pin_code), 4)

        # Mauvais PIN refuse
        r_bad = self.http.post(
            f"/api/prestataire/requests/{ref}/verify-onsite-pin/",
            data=json.dumps({"pin_code": "0000"}),
            content_type="application/json",
            **_auth(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_bad.status_code, 400)

        # Bon PIN valide arrivee
        r_pin = self.http.post(
            f"/api/prestataire/requests/{ref}/verify-onsite-pin/",
            data=json.dumps({"pin_code": res.onsite_pin_code}),
            content_type="application/json",
            **_auth(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_pin.status_code, 200)
        self.assertTrue(r_pin.json()["arrival_qr_verified"])

        # Photo Avant + Bouton SOS 3s
        r_bef = self.http.post(
            f"/api/prestataire/requests/{ref}/before-photo/",
            data=json.dumps({"before_photo_url": "/media/before_wall.jpg"}),
            content_type="application/json",
            **_auth(self.pro_user, "prestataire"),
        )
        self.assertEqual(r_bef.status_code, 200)

        r_sos = self.http.post(
            f"/api/missions/{ref}/sos-panic/",
            data=json.dumps({"latitude": 5.35, "longitude": -4.0}),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_sos.status_code, 201)
        self.assertEqual(r_sos.json()["emergency_sms_sent_to"], "+2250799887766")

        # OPS_SUPPORT plafonne a 5 000 FCFA sur WalletVoucher
        r_over = self.http.post(
            "/api/admin/vouchers/issue/",
            data=json.dumps({"client_user_id": self.client_user.id, "amount_fcfa": 8000}),
            content_type="application/json",
            **_auth(self.ops_user, "admin"),
        )
        self.assertEqual(r_over.status_code, 403)

        r_ok_v = self.http.post(
            "/api/admin/vouchers/issue/",
            data=json.dumps({"client_user_id": self.client_user.id, "amount_fcfa": 3000, "reason": "Retard"}),
            content_type="application/json",
            **_auth(self.ops_user, "admin"),
        )
        self.assertEqual(r_ok_v.status_code, 201)
        v_code = r_ok_v.json()["code"]

        # Application avoir sur devis scinde : Ligne A = 20000, Ligne B = 2000 -> deduit max 2000 (jamais Ligne A)
        dev = Devis.objects.create(reservation=res, prestataire=self.provider, diagnostic="Test voucher")
        LigneDevis.objects.create(devis=dev, type_ligne=LigneDevis.TypeLigne.FOURNITURE, description="Piece", quantite=1, prix_unitaire=20000)
        LigneDevis.objects.create(devis=dev, type_ligne=LigneDevis.TypeLigne.MAIN_OEUVRE, description="Pose", quantite=1, prix_unitaire=2000)
        dev.save()
        r_app = self.http.post(
            f"/api/client/reservations/{ref}/apply-voucher/",
            data=json.dumps({"code": v_code}),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_app.status_code, 200)
        self.assertEqual(r_app.json()["discount_fcfa"], 2000.0)
        v_obj = WalletVoucher.objects.get(code=v_code)
        self.assertEqual(v_obj.remaining_fcfa, Decimal("1000"))

    def test_10_remote_diaspora_7_locks_72h_keys_and_watch_pdf(self):
        # Prestataire elite (SENSIBLE_CASIER + is_task_force_b2b + note >= 4.7)
        elite_user, elite_prov = self.extra_pros[3]

        # Reservation Diaspora avec demande Cash -> bascule forcee sur MOBILE_MONEY + mode REMOTE_DIASPORA + PIN
        r_dia = self.http.post(
            "/api/client/reservations",
            data=json.dumps({
                "title": "Villa Cocody Diaspora",
                "provider_id": elite_prov.id,
                "is_remote_owner": True,
                "access_mode": "EMPTY_KEY_HANDOVER",
                "onsite_contact_name": "Oncle Yao",
                "onsite_contact_phone": "+2250711223344",
                "payment_type": "ESPECES",
                "amount": 40000,
            }),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_dia.status_code, 201)
        ref = r_dia.json()["reference"]
        res = Reservation.objects.get(reference=ref)
        self.assertEqual(res.payment_type, Reservation.PaymentType.MOBILE_MONEY)
        self.assertEqual(res.dispatch_mode, "REMOTE_DIASPORA")
        self.assertEqual(get_effective_escrow_hours(res), 72)
        self.assertEqual([p.id for p in SmartDispatchService.eligible_diaspora_providers()], [elite_prov.id])

        # PIN Diaspora impose selfie d'arrivee geolocalise
        no_selfie = verify_onsite_pin(res, res.onsite_pin_code, selfie_url="")
        self.assertFalse(no_selfie["ok"])
        ok_selfie = verify_onsite_pin(res, res.onsite_pin_code, selfie_url="/media/selfie_gate.jpg")
        self.assertTrue(ok_selfie["ok"])

        # Decharge cles maison vide : consentement OTP proprietaire requis
        r_k_no_otp = self.http.post(
            f"/api/prestataire/requests/{ref}/diaspora-keys/",
            data=json.dumps({"event_type": "handover", "photo_url": "/media/keys1.jpg", "signature_b64": "SIG=="}),
            content_type="application/json",
            **_auth(elite_user, "prestataire"),
        )
        self.assertEqual(r_k_no_otp.status_code, 400)
        self.assertEqual(r_k_no_otp.json()["error"], "empty_house_owner_otp_consent_required")

        r_k_ok = self.http.post(
            f"/api/prestataire/requests/{ref}/diaspora-keys/",
            data=json.dumps({
                "event_type": "handover",
                "photo_url": "/media/keys1.jpg",
                "signature_b64": "SIG_GARDIEN",
                "owner_otp_verified": True,
            }),
            content_type="application/json",
            **_auth(elite_user, "prestataire"),
        )
        self.assertEqual(r_k_ok.status_code, 200)

        # Cloture exige video 360 Avant ET Apres + fixe sequestre a 72h
        res.statut = Reservation.Status.IN_PROGRESS
        res.acompte_valide = True
        res.save(update_fields=["statut", "acompte_valide"])

        r_term_fail = self.http.post(
            f"/api/prestataire/requests/{ref}/terminer",
            data=json.dumps({"preuve_video_url": "/media/after360.mp4", "duree_sec": 20}),
            content_type="application/json",
            **_auth(elite_user, "prestataire"),
        )
        self.assertEqual(r_term_fail.status_code, 400)
        self.assertEqual(r_term_fail.json()["error"], "diaspora_video_360_required")

        r_term_ok = self.http.post(
            f"/api/prestataire/requests/{ref}/terminer",
            data=json.dumps({
                "video_before_url": "/media/before360.mp4",
                "video_after_url": "/media/after360.mp4",
                "duree_sec": 20,
            }),
            content_type="application/json",
            **_auth(elite_user, "prestataire"),
        )
        self.assertEqual(r_term_ok.status_code, 200)
        res.refresh_from_db()
        delta_h = (res.cloture_countdown_end_at - res.prestation_terminee_at).total_seconds() / 3600
        self.assertGreaterEqual(delta_h, 71.9)

        # Pack Veille Diaspora : souscription + rapport + PDF
        r_sub = self.http.post(
            "/api/client/diaspora-watch/",
            data=json.dumps({"property_label": "Villa Bingerville", "address_label": "Feh Kesse", "monthly_fee_fcfa": 35000}),
            content_type="application/json",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_sub.status_code, 201)
        sub_id = r_sub.json()["subscription_id"]

        r_rep = self.http.post(
            f"/api/prestataire/diaspora-watch/{sub_id}/report/",
            data=json.dumps({"checklist": {"toiture": "OK", "clims": "OK"}, "summary": "Villa saine et securisee"}),
            content_type="application/json",
            **_auth(elite_user, "prestataire"),
        )
        self.assertEqual(r_rep.status_code, 201)
        rep_id = r_rep.json()["report_id"]

        r_pdf = self.http.get(
            f"/api/client/diaspora-watch/report/{rep_id}/pdf/",
            **_auth(self.client_user, "client"),
        )
        self.assertEqual(r_pdf.status_code, 200)
        self.assertEqual(r_pdf["Content-Type"], "application/pdf")

    def test_11_cockpit_finances_and_ecosysteme_render_lot2b(self):
        staff = User.objects.create_user(username="adm_staff_cockpit", password="x", is_staff=True, is_superuser=True)
        self.http.force_login(staff)
        r_fin = self.http.get("/?section=finances")
        self.assertEqual(r_fin.status_code, 200)
        self.assertContains(r_fin, "Grand Livre Immuable")
        self.assertContains(r_fin, "Rapprochement Quincailleries")
        r_eco = self.http.get("/?section=ecosysteme")
        self.assertEqual(r_eco.status_code, 200)
        self.assertContains(r_eco, "Alertes SOS Terrain")
        self.assertContains(r_eco, "Programme Gardiens")
