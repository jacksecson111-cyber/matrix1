from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from core.models import Company
from currencies.models import Currency, CompanyCurrency, ExchangeRate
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
        ExchangeRate.objects.create(
            company=self.company, from_currency=self.usd, to_currency=self.eur,
            rate=Decimal("0.92"), effective_date=date(2026, 1, 1), source="manual",
        )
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

    def test_journal_cannot_be_marked_posted_outside_posting_service(self):
        entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026, 1, 15), description="Direct posting guard")
        entry.status = JournalEntry.Status.POSTED
        with self.assertRaises(ValidationError):
            entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.status, JournalEntry.Status.DRAFT)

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

    def test_journal_uses_latest_exchange_rate_on_or_before_entry_date(self):
        ExchangeRate.objects.create(
            company=self.company, from_currency=self.usd, to_currency=self.eur,
            rate=Decimal("0.95"), effective_date=date(2026, 1, 8), source="manual",
        )
        line = add_journal_line(
            self.entry.pk, self.cash.pk, debit="10", currency_id=self.usd.pk,
        )
        self.assertEqual(line.exchange_rate, Decimal("0.95"))
        self.assertEqual(line.base_debit, Decimal("9.50"))

    def test_journal_rejects_unregistered_or_mismatched_exchange_rate(self):
        with self.assertRaises(ValidationError):
            add_journal_line(
                self.entry.pk, self.cash.pk, debit="10", currency_id=self.usd.pk,
                exchange_rate="0.91",
            )


class AccountingIntegrityRegressionTests(TestCase):
    def setUp(self):
        self.company_a = Company.objects.create(
            code="INT-A", name="Integrity A", country="BE",
            base_currency="EUR", timezone="Europe/Brussels",
        )
        self.company_b = Company.objects.create(
            code="INT-B", name="Integrity B", country="US",
            base_currency="USD", timezone="America/New_York",
        )
        self.year_a = FiscalYear.objects.create(
            company=self.company_a, code="2026", name="FY 2026",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.period_a = AccountingPeriod.objects.create(
            fiscal_year=self.year_a, period_number=1, name="January",
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31),
        )
        self.account_a = Account.objects.create(
            company=self.company_a, code="1000", name="Cash", account_type="asset",
        )
        self.account_b = Account.objects.create(
            company=self.company_b, code="1000", name="Cash", account_type="asset",
        )

    def test_fiscal_year_overlap_is_rejected_within_company(self):
        overlapping = FiscalYear(
            company=self.company_a, code="2026-2", name="Overlapping",
            start_date=date(2026, 6, 1), end_date=date(2027, 5, 31),
        )
        with self.assertRaises(ValidationError):
            overlapping.full_clean()

    def test_other_company_can_use_same_fiscal_dates(self):
        other_year = FiscalYear(
            company=self.company_b, code="2026", name="FY 2026",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        other_year.full_clean()

    def test_period_must_fit_inside_fiscal_year(self):
        period = AccountingPeriod(
            fiscal_year=self.year_a, period_number=2, name="Outside",
            start_date=date(2025, 12, 1), end_date=date(2026, 1, 31),
        )
        with self.assertRaises(ValidationError):
            period.full_clean()

    def test_journal_rejects_another_company_fiscal_year(self):
        year_b = FiscalYear.objects.create(
            company=self.company_b, code="2026", name="FY 2026",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        period_b = AccountingPeriod.objects.create(
            fiscal_year=year_b, period_number=1, name="January",
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31),
        )
        entry = JournalEntry(
            company=self.company_a, fiscal_year=year_b, period=period_b,
            entry_date=date(2026, 1, 10), description="Cross-company attempt",
        )
        with self.assertRaises(ValidationError):
            entry.save()
        self.assertFalse(JournalEntry.objects.filter(description="Cross-company attempt").exists())

    def test_journal_line_rejects_account_from_another_company(self):
        from .models import JournalLine
        entry = JournalEntry.objects.create(
            company=self.company_a, fiscal_year=self.year_a, period=self.period_a,
            entry_date=date(2026, 1, 10), description="Draft",
        )
        line = JournalLine(
            entry=entry, account=self.account_b,
            debit=Decimal("10.00"), base_debit=Decimal("10.00"),
        )
        with self.assertRaises(ValidationError):
            line.full_clean()

    def test_journal_entry_save_rejects_a_closed_period(self):
        self.period_a.status = AccountingPeriod.Status.CLOSED
        self.period_a.save(update_fields=["status", "updated_at"])
        entry = JournalEntry(
            company=self.company_a, fiscal_year=self.year_a, period=self.period_a,
            entry_date=date(2026, 1, 10), description="Late draft",
        )
        with self.assertRaises(ValidationError):
            entry.save()
        self.assertFalse(JournalEntry.objects.filter(description="Late draft").exists())

    def test_journal_line_save_rejects_a_closed_period(self):
        from .models import JournalLine
        entry = JournalEntry.objects.create(
            company=self.company_a, fiscal_year=self.year_a, period=self.period_a,
            entry_date=date(2026, 1, 10), description="Draft before close",
        )
        self.period_a.status = AccountingPeriod.Status.CLOSED
        self.period_a.save(update_fields=["status", "updated_at"])
        line = JournalLine(
            entry=entry, account=self.account_a,
            debit=Decimal("10.00"), base_debit=Decimal("10.00"),
        )
        with self.assertRaises(ValidationError):
            line.save()
        self.assertFalse(JournalLine.objects.filter(entry=entry).exists())

    def test_posted_journal_entry_cannot_be_deleted(self):
        entry = JournalEntry(
            company=self.company_a, fiscal_year=self.year_a, period=self.period_a,
            entry_date=date(2026, 1, 10), description="Posted",
            status=JournalEntry.Status.POSTED, entry_number=1,
        )
        entry._posting_authorized = True
        entry.save()
        with self.assertRaises(ValidationError):
            entry.delete()
        self.assertTrue(JournalEntry.objects.filter(pk=entry.pk).exists())

    def test_posted_journal_entry_cannot_be_updated(self):
        entry = JournalEntry(
            company=self.company_a, fiscal_year=self.year_a, period=self.period_a,
            entry_date=date(2026, 1, 10), description="Posted",
            status=JournalEntry.Status.POSTED, entry_number=1,
        )
        entry._posting_authorized = True
        entry.save()
        entry.description = "Tampered"
        with self.assertRaises(ValidationError):
            entry.save()

    def test_posted_journal_lines_cannot_be_updated_or_deleted(self):
        from .models import JournalLine
        entry = JournalEntry.objects.create(
            company=self.company_a, fiscal_year=self.year_a, period=self.period_a,
            entry_date=date(2026, 1, 10), description="Draft",
        )
        line = JournalLine.objects.create(
            entry=entry, account=self.account_a,
            debit=Decimal("10.00"), base_debit=Decimal("10.00"),
        )
        entry.status = JournalEntry.Status.POSTED
        entry.entry_number = 1
        entry._posting_authorized = True
        entry.save()
        line.description = "Tampered"
        with self.assertRaises(ValidationError):
            line.save()
        with self.assertRaises(ValidationError):
            line.delete()
