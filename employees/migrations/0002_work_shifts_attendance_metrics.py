from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("employees", "0001_initial")]
    operations = [
        migrations.CreateModel(name="WorkShift", fields=[("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")), ("name", models.CharField(max_length=120)), ("start_time", models.TimeField()), ("end_time", models.TimeField()), ("grace_minutes", models.PositiveSmallIntegerField(default=0)), ("break_minutes", models.PositiveSmallIntegerField(default=0)), ("is_active", models.BooleanField(default=True)), ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)), ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="work_shifts", to="core.company"))], options={"ordering": ["name"]}),
        migrations.AddField(model_name="employee", name="shift", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="employees", to="employees.workshift")),
        migrations.AddField(model_name="attendancerecord", name="shift_name_snapshot", field=models.CharField(blank=True, max_length=120)),
        migrations.AddField(model_name="attendancerecord", name="scheduled_start_snapshot", field=models.TimeField(blank=True, null=True)),
        migrations.AddField(model_name="attendancerecord", name="scheduled_end_snapshot", field=models.TimeField(blank=True, null=True)),
        migrations.AddField(model_name="attendancerecord", name="grace_minutes_snapshot", field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name="attendancerecord", name="break_minutes_snapshot", field=models.PositiveSmallIntegerField(default=0)),
        migrations.AddField(model_name="attendancerecord", name="late_minutes", field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name="attendancerecord", name="overtime_minutes", field=models.PositiveIntegerField(default=0)),
        migrations.AddConstraint(model_name="workshift", constraint=models.UniqueConstraint(fields=("company", "name"), name="work_shift_name_per_company")),
    ]
