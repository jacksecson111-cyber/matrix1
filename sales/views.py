from datetime import date
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from core.models import Company, CompanyMembership
from core.utils import company_today
from currencies.models import CompanyCurrency, Currency, ExchangeRate
from parties.models import Party
from accounting.models import Account, JournalEntry
from audit.models import AuditLog
from .models import InvoiceAccountingProfile, DraftNote, TaxCode
from .models import Invoice, InvoiceLine, Payment
from .services import post_invoice_to_journal, post_payment_to_journal
from treasury.models import TreasuryAccount
from inventory.models import Item, Warehouse
from openpyxl import Workbook
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from io import BytesIO

EDITOR_ROLES = {CompanyMembership.OWNER, CompanyMembership.ADMIN, CompanyMembership.ACCOUNTANT}


def _scope(request, company_id):
    company = get_object_or_404(Company, pk=company_id, is_active=True)
    membership = None
    if not request.user.is_superuser:
        membership = CompanyMembership.objects.filter(
            company=company, user=request.user, is_active=True
        ).first()
        if membership is None:
            raise Http404
    return company, (request.user.is_superuser or membership.role in EDITOR_ROLES)


@login_required
def invoice_list(request, company_id):
    company, can_edit = _scope(request, company_id)
    kind = request.GET.get("kind", "")
    rows = Invoice.objects.filter(company=company).select_related("party", "currency")
    if kind in (Invoice.Kind.SALES, Invoice.Kind.PURCHASE):
        rows = rows.filter(kind=kind)
    return render(request, "sales/invoice_list.html", {
        "company": company, "invoices": rows, "kind": kind, "can_edit": can_edit,
    })


@login_required
def invoice_create(request, company_id):
    company, can_edit = _scope(request, company_id)
    if not can_edit:
        return HttpResponseForbidden("صلاحية العرض فقط.")
    currencies = CompanyCurrency.objects.filter(company=company, is_enabled=True).select_related("currency").order_by("currency__code")
    parties = Party.objects.filter(company=company, is_active=True).order_by("name")
    if request.method == "POST":
        kind = request.POST.get("kind", "")
        party = parties.filter(pk=request.POST.get("party")).first()
        currency_setting = currencies.filter(currency_id=request.POST.get("currency")).first()
        issue_date = request.POST.get("issue_date", "")
        due_date = request.POST.get("due_date") or None
        try:
            if kind not in (Invoice.Kind.SALES, Invoice.Kind.PURCHASE) or not party or not currency_setting:
                raise ValidationError("اختر نوع الفاتورة والطرف والعملة المفعلة للشركة.")
            issue_day = date.fromisoformat(issue_date)
            base_currency = Currency.objects.filter(code=company.base_currency, is_active=True).first()
            if base_currency is None:
                raise ValidationError("العملة الأساسية للشركة غير موجودة في كتالوج العملات.")
            if currency_setting.currency_id == base_currency.pk:
                invoice_rate = Decimal("1")
            else:
                stored_rate = ExchangeRate.objects.filter(
                    company=company,
                    from_currency=currency_setting.currency,
                    to_currency=base_currency,
                    effective_date__lte=issue_day,
                ).order_by("-effective_date", "-id").first()
                if stored_rate is None:
                    raise ValidationError("لا يوجد سعر صرف مسجل لهذه العملة بتاريخ الفاتورة أو قبله. أضف السعر من إعدادات العملات أولاً.")
                invoice_rate = stored_rate.rate
            invoice = Invoice(
                company=company, party=party, currency=currency_setting.currency,
                kind=kind, issue_date=issue_day, due_date=due_date,
                exchange_rate=invoice_rate,
                notes=request.POST.get("notes", "").strip(),
            )
            invoice.full_clean()
            invoice.save()
            messages.success(request, "تم إنشاء مسودة الفاتورة.")
            return redirect("sales:invoice_detail", company_id=company.pk, invoice_id=invoice.pk)
        except (ValidationError, ValueError, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "sales/invoice_form.html", {
        "company": company, "parties": parties, "currencies": currencies,
        "today": company_today(company).isoformat(),
    })


@login_required
def invoice_detail(request, company_id, invoice_id):
    company, can_edit = _scope(request, company_id)
    invoice = get_object_or_404(
        Invoice.objects.select_related("party", "currency"),
        pk=invoice_id, company=company,
    )
    editable = can_edit and invoice.status == Invoice.Status.DRAFT
    stock_items = Item.objects.filter(company=company, kind=Item.Kind.PRODUCT, track_stock=True, is_active=True).order_by("code")
    active_warehouses = Warehouse.objects.filter(company=company, is_active=True).order_by("code")

    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "add_line":
                if not editable:
                    return HttpResponseForbidden("الفاتورة غير قابلة للتعديل.")
                line = InvoiceLine(
                    invoice=invoice,
                    description=request.POST.get("description", "").strip(),
                    quantity=Decimal(request.POST.get("quantity", "")),
                    unit_price=Decimal(request.POST.get("unit_price", "")),
                    discount_amount=Decimal(request.POST.get("discount_amount") or "0"),
                    tax_code=TaxCode.objects.filter(pk=request.POST.get("tax_code"), company=company, country_code=company.country, is_active=True).first() if request.POST.get("tax_code") else None,
                    tax_rate=Decimal(request.POST.get("tax_rate") or "0"),
                    tax_recoverable=(request.POST.get("tax_recoverable") == "on") if invoice.kind == Invoice.Kind.PURCHASE else True,
                    item=stock_items.filter(pk=request.POST.get("item")).first() if request.POST.get("item") else None,
                    warehouse=active_warehouses.filter(pk=request.POST.get("warehouse")).first() if request.POST.get("warehouse") else None,
                )
                if request.POST.get("tax_code") and line.tax_code is None:
                    raise ValidationError("رمز الضريبة غير صالح لهذه الشركة أو البلد.")
                if request.POST.get("item") and line.item is None:
                    raise ValidationError("الصنف المخزني غير صالح لهذه الشركة.")
                if request.POST.get("warehouse") and line.warehouse is None:
                    raise ValidationError("المستودع غير صالح لهذه الشركة.")
                line.full_clean()
                line.save()
                messages.success(request, "تمت إضافة بند الفاتورة واحتساب قيمته.")
            elif action == "issue":
                if not editable:
                    return HttpResponseForbidden("لا يمكن اعتماد هذه الفاتورة.")
                with transaction.atomic():
                    Company.objects.select_for_update().get(pk=company.pk)
                    locked = Invoice.objects.select_for_update().get(pk=invoice.pk, company=company)
                    if locked.status != Invoice.Status.DRAFT or not locked.lines.exists():
                        raise ValidationError("لا يمكن اعتماد فاتورة فارغة أو غير مسودة.")
                    next_number = (Invoice.objects.filter(company=company, kind=locked.kind).aggregate(v=Max("number"))["v"] or 0) + 1
                    locked.number = next_number
                    locked.status = Invoice.Status.ISSUED
                    locked.save()
                messages.success(request, "تم اعتماد الفاتورة وتثبيت رقمها.")
            elif action == "post_accounting":
                if not can_edit or invoice.status != Invoice.Status.ISSUED:
                    return HttpResponseForbidden("لا تملك صلاحية ترحيل الفاتورة محاسبياً.")
                entry = post_invoice_to_journal(invoice.pk, request.user)
                messages.success(request, f"تم ترحيل الفاتورة محاسبياً بالقيد رقم {entry.entry_number}.")
            elif action == "post_payment":
                if not can_edit or invoice.status != Invoice.Status.ISSUED:
                    return HttpResponseForbidden("لا تملك صلاحية ترحيل الدفعة.")
                payment = get_object_or_404(Payment, pk=request.POST.get("payment_id"), invoice=invoice)
                entry = post_payment_to_journal(payment.pk, request.user)
                messages.success(request, f"تم ترحيل الدفعة إلى القيد رقم {entry.entry_number}.")
            elif action == "payment":
                if not can_edit or invoice.status != Invoice.Status.ISSUED:
                    return HttpResponseForbidden("لا تملك صلاحية تسجيل الدفعة.")
                with transaction.atomic():
                    locked_invoice = Invoice.objects.select_for_update().get(pk=invoice.pk, company=company)
                    treasury_account = TreasuryAccount.objects.filter(
                        pk=request.POST.get("treasury_account"),
                        company=company, currency=locked_invoice.currency,
                        is_active=True,
                    ).first()
                    if treasury_account is None:
                        raise ValidationError("اختر حساب صندوق أو بنك نشطاً تابعاً للشركة وبعملة الفاتورة.")
                    payment = Payment(
                        invoice=locked_invoice, treasury_account=treasury_account,
                        payment_date=request.POST.get("payment_date", ""),
                        amount=Decimal(request.POST.get("amount", "")),
                        reference=request.POST.get("reference", "").strip(),
                        notes=request.POST.get("payment_notes", "").strip(),
                    )
                    payment.full_clean()
                    payment.save()
                messages.success(request, "تم تسجيل الدفعة.")
            else:
                raise ValidationError("طلب غير معروف.")
        except (ValidationError, ValueError, InvalidOperation, IntegrityError) as exc:
            messages.error(request, str(exc))
        return redirect("sales:invoice_detail", company_id=company.pk, invoice_id=invoice.pk)
    invoice.refresh_from_db()
    return render(request, "sales/invoice_detail.html", {
        "company": company, "invoice": invoice, "lines": invoice.lines.all(),
        "payments": invoice.payments.all(), "editable": editable, "can_edit": can_edit,
        "can_pay": can_edit and invoice.status == Invoice.Status.ISSUED and invoice.balance_due > 0,
        "today": company_today(company).isoformat(),
        "stock_items": stock_items,
        "warehouses": active_warehouses,
        "tax_codes": TaxCode.objects.filter(company=company, country_code=company.country, is_active=True, effective_from__lte=invoice.issue_date).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=invoice.issue_date)).order_by("code"),
        "treasury_accounts": TreasuryAccount.objects.filter(
            company=company, currency=invoice.currency, is_active=True
        ).select_related("currency").order_by("kind", "name"),
    })


@login_required
def invoice_print(request, company_id, invoice_id):
    company, _can_edit = _scope(request, company_id)
    invoice = get_object_or_404(
        Invoice.objects.select_related("party", "currency", "company"),
        pk=invoice_id, company=company,
    )
    return render(request, "sales/invoice_print.html", {
        "company": company,
        "invoice": invoice,
        "lines": invoice.lines.all().order_by("pk"),
    })


@login_required

@login_required
def tax_code_list(request, company_id):
    company, can_edit = _scope(request, company_id)
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("صلاحية العرض فقط.")
        action = request.POST.get("action")
        try:
            if action == "create":
                code = TaxCode(
                    company=company,
                    country_code=company.country,
                    code=request.POST.get("code", "").strip().upper(),
                    name=request.POST.get("name", "").strip(),
                    rate=Decimal(request.POST.get("rate", "")),
                    effective_from=date.fromisoformat(request.POST.get("effective_from", "")),
                    effective_to=date.fromisoformat(request.POST["effective_to"]) if request.POST.get("effective_to") else None,
                    tax_inclusive=request.POST.get("tax_inclusive") == "on",
                    recoverable=request.POST.get("recoverable") == "on",
                )
                code.full_clean()
                reason = request.POST.get("reason", "").strip()
                if not reason:
                    raise ValidationError("اذكر سبب إضافة رمز الضريبة.")
                with transaction.atomic():
                    code.save()
                    AuditLog.objects.create(
                        company=company, user=request.user, action=AuditLog.Action.CREATE,
                        entity_type="TaxCode", object_id=str(code.pk),
                        object_label=f"{code.code} — {code.name}",
                        changes={"code": code.code, "name": code.name, "rate": str(code.rate),
                                 "effective_from": code.effective_from.isoformat(),
                                 "tax_inclusive": code.tax_inclusive, "recoverable": code.recoverable},
                        reason=reason,
                    )
                messages.success(request, "تمت إضافة رمز الضريبة وتسجيله في سجل التدقيق.")
            elif action == "deactivate":
                code = get_object_or_404(TaxCode, pk=request.POST.get("tax_code_id"), company=company)
                if not code.is_active:
                    raise ValidationError("رمز الضريبة غير نشط بالفعل.")
                reason = request.POST.get("reason", "").strip()
                if not reason:
                    raise ValidationError("اذكر سبب إيقاف رمز الضريبة.")
                with transaction.atomic():
                    code.is_active = False
                    code.save()
                    AuditLog.objects.create(
                        company=company, user=request.user, action=AuditLog.Action.UPDATE,
                        entity_type="TaxCode", object_id=str(code.pk),
                        object_label=f"{code.code} — {code.name}",
                        changes={"is_active": {"old": True, "new": False}},
                        reason=reason,
                    )
                messages.success(request, "تم إيقاف الرمز؛ ولن يظهر في الفواتير الجديدة، مع بقاء الفواتير السابقة كما هي.")
            else:
                raise ValidationError("إجراء غير معروف.")
        except (ValidationError, ValueError, InvalidOperation, IntegrityError) as exc:
            messages.error(request, str(exc))
        return redirect("sales:tax_code_list", company_id=company.pk)

    codes = TaxCode.objects.filter(company=company).order_by("code", "-effective_from")
    return render(request, "sales/tax_code_list.html", {
        "company": company, "tax_codes": codes, "can_edit": can_edit,
        "today": company_today(company).isoformat(),
    })


@login_required
def invoice_accounting_settings(request, company_id):
    company, can_edit = _scope(request, company_id)
    if not can_edit:
        return HttpResponseForbidden("صلاحية العرض فقط.")
    expected = {
        "receivable_account": "asset",
        "payable_account": "liability",
        "sales_revenue_account": "revenue",
        "purchase_expense_account": "expense",
        "output_tax_account": "liability",
        "input_tax_account": "asset",
        "cash_account": "asset",
        "inventory_account": "asset",
        "cost_of_goods_sold_account": "expense",
        "fx_gain_account": "revenue",
        "fx_loss_account": "expense",
    }
    accounts = {
        field: Account.objects.filter(
            company=company, account_type=account_type, is_active=True,
            is_group=False, allow_entries=True
        ).order_by("code")
        for field, account_type in expected.items()
    }
    profile = InvoiceAccountingProfile.objects.filter(company=company).first()
    if request.method == "POST":
        try:
            values = {}
            for field in expected:
                raw = request.POST.get(field, "").strip()
                if not raw and field in {"output_tax_account", "input_tax_account", "cash_account", "inventory_account", "cost_of_goods_sold_account", "fx_gain_account", "fx_loss_account"}:
                    values[field] = None
                    continue
                account = accounts[field].filter(pk=raw).first()
                if account is None:
                    raise ValidationError(f"اختر حساباً صالحاً للشركة للحقل: {field}")
                values[field] = account
            reason = request.POST.get("reason", "").strip()
            if not reason:
                raise ValidationError("اذكر سبب إنشاء أو تعديل ربط الحسابات.")
            old_values = {
                field: getattr(profile, f"{field}_id", None)
                for field in expected
            } if profile else {}
            with transaction.atomic():
                if profile is None:
                    profile = InvoiceAccountingProfile(company=company, **values)
                    action = AuditLog.Action.CREATE
                else:
                    for field, value in values.items():
                        setattr(profile, field, value)
                    action = AuditLog.Action.UPDATE
                profile.full_clean()
                profile.save()
                AuditLog.objects.create(
                    company=company, user=request.user, action=action,
                    entity_type="InvoiceAccountingProfile", object_id=str(profile.pk),
                    object_label=f"ربط حسابات الفواتير — {company.name}",
                    changes={
                        field: {"old": old_values.get(field), "new": getattr(profile, f"{field}_id")}
                        for field in expected
                        if old_values.get(field) != getattr(profile, f"{field}_id")
                    },
                    reason=reason,
                )
            messages.success(request, "تم حفظ ربط الحسابات المحاسبية وتسجيل التغيير في سجل التدقيق.")
            return redirect("sales:invoice_accounting_settings", company_id=company.pk)
        except (ValidationError, IntegrityError, ValueError) as exc:
            messages.error(request, str(exc))
    labels = {
        "receivable_account": "حساب العملاء / الذمم المدينة",
        "payable_account": "حساب الموردين / الذمم الدائنة",
        "sales_revenue_account": "حساب إيرادات المبيعات",
        "purchase_expense_account": "حساب المشتريات والمصروفات",
        "output_tax_account": "حساب ضريبة المخرجات (اختياري)",
        "input_tax_account": "حساب ضريبة المدخلات (اختياري)",
        "cash_account": "حساب الصندوق (مطلوب عند تفعيل ترحيل الدفعات)",
        "inventory_account": "حساب المخزون (مطلوب لفواتير الأصناف المخزنية)",
        "cost_of_goods_sold_account": "حساب تكلفة البضاعة المباعة (مطلوب لفواتير الأصناف المخزنية)",
        "fx_gain_account": "حساب أرباح فروقات العملة (اختياري)",
        "fx_loss_account": "حساب خسائر فروقات العملة (اختياري)",
    }
    account_fields = [
        {"name": field, "label": labels[field], "options": accounts[field],
         "selected_id": getattr(profile, f"{field}_id", None) if profile else None,
         "required": field not in {"output_tax_account", "input_tax_account", "cash_account", "inventory_account", "cost_of_goods_sold_account", "fx_gain_account", "fx_loss_account"}}
        for field in expected
    ]
    return render(request, "sales/accounting_settings.html", {
        "company": company, "profile": profile, "account_fields": account_fields,
    })


def _company_invoices(company, kind=""):
    rows = Invoice.objects.filter(company=company).select_related("party", "currency").prefetch_related("payments")
    if kind in (Invoice.Kind.SALES, Invoice.Kind.PURCHASE):
        rows = rows.filter(kind=kind)
    return rows.order_by("-issue_date", "-id")


@login_required
def invoice_export_excel(request, company_id):
    company, _can_edit = _scope(request, company_id)
    rows = _company_invoices(company, request.GET.get("kind", ""))
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "الفواتير"
    sheet.sheet_view.rightToLeft = True
    sheet.append(["رقم الفاتورة", "النوع", "الحالة", "الطرف", "التاريخ", "الاستحقاق", "العملة", "الإجمالي", "المدفوع", "المتبقي"])
    for invoice in rows:
        sheet.append([
            invoice.number or f"مسودة #{invoice.pk}", invoice.get_kind_display(),
            invoice.get_status_display(), invoice.party.name, invoice.issue_date,
            invoice.due_date, invoice.currency.code, invoice.grand_total,
            invoice.paid_total, invoice.balance_due,
        ])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    widths = [18, 16, 14, 28, 16, 16, 12, 18, 18, 18]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="FINORA-invoices-{company.code}.xlsx"'
    return response


def _rtl_paragraph(paragraph):
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    paragraph._p.get_or_add_pPr().append(OxmlElement("w:bidi"))


@login_required
def invoice_export_word(request, company_id):
    company, _can_edit = _scope(request, company_id)
    rows = _company_invoices(company, request.GET.get("kind", ""))
    document = Document()
    heading = document.add_heading(f"تقرير الفواتير — {company.name}", level=0)
    _rtl_paragraph(heading)
    paragraph = document.add_paragraph(f"تاريخ التصدير: {company_today(company).isoformat()}")
    _rtl_paragraph(paragraph)
    table = document.add_table(rows=1, cols=8)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    headers = ["الرقم", "النوع", "الحالة", "الطرف", "التاريخ", "العملة", "الإجمالي", "المتبقي"]
    for cell, label in zip(table.rows[0].cells, headers):
        cell.text = label
        for p in cell.paragraphs:
            _rtl_paragraph(p)
    for invoice in rows:
        values = [
            str(invoice.number or f"مسودة #{invoice.pk}"), invoice.get_kind_display(),
            invoice.get_status_display(), invoice.party.name, invoice.issue_date.isoformat(),
            invoice.currency.code, str(invoice.grand_total), str(invoice.balance_due),
        ]
        cells = table.add_row().cells
        for cell, value in zip(cells, values):
            cell.text = value
            for p in cell.paragraphs:
                _rtl_paragraph(p)
    output = BytesIO()
    document.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="FINORA-invoices-{company.code}.docx"'
    return response


@login_required
def invoice_export_single_word(request, company_id, invoice_id):
    company, _can_edit = _scope(request, company_id)
    invoice = get_object_or_404(
        Invoice.objects.select_related("party", "currency", "company").prefetch_related("lines", "payments"),
        pk=invoice_id, company=company,
    )
    document = Document()
    title = document.add_heading(f"{invoice.get_kind_display()} — {invoice.number or 'مسودة'}", level=0)
    _rtl_paragraph(title)
    for value in [
        f"الشركة: {company.name}", f"الطرف: {invoice.party.name}",
        f"التاريخ: {invoice.issue_date.isoformat()}",
        f"تاريخ الاستحقاق: {invoice.due_date.isoformat() if invoice.due_date else '—'}",
        f"الحالة: {invoice.get_status_display()}",
        f"العملة: {invoice.currency.code} | سعر الصرف: {invoice.exchange_rate}",
    ]:
        p = document.add_paragraph(value)
        _rtl_paragraph(p)
    table = document.add_table(rows=1, cols=7)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    headers = ["الوصف", "الكمية", "سعر الوحدة", "الخصم", "الضريبة", "قابلة للاسترداد", "الإجمالي"]
    for cell, label in zip(table.rows[0].cells, headers):
        cell.text = label
        for p in cell.paragraphs:
            _rtl_paragraph(p)
    for line in invoice.lines.all().order_by("pk"):
        recoverable = ("نعم" if line.tax_recoverable else "لا") if invoice.kind == Invoice.Kind.PURCHASE else "—"
        values = [line.description, str(line.quantity), str(line.unit_price), str(line.discount_amount), str(line.tax_amount), recoverable, str(line.line_total)]
        for cell, value in zip(table.add_row().cells, values):
            cell.text = value
            for p in cell.paragraphs:
                _rtl_paragraph(p)
    for label, amount in [
        ("الإجمالي النهائي", invoice.grand_total),
        ("المدفوع", invoice.paid_total),
        ("الرصيد المتبقي", invoice.balance_due),
    ]:
        p = document.add_paragraph(f"{label}: {amount} {invoice.currency.code}")
        _rtl_paragraph(p)
    if invoice.notes:
        p = document.add_paragraph(f"ملاحظات: {invoice.notes}")
        _rtl_paragraph(p)
    output = BytesIO()
    document.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = f'attachment; filename="FINORA-invoice-{invoice.pk}.docx"'
    return response


@login_required
def draft_notes(request, company_id):
    company, can_edit = _scope(request, company_id)
    if request.method == "POST" and not can_edit:
        return HttpResponseForbidden("صلاحية العرض فقط.")
    if request.method == "POST":
        title = request.POST.get("title", "").strip()
        content = request.POST.get("content", "").strip()
        try:
            note = DraftNote(company=company, author=request.user, title=title, content=content)
            with transaction.atomic():
                note.save()
                AuditLog.objects.create(
                    company=company, user=request.user, action=AuditLog.Action.CREATE,
                    entity_type="DraftNote", object_id=str(note.pk),
                    object_label=note.title,
                    changes={"status": note.status, "title": note.title, "content": note.content},
                    reason="إنشاء مسودة ملاحظة",
                )
            messages.success(request, "تم حفظ الملاحظة كمسودة. لن تصبح نهائية إلا عند اعتمادها صراحةً.")
            return redirect("sales:draft_note_detail", company_id=company.pk, note_id=note.pk)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
    notes = DraftNote.objects.filter(company=company).select_related("author")
    return render(request, "sales/draft_notes.html", {"company": company, "notes": notes})


@login_required
def draft_note_detail(request, company_id, note_id):
    company, can_edit = _scope(request, company_id)
    note = get_object_or_404(DraftNote.objects.select_related("author"), pk=note_id, company=company)
    if request.method == "POST" and not can_edit:
        return HttpResponseForbidden("صلاحية العرض فقط.")
    if request.method == "POST":
        try:
            with transaction.atomic():
                locked = DraftNote.objects.select_for_update().get(pk=note.pk, company=company)
                if locked.status != DraftNote.Status.DRAFT:
                    return HttpResponseForbidden("الملاحظة النهائية غير قابلة للتعديل.")
                if request.POST.get("action") == "finalize":
                    from django.utils import timezone
                    locked.status = DraftNote.Status.FINALIZED
                    locked.finalized_at = timezone.now()
                    locked.save()
                    AuditLog.objects.create(
                        company=company, user=request.user, action=AuditLog.Action.UPDATE,
                        entity_type="DraftNote", object_id=str(locked.pk),
                        object_label=locked.title,
                        changes={"status": {"old": DraftNote.Status.DRAFT, "new": DraftNote.Status.FINALIZED},
                                 "finalized_at": locked.finalized_at.isoformat()},
                        reason="اعتماد الملاحظة نهائياً",
                    )
                    messages.success(request, "تم اعتماد الملاحظة وأصبحت للقراءة فقط.")
                else:
                    old_values = {"title": locked.title, "content": locked.content}
                    locked.title = request.POST.get("title", "").strip()
                    locked.content = request.POST.get("content", "").strip()
                    locked.save()
                    changes = {
                        field: {"old": old_values[field], "new": getattr(locked, field)}
                        for field in old_values if old_values[field] != getattr(locked, field)
                    }
                    if changes:
                        AuditLog.objects.create(
                            company=company, user=request.user, action=AuditLog.Action.UPDATE,
                            entity_type="DraftNote", object_id=str(locked.pk),
                            object_label=locked.title, changes=changes,
                            reason="تعديل مسودة ملاحظة",
                        )
                    messages.success(request, "تم حفظ مسودة الملاحظة.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("sales:draft_note_detail", company_id=company.pk, note_id=note.pk)
    return render(request, "sales/draft_note_detail.html", {
        "company": company, "note": note, "is_draft": note.status == DraftNote.Status.DRAFT,
        "can_edit": can_edit,
    })


@login_required
def invoice_export_single_excel(request, company_id, invoice_id):
    company, _can_edit = _scope(request, company_id)
    invoice = get_object_or_404(
        Invoice.objects.select_related("party", "currency").prefetch_related("lines", "payments"),
        pk=invoice_id, company=company,
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "الفاتورة"
    sheet.sheet_view.rightToLeft = True
    sheet.append(["الشركة", company.name])
    sheet.append(["رقم الفاتورة", invoice.number or f"مسودة #{invoice.pk}"])
    sheet.append(["النوع", invoice.get_kind_display()])
    sheet.append(["الحالة", invoice.get_status_display()])
    sheet.append(["الطرف", invoice.party.name])
    sheet.append(["تاريخ الفاتورة", invoice.issue_date.isoformat()])
    sheet.append(["تاريخ الاستحقاق", invoice.due_date.isoformat() if invoice.due_date else ""])
    sheet.append(["العملة", invoice.currency.code])
    sheet.append(["سعر الصرف المثبت", invoice.exchange_rate])
    sheet.append([])
    sheet.append(["الوصف", "الكمية", "سعر الوحدة", "الخصم", "نسبة الضريبة", "قيمة الضريبة", "قابلة للاسترداد", "الإجمالي"])
    for line in invoice.lines.all().order_by("pk"):
        sheet.append([line.description, line.quantity, line.unit_price, line.discount_amount, line.tax_rate, line.tax_amount, ("نعم" if line.tax_recoverable else "لا") if invoice.kind == Invoice.Kind.PURCHASE else "—", line.line_total])
    sheet.append([])
    sheet.append(["المجموع", invoice.subtotal])
    sheet.append(["إجمالي الخصم", invoice.discount_total])
    sheet.append(["إجمالي الضريبة", invoice.tax_total])
    sheet.append(["الإجمالي النهائي", invoice.grand_total])
    sheet.append(["المدفوع", invoice.paid_total])
    sheet.append(["الرصيد المتبقي", invoice.balance_due])
    sheet.column_dimensions["A"].width = 32
    for column in "BCDEFGH":
        sheet.column_dimensions[column].width = 18
    payments = workbook.create_sheet("الدفعات")
    payments.sheet_view.rightToLeft = True
    payments.append(["التاريخ", "المبلغ", "المرجع", "الملاحظات"])
    for payment in invoice.payments.all().order_by("payment_date", "pk"):
        payments.append([payment.payment_date.isoformat(), payment.amount, payment.reference, payment.notes])
    for column, width in {"A": 18, "B": 20, "C": 24, "D": 40}.items():
        payments.column_dimensions[column].width = width
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="FINORA-invoice-{invoice.pk}.xlsx"'
    return response


@login_required
def sales_reports(request, company_id):
    company, _can_edit = _scope(request, company_id)
    try:
        start_raw = request.GET.get("from", "").strip()
        end_raw = request.GET.get("to", "").strip()
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
        if start_date and end_date and end_date < start_date:
            raise ValueError("تاريخ النهاية يجب ألا يسبق تاريخ البداية.")
    except ValueError as exc:
        messages.error(request, str(exc) or "صيغة التاريخ غير صحيحة.")
        return redirect("sales:sales_reports", company_id=company.pk)

    kind = request.GET.get("kind", "")
    invoices = Invoice.objects.filter(company=company).select_related("party", "currency").prefetch_related("payments")
    if kind in (Invoice.Kind.SALES, Invoice.Kind.PURCHASE):
        invoices = invoices.filter(kind=kind)
    if start_date:
        invoices = invoices.filter(issue_date__gte=start_date)
    if end_date:
        invoices = invoices.filter(issue_date__lte=end_date)
    invoices = invoices.order_by("-issue_date", "-pk")

    payments = Payment.objects.filter(invoice__company=company).select_related("invoice__party", "invoice__currency")
    if kind in (Invoice.Kind.SALES, Invoice.Kind.PURCHASE):
        payments = payments.filter(invoice__kind=kind)
    if start_date:
        payments = payments.filter(payment_date__gte=start_date)
    if end_date:
        payments = payments.filter(payment_date__lte=end_date)
    payments = payments.order_by("-payment_date", "-pk")

    by_currency = {}
    for invoice in invoices:
        code = invoice.currency.code
        row = by_currency.setdefault(code, {
            "currency": code, "sales": Decimal("0"), "purchases": Decimal("0"),
            "paid": Decimal("0"), "outstanding": Decimal("0"), "count": 0,
        })
        row["count"] += 1
        if invoice.kind == Invoice.Kind.SALES:
            row["sales"] += invoice.grand_total
        else:
            row["purchases"] += invoice.grand_total
        row["paid"] += invoice.paid_total
        row["outstanding"] += invoice.balance_due

    return render(request, "sales/reports.html", {
        "company": company, "invoices": invoices, "payments": payments,
        "summary": sorted(by_currency.values(), key=lambda row: row["currency"]),
        "kind": kind, "from_date": start_raw, "to_date": end_raw,
    })


@login_required
def sales_reports_export(request, company_id, file_type):
    company, _can_edit = _scope(request, company_id)
    if file_type not in {"excel", "word"}:
        return HttpResponse("نوع التصدير غير مدعوم.", status=400)
    try:
        start_raw = request.GET.get("from", "").strip()
        end_raw = request.GET.get("to", "").strip()
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
        if start_date and end_date and end_date < start_date:
            raise ValueError
    except ValueError:
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    kind = request.GET.get("kind", "")
    invoices = Invoice.objects.filter(company=company).select_related("party", "currency")
    payments = Payment.objects.filter(invoice__company=company).select_related("invoice__party", "invoice__currency")
    if kind in (Invoice.Kind.SALES, Invoice.Kind.PURCHASE):
        invoices = invoices.filter(kind=kind)
        payments = payments.filter(invoice__kind=kind)
    if start_date:
        invoices = invoices.filter(issue_date__gte=start_date)
        payments = payments.filter(payment_date__gte=start_date)
    if end_date:
        invoices = invoices.filter(issue_date__lte=end_date)
        payments = payments.filter(payment_date__lte=end_date)
    invoices = list(invoices.order_by("issue_date", "pk"))
    payments = list(payments.order_by("payment_date", "pk"))
    by_currency = {}
    for invoice in invoices:
        code = invoice.currency.code
        row = by_currency.setdefault(code, {"currency": code, "count": 0, "sales": Decimal("0"), "purchases": Decimal("0"), "paid": Decimal("0"), "outstanding": Decimal("0")})
        row["count"] += 1
        if invoice.kind == Invoice.Kind.SALES:
            row["sales"] += invoice.grand_total
        else:
            row["purchases"] += invoice.grand_total
        row["paid"] += invoice.paid_total
        row["outstanding"] += invoice.balance_due
    summary = sorted(by_currency.values(), key=lambda row: row["currency"])
    if file_type == "excel":
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "ملخص العملات"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["العملة", "عدد الفواتير", "المبيعات", "المشتريات", "المدفوع", "المتبقي"])
        for row in summary:
            sheet.append([row["currency"], row["count"], row["sales"], row["purchases"], row["paid"], row["outstanding"]])
        invoice_sheet = workbook.create_sheet("الفواتير")
        invoice_sheet.sheet_view.rightToLeft = True
        invoice_sheet.append(["رقم الفاتورة", "النوع", "الطرف", "التاريخ", "العملة", "الإجمالي", "المدفوع", "المتبقي"])
        for invoice in invoices:
            invoice_sheet.append([invoice.number or invoice.pk, invoice.get_kind_display(), invoice.party.name, invoice.issue_date.isoformat(), invoice.currency.code, invoice.grand_total, invoice.paid_total, invoice.balance_due])
        payment_sheet = workbook.create_sheet("الدفعات")
        payment_sheet.sheet_view.rightToLeft = True
        payment_sheet.append(["التاريخ", "رقم الفاتورة", "الطرف", "المبلغ", "العملة", "المرجع"])
        for payment in payments:
            payment_sheet.append([payment.payment_date.isoformat(), payment.invoice.number or payment.invoice_id, payment.invoice.party.name, payment.amount, payment.invoice.currency.code, payment.reference])
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-sales-reports-{company.pk}.xlsx"'
        return response
    document = Document()
    document.add_heading("FINORA — تقارير المبيعات والمشتريات", 0)
    document.add_paragraph(f"الشركة: {company.name}")
    document.add_paragraph(f"الفترة: {start_raw or '—'} إلى {end_raw or '—'}")
    document.add_heading("ملخص حسب العملة", level=1)
    table = document.add_table(rows=1, cols=6)
    for cell, label in zip(table.rows[0].cells, ["العملة", "عدد الفواتير", "المبيعات", "المشتريات", "المدفوع", "المتبقي"]):
        cell.text = label
    for row in summary:
        cells = table.add_row().cells
        for cell, value in zip(cells, [row["currency"], str(row["count"]), str(row["sales"]), str(row["purchases"]), str(row["paid"]), str(row["outstanding"])]):
            cell.text = value
    document.add_heading("الفواتير", level=1)
    table = document.add_table(rows=1, cols=8)
    for cell, label in zip(table.rows[0].cells, ["الرقم", "النوع", "الطرف", "التاريخ", "العملة", "الإجمالي", "المدفوع", "المتبقي"]):
        cell.text = label
    for invoice in invoices:
        cells = table.add_row().cells
        values = [str(invoice.number or invoice.pk), invoice.get_kind_display(), invoice.party.name, invoice.issue_date.isoformat(), invoice.currency.code, str(invoice.grand_total), str(invoice.paid_total), str(invoice.balance_due)]
        for cell, value in zip(cells, values):
            cell.text = value
    document.add_heading("الدفعات", level=1)
    table = document.add_table(rows=1, cols=6)
    for cell, label in zip(table.rows[0].cells, ["التاريخ", "رقم الفاتورة", "الطرف", "المبلغ", "العملة", "المرجع"]):
        cell.text = label
    for payment in payments:
        cells = table.add_row().cells
        values = [payment.payment_date.isoformat(), str(payment.invoice.number or payment.invoice_id), payment.invoice.party.name, str(payment.amount), payment.invoice.currency.code, payment.reference]
        for cell, value in zip(cells, values):
            cell.text = value
    output = BytesIO()
    document.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response["Content-Disposition"] = f'attachment; filename="FINORA-sales-reports-{company.pk}.docx"'
    return response


def _party_statement_data(company, party, start_date=None, end_date=None):
    from accounting.models import JournalLine
    lines = JournalLine.objects.filter(
        party=party, entry__company=company, entry__status="posted"
    ).select_related("entry", "account", "currency").order_by(
        "entry__entry_date", "entry__entry_number", "pk"
    )
    is_customer = party.kind in (Party.Kind.CUSTOMER, Party.Kind.BOTH)
    def signed(line):
        return line.base_debit - line.base_credit if is_customer else line.base_credit - line.base_debit
    opening = Decimal("0")
    if start_date:
        for line in lines.filter(entry__entry_date__lt=start_date):
            opening += signed(line)
        lines = lines.filter(entry__entry_date__gte=start_date)
    if end_date:
        lines = lines.filter(entry__entry_date__lte=end_date)
    balance = opening
    rows = []
    for line in lines:
        movement = signed(line)
        balance += movement
        rows.append({
            "date": line.entry.entry_date,
            "entry_number": line.entry.entry_number,
            "reference": line.entry.reference,
            "description": line.description or line.entry.description,
            "account": str(line.account),
            "currency": line.currency.code if line.currency_id else company.base_currency,
            "debit": line.debit,
            "credit": line.credit,
            "base_debit": line.base_debit,
            "base_credit": line.base_credit,
            "movement": movement,
            "balance": balance,
        })
    return opening, rows, balance


@login_required
def party_statement(request, company_id, party_id):
    company, _can_edit = _scope(request, company_id)
    party = get_object_or_404(Party, pk=party_id, company=company)
    try:
        start_raw = request.GET.get("from", "").strip()
        end_raw = request.GET.get("to", "").strip()
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
        if start_date and end_date and end_date < start_date:
            raise ValueError("تاريخ النهاية يجب ألا يسبق تاريخ البداية.")
    except ValueError as exc:
        messages.error(request, str(exc) or "صيغة التاريخ غير صحيحة.")
        return redirect("sales:party_statement", company_id=company.pk, party_id=party.pk)
    opening, rows, closing = _party_statement_data(company, party, start_date, end_date)
    return render(request, "sales/party_statement.html", {
        "company": company, "party": party, "rows": rows,
        "opening": opening, "closing": closing,
        "from_date": start_raw, "to_date": end_raw,
        "balance_label": "رصيد مدين" if party.kind in (Party.Kind.CUSTOMER, Party.Kind.BOTH) else "رصيد دائن",
    })


@login_required
def party_statement_export_excel(request, company_id, party_id):
    company, _can_edit = _scope(request, company_id)
    party = get_object_or_404(Party, pk=party_id, company=company)
    try:
        start_raw, end_raw = request.GET.get("from", "").strip(), request.GET.get("to", "").strip()
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
        if start_date and end_date and end_date < start_date:
            raise ValueError
    except ValueError:
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    opening, rows, closing = _party_statement_data(company, party, start_date, end_date)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "كشف الحساب"
    sheet.sheet_view.rightToLeft = True
    sheet.append(["الشركة", company.name])
    sheet.append(["الطرف", party.name])
    sheet.append(["نوع الطرف", party.get_kind_display()])
    sheet.append(["العملة الأساسية", company.base_currency])
    sheet.append(["الرصيد الافتتاحي بالعملة الأساسية", opening])
    sheet.append([])
    sheet.append(["التاريخ", "رقم القيد", "المرجع", "البيان", "الحساب", "العملة الأصلية", "مدين أصلي", "دائن أصلي", "مدين أساسي", "دائن أساسي", "الحركة الأساسية", "الرصيد الأساسي"])
    for row in rows:
        sheet.append([row["date"].isoformat(), row["entry_number"], row["reference"], row["description"], row["account"], row["currency"], row["debit"], row["credit"], row["base_debit"], row["base_credit"], row["movement"], row["balance"]])
    sheet.append(["", "", "", "", "", "", "", "", "", "", "الرصيد الختامي", closing])
    for column, width in {"A":14,"B":14,"C":22,"D":34,"E":28,"F":14,"G":16,"H":16,"I":16,"J":16,"K":18,"L":18}.items():
        sheet.column_dimensions[column].width = width
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="FINORA-party-{party.pk}-statement.xlsx"'
    return response


@login_required
def party_statement_export_word(request, company_id, party_id):
    company, _can_edit = _scope(request, company_id)
    party = get_object_or_404(Party, pk=party_id, company=company)
    try:
        start_raw, end_raw = request.GET.get("from", "").strip(), request.GET.get("to", "").strip()
        start_date = date.fromisoformat(start_raw) if start_raw else None
        end_date = date.fromisoformat(end_raw) if end_raw else None
        if start_date and end_date and end_date < start_date:
            raise ValueError
    except ValueError:
        return HttpResponse("نطاق التاريخ غير صالح.", status=400)
    opening, rows, closing = _party_statement_data(company, party, start_date, end_date)
    document = Document()
    document.add_heading("FINORA — كشف حساب الطرف", 0)
    document.add_paragraph(f"الشركة: {company.name}")
    document.add_paragraph(f"الطرف: {party.name} ({party.get_kind_display()})")
    document.add_paragraph(f"العملة الأساسية: {company.base_currency}")
    document.add_paragraph(f"الرصيد الافتتاحي: {opening}")
    table = document.add_table(rows=1, cols=8)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    headers = ["التاريخ", "القيد", "المرجع", "البيان", "العملة", "مدين أساسي", "دائن أساسي", "الرصيد"]
    for cell, label in zip(table.rows[0].cells, headers):
        cell.text = label
    for row in rows:
        cells = table.add_row().cells
        values = [row["date"].isoformat(), str(row["entry_number"] or ""), row["reference"], row["description"], row["currency"], str(row["base_debit"]), str(row["base_credit"]), str(row["balance"])]
        for cell, value in zip(cells, values):
            cell.text = value
    document.add_paragraph(f"الرصيد الختامي: {closing} {company.base_currency}")
    output = BytesIO()
    document.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    response["Content-Disposition"] = f'attachment; filename="FINORA-party-{party.pk}-statement.docx"'
    return response


def _receivables_payables_aging(company, as_of_date):
    """Return open, posted invoice balances in currency-separated ageing buckets."""
    invoices = Invoice.objects.filter(
        company=company, status=Invoice.Status.ISSUED,
    ).select_related("party", "currency").prefetch_related("payments").order_by("party__name", "due_date", "issue_date")
    rows = []
    summary = {}
    bucket_names = ("current", "days_1_30", "days_31_60", "days_61_90", "over_90")
    for invoice in invoices:
        invoice_ref = f"FINORA-INVOICE-{invoice.pk}"
        if not JournalEntry.objects.filter(
            company=company, reference=invoice_ref, status=JournalEntry.Status.POSTED,
        ).exists():
            continue
        posted_paid = Decimal("0")
        for payment in invoice.payments.all():
            payment_ref = f"FINORA-PAYMENT-{payment.pk}"
            if JournalEntry.objects.filter(
                company=company, reference=payment_ref, status=JournalEntry.Status.POSTED,
            ).exists():
                posted_paid += payment.amount
        balance = invoice.grand_total - posted_paid
        if balance <= 0:
            continue
        due = invoice.due_date or invoice.issue_date
        days_overdue = max((as_of_date - due).days, 0)
        if days_overdue == 0:
            bucket = "current"
        elif days_overdue <= 30:
            bucket = "days_1_30"
        elif days_overdue <= 60:
            bucket = "days_31_60"
        elif days_overdue <= 90:
            bucket = "days_61_90"
        else:
            bucket = "over_90"
        kind = invoice.kind
        currency = invoice.currency.code
        key = (kind, currency)
        aggregate = summary.setdefault(key, {
            "kind": kind, "kind_label": invoice.get_kind_display(), "currency": currency,
            "count": 0, "total": Decimal("0"),
            **{name: Decimal("0") for name in bucket_names},
        })
        aggregate["count"] += 1
        aggregate["total"] += balance
        aggregate[bucket] += balance
        rows.append({
            "invoice": invoice, "party": invoice.party, "kind": kind,
            "kind_label": invoice.get_kind_display(), "currency": currency,
            "balance": balance, "due_date": due, "days_overdue": days_overdue,
            "bucket": bucket,
        })
    rows.sort(key=lambda row: (-row["days_overdue"], row["party"].name, row["invoice"].issue_date))
    return rows, sorted(summary.values(), key=lambda row: (row["kind"], row["currency"]))


@login_required
def receivables_payables_aging(request, company_id):
    company, _can_edit = _scope(request, company_id)
    as_of_raw = request.GET.get("as_of", "").strip()
    try:
        as_of_date = date.fromisoformat(as_of_raw) if as_of_raw else company_today(company)
    except ValueError:
        messages.error(request, "تاريخ التقرير غير صالح.")
        return redirect("sales:receivables_payables_aging", company_id=company.pk)
    rows, summary = _receivables_payables_aging(company, as_of_date)
    return render(request, "sales/aging_report.html", {
        "company": company, "rows": rows, "summary": summary,
        "as_of_date": as_of_date.isoformat(),
    })


@login_required
def receivables_payables_aging_export(request, company_id, file_type):
    company, _can_edit = _scope(request, company_id)
    try:
        as_of_date = date.fromisoformat(request.GET.get("as_of", "").strip()) if request.GET.get("as_of") else company_today(company)
    except ValueError:
        return HttpResponse("تاريخ التقرير غير صالح.", status=400)
    rows, summary = _receivables_payables_aging(company, as_of_date)
    if file_type == "excel":
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "أعمار الذمم"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["FINORA — أعمار الذمم المدينة والدائنة"])
        sheet.append(["الشركة", company.name])
        sheet.append(["حتى تاريخ", as_of_date.isoformat()])
        sheet.append([])
        sheet.append(["النوع", "العملة", "عدد الفواتير", "غير متأخر", "1–30", "31–60", "61–90", "أكثر من 90", "الإجمالي"])
        for item in summary:
            sheet.append([item["kind_label"], item["currency"], item["count"], item["current"], item["days_1_30"], item["days_31_60"], item["days_61_90"], item["over_90"], item["total"]])
        sheet.append([])
        sheet.append(["النوع", "رقم الفاتورة", "الطرف", "تاريخ الفاتورة", "الاستحقاق", "أيام التأخير", "العملة", "الرصيد"])
        for row in rows:
            sheet.append([row["kind_label"], row["invoice"].number or row["invoice"].pk, row["party"].name, row["invoice"].issue_date, row["due_date"], row["days_overdue"], row["currency"], row["balance"]])
        sheet.freeze_panes = "A5"
        sheet.auto_filter.ref = sheet.dimensions
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-aging-{company.code}.xlsx"'
        return response
    if file_type == "word":
        document = Document()
        heading = document.add_heading(f"أعمار الذمم — {company.name}", level=0)
        _rtl_paragraph(heading)
        paragraph = document.add_paragraph(f"حتى تاريخ: {as_of_date.isoformat()}")
        _rtl_paragraph(paragraph)
        table = document.add_table(rows=1, cols=8)
        table.style = "Table Grid"
        headers = ["النوع", "الفاتورة", "الطرف", "الاستحقاق", "أيام التأخير", "العملة", "الرصيد", "الحالة"]
        for cell, label in zip(table.rows[0].cells, headers):
            cell.text = label
            for p in cell.paragraphs:
                _rtl_paragraph(p)
        for row in rows:
            values = [row["kind_label"], str(row["invoice"].number or row["invoice"].pk), row["party"].name, row["due_date"].isoformat(), str(row["days_overdue"]), row["currency"], str(row["balance"]), row["bucket"]]
            for cell, value in zip(table.add_row().cells, values):
                cell.text = value
                for p in cell.paragraphs:
                    _rtl_paragraph(p)
        output = BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-aging-{company.code}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)
