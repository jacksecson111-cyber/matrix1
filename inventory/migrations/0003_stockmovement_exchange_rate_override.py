from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0002_weighted_average_valuation")]

    operations = [
        migrations.AddField(
            model_name="stockmovement",
            name="exchange_rate_override",
            field=models.DecimalField(blank=True, decimal_places=10, max_digits=24, null=True),
        ),
        migrations.AddConstraint(
            model_name="stockmovement",
            constraint=models.CheckConstraint(
                condition=models.Q(("exchange_rate_override__isnull", True)) | models.Q(("exchange_rate_override__gt", 0)),
                name="inventory_movement_exchange_override_positive",
            ),
        ),
    ]
