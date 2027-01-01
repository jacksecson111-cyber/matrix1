from decimal import Decimal, ROUND_HALF_UP
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from .models import JournalEntry, JournalLine, FiscalYear, AccountingPeriod
from currencies.models import Currency, CompanyCurrency, ExchangeRate
from audit.models import AuditLog


def _round(value, places):
    return Decimal(value).quantize(Decimal("1").scaleb(-places), rounding=ROUND_HALF_UP)


def _assert_open(entry):
    if entry.status != JournalEntry.Status.DRAFT:
        raise ValidationError("لا يمكن تعديل قيد مرحّل.")
    if entry.fiscal_year.company_id != entry.company_id:
        raise ValidationError("السنة المالية لا تتبع الشركة.")
    if entry.period.fiscal_year_id != entry.fiscal_year_id:
        raise ValidationError("الفترة لا تتبع السنة المالية.")
    if entry.fiscal_year.status != FiscalYear.Status.OPEN or entry.period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError("السنة المالية أو الفترة مغلقة.")
    if not (entry.fiscal_year.start_date <= entry.entry_date <= entry.fiscal_year.end_date):
        raise ValidationError("تاريخ القيد خارج السنة المالية.")
    if not (entry.period.start_date <= entry.entry_date <= entry.period.end_date):
        raise ValidationError("تاريخ القيد خارج الفترة.")


@transaction.atomic
def add_journal_line(entry_id, account_id, debit=0, credit=0, currency_id=None, exchange_rate=None, description="", party_id=None, use_rate_override=False):
    entry = JournalEntry.objects.select_for_update().select_related("company", "fiscal_year", "period").get(pk=entry_id)
    _assert_open(entry)
    account = entry.company.accounts.filter(pk=account_id, is_active=True, is_group=False, allow_entries=True).first()
    if account is None:
        raise ValidationError("الحساب غير متاح لهذه الشركة.")
    base_currency = Currency.objects.filter(code=entry.company.base_currency, is_active=True).first()
    if base_currency is None:
        raise ValidationError("العملة الأساسية للشركة غير موجودة في كتالوج العملات.")
    currency = base_currency if currency_id in (None, "") else Currency.objects.filter(pk=currency_id, is_active=True).first()
    if currency is None:
        raise ValidationError("العملة غير موجودة أو غير نشطة.")
    if currency.pk != base_currency.pk and not CompanyCurrency.objects.filter(company=entry.company, currency=currency, is_enabled=True).exists():
        raise ValidationError("العملة غير مفعلة لهذه الشركة.")
    debit, credit = Decimal(str(debit or 0)), Decimal(str(credit or 0))
    if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
        raise ValidationError("أدخل مبلغاً مديناً أو دائناً موجباً، وليس كليهما.")
    if currency.pk == base_currency.pk:
        rate = Decimal("1")
    else:
        if use_rate_override:
            if exchange_rate in (None, ""):
                raise ValidationError("سعر الصرف المحفوظ للمعاملة مطلوب.")
            rate = Decimal(str(exchange_rate))
            if rate <= 0:
                raise ValidationError("سعر الصرف المحفوظ للمعاملة يجب أن يكون موجباً.")
        else:
            stored_rate = ExchangeRate.objects.filter(
                company=entry.company,
                from_currency=currency,
                to_currency=base_currency,
                effective_date__lte=entry.entry_date,
            ).order_by("-effective_date", "-id").first()
            if stored_rate is None:
                raise ValidationError(
                    f"لا يوجد سعر صرف مسجل للعملة {currency.code} مقابل {base_currency.code} "
                    f"في تاريخ القيد أو قبله ({entry.entry_date}). أضف السعر أولاً من إعدادات العملات."
                )
            rate = stored_rate.rate
            if exchange_rate not in (None, "") and Decimal(str(exchange_rate)) != rate:
                raise ValidationError("سعر الصرف المدخل لا يطابق السعر المعتمد المسجل للشركة في تاريخ القيد.")
    if debit:
        debit = _round(debit, currency.decimal_places)
        base_debit = _round(debit * rate, base_currency.decimal_places)
        base_credit = Decimal("0")
        credit = Decimal("0")
    else:
        credit = _round(credit, currency.decimal_places)
        base_credit = _round(credit * rate, base_currency.decimal_places)
        base_debit = Decimal("0")
        debit = Decimal("0")
    party = None
    if party_id not in (None, ""):
        from parties.models import Party
        party = Party.objects.filter(pk=party_id, company=entry.company).first()
        if party is None:
            raise ValidationError("الطرف غير متاح لهذه الشركة.")
    line = JournalLine(entry=entry, account=account, party=party, currency=currency, exchange_rate=rate, debit=debit, credit=credit, base_debit=base_debit, base_credit=base_credit, description=description)
    line.full_clean()
    line.save()
    return line


@transaction.atomic
def post_journal_entry(entry_id, user):
    entry = JournalEntry.objects.select_for_update().select_related("company", "fiscal_year", "period").get(pk=entry_id)
    _assert_open(entry)
    lines = list(entry.lines.select_related("account", "currency").order_by("pk"))
    if len(lines) < 2:
        raise ValidationError("لا يمكن ترحيل قيد يحتوي على أقل من سطرين.")
    for line in lines:
        if line.account.company_id != entry.company_id or line.account.is_group or not line.account.allow_entries:
            raise ValidationError("يوجد حساب غير صالح أو تابع لشركة أخرى داخل القيد.")
        if line.currency_id and not line.currency.is_active:
            raise ValidationError("يوجد سطر يستخدم عملة غير نشطة.")
        line.full_clean()
    debit = sum((line.base_debit for line in lines), Decimal("0"))
    credit = sum((line.base_credit for line in lines), Decimal("0"))
    if debit <= 0 or debit != credit:
        raise ValidationError(f"القيد غير متوازن: المدين {debit} والدائن {credit}.")
    FiscalYear.objects.select_for_update().get(pk=entry.fiscal_year_id)
    number = JournalEntry.objects.filter(company=entry.company, fiscal_year=entry.fiscal_year, entry_number__isnull=False).aggregate(v=Max("entry_number"))["v"] or 0
    entry.entry_number = number + 1
    entry.status = JournalEntry.Status.POSTED
    entry.posted_at = timezone.now()
    entry.posted_by = user
    entry.save(update_fields=["entry_number", "status", "posted_at", "posted_by", "updated_at"])
    AuditLog.objects.create(
        company=entry.company,
        user=user,
        action=AuditLog.Action.POST,
        entity_type="JournalEntry",
        object_id=str(entry.pk),
        object_label=str(entry),
        changes={"entry_number": entry.entry_number, "base_debit": str(debit), "base_credit": str(credit)},
        reason="ترحيل قيد يومية",
    )
    return entry
