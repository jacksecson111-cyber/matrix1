from datetime import date
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from core.models import Company, CompanyMembership
from currencies.models import CompanyCurrency, Currency, ExchangeRate
from parties.models import Party
from accounting.models import Account
from audit.models import AuditLog
from .models import InvoiceAccountingProfile
from .models import Invoice, InvoiceLine, Payment
from .services import post_invoice_to_journal, post_payment_to_journal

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
        "today": date.today().isoformat(),
    })


@login_required
def invoice_detail(request, company_id, invoice_id):
    company, can_edit = _scope(request, company_id)
    invoice = get_object_or_404(
        Invoice.objects.select_related("party", "currency"),
        pk=invoice_id, company=company,
    )
    editable = can_edit and invoice.status == Invoice.Status.DRAFT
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
                    tax_rate=Decimal(request.POST.get("tax_rate") or "0"),
                )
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
                    payment = Payment(
                        invoice=locked_invoice, payment_date=request.POST.get("payment_date", ""),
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
        "today": date.today().isoformat(),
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
                if not raw and field in {"output_tax_account", "input_tax_account", "cash_account"}:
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
    }
    account_fields = [
        {"name": field, "label": labels[field], "options": accounts[field],
         "selected_id": getattr(profile, f"{field}_id", None) if profile else None,
         "required": field not in {"output_tax_account", "input_tax_account", "cash_account"}}
        for field in expected
    ]
    return render(request, "sales/accounting_settings.html", {
        "company": company, "profile": profile, "account_fields": account_fields,
    })
