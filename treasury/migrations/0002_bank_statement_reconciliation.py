import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("treasury", "0003_treasurytransfer"),
        ("core", "0003_company_details_and_branch"),
        ("currencies", "0002_company_scoped_currencies"),
    ]

    operations = [
        migrations.CreateModel(
            name="BankStatement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("reference", models.CharField(max_length=100)),
                ("period_start", models.DateField()),
                ("period_end", models.DateField()),
                ("opening_balance", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
                ("closing_balance", models.DecimalField(decimal_places=4, max_digits=24)),
                ("status", models.CharField(choices=[("draft", "مسودة"), ("reconciled", "مطابقة مكتملة")], default="draft", max_length=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("reconciled_at", models.DateTimeField(blank=True, null=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="bank_statements", to="core.company")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_bank_statements", to=settings.AUTH_USER_MODEL)),
                ("currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="bank_statements", to="currencies.currency")),
                ("reconciled_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="reconciled_bank_statements", to=settings.AUTH_USER_MODEL)),
                ("treasury_account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="statements", to="treasury.treasuryaccount")),
            ],
            options={"ordering": ["-period_end", "-id"]},
        ),
        migrations.CreateModel(
            name="BankStatementLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("line_date", models.DateField()),
                ("value_date", models.DateField(blank=True, null=True)),
                ("external_reference", models.CharField(blank=True, max_length=100)),
                ("description", models.CharField(blank=True, max_length=255)),
                ("amount", models.DecimalField(decimal_places=4, max_digits=24)),
                ("running_balance", models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True)),
                ("status", models.CharField(choices=[("unmatched", "غير مطابق"), ("matched", "مطابق"), ("ignored", "مستبعد بمبرر")], default="unmatched", max_length=12)),
                ("ignore_reason", models.CharField(blank=True, max_length=255)),
                ("matched_at", models.DateTimeField(blank=True, null=True)),
                ("matched_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="matched_statement_lines", to=settings.AUTH_USER_MODEL)),
                ("matched_transaction", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="statement_match", to="treasury.cashtransaction")),
                ("matched_transfer", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="statement_matches", to="treasury.treasurytransfer")),
                ("statement", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="lines", to="treasury.bankstatement")),
            ],
            options={"ordering": ["line_date", "id"]},
        ),
        migrations.AddConstraint(
            model_name="bankstatement",
            constraint=models.UniqueConstraint(fields=("company", "treasury_account", "reference"), name="unique_statement_reference_per_treasury"),
        ),
        migrations.AddConstraint(
            model_name="bankstatement",
            constraint=models.CheckConstraint(condition=models.Q(("period_end__gte", models.F("period_start"))), name="bank_statement_valid_period"),
        ),
        migrations.AddConstraint(
            model_name="bankstatementline",
            constraint=models.CheckConstraint(condition=models.Q(("amount__gt", 0)) | models.Q(("amount__lt", 0)), name="bank_statement_line_amount_nonzero"),
        ),
        migrations.AddConstraint(
            model_name="bankstatementline",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(("status", "unmatched"), ("matched_transaction__isnull", True), ("matched_transfer__isnull", True), ("ignore_reason", ""))
                    | models.Q(("status", "matched"), ("matched_transaction__isnull", False), ("matched_transfer__isnull", True))
                    | models.Q(("status", "matched"), ("matched_transaction__isnull", True), ("matched_transfer__isnull", False))
                    | models.Q(("status", "ignored"), ("matched_transaction__isnull", True), ("matched_transfer__isnull", True))
                ),
                name="bank_statement_line_match_state_valid",
            ),
        ),
    ]
