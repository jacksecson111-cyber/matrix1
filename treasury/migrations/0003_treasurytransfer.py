import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("accounting", "0002_journalline_party"),
        ("core", "0003_company_details_and_branch"),
        ("treasury", "0002_unique_gl_account"),
    ]
    operations = [
        migrations.CreateModel(
            name="TreasuryTransfer",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("transfer_date", models.DateField()),
                ("amount", models.DecimalField(decimal_places=4, max_digits=24)),
                ("reference", models.CharField(blank=True, max_length=100)),
                ("description", models.CharField(max_length=255)),
                ("status", models.CharField(choices=[("draft", "مسودة"), ("posted", "مرحّلة")], default="draft", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("posted_at", models.DateTimeField(blank=True, null=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_transfers", to="core.company")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_treasury_transfers", to=settings.AUTH_USER_MODEL)),
                ("destination_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="incoming_transfers", to="treasury.treasuryaccount")),
                ("journal_entry", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="treasury_transfer", to="accounting.journalentry")),
                ("posted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="posted_treasury_transfers", to=settings.AUTH_USER_MODEL)),
                ("source_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="outgoing_transfers", to="treasury.treasuryaccount")),
            ],
            options={"ordering": ["-transfer_date", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="treasurytransfer",
            constraint=models.CheckConstraint(condition=models.Q(("amount__gt", 0)), name="treasury_transfer_amount_positive"),
        ),
    ]
