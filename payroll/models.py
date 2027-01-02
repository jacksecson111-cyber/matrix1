from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q, F
from core.models import Company
from employees.models import Employee
from accounting.models import Account, JournalEntry
from treasury.models import TreasuryAccount, CashTransaction

class PayrollProfile(models.Model):
    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="payroll_profile")
    expense_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="payroll_expense_profiles")
    payable_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="payroll_payable_profiles")
    updated_at = models.DateTimeField(auto_now=True)
    def clean(self):
        super().clean(); errors = {}
        for field, kind in (("expense_account","expense"),("payable_account","liability")):
            account = getattr(self, field)
            if account_id := getattr(self, f"{field}_id"):
                if account.company_id != self.company_id or account.account_type != kind or account.is_group or not account.is_active or not account.allow_entries:
                    errors[field] = "اختر حساباً نشطاً يقبل القيود ومن النوع الصحيح ويتبع الشركة نفسها."
        if self.expense_account_id and self.expense_account_id == self.payable_account_id:
            errors["payable_account"] = "يجب أن يختلف حساب المصروف عن حساب الرواتب المستحقة."
        if errors: raise ValidationError(errors)
    def save(self,*args,**kwargs): self.full_clean(); return super().save(*args,**kwargs)

class SalaryStructure(models.Model):
    employee = models.OneToOneField(Employee, on_delete=models.PROTECT, related_name="salary_structure")
    base_salary = models.DecimalField(max_digits=20, decimal_places=4)
    effective_from = models.DateField()
    updated_at = models.DateTimeField(auto_now=True)
    def clean(self):
        super().clean()
        if self.base_salary is None or self.base_salary <= 0: raise ValidationError({"base_salary":"يجب أن يكون الراتب الأساسي أكبر من صفر."})
    def save(self,*args,**kwargs): self.full_clean(); return super().save(*args,**kwargs)

class SalaryComponent(models.Model):
    class Kind(models.TextChoices):
        ALLOWANCE="allowance","بدل"
        DEDUCTION="deduction","استقطاع"
    company = models.ForeignKey(Company,on_delete=models.PROTECT,related_name="salary_components")
    employee = models.ForeignKey(Employee,on_delete=models.PROTECT,related_name="salary_components")
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12,choices=Kind.choices)
    amount = models.DecimalField(max_digits=20,decimal_places=4)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True,blank=True)
    liability_account = models.ForeignKey(Account,on_delete=models.PROTECT,null=True,blank=True,related_name="payroll_deduction_components")
    is_active = models.BooleanField(default=True)
    def clean(self):
        super().clean(); errors={}
        if self.employee_id and self.company_id and self.employee.company_id != self.company_id: errors["employee"]="الموظف لا يتبع الشركة."
        if self.amount is None or self.amount <= 0: errors["amount"]="المبلغ يجب أن يكون أكبر من صفر."
        if self.effective_to and self.effective_to < self.effective_from: errors["effective_to"]="تاريخ الانتهاء يسبق تاريخ السريان."
        if self.kind == self.Kind.DEDUCTION:
            a=self.liability_account
            if not a or a.company_id != self.company_id or a.account_type != "liability" or a.is_group or not a.is_active or not a.allow_entries: errors["liability_account"]="يجب ربط الاستقطاع بحساب خصوم نشط تابع للشركة."
        elif self.liability_account_id: errors["liability_account"]="حساب الخصوم مخصص للاستقطاعات فقط."
        if errors: raise ValidationError(errors)
    def save(self,*args,**kwargs): self.full_clean(); return super().save(*args,**kwargs)

class PayrollRun(models.Model):
    class Status(models.TextChoices):
        DRAFT="draft","مسودة"
        APPROVED="approved","معتمد"
        POSTED="posted","مرحّل"
    company=models.ForeignKey(Company,on_delete=models.PROTECT,related_name="payroll_runs")
    year=models.PositiveSmallIntegerField(); month=models.PositiveSmallIntegerField()
    payment_date=models.DateField()
    status=models.CharField(max_length=10,choices=Status.choices,default=Status.DRAFT)
    total_gross=models.DecimalField(max_digits=24,decimal_places=4,default=0)
    total_deductions=models.DecimalField(max_digits=24,decimal_places=4,default=0)
    total_net=models.DecimalField(max_digits=24,decimal_places=4,default=0)
    journal_entry=models.OneToOneField(JournalEntry,on_delete=models.PROTECT,null=True,blank=True,related_name="payroll_run")
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name="created_payroll_runs")
    approved_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,related_name="approved_payroll_runs")
    approved_at=models.DateTimeField(null=True,blank=True); posted_at=models.DateTimeField(null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering=["-year","-month"]
        constraints=[models.UniqueConstraint(fields=["company","year","month"],name="unique_payroll_run_company_month"),models.CheckConstraint(condition=Q(month__gte=1,month__lte=12),name="payroll_month_valid")]
    def clean(self):
        super().clean()
        errors = {}
        if not 1 <= self.month <= 12: errors["month"] = "الشهر يجب أن يكون بين 1 و12."
        if self.year < 2000 or self.year > 2200: errors["year"] = "السنة خارج النطاق المسموح."
        if errors: raise ValidationError(errors)
    @transaction.atomic
    def save(self, *args, **kwargs):
        old = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if old:
            if old.status == self.Status.POSTED:
                raise ValidationError("مسيرة الرواتب المرحلة غير قابلة للتعديل.")
            if old.status == self.Status.APPROVED:
                protected = ("company_id", "year", "month", "payment_date", "total_gross", "total_deductions", "total_net", "created_by_id", "approved_by_id", "approved_at")
                if any(getattr(old, field) != getattr(self, field) for field in protected) or self.status not in (self.Status.APPROVED, self.Status.POSTED):
                    raise ValidationError("المسيرة المعتمدة مجمدة؛ يسمح فقط بترحيلها.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        old = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if old and (old.status != self.Status.DRAFT or old.journal_entry_id):
            raise ValidationError("لا يمكن حذف مسيرة معتمدة أو مرحلة.")
        return super().delete(*args, **kwargs)

class PayrollLine(models.Model):
    run=models.ForeignKey(PayrollRun,on_delete=models.PROTECT,related_name="lines")
    employee=models.ForeignKey(Employee,on_delete=models.PROTECT,related_name="payroll_lines")
    employee_number_snapshot=models.CharField(max_length=40); employee_name_snapshot=models.CharField(max_length=200)
    base_salary=models.DecimalField(max_digits=20,decimal_places=4)
    allowances=models.DecimalField(max_digits=20,decimal_places=4,default=0)
    deductions=models.DecimalField(max_digits=20,decimal_places=4,default=0)
    gross=models.DecimalField(max_digits=20,decimal_places=4)
    net=models.DecimalField(max_digits=20,decimal_places=4)
    paid_amount=models.DecimalField(max_digits=20,decimal_places=4,default=0)
    @property
    def outstanding(self):
        return self.net - self.paid_amount
    def clean(self):
        super().clean()
        errors = {}
        if self.run_id and self.employee_id and self.run.company_id != self.employee.company_id:
            errors["employee"] = "الموظف لا يتبع شركة المسيرة."
        if self.net != self.gross - self.deductions:
            errors["net"] = "الصافي يجب أن يساوي الإجمالي ناقص الاستقطاعات."
        if self.gross != self.base_salary + self.allowances:
            errors["gross"] = "الإجمالي يجب أن يساوي الأساسي مضافاً إليه البدلات."
        if errors: raise ValidationError(errors)
    @transaction.atomic
    def save(self, *args, **kwargs):
        old_run_id = type(self).objects.filter(pk=self.pk).values_list("run_id", flat=True).first() if self.pk else None
        run_ids = sorted({value for value in (old_run_id, self.run_id) if value})
        locked_runs = {obj.pk: obj for obj in PayrollRun.objects.select_for_update().filter(pk__in=run_ids).order_by("pk")}
        old = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if old:
            old_run = locked_runs.get(old.run_id)
            if old_run.status != PayrollRun.Status.DRAFT:
                protected = ("run_id", "employee_id", "employee_number_snapshot", "employee_name_snapshot", "base_salary", "allowances", "deductions", "gross", "net")
                if any(getattr(old, field) != getattr(self, field) for field in protected):
                    raise ValidationError("تفاصيل المسيرة المعتمدة غير قابلة للتعديل.")
                if self.paid_amount != old.paid_amount:
                    raise ValidationError("تحديث المدفوع يتم حصراً عبر عملية صرف الرواتب.")
        target_run = locked_runs.get(self.run_id)
        if target_run is None:
            raise ValidationError("مسيرة الرواتب المحددة غير موجودة.")
        if target_run.status != PayrollRun.Status.DRAFT and (old is None or old.run_id != self.run_id):
            raise ValidationError("لا يمكن إضافة أو نقل سطر إلى مسيرة معتمدة.")
        self.run = target_run
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        run = PayrollRun.objects.select_for_update().get(pk=self.run_id)
        old = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if old and run.status != PayrollRun.Status.DRAFT:
            raise ValidationError("لا يمكن حذف سطر من مسيرة معتمدة.")
        return super().delete(*args, **kwargs)
    class Meta:
        constraints=[models.UniqueConstraint(fields=["run","employee"],name="unique_employee_per_payroll_run"),models.CheckConstraint(condition=Q(net__gte=0),name="payroll_line_net_nonnegative"),models.CheckConstraint(condition=Q(paid_amount__gte=0),name="payroll_line_paid_nonnegative"),models.CheckConstraint(condition=Q(paid_amount__lte=F("net")),name="payroll_line_paid_lte_net")]

class PayrollLineItem(models.Model):
    class Kind(models.TextChoices):
        ALLOWANCE="allowance","بدل"
        DEDUCTION="deduction","استقطاع"
    line=models.ForeignKey(PayrollLine,on_delete=models.PROTECT,related_name="items")
    kind=models.CharField(max_length=12,choices=Kind.choices)
    name_snapshot=models.CharField(max_length=120)
    amount=models.DecimalField(max_digits=20,decimal_places=4)
    liability_account=models.ForeignKey(Account,on_delete=models.PROTECT,null=True,blank=True,related_name="payroll_line_items")
    def clean(self):
        super().clean()
        if self.line_id and self.kind == self.Kind.DEDUCTION:
            account = self.liability_account
            if not account or account.company_id != self.line.run.company_id or account.account_type != "liability" or account.is_group or not account.is_active or not account.allow_entries:
                raise ValidationError({"liability_account":"الاستقطاع يحتاج حساب خصوم صالحاً تابعاً للشركة."})
        if self.line_id and self.amount <= 0:
            raise ValidationError({"amount":"يجب أن يكون مبلغ المكون موجباً."})
    @transaction.atomic
    def save(self, *args, **kwargs):
        old_line_id = type(self).objects.filter(pk=self.pk).values_list("line_id", flat=True).first() if self.pk else None
        line_ids = sorted({value for value in (old_line_id, self.line_id) if value})
        line_refs = list(PayrollLine.objects.filter(pk__in=line_ids).values_list("pk", "run_id"))
        run_ids = sorted({run_id for _, run_id in line_refs})
        locked_runs = {obj.pk: obj for obj in PayrollRun.objects.select_for_update().filter(pk__in=run_ids).order_by("pk")}
        list(PayrollLine.objects.select_for_update().filter(pk__in=line_ids).order_by("pk"))
        old = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if old and old.line_id != self.line_id:
            raise ValidationError("لا يمكن نقل مكون راتب إلى سطر موظف آخر.")
        if old and locked_runs[dict(line_refs)[old.line_id]].status != PayrollRun.Status.DRAFT:
            raise ValidationError("مكونات مسيرة الرواتب المعتمدة غير قابلة للتعديل.")
        if self.line_id not in line_ids or locked_runs[dict(line_refs)[self.line_id]].status != PayrollRun.Status.DRAFT:
            raise ValidationError("مكونات مسيرة الرواتب المعتمدة غير قابلة للتعديل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        line = PayrollLine.objects.select_for_update().get(pk=self.line_id)
        run = PayrollRun.objects.select_for_update().get(pk=line.run_id)
        old = type(self).objects.select_for_update().filter(pk=self.pk).first()
        if old and run.status != PayrollRun.Status.DRAFT:
            raise ValidationError("لا يمكن حذف مكون من مسيرة معتمدة.")
        return super().delete(*args, **kwargs)

class PayrollPayment(models.Model):
    line=models.ForeignKey(PayrollLine,on_delete=models.PROTECT,related_name="payments")
    treasury_account=models.ForeignKey(TreasuryAccount,on_delete=models.PROTECT,related_name="payroll_payments")
    cash_transaction=models.OneToOneField(CashTransaction,on_delete=models.PROTECT,related_name="payroll_payment")
    amount=models.DecimalField(max_digits=20,decimal_places=4)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    created_at=models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        errors = {}
        if self.amount is None or self.amount <= 0:
            errors["amount"] = "يجب أن تكون دفعة الراتب أكبر من صفر."
        if self.line_id and self.treasury_account_id and self.cash_transaction_id:
            line = self.line
            movement = self.cash_transaction
            if line.run.company_id != self.treasury_account.company_id or movement.company_id != line.run.company_id:
                errors["line"] = "يجب أن تتبع حركة الصرف والموظف الشركة نفسها."
            if movement.treasury_account_id != self.treasury_account_id:
                errors["treasury_account"] = "حساب الخزينة لا يطابق حركة الصرف."
            if movement.direction != CashTransaction.Direction.PAYMENT or movement.status != CashTransaction.Status.POSTED:
                errors["cash_transaction"] = "يجب ربط الدفعة بحركة صرف مرحلة."
            if movement.amount != self.amount:
                errors["amount"] = "مبلغ الدفعة يجب أن يطابق حركة الخزينة."
            profile = PayrollProfile.objects.filter(company=line.run.company).first()
            if not profile or movement.counterpart_account_id != profile.payable_account_id:
                errors["cash_transaction"] = "الحساب المقابل لحركة الصرف يجب أن يكون حساب الرواتب المستحقة."
            if movement.transaction_date != line.run.payment_date:
                errors["cash_transaction"] = "تاريخ حركة الصرف لا يطابق تاريخ صرف المسيرة."
            if line.run.status != PayrollRun.Status.POSTED:
                errors["line"] = "لا يمكن تسجيل دفعة قبل ترحيل مسيرة الرواتب."
            prior_paid = type(self).objects.filter(line_id=self.line_id).exclude(pk=self.pk).aggregate(total=models.Sum("amount"))["total"] or Decimal("0")
            if prior_paid + self.amount != line.paid_amount:
                errors["amount"] = "إجمالي دفعات السجل يجب أن يطابق إجمالي المدفوع في مسيرة الرواتب."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.select_for_update().filter(pk=self.pk).exists():
            raise ValidationError("سجل دفعة الراتب غير قابل للتعديل.")
        if self.line_id:
            line_ref = PayrollLine.objects.filter(pk=self.line_id).values("run_id").first()
            if not line_ref:
                raise ValidationError({"line": "سطر الراتب غير موجود."})
            run = PayrollRun.objects.select_for_update().get(pk=line_ref["run_id"])
            PayrollLine.objects.select_for_update().get(pk=self.line_id)
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        if type(self).objects.select_for_update().filter(pk=self.pk).exists():
            raise ValidationError("سجل دفعة الراتب غير قابل للحذف.")
        return super().delete(*args, **kwargs)
