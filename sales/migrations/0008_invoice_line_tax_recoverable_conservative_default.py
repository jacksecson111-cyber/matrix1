from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0007_invoice_line_tax_recoverable"),
    ]

    operations = [
        migrations.AlterField(
            model_name="invoiceline",
            name="tax_recoverable",
            field=models.BooleanField(default=False),
        ),
    ]
