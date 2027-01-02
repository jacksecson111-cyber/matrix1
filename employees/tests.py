from datetime import date, time
from io import BytesIO
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from audit.models import AuditLog
from core.models import Company, CompanyMembership, Branch
from employees.models import Employee, AttendanceRecord, WorkShift
from employees.services import confirm_attendance


class EmployeeAttendanceTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="hr_owner", password="Strong-test-pass-928!")
        self.viewer = User.objects.create_user(username="hr_viewer", password="Strong-test-pass-928!")
        self.outsider = User.objects.create_user(username="hr_outsider", password="Strong-test-pass-928!")
        self.company = Company.objects.create(code="HR-01", name="HR Company", country="FR", base_currency="EUR", timezone="Europe/Paris")
        self.other_company = Company.objects.create(code="HR-02", name="Other HR Company", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        CompanyMembership.objects.create(company=self.company, user=self.owner, role=CompanyMembership.OWNER)
        CompanyMembership.objects.create(company=self.company, user=self.viewer, role=CompanyMembership.VIEWER)
        self.branch = Branch.objects.create(company=self.company, code="PAR", name="Paris")
        self.shift = WorkShift.objects.create(company=self.company, name="Morning", start_time=time(9, 0), end_time=time(17, 0), grace_minutes=10, break_minutes=30)
        self.employee = Employee.objects.create(
            company=self.company, branch=self.branch, employee_number="EMP-001",
            full_name="Test Employee", job_title="Accountant", hire_date=date(2026, 1, 1), shift=self.shift,
        )

    def make_attendance(self, **kwargs):
        values = {
            "company": self.company, "employee": self.employee,
            "work_date": date(2026, 12, 30),
            "attendance_status": AttendanceRecord.AttendanceStatus.PRESENT,
            "clock_in": time(9, 0), "clock_out": time(17, 0),
            "created_by": self.owner,
            "shift_name_snapshot": self.shift.name,
            "scheduled_start_snapshot": self.shift.start_time,
            "scheduled_end_snapshot": self.shift.end_time,
            "grace_minutes_snapshot": self.shift.grace_minutes,
            "break_minutes_snapshot": self.shift.break_minutes,
        }
        values.update(kwargs)
        return AttendanceRecord.objects.create(**values)

    def test_employee_number_is_unique_per_company_not_globally(self):
        Employee.objects.create(
            company=self.other_company, employee_number="EMP-001",
            full_name="Other Company Employee", hire_date=date(2026, 1, 1),
        )
        with self.assertRaises(ValidationError):
            Employee.objects.create(
                company=self.company, employee_number="EMP-001",
                full_name="Duplicate", hire_date=date(2026, 2, 1),
            )

    def test_employee_branch_must_belong_to_same_company(self):
        foreign_branch = Branch.objects.create(company=self.other_company, code="BR1", name="Foreign")
        with self.assertRaises(ValidationError):
            Employee.objects.create(
                company=self.company, branch=foreign_branch,
                employee_number="EMP-002", full_name="Wrong Branch",
                hire_date=date(2026, 1, 1),
            )

    def test_termination_date_cannot_precede_hire_date(self):
        with self.assertRaises(ValidationError):
            Employee.objects.create(
                company=self.company, employee_number="EMP-003",
                full_name="Invalid Dates", hire_date=date(2026, 2, 1),
                termination_date=date(2026, 1, 31), status=Employee.Status.INACTIVE,
            )

    def test_attendance_is_company_scoped_and_one_record_per_day(self):
        with self.assertRaises(ValidationError):
            self.make_attendance(company=self.other_company)
        self.make_attendance()
        with self.assertRaises(ValidationError):
            self.make_attendance()

    def test_attendance_rejects_clock_out_before_clock_in(self):
        with self.assertRaises(ValidationError):
            self.make_attendance(clock_in=time(17, 0), clock_out=time(9, 0))

    def test_confirm_attendance_audits_once_and_freezes_record(self):
        record = self.make_attendance()
        confirmed = confirm_attendance(record_id=record.pk, company=self.company, user=self.owner)
        self.assertEqual(confirmed.record_status, AttendanceRecord.RecordStatus.CONFIRMED)
        confirm_attendance(record_id=record.pk, company=self.company, user=self.owner)
        self.assertEqual(AuditLog.objects.filter(
            company=self.company, entity_type="AttendanceRecord",
            object_id=str(record.pk), action=AuditLog.Action.POST,
        ).count(), 1)
        record.refresh_from_db()
        record.notes = "attempted edit"
        with self.assertRaises(ValidationError):
            record.save()
        with self.assertRaises(ValidationError):
            record.delete()

    def test_stale_attendance_instance_cannot_change_or_delete_after_confirmation(self):
        record = self.make_attendance()
        stale = AttendanceRecord.objects.get(pk=record.pk)
        confirm_attendance(record_id=record.pk, company=self.company, user=self.owner)
        stale.notes = "تعديل من نسخة قديمة"
        with self.assertRaises(ValidationError):
            stale.save()
        with self.assertRaises(ValidationError):
            stale.delete()
        record.refresh_from_db()
        self.assertEqual(record.record_status, AttendanceRecord.RecordStatus.CONFIRMED)
        self.assertNotEqual(record.notes, "تعديل من نسخة قديمة")

    def test_outsider_cannot_open_company_employee_workspace(self):
        self.client.force_login(self.outsider)
        response = self.client.get(reverse("employees:home", args=[self.company.pk]))
        self.assertEqual(response.status_code, 404)

    def test_viewer_can_view_but_cannot_create_employee_or_attendance(self):
        self.client.force_login(self.viewer)
        response = self.client.get(reverse("employees:home", args=[self.company.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(reverse("employees:employee_create", args=[self.company.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("employees:attendance_create", args=[self.company.pk])).status_code, 403)

    def test_owner_can_create_employee_and_export_company_scoped_files(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("employees:employee_create", args=[self.company.pk]), {
            "employee_number": "EMP-002", "full_name": "Second Employee",
            "hire_date": "2026-03-01", "status": "active",
        })
        self.assertEqual(response.status_code, 302)
        created = Employee.objects.get(company=self.company, employee_number="EMP-002")
        self.assertTrue(AuditLog.objects.filter(company=self.company, entity_type="Employee", object_id=str(created.pk), action=AuditLog.Action.CREATE).exists())
        excel = self.client.get(reverse("employees:export", args=[self.company.pk, "excel"]))
        word = self.client.get(reverse("employees:export", args=[self.company.pk, "word"]))
        self.assertEqual(excel.status_code, 200)
        self.assertTrue(excel["Content-Type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        self.assertEqual(word.status_code, 200)
        self.assertTrue(word["Content-Type"].startswith("application/vnd.openxmlformats-officedocument.wordprocessingml.document"))

    def test_monthly_attendance_grid_is_company_scoped_and_shows_days(self):
        record = self.make_attendance()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("employees:attendance_monthly", args=[self.company.pk]), {
            "year": "2026", "month": "12",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["days"][-1], 31)
        self.assertEqual(response.context["rows"][0]["cells"][29]["record"].pk, record.pk)
        second_employee = Employee.objects.create(
            company=self.company, employee_number="EMP-002",
            full_name="Second Employee", hire_date=date(2026, 1, 1),
        )
        holiday_record = AttendanceRecord.objects.create(
            company=self.company, employee=second_employee, work_date=date(2026, 12, 29),
            attendance_status=AttendanceRecord.AttendanceStatus.HOLIDAY, created_by=self.owner,
        )
        confirm_attendance(record_id=holiday_record.pk, company=self.company, user=self.owner)
        third_employee = Employee.objects.create(
            company=self.company, employee_number="EMP-003",
            full_name="Third Employee", hire_date=date(2026, 1, 1),
        )
        mission_record = AttendanceRecord.objects.create(
            company=self.company, employee=third_employee, work_date=date(2026, 12, 28),
            attendance_status=AttendanceRecord.AttendanceStatus.MISSION, created_by=self.owner,
        )
        confirm_attendance(record_id=mission_record.pk, company=self.company, user=self.owner)
        response = self.client.get(reverse("employees:attendance_monthly", args=[self.company.pk]), {
            "year": "2026", "month": "12",
        })
        self.assertEqual(response.context["holiday_count"], 1)
        self.assertEqual(response.context["mission_count"], 1)
        self.assertContains(response, "عطلات")
        self.assertContains(response, "مهام عمل")
        self.assertContains(response, "إجمالي التأخير")
        invalid = self.client.get(reverse("employees:attendance_monthly", args=[self.company.pk]), {"month": "13"})
        self.assertEqual(invalid.status_code, 400)

    def test_monthly_exports_filter_attendance_by_selected_month(self):
        december = self.make_attendance(work_date=date(2026, 12, 30))
        november = self.make_attendance(work_date=date(2026, 11, 30))
        self.client.force_login(self.owner)
        for file_type in ("excel", "word"):
            response = self.client.get(
                reverse("employees:export", args=[self.company.pk, file_type]),
                {"year": "2026", "month": "12"},
            )
            self.assertEqual(response.status_code, 200)
            if file_type == "excel":
                from openpyxl import load_workbook
                workbook = load_workbook(BytesIO(response.content), read_only=True)
                values = list(workbook["الحضور"].iter_rows(values_only=True))
                self.assertEqual(len(values), 2)
                self.assertEqual(values[1][0], "2026-12-30")
                workbook.close()
            else:
                from docx import Document
                document = Document(BytesIO(response.content))
                attendance_table = document.tables[1]
                self.assertEqual(len(attendance_table.rows), 2)
                self.assertIn("2026-12-30", attendance_table.rows[1].cells[0].text)
        invalid = self.client.get(
            reverse("employees:export", args=[self.company.pk, "excel"]),
            {"year": "2026", "month": "13"},
        )
        self.assertEqual(invalid.status_code, 400)

    def test_owner_can_save_attendance_as_draft_then_confirm(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("employees:attendance_create", args=[self.company.pk]), {
            "employee": self.employee.pk, "work_date": "2026-12-31",
            "attendance_status": "present", "clock_in": "08:30", "clock_out": "16:30",
            "notes": "Shift",
        })
        self.assertEqual(response.status_code, 302)
        record = AttendanceRecord.objects.get(employee=self.employee, work_date=date(2026, 12, 31))
        self.assertEqual(record.record_status, AttendanceRecord.RecordStatus.DRAFT)
        confirm = self.client.post(reverse("employees:attendance_confirm", args=[self.company.pk, record.pk]))
        self.assertEqual(confirm.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.record_status, AttendanceRecord.RecordStatus.CONFIRMED)

    def test_viewer_cannot_confirm_attendance(self):
        record = self.make_attendance()
        self.client.force_login(self.viewer)
        response = self.client.post(reverse("employees:attendance_confirm", args=[self.company.pk, record.pk]))
        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.record_status, AttendanceRecord.RecordStatus.DRAFT)


class WorkShiftTests(EmployeeAttendanceTests):
    def test_shift_is_company_scoped(self):
        with self.assertRaises(ValidationError):
            Employee.objects.create(company=self.other_company, employee_number="EMP-X", full_name="Foreign", hire_date=date(2026, 1, 1), shift=self.shift)

    def test_shift_rejects_end_before_start(self):
        with self.assertRaises(ValidationError):
            WorkShift.objects.create(company=self.company, name="Invalid", start_time=time(18, 0), end_time=time(9, 0))

    def test_confirm_calculates_lateness_and_overtime(self):
        record = self.make_attendance(clock_in=time(9, 20), clock_out=time(17, 45))
        confirm_attendance(record_id=record.pk, company=self.company, user=self.owner)
        record.refresh_from_db()
        self.assertEqual(record.late_minutes, 10)
        self.assertEqual(record.overtime_minutes, 45)

    def test_employee_creation_can_assign_shift(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("employees:employee_create", args=[self.company.pk]), {"employee_number": "EMP-NEW", "full_name": "Shifted Employee", "hire_date": "2026-03-01", "shift": self.shift.pk})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Employee.objects.get(company=self.company, employee_number="EMP-NEW").shift, self.shift)

    def test_owner_can_create_shift(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("employees:shift_create", args=[self.company.pk]), {"name": "Evening", "start_time": "10:00", "end_time": "18:00", "grace_minutes": "5", "break_minutes": "45"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(WorkShift.objects.filter(company=self.company, name="Evening").exists())

    def test_viewer_cannot_create_shift(self):
        self.client.force_login(self.viewer)
        response = self.client.post(reverse("employees:shift_create", args=[self.company.pk]), {"name": "Forbidden", "start_time": "10:00", "end_time": "18:00"})
        self.assertEqual(response.status_code, 403)


class MonthlyAttendanceSummaryTests(EmployeeAttendanceTests):
    def test_monthly_summary_uses_only_confirmed_metrics(self):
        confirmed = self.make_attendance(work_date=date(2026, 12, 30), clock_in=time(9, 20), clock_out=time(17, 45))
        confirm_attendance(record_id=confirmed.pk, company=self.company, user=self.owner)
        self.make_attendance(work_date=date(2026, 12, 31), clock_in=time(10, 0), clock_out=time(17, 0))
        self.client.force_login(self.owner)
        response = self.client.get(reverse("employees:attendance_monthly", args=[self.company.pk]), {"year": "2026", "month": "12"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["confirmed_count"], 1)
        self.assertEqual(response.context["total_late_minutes"], 10)
        self.assertEqual(response.context["total_overtime_minutes"], 45)
        self.assertEqual(response.context["present_count"], 1)
        self.assertContains(response, "تأخير 10 د")

    def test_viewer_can_read_attendance_monthly_and_export_files(self):
        record = self.make_attendance()
        self.client.force_login(self.viewer)
        monthly = self.client.get(
            reverse("employees:attendance_monthly", args=[self.company.pk]),
            {"year": "2026", "month": "12"},
        )
        self.assertEqual(monthly.status_code, 200)
        self.assertContains(monthly, "Test Employee")
        for file_type in ("excel", "word"):
            response = self.client.get(
                reverse("employees:export", args=[self.company.pk, file_type])
            )
            self.assertEqual(response.status_code, 200)
        response = self.client.post(
            reverse("employees:attendance_confirm", args=[self.company.pk, record.pk]), {}
        )
        self.assertEqual(response.status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.record_status, AttendanceRecord.RecordStatus.DRAFT)
