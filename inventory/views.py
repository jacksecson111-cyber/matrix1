from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Sum
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date

from core.models import Company, CompanyMembership, Branch
from core.utils import company_today
from currencies.models import Currency
from .models import Item, Warehouse, StockBalance, StockMovement
from .services import post_stock_movement

EDITOR_ROLES = {CompanyMembership.OWNER, CompanyMembership.ADMIN, CompanyMembership.ACCOUNTANT}


def _scope(request, company_id):
    company = get_object_or_404(Company, pk=company_id, is_active=True)
    membership = None if request.user.is_superuser else CompanyMembership.objects.filter(
        company=company, user=request.user, is_active=True
    ).first()
    if not request.user.is_superuser and membership is None:
        raise Http404
    return company, membership


def _can_edit(request, membership):
    return request.user.is_superuser or (membership is not None and membership.role in EDITOR_ROLES)


def _currencies(company):
    from django.db.models import Q
    return Currency.objects.filter(is_active=True).filter(
        Q(code=company.base_currency) |
        Q(company_settings__company=company, company_settings__is_enabled=True)
    ).distinct().order_by("code")


@login_required
def inventory_home(request, company_id):
    company, membership = _scope(request, company_id)
    balances = StockBalance.objects.filter(company=company).select_related("warehouse", "item").order_by("warehouse__code", "item__code")
    movements = StockMovement.objects.filter(company=company).select_related(
        "warehouse", "item", "currency", "created_by", "posted_by"
    )[:100]
    return render(request, "inventory/home.html", {
        "company": company, "balances": balances, "movements": movements,
        "warehouses": Warehouse.objects.filter(company=company),
        "items": Item.objects.filter(company=company),
        "can_edit": _can_edit(request, membership),
    })


@login_required
def item_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    if request.method == "POST":
        try:
            kind = request.POST.get("kind", Item.Kind.PRODUCT)
            item = Item(
                company=company, code=request.POST.get("code", "").strip(),
                barcode=request.POST.get("barcode", "").strip(),
                name=request.POST.get("name", "").strip(),
                description=request.POST.get("description", "").strip(),
                kind=kind, unit_name=request.POST.get("unit_name", "قطعة").strip() or "قطعة",
                track_stock=(kind == Item.Kind.PRODUCT),
            )
            item.save()
            messages.success(request, "تم حفظ الصنف.")
            return redirect("inventory:home", company_id=company.pk)
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "inventory/item_form.html", {"company": company})


@login_required
def warehouse_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    branches = Branch.objects.filter(company=company, is_active=True)
    if request.method == "POST":
        try:
            branch_id = request.POST.get("branch", "").strip()
            warehouse = Warehouse(
                company=company, code=request.POST.get("code", "").strip(),
                name=request.POST.get("name", "").strip(),
                address=request.POST.get("address", "").strip(),
                branch=branches.filter(pk=branch_id).first() if branch_id else None,
            )
            warehouse.save()
            messages.success(request, "تم إنشاء المستودع.")
            return redirect("inventory:home", company_id=company.pk)
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "inventory/warehouse_form.html", {"company": company, "branches": branches})


@login_required
def movement_create(request, company_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية العرض فقط.")
    warehouses = Warehouse.objects.filter(company=company, is_active=True)
    items = Item.objects.filter(company=company, is_active=True, kind=Item.Kind.PRODUCT)
    currencies = _currencies(company)
    if request.method == "POST":
        try:
            movement_date = parse_date(request.POST.get("movement_date", ""))
            if not movement_date:
                raise ValidationError("أدخل تاريخاً صحيحاً.")
            movement = StockMovement(
                company=company,
                warehouse=get_object_or_404(warehouses, pk=request.POST.get("warehouse")),
                item=get_object_or_404(items, pk=request.POST.get("item")),
                movement_date=movement_date,
                direction=request.POST.get("direction", ""),
                quantity=Decimal(request.POST.get("quantity", "0")),
                unit_cost=Decimal(request.POST.get("unit_cost", "0")),
                currency=get_object_or_404(currencies, pk=request.POST.get("currency")),
                reference=request.POST.get("reference", "").strip(),
                description=request.POST.get("description", "").strip(),
                created_by=request.user,
            )
            movement.save()
            messages.success(request, "حُفظت الحركة كمسودة. لن يتغير الرصيد قبل الترحيل.")
            return redirect("inventory:home", company_id=company.pk)
        except (ValidationError, ValueError, InvalidOperation, IntegrityError) as exc:
            messages.error(request, str(exc))
    return render(request, "inventory/movement_form.html", {
        "company": company, "warehouses": warehouses, "items": items,
        "currencies": currencies, "today": company_today(company).isoformat(),
    })


@login_required
def movement_post(request, company_id, movement_id):
    company, membership = _scope(request, company_id)
    if not _can_edit(request, membership):
        return HttpResponseForbidden("صلاحية الترحيل غير متاحة.")
    if request.method != "POST":
        return HttpResponse("طريقة الطلب غير مدعومة.", status=405)
    movement = get_object_or_404(StockMovement, pk=movement_id, company=company)
    try:
        post_stock_movement(movement_id=movement.pk, user=request.user)
        messages.success(request, "تم ترحيل الحركة وتحديث رصيد المستودع.")
    except (ValidationError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect("inventory:home", company_id=company.pk)


@login_required
def inventory_export(request, company_id, file_type):
    company, membership = _scope(request, company_id)
    balances = StockBalance.objects.filter(company=company).select_related("warehouse", "item").order_by("warehouse__code", "item__code")
    if file_type == "excel":
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "أرصدة المخزون"
        sheet.sheet_view.rightToLeft = True
        sheet.append(["المستودع", "رمز الصنف", "الصنف", "الوحدة", "الكمية", "متوسط التكلفة بالعملة الأساسية", "قيمة المخزون بالعملة الأساسية"])
        for row in balances:
            sheet.append([row.warehouse.name, row.item.code, row.item.name, row.item.unit_name, row.quantity, row.average_unit_cost, row.inventory_value])
        output = __import__("io").BytesIO()
        workbook.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="FINORA-inventory-{company.pk}.xlsx"'
        return response
    if file_type == "word":
        from docx import Document
        document = Document()
        document.add_heading("FINORA — أرصدة المخزون", 0)
        document.add_paragraph(f"الشركة: {company.name}")
        table = document.add_table(rows=1, cols=7)
        for cell, label in zip(table.rows[0].cells, ["المستودع", "رمز الصنف", "الصنف", "الوحدة", "الكمية", "متوسط التكلفة", "قيمة المخزون"]):
            cell.text = label
        for row in balances:
            cells = table.add_row().cells
            for cell, value in zip(cells, [row.warehouse.name, row.item.code, row.item.name, row.item.unit_name, str(row.quantity), str(row.average_unit_cost), str(row.inventory_value)]):
                cell.text = value
        output = __import__("io").BytesIO()
        document.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        response["Content-Disposition"] = f'attachment; filename="FINORA-inventory-{company.pk}.docx"'
        return response
    return HttpResponse("نوع التصدير غير مدعوم.", status=400)
