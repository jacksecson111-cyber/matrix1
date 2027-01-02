from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q

from core.models import Company, Branch
from currencies.models import Currency


class Warehouse(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="warehouses")
    branch = models.ForeignKey(Branch, on_delete=models.PROTECT, null=True, blank=True, related_name="warehouses")
    code = models.CharField(max_length=30)
    name = models.CharField(max_length=150)
    address = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["company_id", "code"]
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="inventory_unique_warehouse_code")]

    def clean(self):
        super().clean()
        if self.branch_id and self.company_id and self.branch.company_id != self.company_id:
            raise ValidationError({"branch": "الفرع يجب أن يتبع الشركة نفسها."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} - {self.name}"


class Item(models.Model):
    class Kind(models.TextChoices):
        PRODUCT = "product", "صنف مخزني"
        SERVICE = "service", "خدمة"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="inventory_items")
    code = models.CharField(max_length=50)
    barcode = models.CharField(max_length=100, blank=True)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.PRODUCT)
    unit_name = models.CharField(max_length=40, default="قطعة")
    track_stock = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["company_id", "code"]
        constraints = [
            models.UniqueConstraint(fields=["company", "code"], name="inventory_unique_item_code"),
            models.UniqueConstraint(fields=["company", "barcode"], condition=~Q(barcode=""), name="inventory_unique_item_barcode"),
            models.CheckConstraint(condition=Q(kind="product", track_stock=True) | Q(kind="service", track_stock=False), name="inventory_service_not_stock_tracked"),
        ]

    def clean(self):
        super().clean()
        if self.kind == self.Kind.SERVICE:
            self.track_stock = False
        if self.kind == self.Kind.PRODUCT and not self.track_stock:
            raise ValidationError({"track_stock": "الأصناف المخزنية يجب أن تتبع كمياتها."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} - {self.name}"


class StockBalance(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="stock_balances")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="balances")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="balances")
    quantity = models.DecimalField(max_digits=20, decimal_places=4, default=Decimal("0"))
    average_unit_cost = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    inventory_value = models.DecimalField(max_digits=24, decimal_places=4, default=Decimal("0"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["warehouse", "item"], name="inventory_unique_warehouse_item_balance"),
            models.CheckConstraint(condition=Q(quantity__gte=0), name="inventory_stock_balance_nonnegative"),
            models.CheckConstraint(condition=Q(average_unit_cost__gte=0) & Q(inventory_value__gte=0), name="inventory_stock_balance_values_nonnegative"),
            models.CheckConstraint(condition=Q(quantity__gt=0) | Q(inventory_value=0, average_unit_cost=0), name="inventory_empty_balance_zero_value"),
        ]

    def clean(self):
        super().clean()
        if self.warehouse_id and self.company_id != self.warehouse.company_id:
            raise ValidationError({"warehouse": "المستودع لا يتبع الشركة المحددة."})
        if self.item_id and self.company_id != self.item.company_id:
            raise ValidationError({"item": "الصنف لا يتبع الشركة المحددة."})
        if self.warehouse_id and self.item_id and self.warehouse.company_id != self.item.company_id:
            raise ValidationError("يجب أن يتبع المستودع والصنف الشركة نفسها.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class StockMovement(models.Model):
    class Direction(models.TextChoices):
        IN = "in", "إدخال"
        OUT = "out", "إخراج"
        ADJUSTMENT = "adjustment", "تسوية موجبة"

    class Status(models.TextChoices):
        DRAFT = "draft", "مسودة"
        POSTED = "posted", "مرحّلة"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="stock_movements")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="movements")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="movements")
    movement_date = models.DateField()
    direction = models.CharField(max_length=12, choices=Direction.choices)
    quantity = models.DecimalField(max_digits=20, decimal_places=4)
    unit_cost = models.DecimalField(max_digits=20, decimal_places=4, default=Decimal("0"))
    valuation_exchange_rate = models.DecimalField(max_digits=24, decimal_places=10, default=Decimal("1"))
    exchange_rate_override = models.DecimalField(max_digits=24, decimal_places=10, null=True, blank=True)
    valuation_unit_cost = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    valuation_total = models.DecimalField(max_digits=24, decimal_places=4, default=Decimal("0"))
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="stock_movements")
    reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_stock_movements")
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="posted_stock_movements")
    posted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-movement_date", "-id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0), name="inventory_movement_quantity_positive"),
            models.CheckConstraint(condition=Q(unit_cost__gte=0), name="inventory_movement_cost_nonnegative"),
            models.CheckConstraint(condition=Q(valuation_exchange_rate__gt=0) & Q(valuation_unit_cost__gte=0) & Q(valuation_total__gte=0), name="inventory_movement_valuation_nonnegative"),
            models.CheckConstraint(condition=Q(exchange_rate_override__isnull=True) | Q(exchange_rate_override__gt=0), name="inventory_movement_exchange_override_positive"),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.warehouse_id and self.company_id and self.warehouse.company_id != self.company_id:
            errors["warehouse"] = "المستودع لا يتبع الشركة نفسها."
        if self.item_id and self.company_id and self.item.company_id != self.company_id:
            errors["item"] = "الصنف لا يتبع الشركة نفسها."
        if self.item_id and self.item.kind != Item.Kind.PRODUCT:
            errors["item"] = "لا يمكن إنشاء حركة مخزون لخدمة."
        if self.currency_id and self.company_id:
            from currencies.models import CompanyCurrency
            if not self.currency.is_active:
                errors["currency"] = "عملة حركة المخزون غير نشطة."
            else:
                currency_allowed = self.currency.code == self.company.base_currency or CompanyCurrency.objects.filter(
                    company_id=self.company_id, currency_id=self.currency_id, is_enabled=True
                ).exists()
                if not currency_allowed:
                    errors["currency"] = "العملة غير مفعلة لهذه الشركة."
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        current = type(self).objects.select_for_update().filter(pk=self.pk).first() if self.pk else None
        if current and current.status == self.Status.POSTED:
            raise ValidationError("حركة المخزون المرحلة غير قابلة للتعديل.")
        if self.status == self.Status.POSTED and (not current or current.status != self.Status.POSTED) and not getattr(self, "_posting_authorized", False):
            raise ValidationError("لا يمكن ترحيل حركة المخزون مباشرة؛ استخدم خدمة الترحيل.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        if self.pk:
            current = type(self).objects.select_for_update().filter(pk=self.pk).first()
            if current and current.status == self.Status.POSTED:
                raise ValidationError("لا يمكن حذف حركة مخزون مرحلة.")
        return super().delete(*args, **kwargs)
