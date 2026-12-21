from io import StringIO
import time

from django.contrib.auth.models import User
from django.core import signing
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase

from adminpanel.auth import TOKEN_SALT, create_token, verify_token
from adminpanel.models import (
    Category,
    PrestataireAvailabilitySlot,
    Provider,
    Reservation,
    UserProfile,
)


class RenderLogsFixesTests(TestCase):
    def setUp(self):
        self.cat = Category.objects.create(nom="Plomberie", actif=True)
        self.admin = User.objects.create_superuser("boss", "boss@babifix.ci", "StrongPass!2026")
        UserProfile.objects.create(user=self.admin, role=UserProfile.Role.ADMIN)
        self.pro_user = User.objects.create_user("pro1", "pro1@babifix.ci", "StrongPass!2026")
        UserProfile.objects.create(user=self.pro_user, role=UserProfile.Role.PRESTATAIRE)
        self.provider = Provider.objects.create(
            user=self.pro_user,
            nom="Kouassi Test",
            specialite="Plomberie",
            category=self.cat,
            statut=Provider.Status.VALID,
            disponible=True,
        )
        PrestataireAvailabilitySlot.objects.create(
            provider=self.provider,
            jour_semaine=0,  # lundi (2026-12-28 est un lundi)
            heure_debut="08:00:00",
            heure_fin="18:00:00",
            actif=True,
        )
        self.cli_user = User.objects.create_user("cli1", "cli1@babifix.ci", "StrongPass!2026")
        UserProfile.objects.create(user=self.cli_user, role=UserProfile.Role.CLIENT)
        self.cli_token = create_token(self.cli_user.id, "client")

    def test_check_provider_availability_no_name_error_and_parses_time(self):
        c = Client()
        resp = c.get(
            f"/api/client/check-provider-availability?provider_id={self.provider.id}&date=2026-12-28&time=14:30",
            HTTP_AUTHORIZATION=f"Bearer {self.cli_token}",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["available"])

    def test_verify_token_expired_signing_returns_none_cleanly(self):
        expired = signing.dumps(
            {
                "uid": self.cli_user.id,
                "role": "client",
                "iat": int(time.time()) - 900000,
                "exp": int(time.time()) - 1000,
            },
            salt=TOKEN_SALT,
        )
        self.assertIsNone(verify_token(expired))
        self.assertIsNone(verify_token("not-a-valid-token"))

    def test_reset_babifix_data_dry_run_and_confirm(self):
        Reservation.objects.create(
            reference="RES-TEST-01",
            client="Client Test",
            client_user=self.cli_user,
            prestataire=self.provider.nom,
            assigned_provider=self.provider,
            statut="En attente",
            montant=10000,
        )
        with self.assertRaises(CommandError):
            call_command("reset_babifix_data")

        out = StringIO()
        call_command("reset_babifix_data", "--dry-run", stdout=out)
        self.assertEqual(Reservation.objects.count(), 1)
        self.assertEqual(Provider.objects.count(), 1)

        out2 = StringIO()
        call_command("reset_babifix_data", "--confirm-reset", stdout=out2)
        self.assertEqual(Reservation.objects.count(), 0)
        self.assertEqual(Provider.objects.count(), 0)
        # Superuser & catalogue conserves par defaut
        self.assertTrue(User.objects.filter(username="boss").exists())
        self.assertEqual(Category.objects.count(), 1)
