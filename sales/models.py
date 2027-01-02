from decimal import Decimal, ROUND_HALF_UP
from django.db.models import Sum
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q, F
from django.conf import settings
from core.models import Company
from parties.models import Party
from currencies.models import Currency, ExchangeRate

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

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.pk:
            current = type(self).objects.select_for_update().filter(pk=self.pk).first()
            if current and current.status in (self.Status.ISSUED, self.Status.VOID):
                raise ValidationError("الفاتورة المعتمدة أو الملغاة غير قابلة للتعديل.")
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def paid_total(self):
        # A recorded payment is not an accounting settlement until its journal is posted.
        from accounting.models import JournalEntry
        payment_ids = list(self.payments.values_list("pk", flat=True))
        if not payment_ids:
            return Decimal("0")
        posted_references = JournalEntry.objects.filter(
            company_id=self.company_id,
            status=JournalEntry.Status.POSTED,
            reference__in=[f"FINORA-PAYMENT-{payment_id}" for payment_id in payment_ids],
        ).values_list("reference", flat=True)
        posted_ids = [
            int(reference.rsplit("-", 1)[-1])
            for reference in posted_references
            if reference.rsplit("-", 1)[-1].isdigit()
        ]
        return self.payments.filter(pk__in=posted_ids).aggregate(
            total=Sum("amount")
        )["total"] or Decimal("0")

    @property
    def balance_due(self):
        return self.grand_total - self.paid_total

    def recalculate_totals(self):
        lines = list(self.lines.all())
        precision = Decimal("0.0001")
        self.subtotal = sum((line.quantity * line.unit_price for line in lines), Decimal("0")).quantize(precision, rounding=ROUND_HALF_UP)
        self.discount_total = sum((line.discount_amount for line in lines), Decimal("0")).quantize(precision, rounding=ROUND_HALF_UP)
        self.tax_total = sum((line.tax_amount for line in lines), Decimal("0")).quantize(precision, rounding=ROUND_HALF_UP)
        self.grand_total = sum((line.line_total for line in lines), Decimal("0")).quantize(precision, rounding=ROUND_HALF_UP)
        type(self).objects.filter(pk=self.pk).update(
            subtotal=self.subtotal, discount_total=self.discount_total,
            tax_total=self.tax_total, grand_total=self.grand_total
        )

    def __str__(self):
        return f"{self.get_kind_display()} #{self.number or 'مسودة'}"


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="lines")
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)
    unit_price = models.DecimalField(max_digits=24, decimal_places=4)
    discount_amount = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    tax_code = models.ForeignKey("sales.TaxCode", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_lines")
    tax_code_name = models.CharField(max_length=160, blank=True)
    tax_inclusive = models.BooleanField(default=False)
    tax_rate = models.DecimalField(max_digits=9, decimal_places=4, default=0)
    tax_recoverable = models.BooleanField(default=False)
    tax_amount = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    line_total = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    item = models.ForeignKey("inventory.Item", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_lines")
    warehouse = models.ForeignKey("inventory.Warehouse", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_lines")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="invoice_line_quantity_positive"),
            models.CheckConstraint(condition=Q(unit_price__gte=0) & Q(discount_amount__gte=0) & Q(tax_rate__gte=0) & Q(tax_amount__gte=0) & Q(line_total__gte=0), name="invoice_line_amounts_nonnegative"),
        ]

    def clean(self):
        super().clean()
        if self.invoice_id and self.invoice.status != Invoice.Status.DRAFT:
            raise ValidationError("لا يمكن تعديل تفاصيل فاتورة غير مسودة.")
        if self.item_id or self.warehouse_id:
            if not self.item_id or not self.warehouse_id:
                raise ValidationError("اختر الصنف والمستودع معاً.")
            if self.item.company_id != self.invoice.company_id or self.warehouse.company_id != self.invoice.company_id:
                raise ValidationError("الصنف والمستودع يجب أن يتبعا شركة الفاتورة.")
            if self.item.kind != "product" or not self.item.track_stock:
                raise ValidationError("يمكن ربط بند الفاتورة بصنف مخزني متتبع فقط.")
            if not self.item.is_active or not self.warehouse.is_active:
                raise ValidationError("الصنف أو المستودع غير نشط.")
        if self.tax_code_id:
            tax_code = self.tax_code
            if tax_code.company_id != self.invoice.company_id or not tax_code.is_active:
                raise ValidationError({"tax_code": "رمز الضريبة غير نشط أو لا يتبع الشركة."})
            if tax_code.country_code != self.invoice.company.country:
                raise ValidationError({"tax_code": "رمز الضريبة لا يطابق بلد الشركة."})
            if not tax_code.effective_from <= self.invoice.issue_date or (tax_code.effective_to and self.invoice.issue_date > tax_code.effective_to):
                raise ValidationError({"tax_code": "رمز الضريبة غير ساري بتاريخ الفاتورة."})
            self.tax_code_name = tax_code.name
            self.tax_rate = tax_code.rate
            self.tax_inclusive = tax_code.tax_inclusive
            self.tax_recoverable = tax_code.recoverable if self.invoice.kind == Invoice.Kind.PURCHASE else False
        if self.discount_amount > self.quantity * self.unit_price:
            raise ValidationError({"discount_amount": "الخصم يتجاوز قيمة السطر."})
        if self.tax_rate > 100:
            raise ValidationError({"tax_rate": "نسبة الضريبة لا يمكن أن تتجاوز 100%."})

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.invoice_id:
            locked_invoice = Invoice.objects.select_for_update().get(pk=self.invoice_id)
            if locked_invoice.status != Invoice.Status.DRAFT:
                raise ValidationError("لا يمكن إضافة أو تعديل تفاصيل فاتورة غير مسودة.")
            self.invoice = locked_invoice
        self.full_clean()
        quantity = Decimal(str(self.quantity))
        unit_price = Decimal(str(self.unit_price))
        discount = Decimal(str(self.discount_amount or 0))
        tax_rate = Decimal(str(self.tax_rate or 0))
        gross = (quantity * unit_price).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        taxable = gross - discount
        if self.tax_inclusive:
            self.tax_amount = (taxable * tax_rate / (Decimal("100") + tax_rate)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) if tax_rate else Decimal("0.0000")
            self.line_total = taxable
        else:
            self.tax_amount = (taxable * tax_rate / Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            self.line_total = taxable + self.tax_amount
        super().save(*args, **kwargs)
        self.invoice.recalculate_totals()

    @transaction.atomic
    def delete(self, *args, **kwargs):
        invoice = Invoice.objects.select_for_update().get(pk=self.invoice_id)
        if invoice.status != Invoice.Status.DRAFT:
            raise ValidationError("لا يمكن حذف تفاصيل فاتورة غير مسودة.")
        result = super().delete(*args, **kwargs)
        invoice.recalculate_totals()
        return result


class Payment(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    treasury_account = models.ForeignKey(
        "treasury.TreasuryAccount", on_delete=models.PROTECT,
        null=True, blank=True, related_name="invoice_payments",
    )
    payment_date = models.DateField()
    amount = models.DecimalField(max_digits=24, decimal_places=4)
    exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, default=1)
    reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="invoice_payment_amount_positive"),
            models.CheckConstraint(condition=Q(exchange_rate__gt=0), name="invoice_payment_exchange_rate_positive"),
        ]

    def clean(self):
        super().clean()
        if self.exchange_rate <= 0:
            raise ValidationError({"exchange_rate": "سعر صرف الدفعة يجب أن يكون موجباً."})
        if self.invoice_id:
            invoice = self.invoice
            if invoice.status != Invoice.Status.ISSUED:
                raise ValidationError("لا يمكن تسجيل دفعة إلا على فاتورة معتمدة.")
            paid = invoice.payments.exclude(pk=self.pk).aggregate(total=Sum("amount"))["total"] or Decimal("0")
            if paid + self.amount > invoice.grand_total:
                raise ValidationError({"amount": "قيمة الدفعة تتجاوز الرصيد المستحق."})
            if self.treasury_account_id:
                account = self.treasury_account
                if account.company_id != invoice.company_id:
                    raise ValidationError({"treasury_account": "حساب الصندوق أو البنك لا يتبع شركة الفاتورة."})
                if account.currency_id != invoice.currency_id:
                    raise ValidationError({"treasury_account": "عملة حساب الصندوق أو البنك يجب أن تطابق عملة الفاتورة."})
                if not account.is_active:
                    raise ValidationError({"treasury_account": "حساب الصندوق أو البنك غير نشط."})

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("سجل الدفعة غير قابل للتعديل؛ سجّل حركة تصحيحية بدلاً من تغييره.")
        if not self.invoice_id:
            raise ValidationError({"invoice": "الفاتورة مطلوبة."})
        with transaction.atomic():
            locked_invoice = Invoice.objects.select_for_update().select_related("currency", "company").get(pk=self.invoice_id)
            self.invoice = locked_invoice
            base_currency = Currency.objects.filter(code=locked_invoice.company.base_currency, is_active=True).first()
            if base_currency is None:
                raise ValidationError("العملة الأساسية للشركة غير موجودة.")
            if locked_invoice.currency_id == base_currency.pk:
                self.exchange_rate = Decimal("1")
            else:
                rate = ExchangeRate.objects.filter(
                    company=locked_invoice.company,
                    from_currency=locked_invoice.currency,
                    to_currency=base_currency,
                    effective_date__lte=self.payment_date,
                ).order_by("-effective_date", "-id").first()
                if rate is None:
                    raise ValidationError("لا يوجد سعر صرف معتمد بتاريخ الدفعة أو قبله.")
                self.exchange_rate = rate.rate
            self.full_clean()
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("لا يمكن حذف دفعة مسجلة.")


class InvoiceAccountingProfile(models.Model):
    """Company-specific ledger mapping required before invoice journal posting."""
    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="invoice_accounting_profile")
    receivable_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="invoice_profiles_receivable")
    payable_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="invoice_profiles_payable")
    sales_revenue_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="invoice_profiles_revenue")
    purchase_expense_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, related_name="invoice_profiles_expense")
    output_tax_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_output_tax")
    input_tax_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_input_tax")
    cash_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_cash")
    inventory_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_inventory")
    cost_of_goods_sold_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_cogs")
    fx_gain_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_fx_gain")
    fx_loss_account = models.ForeignKey("accounting.Account", on_delete=models.PROTECT, null=True, blank=True, related_name="invoice_profiles_fx_loss")
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        expected = {
            "receivable_account": "asset",
            "payable_account": "liability",
            "sales_revenue_account": "revenue",
            "purchase_expense_account": "expense",
            "output_tax_account": "liability",
            "input_tax_account": "asset",
            "cash_account": "asset",
            "inventory_account": "asset",
            "cost_of_goods_sold_account": "expense",
            "fx_gain_account": "revenue",
            "fx_loss_account": "expense",
        }
        errors = {}
        for field, account_type in expected.items():
            account = getattr(self, field, None)
            if account is None:
                continue
            if account.company_id != self.company_id:
                errors[field] = "يجب أن يتبع الحساب الشركة نفسها."
            elif account.account_type != account_type or account.is_group or not account.allow_entries or not account.is_active:
                errors[field] = "نوع الحساب أو حالته لا يناسب هذا الربط."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"إعدادات ترحيل الفواتير — {self.company.name}"



class TaxCode(models.Model):
    """Company- and country-specific tax rule; invoice lines retain immutable snapshots."""
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="tax_codes")
    country_code = models.CharField(max_length=2)
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=160)
    rate = models.DecimalField(max_digits=9, decimal_places=4, default=0)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    tax_inclusive = models.BooleanField(default=False)
    recoverable = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code", "-effective_from"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code", "effective_from"], name="unique_company_tax_code_effective_date"),
            models.CheckConstraint(condition=Q(rate__gte=0) & Q(rate__lte=100), name="tax_code_rate_between_zero_and_hundred"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.company_id and self.country_code != self.company.country:
            errors["country_code"] = "بلد رمز الضريبة يجب أن يطابق بلد الشركة."
        if self.effective_to and self.effective_to < self.effective_from:
            errors["effective_to"] = "تاريخ انتهاء الضريبة يسبق تاريخ بدايتها."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} — {self.name} ({self.rate}%)"


class DraftNote(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        FINALIZED = "finalized", "نهائية"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="draft_notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="finora_draft_notes", db_index=False)
    title = models.CharField(max_length=160)
    content = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    finalized_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [
            models.Index(fields=["company", "status", "updated_at"], name="sales_note_company_status_idx"),
            models.Index(fields=["author"], name="sales_draftnote_author_idx"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if not self.title.strip():
            errors["title"] = "عنوان الملاحظة مطلوب."
        if self.status == self.Status.FINALIZED and self.finalized_at is None:
            errors["finalized_at"] = "يجب تسجيل وقت اعتماد الملاحظة النهائية."
        if self.status == self.Status.DRAFT and self.finalized_at is not None:
            errors["finalized_at"] = "لا يجوز تسجيل وقت اعتماد لمسودة غير معتمدة."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.select_for_update().filter(pk=self.pk).first()
            if previous and previous.status == self.Status.FINALIZED:
                raise ValidationError("الملاحظة النهائية غير قابلة للتعديل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        previous = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if previous and previous.status == self.Status.FINALIZED:
            raise ValidationError("لا يمكن حذف ملاحظة نهائية معتمدة.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return self.title
