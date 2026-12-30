import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0004_draftnote"),
        ("treasury", "0002_bank_statement_reconciliation"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="treasury_account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoice_payments",
                to="treasury.treasuryaccount",
            ),
        ),
    ]
