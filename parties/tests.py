from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from core.models import Company
from .models import Party

class PartyIsolationTests(TestCase):
    def test_party_codes_are_scoped_to_company(self):
        a = Company.objects.create(code="PA", name="A", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        b = Company.objects.create(code="PB", name="B", country="SY", base_currency="SYP", timezone="Asia/Damascus")
        Party.objects.create(company=a, code="C001", name="Customer A", kind=Party.Kind.CUSTOMER)
        Party.objects.create(company=b, code="C001", name="Customer B", kind=Party.Kind.CUSTOMER)
        self.assertEqual(Party.objects.filter(code="C001").count(), 2)

    def test_duplicate_party_code_in_same_company_is_rejected(self):
        company = Company.objects.create(code="PC", name="C", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        Party.objects.create(company=company, code="C001", name="One", kind=Party.Kind.CUSTOMER)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Party.objects.create(company=company, code="C001", name="Two", kind=Party.Kind.SUPPLIER)
