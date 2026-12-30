from django.contrib import admin
from .models import Item, StockBalance, StockMovement, Warehouse


@admin.register(Item)
class ItemAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "kind", "is_active")
    list_filter = ("kind", "is_active", "company")
    search_fields = ("code", "barcode", "name")


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "branch", "is_active")
    list_filter = ("company", "is_active")


@admin.register(StockBalance)
class StockBalanceAdmin(admin.ModelAdmin):
    list_display = ("company", "warehouse", "item", "quantity")
    list_filter = ("company", "warehouse")


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = ("movement_date", "company", "warehouse", "item", "direction", "quantity", "status")
    list_filter = ("company", "direction", "status")
    readonly_fields = ("posted_by", "posted_at")
