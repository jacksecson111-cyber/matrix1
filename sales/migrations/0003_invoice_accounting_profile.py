import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounting", "0001_initial"),
        ("core", "0003_company_details_and_branch"),
        ("sales", "0002_payment"),
    ]

    operations = [
        migrations.CreateModel(
            name="InvoiceAccountingProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("cash_account", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_cash", to="accounting.account")),
                ("input_tax_account", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_input_tax", to="accounting.account")),
                ("output_tax_account", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_output_tax", to="accounting.account")),
                ("purchase_expense_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_expense", to="accounting.account")),
                ("payable_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_payable", to="accounting.account")),
                ("receivable_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_receivable", to="accounting.account")),
                ("sales_revenue_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_revenue", to="accounting.account")),
                ("company", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="invoice_accounting_profile", to="core.company")),
            ],
        ),
    ]
