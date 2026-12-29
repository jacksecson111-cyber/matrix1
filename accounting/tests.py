from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from core.models import Company
from currencies.models import Currency, CompanyCurrency
from audit.models import AuditLog
from .models import Account, FiscalYear, AccountingPeriod, JournalEntry
from .services import add_journal_line, post_journal_entry


class JournalEngineTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="bookkeeper", password="test-pass-123")
        self.eur = Currency.objects.create(code="EUR", name_ar="اليورو", name_en="Euro", decimal_places=2)
        self.usd = Currency.objects.create(code="USD", name_ar="الدولار", name_en="US Dollar", decimal_places=2)
        self.company = Company.objects.create(code="JRN-A", name="Company A", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.other_company = Company.objects.create(code="JRN-B", name="Company B", country="US", base_currency="USD", timezone="America/New_York")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        CompanyCurrency.objects.create(company=self.company, currency=self.usd, is_enabled=True)
        self.cash = Account.objects.create(company=self.company, code="1000", name="Cash", account_type="asset")
        self.sales = Account.objects.create(company=self.company, code="4000", name="Sales", account_type="revenue")
        self.foreign_account = Account.objects.create(company=self.other_company, code="1000", name="Other cash", account_type="asset")
        self.year = FiscalYear.objects.create(company=self.company, code="2026", name="2026", start_date=date(2026,1,1), end_date=date(2026,12,31))
        self.period = AccountingPeriod.objects.create(fiscal_year=self.year, period_number=1, name="January", start_date=date(2026,1,1), end_date=date(2026,1,31))
        self.entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,10), description="Test journal")

    def test_company_cannot_use_another_company_account(self):
        with self.assertRaises(ValidationError):
            add_journal_line(self.entry.pk, self.foreign_account.pk, debit="10", currency_id=self.eur.pk)

    def test_balanced_journal_posts_and_creates_audit_log(self):
        add_journal_line(self.entry.pk, self.cash.pk, debit="100", currency_id=self.eur.pk)
        add_journal_line(self.entry.pk, self.sales.pk, credit="100", currency_id=self.eur.pk)
        posted = post_journal_entry(self.entry.pk, self.user)
        self.assertEqual(posted.status, JournalEntry.Status.POSTED)
        self.assertEqual(posted.entry_number, 1)
        self.assertEqual(AuditLog.objects.filter(company=self.company, action=AuditLog.Action.POST).count(), 1)

    def test_unbalanced_journal_is_not_posted(self):
        add_journal_line(self.entry.pk, self.cash.pk, debit="100", currency_id=self.eur.pk)
        add_journal_line(self.entry.pk, self.sales.pk, credit="90", currency_id=self.eur.pk)
        with self.assertRaises(ValidationError):
            post_journal_entry(self.entry.pk, self.user)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.status, JournalEntry.Status.DRAFT)

    def test_foreign_currency_requires_enabled_currency_and_exchange_rate(self):
        line = add_journal_line(self.entry.pk, self.cash.pk, debit="10", currency_id=self.usd.pk, exchange_rate="0.92")
        self.assertEqual(line.exchange_rate, Decimal("0.92"))
        self.assertEqual(line.base_debit, Decimal("9.20"))
