from django.contrib import admin
from .models import Account, FiscalYear, AccountingPeriod, JournalEntry, JournalLine

@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "account_type", "is_group", "is_active")
    list_filter = ("company", "account_type", "is_active")
    search_fields = ("code", "name")

admin.site.register(FiscalYear)
admin.site.register(AccountingPeriod)
admin.site.register(JournalEntry)
admin.site.register(JournalLine)
