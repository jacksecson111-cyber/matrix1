from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from core.models import Company,CompanyMembership
from employees.models import Employee
from payroll.models import SalaryStructure,SalaryComponent,PayrollRun,PayrollProfile,PayrollPayment
from accounting.models import Account,FiscalYear,AccountingPeriod,JournalEntry
from currencies.models import Currency,CompanyCurrency
from treasury.models import TreasuryAccount,CashTransaction
from payroll.services import generate_payroll_run,approve_payroll_run,post_payroll_run,pay_payroll_line

class PayrollFoundationTests(TestCase):
    def setUp(self):
        User=get_user_model()
        self.owner=User.objects.create_user(username="payroll_owner",password="Strong-test-pass-928!")
        self.company=Company.objects.create(code="PAY-01",name="Payroll Company",country="FR",base_currency="EUR",timezone="Europe/Paris")
        CompanyMembership.objects.create(company=self.company,user=self.owner,role=CompanyMembership.OWNER)
        self.employee=Employee.objects.create(company=self.company,employee_number="P-001",full_name="Payroll Employee",hire_date=date(2026,1,1))
        SalaryStructure.objects.create(employee=self.employee,base_salary=Decimal("2500.0000"),effective_from=date(2026,1,1))
        SalaryComponent.objects.create(company=self.company,employee=self.employee,name="بدل نقل",kind="allowance",amount=Decimal("150.0000"),effective_from=date(2026,1,1))

    def test_run_snapshots_salary_components_and_calculates_net(self):
        run=generate_payroll_run(self.company,2027,1,date(2027,1,31),self.owner)
        line=run.lines.get(employee=self.employee)
        self.assertEqual(line.base_salary,Decimal("2500.0000"))
        self.assertEqual(line.allowances,Decimal("150.0000"))
        self.assertEqual(line.gross,Decimal("2650.0000"))
        self.assertEqual(line.deductions,Decimal("0.0000"))
        self.assertEqual(line.net,Decimal("2650.0000"))
        self.assertEqual(line.items.count(),1)
        with self.assertRaises(ValidationError):
            generate_payroll_run(self.company,2027,1,date(2027,1,31),self.owner)

    def test_approval_freezes_run_state_and_records_approver(self):
        run=generate_payroll_run(self.company,2027,2,date(2027,2,28),self.owner)
        approved=approve_payroll_run(run.pk,self.company,self.owner)
        self.assertEqual(approved.status,PayrollRun.Status.APPROVED)
        self.assertEqual(approved.approved_by,self.owner)
        self.assertIsNotNone(approved.approved_at)
        approved.total_gross += Decimal("1.0000")
        with self.assertRaises(ValidationError):
            approved.save()

    def test_stale_payroll_run_and_line_cannot_be_changed_or_deleted_after_approval(self):
        run = generate_payroll_run(self.company, 2027, 2, date(2027, 2, 28), self.owner)
        stale_run = PayrollRun.objects.get(pk=run.pk)
        line = run.lines.get(employee=self.employee)
        stale_line = type(line).objects.get(pk=line.pk)
        approve_payroll_run(run.pk, self.company, self.owner)
        stale_run.payment_date = date(2027, 2, 27)
        with self.assertRaises(ValidationError):
            stale_run.save()
        with self.assertRaises(ValidationError):
            stale_run.delete()
        stale_line.employee_name_snapshot = "Altered stale name"
        with self.assertRaises(ValidationError):
            stale_line.save()
        with self.assertRaises(ValidationError):
            stale_line.delete()
        run.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(run.status, PayrollRun.Status.APPROVED)
        self.assertNotEqual(line.employee_name_snapshot, "Altered stale name")

    def test_salary_structure_rejects_non_positive_salary(self):
        with self.assertRaises(ValidationError):
            SalaryStructure.objects.create(employee=self.employee,base_salary="0",effective_from=date(2027,1,1))

    def test_manual_deduction_is_snapshotted_and_subtracted(self):
        liability=Account.objects.create(company=self.company,code="2190",name="استقطاعات مستحقة",account_type="liability",is_group=False,allow_entries=True)
        SalaryComponent.objects.create(company=self.company,employee=self.employee,name="استقطاع يدوي",kind="deduction",amount=Decimal("100.0000"),effective_from=date(2026,1,1),liability_account=liability)
        run=generate_payroll_run(self.company,2027,3,date(2027,3,31),self.owner)
        line=run.lines.get(employee=self.employee)
        self.assertEqual(line.gross,Decimal("2650.0000"))
        self.assertEqual(line.deductions,Decimal("100.0000"))
        self.assertEqual(line.net,Decimal("2550.0000"))
        self.assertEqual(line.items.filter(kind="deduction").first().liability_account,liability)

    def test_posted_payroll_paid_total_cannot_be_changed_outside_payment_service(self):
        eur=Currency.objects.create(code="EUR",name_ar="اليورو",name_en="Euro")
        CompanyCurrency.objects.create(company=self.company,currency=eur,is_enabled=True,is_default=True)
        expense=Account.objects.create(company=self.company,code="6200",name="Payroll expense guarded",account_type="expense")
        payable=Account.objects.create(company=self.company,code="2200",name="Salaries payable guarded",account_type="liability")
        PayrollProfile.objects.create(company=self.company,expense_account=expense,payable_account=payable)
        year=FiscalYear.objects.create(company=self.company,code="2027",name="FY 2027",start_date=date(2027,1,1),end_date=date(2027,12,31))
        period=AccountingPeriod.objects.create(fiscal_year=year,period_number=2,name="February",start_date=date(2027,2,1),end_date=date(2027,2,28))
        run=generate_payroll_run(self.company,2027,2,date(2027,2,28),self.owner)
        approve_payroll_run(run.pk,self.company,self.owner)
        post_payroll_run(run.pk,self.company,self.owner)
        line=run.lines.get(employee=self.employee)
        line.paid_amount=Decimal("1.0000")
        with self.assertRaises(ValidationError):
            line.save(update_fields=["paid_amount"])
        line.refresh_from_db()
        self.assertEqual(line.paid_amount,Decimal("0.0000"))

    def test_payroll_export_formats_are_available(self):
        self.client.force_login(self.owner)
        excel=self.client.get(reverse("payroll:export",args=[self.company.pk,"excel"]))
        word=self.client.get(reverse("payroll:export",args=[self.company.pk,"word"]))
        self.assertEqual(excel.status_code,200)
        self.assertEqual(excel["Content-Type"],"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(word.status_code,200)
        self.assertEqual(word["Content-Type"],"application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    def test_employee_from_another_company_cannot_be_opened_in_payroll(self):
        other=Company.objects.create(code="PAY-02",name="Other Payroll Company",country="FR",base_currency="EUR",timezone="Europe/Paris")
        outsider=Employee.objects.create(company=other,employee_number="P-OTHER",full_name="Other Employee",hire_date=date(2026,1,1))
        self.client.force_login(self.owner)
        response=self.client.get(reverse("payroll:employee_salary_setup",args=[self.company.pk,outsider.pk]))
        self.assertEqual(response.status_code,404)

    def test_payroll_posts_balanced_journal_and_pays_through_treasury(self):
        eur=Currency.objects.create(code="EUR",name_ar="اليورو",name_en="Euro")
        CompanyCurrency.objects.create(company=self.company,currency=eur,is_enabled=True,is_default=True)
        expense=Account.objects.create(company=self.company,code="6100",name="Payroll expense",account_type="expense")
        payable=Account.objects.create(company=self.company,code="2100",name="Salaries payable",account_type="liability")
        deduction=Account.objects.create(company=self.company,code="2110",name="Deductions payable",account_type="liability")
        SalaryComponent.objects.create(company=self.company,employee=self.employee,name="Manual deduction",kind="deduction",amount=Decimal("100.0000"),effective_from=date(2026,1,1),liability_account=deduction)
        PayrollProfile.objects.create(company=self.company,expense_account=expense,payable_account=payable)
        year=FiscalYear.objects.create(company=self.company,code="2027",name="FY 2027",start_date=date(2027,1,1),end_date=date(2027,12,31))
        AccountingPeriod.objects.create(fiscal_year=year,period_number=1,name="January",start_date=date(2027,1,1),end_date=date(2027,1,31))
        run=generate_payroll_run(self.company,2027,1,date(2027,1,31),self.owner)
        approve_payroll_run(run.pk,self.company,self.owner)
        entry=post_payroll_run(run.pk,self.company,self.owner)
        self.assertEqual(entry.status,JournalEntry.Status.POSTED)
        self.assertEqual(sum((x.base_debit for x in entry.lines.all()),Decimal("0")),Decimal("2650.0000"))
        self.assertEqual(sum((x.base_credit for x in entry.lines.all()),Decimal("0")),Decimal("2650.0000"))
        cash_gl=Account.objects.create(company=self.company,code="1000",name="Main cash",account_type="asset")
        treasury=TreasuryAccount.objects.create(company=self.company,name="Main cash",kind=TreasuryAccount.Kind.CASH,gl_account=cash_gl,currency=eur)
        line=run.lines.get(employee=self.employee)
        movement=pay_payroll_line(line.pk,self.company,treasury,Decimal("1000.0000"),self.owner)
        self.assertEqual(movement.status,CashTransaction.Status.POSTED)
        line.refresh_from_db()
        self.assertEqual(line.paid_amount,Decimal("1000.0000"))
        self.assertEqual(line.outstanding,Decimal("1550.0000"))
        self.assertEqual(line.payments.count(),1)
        payment = line.payments.get()
        stale_payment = PayrollPayment.objects.get(pk=payment.pk)
        stale_payment.amount = Decimal("999.0000")
        with self.assertRaises(ValidationError):
            stale_payment.save()
        with self.assertRaises(ValidationError):
            stale_payment.delete()
        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("1000.0000"))
        self.assertEqual(CashTransaction.objects.filter(pk=payment.cash_transaction_id, status=CashTransaction.Status.POSTED).count(), 1)
        unrelated = Account.objects.create(company=self.company,code="2120",name="Other liability",account_type="liability")
        from treasury.services import post_cash_transaction
        invalid_movement = CashTransaction.objects.create(company=self.company,treasury_account=treasury,counterpart_account=unrelated,transaction_date=run.payment_date,direction=CashTransaction.Direction.PAYMENT,amount=Decimal("50.0000"),description="Invalid counterpart regression fixture",created_by=self.owner)
        post_cash_transaction(invalid_movement.pk,self.owner)
        with self.assertRaises(ValidationError):
            PayrollPayment.objects.create(line=line,treasury_account=treasury,cash_transaction=invalid_movement,amount=Decimal("50.0000"),created_by=self.owner)

    def test_viewer_can_read_payroll_but_cannot_change_or_pay_it(self):
        viewer = get_user_model().objects.create_user(
            username="payroll_viewer", password="Strong-test-pass-928!"
        )
        CompanyMembership.objects.create(
            company=self.company, user=viewer, role=CompanyMembership.VIEWER
        )
        run = generate_payroll_run(
            self.company, 2027, 4, date(2027, 4, 30), self.owner
        )
        line = run.lines.get(employee=self.employee)
        self.client.force_login(viewer)

        self.assertEqual(
            self.client.get(reverse("payroll:home", args=[self.company.pk])).status_code,
            200,
        )
        detail = self.client.get(
            reverse("payroll:run_detail", args=[self.company.pk, run.pk])
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Payroll Employee")
        self.assertEqual(
            self.client.get(
                reverse("payroll:export", args=[self.company.pk, "excel"])
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                reverse("payroll:export", args=[self.company.pk, "word"])
            ).status_code,
            200,
        )

        denied_posts = [
            ("payroll:run_create", [self.company.pk]),
            ("payroll:run_approve", [self.company.pk, run.pk]),
            ("payroll:run_post", [self.company.pk, run.pk]),
            ("payroll:line_pay", [self.company.pk, line.pk]),
            ("payroll:employee_salary_setup", [self.company.pk, self.employee.pk]),
            ("payroll:accounting_setup", [self.company.pk]),
        ]
        for route, args in denied_posts:
            with self.subTest(route=route):
                response = self.client.post(reverse(route, args=args), {})
                self.assertEqual(response.status_code, 403)

        run.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(run.status, PayrollRun.Status.DRAFT)
        self.assertIsNone(run.journal_entry_id)
        self.assertEqual(line.payments.count(), 0)
        self.assertEqual(line.paid_amount, Decimal("0.0000"))
