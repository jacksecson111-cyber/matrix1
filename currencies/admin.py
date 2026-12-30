from django.contrib import admin
from .models import Currency, CompanyCurrency, ExchangeRate

@admin.register(Currency)
class CurrencyAdmin(admin.ModelAdmin):
    list_display = ("code", "name_ar", "name_en", "decimal_places", "is_active")
    search_fields = ("code", "name_ar", "name_en")
    list_filter = ("is_active",)

@admin.register(CompanyCurrency)
class CompanyCurrencyAdmin(admin.ModelAdmin):
    list_display = ("company", "currency", "is_enabled", "is_default")
    list_filter = ("company", "is_enabled", "is_default")
    search_fields = ("company__name", "currency__code", "currency__name_ar")

@admin.register(ExchangeRate)
class ExchangeRateAdmin(admin.ModelAdmin):
    list_display = ("company", "from_currency", "to_currency", "rate", "effective_date", "source")
    list_filter = ("company", "source", "effective_date")
    search_fields = ("company__name", "from_currency__code", "to_currency__code")
    date_hierarchy = "effective_date"

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ("company", "from_currency", "to_currency", "rate", "effective_date", "source")
        return ()

    def has_delete_permission(self, request, obj=None):
        return False
