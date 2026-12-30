from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import Item, StockBalance, StockMovement, Warehouse


@transaction.atomic
def post_stock_movement(*, movement_id, user):
    movement = StockMovement.objects.select_for_update().select_related(
        "company"
    ).get(pk=movement_id)
    if movement.status == StockMovement.Status.POSTED:
        return movement
    if movement.status != StockMovement.Status.DRAFT:
        raise ValidationError("حالة حركة المخزون غير صالحة.")

    # Lock the parent rows before creating a possibly-missing balance row.
    # This serializes first receipts/issues for the same warehouse/item pair
    # and avoids a race around StockBalance.get_or_create().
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

    balance, _ = StockBalance.objects.select_for_update().get_or_create(
        company=movement.company,
        warehouse=warehouse,
        item=item,
    )
    quantity = movement.quantity
    if movement.direction == StockMovement.Direction.OUT:
        if balance.quantity < quantity:
            raise ValidationError("الرصيد المخزني غير كافٍ لإتمام الإخراج.")
        StockBalance.objects.filter(pk=balance.pk).update(quantity=F("quantity") - quantity)
    else:
        StockBalance.objects.filter(pk=balance.pk).update(quantity=F("quantity") + quantity)

    movement.status = StockMovement.Status.POSTED
    movement.posted_by = user
    movement.posted_at = timezone.now()
    movement.save(update_fields=["status", "posted_by", "posted_at"])
    return movement
