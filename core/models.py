from django.conf import settings
from django.db import models
from django.db.models import Q

class Company(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=200)
    legal_name = models.CharField(max_length=250, blank=True)
    registration_number = models.CharField(max_length=100, blank=True)
    tax_number = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    country = models.CharField(max_length=2)
    base_currency = models.CharField(max_length=3)
    timezone = models.CharField(max_length=64)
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


class Branch(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="branches")
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=200)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    is_head_office = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["company__name", "code"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code"], name="unique_branch_code_per_company"),
            models.UniqueConstraint(fields=["company"], condition=Q(is_head_office=True), name="only_one_head_office_per_company"),
        ]

    def __str__(self):
        return f"{self.company.name} — {self.name}"
