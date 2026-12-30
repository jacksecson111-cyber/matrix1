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
        self.syp = Currency.objects.create(code="SYP", name_ar="ليرة سورية", decimal_places=2)
        self.usd = Currency.objects.create(code="USD", name_ar="دولار", decimal_places=2)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", decimal_places=2)
        CompanyCurrency.objects.create(company=self.one, currency=self.syp, is_default=True)
        CompanyCurrency.objects.create(company=self.one, currency=self.usd)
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

    def test_company_base_currency_must_be_its_default_enabled_currency(self):
        invalid = CompanyCurrency(company=self.one, currency=self.usd, is_default=True)
        with self.assertRaises(ValidationError):
            invalid.full_clean()

    def test_disabled_currency_cannot_be_default(self):
        setting = CompanyCurrency(company=self.one, currency=self.syp, is_enabled=False, is_default=True)
        with self.assertRaises(ValidationError):
            setting.full_clean()

    def test_invalid_default_currency_is_rejected_on_save(self):
        setting = CompanyCurrency(company=self.one, currency=self.usd, is_default=True)
        with self.assertRaises(ValidationError):
            setting.save()
        self.assertFalse(CompanyCurrency.objects.filter(company=self.one, currency=self.usd, is_default=True).exists())

    def test_exchange_rate_for_disabled_company_currency_is_rejected_on_save(self):
        rate = ExchangeRate(
            company=self.two, from_currency=self.usd, to_currency=self.eur,
            rate=Decimal("0.92"), effective_date=date(2026, 12, 29),
        )
        with self.assertRaises(ValidationError):
            rate.save()
        self.assertFalse(ExchangeRate.objects.filter(company=self.two).exists())

    def test_existing_exchange_rate_is_immutable(self):
        rate = ExchangeRate.objects.create(
            company=self.one, from_currency=self.usd, to_currency=self.eur,
            rate=Decimal("0.92"), effective_date=date(2026, 12, 29),
        )
        rate.rate = Decimal("0.95")
        with self.assertRaises(ValidationError):
            rate.save()
        with self.assertRaises(ValidationError):
            rate.delete()
        rate.refresh_from_db()
        self.assertEqual(rate.rate, Decimal("0.92"))
