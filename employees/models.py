from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import F, Q

from core.models import Company, Branch


class Employee(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "على رأس العمل"
        INACTIVE = "inactive", "غير نشط"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="employees")
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, null=True, blank=True, related_name="employees")
    employee_number = models.CharField(max_length=40)
    full_name = models.CharField(max_length=200)
    job_title = models.CharField(max_length=120, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    hire_date = models.DateField()
    termination_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    shift = models.ForeignKey("WorkShift", on_delete=models.PROTECT, null=True, blank=True, related_name="employees")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["employee_number"]
        constraints = [
            models.UniqueConstraint(fields=["company", "employee_number"], name="employee_number_per_company"),
            models.CheckConstraint(
                condition=Q(termination_date__isnull=True) | Q(termination_date__gte=models.F("hire_date")),
                name="employee_termination_after_hire",
            ),
        ]

    def clean(self):
        super().clean()
        if self.branch_id and self.company_id and self.branch.company_id != self.company_id:
            raise ValidationError({"branch": "يجب أن يتبع الفرع الشركة نفسها."})
        if self.shift_id and self.company_id and self.shift.company_id != self.company_id:
            raise ValidationError({"shift": "يجب أن تتبع المناوبة الشركة نفسها."})
        if self.termination_date and self.termination_date < self.hire_date:
            raise ValidationError({"termination_date": "تاريخ انتهاء الخدمة يسبق تاريخ التعيين."})
        if self.termination_date and self.status == self.Status.ACTIVE:
            raise ValidationError({"status": "لا يمكن إبقاء الموظف نشطاً بعد تحديد تاريخ انتهاء خدمته."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.employee_number} — {self.full_name}"


class WorkShift(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="work_shifts")
    name = models.CharField(max_length=120)
    start_time = models.TimeField()
    end_time = models.TimeField()
    grace_minutes = models.PositiveSmallIntegerField(default=0)
    break_minutes = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="work_shift_name_per_company")]

    def clean(self):
        super().clean()
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({"end_time": "يجب أن يكون انتهاء المناوبة بعد بدايتها؛ المناوبات العابرة لمنتصف الليل غير مدعومة حالياً."})
        if self.grace_minutes > 240 or self.break_minutes > 360:
            raise ValidationError("مدة السماح أو الاستراحة تتجاوز الحد المسموح.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class AttendanceRecord(models.Model):
    class AttendanceStatus(models.TextChoices):
        PRESENT = "present", "حاضر"
        ABSENT = "absent", "غائب"
        LEAVE = "leave", "إجازة"
        HOLIDAY = "holiday", "عطلة"
        MISSION = "mission", "مهمة عمل"

    class RecordStatus(models.TextChoices):
        DRAFT = "draft", "مسودة"
        CONFIRMED = "confirmed", "معتمد"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="attendance_records")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="attendance_records")
    work_date = models.DateField()
    attendance_status = models.CharField(max_length=12, choices=AttendanceStatus.choices)
    clock_in = models.TimeField(null=True, blank=True)
    clock_out = models.TimeField(null=True, blank=True)
    shift_name_snapshot = models.CharField(max_length=120, blank=True)
    scheduled_start_snapshot = models.TimeField(null=True, blank=True)
    scheduled_end_snapshot = models.TimeField(null=True, blank=True)
    grace_minutes_snapshot = models.PositiveSmallIntegerField(default=0)
    break_minutes_snapshot = models.PositiveSmallIntegerField(default=0)
    late_minutes = models.PositiveIntegerField(default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    notes = models.CharField(max_length=500, blank=True)
    record_status = models.CharField(max_length=12, choices=RecordStatus.choices, default=RecordStatus.DRAFT)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="confirmed_attendance_records")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_attendance_records")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-work_date", "employee__employee_number"]
        constraints = [
            models.UniqueConstraint(fields=["employee", "work_date"], name="one_attendance_per_employee_day"),
            models.CheckConstraint(
                condition=Q(clock_in__isnull=True) | Q(clock_out__isnull=True) | Q(clock_out__gt=F("clock_in")),
                name="attendance_clock_out_after_clock_in",
            ),
        ]

    def clean(self):
        super().clean()
        if self.employee_id and self.company_id and self.employee.company_id != self.company_id:
            raise ValidationError({"employee": "الموظف لا يتبع الشركة المحددة."})
        if self.clock_in and self.clock_out and self.clock_out <= self.clock_in:
            raise ValidationError({"clock_out": "يجب أن يكون وقت الانصراف بعد وقت الحضور."})
        if self.employee_id and self.employee.termination_date and self.work_date > self.employee.termination_date:
            raise ValidationError({"work_date": "لا يمكن تسجيل حضور بعد تاريخ انتهاء خدمة الموظف."})
        if self.record_status == self.RecordStatus.CONFIRMED and (not self.confirmed_at or not self.confirmed_by_id):
            raise ValidationError("السجل المعتمد يجب أن يحتوي على المعتمد وتاريخ الاعتماد.")
        if self.record_status == self.RecordStatus.DRAFT and (self.confirmed_at or self.confirmed_by_id):
            raise ValidationError("سجل المسودة لا يمكن أن يحتوي على بيانات اعتماد.")

    @transaction.atomic
    def save(self, *args, **kwargs):
        old = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if old and old.record_status == self.RecordStatus.CONFIRMED:
            raise ValidationError("سجل الحضور المعتمد غير قابل للتعديل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        old = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if old and old.record_status == self.RecordStatus.CONFIRMED:
            raise ValidationError("لا يمكن حذف سجل حضور معتمد.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.employee} — {self.work_date}"
