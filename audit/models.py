from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

class AuditLog(models.Model):
    class Action(models.TextChoices):
        CREATE = "create", "إضافة"
        UPDATE = "update", "تعديل"
        POST = "post", "ترحيل"
    company = models.ForeignKey("core.Company", on_delete=models.PROTECT, related_name="audit_logs")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="finora_audit_logs")
    action = models.CharField(max_length=20, choices=Action.choices)
    entity_type = models.CharField(max_length=100)
    object_id = models.CharField(max_length=100)
    object_label = models.CharField(max_length=255)
    changes = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("سجل التدقيق غير قابل للتعديل.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("سجل التدقيق غير قابل للحذف.")
