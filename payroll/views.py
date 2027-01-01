from datetime import date
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.core.exceptions import ValidationError
from django.http import Http404,HttpResponse,HttpResponseForbidden
from django.shortcuts import get_object_or_404,redirect,render
from core.models import Company,CompanyMembership
from core.utils import company_today
from treasury.models import TreasuryAccount
from accounting.models import Account
from employees.models import Employee
from audit.models import AuditLog
from .models import SalaryStructure,SalaryComponent
from django.utils.dateparse import parse_date
from .models import PayrollRun,PayrollLine
from .services import generate_payroll_run,approve_payroll_run,post_payroll_run,pay_payroll_line
EDITORS={CompanyMembership.OWNER,CompanyMembership.ADMIN,CompanyMembership.ACCOUNTANT}
def scope(request,company_id):
    company=get_object_or_404(Company,pk=company_id,is_active=True); member=None if request.user.is_superuser else CompanyMembership.objects.filter(company=company,user=request.user,is_active=True).first()
    if not request.user.is_superuser and not member: raise Http404
    return company,member
def can_edit(request,member): return request.user.is_superuser or bool(member and member.role in EDITORS)
@login_required
def home(request,company_id):
    company,member=scope(request,company_id); runs=PayrollRun.objects.filter(company=company).prefetch_related("lines")
    return render(request,"payroll/home.html",{"company":company,"runs":runs,"can_edit":can_edit(request,member),"employees":Employee.objects.filter(company=company).order_by("employee_number")})
@login_required
def run_create(request,company_id):
    company,member=scope(request,company_id)
    if not can_edit(request,member): return HttpResponseForbidden("صلاحية العرض فقط.")
    if request.method=="POST":
        try:
            run=generate_payroll_run(company,int(request.POST.get("year")),int(request.POST.get("month")),date.fromisoformat(request.POST.get("payment_date")),request.user)
            messages.success(request,"تم إنشاء مسودة المسيرة وتثبيت تفاصيل الرواتب."); return redirect("payroll:run_detail",company_id=company.pk,run_id=run.pk)
        except (ValidationError,ValueError,TypeError,InvalidOperation) as exc: messages.error(request,str(exc))
    return render(request,"payroll/run_form.html",{"company":company,"today":company_today(company).isoformat(),"year":company_today(company).year,"month":company_today(company).month})
@login_required
def run_detail(request,company_id,run_id):
    company,member=scope(request,company_id); run=get_object_or_404(PayrollRun.objects.prefetch_related("lines__items","lines__payments"),pk=run_id,company=company)
    accounts=TreasuryAccount.objects.filter(company=company,is_active=True)
    return render(request,"payroll/run_detail.html",{"company":company,"run":run,"can_edit":can_edit(request,member),"treasury_accounts":accounts})
@login_required
def run_approve(request,company_id,run_id):
    company,member=scope(request,company_id)
    if request.method!="POST": raise Http404
    if not can_edit(request,member): return HttpResponseForbidden("لا تملك صلاحية الاعتماد.")
    try: approve_payroll_run(run_id,company,request.user); messages.success(request,"تم اعتماد المسيرة وتجميد بياناتها.")
    except ValidationError as exc: messages.error(request,str(exc))
    return redirect("payroll:run_detail",company_id=company.pk,run_id=run_id)
@login_required
def run_post(request,company_id,run_id):
    company,member=scope(request,company_id)
    if request.method!="POST": raise Http404
    if not can_edit(request,member): return HttpResponseForbidden("لا تملك صلاحية الترحيل.")
    try: post_payroll_run(run_id,company,request.user); messages.success(request,"تم ترحيل المسيرة إلى دفتر الأستاذ.")
    except (ValidationError,ValueError) as exc: messages.error(request,str(exc))
    return redirect("payroll:run_detail",company_id=company.pk,run_id=run_id)
@login_required
def line_pay(request,company_id,line_id):
    company,member=scope(request,company_id)
    if request.method!="POST": raise Http404
    if not can_edit(request,member): return HttpResponseForbidden("لا تملك صلاحية الصرف.")
    line=get_object_or_404(PayrollLine,pk=line_id,run__company=company)
    try:
        account=get_object_or_404(TreasuryAccount,pk=request.POST.get("treasury_account"),company=company,is_active=True)
        pay_payroll_line(line.pk,company,account,request.POST.get("amount"),request.user); messages.success(request,"تم تسجيل صرف الدفعة وترحيلها عبر الخزينة.")
    except (ValidationError,ValueError,InvalidOperation) as exc: messages.error(request,str(exc))
    return redirect("payroll:run_detail",company_id=company.pk,run_id=line.run_id)

@login_required
@transaction.atomic
def employee_salary_setup(request,company_id,employee_id):
    company,member=scope(request,company_id)
    if not can_edit(request,member): return HttpResponseForbidden("صلاحية العرض فقط.")
    employee=get_object_or_404(Employee,pk=employee_id,company=company)
    accounts=Account.objects.filter(company=company,account_type="liability",is_active=True,is_group=False,allow_entries=True)
    structure=SalaryStructure.objects.filter(employee=employee).first()
    components=SalaryComponent.objects.filter(employee=employee,company=company).order_by("-effective_from","name")
    if request.method=="POST":
        try:
            action=request.POST.get("action")
            if action=="salary":
                amount=Decimal(request.POST.get("base_salary","0")); effective=parse_date(request.POST.get("effective_from",""))
                if not effective: raise ValidationError("أدخل تاريخ سريان صحيحاً.")
                obj=structure or SalaryStructure(employee=employee)
                old={"base_salary":str(obj.base_salary),"effective_from":obj.effective_from.isoformat()} if structure else {}
                obj.base_salary=amount; obj.effective_from=effective; obj.save()
                AuditLog.objects.create(company=company,user=request.user,action=AuditLog.Action.UPDATE if structure else AuditLog.Action.CREATE,entity_type="SalaryStructure",object_id=str(obj.pk),object_label=employee.full_name,changes={"before":old,"after":{"base_salary":str(amount),"effective_from":effective.isoformat()}},reason="إعداد الراتب الأساسي للموظف")
                messages.success(request,"تم حفظ الراتب الأساسي.")
            elif action=="component":
                kind=request.POST.get("kind")
                obj=SalaryComponent(company=company,employee=employee,name=request.POST.get("name","").strip(),kind=kind,amount=Decimal(request.POST.get("amount","0")),effective_from=parse_date(request.POST.get("component_from","")),effective_to=parse_date(request.POST.get("component_to","")) if request.POST.get("component_to") else None,liability_account=accounts.filter(pk=request.POST.get("liability_account")).first() if request.POST.get("liability_account") else None)
                if not obj.effective_from: raise ValidationError("أدخل تاريخ سريان صحيحاً للمكون.")
                obj.save()
                AuditLog.objects.create(company=company,user=request.user,action=AuditLog.Action.CREATE,entity_type="SalaryComponent",object_id=str(obj.pk),object_label=f"{employee.full_name} — {obj.name}",changes={"kind":obj.kind,"amount":str(obj.amount),"effective_from":obj.effective_from.isoformat(),"liability_account":obj.liability_account_id},reason="إضافة بدل أو استقطاع يدوي")
                messages.success(request,"تمت إضافة مكون الراتب.")
            return redirect("payroll:employee_salary_setup",company_id=company.pk,employee_id=employee.pk)
        except (ValidationError,ValueError,InvalidOperation) as exc: messages.error(request,str(exc))
    return render(request,"payroll/employee_salary_setup.html",{"company":company,"employee":employee,"structure":structure,"components":components,"accounts":accounts,"today":company_today(company).isoformat(),"kinds":SalaryComponent.Kind.choices})

@login_required
@transaction.atomic
def accounting_setup(request,company_id):
    company,member=scope(request,company_id)
    if not can_edit(request,member): return HttpResponseForbidden("صلاحية العرض فقط.")
    from .models import PayrollProfile
    expenses=Account.objects.filter(company=company,account_type="expense",is_active=True,is_group=False,allow_entries=True)
    liabilities=Account.objects.filter(company=company,account_type="liability",is_active=True,is_group=False,allow_entries=True)
    profile=PayrollProfile.objects.filter(company=company).first()
    if request.method=="POST":
        try:
            expense=get_object_or_404(expenses,pk=request.POST.get("expense_account"))
            payable=get_object_or_404(liabilities,pk=request.POST.get("payable_account"))
            obj=profile or PayrollProfile(company=company)
            obj.expense_account=expense; obj.payable_account=payable; obj.save()
            AuditLog.objects.create(company=company,user=request.user,action=AuditLog.Action.UPDATE if profile else AuditLog.Action.CREATE,entity_type="PayrollProfile",object_id=str(obj.pk),object_label=company.name,changes={"expense_account":expense.pk,"payable_account":payable.pk},reason="إعداد الربط المحاسبي للرواتب")
            messages.success(request,"تم حفظ ربط حسابات الرواتب.")
            return redirect("payroll:home",company_id=company.pk)
        except ValidationError as exc: messages.error(request,str(exc))
    return render(request,"payroll/accounting_setup.html",{"company":company,"expenses":expenses,"liabilities":liabilities,"profile":profile})

@login_required
def export(request, company_id, file_type):
    from io import BytesIO
    company, member = scope(request, company_id)
    runs = PayrollRun.objects.filter(company=company).prefetch_related("lines__items").order_by("-year", "-month")
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "مسيرات الرواتب"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["السنة", "الشهر", "رقم الموظف", "الموظف", "الراتب الأساسي", "البدلات", "الإجمالي", "الاستقطاعات", "الصافي", "المدفوع", "المتبقي", "حالة المسيرة"])
        details = workbook.create_sheet("مكونات الرواتب")
        details.sheet_view.rightToLeft = True
        details.append(["السنة", "الشهر", "رقم الموظف", "الموظف", "اسم المكون", "النوع", "المبلغ"])
        for run in runs:
            for line in run.lines.all():
                sheet.append([run.year, run.month, line.employee_number_snapshot, line.employee_name_snapshot, float(line.base_salary), float(line.allowances), float(line.gross), float(line.deductions), float(line.net), float(line.paid_amount), float(line.outstanding), run.get_status_display()])
                for item in line.items.all():
                    details.append([run.year, run.month, line.employee_number_snapshot, line.employee_name_snapshot, item.name_snapshot, item.get_kind_display(), float(item.amount)])
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-payroll-{company.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — سجل الرواتب", 0)
        document.add_paragraph(f"الشركة: {company.name} | العملة الأساسية: {company.base_currency}")
        for run in runs:
            document.add_heading(f"مسيرة {run.month}/{run.year} — {run.get_status_display()}", level=1)
            document.add_paragraph(f"الإجمالي: {run.total_gross} | الاستقطاعات: {run.total_deductions} | الصافي: {run.total_net}")
            table = document.add_table(rows=1, cols=8)
            for cell, label in zip(table.rows[0].cells, ["الرقم", "الموظف", "الأساسي", "البدلات", "الإجمالي", "الاستقطاعات", "الصافي", "المتبقي"]):
                cell.text = label
            for line in run.lines.all():
                cells = table.add_row().cells
                values = [line.employee_number_snapshot, line.employee_name_snapshot, str(line.base_salary), str(line.allowances), str(line.gross), str(line.deductions), str(line.net), str(line.outstanding)]
                for cell, value in zip(cells, values): cell.text = value
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-payroll-{company.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)
