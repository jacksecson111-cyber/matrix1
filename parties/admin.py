from django.contrib import admin
from .models import Party

@admin.register(Party)
class PartyAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "company", "kind", "phone", "is_active")
    list_filter = ("company", "kind", "is_active")
    search_fields = ("code", "name", "tax_number", "email")
