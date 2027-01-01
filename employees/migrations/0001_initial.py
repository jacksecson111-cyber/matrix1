from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0003_company_details_and_branch"),
    ]
    operations = [
        migrations.CreateModel(
            name="Employee",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("employee_number", models.CharField(max_length=40)),
                ("full_name", models.CharField(max_length=200)),
                ("job_title", models.CharField(blank=True, max_length=120)),
                ("email", models.EmailField(blank=True, max_length=254)),
                ("phone", models.CharField(blank=True, max_length=40)),
                ("hire_date", models.DateField()),
                ("termination_date", models.DateField(blank=True, null=True)),
                ("status", models.CharField(choices=[("active", "على رأس العمل"), ("inactive", "غير نشط")], default="active", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("branch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="employees", to="core.branch")),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="employees", to="core.company")),
            ],
            options={"ordering": ["employee_number"]},
        ),
        migrations.CreateModel(
            name="AttendanceRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("work_date", models.DateField()),
                ("attendance_status", models.CharField(choices=[("present", "حاضر"), ("absent", "غائب"), ("leave", "إجازة"), ("holiday", "عطلة"), ("mission", "مهمة عمل")], max_length=12)),
                ("clock_in", models.TimeField(blank=True, null=True)),
                ("clock_out", models.TimeField(blank=True, null=True)),
                ("notes", models.CharField(blank=True, max_length=500)),
                ("record_status", models.CharField(choices=[("draft", "مسودة"), ("confirmed", "معتمد")], default="draft", max_length=12)),
                ("confirmed_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="attendance_records", to="core.company")),
                ("confirmed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="confirmed_attendance_records", to=settings.AUTH_USER_MODEL)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_attendance_records", to=settings.AUTH_USER_MODEL)),
                ("employee", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="attendance_records", to="employees.employee")),
            ],
            options={"ordering": ["-work_date", "employee__employee_number"]},
        ),
        migrations.AddConstraint(model_name="employee", constraint=models.UniqueConstraint(fields=("company", "employee_number"), name="employee_number_per_company")),
        migrations.AddConstraint(model_name="employee", constraint=models.CheckConstraint(condition=models.Q(("termination_date__isnull", True), ("termination_date__gte", models.F("hire_date")), _connector="OR"), name="employee_termination_after_hire")),
        migrations.AddConstraint(model_name="attendancerecord", constraint=models.UniqueConstraint(fields=("employee", "work_date"), name="one_attendance_per_employee_day")),
        migrations.AddConstraint(model_name="attendancerecord", constraint=models.CheckConstraint(condition=models.Q(("clock_in__isnull", True), ("clock_out__isnull", True), ("clock_out__gt", models.F("clock_in")), _connector="OR"), name="attendance_clock_out_after_clock_in")),
        migrations.AddConstraint(model_name="attendancerecord", constraint=models.CheckConstraint(condition=models.Q(models.Q(("record_status", "draft"), ("confirmed_at__isnull", True), ("confirmed_by__isnull", True)), models.Q(("record_status", "confirmed"), ("confirmed_at__isnull", False), ("confirmed_by__isnull", False)), _connector="OR"), name="attendance_confirmation_consistent")),
    ]
