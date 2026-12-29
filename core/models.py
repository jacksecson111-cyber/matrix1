from django.conf import settings
from django.db import models
from django.db.models import Q

class Company(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=200)
    country = models.CharField(max_length=2, default="BE")
    base_currency = models.CharField(max_length=3, default="EUR")
    timezone = models.CharField(max_length=64, default="Europe/Brussels")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.code} — {self.name}"

class CompanyMembership(models.Model):
    OWNER = "owner"
    ADMIN = "admin"
    ACCOUNTANT = "accountant"
    VIEWER = "viewer"
    ROLE_CHOICES = [
        (OWNER, "مالك"), (ADMIN, "مدير"),
        (ACCOUNTANT, "محاسب"), (VIEWER, "مشاهد"),
    ]
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="finora_memberships")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=VIEWER)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "user"], name="finora_unique_company_user"),
        ]
        ordering = ["company__name", "user__username"]

    def __str__(self):
        return f"{self.user} / {self.company} ({self.role})"
