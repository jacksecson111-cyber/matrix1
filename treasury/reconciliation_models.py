from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from core.models import Company
from currencies.models import Currency
from .models import TreasuryAccount, CashTransaction, TreasuryTransfer


class BankStatement(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        RECONCILED = "reconciled", "مطابقة مكتملة"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="bank_statements")
    treasury_account = models.ForeignKey(TreasuryAccount, on_delete=models.PROTECT, related_name="statements")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="bank_statements")
    reference = models.CharField(max_length=100)
    period_start = models.DateField()
    period_end = models.DateField()
    opening_balance = models.DecimalField(max_digits=24, decimal_places=4, default=0)
    closing_balance = models.DecimalField(max_digits=24, decimal_places=4)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_bank_statements")
    reconciled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="reconciled_bank_statements")
    created_at = models.DateTimeField(auto_now_add=True)
    reconciled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-period_end", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "treasury_account", "reference"], name="unique_statement_reference_per_treasury"),
            models.CheckConstraint(condition=Q(period_end__gte=models.F("period_start")), name="bank_statement_valid_period"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.treasury_account_id and self.company_id and self.treasury_account.company_id != self.company_id:
            errors["treasury_account"] = "حساب الكشف يجب أن يتبع الشركة نفسها."
        if self.treasury_account_id and self.currency_id and self.treasury_account.currency_id != self.currency_id:
            errors["currency"] = "عملة الكشف يجب أن تطابق عملة حساب الخزينة."
        if self.period_start and self.period_end and self.period_end < self.period_start:
            errors["period_end"] = "نهاية فترة الكشف تسبق بدايتها."
        if self.company_id and self.treasury_account_id and self.period_start and self.period_end:
            overlapping = type(self).objects.filter(
                company_id=self.company_id,
                treasury_account_id=self.treasury_account_id,
                period_start__lte=self.period_end,
                period_end__gte=self.period_start,
            ).exclude(pk=self.pk).exists()
            if overlapping:
                errors["period_start"] = "توجد فترة كشف أخرى متداخلة لهذا الحساب؛ امنع المطابقة المزدوجة."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        # Lock old and new treasury accounts in a stable order. This serializes
        # overlapping-period checks for both creates and account reassignment.
        old_account_id = None
        if self.pk:
            old_account_id = type(self).objects.filter(pk=self.pk).values_list(
                "treasury_account_id", flat=True
            ).first()
        account_ids = sorted({value for value in (old_account_id, self.treasury_account_id) if value})
        list(TreasuryAccount.objects.select_for_update().filter(pk__in=account_ids).order_by("pk"))
        if self.pk:
            persisted = type(self).objects.select_for_update().filter(pk=self.pk).first()
            if persisted and persisted.status == self.Status.RECONCILED:
                raise ValidationError("كشف المطابقة المكتمل غير قابل للتعديل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        # Serialize deletion with creation/reassignment overlap checks.
        TreasuryAccount.objects.select_for_update().get(pk=self.treasury_account_id)
        persisted = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if persisted and persisted.status == self.Status.RECONCILED:
            raise ValidationError("لا يمكن حذف كشف مطابقة مكتمل.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.reference} — {self.treasury_account.name}"


class BankStatementLine(models.Model):
    class Status(models.TextChoices):
        UNMATCHED = "unmatched", "غير مطابق"
        MATCHED = "matched", "مطابق"
        IGNORED = "ignored", "مستبعد بمبرر"

    statement = models.ForeignKey(BankStatement, on_delete=models.PROTECT, related_name="lines")
    line_date = models.DateField()
    value_date = models.DateField(null=True, blank=True)
    external_reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255, blank=True)
    # Positive = money in; negative = money out, in the statement currency.
    amount = models.DecimalField(max_digits=24, decimal_places=4)
    running_balance = models.DecimalField(max_digits=24, decimal_places=4, null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UNMATCHED)
    matched_transaction = models.OneToOneField(CashTransaction, on_delete=models.PROTECT, null=True, blank=True, related_name="statement_match")
    matched_transfer = models.ForeignKey(TreasuryTransfer, on_delete=models.PROTECT, null=True, blank=True, related_name="statement_matches")
    ignore_reason = models.CharField(max_length=255, blank=True)
    matched_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="matched_statement_lines")
    matched_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["line_date", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0) | Q(amount__lt=0), name="bank_statement_line_amount_nonzero"),

        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.statement_id and self.line_date:
            if not self.statement.period_start <= self.line_date <= self.statement.period_end:
                errors["line_date"] = "تاريخ الحركة خارج فترة الكشف."
        if self.matched_transaction_id and self.matched_transfer_id:
            errors["matched_transfer"] = "لا يمكن ربط سطر الكشف بحركة وتحويل معاً."
        if self.matched_transaction_id:
            movement = self.matched_transaction
            if movement.company_id != self.statement.company_id or movement.treasury_account_id != self.statement.treasury_account_id:
                errors["matched_transaction"] = "الحركة لا تتبع حساب الخزينة المحدد."
            expected = movement.amount if movement.direction == CashTransaction.Direction.RECEIPT else -movement.amount
            if movement.status != CashTransaction.Status.POSTED or self.amount != expected or not self.statement.period_start <= movement.transaction_date <= self.statement.period_end or movement.treasury_account.currency_id != self.statement.currency_id:
                errors["matched_transaction"] = "يجب أن تطابق الحركة المرحلة مبلغ واتجاه سطر الكشف."
        if self.matched_transfer_id:
            transfer = self.matched_transfer
            duplicate_match = BankStatementLine.objects.filter(
                statement__treasury_account_id=self.statement.treasury_account_id,
                matched_transfer_id=self.matched_transfer_id,
            ).exclude(pk=self.pk).exists()
            if duplicate_match:
                errors["matched_transfer"] = "لا يمكن مطابقة التحويل نفسه أكثر من مرة لحساب الخزينة ذاته."
            if transfer.company_id != self.statement.company_id:
                errors["matched_transfer"] = "التحويل لا يتبع الشركة نفسها."
            is_destination = transfer.destination_account_id == self.statement.treasury_account_id
            expected = transfer.destination_amount if is_destination else -transfer.amount
            expected_currency_id = transfer.destination_account.currency_id if is_destination else transfer.source_account.currency_id
            if self.statement.treasury_account_id not in (transfer.source_account_id, transfer.destination_account_id):
                errors["matched_transfer"] = "التحويل لا يتضمن حساب الخزينة المحدد."
            elif (
                transfer.status != TreasuryTransfer.Status.POSTED
                or expected is None
                or self.amount != expected
                or not self.statement.period_start <= transfer.transfer_date <= self.statement.period_end
                or expected_currency_id != self.statement.currency_id
            ):
                errors["matched_transfer"] = "يجب أن يطابق التحويل المرحّل مبلغ واتجاه وعملة سطر الكشف."
        if self.statement_id and self.statement.status != BankStatement.Status.DRAFT:
            errors["statement"] = "لا يمكن تعديل سطور كشف تمت مطابقته."
        if self.status == self.Status.UNMATCHED and (self.matched_transaction_id or self.matched_transfer_id or self.ignore_reason.strip()):
            errors["status"] = "السطر غير المطابق لا يحمل ربطاً أو سبب استبعاد."
        if self.status == self.Status.IGNORED and (not self.ignore_reason.strip() or self.matched_transaction_id or self.matched_transfer_id):
            errors["ignore_reason"] = "اذكر سبب الاستبعاد دون ربط السطر بحركة."
        if self.status == self.Status.MATCHED and bool(self.matched_transaction_id) == bool(self.matched_transfer_id):
            errors["status"] = "يجب تحديد حركة واحدة فقط للسطر المطابق."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        # Lock both old and new parent statements in stable ID order before
        # locking the line. This also prevents moving a line out of a
        # reconciled statement through a stale model instance.
        old_statement_id = None
        if self.pk:
            old_statement_id = type(self).objects.filter(pk=self.pk).values_list("statement_id", flat=True).first()
        statement_ids = sorted({value for value in (old_statement_id, self.statement_id) if value})
        locked_statements = {
            item.pk: item for item in BankStatement.objects.select_for_update()
            .filter(pk__in=statement_ids).order_by("pk")
        }
        if self.pk:
            type(self).objects.select_for_update().filter(pk=self.pk).first()
        if old_statement_id and locked_statements[old_statement_id].status != BankStatement.Status.DRAFT:
            raise ValidationError("لا يمكن نقل سطر من كشف مطابقة مكتمل.")
        statement = locked_statements[self.statement_id]
        if statement.status != BankStatement.Status.DRAFT:
            raise ValidationError("سطور كشف المطابقة المكتمل غير قابلة للتعديل.")
        self.statement = statement
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        statement = BankStatement.objects.select_for_update().get(pk=self.statement_id)
        if statement.status != BankStatement.Status.DRAFT:
            raise ValidationError("لا يمكن حذف سطر من كشف مطابقة مكتمل.")
        if self.pk:
            type(self).objects.select_for_update().filter(pk=self.pk).first()
        return super().delete(*args, **kwargs)
