from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from core.models import Company, Branch
from accounting.models import Account, JournalEntry
from currencies.models import Currency, CompanyCurrency
from parties.models import Party


class TreasuryAccount(models.Model):
    class Kind(models.TextChoices):
        CASH = "cash", "صندوق"
        BANK = "bank", "حساب بنكي"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="treasury_accounts")
    name = models.CharField(max_length=150)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    gl_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="treasury_accounts")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="treasury_accounts")
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, null=True, blank=True, related_name="treasury_accounts")
    bank_name = models.CharField(max_length=150, blank=True)
    account_reference = models.CharField(max_length=80, blank=True, help_text="مرجع مختصر غير حساس للحساب البنكي")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["company_id", "kind", "name"]
        constraints = [
            models.UniqueConstraint(fields=["company", "name"], name="unique_treasury_account_name_per_company"),
            models.UniqueConstraint(fields=["company", "gl_account"], name="unique_treasury_gl_account_per_company"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.company_id and self.gl_account_id:
            if self.gl_account.company_id != self.company_id:
                errors["gl_account"] = "الحساب المحاسبي يجب أن يتبع الشركة نفسها."
            elif self.gl_account.account_type != "asset" or self.gl_account.is_group or not self.gl_account.allow_entries or not self.gl_account.is_active:
                errors["gl_account"] = "اربط الصندوق أو البنك بحساب أصول نشط يقبل القيود."
        if self.company_id and self.currency_id:
            if self.currency.code != self.company.base_currency and not CompanyCurrency.objects.filter(company_id=self.company_id, currency_id=self.currency_id, is_enabled=True).exists():
                errors["currency"] = "العملة غير مفعلة لهذه الشركة."
        if self.company_id and self.branch_id and self.branch.company_id != self.company_id:
            errors["branch"] = "الفرع يجب أن يتبع الشركة نفسها."
        if self.kind == self.Kind.CASH and (self.bank_name or self.account_reference):
            errors["bank_name"] = "بيانات البنك لا تُستخدم لحسابات الصندوق."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.currency.code})"


class CashTransaction(models.Model):
    class Direction(models.TextChoices):
        RECEIPT = "receipt", "قبض"
        PAYMENT = "payment", "صرف"

    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        POSTED = "posted", "مرحّلة"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="cash_transactions")
    treasury_account = models.ForeignKey(TreasuryAccount, on_delete=models.PROTECT, related_name="transactions")
    counterpart_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="treasury_counterpart_transactions")
    party = models.ForeignKey(Party, on_delete=models.PROTECT, null=True, blank=True, related_name="treasury_transactions")
    transaction_date = models.DateField()
    direction = models.CharField(max_length=10, choices=Direction.choices)
    amount = models.DecimalField(max_digits=24, decimal_places=4)
    reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    journal_entry = models.OneToOneField(JournalEntry, on_delete=models.PROTECT, null=True, blank=True, related_name="treasury_transaction")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_treasury_transactions")
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="posted_treasury_transactions")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="treasury_transaction_amount_positive")]

    def clean(self):
        super().clean()
        errors = {}
        if self.treasury_account_id and self.company_id and self.treasury_account.company_id != self.company_id:
            errors["treasury_account"] = "حساب الخزينة لا يتبع الشركة المحددة."
        if self.counterpart_account_id and self.company_id:
            if self.counterpart_account.company_id != self.company_id:
                errors["counterpart_account"] = "الحساب المقابل يجب أن يتبع الشركة نفسها."
            elif self.counterpart_account.is_group or not self.counterpart_account.allow_entries or not self.counterpart_account.is_active:
                errors["counterpart_account"] = "الحساب المقابل غير متاح للقيود."
            elif self.treasury_account_id and self.counterpart_account_id == self.treasury_account.gl_account_id:
                errors["counterpart_account"] = "يجب أن يختلف الحساب المقابل عن حساب الصندوق أو البنك."
        if self.party_id and self.company_id and self.party.company_id != self.company_id:
            errors["party"] = "الطرف يجب أن يتبع الشركة نفسها."
        if self.amount is not None and self.amount <= 0:
            errors["amount"] = "يجب أن يكون المبلغ أكبر من صفر."
        if self.treasury_account_id and self.transaction_date and self.treasury_account.currency_id:
            if self.treasury_account.currency.code != self.company.base_currency:
                if not CompanyCurrency.objects.filter(company_id=self.company_id, currency_id=self.treasury_account.currency_id, is_enabled=True).exists():
                    errors["treasury_account"] = "عملة حساب الخزينة غير مفعلة."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        persisted = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if persisted and persisted.status == self.Status.POSTED:
            raise ValidationError("الحركة المرحلة غير قابلة للتعديل.")
        if self.status == self.Status.POSTED and (not persisted or persisted.status != self.Status.POSTED) and not getattr(self, "_posting_authorized", False):
            raise ValidationError("لا يمكن ترحيل حركة الخزينة مباشرة؛ استخدم خدمة الترحيل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        persisted = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if persisted and persisted.status == self.Status.POSTED:
            raise ValidationError("لا يمكن حذف حركة خزينة مرحلة.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.get_direction_display()} {self.amount} {self.treasury_account.currency.code}"


class TreasuryAccountingProfile(models.Model):
    """Company-scoped FX accounts used by treasury transfers."""
    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="treasury_accounting_profile")
    fx_gain_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="treasury_fx_gain_profiles")
    fx_loss_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="treasury_fx_loss_profiles")
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        super().clean()
        errors = {}
        for field, expected in (("fx_gain_account", "revenue"), ("fx_loss_account", "expense")):
            account_id = getattr(self, f"{field}_id")
            if account_id:
                account = getattr(self, field)
                if account.company_id != self.company_id:
                    errors[field] = "يجب أن يتبع الحساب الشركة نفسها."
                elif account.account_type != expected or account.is_group or not account.is_active or not account.allow_entries:
                    errors[field] = "نوع الحساب أو حالته لا يسمح باستخدامه لفروق الصرف."
        if self.fx_gain_account_id and self.fx_loss_account_id and self.fx_gain_account_id == self.fx_loss_account_id:
            errors["fx_loss_account"] = "يجب أن يختلف حساب أرباح الصرف عن حساب خسائر الصرف."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class TreasuryTransfer(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        POSTED = "posted", "مرحّلة"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="treasury_transfers")
    source_account = models.ForeignKey(TreasuryAccount, on_delete=models.PROTECT, related_name="outgoing_transfers")
    destination_account = models.ForeignKey(TreasuryAccount, on_delete=models.PROTECT, related_name="incoming_transfers")
    transfer_date = models.DateField()
    amount = models.DecimalField(max_digits=24, decimal_places=4)
    destination_amount = models.DecimalField(max_digits=24, decimal_places=4, null=True, blank=True)
    source_exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    destination_exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    journal_entry = models.OneToOneField(JournalEntry, on_delete=models.PROTECT, null=True, blank=True, related_name="treasury_transfer")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_treasury_transfers")
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="posted_treasury_transfers")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-transfer_date", "-id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="treasury_transfer_amount_positive")]

    def clean(self):
        super().clean()
        errors = {}
        if self.amount is not None and self.amount <= 0:
            errors["amount"] = "يجب أن يكون مبلغ التحويل أكبر من صفر."
        if self.company_id and self.source_account_id and self.source_account.company_id != self.company_id:
            errors["source_account"] = "حساب المصدر لا يتبع الشركة نفسها."
        if self.company_id and self.destination_account_id and self.destination_account.company_id != self.company_id:
            errors["destination_account"] = "حساب الوجهة لا يتبع الشركة نفسها."
        if self.source_account_id and self.destination_account_id:
            if self.source_account_id == self.destination_account_id:
                errors["destination_account"] = "يجب أن يختلف حساب الوجهة عن حساب المصدر."
            for field, account in (
                ("source_account", self.source_account),
                ("destination_account", self.destination_account),
            ):
                if not account.is_active:
                    errors[field] = "يجب أن يكون حسابا التحويل نشطين."
                if not account.currency.is_active:
                    errors[field] = "عملة حساب التحويل غير نشطة."
                elif self.company_id and account.currency.code != self.company.base_currency and not CompanyCurrency.objects.filter(
                    company_id=self.company_id, currency_id=account.currency_id, is_enabled=True
                ).exists():
                    errors[field] = "عملة حساب التحويل غير مفعلة لهذه الشركة."
                gl = account.gl_account
                if gl.company_id != self.company_id or gl.account_type != "asset" or gl.is_group or not gl.is_active or not gl.allow_entries:
                    errors[field] = "الحساب المحاسبي المرتبط بالخزينة غير صالح أو غير نشط."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        persisted = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if persisted and persisted.status == self.Status.POSTED:
            raise ValidationError("التحويل المرحّل غير قابل للتعديل.")
        if self.status == self.Status.POSTED and (not persisted or persisted.status != self.Status.POSTED) and not getattr(self, "_posting_authorized", False):
            raise ValidationError("لا يمكن ترحيل التحويل مباشرة؛ استخدم خدمة الترحيل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        persisted = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if persisted and persisted.status == self.Status.POSTED:
            raise ValidationError("لا يمكن حذف تحويل خزينة مرحّل.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.source_account.name} → {self.destination_account.name}: {self.amount}"


# Reconciliation models are imported after the treasury entities they reference.
from .reconciliation_models import BankStatement, BankStatementLine  # noqa: E402,F401
