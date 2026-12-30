from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import Item, StockBalance, StockMovement


@transaction.atomic
def post_stock_movement(*, movement_id, user):
    movement = StockMovement.objects.select_for_update().select_related(
        "company", "warehouse", "item"
    ).get(pk=movement_id)
    if movement.status == StockMovement.Status.POSTED:
        return movement
    if movement.status != StockMovement.Status.DRAFT:
        raise ValidationError("حالة حركة المخزون غير صالحة.")
    if not movement.warehouse.is_active or not movement.item.is_active:
        raise ValidationError("المستودع أو الصنف غير نشط.")
    if not movement.item.track_stock or movement.item.kind != Item.Kind.PRODUCT:
        raise ValidationError("هذا الصنف لا يتتبع المخزون.")

    balance, _ = StockBalance.objects.select_for_update().get_or_create(
        company=movement.company,
        warehouse=movement.warehouse,
        item=movement.item,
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
