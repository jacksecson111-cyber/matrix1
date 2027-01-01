from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("treasury", "0002_bank_statement_reconciliation"),
        ("treasury", "0004_cross_currency_transfer_fx"),
    ]

    operations = []
