from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date

from core.models import Company, CompanyMembership, Branch
from core.utils import company_today
from accounting.models import Account
from audit.models import AuditLog
from currencies.models import Currency, CompanyCurrency
from parties.models import Party
from .models import TreasuryAccount, CashTransaction, TreasuryTransfer, TreasuryAccountingProfile, BankStatement, BankStatementLine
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
def treasury_fx_settings(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية تعديل إعدادات الخزينة غير متاحة.")
    gain_accounts = Account.objects.filter(company=company, account_type="revenue", is_active=True, is_group=False, allow_entries=True).order_by("code")
    loss_accounts = Account.objects.filter(company=company, account_type="expense", is_active=True, is_group=False, allow_entries=True).order_by("code")
    profile = TreasuryAccountingProfile.objects.filter(company=company).first()
    if request.method == "POST":
        try:
            gain = get_object_or_404(gain_accounts, pk=request.POST.get("fx_gain_account"))
            loss = get_object_or_404(loss_accounts, pk=request.POST.get("fx_loss_account"))
            reason = request.POST.get("reason", "").strip()
            if not reason:
                raise ValidationError("سبب تعديل إعدادات فروق الصرف مطلوب.")
            before = {
                "fx_gain_account": profile.fx_gain_account_id if profile else None,
                "fx_loss_account": profile.fx_loss_account_id if profile else None,
            }
            with transaction.atomic():
                if profile is None:
                    profile = TreasuryAccountingProfile(company=company, fx_gain_account=gain, fx_loss_account=loss)
                else:
                    profile.fx_gain_account = gain
                    profile.fx_loss_account = loss
                profile.save()
                AuditLog.objects.create(
                    company=company, user=request.user,
                    action=AuditLog.Action.UPDATE if before["fx_gain_account"] else AuditLog.Action.CREATE,
                    entity_type="TreasuryAccountingProfile", object_id=str(profile.pk),
                    object_label=f"إعدادات فروق الصرف — {company.name}",
                    changes={"before": before, "after": {"fx_gain_account": gain.pk, "fx_loss_account": loss.pk}},
                    reason=reason,
                )
            messages.success(request, "تم حفظ حسابات فروق صرف الخزينة وتسجيل التعديل في سجل التدقيق.")
            return redirect("treasury:home", company_id=company.pk)
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "treasury/fx_settings.html", {
        "company": company, "profile": profile, "gain_accounts": gain_accounts,
        "loss_accounts": loss_accounts,
    })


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
        currency_debit=Sum("gl_account__journal_lines__debit", filter=Q(
            gl_account__journal_lines__currency_id=F("currency_id"),
            gl_account__journal_lines__entry__company=company,
            gl_account__journal_lines__entry__status="posted",
        )),
        currency_credit=Sum("gl_account__journal_lines__credit", filter=Q(
            gl_account__journal_lines__currency_id=F("currency_id"),
            gl_account__journal_lines__entry__company=company,
            gl_account__journal_lines__entry__status="posted",
        )),
    )
    for treasury_account in accounts:
        treasury_account.base_balance = (treasury_account.ledger_debit or Decimal("0")) - (treasury_account.ledger_credit or Decimal("0"))
        treasury_account.currency_balance = (treasury_account.currency_debit or Decimal("0")) - (treasury_account.currency_credit or Decimal("0"))
    transactions = CashTransaction.objects.filter(company=company).select_related(
        "treasury_account", "treasury_account__currency", "counterpart_account", "party", "created_by"
    )[:100]
    transfers = TreasuryTransfer.objects.filter(company=company).select_related(
        "source_account", "source_account__currency", "destination_account", "destination_account__currency", "journal_entry"
    )[:100]
    return render(request, "treasury/home.html", {
        "company": company, "accounts": accounts, "transactions": transactions,
        "transfers": transfers, "statements": BankStatement.objects.filter(company=company).select_related("treasury_account", "currency")[:50], "can_edit": _can_edit(request, membership),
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
        "today": company_today(company).isoformat(),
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
    transfers = TreasuryTransfer.objects.filter(company=company).select_related("source_account", "source_account__currency", "destination_account", "destination_account__currency").order_by("-transfer_date", "-id")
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
        transfer_sheet.append(["التاريخ", "من حساب", "إلى حساب", "مبلغ المصدر", "عملة المصدر", "مبلغ الوجهة", "عملة الوجهة", "سعر المصدر", "سعر الوجهة", "المرجع", "البيان", "الحالة"])
        for transfer in transfers:
            transfer_sheet.append([transfer.transfer_date.isoformat(), transfer.source_account.name, transfer.destination_account.name, transfer.amount, transfer.source_account.currency.code, transfer.destination_amount, transfer.destination_account.currency.code, transfer.source_exchange_rate, transfer.destination_exchange_rate, transfer.reference, transfer.description, transfer.get_status_display()])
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
        transfer_table = document.add_table(rows=1, cols=10)
        for cell, label in zip(transfer_table.rows[0].cells, ["التاريخ", "من حساب", "إلى حساب", "مبلغ المصدر", "عملة المصدر", "مبلغ الوجهة", "عملة الوجهة", "سعر المصدر", "سعر الوجهة", "الحالة"]):
            cell.text = label
        for transfer in transfers:
            cells = transfer_table.add_row().cells
            values = [transfer.transfer_date.isoformat(), transfer.source_account.name, transfer.destination_account.name, str(transfer.amount), transfer.source_account.currency.code, str(transfer.destination_amount or ""), transfer.destination_account.currency.code, str(transfer.source_exchange_rate or ""), str(transfer.destination_exchange_rate or ""), transfer.get_status_display()]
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
        "company": company, "accounts": accounts, "today": company_today(company).isoformat(),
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



@login_required
@transaction.atomic
def statement_create(request, company_id):
    import csv
    from io import StringIO
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    accounts = TreasuryAccount.objects.filter(company=company, is_active=True).select_related("currency")
    if request.method == "POST":
        try:
            account = get_object_or_404(accounts, pk=request.POST.get("treasury_account"))
            start = parse_date(request.POST.get("period_start", ""))
            end = parse_date(request.POST.get("period_end", ""))
            if not start or not end:
                raise ValidationError("أدخل تاريخ بداية ونهاية صحيحين.")
            statement = BankStatement(
                company=company, treasury_account=account, currency=account.currency,
                reference=request.POST.get("reference", "").strip(),
                period_start=start, period_end=end,
                opening_balance=Decimal(request.POST.get("opening_balance", "0")),
                closing_balance=Decimal(request.POST.get("closing_balance", "0")),
                created_by=request.user,
            )
            statement.save()
            upload = request.FILES.get("statement_file")
            if upload:
                filename = upload.name.lower()
                if filename.endswith(".csv"):
                    csv_text = upload.read().decode("utf-8-sig")
                    rows = list(csv.DictReader(StringIO(csv_text)))
                elif filename.endswith(".xlsx"):
                    from openpyxl import load_workbook
                    workbook = load_workbook(upload, read_only=True, data_only=True)
                    sheet = workbook.active
                    values = list(sheet.iter_rows(values_only=True))
                    if not values:
                        raise ValidationError("ملف الكشف فارغ.")
                    headers = [str(x or "").strip().lower() for x in values[0]]
                    rows = [dict(zip(headers, row)) for row in values[1:]]
                else:
                    raise ValidationError("صيغة الملف المدعومة CSV أو XLSX فقط.")
                for row in rows:
                    normalized = {str(k).strip().lower(): value for k, value in row.items()}
                    line_date = parse_date(str(normalized.get("date") or normalized.get("line_date") or normalized.get("التاريخ") or "")[:10])
                    amount = Decimal(str(normalized.get("amount") or normalized.get("المبلغ") or "0"))
                    if not line_date:
                        raise ValidationError("كل سطر في الملف يحتاج تاريخاً بصيغة YYYY-MM-DD.")
                    BankStatementLine.objects.create(
                        statement=statement, line_date=line_date,
                        value_date=parse_date(str(normalized.get("value_date") or "")[:10]) if normalized.get("value_date") else None,
                        external_reference=str(normalized.get("reference") or normalized.get("external_reference") or normalized.get("المرجع") or "")[:100],
                        description=str(normalized.get("description") or normalized.get("البيان") or "")[:255],
                        amount=amount,
                        running_balance=Decimal(str(normalized.get("running_balance"))) if normalized.get("running_balance") not in (None, "") else None,
                    )
            messages.success(request, "تم إنشاء كشف المطابقة. راجع السطور ثم طابقها قبل الإكمال.")
            return redirect("treasury:statement_detail", company_id=company.pk, statement_id=statement.pk)
        except (ValidationError, ValueError, InvalidOperation, IntegrityError, KeyError) as exc:
            # Leave the atomic block before rendering any database-backed template context.
            transaction.set_rollback(True)
            messages.error(request, str(exc))
            return redirect("treasury:statement_create", company_id=company.pk)
    return render(request, "treasury/statement_form.html", {
        "company": company, "accounts": accounts, "today": company_today(company).isoformat(),
    })


@login_required
def statement_detail(request, company_id, statement_id):
    company, membership = _scope(request, company_id)
    statement = get_object_or_404(
        BankStatement.objects.select_related("treasury_account", "currency"),
        pk=statement_id, company=company,
    )
    lines = statement.lines.select_related("matched_transaction", "matched_transfer", "matched_by")
    candidates = []
    for line in lines.filter(status=BankStatementLine.Status.UNMATCHED):
        sign = 1 if line.amount > 0 else -1
        cash = CashTransaction.objects.filter(
            company=company, treasury_account=statement.treasury_account,
            status=CashTransaction.Status.POSTED,
            transaction_date__range=(statement.period_start, statement.period_end),
            amount=abs(line.amount),
        ).select_related("counterpart_account", "party")
        cash = [x for x in cash if (1 if x.direction == CashTransaction.Direction.RECEIPT else -1) == sign and not hasattr(x, "statement_match")]
        transfers = TreasuryTransfer.objects.filter(
            company=company, status=TreasuryTransfer.Status.POSTED,
            transfer_date__range=(statement.period_start, statement.period_end),
            amount=abs(line.amount),
        ).filter(Q(source_account=statement.treasury_account) | Q(destination_account=statement.treasury_account))
        transfers = [x for x in transfers if (1 if x.destination_account_id == statement.treasury_account_id else -1) == sign and not x.statement_matches.filter(statement__treasury_account=statement.treasury_account).exists()]
        candidates.append({"line": line, "cash": cash, "transfers": transfers})
    from .reconciliation_services import reconciliation_differences
    differences = reconciliation_differences(statement)
    return render(request, "treasury/statement_detail.html", {
        "company": company, "statement": statement, "lines": lines,
        "candidate_groups": candidates, "differences": differences,
        "can_edit": _can_edit(request, membership),
    })


@login_required
def statement_match(request, company_id, statement_id, line_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية المطابقة غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    statement = get_object_or_404(BankStatement, pk=statement_id, company=company)
    line = get_object_or_404(BankStatementLine, pk=line_id, statement=statement)
    try:
        from .reconciliation_services import match_statement_line
        transaction_id = request.POST.get("transaction_id") or None
        transfer_id = request.POST.get("transfer_id") or None
        match_statement_line(line.pk, request.user, transaction_id=transaction_id, transfer_id=transfer_id)
        messages.success(request, "تمت مطابقة السطر.")
    except (ValidationError, ValueError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("treasury:statement_detail", company_id=company.pk, statement_id=statement.pk)


@login_required
def statement_ignore(request, company_id, statement_id, line_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية الاستبعاد غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    statement = get_object_or_404(BankStatement, pk=statement_id, company=company)
    line = get_object_or_404(BankStatementLine, pk=line_id, statement=statement)
    try:
        from .reconciliation_services import ignore_statement_line
        ignore_statement_line(line.pk, request.user, request.POST.get("reason", ""))
        messages.success(request, "تم استبعاد السطر مع حفظ السبب.")
    except (ValidationError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("treasury:statement_detail", company_id=company.pk, statement_id=statement.pk)


@login_required
def statement_restore_ignored(request, company_id, statement_id, line_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية إعادة السطر للمطابقة غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    statement = get_object_or_404(BankStatement, pk=statement_id, company=company)
    line = get_object_or_404(BankStatementLine, pk=line_id, statement=statement)
    try:
        from .reconciliation_services import restore_ignored_statement_line
        restore_ignored_statement_line(line.pk, request.user)
        messages.success(request, "أعيد السطر إلى قائمة المطابقة؛ يمكنك الآن ربطه بحركة خزينة.")
    except (ValidationError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("treasury:statement_detail", company_id=company.pk, statement_id=statement.pk)


@login_required
def statement_complete(request, company_id, statement_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية إكمال المطابقة غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    statement = get_object_or_404(BankStatement, pk=statement_id, company=company)
    try:
        from .reconciliation_services import complete_reconciliation
        complete_reconciliation(statement.pk, request.user)
        messages.success(request, "اكتملت مطابقة الكشف وتم قفله.")
    except (ValidationError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("treasury:statement_detail", company_id=company.pk, statement_id=statement.pk)


@login_required
def statement_export(request, company_id, statement_id, file_type):
    company, membership = _scope(request, company_id)
    statement = get_object_or_404(BankStatement, pk=statement_id, company=company)
    lines = statement.lines.select_related("matched_transaction", "matched_transfer").order_by("line_date", "id")
    headers = ["التاريخ", "تاريخ القيمة", "المرجع الخارجي", "البيان", "المبلغ", "الرصيد الجاري", "الحالة", "سبب الاستبعاد"]
    values = [[x.line_date.isoformat(), x.value_date.isoformat() if x.value_date else "", x.external_reference, x.description, x.amount, x.running_balance if x.running_balance is not None else "", x.get_status_display(), x.ignore_reason] for x in lines]
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "كشف البنك"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["FINORA — كشف المطابقة", statement.reference])
        sheet.append(["الشركة", company.name, "الحساب", statement.treasury_account.name, "العملة", statement.currency.code])
        sheet.append(["الفترة", statement.period_start.isoformat(), statement.period_end.isoformat()])
        sheet.append(["رصيد الافتتاح", statement.opening_balance, "رصيد الإقفال", statement.closing_balance])
        sheet.append(headers)
        for row in values:
            sheet.append(row)
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-statement-{statement.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — كشف مطابقة البنك أو الصندوق", 0)
        document.add_paragraph(f"الشركة: {company.name} | الحساب: {statement.treasury_account.name} | العملة: {statement.currency.code}")
        document.add_paragraph(f"المرجع: {statement.reference} | الفترة: {statement.period_start} — {statement.period_end}")
        document.add_paragraph(f"رصيد الافتتاح: {statement.opening_balance} | رصيد الإقفال: {statement.closing_balance}")
        table = document.add_table(rows=1, cols=len(headers))
        for cell, label in zip(table.rows[0].cells, headers):
            cell.text = label
        for row in values:
            cells = table.add_row().cells
            for cell, value in zip(cells, row):
                cell.text = str(value)
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-statement-{statement.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)
