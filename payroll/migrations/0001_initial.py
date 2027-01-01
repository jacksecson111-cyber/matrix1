from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core","0001_initial"),("employees","0001_initial"),("accounting","0002_journalline_party"),("treasury","0005_merge_fx_and_reconciliation"),
    ]
    operations = [
        migrations.CreateModel(name="PayrollProfile",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("updated_at",models.DateTimeField(auto_now=True)),
            ("company",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_profile",to="core.company")),
            ("expense_account",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_expense_profiles",to="accounting.account")),
            ("payable_account",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_payable_profiles",to="accounting.account")),
        ]),
        migrations.CreateModel(name="SalaryStructure",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("base_salary",models.DecimalField(decimal_places=4,max_digits=20)),("effective_from",models.DateField()),("updated_at",models.DateTimeField(auto_now=True)),
            ("employee",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="salary_structure",to="employees.employee")),
        ]),
        migrations.CreateModel(name="SalaryComponent",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("name",models.CharField(max_length=120)),("kind",models.CharField(choices=[("allowance","بدل"),("deduction","استقطاع")],max_length=12)),
            ("amount",models.DecimalField(decimal_places=4,max_digits=20)),("effective_from",models.DateField()),("effective_to",models.DateField(blank=True,null=True)),("is_active",models.BooleanField(default=True)),
            ("company",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="salary_components",to="core.company")),
            ("employee",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="salary_components",to="employees.employee")),
            ("liability_account",models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.PROTECT,related_name="payroll_deduction_components",to="accounting.account")),
        ]),
        migrations.CreateModel(name="PayrollRun",options={"ordering":["-year","-month"]},fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("year",models.PositiveSmallIntegerField()),("month",models.PositiveSmallIntegerField()),("payment_date",models.DateField()),
            ("status",models.CharField(choices=[("draft","مسودة"),("approved","معتمد"),("posted","مرحّل")],default="draft",max_length=10)),
            ("total_gross",models.DecimalField(decimal_places=4,default=0,max_digits=24)),("total_deductions",models.DecimalField(decimal_places=4,default=0,max_digits=24)),("total_net",models.DecimalField(decimal_places=4,default=0,max_digits=24)),
            ("approved_at",models.DateTimeField(blank=True,null=True)),("posted_at",models.DateTimeField(blank=True,null=True)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("approved_by",models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.PROTECT,related_name="approved_payroll_runs",to=settings.AUTH_USER_MODEL)),
            ("company",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_runs",to="core.company")),
            ("created_by",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="created_payroll_runs",to=settings.AUTH_USER_MODEL)),
            ("journal_entry",models.OneToOneField(blank=True,null=True,on_delete=django.db.models.deletion.PROTECT,related_name="payroll_run",to="accounting.journalentry")),
        ]),
        migrations.AddConstraint(model_name="payrollrun",constraint=models.UniqueConstraint(fields=("company","year","month"),name="unique_payroll_run_company_month")),
        migrations.AddConstraint(model_name="payrollrun",constraint=models.CheckConstraint(condition=models.Q(("month__gte",1),("month__lte",12)),name="payroll_month_valid")),
        migrations.CreateModel(name="PayrollLine",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("employee_number_snapshot",models.CharField(max_length=40)),("employee_name_snapshot",models.CharField(max_length=200)),
            ("base_salary",models.DecimalField(decimal_places=4,max_digits=20)),("allowances",models.DecimalField(decimal_places=4,default=0,max_digits=20)),("deductions",models.DecimalField(decimal_places=4,default=0,max_digits=20)),
            ("gross",models.DecimalField(decimal_places=4,max_digits=20)),("net",models.DecimalField(decimal_places=4,max_digits=20)),("paid_amount",models.DecimalField(decimal_places=4,default=0,max_digits=20)),
            ("employee",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_lines",to="employees.employee")),
            ("run",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="lines",to="payroll.payrollrun")),
        ]),
        migrations.AddConstraint(model_name="payrollline",constraint=models.UniqueConstraint(fields=("run","employee"),name="unique_employee_per_payroll_run")),
        migrations.AddConstraint(model_name="payrollline",constraint=models.CheckConstraint(condition=models.Q(("net__gte",0)),name="payroll_line_net_nonnegative")),
        migrations.AddConstraint(model_name="payrollline",constraint=models.CheckConstraint(condition=models.Q(("paid_amount__gte",0)),name="payroll_line_paid_nonnegative")),
        migrations.AddConstraint(model_name="payrollline",constraint=models.CheckConstraint(condition=models.Q(("paid_amount__lte",models.F("net"))),name="payroll_line_paid_lte_net")),
        migrations.CreateModel(name="PayrollLineItem",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("kind",models.CharField(choices=[("allowance","بدل"),("deduction","استقطاع")],max_length=12)),("name_snapshot",models.CharField(max_length=120)),("amount",models.DecimalField(decimal_places=4,max_digits=20)),
            ("line",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="items",to="payroll.payrollline")),
            ("liability_account",models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.PROTECT,related_name="payroll_line_items",to="accounting.account")),
        ]),
        migrations.CreateModel(name="PayrollPayment",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),("amount",models.DecimalField(decimal_places=4,max_digits=20)),("created_at",models.DateTimeField(auto_now_add=True)),
            ("created_by",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to=settings.AUTH_USER_MODEL)),
            ("cash_transaction",models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_payment",to="treasury.cashtransaction")),
            ("line",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="payments",to="payroll.payrollline")),
            ("treasury_account",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name="payroll_payments",to="treasury.treasuryaccount")),
        ]),
    ]
