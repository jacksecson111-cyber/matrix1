from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from .models import Company, CompanyMembership, Branch

class CompanyMembershipTests(TestCase):
    def test_company_membership_is_unique_per_user(self):
        user = get_user_model().objects.create_user(username="owner", password="safe-test-password")
        company = Company.objects.create(code="ACME", name="Acme", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        CompanyMembership.objects.create(company=company, user=user, role=CompanyMembership.OWNER)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CompanyMembership.objects.create(company=company, user=user, role=CompanyMembership.ADMIN)


class HealthEndpointTests(TestCase):
    def test_health_endpoint_is_database_independent(self):
        response = self.client.get('/health/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')
        self.assertEqual(response.json()['application'], 'FINORA')
        self.assertIn('database_configured', response.json())


    def test_readiness_requires_postgresql(self):
        response = self.client.get('/health/ready/')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['status'], 'not_ready')
        self.assertEqual(response.json()['reason'], 'postgresql_not_configured')


class BranchIsolationTests(TestCase):
    def setUp(self):
        self.one = Company.objects.create(code="BR1", name="First", country="SY", base_currency="SYP", timezone="Asia/Damascus")
        self.two = Company.objects.create(code="BR2", name="Second", country="BE", base_currency="EUR", timezone="Europe/Brussels")

    def test_branch_codes_are_unique_per_company_not_globally(self):
        Branch.objects.create(company=self.one, code="MAIN", name="Main")
        Branch.objects.create(company=self.two, code="MAIN", name="Main")
        self.assertEqual(Branch.objects.filter(code="MAIN").count(), 2)

    def test_company_cannot_have_two_head_offices(self):
        Branch.objects.create(company=self.one, code="HQ1", name="HQ 1", is_head_office=True)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Branch.objects.create(company=self.one, code="HQ2", name="HQ 2", is_head_office=True)


class FirstOwnerBootstrapTests(TestCase):
    def setUp(self):
        import os
        self.env = os.environ.get("FINORA_BOOTSTRAP_TOKEN")
        os.environ["FINORA_BOOTSTRAP_TOKEN"] = "test-bootstrap-token"
        self.addCleanup(self._restore_token)

    def _restore_token(self):
        import os
        if self.env is None:
            os.environ.pop("FINORA_BOOTSTRAP_TOKEN", None)
        else:
            os.environ["FINORA_BOOTSTRAP_TOKEN"] = self.env

    def test_setup_page_requires_configured_token(self):
        response = self.client.get("/_setup/first-owner/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "MidoA25")

    def test_invalid_token_does_not_create_user(self):
        response = self.client.post("/_setup/first-owner/", {
            "username": "MidoA25",
            "setup_token": "wrong-token",
            "password": "A-very-Strong-Password-928!",
            "password_confirm": "A-very-Strong-Password-928!",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username="MidoA25").exists())

    def test_successful_setup_creates_one_superuser_and_closes_route(self):
        password = "Violet!River!Secure!9284"
        response = self.client.post("/_setup/first-owner/", {
            "username": "MidoA25",
            "email": "",
            "setup_token": "test-bootstrap-token",
            "password": password,
            "password_confirm": password,
        })
        self.assertEqual(response.status_code, 302)
        owner = get_user_model().objects.get(username="MidoA25")
        self.assertTrue(owner.is_superuser)
        self.assertTrue(owner.is_staff)
        self.assertTrue(owner.check_password(password))
        self.assertEqual(self.client.get("/_setup/first-owner/").status_code, 410)


from datetime import date, datetime, timezone as datetime_timezone
from unittest.mock import patch
from .utils import company_today


class CompanyLocalDateTests(TestCase):
    def test_company_local_date_crosses_utc_year_boundary(self):
        company = Company(timezone="Europe/Paris")
        utc_now = datetime(2026, 12, 31, 23, 30, tzinfo=datetime_timezone.utc)
        with patch("core.utils.timezone.now", return_value=utc_now):
            self.assertEqual(company_today(company), date(2027, 1, 1))

    def test_company_local_date_uses_damascus_offset(self):
        company = Company(timezone="Asia/Damascus")
        utc_now = datetime(2026, 12, 31, 22, 30, tzinfo=datetime_timezone.utc)
        with patch("core.utils.timezone.now", return_value=utc_now):
            self.assertEqual(company_today(company), date(2027, 1, 1))
