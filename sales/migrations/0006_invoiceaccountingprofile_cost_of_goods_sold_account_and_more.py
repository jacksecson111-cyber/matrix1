import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0005_payment_treasury_account"),
        ("inventory", "0002_weighted_average_valuation"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoiceaccountingprofile",
            name="cost_of_goods_sold_account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoice_profiles_cogs",
                to="accounting.account",
            ),
        ),
        migrations.AddField(
            model_name="invoiceaccountingprofile",
            name="inventory_account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoice_profiles_inventory",
                to="accounting.account",
            ),
        ),
        migrations.AddField(
            model_name="invoiceline",
            name="item",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoice_lines",
                to="inventory.item",
            ),
        ),
        migrations.AddField(
            model_name="invoiceline",
            name="warehouse",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="invoice_lines",
                to="inventory.warehouse",
            ),
        ),
    ]
