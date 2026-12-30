from django.contrib import admin
from .models import Invoice, InvoiceLine, Payment, InvoiceAccountingProfile


class InvoiceLineInline(admin.TabularInline):
    model = InvoiceLine
    extra = 0
    can_delete = False


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("id", "company", "kind", "number", "party", "issue_date", "grand_total", "currency", "status")
    list_filter = ("company", "kind", "status", "currency")
    search_fields = ("number", "party__name", "reference")
    readonly_fields = ("subtotal", "discount_total", "tax_total", "grand_total", "exchange_rate", "created_at", "updated_at")
    inlines = [InvoiceLineInline]


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "invoice", "payment_date", "amount", "reference")
    readonly_fields = ("invoice", "payment_date", "amount", "reference", "notes", "created_at")
    def has_add_permission(self, request):
        return False
    def has_change_permission(self, request, obj=None):
        return False
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(InvoiceAccountingProfile)
class InvoiceAccountingProfileAdmin(admin.ModelAdmin):
    list_display = ("company", "receivable_account", "payable_account", "sales_revenue_account", "purchase_expense_account", "updated_at")
    list_select_related = ("company",)
