from calendar import monthrange
from datetime import date
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date, parse_time

from core.models import Company, CompanyMembership, Branch
from core.utils import company_today
from audit.models import AuditLog
from .models import Employee, AttendanceRecord, WorkShift
from .services import confirm_attendance

EDITOR_ROLES = {CompanyMembership.OWNER, CompanyMembership.ADMIN, CompanyMembership.ACCOUNTANT}


def _scope(request, company_id):
    company = get_object_or_404(Company, pk=company_id, is_active=True)
    membership = None if request.user.is_superuser else CompanyMembership.objects.filter(
        company=company, user=request.user, is_active=True
    ).first()
    if not request.user.is_superuser and membership is None:
        raise Http404
    return company, membership


def _can_edit(request, membership):
    return request.user.is_superuser or (membership is not None and membership.role in EDITOR_ROLES)


@login_required
def home(request, company_id):
    company, membership = _scope(request, company_id)
    employees = Employee.objects.filter(company=company).select_related("branch")
    attendance = AttendanceRecord.objects.filter(company=company).select_related(
        "employee", "created_by", "confirmed_by"
    )[:100]
    return render(request, "employees/home.html", {
        "company": company, "employees": employees, "attendance": attendance,
        "can_edit": _can_edit(request, membership),
        "active_count": employees.filter(status=Employee.Status.ACTIVE).count(),
        "today": company_today(company),
    })


@login_required
def employee_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    branches = Branch.objects.filter(company=company, is_active=True)
    shifts = WorkShift.objects.filter(company=company, is_active=True)
    if request.method == "POST":
        try:
            employee = Employee(
                company=company,
                branch=branches.filter(pk=request.POST.get("branch")).first() if request.POST.get("branch") else None,
                employee_number=request.POST.get("employee_number", "").strip(),
                full_name=request.POST.get("full_name", "").strip(),
                job_title=request.POST.get("job_title", "").strip(),
                email=request.POST.get("email", "").strip(),
                phone=request.POST.get("phone", "").strip(),
                hire_date=parse_date(request.POST.get("hire_date", "")),
                status=request.POST.get("status", Employee.Status.ACTIVE),
                shift=shifts.filter(pk=request.POST.get("shift")).first() if request.POST.get("shift") else None,
            )
            if not employee.hire_date:
                raise ValidationError("أدخل تاريخ تعيين صحيحاً.")
            with transaction.atomic():
                employee.save()
                AuditLog.objects.create(
                    company=company, user=request.user, action=AuditLog.Action.CREATE,
                    entity_type="Employee", object_id=str(employee.pk),
                    object_label=f"{employee.employee_number} — {employee.full_name}",
                    changes={
                        "employee_number": employee.employee_number,
                        "full_name": employee.full_name,
                        "hire_date": employee.hire_date.isoformat(),
                        "branch": employee.branch.name if employee.branch else None,
                    },
                    reason="إنشاء ملف موظف",
                )
            messages.success(request, "تم حفظ ملف الموظف.")
            return redirect("employees:home", company_id=company.pk)
        except (ValidationError, IntegrityError, ValueError) as exc:
            messages.error(request, str(exc))
    return render(request, "employees/employee_form.html", {"company": company, "branches": branches, "shifts": shifts})


@login_required
def attendance_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    employees = Employee.objects.filter(company=company, status=Employee.Status.ACTIVE)
    if request.method == "POST":
        try:
            work_date = parse_date(request.POST.get("work_date", ""))
            if not work_date:
                raise ValidationError("أدخل تاريخ دوام صحيحاً.")
            employee = get_object_or_404(employees, pk=request.POST.get("employee"))
            record = AttendanceRecord(
                company=company,
                employee=employee,
                work_date=work_date,
                attendance_status=request.POST.get("attendance_status", ""),
                clock_in=parse_time(request.POST.get("clock_in", "")) if request.POST.get("clock_in") else None,
                clock_out=parse_time(request.POST.get("clock_out", "")) if request.POST.get("clock_out") else None,
                notes=request.POST.get("notes", "").strip(),
                created_by=request.user,
                shift_name_snapshot=employee.shift.name if employee.shift_id else "",
                scheduled_start_snapshot=employee.shift.start_time if employee.shift_id else None,
                scheduled_end_snapshot=employee.shift.end_time if employee.shift_id else None,
                grace_minutes_snapshot=employee.shift.grace_minutes if employee.shift_id else 0,
                break_minutes_snapshot=employee.shift.break_minutes if employee.shift_id else 0,
            )
            record.save()
            messages.success(request, "تم حفظ سجل الحضور كمسودة؛ لن يعتمد قبل تنفيذ الاعتماد.")
            return redirect("employees:home", company_id=company.pk)
        except (ValidationError, IntegrityError, ValueError) as exc:
            messages.error(request, str(exc))
    return render(request, "employees/attendance_form.html", {
        "company": company, "employees": employees,
        "statuses": AttendanceRecord.AttendanceStatus.choices,
        "today": company_today(company),
    })


@login_required
def attendance_confirm(request, company_id, record_id):
    if request.method != "POST":
        raise Http404
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("لا تملك صلاحية اعتماد الحضور.")
    try:
        confirm_attendance(record_id=record_id, company=company, user=request.user)
        messages.success(request, "تم اعتماد سجل الحضور وأصبح غير قابل للتعديل.")
    except (ValidationError, AttendanceRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect("employees:home", company_id=company.pk)


@login_required
def attendance_monthly(request, company_id):
    company, membership = _scope(request, company_id)
    raw_year = request.GET.get("year", "").strip()
    raw_month = request.GET.get("month", "").strip()
    try:
        year = int(raw_year) if raw_year else company_today(company).year
        month = int(raw_month) if raw_month else company_today(company).month
        if not 1 <= month <= 12 or not 2000 <= year <= 2100:
            raise ValueError
    except ValueError:
        return HttpResponse("الشهر أو السنة غير صالحين.", status=400)
    last_day = monthrange(year, month)[1]
    days = list(range(1, last_day + 1))
    employees = Employee.objects.filter(company=company).order_by("employee_number")
    records = AttendanceRecord.objects.filter(
        company=company, work_date__year=year, work_date__month=month
    ).select_related("employee")
    lookup = {(row.employee_id, row.work_date.day): row for row in records}
    confirmed_records = records.filter(record_status=AttendanceRecord.RecordStatus.CONFIRMED)
    totals = confirmed_records.aggregate(total_late=Sum("late_minutes"), total_overtime=Sum("overtime_minutes"))
    rows = []
    for employee in employees:
        cells = [{"day": day, "record": lookup.get((employee.pk, day))} for day in days]
        rows.append({"employee": employee, "cells": cells})
    return render(request, "employees/attendance_monthly.html", {
        "company": company, "year": year, "month": month, "days": days,
        "rows": rows, "can_edit": _can_edit(request, membership),
        "total_late_minutes": totals["total_late"] or 0,
        "total_overtime_minutes": totals["total_overtime"] or 0,
        "confirmed_count": confirmed_records.count(),
        "present_count": confirmed_records.filter(attendance_status=AttendanceRecord.AttendanceStatus.PRESENT).count(),
        "absent_count": confirmed_records.filter(attendance_status=AttendanceRecord.AttendanceStatus.ABSENT).count(),
        "leave_count": confirmed_records.filter(attendance_status=AttendanceRecord.AttendanceStatus.LEAVE).count(),
        "holiday_count": confirmed_records.filter(attendance_status=AttendanceRecord.AttendanceStatus.HOLIDAY).count(),
        "mission_count": confirmed_records.filter(attendance_status=AttendanceRecord.AttendanceStatus.MISSION).count(),
        "months": [(1, "يناير"), (2, "فبراير"), (3, "مارس"), (4, "أبريل"), (5, "مايو"), (6, "يونيو"), (7, "يوليو"), (8, "أغسطس"), (9, "سبتمبر"), (10, "أكتوبر"), (11, "نوفمبر"), (12, "ديسمبر")],
    })


@login_required
def export(request, company_id, file_type):
    company, membership = _scope(request, company_id)
    employees = Employee.objects.filter(company=company).select_related("branch").order_by("employee_number")
    attendance = AttendanceRecord.objects.filter(company=company).select_related("employee").order_by("-work_date", "employee__employee_number")
    raw_year = request.GET.get("year", "").strip()
    raw_month = request.GET.get("month", "").strip()
    if raw_year or raw_month:
        try:
            if not raw_year or not raw_month:
                raise ValueError
            export_year, export_month = int(raw_year), int(raw_month)
            if not 2000 <= export_year <= 2100 or not 1 <= export_month <= 12:
                raise ValueError
        except ValueError:
            return HttpResponse("الشهر أو السنة غير صالحين.", status=400)
        attendance = attendance.filter(work_date__year=export_year, work_date__month=export_month)
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "الموظفون"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["رقم الموظف", "الاسم", "المسمى الوظيفي", "الفرع", "الهاتف", "البريد", "تاريخ التعيين", "الحالة"])
        for row in employees:
            sheet.append([row.employee_number, row.full_name, row.job_title, row.branch.name if row.branch else "", row.phone, row.email, row.hire_date.isoformat(), row.get_status_display()])
        log = workbook.create_sheet("الحضور")
        log.sheet_view.rightToLeft = True
        log.append(["التاريخ", "رقم الموظف", "الموظف", "المناوبة", "الحالة", "الحضور", "الانصراف", "التأخير بالدقائق", "الإضافي بالدقائق", "حالة السجل"])
        for row in attendance:
            log.append([row.work_date.isoformat(), row.employee.employee_number, row.employee.full_name, row.shift_name_snapshot, row.get_attendance_status_display(), row.clock_in.isoformat() if row.clock_in else "", row.clock_out.isoformat() if row.clock_out else "", row.late_minutes, row.overtime_minutes, row.get_record_status_display()])
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-employees-attendance-{company.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — سجل الموظفين والحضور", 0)
        document.add_paragraph(f"الشركة: {company.name}")
        document.add_heading("الموظفون", level=1)
        table = document.add_table(rows=1, cols=5)
        for cell, label in zip(table.rows[0].cells, ["الرقم", "الاسم", "المسمى", "الفرع", "الحالة"]):
            cell.text = label
        for row in employees:
            cells = table.add_row().cells
            for cell, value in zip(cells, [row.employee_number, row.full_name, row.job_title, row.branch.name if row.branch else "—", row.get_status_display()]):
                cell.text = value
        document.add_heading("سجلات الحضور", level=1)
        table = document.add_table(rows=1, cols=8)
        for cell, label in zip(table.rows[0].cells, ["التاريخ", "الموظف", "المناوبة", "الحالة", "الحضور", "الانصراف", "التأخير", "الإضافي"]):
            cell.text = label
        for row in attendance:
            cells = table.add_row().cells
            values = [row.work_date.isoformat(), row.employee.full_name, row.shift_name_snapshot or "—", row.get_attendance_status_display(), row.clock_in.isoformat() if row.clock_in else "—", row.clock_out.isoformat() if row.clock_out else "—", str(row.late_minutes), str(row.overtime_minutes)]
            for cell, value in zip(cells, values):
                cell.text = value
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-employees-attendance-{company.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)


@login_required
def shift_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    if request.method == "POST":
        try:
            shift = WorkShift(company=company, name=request.POST.get("name", "").strip(), start_time=parse_time(request.POST.get("start_time", "")), end_time=parse_time(request.POST.get("end_time", "")), grace_minutes=int(request.POST.get("grace_minutes", "0")), break_minutes=int(request.POST.get("break_minutes", "0")))
            if not shift.start_time or not shift.end_time:
                raise ValidationError("أدخل وقت بداية ونهاية صحيحين.")
            with transaction.atomic():
                shift.save()
                AuditLog.objects.create(company=company, user=request.user, action=AuditLog.Action.CREATE, entity_type="WorkShift", object_id=str(shift.pk), object_label=shift.name, changes={"name": shift.name, "start_time": shift.start_time.isoformat(), "end_time": shift.end_time.isoformat(), "grace_minutes": shift.grace_minutes, "break_minutes": shift.break_minutes}, reason="إنشاء مناوبة عمل")
            messages.success(request, "تم حفظ المناوبة.")
            return redirect("employees:home", company_id=company.pk)
        except (ValidationError, IntegrityError, ValueError) as exc:
            messages.error(request, str(exc))
    return render(request, "employees/shift_form.html", {"company": company})
