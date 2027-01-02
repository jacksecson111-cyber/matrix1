from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q, F


class Account(models.Model):
    TYPES = [
        ("asset", "الأصول"), ("liability", "الخصوم"),
        ("equity", "حقوق الملكية"), ("revenue", "الإيرادات"),
        ("expense", "المصروفات"),
    ]
    company = models.ForeignKey("core.Company", on_delete=models.PROTECT, related_name="accounts")
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=200)
    account_type = models.CharField(max_length=20, choices=TYPES)
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="children")
    is_group = models.BooleanField(default=False)
    allow_entries = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["company_id", "code"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code"], name="unique_account_code_per_company"),
            models.CheckConstraint(condition=Q(is_group=True, allow_entries=False) | Q(is_group=False), name="group_accounts_cannot_accept_entries"),
        ]

    def clean(self):
        super().clean()
        if self.is_group and self.allow_entries:
            raise ValidationError({"allow_entries": "الحساب التجميعي لا يقبل القيود المباشرة."})
        if self.parent_id:
            if self.parent.company_id != self.company_id:
                raise ValidationError({"parent": "الحساب الرئيسي يجب أن يتبع الشركة نفسها."})
            if not self.parent.is_group or self.parent.account_type != self.account_type:
                raise ValidationError({"parent": "اختر حساباً تجميعياً من النوع نفسه."})
            ancestor = self.parent
            while ancestor:
                if self.pk and ancestor.pk == self.pk:
                    raise ValidationError({"parent": "لا يمكن إنشاء دورة في شجرة الحسابات."})
                ancestor = ancestor.parent

    def __str__(self):
        return f"{self.code} - {self.name}"


class FiscalYear(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "مفتوحة"
        CLOSED = "closed", "مغلقة"
    company = models.ForeignKey("core.Company", on_delete=models.PROTECT, related_name="fiscal_years")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=100)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-start_date"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code"], name="unique_fiscal_year_code_per_company"),
            models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="fiscal_year_valid_dates"),
        ]

    def clean(self):
        super().clean()
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "نهاية السنة يجب أن تكون بعد بدايتها."})
        if self.company_id and self.start_date and self.end_date:
            overlaps = type(self).objects.filter(company_id=self.company_id, start_date__lte=self.end_date, end_date__gte=self.start_date)
            if self.pk:
                overlaps = overlaps.exclude(pk=self.pk)
            if overlaps.exists():
                raise ValidationError("توجد سنة مالية متداخلة للشركة نفسها.")

    def __str__(self):
        return f"{self.name} - {self.company.name}"


class AccountingPeriod(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "مفتوحة"
        CLOSED = "closed", "مغلقة"
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name="periods")
    period_number = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=100)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["fiscal_year_id", "period_number"]
        constraints = [
            models.UniqueConstraint(fields=["fiscal_year", "period_number"], name="unique_period_number_per_fiscal_year"),
            models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="accounting_period_valid_dates"),
            models.CheckConstraint(condition=Q(period_number__gte=1), name="accounting_period_number_positive"),
        ]

    @property
    def company(self):
        return self.fiscal_year.company

    def clean(self):
        super().clean()
        if self.fiscal_year_id and self.start_date and self.end_date:
            if self.start_date < self.fiscal_year.start_date or self.end_date > self.fiscal_year.end_date:
                raise ValidationError("يجب أن تقع الفترة ضمن حدود السنة المالية.")
            overlaps = type(self).objects.filter(fiscal_year_id=self.fiscal_year_id, start_date__lte=self.end_date, end_date__gte=self.start_date)
            if self.pk:
                overlaps = overlaps.exclude(pk=self.pk)
            if overlaps.exists():
                raise ValidationError("توجد فترة محاسبية متداخلة.")


class JournalEntry(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        POSTED = "posted", "مرحّل"
    company = models.ForeignKey("core.Company", on_delete=models.PROTECT, related_name="journal_entries")
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name="journal_entries")
    period = models.ForeignKey(AccountingPeriod, on_delete=models.PROTECT, related_name="journal_entries")
    entry_number = models.PositiveIntegerField(null=True, blank=True)
    entry_date = models.DateField()
    reference = models.CharField(max_length=100, blank=True)
    description = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    posted_at = models.DateTimeField(null=True, blank=True)
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="posted_journal_entries")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-entry_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "fiscal_year", "entry_number"], condition=Q(entry_number__isnull=False), name="unique_journal_number_per_company_year"),
            models.CheckConstraint(condition=Q(status="draft") | Q(status="posted", entry_number__isnull=False), name="posted_journal_must_have_number"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.fiscal_year_id and self.company_id and self.fiscal_year.company_id != self.company_id:
            errors["fiscal_year"] = "السنة المالية لا تتبع الشركة المحددة."
        if self.period_id and self.fiscal_year_id and self.period.fiscal_year_id != self.fiscal_year_id:
            errors["period"] = "الفترة لا تتبع السنة المالية المحددة."
        if self.entry_date and self.fiscal_year_id and not (self.fiscal_year.start_date <= self.entry_date <= self.fiscal_year.end_date):
            errors["entry_date"] = "تاريخ القيد خارج السنة المالية."
        if self.entry_date and self.period_id and not (self.period.start_date <= self.entry_date <= self.period.end_date):
            errors["entry_date"] = "تاريخ القيد خارج الفترة المحاسبية."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        with transaction.atomic():
            previous = type(self).objects.select_for_update().filter(pk=self.pk).values_list("status", flat=True).first() if self.pk else None
            if previous == self.Status.POSTED:
                raise ValidationError("القيد المرحّل غير قابل للتعديل.")
            if self.status == self.Status.POSTED and previous != self.Status.POSTED and not getattr(self, "_posting_authorized", False):
                raise ValidationError("لا يمكن ترحيل القيد مباشرة؛ استخدم خدمة الترحيل المحاسبي.")
            if self.period_id and self.fiscal_year_id:
                period = AccountingPeriod.objects.select_for_update().filter(pk=self.period_id).first()
                year = FiscalYear.objects.select_for_update().filter(pk=self.fiscal_year_id).first()
                if period is None or year is None:
                    raise ValidationError("السنة المالية أو الفترة المحددة غير موجودة.")
                if year.status != FiscalYear.Status.OPEN or period.status != AccountingPeriod.Status.OPEN:
                    raise ValidationError("لا يمكن إنشاء أو تعديل قيد في سنة مالية أو فترة مغلقة.")
                self.period = period
                self.fiscal_year = year
            self.full_clean()
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            locked = type(self).objects.select_for_update().filter(pk=self.pk).first()
            if locked is None:
                return (0, {})
            if locked.status == self.Status.POSTED:
                raise ValidationError("القيد المرحّل غير قابل للحذف.")
            return super().delete(*args, **kwargs)


class JournalLine(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="journal_lines")
    party = models.ForeignKey("parties.Party", on_delete=models.PROTECT, null=True, blank=True, related_name="journal_lines")
    currency = models.ForeignKey("currencies.Currency", on_delete=models.PROTECT, null=True, blank=True, related_name="journal_lines")
    exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, default=1)
    debit = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    credit = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    base_debit = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    base_credit = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(exchange_rate__gt=0), name="journal_line_exchange_rate_positive"),
            models.CheckConstraint(condition=Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0), name="journal_line_one_transaction_side"),
            models.CheckConstraint(condition=Q(base_debit__gt=0, base_credit=0) | Q(base_credit__gt=0, base_debit=0), name="journal_line_one_base_side"),
        ]

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if not self.entry_id:
                raise ValidationError("سطر القيد يجب أن يرتبط بقيد يومية.")
            entry = JournalEntry.objects.select_for_update().get(pk=self.entry_id)
            if entry.status == JournalEntry.Status.POSTED:
                raise ValidationError("تفاصيل القيد المرحّل غير قابلة للتعديل.")
            period = AccountingPeriod.objects.select_for_update().get(pk=entry.period_id)
            year = FiscalYear.objects.select_for_update().get(pk=entry.fiscal_year_id)
            if period.status != AccountingPeriod.Status.OPEN or year.status != FiscalYear.Status.OPEN:
                raise ValidationError("لا يمكن إضافة أو تعديل سطر في قيد تابع لفترة أو سنة مغلقة.")
            self.entry = entry
            self.full_clean()
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            entry = JournalEntry.objects.select_for_update().get(pk=self.entry_id)
            if entry.status == JournalEntry.Status.POSTED:
                raise ValidationError("لا يمكن حذف تفاصيل قيد مرحّل.")
            return super().delete(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = {}
        if self.entry_id and self.account_id:
            if self.account.company_id != self.entry.company_id:
                errors["account"] = "لا يمكن استخدام حساب تابع لشركة أخرى."
            elif self.account.is_group or not self.account.allow_entries:
                errors["account"] = "الحساب التجميعي أو غير القابل للقيود لا يقبل التسجيل."
        if self.party_id and self.entry_id and self.party.company_id != self.entry.company_id:
            errors["party"] = "لا يمكن ربط سطر القيد بطرف تابع لشركة أخرى."
        if self.currency_id and not self.currency.is_active:
            errors["currency"] = "العملة غير نشطة."
        if self.entry_id and self.currency_id and self.currency.code != self.entry.company.base_currency:
            from currencies.models import CompanyCurrency
            if not CompanyCurrency.objects.filter(company_id=self.entry.company_id, currency_id=self.currency_id, is_enabled=True).exists():
                errors["currency"] = "العملة غير مفعلة لهذه الشركة."
        if self.entry_id and JournalEntry.objects.filter(
            pk=self.entry_id, status=JournalEntry.Status.POSTED
        ).exists():
            errors["entry"] = "لا يمكن تعديل تفاصيل قيد مرحّل."
        if errors:
            raise ValidationError(errors)
