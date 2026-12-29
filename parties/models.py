from django.core.exceptions import ValidationError
from django.db import models

class Party(models.Model):
    class Kind(models.TextChoices):
        CUSTOMER = "customer", "عميل"
        SUPPLIER = "supplier", "مورد"
        BOTH = "both", "عميل ومورد"
    company = models.ForeignKey("core.Company", on_delete=models.PROTECT, related_name="parties")
    code = models.CharField(max_length=40)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    tax_number = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="unique_party_code_per_company")]

    def __str__(self):
        return f"{self.code} - {self.name}"
