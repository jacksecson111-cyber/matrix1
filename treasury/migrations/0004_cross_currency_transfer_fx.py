import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounting", "0002_journalline_party"),
        ("core", "0003_company_details_and_branch"),
        ("treasury", "0003_treasurytransfer"),
    ]

    operations = [
        migrations.CreateModel(
            name="TreasuryAccountingProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_accounting_profile", to="core.company")),
                ("fx_gain_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_fx_gain_profiles", to="accounting.account")),
                ("fx_loss_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_fx_loss_profiles", to="accounting.account")),
            ],
        ),
        migrations.AddField(
            model_name="treasurytransfer",
            name="destination_amount",
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True),
        ),
        migrations.AddField(
            model_name="treasurytransfer",
            name="source_exchange_rate",
            field=models.DecimalField(blank=True, decimal_places=10, max_digits=24, null=True),
        ),
        migrations.AddField(
            model_name="treasurytransfer",
            name="destination_exchange_rate",
            field=models.DecimalField(blank=True, decimal_places=10, max_digits=24, null=True),
        ),
    ]
