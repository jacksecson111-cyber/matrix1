from django.contrib import admin
from .models import Employee, AttendanceRecord


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("employee_number", "full_name", "company", "branch", "status")
    list_filter = ("company", "status")
    search_fields = ("employee_number", "full_name", "email")


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(admin.ModelAdmin):
    list_display = ("work_date", "employee", "attendance_status", "clock_in", "clock_out", "record_status")
    list_filter = ("company", "attendance_status", "record_status")
    search_fields = ("employee__employee_number", "employee__full_name")
    readonly_fields = ("confirmed_by", "confirmed_at")
