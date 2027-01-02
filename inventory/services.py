from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from currencies.models import Currency, ExchangeRate
from audit.models import AuditLog
from .models import Item, StockBalance, StockMovement, Warehouse


def _money(value, places):
    return Decimal(value).quantize(Decimal("1").scaleb(-places), rounding=ROUND_HALF_UP)


def _base_cost(movement):
    base = Currency.objects.filter(
        code=movement.company.base_currency, is_active=True
    ).first()
    if base is None:
        raise ValidationError("العملة الأساسية للشركة غير موجودة أو غير نشطة.")
    if movement.exchange_rate_override is not None:
        return movement.exchange_rate_override, base
    if movement.currency_id == base.pk:
        return Decimal("1"), base
    rate = ExchangeRate.objects.filter(
        company_id=movement.company_id,
        from_currency_id=movement.currency_id,
        to_currency=base,
        effective_date__lte=movement.movement_date,
    ).order_by("-effective_date", "-id").first()
    if rate is None:
        raise ValidationError(
            f"لا يوجد سعر صرف {movement.currency.code} مقابل {base.code} "
            f"في تاريخ الحركة أو قبله ({movement.movement_date})."
        )
    return rate.rate, base


@transaction.atomic
def post_stock_movement(*, movement_id, user):
    movement = StockMovement.objects.select_for_update().select_related(
        "company", "currency"
    ).get(pk=movement_id)
    if movement.status == StockMovement.Status.POSTED:
        return movement
    if movement.status != StockMovement.Status.DRAFT:
        raise ValidationError("حالة حركة المخزون غير صالحة.")
    if movement.direction not in (
        StockMovement.Direction.IN, StockMovement.Direction.OUT,
        StockMovement.Direction.ADJUSTMENT,
    ):
        raise ValidationError("اتجاه حركة المخزون غير صالح.")

    # Serialize the first balance creation and all movements for this stock key.
    warehouse = Warehouse.objects.select_for_update().get(
        pk=movement.warehouse_id, company_id=movement.company_id
    )
    item = Item.objects.select_for_update().get(
        pk=movement.item_id, company_id=movement.company_id
    )
    if not warehouse.is_active or not item.is_active:
        raise ValidationError("المستودع أو الصنف غير نشط.")
    if not item.track_stock or item.kind != Item.Kind.PRODUCT:
        raise ValidationError("هذا الصنف لا يتتبع المخزون.")
    if not movement.currency.is_active:
        raise ValidationError("عملة حركة المخزون غير نشطة.")
    if movement.currency.code != movement.company.base_currency:
        from currencies.models import CompanyCurrency
        if not CompanyCurrency.objects.filter(
            company_id=movement.company_id,
            currency_id=movement.currency_id,
            is_enabled=True,
        ).exists():
            raise ValidationError("عملة حركة المخزون غير مفعلة لهذه الشركة.")

    balance, _ = StockBalance.objects.select_for_update().get_or_create(
        company=movement.company, warehouse=warehouse, item=item,
    )
    quantity = movement.quantity
    rate, base_currency = _base_cost(movement)
    places = base_currency.decimal_places

    if movement.direction == StockMovement.Direction.OUT:
        if balance.quantity < quantity:
            raise ValidationError("الرصيد المخزني غير كافٍ لإتمام الإخراج.")
        valuation_unit_cost = balance.average_unit_cost
        valuation_total = (
            balance.inventory_value if quantity == balance.quantity
            else _money(quantity * valuation_unit_cost, places)
        )
        new_quantity = balance.quantity - quantity
        new_value = _money(balance.inventory_value - valuation_total, places)
        if new_value < 0 and abs(new_value) <= Decimal("1").scaleb(-places):
            new_value = Decimal("0")
        if new_value < 0:
            raise ValidationError("تعذر تقييم الإخراج دون جعل قيمة المخزون سالبة.")
        balance.quantity = new_quantity
        balance.inventory_value = new_value
        balance.average_unit_cost = (
            _money(new_value / new_quantity, 6) if new_quantity else Decimal("0")
        )
    else:
        valuation_unit_cost = _money(movement.unit_cost * rate, 6)
        valuation_total = _money(quantity * valuation_unit_cost, places)
        new_quantity = balance.quantity + quantity
        new_value = _money(balance.inventory_value + valuation_total, places)
        balance.quantity = new_quantity
        balance.inventory_value = new_value
        balance.average_unit_cost = _money(new_value / new_quantity, 6)

    balance.save(update_fields=[
        "quantity", "average_unit_cost", "inventory_value", "updated_at"
    ])
    movement.valuation_exchange_rate = rate
    movement.valuation_unit_cost = valuation_unit_cost
    movement.valuation_total = valuation_total
    movement.status = StockMovement.Status.POSTED
    movement._posting_authorized = True
    movement.posted_by = user
    movement.posted_at = timezone.now()
    movement.save(update_fields=[
        "valuation_exchange_rate", "valuation_unit_cost", "valuation_total",
        "status", "posted_by", "posted_at",
    ])
    AuditLog.objects.create(
        company=movement.company, user=user, action=AuditLog.Action.POST,
        entity_type="StockMovement", object_id=str(movement.pk),
        object_label=f"{movement.item.code} — {movement.warehouse.code}",
        changes={
            "status": {"old": StockMovement.Status.DRAFT, "new": StockMovement.Status.POSTED},
            "direction": movement.direction,
            "quantity": str(movement.quantity),
            "currency": movement.currency.code,
            "valuation_exchange_rate": str(rate),
            "valuation_unit_cost": str(valuation_unit_cost),
            "valuation_total": str(valuation_total),
            "balance_quantity": str(balance.quantity),
            "balance_inventory_value": str(balance.inventory_value),
        },
        reason="ترحيل حركة مخزون وتحديث متوسط التكلفة المرجح",
    )
    return movement
