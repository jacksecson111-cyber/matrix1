from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="stockbalance",
            name="average_unit_cost",
            field=models.DecimalField(decimal_places=6, default=Decimal("0"), max_digits=24),
        ),
        migrations.AddField(
            model_name="stockbalance",
            name="inventory_value",
            field=models.DecimalField(decimal_places=4, default=Decimal("0"), max_digits=24),
        ),
        migrations.AddField(
            model_name="stockmovement",
            name="valuation_exchange_rate",
            field=models.DecimalField(decimal_places=10, default=Decimal("1"), max_digits=24),
        ),
        migrations.AddField(
            model_name="stockmovement",
            name="valuation_unit_cost",
            field=models.DecimalField(decimal_places=6, default=Decimal("0"), max_digits=24),
        ),
        migrations.AddField(
            model_name="stockmovement",
            name="valuation_total",
            field=models.DecimalField(decimal_places=4, default=Decimal("0"), max_digits=24),
        ),
        migrations.AddConstraint(
            model_name="stockbalance",
            constraint=models.CheckConstraint(
                condition=models.Q(("average_unit_cost__gte", 0)) & models.Q(("inventory_value__gte", 0)),
                name="inventory_stock_balance_values_nonnegative",
            ),
        ),
        migrations.AddConstraint(
            model_name="stockbalance",
            constraint=models.CheckConstraint(
                condition=models.Q(("quantity__gt", 0)) | models.Q(("inventory_value", 0), ("average_unit_cost", 0)),
                name="inventory_empty_balance_zero_value",
            ),
        ),
        migrations.AddConstraint(
            model_name="stockmovement",
            constraint=models.CheckConstraint(
                condition=models.Q(("valuation_exchange_rate__gt", 0))
                & models.Q(("valuation_unit_cost__gte", 0))
                & models.Q(("valuation_total__gte", 0)),
                name="inventory_movement_valuation_nonnegative",
            ),
        ),
    ]
