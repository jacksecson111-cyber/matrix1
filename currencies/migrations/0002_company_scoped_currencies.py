from django.db import migrations, models
import django.core.validators
import django.db.models.deletion
from django.db.models import Q, F

class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial"), ("currencies", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="CompanyCurrency",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=True)),
                ("is_default", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="enabled_currencies", to="core.company")),
                ("currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="company_settings", to="currencies.currency")),
            ],
            options={"ordering": ["company_id", "currency__code"]},
        ),
        migrations.AddConstraint(model_name="companycurrency", constraint=models.UniqueConstraint(fields=("company", "currency"), name="unique_company_currency")),
        migrations.AddConstraint(model_name="companycurrency", constraint=models.UniqueConstraint(condition=Q(("is_default", True)), fields=("company",), name="one_default_currency_per_company")),
        migrations.CreateModel(
            name="ExchangeRate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("rate", models.DecimalField(decimal_places=10, max_digits=24, validators=[django.core.validators.MinValueValidator(0.0000000001)])),
                ("effective_date", models.DateField()),
                ("source", models.CharField(choices=[("manual", "إدخال يدوي"), ("official", "مصدر رسمي"), ("provider", "مزود أسعار"), ("other", "مصدر آخر")], default="manual", max_length=20)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="exchange_rates", to="core.company")),
                ("from_currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="rates_from", to="currencies.currency")),
                ("to_currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="rates_to", to="currencies.currency")),
            ],
            options={"ordering": ["-effective_date"]},
        ),
        migrations.AddConstraint(model_name="exchangerate", constraint=models.UniqueConstraint(fields=("company", "from_currency", "to_currency", "effective_date"), name="unique_company_exchange_rate_per_day")),
        migrations.AddConstraint(model_name="exchangerate", constraint=models.CheckConstraint(condition=Q(("rate__gt", 0)), name="exchange_rate_must_be_positive")),
        migrations.AddConstraint(model_name="exchangerate", constraint=models.CheckConstraint(condition=~Q(from_currency=F("to_currency")), name="exchange_currencies_must_differ")),
    ]
