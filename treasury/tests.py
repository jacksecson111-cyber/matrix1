from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from core.models import Company, CompanyMembership
from accounting.models import Account, FiscalYear, AccountingPeriod, JournalEntry
from currencies.models import Currency, CompanyCurrency, ExchangeRate
from parties.models import Party
from treasury.models import TreasuryAccount, CashTransaction, TreasuryTransfer
from treasury.services import post_cash_transaction


class TreasuryWorkflowTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="treasury_owner", password="Strong-test-pass-928!")
        self.viewer = User.objects.create_user(username="treasury_viewer", password="Strong-test-pass-928!")
        self.outsider = User.objects.create_user(username="treasury_outsider", password="Strong-test-pass-928!")
        self.company = Company.objects.create(
            code="TR-01", name="Treasury Test Co", country="IT",
            base_currency="EUR", timezone="Europe/Rome",
        )
        self.other_company = Company.objects.create(
            code="TR-02", name="Other Treasury Co", country="BE",
            base_currency="EUR", timezone="Europe/Brussels",
        )
        CompanyMembership.objects.create(company=self.company, user=self.owner, role=CompanyMembership.OWNER)
        CompanyMembership.objects.create(company=self.company, user=self.viewer, role=CompanyMembership.VIEWER)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        self.cash_gl = Account.objects.create(company=self.company, code="1000", name="Cash", account_type="asset")
        self.revenue = Account.objects.create(company=self.company, code="4000", name="Revenue", account_type="revenue")
        self.treasury = TreasuryAccount.objects.create(
            company=self.company, name="Main Cash", kind=TreasuryAccount.Kind.CASH,
            gl_account=self.cash_gl, currency=self.eur,
        )
        self.year = FiscalYear.objects.create(
            company=self.company, code="2026", name="2026",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.period = AccountingPeriod.objects.create(
            fiscal_year=self.year, period_number=1, name="January",
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 31),
        )

    def make_movement(self, direction=CashTransaction.Direction.RECEIPT):
        return CashTransaction.objects.create(
            company=self.company, treasury_account=self.treasury,
            counterpart_account=self.revenue, transaction_date=date(2026, 1, 15),
            direction=direction, amount=Decimal("125.0000"),
            description="Test cash movement", created_by=self.owner,
        )

    def test_receipt_posts_balanced_journal_and_locks_transaction(self):
        movement = self.make_movement()
        entry = post_cash_transaction(movement.pk, self.owner)
        movement.refresh_from_db()
        self.assertEqual(movement.status, CashTransaction.Status.POSTED)
        self.assertEqual(movement.journal_entry_id, entry.pk)
        self.assertEqual(entry.status, JournalEntry.Status.POSTED)
        self.assertEqual(entry.lines.count(), 2)
        self.assertEqual(
            sum((line.base_debit for line in entry.lines.all()), Decimal("0")),
            Decimal("125.0000"),
        )
        self.assertEqual(
            sum((line.base_credit for line in entry.lines.all()), Decimal("0")),
            Decimal("125.0000"),
        )
        with self.assertRaises(ValidationError):
            movement.description = "Attempted edit"
            movement.save()
        self.assertEqual(post_cash_transaction(movement.pk, self.owner).pk, entry.pk)

    def test_cash_transaction_cannot_be_marked_posted_directly(self):
        movement = self.make_movement()
        movement.status = CashTransaction.Status.POSTED
        with self.assertRaises(ValidationError):
            movement.save()
        movement.refresh_from_db()
        self.assertEqual(movement.status, CashTransaction.Status.DRAFT)

    def test_payment_posts_opposite_journal_sides(self):
        movement = self.make_movement(CashTransaction.Direction.PAYMENT)
        entry = post_cash_transaction(movement.pk, self.owner)
        treasury_line = entry.lines.get(account=self.cash_gl)
        counterpart_line = entry.lines.get(account=self.revenue)
        self.assertEqual(treasury_line.base_credit, Decimal("125.0000"))
        self.assertEqual(counterpart_line.base_debit, Decimal("125.0000"))

    def test_stale_cash_transaction_instance_cannot_save_or_delete_after_posting(self):
        movement = self.make_movement()
        stale = CashTransaction.objects.get(pk=movement.pk)
        post_cash_transaction(movement.pk, self.owner)
        stale.description = "Stale edit after posting"
        with self.assertRaises(ValidationError):
            stale.save()
        with self.assertRaises(ValidationError):
            stale.delete()
        movement.refresh_from_db()
        self.assertEqual(movement.description, "Test cash movement")
        self.assertEqual(movement.status, CashTransaction.Status.POSTED)

    def test_stale_transfer_instance_cannot_save_or_delete_after_posting(self):
        from treasury.models import TreasuryTransfer
        from treasury.services import post_treasury_transfer
        bank_gl = Account.objects.create(company=self.company, code="1012", name="Stale Guard Bank", account_type="asset")
        bank = TreasuryAccount.objects.create(
            company=self.company, name="Stale Guard Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=bank_gl, currency=self.eur,
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=bank,
            transfer_date=date(2026, 1, 17), amount=Decimal("15"),
            description="Stale transfer guard", created_by=self.owner,
        )
        stale = TreasuryTransfer.objects.get(pk=transfer.pk)
        post_treasury_transfer(transfer.pk, self.owner)
        stale.description = "Stale transfer edit"
        with self.assertRaises(ValidationError):
            stale.save()
        with self.assertRaises(ValidationError):
            stale.delete()
        transfer.refresh_from_db()
        self.assertEqual(transfer.description, "Stale transfer guard")
        self.assertEqual(transfer.status, TreasuryTransfer.Status.POSTED)

    def test_treasury_transfer_cannot_be_marked_posted_directly(self):
        bank_gl = Account.objects.create(company=self.company, code="1013", name="Guard Bank", account_type="asset")
        bank = TreasuryAccount.objects.create(company=self.company, name="Guard Bank", kind=TreasuryAccount.Kind.BANK, gl_account=bank_gl, currency=self.eur)
        transfer = TreasuryTransfer.objects.create(company=self.company, source_account=self.treasury, destination_account=bank, transfer_date=date(2026,1,18), amount=Decimal("10"), description="Direct posting guard", created_by=self.owner)
        transfer.status = TreasuryTransfer.Status.POSTED
        with self.assertRaises(ValidationError):
            transfer.save()
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, TreasuryTransfer.Status.DRAFT)

    def test_cross_company_account_is_rejected(self):
        foreign_account = Account.objects.create(
            company=self.other_company, code="1000", name="Foreign cash", account_type="asset",
        )
        with self.assertRaises(ValidationError):
            CashTransaction.objects.create(
                company=self.company, treasury_account=self.treasury,
                counterpart_account=foreign_account, transaction_date=date(2026, 1, 15),
                direction=CashTransaction.Direction.RECEIPT, amount=Decimal("10"),
                description="Invalid cross-company movement", created_by=self.owner,
            )

    def test_cross_currency_transfer_uses_company_rates_and_posts_balanced_fx_entry(self):
        from treasury.models import TreasuryTransfer, TreasuryAccountingProfile
        from treasury.services import post_treasury_transfer
        usd = Currency.objects.create(code="JPY", name_ar="ين ياباني", name_en="Japanese Yen", decimal_places=0)
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True)
        usd_gl = Account.objects.create(company=self.company, code="1015", name="JPY Bank", account_type="asset")
        gain = Account.objects.create(company=self.company, code="4900", name="FX Gain", account_type="revenue")
        loss = Account.objects.create(company=self.company, code="5900", name="FX Loss", account_type="expense")
        usd_bank = TreasuryAccount.objects.create(
            company=self.company, name="JPY Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=usd_gl, currency=usd,
        )
        ExchangeRate.objects.create(
            company=self.company, from_currency=usd, to_currency=self.eur,
            rate=Decimal("0.9000000000"), effective_date=date(2026, 1, 1),
        )
        TreasuryAccountingProfile.objects.create(
            company=self.company, fx_gain_account=gain, fx_loss_account=loss,
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=usd_bank,
            transfer_date=date(2026, 1, 15), amount=Decimal("100"),
            description="EUR to JPY transfer", created_by=self.owner,
        )
        entry = post_treasury_transfer(transfer.pk, self.owner)
        transfer.refresh_from_db()
        self.assertEqual(transfer.destination_amount, Decimal("111.0000"))
        self.assertEqual(transfer.source_exchange_rate, Decimal("1"))
        self.assertEqual(transfer.destination_exchange_rate, Decimal("0.9000000000"))
        self.assertEqual(entry.lines.get(account=usd_gl).debit, Decimal("111.0000"))
        self.assertEqual(entry.lines.get(account=loss).debit, Decimal("0.1000"))
        self.assertEqual(
            sum((line.base_debit for line in entry.lines.all()), Decimal("0")),
            sum((line.base_credit for line in entry.lines.all()), Decimal("0")),
        )
        ExchangeRate.objects.create(
            company=self.company, from_currency=usd, to_currency=self.eur,
            rate=Decimal("0.9500000000"), effective_date=date(2026, 1, 20),
        )
        self.assertEqual(post_treasury_transfer(transfer.pk, self.owner).pk, entry.pk)
        transfer.refresh_from_db()
        self.assertEqual(transfer.destination_exchange_rate, Decimal("0.9000000000"))


    def test_owner_can_save_company_fx_settings_with_audit_reason(self):
        from audit.models import AuditLog
        gain = Account.objects.create(company=self.company, code="4901", name="Treasury FX Gain", account_type="revenue")
        loss = Account.objects.create(company=self.company, code="5901", name="Treasury FX Loss", account_type="expense")
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("treasury:fx_settings", args=[self.company.pk]),
            {"fx_gain_account": gain.pk, "fx_loss_account": loss.pk, "reason": "تهيئة إعدادات التحويلات متعددة العملات"},
        )
        self.assertEqual(response.status_code, 302)
        from treasury.models import TreasuryAccountingProfile
        profile = TreasuryAccountingProfile.objects.get(company=self.company)
        self.assertEqual(profile.fx_gain_account_id, gain.pk)
        self.assertEqual(profile.fx_loss_account_id, loss.pk)
        audit = AuditLog.objects.get(entity_type="TreasuryAccountingProfile", object_id=str(profile.pk))
        self.assertEqual(audit.reason, "تهيئة إعدادات التحويلات متعددة العملات")

    def test_viewer_cannot_change_treasury_fx_settings(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse("treasury:fx_settings", args=[self.company.pk]))
        self.assertEqual(response.status_code, 403)

    def test_viewer_can_read_but_cannot_create_or_post(self):
        self.client.force_login(self.viewer)
        url = reverse("treasury:home", args=[self.company.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        create = self.client.get(reverse("treasury:account_create", args=[self.company.pk]))
        self.assertEqual(create.status_code, 403)
        movement = self.make_movement()
        post = self.client.post(reverse("treasury:transaction_post", args=[self.company.pk, movement.pk]))
        self.assertEqual(post.status_code, 403)
        movement.refresh_from_db()
        self.assertEqual(movement.status, CashTransaction.Status.DRAFT)

    def test_non_member_cannot_open_another_company_treasury(self):
        self.client.force_login(self.outsider)
        response = self.client.get(reverse("treasury:home", args=[self.company.pk]))
        self.assertEqual(response.status_code, 404)


    def test_treasury_account_uses_unique_gl_and_displays_posted_balance(self):
        with self.assertRaises(ValidationError):
            TreasuryAccount.objects.create(
                company=self.company, name="Duplicate Cash", kind=TreasuryAccount.Kind.CASH,
                gl_account=self.cash_gl, currency=self.eur,
            )
        movement = self.make_movement()
        post_cash_transaction(movement.pk, self.owner)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("treasury:home", args=[self.company.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["accounts"][0].base_balance, Decimal("125.0000"))


    def test_internal_transfer_posts_balanced_entry_and_updates_both_balances(self):
        bank_gl = Account.objects.create(company=self.company, code="1010", name="Bank", account_type="asset")
        bank = TreasuryAccount.objects.create(
            company=self.company, name="Main Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=bank_gl, currency=self.eur, bank_name="Test Bank",
        )
        from treasury.models import TreasuryTransfer
        from treasury.services import post_treasury_transfer
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=bank,
            transfer_date=date(2026, 1, 16), amount=Decimal("40.0000"),
            description="Cash to bank", created_by=self.owner,
        )
        entry = post_treasury_transfer(transfer.pk, self.owner)
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, TreasuryTransfer.Status.POSTED)
        self.assertEqual(entry.status, JournalEntry.Status.POSTED)
        self.assertEqual(entry.lines.count(), 2)
        self.assertEqual(entry.lines.get(account=bank_gl).base_debit, Decimal("40.0000"))
        self.assertEqual(entry.lines.get(account=self.cash_gl).base_credit, Decimal("40.0000"))
        self.client.force_login(self.owner)
        response = self.client.get(reverse("treasury:home", args=[self.company.pk]))
        balances = {row.name: row.base_balance for row in response.context["accounts"]}
        self.assertEqual(balances["Main Cash"], Decimal("-40.0000"))
        self.assertEqual(balances["Main Bank"], Decimal("40.0000"))


    def test_transfer_posting_rejects_disabled_company_currency_without_journal(self):
        from treasury.models import TreasuryTransfer
        from treasury.services import post_treasury_transfer
        jpy = Currency.objects.create(code="JPY", name_ar="ين ياباني", name_en="Japanese Yen")
        company_currency = CompanyCurrency.objects.create(company=self.company, currency=jpy, is_enabled=True)
        jpy_gl = Account.objects.create(company=self.company, code="1031", name="JPY Cash", account_type="asset")
        jpy_account = TreasuryAccount.objects.create(
            company=self.company, name="JPY Cash", kind=TreasuryAccount.Kind.BANK,
            gl_account=jpy_gl, currency=jpy,
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=jpy_account,
            transfer_date=date(2026, 1, 18), amount=Decimal("100"),
            description="Disabled currency must not post", created_by=self.owner,
        )
        CompanyCurrency.objects.filter(pk=company_currency.pk).update(is_enabled=False)
        with self.assertRaises(ValidationError):
            post_treasury_transfer(transfer.pk, self.owner)
        self.assertFalse(JournalEntry.objects.filter(reference=f"FINORA-TRANSFER-{transfer.pk}").exists())
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, TreasuryTransfer.Status.DRAFT)

    def test_cross_currency_transfer_can_be_saved_as_draft_without_posting(self):
        from treasury.models import TreasuryTransfer
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True)
        usd_gl = Account.objects.create(company=self.company, code="1020", name="USD Bank", account_type="asset")
        usd_account = TreasuryAccount.objects.create(
            company=self.company, name="USD Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=usd_gl, currency=usd, bank_name="USD Bank",
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=usd_account,
            transfer_date=date(2026, 1, 16), amount=Decimal("10"),
            description="Cross-currency draft", created_by=self.owner,
        )
        self.assertEqual(transfer.status, TreasuryTransfer.Status.DRAFT)
        self.assertIsNone(transfer.destination_amount)


    def test_treasury_exports_include_internal_transfers(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from docx import Document
        from treasury.models import TreasuryTransfer
        from treasury.services import post_treasury_transfer
        bank_gl = Account.objects.create(company=self.company, code="1010", name="Export Bank", account_type="asset")
        bank = TreasuryAccount.objects.create(
            company=self.company, name="Export Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=bank_gl, currency=self.eur, bank_name="Test Bank",
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=bank,
            transfer_date=date(2026, 1, 16), amount=Decimal("10"),
            description="Export transfer", created_by=self.owner,
        )
        post_treasury_transfer(transfer.pk, self.owner)
        self.client.force_login(self.owner)
        excel = self.client.get(reverse("treasury:transaction_export", args=[self.company.pk, "excel"]))
        self.assertEqual(excel.status_code, 200)
        workbook = load_workbook(BytesIO(excel.content))
        self.assertIn("التحويلات الداخلية", workbook.sheetnames)
        word = self.client.get(reverse("treasury:transaction_export", args=[self.company.pk, "word"]))
        self.assertEqual(word.status_code, 200)
        document = Document(BytesIO(word.content))
        self.assertTrue(any("التحويلات الداخلية" in paragraph.text for paragraph in document.paragraphs))


    def test_statement_matching_requires_exact_posted_transaction_and_reconciles(self):
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import match_statement_line, complete_reconciliation
        movement = self.make_movement()
        post_cash_transaction(movement.pk, self.owner)
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="BANK-2026-01", period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31), opening_balance=Decimal("0"),
            closing_balance=Decimal("125"), created_by=self.owner,
        )
        line = BankStatementLine.objects.create(
            statement=statement, line_date=date(2026, 1, 15),
            description="Customer deposit", amount=Decimal("125"),
        )
        match_statement_line(line.pk, self.owner, transaction_id=movement.pk)
        completed = complete_reconciliation(statement.pk, self.owner)
        self.assertEqual(completed.status, BankStatement.Status.RECONCILED)
        with self.assertRaises(ValidationError):
            completed.reference = "CHANGED"
            completed.save()

    def test_stale_statement_line_cannot_be_changed_or_deleted_after_reconciliation(self):
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import match_statement_line, complete_reconciliation
        movement = self.make_movement()
        post_cash_transaction(movement.pk, self.owner)
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="STALE-LINE-LOCK", period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31), opening_balance=Decimal("0"),
            closing_balance=Decimal("125"), created_by=self.owner,
        )
        line = BankStatementLine.objects.create(
            statement=statement, line_date=date(2026, 1, 15), amount=Decimal("125"),
        )
        stale_line = BankStatementLine.objects.get(pk=line.pk)
        match_statement_line(line.pk, self.owner, transaction_id=movement.pk)
        complete_reconciliation(statement.pk, self.owner)
        stale_line.description = "Late stale update"
        with self.assertRaises(ValidationError):
            stale_line.save()
        with self.assertRaises(ValidationError):
            stale_line.delete()
        line.refresh_from_db()
        self.assertNotEqual(line.description, "Late stale update")
        self.assertEqual(line.status, BankStatementLine.Status.MATCHED)

    def test_stale_line_cannot_be_moved_out_of_reconciled_statement(self):
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import match_statement_line, complete_reconciliation
        movement = self.make_movement()
        post_cash_transaction(movement.pk, self.owner)
        closed = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="CLOSED-LINE-SOURCE", period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31), opening_balance=Decimal("0"),
            closing_balance=Decimal("125"), created_by=self.owner,
        )
        line = BankStatementLine.objects.create(
            statement=closed, line_date=date(2026, 1, 15), amount=Decimal("125"),
        )
        stale_line = BankStatementLine.objects.get(pk=line.pk)
        match_statement_line(line.pk, self.owner, transaction_id=movement.pk)
        complete_reconciliation(closed.pk, self.owner)
        destination = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="OPEN-LINE-DEST", period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28), opening_balance=Decimal("0"),
            closing_balance=Decimal("0"), created_by=self.owner,
        )
        stale_line.statement = destination
        with self.assertRaises(ValidationError):
            stale_line.save()
        line.refresh_from_db()
        self.assertEqual(line.statement_id, closed.pk)

    def test_stale_statement_instance_cannot_delete_after_reconciliation(self):
        from treasury.models import BankStatement
        from treasury.reconciliation_services import complete_reconciliation
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="STALE-STATEMENT-LOCK", period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28), opening_balance=Decimal("0"),
            closing_balance=Decimal("0"), created_by=self.owner,
        )
        stale = BankStatement.objects.get(pk=statement.pk)
        complete_reconciliation(statement.pk, self.owner)
        stale.reference = "STALE-RENAMED"
        with self.assertRaises(ValidationError):
            stale.save()
        with self.assertRaises(ValidationError):
            stale.delete()

    def test_reconciliation_blocks_ledger_opening_and_closing_mismatches(self):
        from treasury.models import BankStatement
        from treasury.reconciliation_services import complete_reconciliation, reconciliation_differences
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="LEDGER-CHECK-2026", period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28), opening_balance=Decimal("50"),
            closing_balance=Decimal("50"), created_by=self.owner,
        )
        differences = reconciliation_differences(statement)
        self.assertEqual(differences["ledger_opening_balance"], Decimal("0"))
        self.assertEqual(differences["opening_balance_difference"], Decimal("50"))
        self.assertEqual(differences["ledger_closing_difference"], Decimal("50"))
        with self.assertRaises(ValidationError):
            complete_reconciliation(statement.pk, self.owner)

    def test_reconciliation_blocks_unmatched_lines_and_closing_difference(self):
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import complete_reconciliation
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="BANK-2026-02", period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28), opening_balance=Decimal("100"),
            closing_balance=Decimal("150"), created_by=self.owner,
        )
        BankStatementLine.objects.create(
            statement=statement, line_date=date(2026, 2, 5), amount=Decimal("40"),
            description="Unmatched bank charge",
        )
        with self.assertRaises(ValidationError):
            complete_reconciliation(statement.pk, self.owner)


    def test_cross_currency_transfer_matches_source_and_destination_bank_statements(self):
        from treasury.models import TreasuryTransfer, TreasuryAccountingProfile, BankStatement, BankStatementLine
        from treasury.services import post_treasury_transfer
        from treasury.reconciliation_services import match_statement_line
        jpy = Currency.objects.create(code="JPY", name_ar="ين ياباني", name_en="Japanese Yen", decimal_places=0)
        CompanyCurrency.objects.create(company=self.company, currency=jpy, is_enabled=True)
        jpy_gl = Account.objects.create(company=self.company, code="1030", name="JPY Bank", account_type="asset")
        gain = Account.objects.create(company=self.company, code="4902", name="FX Gain", account_type="revenue")
        loss = Account.objects.create(company=self.company, code="5902", name="FX Loss", account_type="expense")
        jpy_bank = TreasuryAccount.objects.create(
            company=self.company, name="JPY Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=jpy_gl, currency=jpy, bank_name="JPY Bank",
        )
        ExchangeRate.objects.create(
            company=self.company, from_currency=jpy, to_currency=self.eur,
            rate=Decimal("0.9000000000"), effective_date=date(2026, 1, 1),
        )
        TreasuryAccountingProfile.objects.create(
            company=self.company, fx_gain_account=gain, fx_loss_account=loss,
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=jpy_bank,
            transfer_date=date(2026, 1, 18), amount=Decimal("100"),
            description="Cross-currency bank transfer", created_by=self.owner,
        )
        post_treasury_transfer(transfer.pk, self.owner)
        self.client.force_login(self.owner)
        dashboard = self.client.get(reverse("treasury:home", args=[self.company.pk]))
        account_balances = {row.name: (row.currency_balance, row.base_balance) for row in dashboard.context["accounts"]}
        self.assertEqual(account_balances["JPY Bank"][0], Decimal("111.0000"))
        self.assertEqual(account_balances["JPY Bank"][1], Decimal("99.9000"))
        source_statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="FX-SOURCE-2026", period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            opening_balance=Decimal("0"), closing_balance=Decimal("-100"), created_by=self.owner,
        )
        destination_statement = BankStatement.objects.create(
            company=self.company, treasury_account=jpy_bank, currency=jpy,
            reference="FX-DEST-2026", period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            opening_balance=Decimal("0"), closing_balance=Decimal("111"), created_by=self.owner,
        )
        source_line = BankStatementLine.objects.create(
            statement=source_statement, line_date=date(2026, 1, 18), amount=Decimal("-100"),
        )
        destination_line = BankStatementLine.objects.create(
            statement=destination_statement, line_date=date(2026, 1, 18), amount=Decimal("111"),
        )
        match_statement_line(source_line.pk, self.owner, transfer_id=transfer.pk)
        match_statement_line(destination_line.pk, self.owner, transfer_id=transfer.pk)
        from treasury.reconciliation_services import complete_reconciliation
        self.assertEqual(complete_reconciliation(source_statement.pk, self.owner).status, BankStatement.Status.RECONCILED)
        self.assertEqual(complete_reconciliation(destination_statement.pk, self.owner).status, BankStatement.Status.RECONCILED)
        source_line.refresh_from_db()
        destination_line.refresh_from_db()
        self.assertEqual(source_line.status, BankStatementLine.Status.MATCHED)
        self.assertEqual(destination_line.status, BankStatementLine.Status.MATCHED)

    def test_internal_transfer_can_be_matched_on_both_bank_statements(self):
        from treasury.models import TreasuryTransfer, BankStatement, BankStatementLine
        from treasury.services import post_treasury_transfer
        from treasury.reconciliation_services import match_statement_line
        bank_gl = Account.objects.create(company=self.company, code="1010", name="Recon Bank", account_type="asset")
        bank = TreasuryAccount.objects.create(
            company=self.company, name="Recon Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=bank_gl, currency=self.eur,
        )
        transfer = TreasuryTransfer.objects.create(
            company=self.company, source_account=self.treasury, destination_account=bank,
            transfer_date=date(2026, 1, 20), amount=Decimal("30"),
            description="Reconciliation transfer", created_by=self.owner,
        )
        post_treasury_transfer(transfer.pk, self.owner)
        source_statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="SRC-2026-01", period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            opening_balance=Decimal("0"), closing_balance=Decimal("-30"), created_by=self.owner,
        )
        dest_statement = BankStatement.objects.create(
            company=self.company, treasury_account=bank, currency=self.eur,
            reference="DST-2026-01", period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            opening_balance=Decimal("0"), closing_balance=Decimal("30"), created_by=self.owner,
        )
        source_line = BankStatementLine.objects.create(statement=source_statement, line_date=date(2026, 1, 20), amount=Decimal("-30"))
        dest_line = BankStatementLine.objects.create(statement=dest_statement, line_date=date(2026, 1, 20), amount=Decimal("30"))
        match_statement_line(source_line.pk, self.owner, transfer_id=transfer.pk)
        match_statement_line(dest_line.pk, self.owner, transfer_id=transfer.pk)
        duplicate_line = BankStatementLine.objects.create(
            statement=source_statement, line_date=date(2026, 1, 21), amount=Decimal("-30"),
        )
        with self.assertRaises(ValidationError):
            match_statement_line(duplicate_line.pk, self.owner, transfer_id=transfer.pk)


    def test_statement_csv_upload_creates_company_scoped_statement_and_lines(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from treasury.models import BankStatement, BankStatementLine
        self.client.force_login(self.owner)
        upload = SimpleUploadedFile(
            "bank.csv",
            ("date,amount,description,reference,running_balance" + chr(10) + "2026-01-15,125.00,Customer deposit,EXT-1,225.00" + chr(10)).encode("utf-8"),
            content_type="text/csv",
        )
        response = self.client.post(
            reverse("treasury:statement_create", args=[self.company.pk]),
            {
                "treasury_account": self.treasury.pk,
                "reference": "CSV-2026-01",
                "period_start": "2026-01-01",
                "period_end": "2026-01-31",
                "opening_balance": "0",
                "closing_balance": "125",
                "statement_file": upload,
            },
        )
        self.assertEqual(response.status_code, 302)
        statement = BankStatement.objects.get(company=self.company, reference="CSV-2026-01")
        line = BankStatementLine.objects.get(statement=statement)
        self.assertEqual(line.amount, Decimal("125.00"))
        self.assertEqual(line.external_reference, "EXT-1")
        self.assertEqual(
            self.client.get(reverse("treasury:statement_detail", args=[self.company.pk, statement.pk])).status_code,
            200,
        )

    def test_viewer_cannot_create_or_complete_bank_statements(self):
        from treasury.models import BankStatement
        self.client.force_login(self.viewer)
        create = self.client.get(reverse("treasury:statement_create", args=[self.company.pk]))
        self.assertEqual(create.status_code, 403)
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="VIEW-2026", period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            opening_balance=Decimal("0"), closing_balance=Decimal("0"), created_by=self.owner,
        )
        complete = self.client.post(reverse("treasury:statement_complete", args=[self.company.pk, statement.pk]))
        self.assertEqual(complete.status_code, 403)
        statement.refresh_from_db()
        self.assertEqual(statement.status, BankStatement.Status.DRAFT)


    def test_ignored_statement_lines_still_count_toward_closing_balance(self):
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import reconciliation_differences
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="IGNORED-MATH-2026", period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31), opening_balance=Decimal("100"),
            closing_balance=Decimal("125"), created_by=self.owner,
        )
        BankStatementLine.objects.create(
            statement=statement, line_date=date(2026, 1, 15), amount=Decimal("25"),
            status=BankStatementLine.Status.IGNORED, ignore_reason="رسوم غير مسجلة محاسبياً",
        )
        differences = reconciliation_differences(statement)
        self.assertEqual(differences["calculated_closing_balance"], Decimal("125"))
        self.assertEqual(differences["closing_balance_difference"], Decimal("0"))
        self.assertEqual(differences["ignored_statement_lines"], 1)

    def test_ignored_statement_line_can_be_restored_and_audited(self):
        from audit.models import AuditLog
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import restore_ignored_statement_line
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="RESTORE-IGNORED-2026", period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31), opening_balance=Decimal("0"),
            closing_balance=Decimal("25"), created_by=self.owner,
        )
        line = BankStatementLine.objects.create(
            statement=statement, line_date=date(2026, 1, 15), amount=Decimal("25"),
            status=BankStatementLine.Status.IGNORED, ignore_reason="رسوم بنكية",
        )
        restored = restore_ignored_statement_line(line.pk, self.owner)
        self.assertEqual(restored.status, BankStatementLine.Status.UNMATCHED)
        self.assertEqual(restored.ignore_reason, "")
        audit = AuditLog.objects.get(entity_type="BankStatementLine", object_id=str(line.pk))
        self.assertEqual(audit.changes["previous_ignore_reason"], "رسوم بنكية")
        self.assertEqual(audit.changes["status"], "unmatched")

    def test_invalid_csv_import_rolls_back_statement_and_preceding_lines(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from treasury.models import BankStatement
        self.client.force_login(self.owner)
        upload = SimpleUploadedFile(
            "bad-bank.csv",
            ("date,amount,description" + chr(10)
             + "2026-01-15,10,Valid first row" + chr(10)
             + "not-a-date,20,Invalid second row" + chr(10)).encode("utf-8"),
            content_type="text/csv",
        )
        response = self.client.post(
            reverse("treasury:statement_create", args=[self.company.pk]),
            {
                "treasury_account": self.treasury.pk,
                "reference": "CSV-ROLLBACK-2026",
                "period_start": "2026-01-01",
                "period_end": "2026-01-31",
                "opening_balance": "0",
                "closing_balance": "30",
                "statement_file": upload,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(BankStatement.objects.filter(company=self.company, reference="CSV-ROLLBACK-2026").exists())


    def test_overlapping_bank_statement_periods_are_rejected(self):
        from treasury.models import BankStatement
        BankStatement.objects.create(
            company=self.company, treasury_account=self.treasury, currency=self.eur,
            reference="OVERLAP-A", period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31), opening_balance=Decimal("0"),
            closing_balance=Decimal("0"), created_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            BankStatement.objects.create(
                company=self.company, treasury_account=self.treasury, currency=self.eur,
                reference="OVERLAP-B", period_start=date(2026, 1, 15),
                period_end=date(2026, 2, 15), opening_balance=Decimal("0"),
                closing_balance=Decimal("0"), created_by=self.owner,
            )
