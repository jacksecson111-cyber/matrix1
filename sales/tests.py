from datetime import date
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.contrib.auth import get_user_model
from accounting.models import Account, FiscalYear, AccountingPeriod, JournalEntry
from audit.models import AuditLog
from .services import post_invoice_to_journal, post_payment_to_journal
from core.models import Company, CompanyMembership
from parties.models import Party
from currencies.models import Currency, CompanyCurrency, ExchangeRate
from inventory.models import Item, Warehouse, StockBalance, StockMovement
from inventory.services import post_stock_movement
from .models import Invoice, InvoiceLine, Payment, InvoiceAccountingProfile, DraftNote, TaxCode
from treasury.models import TreasuryAccount, CashTransaction
from io import BytesIO
from openpyxl import load_workbook
from docx import Document

class InvoiceIsolationTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="IV-A", name="A", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.other = Company.objects.create(code="IV-B", name="B", country="SY", base_currency="SYP", timezone="Asia/Damascus")
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        self.usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        self.syp = Currency.objects.create(code="SYP", name_ar="ليرة سورية", name_en="Syrian Pound")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        CompanyCurrency.objects.create(company=self.other, currency=self.syp, is_enabled=True, is_default=True)
        CompanyCurrency.objects.create(company=self.other, currency=self.usd, is_enabled=True, is_default=False)
        self.party = Party.objects.create(company=self.company, code="C1", name="Customer", kind=Party.Kind.CUSTOMER)
        self.supplier = Party.objects.create(company=self.company, code="S1", name="Supplier", kind=Party.Kind.SUPPLIER)

    def test_sales_invoice_rejects_supplier_and_foreign_company_party(self):
        invoice = Invoice(company=self.company, party=self.supplier, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026,1,1))
        with self.assertRaises(ValidationError):
            invoice.full_clean()
        foreign_party = Party.objects.create(company=self.other, code="C1", name="Foreign", kind=Party.Kind.CUSTOMER)
        invoice.party = foreign_party
        with self.assertRaises(ValidationError):
            invoice.full_clean()

    def test_invoice_number_is_company_and_kind_scoped(self):
        first = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, number=1, issue_date=date(2026,1,1))
        second = Invoice.objects.create(company=self.other, party=Party.objects.create(company=self.other, code="C2", name="B customer", kind=Party.Kind.CUSTOMER), currency=self.syp, kind=Invoice.Kind.SALES, number=1, issue_date=date(2026,1,1))
        self.assertNotEqual(first.company_id, second.company_id)

    def test_invoice_line_requires_positive_quantity_and_draft(self):
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026,1,1))
        with self.assertRaises(ValidationError):
            InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=0, unit_price=Decimal("10"))
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=Decimal("10"))
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        with self.assertRaises(ValidationError):
            InvoiceLine.objects.create(invoice=invoice, description="Late edit", quantity=1, unit_price=Decimal("5"))

    def test_stale_invoice_line_instance_cannot_change_after_invoice_is_issued(self):
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, issue_date=date(2026, 1, 1),
        )
        line = InvoiceLine.objects.create(
            invoice=invoice, description="Service", quantity=1, unit_price=Decimal("10"),
        )
        stale_line = InvoiceLine.objects.select_related("invoice").get(pk=line.pk)
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        stale_line.description = "تعديل متأخر"
        with self.assertRaises(ValidationError):
            stale_line.save()
        with self.assertRaises(ValidationError):
            stale_line.delete()
        line.refresh_from_db()
        self.assertNotEqual(line.description, "تعديل متأخر")

    def test_line_totals_and_partial_payments(self):
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026,1,1))
        line = InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=Decimal("2"), unit_price=Decimal("50"), discount_amount=Decimal("10"), tax_rate=Decimal("10"))
        invoice.refresh_from_db()
        self.assertEqual(line.tax_amount, Decimal("9.0000"))
        self.assertEqual(line.line_total, Decimal("99.0000"))
        self.assertEqual(invoice.grand_total, Decimal("99.0000"))
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        Payment.objects.create(invoice=invoice, payment_date=date(2026,1,2), amount=Decimal("40"))
        invoice.refresh_from_db()
        # A recorded payment reserves invoice capacity, but it does not
        # reduce the accounting balance until its journal entry is posted.
        self.assertEqual(invoice.paid_total, Decimal("0"))
        self.assertEqual(invoice.balance_due, Decimal("99.0000"))
        with self.assertRaises(ValidationError):
            Payment.objects.create(invoice=invoice, payment_date=date(2026,1,3), amount=Decimal("60"))

    def test_deleting_draft_invoice_line_recalculates_all_totals(self):
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026,1,1))
        first = InvoiceLine.objects.create(invoice=invoice, description="First", quantity=1, unit_price=Decimal("30"), tax_rate=10)
        InvoiceLine.objects.create(invoice=invoice, description="Second", quantity=2, unit_price=Decimal("20"), discount_amount=Decimal("5"))
        invoice.refresh_from_db()
        self.assertEqual(invoice.grand_total, Decimal("68.0000"))
        first.delete()
        invoice.refresh_from_db()
        self.assertEqual(invoice.subtotal, Decimal("40.0000"))
        self.assertEqual(invoice.discount_total, Decimal("5.0000"))
        self.assertEqual(invoice.tax_total, Decimal("0.0000"))
        self.assertEqual(invoice.grand_total, Decimal("35.0000"))


    def test_invoice_print_is_company_scoped_and_available_to_viewer(self):
        viewer = get_user_model().objects.create_user(username="invoice-print-viewer", password="test-password")
        CompanyMembership.objects.create(company=self.company, user=viewer, role=CompanyMembership.VIEWER)
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=7, issue_date=date(2026, 1, 5),
        )
        InvoiceLine.objects.create(invoice=invoice, description="Consulting", quantity=2, unit_price=Decimal("25"))
        self.client.force_login(viewer)
        response = self.client.get(f"/companies/{self.company.pk}/sales/{invoice.pk}/print/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Consulting")
        self.assertContains(response, "FINORA")
        foreign_invoice = Invoice.objects.create(
            company=self.other,
            party=Party.objects.create(company=self.other, code="C3", name="Other customer", kind=Party.Kind.CUSTOMER),
            currency=self.syp, kind=Invoice.Kind.SALES, number=8, issue_date=date(2026, 1, 5),
        )
        foreign_response = self.client.get(f"/companies/{self.company.pk}/sales/{foreign_invoice.pk}/print/")
        self.assertEqual(foreign_response.status_code, 404)


class InvoiceJournalPostingTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="POST-A", name="Posting Co", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        self.party = Party.objects.create(company=self.company, code="C-POST", name="Customer", kind=Party.Kind.CUSTOMER)
        self.user = get_user_model().objects.create_user(username="posting-owner", password="not-used-test-password")
        self.ar = Account.objects.create(company=self.company, code="1100", name="Receivables", account_type="asset")
        self.ap = Account.objects.create(company=self.company, code="2100", name="Payables", account_type="liability")
        self.revenue = Account.objects.create(company=self.company, code="4100", name="Sales", account_type="revenue")
        self.expense = Account.objects.create(company=self.company, code="5100", name="Purchases", account_type="expense")
        self.output_tax = Account.objects.create(company=self.company, code="2200", name="Output VAT", account_type="liability")
        self.input_tax = Account.objects.create(company=self.company, code="1200", name="Input VAT", account_type="asset")
        self.cash = Account.objects.create(company=self.company, code="1000", name="Cash", account_type="asset")
        InvoiceAccountingProfile.objects.create(
            company=self.company, receivable_account=self.ar, payable_account=self.ap,
            sales_revenue_account=self.revenue, purchase_expense_account=self.expense,
            output_tax_account=self.output_tax, input_tax_account=self.input_tax, cash_account=self.cash,
        )
        self.year = FiscalYear.objects.create(company=self.company, code="2026", name="2026", start_date=date(2026,1,1), end_date=date(2026,12,31))
        self.period = AccountingPeriod.objects.create(fiscal_year=self.year, period_number=1, name="January", start_date=date(2026,1,1), end_date=date(2026,1,31))

    def _stock_setup(self):
        inventory_account = Account.objects.create(company=self.company, code="1300", name="Inventory", account_type="asset")
        cogs_account = Account.objects.create(company=self.company, code="5200", name="COGS", account_type="expense")
        profile = InvoiceAccountingProfile.objects.get(company=self.company)
        profile.inventory_account = inventory_account
        profile.cost_of_goods_sold_account = cogs_account
        profile.save()
        item = Item.objects.create(company=self.company, code="STK-1", name="Stock item", kind=Item.Kind.PRODUCT, track_stock=True)
        warehouse = Warehouse.objects.create(company=self.company, code="WH-1", name="Main warehouse")
        return inventory_account, cogs_account, item, warehouse

    def test_sales_invoice_with_inclusive_tax_posts_net_revenue_and_tax_separately(self):
        code = TaxCode.objects.create(
            company=self.company, country_code="BE", code="VAT-IN-S",
            name="Inclusive sales VAT", rate=Decimal("10"),
            effective_from=date(2026, 1, 1), tax_inclusive=True,
        )
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, issue_date=date(2026, 1, 5),
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Inclusive service",
            quantity=1, unit_price=Decimal("110"), tax_code=code,
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.grand_total, Decimal("110.0000"))
        self.assertEqual(invoice.tax_total, Decimal("10.0000"))
        invoice.status = Invoice.Status.ISSUED
        invoice.save()

        entry = post_invoice_to_journal(invoice.pk, self.user)

        self.assertEqual(entry.lines.get(account=self.ar).base_debit, Decimal("110.0000"))
        self.assertEqual(entry.lines.get(account=self.revenue).base_credit, Decimal("100.0000"))
        self.assertEqual(entry.lines.get(account=self.output_tax).base_credit, Decimal("10.0000"))

    def test_purchase_invoice_with_inclusive_tax_splits_recoverable_and_nonrecoverable_costs(self):
        inventory_account, _cogs, item, warehouse = self._stock_setup()
        supplier = Party.objects.create(
            company=self.company, code="SUP-INCLUSIVE", name="Inclusive supplier",
            kind=Party.Kind.SUPPLIER,
        )
        recoverable = TaxCode.objects.create(
            company=self.company, country_code="BE", code="VAT-IN-R",
            name="Recoverable inclusive VAT", rate=Decimal("10"),
            effective_from=date(2026, 1, 1), tax_inclusive=True, recoverable=True,
        )
        nonrecoverable = TaxCode.objects.create(
            company=self.company, country_code="BE", code="VAT-IN-NR",
            name="Nonrecoverable inclusive VAT", rate=Decimal("10"),
            effective_from=date(2026, 1, 1), tax_inclusive=True, recoverable=False,
        )
        invoice = Invoice.objects.create(
            company=self.company, party=supplier, currency=self.eur,
            kind=Invoice.Kind.PURCHASE, issue_date=date(2026, 1, 5),
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Stock with recoverable inclusive VAT",
            item=item, warehouse=warehouse, quantity=1,
            unit_price=Decimal("110"), tax_code=recoverable,
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Service with nonrecoverable inclusive VAT",
            quantity=1, unit_price=Decimal("110"), tax_code=nonrecoverable,
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.grand_total, Decimal("220.0000"))
        self.assertEqual(invoice.tax_total, Decimal("20.0000"))
        invoice.status = Invoice.Status.ISSUED
        invoice.save()

        entry = post_invoice_to_journal(invoice.pk, self.user)

        balance = StockBalance.objects.get(company=self.company, item=item, warehouse=warehouse)
        self.assertEqual(balance.inventory_value, Decimal("100.0000"))
        self.assertEqual(entry.lines.get(account=inventory_account).base_debit, Decimal("100.0000"))
        self.assertEqual(entry.lines.get(account=self.expense).base_debit, Decimal("110.0000"))
        self.assertEqual(entry.lines.get(account=self.input_tax).base_debit, Decimal("10.0000"))
        self.assertEqual(entry.lines.get(account=self.ap).base_credit, Decimal("220.0000"))

    def test_purchase_tax_recoverability_is_not_assumed_by_default(self):
        supplier = Party.objects.create(company=self.company, code="SUP-DEFAULT-TAX", name="Default tax supplier", kind=Party.Kind.SUPPLIER)
        invoice = Invoice.objects.create(company=self.company, party=supplier, currency=self.eur, kind=Invoice.Kind.PURCHASE, issue_date=date(2026, 1, 5))
        line = InvoiceLine.objects.create(
            invoice=invoice, description="Taxed purchase", quantity=1,
            unit_price=Decimal("100"), tax_rate=Decimal("10"),
        )
        self.assertFalse(line.tax_recoverable)

    def test_purchase_tax_recoverability_controls_stock_cost_and_input_tax(self):
        inventory_account, _cogs, item, warehouse = self._stock_setup()
        supplier = Party.objects.create(company=self.company, code="SUP-TAX", name="Tax supplier", kind=Party.Kind.SUPPLIER)
        invoice = Invoice.objects.create(company=self.company, party=supplier, currency=self.eur, kind=Invoice.Kind.PURCHASE, issue_date=date(2026, 1, 5))
        InvoiceLine.objects.create(
            invoice=invoice, description="Nonrecoverable stock VAT",
            item=item, warehouse=warehouse, quantity=1, unit_price=Decimal("100"),
            tax_rate=Decimal("10"), tax_recoverable=False,
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Recoverable service VAT",
            quantity=1, unit_price=Decimal("50"),
            tax_rate=Decimal("10"), tax_recoverable=True,
        )
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        entry = post_invoice_to_journal(invoice.pk, self.user)
        balance = StockBalance.objects.get(company=self.company, item=item, warehouse=warehouse)
        self.assertEqual(balance.inventory_value, Decimal("110.0000"))
        self.assertEqual(entry.lines.get(account=inventory_account).base_debit, Decimal("110.0000"))
        self.assertEqual(entry.lines.get(account=self.expense).base_debit, Decimal("50.0000"))
        self.assertEqual(entry.lines.get(account=self.input_tax).base_debit, Decimal("5.0000"))
        self.assertEqual(entry.lines.get(account=self.ap).base_credit, Decimal("165.0000"))
        debits = sum((line.base_debit for line in entry.lines.all()), Decimal("0"))
        credits = sum((line.base_credit for line in entry.lines.all()), Decimal("0"))
        self.assertEqual(debits, credits)

    def test_purchase_invoice_receives_stock_and_debits_inventory(self):
        inventory_account, _cogs, item, warehouse = self._stock_setup()
        supplier = Party.objects.create(company=self.company, code="SUP-STK", name="Stock supplier", kind=Party.Kind.SUPPLIER)
        invoice = Invoice.objects.create(company=self.company, party=supplier, currency=self.eur, kind=Invoice.Kind.PURCHASE, issue_date=date(2026, 1, 5))
        InvoiceLine.objects.create(invoice=invoice, description="Stock", item=item, warehouse=warehouse, quantity=2, unit_price=Decimal("15"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        entry = post_invoice_to_journal(invoice.pk, self.user)
        movement = StockMovement.objects.get(reference=f"FINORA-INVOICE-{invoice.pk}")
        balance = StockBalance.objects.get(company=self.company, item=item, warehouse=warehouse)
        self.assertEqual(movement.status, StockMovement.Status.POSTED)
        self.assertEqual(balance.quantity, Decimal("2"))
        self.assertEqual(balance.inventory_value, Decimal("30.0000"))
        inventory_line = entry.lines.get(account=inventory_account)
        self.assertEqual(inventory_line.base_debit, Decimal("30.0000"))
        self.assertEqual(sum((x.base_debit for x in entry.lines.all()), Decimal("0")), sum((x.base_credit for x in entry.lines.all()), Decimal("0")))
        self.assertEqual(post_invoice_to_journal(invoice.pk, self.user).pk, entry.pk)
        self.assertEqual(StockMovement.objects.filter(reference=f"FINORA-INVOICE-{invoice.pk}").count(), 1)

    def test_sales_invoice_uses_weighted_average_and_posts_cogs(self):
        inventory_account, cogs_account, item, warehouse = self._stock_setup()
        inbound = StockMovement.objects.create(company=self.company, warehouse=warehouse, item=item, movement_date=date(2026, 1, 4), direction=StockMovement.Direction.IN, quantity=5, unit_cost=Decimal("10"), currency=self.eur, created_by=self.user)
        post_stock_movement(movement_id=inbound.pk, user=self.user)
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026, 1, 5))
        InvoiceLine.objects.create(invoice=invoice, description="Stock sale", item=item, warehouse=warehouse, quantity=2, unit_price=Decimal("20"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        entry = post_invoice_to_journal(invoice.pk, self.user)
        balance = StockBalance.objects.get(company=self.company, item=item, warehouse=warehouse)
        self.assertEqual(balance.quantity, Decimal("3"))
        self.assertEqual(balance.inventory_value, Decimal("30.0000"))
        self.assertEqual(entry.lines.get(account=cogs_account).base_debit, Decimal("20.0000"))
        self.assertEqual(entry.lines.get(account=inventory_account).base_credit, Decimal("20.0000"))
        self.assertEqual(sum((x.base_debit for x in entry.lines.all()), Decimal("0")), sum((x.base_credit for x in entry.lines.all()), Decimal("0")))

    def test_insufficient_stock_rolls_back_invoice_journal_and_movements(self):
        _inventory, _cogs, item, warehouse = self._stock_setup()
        inbound = StockMovement.objects.create(company=self.company, warehouse=warehouse, item=item, movement_date=date(2026, 1, 4), direction=StockMovement.Direction.IN, quantity=1, unit_cost=Decimal("10"), currency=self.eur, created_by=self.user)
        post_stock_movement(movement_id=inbound.pk, user=self.user)
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026, 1, 5))
        InvoiceLine.objects.create(invoice=invoice, description="Too much stock", item=item, warehouse=warehouse, quantity=2, unit_price=Decimal("20"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        with self.assertRaises(ValidationError):
            post_invoice_to_journal(invoice.pk, self.user)
        self.assertFalse(JournalEntry.objects.filter(company=self.company, reference=f"FINORA-INVOICE-{invoice.pk}").exists())
        self.assertFalse(StockMovement.objects.filter(reference=f"FINORA-INVOICE-{invoice.pk}").exists())
        self.assertEqual(StockBalance.objects.get(item=item, warehouse=warehouse).quantity, Decimal("1"))

    def test_invoice_inventory_uses_saved_invoice_exchange_rate(self):
        _inventory, _cogs, item, warehouse = self._stock_setup()
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True, is_default=False)
        ExchangeRate.objects.create(company=self.company, from_currency=usd, to_currency=self.eur, rate=Decimal("0.8000000000"), effective_date=date(2026, 1, 1))
        supplier = Party.objects.create(company=self.company, code="SUP-FX", name="FX supplier", kind=Party.Kind.SUPPLIER)
        invoice = Invoice.objects.create(company=self.company, party=supplier, currency=usd, kind=Invoice.Kind.PURCHASE, issue_date=date(2026, 1, 5), exchange_rate=Decimal("0.9000000000"))
        InvoiceLine.objects.create(invoice=invoice, description="FX stock", item=item, warehouse=warehouse, quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        entry = post_invoice_to_journal(invoice.pk, self.user)
        movement = StockMovement.objects.get(reference=f"FINORA-INVOICE-{invoice.pk}")
        balance = StockBalance.objects.get(item=item, warehouse=warehouse)
        self.assertEqual(movement.valuation_exchange_rate, Decimal("0.9000000000"))
        self.assertEqual(balance.inventory_value, Decimal("90.0000"))
        self.assertEqual(entry.lines.get(account=_inventory).base_debit, Decimal("90.0000"))

    def test_sales_invoice_posts_balanced_journal_once(self):
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, number=1, issue_date=date(2026,1,5))
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=Decimal("2"), unit_price=Decimal("50"), discount_amount=Decimal("10"), tax_rate=Decimal("10"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        entry = post_invoice_to_journal(invoice.pk, self.user)
        self.assertEqual(entry.status, JournalEntry.Status.POSTED)
        lines = list(entry.lines.all())
        self.assertEqual(sum((line.base_debit for line in lines), Decimal("0")), Decimal("99.0000"))
        self.assertEqual(sum((line.base_credit for line in lines), Decimal("0")), Decimal("99.0000"))
        receivable_line = next(line for line in lines if line.account_id == self.ar.pk)
        self.assertEqual(receivable_line.party_id, self.party.pk)
        self.assertEqual(post_invoice_to_journal(invoice.pk, self.user).pk, entry.pk)

    def test_taxed_invoice_requires_tax_account_mapping(self):
        profile = InvoiceAccountingProfile.objects.get(company=self.company)
        profile.output_tax_account = None
        profile.save()
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026,1,5))
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=100, tax_rate=10)
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        with self.assertRaises(ValidationError):
            post_invoice_to_journal(invoice.pk, self.user)
        self.assertFalse(JournalEntry.objects.filter(company=self.company, reference=f"FINORA-INVOICE-{invoice.pk}").exists())


    def _configure_payment_fx(self):
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True, is_default=False)
        ExchangeRate.objects.create(
            company=self.company, from_currency=usd, to_currency=self.eur,
            rate=Decimal("0.9500000000"), effective_date=date(2026, 1, 8),
        )
        gain = Account.objects.create(company=self.company, code="7100", name="FX gain", account_type="revenue")
        loss = Account.objects.create(company=self.company, code="6100", name="FX loss", account_type="expense")
        profile = InvoiceAccountingProfile.objects.get(company=self.company)
        profile.fx_gain_account = gain
        profile.fx_loss_account = loss
        profile.save()
        return usd, gain, loss

    def test_sales_payment_recognizes_realized_fx_gain_at_payment_date_rate(self):
        usd, gain, _loss = self._configure_payment_fx()
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=usd, kind=Invoice.Kind.SALES,
            issue_date=date(2026, 1, 5), exchange_rate=Decimal("0.9000000000"),
        )
        InvoiceLine.objects.create(invoice=invoice, description="USD service", quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(invoice=invoice, payment_date=date(2026, 1, 8), amount=Decimal("40"))
        self.assertEqual(payment.exchange_rate, Decimal("0.9500000000"))
        entry = post_payment_to_journal(payment.pk, self.user)
        self.assertEqual(entry.lines.get(account=self.cash).base_debit, Decimal("38.0000"))
        self.assertEqual(entry.lines.get(account=self.ar).base_credit, Decimal("36.0000"))
        self.assertEqual(entry.lines.get(account=gain).base_credit, Decimal("2.0000"))

    def test_purchase_payment_recognizes_realized_fx_loss_at_payment_date_rate(self):
        usd, _gain, loss = self._configure_payment_fx()
        supplier = Party.objects.create(company=self.company, code="SUP-FX-PAY", name="FX supplier", kind=Party.Kind.SUPPLIER)
        invoice = Invoice.objects.create(
            company=self.company, party=supplier, currency=usd, kind=Invoice.Kind.PURCHASE,
            issue_date=date(2026, 1, 5), exchange_rate=Decimal("0.9000000000"),
        )
        InvoiceLine.objects.create(invoice=invoice, description="USD purchase", quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(invoice=invoice, payment_date=date(2026, 1, 8), amount=Decimal("40"))
        entry = post_payment_to_journal(payment.pk, self.user)
        self.assertEqual(entry.lines.get(account=self.ap).base_debit, Decimal("36.0000"))
        self.assertEqual(entry.lines.get(account=self.cash).base_credit, Decimal("38.0000"))
        self.assertEqual(entry.lines.get(account=loss).base_debit, Decimal("2.0000"))

    def test_payment_posts_balanced_cash_and_receivable_journal_once(self):
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, number=2, issue_date=date(2026,1,5))
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(invoice=invoice, payment_date=date(2026,1,8), amount=Decimal("40"))
        entry = post_payment_to_journal(payment.pk, self.user)
        self.assertEqual(entry.status, JournalEntry.Status.POSTED)
        lines = list(entry.lines.all())
        self.assertEqual(sum((line.base_debit for line in lines), Decimal("0")), Decimal("40.0000"))
        self.assertEqual(sum((line.base_credit for line in lines), Decimal("0")), Decimal("40.0000"))
        receivable_line = next(line for line in lines if line.account_id == self.ar.pk)
        self.assertEqual(receivable_line.party_id, self.party.pk)
        self.assertEqual(post_payment_to_journal(payment.pk, self.user).pk, entry.pk)

    def test_payment_uses_selected_treasury_account_and_creates_one_linked_movement(self):
        treasury_gl = Account.objects.create(company=self.company, code="1001", name="Bank EUR", account_type="asset")
        treasury_account = TreasuryAccount.objects.create(
            company=self.company, name="Main Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=treasury_gl, currency=self.eur,
        )
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=12, issue_date=date(2026,1,5),
        )
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(
            invoice=invoice, treasury_account=treasury_account,
            payment_date=date(2026,1,8), amount=Decimal("40"),
        )
        entry = post_payment_to_journal(payment.pk, self.user)
        movement = CashTransaction.objects.get(journal_entry=entry)
        self.assertEqual(movement.treasury_account_id, treasury_account.pk)
        self.assertEqual(movement.counterpart_account_id, self.ar.pk)
        self.assertEqual(movement.party_id, self.party.pk)
        self.assertEqual(movement.direction, CashTransaction.Direction.RECEIPT)
        self.assertEqual(movement.status, CashTransaction.Status.POSTED)
        self.assertEqual(movement.amount, Decimal("40"))
        audit = AuditLog.objects.filter(
            company=self.company, entity_type="CashTransaction",
            object_id=str(movement.pk), action=AuditLog.Action.POST,
        ).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.changes["payment"], payment.pk)
        self.assertEqual(post_payment_to_journal(payment.pk, self.user).pk, entry.pk)
        self.assertEqual(CashTransaction.objects.filter(journal_entry=entry).count(), 1)

    def test_purchase_payment_creates_linked_treasury_payment_movement(self):
        supplier = Party.objects.create(
            company=self.company, code="SUP-PAY", name="Supplier",
            kind=Party.Kind.SUPPLIER,
        )
        bank_gl = Account.objects.create(
            company=self.company, code="1002", name="Supplier Payment Bank",
            account_type="asset",
        )
        bank = TreasuryAccount.objects.create(
            company=self.company, name="Supplier Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=bank_gl, currency=self.eur,
        )
        invoice = Invoice.objects.create(
            company=self.company, party=supplier, currency=self.eur,
            kind=Invoice.Kind.PURCHASE, number=13, issue_date=date(2026,1,5),
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Office supplies", quantity=1,
            unit_price=Decimal("75"),
        )
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(
            invoice=invoice, treasury_account=bank,
            payment_date=date(2026,1,9), amount=Decimal("25"),
        )
        entry = post_payment_to_journal(payment.pk, self.user)
        movement = CashTransaction.objects.get(journal_entry=entry)
        self.assertEqual(movement.direction, CashTransaction.Direction.PAYMENT)
        self.assertEqual(movement.counterpart_account_id, self.ap.pk)
        self.assertEqual(movement.treasury_account_id, bank.pk)
        self.assertEqual(movement.party_id, supplier.pk)
        self.assertEqual(movement.amount, Decimal("25"))

    def test_invoice_payment_is_available_to_bank_statement_reconciliation(self):
        from treasury.models import BankStatement, BankStatementLine
        from treasury.reconciliation_services import match_statement_line, complete_reconciliation
        bank_gl = Account.objects.create(
            company=self.company, code="1015", name="Reconciliation Bank",
            account_type="asset",
        )
        bank = TreasuryAccount.objects.create(
            company=self.company, name="Reconciliation Bank",
            kind=TreasuryAccount.Kind.BANK, gl_account=bank_gl, currency=self.eur,
        )
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=44, issue_date=date(2026, 1, 5),
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Service", quantity=1, unit_price=Decimal("100"),
        )
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(
            invoice=invoice, treasury_account=bank,
            payment_date=date(2026, 1, 8), amount=Decimal("40"),
        )
        payment_entry = post_payment_to_journal(payment.pk, self.user)
        movement = CashTransaction.objects.get(journal_entry=payment_entry)
        statement = BankStatement.objects.create(
            company=self.company, treasury_account=bank, currency=self.eur,
            reference="PAYMENT-RECON-2026-01",
            period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
            opening_balance=Decimal("0"), closing_balance=Decimal("40"),
            created_by=self.user,
        )
        line = BankStatementLine.objects.create(
            statement=statement, line_date=date(2026, 1, 8),
            external_reference="BANK-INV-44", description="Invoice payment",
            amount=Decimal("40"),
        )
        matched = match_statement_line(line.pk, self.user, transaction_id=movement.pk)
        self.assertEqual(matched.status, BankStatementLine.Status.MATCHED)
        self.assertEqual(matched.matched_transaction_id, movement.pk)
        completed = complete_reconciliation(statement.pk, self.user)
        self.assertEqual(completed.status, BankStatement.Status.RECONCILED)

    def test_payment_rejects_treasury_account_from_another_company(self):
        foreign_gl = Account.objects.create(company=Company.objects.create(
            code="POST-F", name="Foreign", country="IT", base_currency="EUR",
            timezone="Europe/Rome"
        ), code="1001", name="Foreign Bank", account_type="asset")
        foreign_company = foreign_gl.company
        foreign_account = TreasuryAccount.objects.create(
            company=foreign_company, name="Foreign Bank", kind=TreasuryAccount.Kind.BANK,
            gl_account=foreign_gl, currency=self.eur,
        )
        invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, issue_date=date(2026,1,5),
        )
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        with self.assertRaises(ValidationError):
            Payment.objects.create(
                invoice=invoice, treasury_account=foreign_account,
                payment_date=date(2026,1,8), amount=Decimal("10"),
            )

    def test_payment_cannot_post_before_invoice_journal(self):
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, issue_date=date(2026,1,5))
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        payment = Payment.objects.create(invoice=invoice, payment_date=date(2026,1,8), amount=Decimal("40"))
        with self.assertRaises(ValidationError):
            post_payment_to_journal(payment.pk, self.user)


    def test_owner_can_save_company_invoice_account_mappings(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.OWNER)
        self.client.force_login(self.user)
        response = self.client.post(
            f"/companies/{self.company.pk}/sales/accounting-settings/",
            {
                "receivable_account": self.ar.pk,
                "payable_account": self.ap.pk,
                "sales_revenue_account": self.revenue.pk,
                "purchase_expense_account": self.expense.pk,
                "output_tax_account": self.output_tax.pk,
                "input_tax_account": self.input_tax.pk,
                "cash_account": self.cash.pk,
                "reason": "تهيئة حسابات دورة الفواتير",
            },
        )
        self.assertEqual(response.status_code, 302)
        profile = InvoiceAccountingProfile.objects.get(company=self.company)
        self.assertEqual(profile.receivable_account_id, self.ar.pk)
        self.assertEqual(profile.cash_account_id, self.cash.pk)
        audit = AuditLog.objects.filter(company=self.company, entity_type="InvoiceAccountingProfile").latest("created_at")
        self.assertEqual(audit.reason, "تهيئة حسابات دورة الفواتير")

    def test_viewer_cannot_change_company_invoice_account_mappings(self):
        viewer = get_user_model().objects.create_user(username="posting-viewer", password="not-used-test-password")
        CompanyMembership.objects.create(company=self.company, user=viewer, role=CompanyMembership.VIEWER)
        self.client.force_login(viewer)
        response = self.client.post(
            f"/companies/{self.company.pk}/sales/accounting-settings/",
            {
                "receivable_account": self.ar.pk,
                "payable_account": self.ap.pk,
                "sales_revenue_account": self.revenue.pk,
                "purchase_expense_account": self.expense.pk,
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(InvoiceAccountingProfile.objects.get(company=self.company).receivable_account_id, self.ar.pk)


    def test_customer_statement_uses_posted_party_lines_and_company_scope(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        invoice = Invoice.objects.create(company=self.company, party=self.party, currency=self.eur, kind=Invoice.Kind.SALES, number=77, issue_date=date(2026,1,5))
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=Decimal("100"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(invoice=invoice, payment_date=date(2026,1,8), amount=Decimal("40"))
        post_payment_to_journal(payment.pk, self.user)
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/parties/{self.party.pk}/statement/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Customer")
        self.assertContains(response, "60,0000")
        foreign_party = Party.objects.create(company=Company.objects.create(code="POST-B", name="Other", country="IT", base_currency="EUR", timezone="Europe/Rome"), code="C-FOREIGN", name="Foreign Party", kind=Party.Kind.CUSTOMER)
        foreign_response = self.client.get(f"/companies/{self.company.pk}/sales/parties/{foreign_party.pk}/statement/")
        self.assertEqual(foreign_response.status_code, 404)


    def test_supplier_statement_tracks_purchase_payable_credit_balance(self):
        supplier = Party.objects.create(company=self.company, code="S-POST", name="Supplier", kind=Party.Kind.SUPPLIER)
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        invoice = Invoice.objects.create(company=self.company, party=supplier, currency=self.eur, kind=Invoice.Kind.PURCHASE, number=78, issue_date=date(2026,1,6))
        InvoiceLine.objects.create(invoice=invoice, description="Supplies", quantity=1, unit_price=Decimal("125"))
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        entry = post_invoice_to_journal(invoice.pk, self.user)
        payable = next(line for line in entry.lines.all() if line.account_id == self.ap.pk)
        self.assertEqual(payable.party_id, supplier.pk)
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/parties/{supplier.pk}/statement/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "125,0000")
        excel = self.client.get(f"/companies/{self.company.pk}/sales/parties/{supplier.pk}/statement/excel/")
        word = self.client.get(f"/companies/{self.company.pk}/sales/parties/{supplier.pk}/statement/word/")
        self.assertEqual(excel.status_code, 200)
        self.assertIn("spreadsheetml", excel["Content-Type"])
        self.assertEqual(word.status_code, 200)
        self.assertIn("wordprocessingml", word["Content-Type"])


class InvoicePrintAccessTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="PRINT-A", name="Print Company", country="IT", base_currency="EUR", timezone="Europe/Rome")
        self.other = Company.objects.create(code="PRINT-B", name="Other Company", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        CompanyCurrency.objects.create(company=self.other, currency=self.eur, is_enabled=True, is_default=True)
        self.party = Party.objects.create(company=self.company, code="P-1", name="عميل الطباعة", kind=Party.Kind.CUSTOMER)
        self.invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=7, issue_date=date(2026, 12, 1),
            notes="ملاحظة اختبار الطباعة",
        )
        InvoiceLine.objects.create(
            invoice=self.invoice, description="خدمة محاسبية",
            quantity=Decimal("2"), unit_price=Decimal("25"),
        )
        self.user = get_user_model().objects.create_user(username="invoice-print-user", password="not-used-test-password")

    def test_invoice_accounting_settings_requires_login(self):
        response = self.client.get(
            f"/companies/{self.company.pk}/sales/accounting-settings/"
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.url)

    def test_company_member_can_open_print_document_with_invoice_totals(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/{self.invoice.pk}/print/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "عميل الطباعة")
        self.assertContains(response, "خدمة محاسبية")
        self.assertContains(response, "50,0000 EUR")
        self.assertContains(response, "window.print()")

    def test_member_cannot_print_an_invoice_from_another_company(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        foreign_party = Party.objects.create(company=self.other, code="P-2", name="Foreign", kind=Party.Kind.CUSTOMER)
        foreign_invoice = Invoice.objects.create(
            company=self.other, party=foreign_party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=1, issue_date=date(2026, 12, 1),
        )
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/{foreign_invoice.pk}/print/")
        self.assertEqual(response.status_code, 404)


    def test_invoice_register_exports_company_scoped_excel(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        foreign_party = Party.objects.create(company=self.other, code="P-3", name="Foreign Excel", kind=Party.Kind.CUSTOMER)
        Invoice.objects.create(company=self.other, party=foreign_party, currency=self.eur, kind=Invoice.Kind.SALES, number=88, issue_date=date(2026, 12, 2))
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/export/excel/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        values = list(workbook.active.values)
        self.assertIn("عميل الطباعة", [row[3] for row in values[1:]])
        self.assertNotIn("Foreign Excel", [row[3] for row in values[1:]])

    def test_invoice_register_exports_word_document(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/export/word/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        document = Document(BytesIO(response.content))
        self.assertIn("عميل الطباعة", " ".join(cell.text for row in document.tables[0].rows for cell in row.cells))

    def test_individual_invoice_exports_word_document(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/{self.invoice.pk}/word/")
        self.assertEqual(response.status_code, 200)
        document = Document(BytesIO(response.content))
        body = " ".join(p.text for p in document.paragraphs) + " " + " ".join(cell.text for row in document.tables[0].rows for cell in row.cells)
        self.assertIn("خدمة محاسبية", body)
        self.assertIn("50.0000", body)

    def test_draft_notes_can_be_saved_and_finalized_but_not_edited_afterwards(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.OWNER)
        self.client.force_login(self.user)
        response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/",
            {"title": "متابعة العميل", "content": "مراجعة المستندات الأسبوع القادم"},
        )
        self.assertEqual(response.status_code, 302)
        note = DraftNote.objects.get(company=self.company, title="متابعة العميل")
        self.assertEqual(note.status, DraftNote.Status.DRAFT)
        self.assertTrue(AuditLog.objects.filter(
            company=self.company, entity_type="DraftNote", object_id=str(note.pk),
            action=AuditLog.Action.CREATE,
        ).exists())
        response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/{note.pk}/",
            {"action": "save", "title": "متابعة العميل المعدلة", "content": "تحديث المسودة"},
        )
        self.assertEqual(response.status_code, 302)
        note.refresh_from_db()
        self.assertEqual(note.content, "تحديث المسودة")
        self.assertTrue(AuditLog.objects.filter(
            company=self.company, entity_type="DraftNote", object_id=str(note.pk),
            action=AuditLog.Action.UPDATE, reason="تعديل مسودة ملاحظة",
        ).exists())
        response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/{note.pk}/",
            {"action": "finalize"},
        )
        self.assertEqual(response.status_code, 302)
        note.refresh_from_db()
        self.assertEqual(note.status, DraftNote.Status.FINALIZED)
        self.assertIsNotNone(note.finalized_at)
        self.assertTrue(AuditLog.objects.filter(
            company=self.company, entity_type="DraftNote", object_id=str(note.pk),
            action=AuditLog.Action.UPDATE, reason="اعتماد الملاحظة نهائياً",
        ).exists())
        with self.assertRaises(ValidationError):
            note.content = "محاولة تغيير بعد الاعتماد"
            note.save()

    def test_stale_note_instance_cannot_change_or_delete_after_finalization(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.OWNER)
        note = DraftNote.objects.create(
            company=self.company, author=self.user, title="ملاحظة تثبيت",
            content="نسخة أصلية",
        )
        stale = DraftNote.objects.get(pk=note.pk)
        self.client.force_login(self.user)
        response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/{note.pk}/",
            {"action": "finalize"},
        )
        self.assertEqual(response.status_code, 302)
        stale.content = "تغيير من نسخة قديمة"
        with self.assertRaises(ValidationError):
            stale.save()
        with self.assertRaises(ValidationError):
            stale.delete()
        note.refresh_from_db()
        self.assertEqual(note.status, DraftNote.Status.FINALIZED)
        self.assertEqual(note.content, "نسخة أصلية")

    def test_note_status_and_finalization_timestamp_must_match(self):
        note = DraftNote(
            company=self.company, author=self.user, title="Invalid final note",
            status=DraftNote.Status.FINALIZED,
        )
        with self.assertRaises(ValidationError):
            note.save()
        from django.utils import timezone
        draft_with_timestamp = DraftNote(
            company=self.company, author=self.user, title="Invalid draft",
            status=DraftNote.Status.DRAFT, finalized_at=timezone.now(),
        )
        with self.assertRaises(ValidationError):
            draft_with_timestamp.save()

    def test_viewer_can_read_draft_notes_but_cannot_create_edit_or_finalize(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        note = DraftNote.objects.create(
            company=self.company, author=self.user, title="ملاحظة للقراءة",
            content="محتوى محفوظ كمسودة",
        )
        self.client.force_login(self.user)

        list_response = self.client.get(f"/companies/{self.company.pk}/sales/notes/")
        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, "ملاحظة للقراءة")
        self.assertNotContains(list_response, "إنشاء مسودة جديدة")

        detail_response = self.client.get(f"/companies/{self.company.pk}/sales/notes/{note.pk}/")
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, "محتوى محفوظ كمسودة")
        self.assertNotContains(detail_response, "اعتماد الملاحظة نهائياً")

        create_response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/",
            {"title": "غير مسموح", "content": "محتوى"},
        )
        self.assertEqual(create_response.status_code, 403)
        edit_response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/{note.pk}/",
            {"action": "save", "title": "تغيير غير مسموح", "content": "تغيير"},
        )
        self.assertEqual(edit_response.status_code, 403)
        finalize_response = self.client.post(
            f"/companies/{self.company.pk}/sales/notes/{note.pk}/",
            {"action": "finalize"},
        )
        self.assertEqual(finalize_response.status_code, 403)

        note.refresh_from_db()
        self.assertEqual(note.status, DraftNote.Status.DRAFT)
        self.assertEqual(note.title, "ملاحظة للقراءة")
        self.assertEqual(note.content, "محتوى محفوظ كمسودة")
        self.assertEqual(DraftNote.objects.filter(company=self.company).count(), 1)


    def test_individual_invoice_exports_excel_with_lines_and_payment_sheet(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        self.client.force_login(self.user)
        response = self.client.get(f"/companies/{self.company.pk}/sales/{self.invoice.pk}/excel/")
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        self.assertEqual(workbook.sheetnames, ["الفاتورة", "الدفعات"])
        rows = list(workbook["الفاتورة"].values)
        self.assertIn("خدمة محاسبية", [row[0] for row in rows if row])


    def test_sales_reports_export_excel_and_word_are_company_scoped(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        foreign_party = Party.objects.create(company=self.other, code="P-REPORT-X", name="Foreign Export Party", kind=Party.Kind.CUSTOMER)
        Invoice.objects.create(company=self.other, party=foreign_party, currency=self.eur, kind=Invoice.Kind.SALES, number=999, issue_date=date(2026, 12, 1))
        self.client.force_login(self.user)
        base = f"/companies/{self.company.pk}/sales/reports/export/"
        excel = self.client.get(base + "excel/", {"from": "2026-12-01", "to": "2026-12-31"})
        word = self.client.get(base + "word/", {"from": "2026-12-01", "to": "2026-12-31"})
        bad = self.client.get(base + "excel/", {"from": "not-a-date"})
        self.assertEqual(excel.status_code, 200)
        self.assertEqual(word.status_code, 200)
        self.assertEqual(bad.status_code, 400)
        workbook = load_workbook(BytesIO(excel.content), read_only=True)
        self.assertEqual(workbook.sheetnames, ["ملخص العملات", "الفواتير", "الدفعات"])
        invoice_rows = list(workbook["الفواتير"].values)
        self.assertIn("عميل الطباعة", [row[2] for row in invoice_rows[1:]])
        self.assertNotIn("Foreign Export Party", [row[2] for row in invoice_rows[1:]])
        document = Document(BytesIO(word.content))
        body = " ".join(p.text for p in document.paragraphs) + " " + " ".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
        self.assertIn("عميل الطباعة", body)
        self.assertNotIn("Foreign Export Party", body)

    def test_sales_reports_filter_dates_and_never_mix_company_records(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.VIEWER)
        foreign_party = Party.objects.create(company=self.other, code="P-4", name="Foreign Report Party", kind=Party.Kind.CUSTOMER)
        Invoice.objects.create(
            company=self.other, party=foreign_party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=91, issue_date=date(2026, 12, 1),
        )
        later_invoice = Invoice.objects.create(
            company=self.company, party=self.party, currency=self.eur,
            kind=Invoice.Kind.SALES, number=888, issue_date=date(2026, 12, 15),
        )
        self.client.force_login(self.user)
        response = self.client.get(
            f"/companies/{self.company.pk}/sales/reports/",
            {"from": "2026-12-01", "to": "2026-12-01"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "عميل الطباعة")
        self.assertNotContains(response, "Foreign Report Party")
        self.assertContains(response, "EUR")
        self.assertNotContains(response, str(later_invoice.number))



class ReceivablesPayablesAgingTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="AGE-A", name="Aging Co", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.currency = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.currency, is_enabled=True, is_default=True)
        self.customer = Party.objects.create(company=self.company, code="AGE-C1", name="Aging Customer", kind=Party.Kind.CUSTOMER)
        self.user = get_user_model().objects.create_user(username="aging-owner", password="test-password")
        self.ar = Account.objects.create(company=self.company, code="1100", name="Receivables", account_type="asset")
        self.ap = Account.objects.create(company=self.company, code="2100", name="Payables", account_type="liability")
        self.revenue = Account.objects.create(company=self.company, code="4100", name="Sales", account_type="revenue")
        self.expense = Account.objects.create(company=self.company, code="5100", name="Purchases", account_type="expense")
        self.cash = Account.objects.create(company=self.company, code="1000", name="Cash", account_type="asset")
        InvoiceAccountingProfile.objects.create(
            company=self.company, receivable_account=self.ar, payable_account=self.ap,
            sales_revenue_account=self.revenue, purchase_expense_account=self.expense, cash_account=self.cash,
        )
        year = FiscalYear.objects.create(company=self.company, code="2026", name="2026", start_date=date(2026,1,1), end_date=date(2026,12,31))
        AccountingPeriod.objects.create(fiscal_year=year, period_number=1, name="January", start_date=date(2026,1,1), end_date=date(2026,1,31))
        self.viewer = get_user_model().objects.create_user(username="aging-viewer", password="test-password")
        CompanyMembership.objects.create(company=self.company, user=self.viewer, role=CompanyMembership.VIEWER)

    def test_aging_uses_only_posted_invoices_and_posted_payments(self):
        invoice = Invoice.objects.create(
            company=self.company, party=self.customer, currency=self.currency,
            kind=Invoice.Kind.SALES, number=12, issue_date=date(2026,1,5), due_date=date(2026,1,31),
        )
        InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=100)
        invoice.refresh_from_db()
        invoice.status = Invoice.Status.ISSUED
        invoice.save()
        post_invoice_to_journal(invoice.pk, self.user)
        payment = Payment.objects.create(invoice=invoice, payment_date=date(2026,1,8), amount=40)
        self.assertEqual(invoice.paid_total, Decimal("0"))
        self.assertEqual(invoice.balance_due, Decimal("100.0000"))
        self.client.force_login(self.viewer)
        url = f"/companies/{self.company.pk}/sales/reports/aging/"
        response = self.client.get(url, {"as_of": "2026-03-17"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "100,0000")
        self.assertContains(response, "45")
        post_payment_to_journal(payment.pk, self.user)
        invoice.refresh_from_db()
        self.assertEqual(invoice.paid_total, Decimal("40.0000"))
        self.assertEqual(invoice.balance_due, Decimal("60.0000"))
        response = self.client.get(url, {"as_of": "2026-03-17"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "60,0000")
        self.assertNotContains(response, "100,0000")

    def test_aging_exports_excel_and_word_and_rejects_bad_date(self):
        CompanyMembership.objects.create(company=self.company, user=self.user, role=CompanyMembership.OWNER)
        self.client.force_login(self.user)
        base = f"/companies/{self.company.pk}/sales/reports/aging/export/"
        excel = self.client.get(base + "excel/", {"as_of": "2026-03-17"})
        word = self.client.get(base + "word/", {"as_of": "2026-03-17"})
        bad = self.client.get(base + "excel/", {"as_of": "not-a-date"})
        self.assertEqual(excel.status_code, 200)
        self.assertEqual(word.status_code, 200)
        self.assertEqual(bad.status_code, 400)
        self.assertIn("spreadsheetml", excel["Content-Type"])
        self.assertIn("wordprocessingml", word["Content-Type"])




class TaxCodeManagementViewTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="TAX-UI", name="Tax UI Co", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.other = Company.objects.create(code="TAX-OTHER", name="Other Co", country="SY", base_currency="SYP", timezone="Asia/Damascus")
        self.owner = get_user_model().objects.create_user(username="tax-ui-owner", password="test-password")
        CompanyMembership.objects.create(company=self.company, user=self.owner, role=CompanyMembership.OWNER)
        self.url = f"/companies/{self.company.pk}/sales/tax-codes/"

    def test_owner_can_create_company_scoped_tax_code_and_audit_it(self):
        self.client.force_login(self.owner)
        response = self.client.post(self.url, {
            "action": "create", "code": "VAT-21", "name": "Standard VAT",
            "rate": "21", "effective_from": "2026-01-01", "reason": "Official company tax setup",
        })
        self.assertEqual(response.status_code, 302)
        code = TaxCode.objects.get(company=self.company, code="VAT-21")
        self.assertEqual(code.country_code, "BE")
        self.assertEqual(code.rate, Decimal("21"))
        self.assertTrue(AuditLog.objects.filter(company=self.company, entity_type="TaxCode", object_id=str(code.pk)).exists())
        self.assertFalse(TaxCode.objects.filter(company=self.other).exists())

    def test_tax_code_list_is_company_scoped_and_viewer_cannot_create(self):
        TaxCode.objects.create(company=self.company, country_code="BE", code="BE-1", name="Belgium", rate=6, effective_from=date(2026, 1, 1))
        TaxCode.objects.create(company=self.other, country_code="SY", code="SY-1", name="Syria", rate=5, effective_from=date(2026, 1, 1))
        viewer = get_user_model().objects.create_user(username="tax-ui-viewer", password="test-password")
        CompanyMembership.objects.create(company=self.company, user=viewer, role=CompanyMembership.VIEWER)
        self.client.force_login(viewer)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "BE-1")
        self.assertNotContains(response, "SY-1")
        self.assertNotContains(response, "إضافة رمز ضريبي")
        denied = self.client.post(self.url, {"action": "create"})
        self.assertEqual(denied.status_code, 403)

    def test_owner_can_deactivate_without_deleting_tax_code(self):
        code = TaxCode.objects.create(company=self.company, country_code="BE", code="BE-OLD", name="Old rate", rate=6, effective_from=date(2025, 1, 1))
        self.client.force_login(self.owner)
        response = self.client.post(self.url, {
            "action": "deactivate", "tax_code_id": code.pk, "reason": "Rate replaced",
        })
        self.assertEqual(response.status_code, 302)
        code.refresh_from_db()
        self.assertFalse(code.is_active)
        self.assertTrue(TaxCode.objects.filter(pk=code.pk).exists())


class CompanyTaxCodeTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(code="TAX-BE", name="Belgium Co", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        self.currency = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.currency, is_enabled=True, is_default=True)
        self.customer = Party.objects.create(company=self.company, code="TAX-C", name="Tax customer", kind=Party.Kind.CUSTOMER)
        self.supplier = Party.objects.create(company=self.company, code="TAX-S", name="Tax supplier", kind=Party.Kind.SUPPLIER)

    def test_company_tax_code_calculates_exclusive_tax_and_snapshots_label(self):
        code = TaxCode.objects.create(
            company=self.company, country_code="BE", code="VAT-21", name="VAT Standard",
            rate=Decimal("21"), effective_from=date(2026, 1, 1),
        )
        invoice = Invoice.objects.create(company=self.company, party=self.customer, currency=self.currency, kind=Invoice.Kind.SALES, issue_date=date(2026, 2, 1))
        line = InvoiceLine.objects.create(invoice=invoice, description="Service", quantity=1, unit_price=100, tax_code=code)
        self.assertEqual(line.tax_rate, Decimal("21"))
        self.assertEqual(line.tax_amount, Decimal("21.0000"))
        self.assertEqual(line.line_total, Decimal("121.0000"))
        code.name = "Renamed VAT"
        code.rate = Decimal("22")
        code.save()
        line.refresh_from_db()
        self.assertEqual(line.tax_code_name, "VAT Standard")
        self.assertEqual(line.tax_rate, Decimal("21.0000"))
        self.assertEqual(line.tax_amount, Decimal("21.0000"))

    def test_tax_inclusive_code_extracts_tax_without_increasing_total(self):
        code = TaxCode.objects.create(
            company=self.company, country_code="BE", code="VAT-IN", name="VAT Included",
            rate=Decimal("10"), effective_from=date(2026, 1, 1), tax_inclusive=True,
        )
        invoice = Invoice.objects.create(company=self.company, party=self.customer, currency=self.currency, kind=Invoice.Kind.SALES, issue_date=date(2026, 2, 1))
        line = InvoiceLine.objects.create(invoice=invoice, description="Inclusive service", quantity=1, unit_price=110, tax_code=code)
        self.assertEqual(line.tax_amount, Decimal("10.0000"))
        self.assertEqual(line.line_total, Decimal("110.0000"))

    def test_tax_code_rejects_another_company_or_country_and_expired_code(self):
        foreign = TaxCode(
            company=self.company, country_code="SY", code="FOREIGN", name="Foreign tax",
            rate=Decimal("5"), effective_from=date(2026, 1, 1),
        )
        with self.assertRaises(ValidationError):
            foreign.full_clean()
        expired = TaxCode.objects.create(
            company=self.company, country_code="BE", code="OLD", name="Expired tax",
            rate=Decimal("6"), effective_from=date(2025, 1, 1), effective_to=date(2025, 12, 31),
        )
        invoice = Invoice.objects.create(company=self.company, party=self.customer, currency=self.currency, kind=Invoice.Kind.SALES, issue_date=date(2026, 2, 1))
        with self.assertRaises(ValidationError):
            InvoiceLine.objects.create(invoice=invoice, description="Expired", quantity=1, unit_price=100, tax_code=expired)
