from django.contrib import admin
from .models import Company, CompanyMembership

@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "country", "base_currency", "is_active", "created_at")
    search_fields = ("code", "name")
    list_filter = ("country", "base_currency", "is_active")

@admin.register(CompanyMembership)
class CompanyMembershipAdmin(admin.ModelAdmin):
    list_display = ("company", "user", "role", "is_active")
    list_filter = ("company", "role", "is_active")
    search_fields = ("company__name", "user__username", "user__email")
