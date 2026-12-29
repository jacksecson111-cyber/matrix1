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
