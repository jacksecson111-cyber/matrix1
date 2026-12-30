from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Q, Sum
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date

from core.models import Company, CompanyMembership, Branch
from accounting.models import Account
from currencies.models import Currency, CompanyCurrency
from parties.models import Party
from .models import TreasuryAccount, CashTransaction, TreasuryTransfer
from .services import post_cash_transaction, post_treasury_transfer


EDITOR_ROLES = {CompanyMembership.OWNER, CompanyMembership.ADMIN, CompanyMembership.ACCOUNTANT}


def _scope(request, company_id):
    company = get_object_or_404(Company, pk=company_id, is_active=True)
    if request.user.is_superuser:
        return company, None
    membership = CompanyMembership.objects.filter(company=company, user=request.user, is_active=True).first()
    if membership is None:
        raise Http404
    return company, membership


def _can_edit(request, membership):
    return request.user.is_superuser or (membership is not None and membership.role in EDITOR_ROLES)


@login_required
def treasury_home(request, company_id):
    company, membership = _scope(request, company_id)
    accounts = TreasuryAccount.objects.filter(company=company).select_related("gl_account", "currency", "branch").annotate(
        ledger_debit=Sum("gl_account__journal_lines__base_debit", filter=Q(
            gl_account__journal_lines__entry__company=company,
            gl_account__journal_lines__entry__status="posted",
        )),
        ledger_credit=Sum("gl_account__journal_lines__base_credit", filter=Q(
            gl_account__journal_lines__entry__company=company,
            gl_account__journal_lines__entry__status="posted",
        )),
    )
    for treasury_account in accounts:
        treasury_account.base_balance = (treasury_account.ledger_debit or Decimal("0")) - (treasury_account.ledger_credit or Decimal("0"))
    transactions = CashTransaction.objects.filter(company=company).select_related(
        "treasury_account", "treasury_account__currency", "counterpart_account", "party", "created_by"
    )[:100]
    transfers = TreasuryTransfer.objects.filter(company=company).select_related(
        "source_account", "source_account__currency", "destination_account", "journal_entry"
    )[:100]
    return render(request, "treasury/home.html", {
        "company": company, "accounts": accounts, "transactions": transactions,
        "transfers": transfers, "can_edit": _can_edit(request, membership),
    })


@login_required
def treasury_account_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    gl_accounts = Account.objects.filter(
        company=company, account_type="asset", is_active=True, is_group=False, allow_entries=True
    ).order_by("code")
    currencies = Currency.objects.filter(is_active=True).filter(
        models_q_company_currency(company)
    ).order_by("code")
    branches = Branch.objects.filter(company=company, is_active=True).order_by("code")
    if request.method == "POST":
        try:
            account = TreasuryAccount(
                company=company,
                name=request.POST.get("name", "").strip(),
                kind=request.POST.get("kind", ""),
                gl_account=get_object_or_404(gl_accounts, pk=request.POST.get("gl_account")),
                currency=get_object_or_404(currencies, pk=request.POST.get("currency")),
                branch=branches.filter(pk=request.POST.get("branch")).first() if request.POST.get("branch") else None,
                bank_name=request.POST.get("bank_name", "").strip(),
                account_reference=request.POST.get("account_reference", "").strip(),
            )
            account.save()
            messages.success(request, "تم إنشاء حساب الصندوق أو البنك.")
            return redirect("treasury:home", company_id=company.pk)
        except (ValidationError, ValueError, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "treasury/account_form.html", {
        "company": company, "gl_accounts": gl_accounts, "currencies": currencies,
        "branches": branches, "can_edit": True,
    })


def models_q_company_currency(company):
    from django.db.models import Q
    return Q(code=company.base_currency) | Q(company_settings__company=company, company_settings__is_enabled=True)


@login_required
def transaction_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    treasury_accounts = TreasuryAccount.objects.filter(company=company, is_active=True).select_related("currency")
    counterpart_accounts = Account.objects.filter(company=company, is_active=True, is_group=False, allow_entries=True).order_by("code")
    parties = Party.objects.filter(company=company, is_active=True).order_by("name")
    if request.method == "POST":
        try:
            treasury_account = get_object_or_404(treasury_accounts, pk=request.POST.get("treasury_account"))
            counterpart = get_object_or_404(counterpart_accounts, pk=request.POST.get("counterpart_account"))
            party_id = request.POST.get("party", "").strip()
            amount = Decimal(request.POST.get("amount", "0"))
            movement_date = parse_date(request.POST.get("transaction_date", ""))
            if not movement_date:
                raise ValidationError("أدخل تاريخاً صحيحاً للحركة.")
            movement = CashTransaction(
                company=company,
                treasury_account=treasury_account,
                counterpart_account=counterpart,
                party=parties.filter(pk=party_id).first() if party_id else None,
                transaction_date=movement_date,
                direction=request.POST.get("direction", ""),
                amount=amount,
                reference=request.POST.get("reference", "").strip(),
                description=request.POST.get("description", "").strip(),
                created_by=request.user,
            )
            movement.save()
            messages.success(request, "حُفظت الحركة كمسودة. لن تؤثر على الحسابات حتى ترحيلها.")
            return redirect("treasury:home", company_id=company.pk)
        except (ValidationError, ValueError, InvalidOperation, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "treasury/transaction_form.html", {
        "company": company, "treasury_accounts": treasury_accounts,
        "counterpart_accounts": counterpart_accounts, "parties": parties,
        "today": date.today().isoformat(),
    })


@login_required
def transaction_post(request, company_id, transaction_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية الترحيل غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    movement = get_object_or_404(CashTransaction, pk=transaction_id, company=company)
    try:
        post_cash_transaction(movement.pk, request.user)
        messages.success(request, "تم ترحيل حركة الخزينة إلى دفتر اليومية.")
    except (ValidationError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("treasury:home", company_id=company.pk)


@login_required
def transaction_export(request, company_id, file_type):
    company, membership = _scope(request, company_id)
    rows = CashTransaction.objects.filter(company=company).select_related(
        "treasury_account", "treasury_account__currency", "counterpart_account", "party"
    ).order_by("-transaction_date", "-id")
    transfers = TreasuryTransfer.objects.filter(company=company).select_related("source_account", "source_account__currency", "destination_account").order_by("-transfer_date", "-id")
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "حركات الخزينة"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["FINORA — حركات الصناديق والبنوك"])
        sheet.append(["الشركة", company.name])
        sheet.append(["التاريخ", "النوع", "حساب الخزينة", "الحساب المقابل", "الطرف", "المبلغ", "العملة", "المرجع", "البيان", "الحالة"])
        for row in rows:
            sheet.append([row.transaction_date.isoformat(), row.get_direction_display(), row.treasury_account.name, str(row.counterpart_account), row.party.name if row.party_id else "", row.amount, row.treasury_account.currency.code, row.reference, row.description, row.get_status_display()])
        transfer_sheet = workbook.create_sheet("التحويلات الداخلية")
        transfer_sheet.sheet_view.rightToLeft = True
        transfer_sheet.append(["التاريخ", "من حساب", "إلى حساب", "المبلغ", "العملة", "المرجع", "البيان", "الحالة"])
        for transfer in transfers:
            transfer_sheet.append([transfer.transfer_date.isoformat(), transfer.source_account.name, transfer.destination_account.name, transfer.amount, transfer.source_account.currency.code, transfer.reference, transfer.description, transfer.get_status_display()])
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-treasury-{company.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — حركات الصناديق والبنوك", 0)
        document.add_paragraph(f"الشركة: {company.name}")
        table = document.add_table(rows=1, cols=8)
        for cell, label in zip(table.rows[0].cells, ["التاريخ", "النوع", "الخزينة", "الحساب المقابل", "الطرف", "المبلغ", "العملة", "الحالة"]):
            cell.text = label
        for row in rows:
            cells = table.add_row().cells
            values = [row.transaction_date.isoformat(), row.get_direction_display(), row.treasury_account.name, str(row.counterpart_account), row.party.name if row.party_id else "", str(row.amount), row.treasury_account.currency.code, row.get_status_display()]
            for cell, value in zip(cells, values):
                cell.text = value
        document.add_heading("التحويلات الداخلية", level=1)
        transfer_table = document.add_table(rows=1, cols=7)
        for cell, label in zip(transfer_table.rows[0].cells, ["التاريخ", "من حساب", "إلى حساب", "المبلغ", "العملة", "المرجع", "الحالة"]):
            cell.text = label
        for transfer in transfers:
            cells = transfer_table.add_row().cells
            values = [transfer.transfer_date.isoformat(), transfer.source_account.name, transfer.destination_account.name, str(transfer.amount), transfer.source_account.currency.code, transfer.reference, transfer.get_status_display()]
            for cell, value in zip(cells, values):
                cell.text = value
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-treasury-{company.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)


@login_required
def transfer_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    accounts = TreasuryAccount.objects.filter(company=company, is_active=True).select_related("currency")
    if request.method == "POST":
        try:
            source = get_object_or_404(accounts, pk=request.POST.get("source_account"))
            destination = get_object_or_404(accounts, pk=request.POST.get("destination_account"))
            transfer_date = parse_date(request.POST.get("transfer_date", ""))
            if not transfer_date:
                raise ValidationError("أدخل تاريخاً صحيحاً للتحويل.")
            transfer = TreasuryTransfer(
                company=company, source_account=source, destination_account=destination,
                transfer_date=transfer_date, amount=Decimal(request.POST.get("amount", "0")),
                reference=request.POST.get("reference", "").strip(),
                description=request.POST.get("description", "").strip(),
                created_by=request.user,
            )
            transfer.save()
            messages.success(request, "تم حفظ التحويل كمسودة. لن تتغير الأرصدة حتى ترحيله.")
            return redirect("treasury:home", company_id=company.pk)
        except (ValidationError, ValueError, InvalidOperation, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "treasury/transfer_form.html", {
        "company": company, "accounts": accounts, "today": date.today().isoformat(),
    })


@login_required
def transfer_post(request, company_id, transfer_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية الترحيل غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    transfer = get_object_or_404(TreasuryTransfer, pk=transfer_id, company=company)
    try:
        post_treasury_transfer(transfer.pk, request.user)
        messages.success(request, "تم ترحيل التحويل الداخلي إلى دفتر اليومية.")
    except (ValidationError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("treasury:home", company_id=company.pk)
