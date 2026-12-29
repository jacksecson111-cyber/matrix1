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


class TemporaryMigrationEndpointTests(TestCase):
    def test_migration_endpoint_shows_secure_form_without_token_in_url(self):
        response = self.client.get('/_internal/migrate/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'type="password"', response.content)
        self.assertIn(b'method="post"', response.content)

    def test_migration_endpoint_rejects_missing_token(self):
        response = self.client.post('/_internal/migrate/', {})
        self.assertEqual(response.status_code, 403)
