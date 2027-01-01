from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_company_details_and_branch"),
        ("sales", "0009_payment_exchange_rate_and_fx_accounts"),
    ]

    operations = [
        migrations.CreateModel(
            name="TaxCode",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("country_code", models.CharField(max_length=2)),
                ("code", models.CharField(max_length=40)),
                ("name", models.CharField(max_length=160)),
                ("rate", models.DecimalField(decimal_places=4, default=0, max_digits=9)),
                ("effective_from", models.DateField()),
                ("effective_to", models.DateField(blank=True, null=True)),
                ("tax_inclusive", models.BooleanField(default=False)),
                ("recoverable", models.BooleanField(default=False)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="tax_codes", to="core.company")),
            ],
            options={
                "ordering": ["code", "-effective_from"],
                "constraints": [
                    models.UniqueConstraint(fields=("company", "code", "effective_from"), name="unique_company_tax_code_effective_date"),
                    models.CheckConstraint(condition=models.Q(("rate__gte", 0), ("rate__lte", 100)), name="tax_code_rate_between_zero_and_hundred"),
                ],
            },
        ),
        migrations.AddField(
            model_name="invoiceline",
            name="tax_code",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="invoice_lines", to="sales.taxcode"),
        ),
        migrations.AddField(
            model_name="invoiceline",
            name="tax_code_name",
            field=models.CharField(blank=True, max_length=160),
        ),
        migrations.AddField(
            model_name="invoiceline",
            name="tax_inclusive",
            field=models.BooleanField(default=False),
        ),
    ]
