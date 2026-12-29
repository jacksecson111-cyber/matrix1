from datetime import date
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from core.models import Company
from .models import Currency, CompanyCurrency, ExchangeRate

class CompanyCurrencyIsolationTests(TestCase):
    def setUp(self):
        self.one = Company.objects.create(code="CO1", name="Company One", country="SY", base_currency="SYP", timezone="Asia/Damascus")
        self.two = Company.objects.create(code="CO2", name="Company Two", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.usd = Currency.objects.create(code="USD", name_ar="دولار", decimal_places=2)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", decimal_places=2)
        CompanyCurrency.objects.create(company=self.one, currency=self.usd, is_default=True)
        CompanyCurrency.objects.create(company=self.one, currency=self.eur)
        CompanyCurrency.objects.create(company=self.two, currency=self.eur, is_default=True)

    def test_exchange_rates_are_company_scoped(self):
        rate = ExchangeRate(company=self.one, from_currency=self.usd, to_currency=self.eur, rate=Decimal("0.92"), effective_date=date(2026, 12, 29))
        rate.full_clean()
        rate.save()
        self.assertEqual(ExchangeRate.objects.filter(company=self.one).count(), 1)
        self.assertEqual(ExchangeRate.objects.filter(company=self.two).count(), 0)

    def test_currency_not_enabled_for_company_is_rejected(self):
        rate = ExchangeRate(company=self.two, from_currency=self.usd, to_currency=self.eur, rate=Decimal("0.92"), effective_date=date(2026, 12, 29))
        with self.assertRaises(ValidationError):
            rate.full_clean()
