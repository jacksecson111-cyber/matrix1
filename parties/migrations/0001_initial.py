import django.db.models.deletion
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True
    dependencies = [("core", "0003_company_details_and_branch")]
    operations = [
        migrations.CreateModel(name="Party", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("code", models.CharField(max_length=40)),
            ("name", models.CharField(max_length=200)),
            ("kind", models.CharField(choices=[("customer","عميل"),("supplier","مورد"),("both","عميل ومورد")], max_length=12)),
            ("tax_number", models.CharField(blank=True, max_length=100)),
            ("email", models.EmailField(blank=True, max_length=254)),
            ("phone", models.CharField(blank=True, max_length=40)),
            ("address", models.TextField(blank=True)),
            ("notes", models.TextField(blank=True)),
            ("is_active", models.BooleanField(default=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("updated_at", models.DateTimeField(auto_now=True)),
            ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="parties", to="core.company")),
        ], options={"ordering":["name"]}),
        migrations.AddConstraint(model_name="party", constraint=models.UniqueConstraint(fields=("company","code"), name="unique_party_code_per_company")),
    ]
