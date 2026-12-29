from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("core", "0002_company_localization_required")]
    operations = [
        migrations.AddField(model_name="company", name="legal_name", field=models.CharField(blank=True, max_length=250)),
        migrations.AddField(model_name="company", name="registration_number", field=models.CharField(blank=True, max_length=100)),
        migrations.AddField(model_name="company", name="tax_number", field=models.CharField(blank=True, max_length=100)),
        migrations.AddField(model_name="company", name="phone", field=models.CharField(blank=True, max_length=30)),
        migrations.AddField(model_name="company", name="email", field=models.EmailField(blank=True, max_length=254)),
        migrations.AddField(model_name="company", name="address", field=models.TextField(blank=True)),
        migrations.CreateModel(
            name="Branch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=30)),
                ("name", models.CharField(max_length=200)),
                ("phone", models.CharField(blank=True, max_length=30)),
                ("address", models.TextField(blank=True)),
                ("is_head_office", models.BooleanField(default=False)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="branches", to="core.company")),
            ],
            options={"ordering": ["company__name", "code"]},
        ),
        migrations.AddConstraint(model_name="branch", constraint=models.UniqueConstraint(fields=("company", "code"), name="unique_branch_code_per_company")),
        migrations.AddConstraint(model_name="branch", constraint=models.UniqueConstraint(condition=models.Q(("is_head_office", True)), fields=("company",), name="only_one_head_office_per_company")),
    ]
