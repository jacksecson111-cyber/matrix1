from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(
            name="Company",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=30, unique=True)),
                ("name", models.CharField(max_length=200)),
                ("country", models.CharField(default="BE", max_length=2)),
                ("base_currency", models.CharField(default="EUR", max_length=3)),
                ("timezone", models.CharField(default="Europe/Brussels", max_length=64)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.CreateModel(
            name="CompanyMembership",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("role", models.CharField(choices=[("owner", "مالك"), ("admin", "مدير"), ("accountant", "محاسب"), ("viewer", "مشاهد")], default="viewer", max_length=20)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="memberships", to="core.company")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="finora_memberships", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["company__name", "user__username"]},
        ),
        migrations.AddConstraint(
            model_name="companymembership",
            constraint=models.UniqueConstraint(fields=("company", "user"), name="finora_unique_company_user"),
        ),
    ]
