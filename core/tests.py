from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from .models import Company, CompanyMembership

class CompanyMembershipTests(TestCase):
    def test_company_membership_is_unique_per_user(self):
        user = get_user_model().objects.create_user(username="owner", password="safe-test-password")
        company = Company.objects.create(code="ACME", name="Acme", country="BE", base_currency="EUR")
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
