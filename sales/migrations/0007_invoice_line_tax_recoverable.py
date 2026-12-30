from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0006_invoiceaccountingprofile_cost_of_goods_sold_account_and_more"),
        ("inventory", "0003_stockmovement_exchange_rate_override_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoiceline",
            name="tax_recoverable",
            field=models.BooleanField(default=True),
        ),
    ]
