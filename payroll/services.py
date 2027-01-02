from calendar import monthrange
from datetime import date
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.db.models import Q
from audit.models import AuditLog
from accounting.models import FiscalYear, AccountingPeriod, JournalEntry
from accounting.services import add_journal_line, post_journal_entry
from .models import PayrollProfile, SalaryStructure, SalaryComponent, PayrollRun, PayrollLine, PayrollLineItem, PayrollPayment

@transaction.atomic
def generate_payroll_run(company, year, month, payment_date, user):
    if not 1 <= int(month) <= 12: raise ValidationError("الشهر يجب أن يكون بين 1 و12.")
    run, created = PayrollRun.objects.get_or_create(company=company,year=year,month=month,defaults={"payment_date":payment_date,"created_by":user})
    if not created: raise ValidationError("توجد مسيرة لهذا الشهر بالفعل؛ لا يمكن استبدالها أو إعادة توليدها.")
    start=date(year,month,1); end=date(year,month,monthrange(year,month)[1])
    employees=company.employees.filter(status="active",hire_date__lte=end).filter(models_q_termination(start)).select_related()
    for employee in employees:
        structure=SalaryStructure.objects.filter(employee=employee,effective_from__lte=end).first()
        if not structure: continue
        components=list(SalaryComponent.objects.filter(company=company,employee=employee,is_active=True,effective_from__lte=end).filter(Q(effective_to__isnull=True)|Q(effective_to__gte=start)))
        # Components are fixed manual amounts; no statutory formula is inferred.
        allowances=sum((x.amount for x in components if x.kind==SalaryComponent.Kind.ALLOWANCE),Decimal("0"))
        deductions=sum((x.amount for x in components if x.kind==SalaryComponent.Kind.DEDUCTION),Decimal("0"))
        gross=structure.base_salary+allowances; net=gross-deductions
        if net < 0: raise ValidationError(f"استقطاعات الموظف {employee.full_name} تتجاوز إجمالي مستحقاته.")
        line=PayrollLine.objects.create(run=run,employee=employee,employee_number_snapshot=employee.employee_number,employee_name_snapshot=employee.full_name,base_salary=structure.base_salary,allowances=allowances,deductions=deductions,gross=gross,net=net)
        for item in components:
            PayrollLineItem.objects.create(line=line,kind=item.kind,name_snapshot=item.name,amount=item.amount,liability_account=item.liability_account)
    if not run.lines.exists(): raise ValidationError("لا يوجد موظفون نشطون لديهم إعداد راتب ساري لهذا الشهر.")
    run.total_gross=sum((x.gross for x in run.lines.all()),Decimal("0")); run.total_deductions=sum((x.deductions for x in run.lines.all()),Decimal("0")); run.total_net=sum((x.net for x in run.lines.all()),Decimal("0"))
    run.save(update_fields=["total_gross","total_deductions","total_net"])
    AuditLog.objects.create(company=company,user=user,action=AuditLog.Action.CREATE,entity_type="PayrollRun",object_id=str(run.pk),object_label=f"مسيرة {month}/{year}",changes={"gross":str(run.total_gross),"deductions":str(run.total_deductions),"net":str(run.total_net),"employees":run.lines.count()},reason="إنشاء مسيرة رواتب شهرية مع تثبيت مكونات الراتب")
    return run

def models_q_termination(start):
    from django.db.models import Q
    return Q(termination_date__isnull=True) | Q(termination_date__gte=start)

@transaction.atomic
def approve_payroll_run(run_id, company, user):
    run=PayrollRun.objects.select_for_update().get(pk=run_id,company=company)
    if run.status != PayrollRun.Status.DRAFT: raise ValidationError("لا يمكن اعتماد إلا مسيرة بحالة مسودة.")
    if not run.lines.exists(): raise ValidationError("المسيرة فارغة.")
    if run.lines.filter(net__lt=0).exists(): raise ValidationError("توجد قيمة صافية سالبة.")
    run.status=PayrollRun.Status.APPROVED; run.approved_by=user; run.approved_at=timezone.now(); run.save(update_fields=["status","approved_by","approved_at"])
    AuditLog.objects.create(company=company,user=user,action=AuditLog.Action.POST,entity_type="PayrollRun",object_id=str(run.pk),object_label=f"مسيرة {run.month}/{run.year}",changes={"status":"approved","net":str(run.total_net)},reason="اعتماد مسيرة الرواتب")
    return run

@transaction.atomic
def post_payroll_run(run_id, company, user):
    run=PayrollRun.objects.select_for_update().select_related("company").get(pk=run_id,company=company)
    if run.status == PayrollRun.Status.POSTED and run.journal_entry_id: return run.journal_entry
    if run.status != PayrollRun.Status.APPROVED: raise ValidationError("يجب اعتماد المسيرة قبل ترحيلها.")
    profile=PayrollProfile.objects.filter(company=company).first()
    if not profile: raise ValidationError("أكمل ربط حساب مصروف الرواتب وحساب الرواتب المستحقة أولاً.")
    entry_date=run.payment_date
    year=FiscalYear.objects.filter(company=company,status=FiscalYear.Status.OPEN,start_date__lte=entry_date,end_date__gte=entry_date).first()
    if not year: raise ValidationError("لا توجد سنة مالية مفتوحة بتاريخ قيد الرواتب.")
    period=AccountingPeriod.objects.filter(fiscal_year=year,status=AccountingPeriod.Status.OPEN,start_date__lte=entry_date,end_date__gte=entry_date).first()
    if not period: raise ValidationError("لا توجد فترة محاسبية مفتوحة بتاريخ قيد الرواتب.")
    entry=JournalEntry(company=company,fiscal_year=year,period=period,entry_date=entry_date,reference=f"FINORA-PAYROLL-{run.pk}",description=f"رواتب شهر {run.month}/{run.year}")
    entry.full_clean(); entry.save()
    if run.total_gross > 0: add_journal_line(entry.pk,profile.expense_account_id,debit=run.total_gross,description="مصروف الرواتب الإجمالي")
    if run.total_net > 0: add_journal_line(entry.pk,profile.payable_account_id,credit=run.total_net,description="صافي الرواتب المستحقة")
    deduction_totals={}
    for item in PayrollLineItem.objects.filter(line__run=run,kind=PayrollLineItem.Kind.DEDUCTION).select_related("liability_account"):
        key=item.liability_account_id
        deduction_totals[key]=deduction_totals.get(key,Decimal("0"))+item.amount
    for account_id,amount in deduction_totals.items():
        if not account_id: raise ValidationError("يوجد استقطاع دون حساب خصوم مرتبط.")
        add_journal_line(entry.pk,account_id,credit=amount,description="استقطاعات موظفين مستحقة")
    posted=post_journal_entry(entry.pk,user)
    run.journal_entry=posted; run.status=PayrollRun.Status.POSTED; run.posted_at=timezone.now(); run.save(update_fields=["journal_entry","status","posted_at"])
    AuditLog.objects.create(company=company,user=user,action=AuditLog.Action.POST,entity_type="PayrollRun",object_id=str(run.pk),object_label=f"مسيرة {run.month}/{run.year}",changes={"journal_entry":posted.pk,"gross":str(run.total_gross),"net":str(run.total_net)},reason="ترحيل مسيرة الرواتب إلى دفتر الأستاذ")
    return posted

@transaction.atomic
def pay_payroll_line(line_id, company, treasury_account, amount, user):
    from treasury.models import CashTransaction
    from treasury.services import post_cash_transaction
    run_ref=PayrollLine.objects.filter(pk=line_id,run__company=company).values("run_id").first()
    if not run_ref: raise PayrollLine.DoesNotExist("سطر الراتب غير موجود.")
    run=PayrollRun.objects.select_for_update().get(pk=run_ref["run_id"],company=company)
    line=PayrollLine.objects.select_for_update().select_related("employee").get(pk=line_id,run=run)
    if run.status != PayrollRun.Status.POSTED: raise ValidationError("لا يمكن صرف الرواتب قبل ترحيل المسيرة.")
    profile=PayrollProfile.objects.get(company=company)
    if treasury_account.company_id != company.pk or not treasury_account.is_active: raise ValidationError("حساب الخزينة غير متاح لهذه الشركة.")
    if treasury_account.currency.code != company.base_currency: raise ValidationError("صرف الرواتب في هذه المرحلة يتطلب حساب خزينة بالعملة الأساسية للشركة.")
    amount=Decimal(str(amount))
    outstanding=line.net-line.paid_amount
    if amount <= 0 or amount > outstanding: raise ValidationError("مبلغ الصرف يجب أن يكون موجباً ولا يتجاوز الرصيد المستحق.")
    movement=CashTransaction(company=company,treasury_account=treasury_account,counterpart_account=profile.payable_account,transaction_date=run.payment_date,direction=CashTransaction.Direction.PAYMENT,amount=amount,reference=f"PAYROLL-{run.pk}-{line.pk}",description=f"صرف راتب {line.employee_name_snapshot}",created_by=user)
    movement.save()
    post_cash_transaction(movement.pk,user)
    movement.refresh_from_db()
    PayrollLine.objects.filter(pk=line.pk).update(paid_amount=line.paid_amount + amount)
    line.refresh_from_db(fields=["paid_amount"])
    PayrollPayment.objects.create(line=line,treasury_account=treasury_account,cash_transaction=movement,amount=amount,created_by=user)
    AuditLog.objects.create(company=company,user=user,action=AuditLog.Action.POST,entity_type="PayrollPayment",object_id=str(line.pk),object_label=line.employee_name_snapshot,changes={"amount":str(amount),"cash_transaction":movement.pk,"paid_total":str(line.paid_amount)},reason="صرف دفعة راتب عبر الخزينة")
    return movement
