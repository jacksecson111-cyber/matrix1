import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True
    dependencies = [("core", "0003_company_details_and_branch"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="AuditLog", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("action", models.CharField(choices=[("create","إضافة"),("update","تعديل"),("post","ترحيل")], max_length=20)),
            ("entity_type", models.CharField(max_length=100)),
            ("object_id", models.CharField(max_length=100)),
            ("object_label", models.CharField(max_length=255)),
            ("changes", models.JSONField(default=dict)),
            ("reason", models.TextField(blank=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="audit_logs", to="core.company")),
            ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="finora_audit_logs", to=settings.AUTH_USER_MODEL)),
        ], options={"ordering":["-created_at"]}),
    ]
