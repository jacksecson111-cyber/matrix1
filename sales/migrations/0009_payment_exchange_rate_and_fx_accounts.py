from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0008_alter_invoiceline_tax_recoverable"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="exchange_rate",
            field=models.DecimalField(decimal_places=10, default=1, max_digits=24),
        ),
        migrations.AddField(
            model_name="invoiceaccountingprofile",
            name="fx_gain_account",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_fx_gain", to="accounting.account"),
        ),
        migrations.AddField(
            model_name="invoiceaccountingprofile",
            name="fx_loss_account",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="invoice_profiles_fx_loss", to="accounting.account"),
        ),
        migrations.AddConstraint(
            model_name="payment",
            constraint=models.CheckConstraint(condition=models.Q(("exchange_rate__gt", 0)), name="invoice_payment_exchange_rate_positive"),
        ),
    ]
