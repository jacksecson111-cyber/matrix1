from datetime import date
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from core.models import Company
from parties.models import Party
from currencies.models import Currency, CompanyCurrency
from .models import Invoice, InvoiceLine, Payment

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
        self.assertEqual(invoice.paid_total, Decimal("40"))
        self.assertEqual(invoice.balance_due, Decimal("59.0000"))
        with self.assertRaises(ValidationError):
            Payment.objects.create(invoice=invoice, payment_date=date(2026,1,3), amount=Decimal("60"))
