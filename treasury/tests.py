from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from core.models import Company, CompanyMembership
from accounting.models import Account, FiscalYear, AccountingPeriod, JournalEntry
from currencies.models import Currency, CompanyCurrency
from parties.models import Party
from treasury.models import TreasuryAccount, CashTransaction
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

    def test_payment_posts_opposite_journal_sides(self):
        movement = self.make_movement(CashTransaction.Direction.PAYMENT)
        entry = post_cash_transaction(movement.pk, self.owner)
        treasury_line = entry.lines.get(account=self.cash_gl)
        counterpart_line = entry.lines.get(account=self.revenue)
        self.assertEqual(treasury_line.base_credit, Decimal("125.0000"))
        self.assertEqual(counterpart_line.base_debit, Decimal("125.0000"))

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

    def test_internal_transfer_rejects_different_currencies(self):
        from treasury.models import TreasuryTransfer
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True)
        usd_gl = Account.objects.create(company=self.company, code="1020", name="USD Bank", account_type="asset")
        usd_account = TreasuryAccount.objects.create(
            company=self.company, name="USD Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=usd_gl, currency=usd, bank_name="USD Bank",
        )
        with self.assertRaises(ValidationError):
            TreasuryTransfer.objects.create(
                company=self.company, source_account=self.treasury, destination_account=usd_account,
                transfer_date=date(2026, 1, 16), amount=Decimal("10"),
                description="Invalid cross-currency transfer", created_by=self.owner,
            )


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
