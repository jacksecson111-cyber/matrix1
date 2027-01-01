from calendar import monthrange
from datetime import date
from decimal import Decimal
from io import BytesIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum, Q
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from core.models import Company, CompanyMembership
from core.utils import company_today
from currencies.models import Currency, CompanyCurrency, ExchangeRate
from accounting.models import Account, FiscalYear, AccountingPeriod, JournalEntry, JournalLine
from accounting.services import (add_journal_line, post_journal_entry, close_accounting_period, reopen_accounting_period, close_fiscal_year, reopen_fiscal_year)
from parties.models import Party
from audit.models import AuditLog


EDITOR_ROLES = {CompanyMembership.OWNER, CompanyMembership.ADMIN, CompanyMembership.ACCOUNTANT}


def _company_access(request, company_id):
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
def home(request):
    memberships = CompanyMembership.objects.filter(user=request.user, is_active=True).select_related("company")
    companies = Company.objects.filter(is_active=True) if request.user.is_superuser else Company.objects.filter(
        memberships__user=request.user, memberships__is_active=True, is_active=True
    ).distinct()
    return render(request, "dashboard/home.html", {"companies": companies, "membership_count": memberships.count()})


@login_required
def companies(request):
    queryset = Company.objects.filter(is_active=True)
    if not request.user.is_superuser:
        queryset = queryset.filter(memberships__user=request.user, memberships__is_active=True)
    return render(request, "dashboard/companies.html", {"companies": queryset.distinct()})


@login_required
def company_create(request):
    currencies = Currency.objects.filter(is_active=True).order_by("code")
    if request.method == "POST":
        code = request.POST.get("code", "").strip().upper()
        name = request.POST.get("name", "").strip()
        country = request.POST.get("country", "").strip().upper()
        base_currency = currencies.filter(code=request.POST.get("base_currency", "").strip().upper()).first()
        timezone_name = request.POST.get("timezone", "").strip()
        timezone_valid = False
        if timezone_name:
            try:
                ZoneInfo(timezone_name)
                timezone_valid = True
            except (ZoneInfoNotFoundError, ValueError):
                timezone_valid = False
        if not code or not name or len(country) != 2 or not country.isalpha() or not base_currency or not timezone_valid:
            messages.error(request, "تحقق من رمز الشركة والاسم والدولة والعملة والمنطقة الزمنية. استخدم رمز دولة من حرفين ومنطقة زمنية صحيحة مثل Europe/Rome.")
        else:
            try:
                with transaction.atomic():
                    company = Company.objects.create(
                        code=code, name=name, country=country,
                        base_currency=base_currency.code, timezone=timezone_name,
                        legal_name=request.POST.get("legal_name", "").strip(),
                        tax_number=request.POST.get("tax_number", "").strip(),
                    )
                    CompanyMembership.objects.create(company=company, user=request.user, role=CompanyMembership.OWNER)
                    CompanyCurrency.objects.create(company=company, currency=base_currency, is_enabled=True, is_default=True)
                    year_value = company_today(company).year
                    fiscal_year = FiscalYear.objects.create(
                        company=company, code=str(year_value), name=str(year_value),
                        start_date=date(year_value, 1, 1), end_date=date(year_value, 12, 31),
                    )
                    for month in range(1, 13):
                        last_day = monthrange(year_value, month)[1]
                        AccountingPeriod.objects.create(
                            fiscal_year=fiscal_year, period_number=month,
                            name=f"{year_value}-{month:02d}",
                            start_date=date(year_value, month, 1),
                            end_date=date(year_value, month, last_day),
                        )
                messages.success(request, "تم إنشاء الشركة ومساحة بياناتها المستقلة والسنة المالية الأولى.")
                return redirect("dashboard:company_overview", company_id=company.pk)
            except IntegrityError:
                messages.error(request, "رمز الشركة مستخدم مسبقاً. اختر رمزاً آخر.")
    return render(request, "dashboard/company_create.html", {"currencies": currencies})



@login_required
def company_currencies(request, company_id):
    company, membership = _company_access(request, company_id)
    can_edit = _can_edit(request, membership)
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("لا تملك صلاحية إدارة العملات.")
        action = request.POST.get("action")
        try:
            if action == "enable_currency":
                currency = get_object_or_404(Currency, pk=request.POST.get("currency"), is_active=True)
                setting, created = CompanyCurrency.objects.get_or_create(
                    company=company, currency=currency,
                    defaults={"is_enabled": True, "is_default": False},
                )
                was_enabled = setting.is_enabled
                if not created and not was_enabled:
                    setting.is_enabled = True
                    setting.save(update_fields=["is_enabled"])
                if created or not was_enabled:
                    AuditLog.objects.create(
                        company=company, user=request.user, action=AuditLog.Action.CREATE,
                        entity_type="CompanyCurrency", object_id=str(setting.pk),
                        object_label=f"تفعيل العملة {currency.code}",
                        changes={"currency": currency.code, "is_enabled": True},
                        reason="تفعيل عملة للشركة",
                    )
                messages.success(request, "تم تفعيل العملة للشركة.")
            elif action == "add_rate":
                source = get_object_or_404(Currency, pk=request.POST.get("from_currency"), is_active=True)
                target = get_object_or_404(Currency, pk=request.POST.get("to_currency"), is_active=True)
                rate_date = parse_date(request.POST.get("effective_date", ""))
                if not rate_date:
                    raise ValidationError("أدخل تاريخاً صحيحاً لسعر الصرف.")
                rate = ExchangeRate(
                    company=company, from_currency=source, to_currency=target,
                    rate=request.POST.get("rate", ""), effective_date=rate_date,
                    source="manual",
                )
                rate.full_clean()
                rate.save()
                AuditLog.objects.create(
                    company=company, user=request.user, action=AuditLog.Action.CREATE,
                    entity_type="ExchangeRate", object_id=str(rate.pk),
                    object_label=f"{source.code} إلى {target.code}",
                    changes={"rate": str(rate.rate), "effective_date": rate.effective_date.isoformat()},
                    reason="إضافة سعر صرف يدوي",
                )
                messages.success(request, "تمت إضافة سعر الصرف. تبقى الأسعار السابقة كما هي.")
            else:
                raise ValidationError("طلب غير معروف.")
        except (ValidationError, ValueError, IntegrityError) as exc:
            messages.error(request, str(exc))
        return redirect("dashboard:company_currencies", company_id=company.pk)

    enabled = CompanyCurrency.objects.filter(company=company).select_related("currency").order_by("currency__code")
    available = Currency.objects.filter(is_active=True).exclude(
        company_settings__company=company
    ).order_by("code")
    rates = ExchangeRate.objects.filter(company=company).select_related(
        "from_currency", "to_currency"
    ).order_by("-effective_date", "-id")
    return render(request, "dashboard/company_currencies.html", {
        "company": company, "can_edit": can_edit, "enabled_currencies": enabled,
        "available_currencies": available, "rates": rates,
    })

@login_required
def company_overview(request, company_id):
    company, membership = _company_access(request, company_id)
    context = {
        "company": company, "membership": membership, "can_edit": _can_edit(request, membership),
        "account_count": Account.objects.filter(company=company).count(),
        "party_count": Party.objects.filter(company=company).count(),
        "journal_count": JournalEntry.objects.filter(company=company).count(),
        "recent_audit": AuditLog.objects.filter(company=company).select_related("user")[:8] if (request.user.is_superuser or (membership is not None and membership.role in {CompanyMembership.OWNER, CompanyMembership.ADMIN, CompanyMembership.ACCOUNTANT})) else AuditLog.objects.none(),
        "fiscal_years": FiscalYear.objects.filter(company=company).prefetch_related("periods").order_by("-start_date"),
        "retained_earnings_accounts": Account.objects.filter(company=company, account_type="equity", is_group=False, allow_entries=True, is_active=True).order_by("code"),
    }
    return render(request, "dashboard/company.html", context)


@login_required
def accounts(request, company_id):
    company, membership = _company_access(request, company_id)
    can_edit = _can_edit(request, membership)
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("صلاحية العرض فقط.")
        code = request.POST.get("code", "").strip()
        name = request.POST.get("name", "").strip()
        kind = request.POST.get("account_type", "")
        is_group = request.POST.get("is_group") == "on"
        if not code or not name or kind not in dict(Account.TYPES):
            messages.error(request, "أدخل رمز الحساب واسمه ونوعه.")
        else:
            parent = None
            parent_id = request.POST.get("parent")
            if parent_id:
                parent = Account.objects.filter(company=company, pk=parent_id, is_group=True).first()
            account = Account(company=company, code=code, name=name, account_type=kind, parent=parent, is_group=is_group, allow_entries=not is_group)
            try:
                account.full_clean()
                account.save()
                messages.success(request, "تمت إضافة الحساب.")
                return redirect("dashboard:accounts", company_id=company.pk)
            except (ValidationError, IntegrityError) as exc:
                messages.error(request, str(exc))
    rows = Account.objects.filter(company=company).select_related("parent").order_by("code")
    return render(request, "dashboard/accounts.html", {"company": company, "accounts": rows, "groups": rows.filter(is_group=True), "types": Account.TYPES, "can_edit": can_edit})


@login_required
def parties(request, company_id):
    company, membership = _company_access(request, company_id)
    can_edit = _can_edit(request, membership)
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("صلاحية العرض فقط.")
        party = Party(
            company=company,
            code=request.POST.get("code", "").strip(),
            name=request.POST.get("name", "").strip(),
            kind=request.POST.get("kind", ""),
            phone=request.POST.get("phone", "").strip(),
            email=request.POST.get("email", "").strip(),
            tax_number=request.POST.get("tax_number", "").strip(),
        )
        try:
            party.full_clean()
            party.save()
            messages.success(request, "تمت إضافة العميل أو المورد.")
            return redirect("dashboard:parties", company_id=company.pk)
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, str(exc))
    rows = Party.objects.filter(company=company).order_by("name")
    return render(request, "dashboard/parties.html", {"company": company, "parties": rows, "kinds": Party.Kind.choices, "can_edit": can_edit})


@login_required
def journals(request, company_id):
    company, membership = _company_access(request, company_id)
    can_edit = _can_edit(request, membership)
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("صلاحية العرض فقط.")
        year = FiscalYear.objects.filter(company=company, pk=request.POST.get("fiscal_year"), status=FiscalYear.Status.OPEN).first()
        period = AccountingPeriod.objects.filter(fiscal_year=year, pk=request.POST.get("period"), status=AccountingPeriod.Status.OPEN).first() if year else None
        entry_date = parse_date(request.POST.get("entry_date", ""))
        if not year or not period or not entry_date:
            messages.error(request, "اختر سنة وفترة مفتوحتين وأدخل تاريخاً صحيحاً.")
        else:
            entry = JournalEntry(company=company, fiscal_year=year, period=period, entry_date=entry_date, reference=request.POST.get("reference", "").strip(), description=request.POST.get("description", "").strip())
            try:
                entry.full_clean()
                entry.save()
                return redirect("dashboard:journal_detail", company_id=company.pk, entry_id=entry.pk)
            except ValidationError as exc:
                messages.error(request, str(exc))
    entries = JournalEntry.objects.filter(company=company).select_related("fiscal_year", "period", "posted_by").order_by("-entry_date", "-id")
    years = FiscalYear.objects.filter(company=company, status=FiscalYear.Status.OPEN).prefetch_related("periods")
    periods = AccountingPeriod.objects.filter(fiscal_year__company=company, status=AccountingPeriod.Status.OPEN).select_related("fiscal_year").order_by("start_date")
    return render(request, "dashboard/journals.html", {"company": company, "entries": entries, "years": years, "periods": periods, "can_edit": can_edit})


@login_required
def journal_detail(request, company_id, entry_id):
    company, membership = _company_access(request, company_id)
    entry = get_object_or_404(JournalEntry.objects.select_related("fiscal_year", "period", "posted_by"), pk=entry_id, company=company)
    can_edit = _can_edit(request, membership) and entry.status == JournalEntry.Status.DRAFT
    lines = entry.lines.select_related("account", "currency").order_by("pk")
    base_currency = Currency.objects.filter(code=company.base_currency).first()
    if request.method == "POST" and request.POST.get("action") != "post":
        if not can_edit:
            return HttpResponseForbidden("القيد غير قابل للتعديل.")
        try:
            add_journal_line(
                entry_id=entry.pk, account_id=request.POST.get("account"),
                debit=request.POST.get("debit", "0"), credit=request.POST.get("credit", "0"),
                currency_id=request.POST.get("currency") or None,
                exchange_rate=request.POST.get("exchange_rate") or None,
                description=request.POST.get("line_description", "").strip(),
            )
            messages.success(request, "تمت إضافة سطر القيد.")
            return redirect("dashboard:journal_detail", company_id=company.pk, entry_id=entry.pk)
        except (ValidationError, ValueError) as exc:
            messages.error(request, str(exc))
    return render(request, "dashboard/journal_detail.html", {
        "company": company, "entry": entry, "lines": lines, "can_edit": can_edit,
        "accounts": Account.objects.filter(company=company, is_active=True, is_group=False, allow_entries=True).order_by("code"),
        "currencies": Currency.objects.filter(company_settings__company=company, company_settings__is_enabled=True, is_active=True).order_by("code"),
        "base_currency": base_currency,
    })


@login_required
def journal_post(request, company_id, entry_id):
    if request.method != "POST":
        raise Http404
    company, membership = _company_access(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("لا تملك صلاحية ترحيل القيود.")
    entry = get_object_or_404(JournalEntry, pk=entry_id, company=company)
    try:
        post_journal_entry(entry.pk, request.user)
        messages.success(request, "تم ترحيل القيد.")
    except ValidationError as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:journal_detail", company_id=company.pk, entry_id=entry.pk)




@login_required
def accounting_period_close(request, company_id, period_id):
    if request.method != "POST":
        raise Http404
    company, membership = _company_access(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("لا تملك صلاحية إقفال الفترات.")
    period = get_object_or_404(AccountingPeriod, pk=period_id, fiscal_year__company=company)
    try:
        close_accounting_period(period.pk, request.user)
        messages.success(request, "تم إقفال الفترة بنجاح.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:company_overview", company_id=company.pk)


@login_required
def accounting_period_reopen(request, company_id, period_id):
    if request.method != "POST":
        raise Http404
    company, membership = _company_access(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("لا تملك صلاحية إعادة فتح الفترات.")
    period = get_object_or_404(AccountingPeriod, pk=period_id, fiscal_year__company=company)
    try:
        reopen_accounting_period(period.pk, request.user)
        messages.success(request, "تمت إعادة فتح الفترة.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:company_overview", company_id=company.pk)


@login_required
def fiscal_year_close(request, company_id, year_id):
    if request.method != "POST":
        raise Http404
    company, membership = _company_access(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("لا تملك صلاحية إقفال السنوات المالية.")
    year = get_object_or_404(FiscalYear, pk=year_id, company=company)
    try:
        closed_year, closing_entry = close_fiscal_year(
            year.pk, request.POST.get("retained_earnings_account"), request.user,
        )
        if closing_entry:
            messages.success(request, f"أُقفلت السنة {closed_year.name} ورُحّلت نتيجتها بقيد رقم {closing_entry.entry_number}.")
        else:
            messages.success(request, f"أُقفلت السنة {closed_year.name}؛ لا توجد حركة إيرادات أو مصروفات تستلزم قيد إقفال.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:company_overview", company_id=company.pk)


@login_required
def fiscal_year_reopen(request, company_id, year_id):
    if request.method != "POST":
        raise Http404
    company, membership = _company_access(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("لا تملك صلاحية إعادة فتح السنوات المالية.")
    year = get_object_or_404(FiscalYear, pk=year_id, company=company)
    try:
        reopen_fiscal_year(year.pk, request.user)
        messages.success(request, "أُعيد فتح السنة المالية. تبقى فتراتها مغلقة؛ أعد فتح الفترات المطلوبة بالترتيب من الأخيرة إلى الأولى.")
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("dashboard:company_overview", company_id=company.pk)


def _trial_balance_data(company, start_date=None, end_date=None):
    accounts = Account.objects.filter(company=company, is_group=False).order_by("code")
    posted_lines = JournalLine.objects.filter(
        entry__company=company,
        entry__status=JournalEntry.Status.POSTED,
    )
    if end_date:
        posted_lines = posted_lines.filter(entry__entry_date__lte=end_date)
    opening_map = {}
    if start_date:
        opening_map = {
            item["account_id"]: item
            for item in posted_lines.filter(entry__entry_date__lt=start_date)
            .values("account_id")
            .annotate(debit=Sum("base_debit"), credit=Sum("base_credit"))
        }
        period_lines = posted_lines.filter(entry__entry_date__gte=start_date)
    else:
        period_lines = posted_lines
    movement_map = {
        item["account_id"]: item
        for item in period_lines.values("account_id")
        .annotate(debit=Sum("base_debit"), credit=Sum("base_credit"))
    }
    rows = []
    zero = Decimal("0")
    totals = {
        "opening_debit": zero, "opening_credit": zero,
        "period_debit": zero, "period_credit": zero,
        "closing_debit": zero, "closing_credit": zero,
    }
    for account in accounts:
        opening_data = opening_map.get(account.pk, {})
        movement_data = movement_map.get(account.pk, {})
        opening_net = (opening_data.get("debit") or zero) - (opening_data.get("credit") or zero)
        period_debit = movement_data.get("debit") or zero
        period_credit = movement_data.get("credit") or zero
        closing_net = opening_net + period_debit - period_credit
        if not (opening_net or period_debit or period_credit or closing_net):
            continue
        row = {
            "account": account,
            "opening_debit": max(opening_net, zero),
            "opening_credit": max(-opening_net, zero),
            "period_debit": period_debit,
            "period_credit": period_credit,
            "closing_debit": max(closing_net, zero),
            "closing_credit": max(-closing_net, zero),
        }
        rows.append(row)
        for key in totals:
            totals[key] += row[key]
    return rows, totals


@login_required
def trial_balance(request, company_id):
    company, membership = _company_access(request, company_id)
    start_raw = request.GET.get("from", "").strip()
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    start_date = parse_date(start_raw) if start_raw else None
    end_date = parse_date(end_raw)
    if (start_raw and not start_date) or not end_date or (start_date and start_date > end_date):
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    rows, totals = _trial_balance_data(company, start_date, end_date)
    return render(request, "dashboard/trial_balance.html", {
        "company": company, "rows": rows, "totals": totals,
        "from_date": start_raw, "to_date": end_raw,
    })


@login_required
def trial_balance_export_excel(request, company_id):
    company, _membership = _company_access(request, company_id)
    start_raw = request.GET.get("from", "").strip()
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    start_date = parse_date(start_raw) if start_raw else None
    end_date = parse_date(end_raw)
    if (start_raw and not start_date) or not end_date or (start_date and start_date > end_date):
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    rows, totals = _trial_balance_data(company, start_date, end_date)
    from openpyxl import Workbook
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "ميزان المراجعة"
    sheet.sheet_view.rightToLeft = True
    sheet.append(["FINORA — ميزان المراجعة"])
    sheet.append(["الشركة", company.name])
    sheet.append(["من", start_raw or "بداية السجلات"])
    sheet.append(["إلى", end_raw])
    sheet.append(["الحساب", "الاسم", "افتتاحي مدين", "افتتاحي دائن", "حركة مدينة", "حركة دائنة", "ختامي مدين", "ختامي دائن"])
    for row in rows:
        a = row["account"]
        sheet.append([a.code, a.name, row["opening_debit"], row["opening_credit"], row["period_debit"], row["period_credit"], row["closing_debit"], row["closing_credit"]])
    sheet.append(["", "الإجمالي", totals["opening_debit"], totals["opening_credit"], totals["period_debit"], totals["period_credit"], totals["closing_debit"], totals["closing_credit"]])
    for col, width in {"A":16,"B":32,"C":18,"D":18,"E":18,"F":18,"G":18,"H":18}.items():
        sheet.column_dimensions[col].width = width
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="FINORA-trial-balance-{company.pk}.xlsx"'
    return response


@login_required
def trial_balance_export_word(request, company_id):
    company, _membership = _company_access(request, company_id)
    start_raw = request.GET.get("from", "").strip()
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    start_date = parse_date(start_raw) if start_raw else None
    end_date = parse_date(end_raw)
    if (start_raw and not start_date) or not end_date or (start_date and start_date > end_date):
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    rows, totals = _trial_balance_data(company, start_date, end_date)
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    document = Document()
    document.add_heading("FINORA — ميزان المراجعة", 0)
    document.add_paragraph(f"الشركة: {company.name}")
    document.add_paragraph(f"الفترة: {start_raw or 'بداية السجلات'} — {end_raw}")
    table = document.add_table(rows=1, cols=8)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    headers = ["رمز الحساب", "اسم الحساب", "افتتاحي مدين", "افتتاحي دائن", "حركة مدينة", "حركة دائنة", "ختامي مدين", "ختامي دائن"]
    for cell, label in zip(table.rows[0].cells, headers):
        cell.text = label
    for row in rows:
        cells = table.add_row().cells
        a = row["account"]
        values = [a.code, a.name, str(row["opening_debit"]), str(row["opening_credit"]), str(row["period_debit"]), str(row["period_credit"]), str(row["closing_debit"]), str(row["closing_credit"])]
        for cell, value in zip(cells, values):
            cell.text = value
    cells = table.add_row().cells
    for cell, value in zip(cells, ["", "الإجمالي", str(totals["opening_debit"]), str(totals["opening_credit"]), str(totals["period_debit"]), str(totals["period_credit"]), str(totals["closing_debit"]), str(totals["closing_credit"])]):
        cell.text = value
    output = BytesIO()
    document.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response["Content-Disposition"] = f'attachment; filename="FINORA-trial-balance-{company.pk}.docx"'
    return response


def _account_ledger_data(company, account, start_date=None, end_date=None):
    lines = JournalLine.objects.filter(
        entry__company=company,
        entry__status=JournalEntry.Status.POSTED,
        account=account,
    ).select_related("entry", "party", "currency").order_by(
        "entry__entry_date", "entry__entry_number", "pk"
    )
    if end_date:
        lines = lines.filter(entry__entry_date__lte=end_date)
    opening = Decimal("0")
    if start_date:
        opening_totals = lines.filter(
            entry__entry_date__lt=start_date
        ).aggregate(debit=Sum("base_debit"), credit=Sum("base_credit"))
        opening = (opening_totals["debit"] or Decimal("0")) - (opening_totals["credit"] or Decimal("0"))
        lines = lines.filter(entry__entry_date__gte=start_date)
    balance = opening
    rows = []
    for line in lines:
        movement = line.base_debit - line.base_credit
        balance += movement
        rows.append({
            "date": line.entry.entry_date,
            "entry_number": line.entry.entry_number,
            "reference": line.entry.reference,
            "description": line.description or line.entry.description,
            "party": line.party.name if line.party_id else "",
            "debit": line.base_debit,
            "credit": line.base_credit,
            "movement": movement,
            "balance": balance,
        })
    return opening, rows, balance


@login_required
def general_ledger(request, company_id):
    company, membership = _company_access(request, company_id)
    accounts = Account.objects.filter(company=company, is_active=True, is_group=False).order_by("code")
    account_id = request.GET.get("account", "").strip()
    account = None
    opening = closing = Decimal("0")
    rows = []
    start_raw = request.GET.get("from", "").strip()
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    start_date = parse_date(start_raw) if start_raw else None
    end_date = parse_date(end_raw)
    if (start_raw and not start_date) or not end_date or (start_date and start_date > end_date):
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    if account_id:
        account = get_object_or_404(accounts, pk=account_id)
        opening, rows, closing = _account_ledger_data(company, account, start_date, end_date)
    return render(request, "dashboard/general_ledger.html", {
        "company": company, "accounts": accounts, "selected_account": account,
        "opening": opening, "rows": rows, "closing": closing,
        "from_date": start_raw, "to_date": end_raw,
    })


@login_required
def general_ledger_export(request, company_id, file_type):
    company, _membership = _company_access(request, company_id)
    account = get_object_or_404(
        Account, pk=request.GET.get("account"), company=company,
        is_active=True, is_group=False,
    )
    start_raw = request.GET.get("from", "").strip()
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    start_date = parse_date(start_raw) if start_raw else None
    end_date = parse_date(end_raw)
    if (start_raw and not start_date) or not end_date or (start_date and start_date > end_date):
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    opening, rows, closing = _account_ledger_data(company, account, start_date, end_date)
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "دفتر الأستاذ"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["FINORA — دفتر الأستاذ"])
        sheet.append(["الشركة", company.name])
        sheet.append(["الحساب", str(account)])
        sheet.append(["من", start_raw or "بداية السجلات"])
        sheet.append(["إلى", end_raw])
        sheet.append(["الرصيد الافتتاحي", opening])
        sheet.append(["التاريخ", "رقم القيد", "المرجع", "البيان", "الطرف", "مدين أساسي", "دائن أساسي", "الحركة", "الرصيد"])
        for row in rows:
            sheet.append([row["date"].isoformat(), row["entry_number"], row["reference"], row["description"], row["party"], row["debit"], row["credit"], row["movement"], row["balance"]])
        sheet.append(["", "", "", "", "", "", "", "الرصيد الختامي", closing])
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-ledger-{account.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        from docx.enum.table import WD_TABLE_ALIGNMENT
        document = Document()
        document.add_heading("FINORA — دفتر الأستاذ", 0)
        document.add_paragraph(f"الشركة: {company.name}")
        document.add_paragraph(f"الحساب: {account}")
        document.add_paragraph(f"الرصيد الافتتاحي: {opening} {company.base_currency}")
        table = document.add_table(rows=1, cols=8)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for cell, label in zip(table.rows[0].cells, ["التاريخ", "القيد", "المرجع", "البيان", "الطرف", "مدين", "دائن", "الرصيد"]):
            cell.text = label
        for row in rows:
            cells = table.add_row().cells
            values = [row["date"].isoformat(), str(row["entry_number"] or ""), row["reference"], row["description"], row["party"], str(row["debit"]), str(row["credit"]), str(row["balance"])]
            for cell, value in zip(cells, values):
                cell.text = value
        document.add_paragraph(f"الرصيد الختامي: {closing} {company.base_currency}")
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-ledger-{account.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)


def _income_statement_data(company, start_date, end_date):
    grouped = JournalLine.objects.filter(
        entry__company=company,
        entry__status=JournalEntry.Status.POSTED,
        entry__entry_date__gte=start_date,
        entry__entry_date__lte=end_date,
        account__account_type__in=["revenue", "expense"],
        account__is_group=False,
    ).exclude(entry__reference__startswith="FINORA-YEAR-CLOSE:").values("account_id", "account__code", "account__name", "account__account_type").annotate(
        debit=Sum("base_debit"), credit=Sum("base_credit")
    ).order_by("account__code")
    revenues, expenses = [], []
    total_revenue = Decimal("0")
    total_expenses = Decimal("0")
    for item in grouped:
        debit = item["debit"] or Decimal("0")
        credit = item["credit"] or Decimal("0")
        if item["account__account_type"] == "revenue":
            amount = credit - debit
            revenues.append({"code": item["account__code"], "name": item["account__name"], "amount": amount})
            total_revenue += amount
        else:
            amount = debit - credit
            expenses.append({"code": item["account__code"], "name": item["account__name"], "amount": amount})
            total_expenses += amount
    return revenues, expenses, total_revenue, total_expenses, total_revenue - total_expenses


@login_required
def income_statement(request, company_id):
    company, membership = _company_access(request, company_id)
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    end_date = parse_date(end_raw)
    start_raw = request.GET.get("from", "").strip()
    if not end_date:
        return HttpResponse("تاريخ النهاية غير صالح.", status=400)
    if start_raw:
        start_date = parse_date(start_raw)
        if not start_date:
            return HttpResponse("تاريخ البداية غير صالح.", status=400)
    else:
        fiscal_year = FiscalYear.objects.filter(
            company=company, start_date__lte=end_date, end_date__gte=end_date
        ).first()
        start_date = fiscal_year.start_date if fiscal_year else date(end_date.year, 1, 1)
        start_raw = start_date.isoformat()
    if start_date > end_date:
        return HttpResponse("تاريخ البداية يجب ألا يتجاوز تاريخ النهاية.", status=400)
    revenues, expenses, total_revenue, total_expenses, net_profit = _income_statement_data(company, start_date, end_date)
    return render(request, "dashboard/income_statement.html", {
        "company": company, "revenues": revenues, "expenses": expenses,
        "total_revenue": total_revenue, "total_expenses": total_expenses,
        "net_profit": net_profit, "from_date": start_raw, "to_date": end_raw,
    })


@login_required
def income_statement_export(request, company_id, file_type):
    company, membership = _company_access(request, company_id)
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    end_date = parse_date(end_raw)
    start_raw = request.GET.get("from", "").strip()
    if not end_date:
        return HttpResponse("تاريخ النهاية غير صالح.", status=400)
    if start_raw:
        start_date = parse_date(start_raw)
        if not start_date:
            return HttpResponse("تاريخ البداية غير صالح.", status=400)
    else:
        fiscal_year = FiscalYear.objects.filter(company=company, start_date__lte=end_date, end_date__gte=end_date).first()
        start_date = fiscal_year.start_date if fiscal_year else date(end_date.year, 1, 1)
        start_raw = start_date.isoformat()
    if start_date > end_date:
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    revenues, expenses, total_revenue, total_expenses, net_profit = _income_statement_data(company, start_date, end_date)
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "الأرباح والخسائر"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["FINORA — قائمة الأرباح والخسائر"])
        sheet.append(["الشركة", company.name])
        sheet.append(["الفترة", start_raw, end_raw])
        sheet.append(["الإيرادات"])
        sheet.append(["رمز الحساب", "اسم الحساب", "المبلغ"])
        for row in revenues:
            sheet.append([row["code"], row["name"], row["amount"]])
        sheet.append(["", "إجمالي الإيرادات", total_revenue])
        sheet.append([])
        sheet.append(["المصروفات"])
        sheet.append(["رمز الحساب", "اسم الحساب", "المبلغ"])
        for row in expenses:
            sheet.append([row["code"], row["name"], row["amount"]])
        sheet.append(["", "إجمالي المصروفات", total_expenses])
        sheet.append(["", "صافي الربح / (الخسارة)", net_profit])
        for col, width in {"A":18,"B":36,"C":22}.items():
            sheet.column_dimensions[col].width = width
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-income-statement-{company.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — قائمة الأرباح والخسائر", 0)
        document.add_paragraph(f"الشركة: {company.name}")
        document.add_paragraph(f"الفترة: {start_raw} — {end_raw}")
        document.add_heading("الإيرادات", level=1)
        table = document.add_table(rows=1, cols=3)
        for cell, label in zip(table.rows[0].cells, ["رمز الحساب", "الحساب", "المبلغ"]):
            cell.text = label
        for row in revenues:
            cells = table.add_row().cells
            for cell, value in zip(cells, [row["code"], row["name"], str(row["amount"])]):
                cell.text = value
        document.add_paragraph(f"إجمالي الإيرادات: {total_revenue} {company.base_currency}")
        document.add_heading("المصروفات", level=1)
        table = document.add_table(rows=1, cols=3)
        for cell, label in zip(table.rows[0].cells, ["رمز الحساب", "الحساب", "المبلغ"]):
            cell.text = label
        for row in expenses:
            cells = table.add_row().cells
            for cell, value in zip(cells, [row["code"], row["name"], str(row["amount"])]):
                cell.text = value
        document.add_paragraph(f"إجمالي المصروفات: {total_expenses} {company.base_currency}")
        document.add_heading(f"صافي الربح / (الخسارة): {net_profit} {company.base_currency}", level=1)
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-income-statement-{company.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)


def _balance_sheet_data(company, end_date):
    grouped = JournalLine.objects.filter(
        entry__company=company,
        entry__status=JournalEntry.Status.POSTED,
        entry__entry_date__lte=end_date,
        account__account_type__in=["asset", "liability", "equity"],
        account__is_group=False,
    ).values(
        "account_id", "account__code", "account__name", "account__account_type"
    ).annotate(debit=Sum("base_debit"), credit=Sum("base_credit")).order_by("account__code")
    assets, liabilities, equity = [], [], []
    total_assets = Decimal("0")
    total_liabilities = Decimal("0")
    total_equity = Decimal("0")
    for item in grouped:
        debit = item["debit"] or Decimal("0")
        credit = item["credit"] or Decimal("0")
        kind = item["account__account_type"]
        if kind == "asset":
            amount = debit - credit
            if amount:
                assets.append({"code": item["account__code"], "name": item["account__name"], "amount": amount})
                total_assets += amount
        elif kind == "liability":
            amount = credit - debit
            if amount:
                liabilities.append({"code": item["account__code"], "name": item["account__name"], "amount": amount})
                total_liabilities += amount
        elif kind == "equity":
            amount = credit - debit
            if amount:
                equity.append({"code": item["account__code"], "name": item["account__name"], "amount": amount})
                total_equity += amount

    fiscal_year = FiscalYear.objects.filter(
        company=company, start_date__lte=end_date, end_date__gte=end_date,
    ).first()
    profit_start = fiscal_year.start_date if fiscal_year else date(end_date.year, 1, 1)
    profit_totals = JournalLine.objects.filter(
        entry__company=company,
        entry__status=JournalEntry.Status.POSTED,
        entry__entry_date__gte=profit_start,
        entry__entry_date__lte=end_date,
        account__account_type__in=["revenue", "expense"],
        account__is_group=False,
    ).aggregate(
        revenue_debit=Sum("base_debit", filter=Q(account__account_type="revenue")),
        revenue_credit=Sum("base_credit", filter=Q(account__account_type="revenue")),
        expense_debit=Sum("base_debit", filter=Q(account__account_type="expense")),
        expense_credit=Sum("base_credit", filter=Q(account__account_type="expense")),
    )
    total_revenue = (profit_totals["revenue_credit"] or Decimal("0")) - (profit_totals["revenue_debit"] or Decimal("0"))
    total_expenses = (profit_totals["expense_debit"] or Decimal("0")) - (profit_totals["expense_credit"] or Decimal("0"))
    net_profit = total_revenue - total_expenses
    return assets, liabilities, equity, total_assets, total_liabilities, total_equity, net_profit


@login_required
def balance_sheet(request, company_id):
    company, membership = _company_access(request, company_id)
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    end_date = parse_date(end_raw)
    if not end_date:
        return HttpResponse("تاريخ التقرير غير صالح.", status=400)
    data = _balance_sheet_data(company, end_date)
    assets, liabilities, equity, total_assets, total_liabilities, total_equity, net_profit = data
    return render(request, "dashboard/balance_sheet.html", {
        "company": company, "assets": assets, "liabilities": liabilities,
        "equity": equity, "total_assets": total_assets,
        "total_liabilities": total_liabilities, "total_equity": total_equity,
        "net_profit": net_profit, "total_liabilities_equity": total_liabilities + total_equity + net_profit,
        "to_date": end_raw,
    })


@login_required
def balance_sheet_export(request, company_id, file_type):
    company, membership = _company_access(request, company_id)
    end_raw = request.GET.get("to", "").strip() or company_today(company).isoformat()
    end_date = parse_date(end_raw)
    if not end_date:
        return HttpResponse("تاريخ التقرير غير صالح.", status=400)
    assets, liabilities, equity, total_assets, total_liabilities, total_equity, net_profit = _balance_sheet_data(company, end_date)
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "الميزانية"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["FINORA — الميزانية العمومية"])
        sheet.append(["الشركة", company.name])
        sheet.append(["كما في", end_raw])
        for title, rows, total in [
            ("الأصول", assets, total_assets),
            ("الخصوم", liabilities, total_liabilities),
            ("حقوق الملكية", equity, total_equity),
        ]:
            sheet.append([title])
            sheet.append(["رمز الحساب", "الحساب", "الرصيد"])
            for row in rows:
                sheet.append([row["code"], row["name"], row["amount"]])
            sheet.append(["", f"إجمالي {title}", total])
        sheet.append(["", "صافي الربح / (الخسارة) المتراكم", net_profit])
        sheet.append(["", "إجمالي الخصوم وحقوق الملكية مع النتيجة", total_liabilities + total_equity + net_profit])
        sheet.append(["", "إجمالي الأصول", total_assets])
        for col, width in {"A":18,"B":38,"C":24}.items():
            sheet.column_dimensions[col].width = width
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-balance-sheet-{company.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — الميزانية العمومية", 0)
        document.add_paragraph(f"الشركة: {company.name}")
        document.add_paragraph(f"كما في: {end_raw}")
        for title, rows, total in [
            ("الأصول", assets, total_assets),
            ("الخصوم", liabilities, total_liabilities),
            ("حقوق الملكية", equity, total_equity),
        ]:
            document.add_heading(title, level=1)
            table = document.add_table(rows=1, cols=3)
            for cell, label in zip(table.rows[0].cells, ["رمز الحساب", "الحساب", "الرصيد"]):
                cell.text = label
            for row in rows:
                cells = table.add_row().cells
                for cell, value in zip(cells, [row["code"], row["name"], str(row["amount"])]):
                    cell.text = value
            document.add_paragraph(f"إجمالي {title}: {total} {company.base_currency}")
        document.add_paragraph(f"صافي الربح / (الخسارة) المتراكم: {net_profit} {company.base_currency}")
        document.add_heading(f"إجمالي الخصوم وحقوق الملكية: {total_liabilities + total_equity + net_profit} {company.base_currency}", level=1)
        document.add_heading(f"إجمالي الأصول: {total_assets} {company.base_currency}", level=1)
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-balance-sheet-{company.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)
