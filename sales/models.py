from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q, F
from core.models import Company
from parties.models import Party
from currencies.models import Currency

class Invoice(models.Model):
    class Kind(models.TextChoices):
        SALES = "sales", "مبيعات"
        PURCHASE = "purchase", "مشتريات"
    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        ISSUED = "issued", "معتمدة"
        VOID = "void", "ملغاة"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="invoices")
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="invoices")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="invoices")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    number = models.PositiveIntegerField(null=True, blank=True)
    issue_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, default=1)
    subtotal = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    discount_total = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    tax_total = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    grand_total = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issue_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "kind", "number"], condition=Q(number__isnull=False), name="unique_invoice_number_per_company_kind"),
            models.CheckConstraint(condition=Q(exchange_rate__gt=0), name="invoice_exchange_rate_positive"),
            models.CheckConstraint(condition=Q(subtotal__gte=0) & Q(discount_total__gte=0) & Q(tax_total__gte=0) & Q(grand_total__gte=0), name="invoice_totals_nonnegative"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.company_id and self.party_id:
            party = Party.objects.filter(pk=self.party_id, company_id=self.company_id, is_active=True).first()
            allowed = (Party.Kind.CUSTOMER, Party.Kind.BOTH) if self.kind == self.Kind.SALES else (Party.Kind.SUPPLIER, Party.Kind.BOTH)
            if not party or party.kind not in allowed:
                errors["party"] = "الطرف غير تابع للشركة أو لا يناسب نوع الفاتورة."
        if self.due_date and self.issue_date and self.due_date < self.issue_date:
            errors["due_date"] = "تاريخ الاستحقاق لا يسبق تاريخ الفاتورة."
        if self.currency_id and self.company_id:
            from currencies.models import CompanyCurrency
            if self.currency.code != self.company.base_currency and not CompanyCurrency.objects.filter(company_id=self.company_id, currency_id=self.currency_id, is_enabled=True).exists():
                errors["currency"] = "عملة الفاتورة غير مفعلة لهذه الشركة."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).values_list("status", flat=True).first()
            if previous in (self.Status.ISSUED, self.Status.VOID):
                raise ValidationError("الفاتورة المعتمدة أو الملغاة غير قابلة للتعديل.")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_kind_display()} #{self.number or 'مسودة'}"


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="lines")
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)
    unit_price = models.DecimalField(max_digits=24, decimal_places=4)
    discount_amount = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    tax_rate = models.DecimalField(max_digits=9, decimal_places=4, default=0)
    tax_amount = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    line_total = models.DecimalField(max_digits=24, decimal_places=4, default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="invoice_line_quantity_positive"),
            models.CheckConstraint(condition=Q(unit_price__gte=0) & Q(discount_amount__gte=0) & Q(tax_rate__gte=0) & Q(tax_amount__gte=0) & Q(line_total__gte=0), name="invoice_line_amounts_nonnegative"),
        ]

    def clean(self):
        super().clean()
        if self.invoice_id and self.invoice.status != Invoice.Status.DRAFT:
            raise ValidationError("لا يمكن تعديل تفاصيل فاتورة غير مسودة.")
        if self.discount_amount > self.quantity * self.unit_price:
            raise ValidationError({"discount_amount": "الخصم يتجاوز قيمة السطر."})

    def save(self, *args, **kwargs):
        if self.invoice_id and Invoice.objects.filter(pk=self.invoice_id).exclude(status=Invoice.Status.DRAFT).exists():
            raise ValidationError("لا يمكن إضافة أو تعديل تفاصيل فاتورة غير مسودة.")
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if Invoice.objects.filter(pk=self.invoice_id).exclude(status=Invoice.Status.DRAFT).exists():
            raise ValidationError("لا يمكن حذف تفاصيل فاتورة غير مسودة.")
        return super().delete(*args, **kwargs)
