from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.db import models
from django.db.models import Q, F


class Currency(models.Model):
    code = models.CharField(max_length=3, unique=True, validators=[
        RegexValidator(regex=r"^[A-Z]{3}$", message="رمز العملة يجب أن يتكون من ثلاثة أحرف إنجليزية كبيرة.")
    ])
    name_ar = models.CharField(max_length=100)
    name_en = models.CharField(max_length=100, blank=True)
    symbol = models.CharField(max_length=10, blank=True)
    decimal_places = models.PositiveSmallIntegerField(default=2, validators=[
        MinValueValidator(0), MaxValueValidator(4)
    ])
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "عملة"
        verbose_name_plural = "كتالوج العملات"

    def __str__(self):
        return f"{self.code} — {self.name_ar}"


class CompanyCurrency(models.Model):
    company = models.ForeignKey("core.Company", on_delete=models.CASCADE, related_name="enabled_currencies")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="company_settings")
    is_enabled = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["company_id", "currency__code"]
        constraints = [
            models.UniqueConstraint(fields=["company", "currency"], name="unique_company_currency"),
            models.UniqueConstraint(fields=["company"], condition=Q(is_default=True), name="one_default_currency_per_company"),
        ]

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.is_default and not self.is_enabled:
            raise ValidationError({"is_default": "لا يمكن جعل عملة معطلة هي العملة الأساسية للشركة."})
        if self.is_default and self.company_id and self.currency_id:
            company = self.company
            if self.currency.code != company.base_currency:
                raise ValidationError({"currency": "العملة الأساسية المحددة يجب أن تطابق العملة الأساسية المسجلة للشركة."})


class ExchangeRate(models.Model):
    SOURCE_CHOICES = [
        ("manual", "إدخال يدوي"),
        ("official", "مصدر رسمي"),
        ("provider", "مزود أسعار"),
        ("other", "مصدر آخر"),
    ]
    company = models.ForeignKey("core.Company", on_delete=models.CASCADE, related_name="exchange_rates")
    from_currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="rates_from")
    to_currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="rates_to")
    rate = models.DecimalField(max_digits=24, decimal_places=10, validators=[MinValueValidator(0.0000000001)])
    effective_date = models.DateField()
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default="manual")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-effective_date"]
        constraints = [
            models.UniqueConstraint(fields=["company", "from_currency", "to_currency", "effective_date"], name="unique_company_exchange_rate_per_day"),
            models.CheckConstraint(condition=Q(rate__gt=0), name="exchange_rate_must_be_positive"),
            models.CheckConstraint(condition=~Q(from_currency=F("to_currency")), name="exchange_currencies_must_differ"),
        ]

    def clean(self):
        super().clean()
        if self.from_currency_id == self.to_currency_id:
            raise ValidationError("العملة إلى نفسها سعرها يساوي 1 ولا تحتاج إلى سجل سعر صرف.")
        enabled = CompanyCurrency.objects.filter(company_id=self.company_id, is_enabled=True)
        if not enabled.filter(currency_id=self.from_currency_id).exists():
            raise ValidationError({"from_currency": "العملة المصدر غير مفعلة لهذه الشركة."})
        if not enabled.filter(currency_id=self.to_currency_id).exists():
            raise ValidationError({"to_currency": "العملة الهدف غير مفعلة لهذه الشركة."})

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("سجل سعر الصرف تاريخي وثابت؛ أضف سجلاً جديداً بتاريخ سريان جديد بدلاً من تعديله.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("لا يمكن حذف سجل سعر صرف تاريخي. أضف تصحيحاً بسجل جديد بدلاً من الحذف.")

    def __str__(self):
        return f"{self.company} | {self.from_currency.code} → {self.to_currency.code}: {self.rate}"
