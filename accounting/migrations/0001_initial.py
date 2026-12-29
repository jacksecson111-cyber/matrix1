import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q, F


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        ("core", "0003_company_details_and_branch"),
        ("currencies", "0002_company_scoped_currencies"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="Account",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=30)),
                ("name", models.CharField(max_length=200)),
                ("account_type", models.CharField(choices=[("asset","الأصول"),("liability","الخصوم"),("equity","حقوق الملكية"),("revenue","الإيرادات"),("expense","المصروفات")], max_length=20)),
                ("is_group", models.BooleanField(default=False)),
                ("allow_entries", models.BooleanField(default=True)),
                ("is_active", models.BooleanField(default=True)),
                ("description", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="accounts", to="core.company")),
                ("parent", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="children", to="accounting.account")),
            ],
            options={"ordering":["company_id","code"]},
        ),
        migrations.CreateModel(
            name="FiscalYear",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=100)),
                ("start_date", models.DateField()),
                ("end_date", models.DateField()),
                ("status", models.CharField(choices=[("open","مفتوحة"),("closed","مغلقة")], default="open", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="fiscal_years", to="core.company")),
            ],
            options={"ordering":["-start_date"]},
        ),
        migrations.CreateModel(
            name="AccountingPeriod",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("period_number", models.PositiveSmallIntegerField()),
                ("name", models.CharField(max_length=100)),
                ("start_date", models.DateField()),
                ("end_date", models.DateField()),
                ("status", models.CharField(choices=[("open","مفتوحة"),("closed","مغلقة")], default="open", max_length=10)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("fiscal_year", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="periods", to="accounting.fiscalyear")),
            ],
            options={"ordering":["fiscal_year_id","period_number"]},
        ),
        migrations.CreateModel(
            name="JournalEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("entry_number", models.PositiveIntegerField(blank=True, null=True)),
                ("entry_date", models.DateField()),
                ("reference", models.CharField(blank=True, max_length=100)),
                ("description", models.TextField()),
                ("status", models.CharField(choices=[("draft","مسودة"),("posted","مرحّل")], default="draft", max_length=10)),
                ("posted_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="journal_entries", to="core.company")),
                ("fiscal_year", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="journal_entries", to="accounting.fiscalyear")),
                ("period", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="journal_entries", to="accounting.accountingperiod")),
                ("posted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="posted_journal_entries", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering":["-entry_date","-id"]},
        ),
        migrations.CreateModel(
            name="JournalLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("exchange_rate", models.DecimalField(decimal_places=10, default=1, max_digits=24)),
                ("debit", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
                ("credit", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
                ("base_debit", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
                ("base_credit", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
                ("description", models.CharField(blank=True, max_length=255)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("account", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="journal_lines", to="accounting.account")),
                ("currency", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="journal_lines", to="currencies.currency")),
                ("entry", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="lines", to="accounting.journalentry")),
            ],
        ),
        migrations.AddConstraint("account", models.UniqueConstraint(fields=("company","code"), name="unique_account_code_per_company")),
        migrations.AddConstraint("account", models.CheckConstraint(condition=Q(is_group=True,allow_entries=False)|Q(is_group=False), name="group_accounts_cannot_accept_entries")),
        migrations.AddConstraint("fiscalyear", models.UniqueConstraint(fields=("company","code"), name="unique_fiscal_year_code_per_company")),
        migrations.AddConstraint("fiscalyear", models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="fiscal_year_valid_dates")),
        migrations.AddConstraint("accountingperiod", models.UniqueConstraint(fields=("fiscal_year","period_number"), name="unique_period_number_per_fiscal_year")),
        migrations.AddConstraint("accountingperiod", models.CheckConstraint(condition=Q(end_date__gte=F("start_date")), name="accounting_period_valid_dates")),
        migrations.AddConstraint("accountingperiod", models.CheckConstraint(condition=Q(period_number__gte=1), name="accounting_period_number_positive")),
        migrations.AddConstraint("journalentry", models.UniqueConstraint(fields=("company","fiscal_year","entry_number"), condition=Q(entry_number__isnull=False), name="unique_journal_number_per_company_year")),
        migrations.AddConstraint("journalentry", models.CheckConstraint(condition=Q(status="draft")|Q(status="posted",entry_number__isnull=False), name="posted_journal_must_have_number")),
        migrations.AddConstraint("journalline", models.CheckConstraint(condition=Q(exchange_rate__gt=0), name="journal_line_exchange_rate_positive")),
        migrations.AddConstraint("journalline", models.CheckConstraint(condition=Q(debit__gt=0,credit=0)|Q(credit__gt=0,debit=0), name="journal_line_one_transaction_side")),
        migrations.AddConstraint("journalline", models.CheckConstraint(condition=Q(base_debit__gt=0,base_credit=0)|Q(base_credit__gt=0,base_debit=0), name="journal_line_one_base_side")),
    ]
