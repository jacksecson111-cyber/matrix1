from django.contrib import admin
from .models import AuditLog

@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "company", "user", "action", "entity_type", "object_label")
    list_filter = ("company", "action", "entity_type")
    search_fields = ("object_label", "object_id", "user__username")
    readonly_fields = ("company", "user", "action", "entity_type", "object_id", "object_label", "changes", "reason", "created_at")
    def has_add_permission(self, request):
        return False
    def has_change_permission(self, request, obj=None):
        return False
    def has_delete_permission(self, request, obj=None):
        return False
