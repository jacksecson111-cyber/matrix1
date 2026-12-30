import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("accounting", "0002_journalline_party"),
        ("core", "0003_company_details_and_branch"),
        ("currencies", "0002_company_scoped_currencies"),
        ("parties", "0001_initial"),
    ]
    operations = [
        migrations.CreateModel(
            name="TreasuryAccount",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=150)),
                ("kind", models.CharField(choices=[("cash", "صندوق"), ("bank", "حساب بنكي")], max_length=10)),
                ("bank_name", models.CharField(blank=True, max_length=150)),
                ("account_reference", models.CharField(blank=True, help_text="مرجع مختصر غير حساس للحساب البنكي", max_length=80)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("branch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="treasury_accounts", to="core.branch")),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_accounts", to="core.company")),
                ("currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_accounts", to="currencies.currency")),
                ("gl_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_accounts", to="accounting.account")),
            ],
            options={"ordering": ["company_id", "kind", "name"]},
        ),
        migrations.CreateModel(
            name="CashTransaction",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("transaction_date", models.DateField()),
                ("direction", models.CharField(choices=[("receipt", "قبض"), ("payment", "صرف")], max_length=10)),
                ("amount", models.DecimalField(decimal_places=4, max_digits=24)),
                ("reference", models.CharField(blank=True, max_length=100)),
                ("description", models.CharField(max_length=255)),
                ("status", models.CharField(choices=[("draft", "مسودة"), ("posted", "مرحّلة")], default="draft", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("posted_at", models.DateTimeField(blank=True, null=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="cash_transactions", to="core.company")),
                ("counterpart_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="treasury_counterpart_transactions", to="accounting.account")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_treasury_transactions", to=settings.AUTH_USER_MODEL)),
                ("journal_entry", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="treasury_transaction", to="accounting.journalentry")),
                ("party", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="treasury_transactions", to="parties.party")),
                ("posted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="posted_treasury_transactions", to=settings.AUTH_USER_MODEL)),
                ("treasury_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="transactions", to="treasury.treasuryaccount")),
            ],
            options={"ordering": ["-transaction_date", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="treasuryaccount",
            constraint=models.UniqueConstraint(fields=("company", "name"), name="unique_treasury_account_name_per_company"),
        ),
        migrations.AddConstraint(
            model_name="cashtransaction",
            constraint=models.CheckConstraint(condition=models.Q(("amount__gt", 0)), name="treasury_transaction_amount_positive"),
        ),
    ]
