from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.db.models import Sum
from django.urls import reverse
from core.models import Company, CompanyMembership

class CompanyIsolationViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="alice", password="test-password-123")
        self.other = User.objects.create_user(username="bob", password="test-password-123")
        self.visible = Company.objects.create(code="A1", name="Visible Co", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.hidden = Company.objects.create(code="B1", name="Hidden Co", country="BE", base_currency="EUR")
        CompanyMembership.objects.create(company=self.visible, user=self.user, role=CompanyMembership.VIEWER)
        CompanyMembership.objects.create(company=self.hidden, user=self.other, role=CompanyMembership.OWNER)

    def test_user_sees_only_member_companies(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("dashboard:companies"))
        self.assertContains(response, "Visible Co")
        self.assertNotContains(response, "Hidden Co")

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(reverse("dashboard:companies"))
        self.assertEqual(response.status_code, 302)


from datetime import date

from accounting.models import Account, AccountingPeriod, FiscalYear, JournalEntry
from accounting.services import add_journal_line, post_journal_entry
from parties.models import Party
from audit.models import AuditLog


class CompanyViewIsolationTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.member = User.objects.create_user(username="company_a_user", password="Strong-test-pass-928!")
        self.outsider = User.objects.create_user(username="outsider", password="Strong-test-pass-928!")
        self.viewer = User.objects.create_user(username="viewer", password="Strong-test-pass-928!")
        self.company_a = Company.objects.create(
            code="ISO-A", name="Company A", country="BE",
            base_currency="EUR", timezone="Europe/Brussels",
        )
        self.company_b = Company.objects.create(
            code="ISO-B", name="Company B", country="US",
            base_currency="USD", timezone="America/New_York",
        )
        CompanyMembership.objects.create(company=self.company_a, user=self.member, role=CompanyMembership.OWNER)
        CompanyMembership.objects.create(company=self.company_a, user=self.viewer, role=CompanyMembership.VIEWER)
        Account.objects.create(company=self.company_b, code="1000", name="Private cash", account_type="asset")
        Party.objects.create(company=self.company_b, code="P-1", name="Private party", kind=Party.Kind.CUSTOMER)
        year = FiscalYear.objects.create(
            company=self.company_b, code="2026", name="2026",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        period = AccountingPeriod.objects.create(
            fiscal_year=year, period_number=1, name="January",
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31),
        )
        self.entry_b = JournalEntry.objects.create(
            company=self.company_b, fiscal_year=year, period=period,
            entry_date=date(2026, 1, 10), description="Private journal",
        )
        AuditLog.objects.create(
            company=self.company_a, user=self.member, action=AuditLog.Action.UPDATE,
            entity_type="Account", object_id="7", object_label="Sensitive audit entry",
            changes={"field": {"old": "A", "new": "B"}}, reason="test",
        )

    def test_viewer_cannot_read_company_audit_log(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse("dashboard:company_overview", args=[self.company_a.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Sensitive audit entry")

    def test_owner_can_read_company_audit_log(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("dashboard:company_overview", args=[self.company_a.pk]))
        self.assertContains(response, "Sensitive audit entry")

    def test_non_member_cannot_open_another_company_pages(self):
        self.client.force_login(self.outsider)
        paths = [
            reverse("dashboard:company_overview", args=[self.company_b.pk]),
            reverse("dashboard:accounts", args=[self.company_b.pk]),
            reverse("dashboard:parties", args=[self.company_b.pk]),
            reverse("dashboard:journals", args=[self.company_b.pk]),
            reverse("dashboard:journal_detail", args=[self.company_b.pk, self.entry_b.pk]),
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_member_cannot_use_another_company_journal_id(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("dashboard:journal_detail", args=[self.company_a.pk, self.entry_b.pk]))
        self.assertEqual(response.status_code, 404)

    def test_viewer_cannot_create_accounts_parties_or_journals(self):
        self.client.force_login(self.viewer)
        cases = [
            (reverse("dashboard:accounts", args=[self.company_a.pk]), {"code": "1000", "name": "Blocked", "account_type": "asset"}),
            (reverse("dashboard:parties", args=[self.company_a.pk]), {"code": "P-1", "name": "Blocked", "kind": "customer"}),
            (reverse("dashboard:journals", args=[self.company_a.pk]), {}),
        ]
        for path, data in cases:
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, data).status_code, 403)

    def test_owner_can_open_only_their_company(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("dashboard:company_overview", args=[self.company_a.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("dashboard:company_overview", args=[self.company_b.pk])).status_code, 404)

    def test_superuser_can_access_company_for_platform_support(self):
        admin = get_user_model().objects.create_superuser(
            username="platform_admin", email="admin@example.test", password="Strong-test-pass-928!",
        )
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse("dashboard:company_overview", args=[self.company_b.pk])).status_code, 200)


from currencies.models import Currency, CompanyCurrency


class CompanyCreationWorkflowTests(TestCase):
    def test_invalid_timezone_is_rejected_without_creating_company(self):
        user = get_user_model().objects.create_user(
            username="timezone_owner", password="Strong-test-pass-928!",
        )
        currency = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        self.client.force_login(user)
        response = self.client.post(reverse("dashboard:company_create"), {
            "code": "BAD-TZ",
            "name": "Invalid timezone company",
            "country": "US",
            "base_currency": currency.code,
            "timezone": "Mars/Olympus",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Company.objects.filter(code="BAD-TZ").exists())
        self.assertContains(response, "منطقة زمنية صحيحة")

    def test_owner_can_create_an_isolated_company_with_financial_periods(self):
        user = get_user_model().objects.create_user(
            username="first_owner", password="Strong-test-pass-928!",
        )
        currency = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        self.client.force_login(user)

        response = self.client.post(reverse("dashboard:company_create"), {
            "code": "FIN-IT-01",
            "name": "شركة اختبار أوروبية",
            "country": "IT",
            "base_currency": currency.code,
            "timezone": "Europe/Rome",
            "legal_name": "FINORA Test SRL",
            "tax_number": "TEST-IT-001",
        })

        company = Company.objects.get(code="FIN-IT-01")
        self.assertRedirects(
            response,
            reverse("dashboard:company_overview", args=[company.pk]),
        )
        self.assertTrue(
            CompanyMembership.objects.filter(
                company=company, user=user, role=CompanyMembership.OWNER, is_active=True,
            ).exists()
        )
        self.assertTrue(
            CompanyCurrency.objects.filter(
                company=company, currency=currency, is_enabled=True, is_default=True,
            ).exists()
        )
        fiscal_year = FiscalYear.objects.get(company=company)
        self.assertEqual(fiscal_year.periods.count(), 12)
        self.assertEqual(fiscal_year.start_date, date(date.today().year, 1, 1))
        self.assertEqual(fiscal_year.end_date, date(date.today().year, 12, 31))


from currencies.models import ExchangeRate


class CompanyCurrencyManagementViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="currency_owner", password="Strong-test-pass-928!")
        self.viewer = User.objects.create_user(username="currency_viewer", password="Strong-test-pass-928!")
        self.company = Company.objects.create(
            code="CUR-A", name="Currency Company", country="IT",
            base_currency="EUR", timezone="Europe/Rome",
        )
        self.other_company = Company.objects.create(
            code="CUR-B", name="Other Currency Company", country="BE",
            base_currency="EUR", timezone="Europe/Brussels",
        )
        CompanyMembership.objects.create(company=self.company, user=self.owner, role=CompanyMembership.OWNER)
        CompanyMembership.objects.create(company=self.company, user=self.viewer, role=CompanyMembership.VIEWER)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو")
        self.usd = Currency.objects.create(code="USD", name_ar="دولار")
        self.syp = Currency.objects.create(code="SYP", name_ar="ليرة سورية")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_default=True)
        CompanyCurrency.objects.create(company=self.company, currency=self.usd)
        CompanyCurrency.objects.create(company=self.other_company, currency=self.eur, is_default=True)

    def test_owner_can_view_currency_page(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("dashboard:company_currencies", args=[self.company.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "العملات وأسعار الصرف")
        self.assertContains(response, "EUR")
        self.assertNotContains(response, "Other Currency Company")

    def test_viewer_cannot_enable_currency(self):
        self.client.force_login(self.viewer)
        response = self.client.post(reverse("dashboard:company_currencies", args=[self.company.pk]), {
            "action": "enable_currency", "currency": self.syp.pk,
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(CompanyCurrency.objects.filter(company=self.company, currency=self.syp).exists())

    def test_owner_can_enable_currency_and_add_company_scoped_rate(self):
        self.client.force_login(self.owner)
        url = reverse("dashboard:company_currencies", args=[self.company.pk])
        enabled = self.client.post(url, {"action": "enable_currency", "currency": self.syp.pk})
        self.assertEqual(enabled.status_code, 302)
        self.assertTrue(CompanyCurrency.objects.filter(company=self.company, currency=self.syp, is_enabled=True).exists())
        response = self.client.post(url, {
            "action": "add_rate", "from_currency": self.usd.pk,
            "to_currency": self.eur.pk, "rate": "0.9200000000",
            "effective_date": "2026-12-30",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(ExchangeRate.objects.filter(
            company=self.company, from_currency=self.usd, to_currency=self.eur,
            effective_date=date(2026, 12, 30), rate=Decimal("0.9200000000"),
        ).exists())
        self.assertFalse(ExchangeRate.objects.filter(company=self.other_company).exists())

    def test_duplicate_daily_rate_does_not_overwrite_existing_rate(self):
        existing = ExchangeRate.objects.create(
            company=self.company, from_currency=self.usd, to_currency=self.eur,
            rate="0.9100000000", effective_date=date(2026, 12, 30),
        )
        self.client.force_login(self.owner)
        response = self.client.post(reverse("dashboard:company_currencies", args=[self.company.pk]), {
            "action": "add_rate", "from_currency": self.usd.pk,
            "to_currency": self.eur.pk, "rate": "0.9200000000",
            "effective_date": "2026-12-30",
        })
        self.assertEqual(response.status_code, 302)
        existing.refresh_from_db()
        self.assertEqual(existing.rate, Decimal("0.9100000000"))
        self.assertEqual(ExchangeRate.objects.filter(company=self.company).count(), 1)


class TrialBalanceReportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="trial-owner", password="Strong-test-pass-928!")
        self.company = Company.objects.create(code="TB-01", name="Trial Balance Co", country="IT", base_currency="EUR", timezone="Europe/Rome")
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.OWNER)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        self.cash = Account.objects.create(company=self.company, code="1000", name="Cash", account_type="asset")
        self.revenue = Account.objects.create(company=self.company, code="4000", name="Revenue", account_type="revenue")
        self.year = FiscalYear.objects.create(company=self.company, code="2026", name="2026", start_date=date(2026,1,1), end_date=date(2026,12,31))
        self.period = AccountingPeriod.objects.create(fiscal_year=self.year, period_number=1, name="January", start_date=date(2026,1,1), end_date=date(2026,1,31))

    def test_trial_balance_uses_only_posted_company_lines_and_exports(self):
        entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,10), description="Posted test")
        add_journal_line(entry.pk, self.cash.pk, debit="75")
        add_journal_line(entry.pk, self.revenue.pk, credit="75")
        post_journal_entry(entry.pk, self.user)
        draft = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,11), description="Draft excluded")
        add_journal_line(draft.pk, self.cash.pk, debit="900")
        add_journal_line(draft.pk, self.revenue.pk, credit="900")
        self.client.force_login(self.user)
        url = reverse("dashboard:trial_balance", args=[self.company.pk])
        response = self.client.get(url, {"from": "2026-01-01", "to": "2026-12-31"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 2)
        self.assertEqual(response.context["totals"]["period_debit"], Decimal("75.0000"))
        self.assertEqual(response.context["totals"]["period_credit"], Decimal("75.0000"))
        excel = self.client.get(reverse("dashboard:trial_balance_export_excel", args=[self.company.pk]), {"to": "2026-12-31"})
        word = self.client.get(reverse("dashboard:trial_balance_export_word", args=[self.company.pk]), {"to": "2026-12-31"})
        self.assertEqual(excel.status_code, 200)
        self.assertIn("spreadsheetml", excel["Content-Type"])
        self.assertEqual(word.status_code, 200)
        self.assertIn("wordprocessingml", word["Content-Type"])

    def test_non_member_cannot_open_trial_balance(self):
        outsider = get_user_model().objects.create_user(username="trial-outsider", password="Strong-test-pass-928!")
        self.client.force_login(outsider)
        response = self.client.get(reverse("dashboard:trial_balance", args=[self.company.pk]))
        self.assertEqual(response.status_code, 404)


    def test_general_ledger_opening_balance_and_company_scoped_exports(self):
        entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,10), description="Ledger opening")
        add_journal_line(entry.pk, self.cash.pk, debit="75")
        add_journal_line(entry.pk, self.revenue.pk, credit="75")
        post_journal_entry(entry.pk, self.user)
        self.client.force_login(self.user)
        url = reverse("dashboard:general_ledger", args=[self.company.pk])
        response = self.client.get(url, {"account": self.cash.pk, "from": "2026-01-11", "to": "2026-12-31"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["opening"], Decimal("75.0000"))
        self.assertEqual(response.context["closing"], Decimal("75.0000"))
        for file_type, content_type in [
            ("excel", "spreadsheetml"),
            ("word", "wordprocessingml"),
        ]:
            exported = self.client.get(
                reverse("dashboard:general_ledger_export", args=[self.company.pk, file_type]),
                {"account": self.cash.pk, "to": "2026-12-31"},
            )
            self.assertEqual(exported.status_code, 200)
            self.assertIn(content_type, exported["Content-Type"])
        outsider = get_user_model().objects.create_user(username="ledger-outsider", password="Strong-test-pass-928!")
        self.client.force_login(outsider)
        denied = self.client.get(url, {"account": self.cash.pk, "to": "2026-12-31"})
        self.assertEqual(denied.status_code, 404)


    def test_income_statement_calculates_revenue_expense_and_net_profit(self):
        sales_entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,12), description="Sales")
        add_journal_line(sales_entry.pk, self.cash.pk, debit="75")
        add_journal_line(sales_entry.pk, self.revenue.pk, credit="75")
        post_journal_entry(sales_entry.pk, self.user)
        expense_account = Account.objects.create(company=self.company, code="5000", name="Office expense", account_type="expense")
        expense_entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,13), description="Expense")
        add_journal_line(expense_entry.pk, expense_account.pk, debit="25")
        add_journal_line(expense_entry.pk, self.cash.pk, credit="25")
        post_journal_entry(expense_entry.pk, self.user)
        self.client.force_login(self.user)
        url = reverse("dashboard:income_statement", args=[self.company.pk])
        response = self.client.get(url, {"from": "2026-01-01", "to": "2026-01-31"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_revenue"], Decimal("75.0000"))
        self.assertEqual(response.context["total_expenses"], Decimal("25.0000"))
        self.assertEqual(response.context["net_profit"], Decimal("50.0000"))
        for file_type, content_type in [("excel", "spreadsheetml"), ("word", "wordprocessingml")]:
            exported = self.client.get(
                reverse("dashboard:income_statement_export", args=[self.company.pk, file_type]),
                {"from": "2026-01-01", "to": "2026-01-31"},
            )
            self.assertEqual(exported.status_code, 200)
            self.assertIn(content_type, exported["Content-Type"])


    def test_balance_sheet_includes_cumulative_profit_and_exports(self):
        sales_entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,12), description="Sales")
        add_journal_line(sales_entry.pk, self.cash.pk, debit="75")
        add_journal_line(sales_entry.pk, self.revenue.pk, credit="75")
        post_journal_entry(sales_entry.pk, self.user)
        expense_account = Account.objects.create(company=self.company, code="5000", name="Office expense", account_type="expense")
        expense_entry = JournalEntry.objects.create(company=self.company, fiscal_year=self.year, period=self.period, entry_date=date(2026,1,13), description="Expense")
        add_journal_line(expense_entry.pk, expense_account.pk, debit="25")
        add_journal_line(expense_entry.pk, self.cash.pk, credit="25")
        post_journal_entry(expense_entry.pk, self.user)
        self.client.force_login(self.user)
        url = reverse("dashboard:balance_sheet", args=[self.company.pk])
        response = self.client.get(url, {"to": "2026-01-31"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_assets"], Decimal("50.0000"))
        self.assertEqual(response.context["net_profit"], Decimal("50.0000"))
        self.assertEqual(response.context["total_liabilities_equity"], Decimal("50.0000"))
        for file_type, content_type in [("excel", "spreadsheetml"), ("word", "wordprocessingml")]:
            exported = self.client.get(
                reverse("dashboard:balance_sheet_export", args=[self.company.pk, file_type]),
                {"to": "2026-01-31"},
            )
            self.assertEqual(exported.status_code, 200)
            self.assertIn(content_type, exported["Content-Type"])



class FiscalYearClosingWorkflowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="year-close-owner", password="Strong-test-pass-928!",
        )
        self.company = Company.objects.create(
            code="CLOSE-01", name="Closing Company", country="IT",
            base_currency="EUR", timezone="Europe/Rome",
        )
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.OWNER)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        self.cash = Account.objects.create(company=self.company, code="1000", name="Cash", account_type="asset")
        self.revenue = Account.objects.create(company=self.company, code="4000", name="Revenue", account_type="revenue")
        self.expense = Account.objects.create(company=self.company, code="5000", name="Expense", account_type="expense")
        self.retained = Account.objects.create(company=self.company, code="3000", name="Retained earnings", account_type="equity")
        self.year = FiscalYear.objects.create(
            company=self.company, code="2026", name="FY 2026",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.january = AccountingPeriod.objects.create(
            fiscal_year=self.year, period_number=1, name="January",
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31),
        )
        self.final_period = AccountingPeriod.objects.create(
            fiscal_year=self.year, period_number=12, name="February–December",
            start_date=date(2026, 2, 1), end_date=date(2026, 12, 31),
        )

    def _post_pair(self, description, debit_account, credit_account, amount, entry_date):
        entry = JournalEntry.objects.create(
            company=self.company, fiscal_year=self.year, period=self.january,
            entry_date=entry_date, description=description,
        )
        add_journal_line(entry.pk, debit_account.pk, debit=str(amount))
        add_journal_line(entry.pk, credit_account.pk, credit=str(amount))
        post_journal_entry(entry.pk, self.user)
        return entry

    def test_close_year_posts_balanced_closing_entry_and_carries_profit_to_equity(self):
        self._post_pair("Sales", self.cash, self.revenue, "75", date(2026, 1, 12))
        self._post_pair("Expense", self.expense, self.cash, "25", date(2026, 1, 13))
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("dashboard:fiscal_year_close", args=[self.company.pk, self.year.pk]),
            {"retained_earnings_account": self.retained.pk},
        )
        self.assertRedirects(response, reverse("dashboard:company_overview", args=[self.company.pk]))
        self.year.refresh_from_db()
        self.assertEqual(self.year.status, FiscalYear.Status.CLOSED)
        self.assertFalse(AccountingPeriod.objects.filter(fiscal_year=self.year, status=AccountingPeriod.Status.OPEN).exists())
        closing = JournalEntry.objects.get(fiscal_year=self.year, reference="FINORA-YEAR-CLOSE:2026")
        self.assertEqual(closing.status, JournalEntry.Status.POSTED)
        totals = closing.lines.aggregate(debit=Sum("base_debit"), credit=Sum("base_credit"))
        self.assertEqual(totals["debit"], Decimal("75.0000"))
        self.assertEqual(totals["credit"], Decimal("75.0000"))
        retained_line = closing.lines.get(account=self.retained)
        self.assertEqual(retained_line.base_credit, Decimal("50.0000"))
        self.assertEqual(AuditLog.objects.filter(company=self.company, entity_type="FiscalYear").count(), 1)

        from dashboard.views import _balance_sheet_data, _income_statement_data
        assets, liabilities, equity, total_assets, total_liabilities, total_equity, net_profit = _balance_sheet_data(self.company, date(2026, 12, 31))
        self.assertEqual(net_profit, Decimal("0"))
        self.assertEqual(total_equity, Decimal("50.0000"))
        self.assertEqual(total_assets, Decimal("50.0000"))
        revenues, expenses, revenue_total, expense_total, operating_profit = _income_statement_data(self.company, date(2026, 1, 1), date(2026, 12, 31))
        self.assertEqual(revenue_total, Decimal("75.0000"))
        self.assertEqual(expense_total, Decimal("25.0000"))
        self.assertEqual(operating_profit, Decimal("50.0000"))

    def test_period_cannot_close_while_draft_journals_remain(self):
        draft = JournalEntry.objects.create(
            company=self.company, fiscal_year=self.year, period=self.january,
            entry_date=date(2026, 1, 20), description="Unposted draft",
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("dashboard:accounting_period_close", args=[self.company.pk, self.january.pk]),
        )
        self.assertRedirects(response, reverse("dashboard:company_overview", args=[self.company.pk]))
        self.january.refresh_from_db()
        self.assertEqual(self.january.status, AccountingPeriod.Status.OPEN)
        self.assertTrue(JournalEntry.objects.filter(pk=draft.pk, status=JournalEntry.Status.DRAFT).exists())

    def test_year_close_rejects_retained_account_from_another_company(self):
        other = Company.objects.create(code="CLOSE-02", name="Other", country="BE", base_currency="EUR")
        foreign_retained = Account.objects.create(company=other, code="3000", name="Foreign equity", account_type="equity")
        self.client.force_login(self.user)
        self.client.post(
            reverse("dashboard:fiscal_year_close", args=[self.company.pk, self.year.pk]),
            {"retained_earnings_account": foreign_retained.pk},
        )
        self.year.refresh_from_db()
        self.assertEqual(self.year.status, FiscalYear.Status.OPEN)
        self.assertFalse(JournalEntry.objects.filter(fiscal_year=self.year, reference__startswith="FINORA-YEAR-CLOSE:").exists())

    def test_reopening_year_requires_periods_to_be_reopened_from_last_to_first(self):
        self.year.status = FiscalYear.Status.CLOSED
        self.year.save(update_fields=["status", "updated_at"])
        self.january.status = AccountingPeriod.Status.CLOSED
        self.january.save(update_fields=["status", "updated_at"])
        self.final_period.status = AccountingPeriod.Status.CLOSED
        self.final_period.save(update_fields=["status", "updated_at"])
        self.client.force_login(self.user)
        self.client.post(reverse("dashboard:fiscal_year_reopen", args=[self.company.pk, self.year.pk]))
        self.year.refresh_from_db()
        self.assertEqual(self.year.status, FiscalYear.Status.OPEN)
        blocked = self.client.post(reverse("dashboard:accounting_period_reopen", args=[self.company.pk, self.january.pk]))
        self.assertRedirects(blocked, reverse("dashboard:company_overview", args=[self.company.pk]))
        self.january.refresh_from_db()
        self.assertEqual(self.january.status, AccountingPeriod.Status.CLOSED)
        self.client.post(reverse("dashboard:accounting_period_reopen", args=[self.company.pk, self.final_period.pk]))
        self.final_period.refresh_from_db()
        self.assertEqual(self.final_period.status, AccountingPeriod.Status.OPEN)
