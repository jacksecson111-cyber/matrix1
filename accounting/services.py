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
    period = AccountingPeriod.objects.select_for_update().get(pk=entry.period_id)
    year = FiscalYear.objects.select_for_update().get(pk=entry.fiscal_year_id)
    entry.period = period
    entry.fiscal_year = year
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
    number = JournalEntry.objects.filter(company=entry.company, fiscal_year=entry.fiscal_year, entry_number__isnull=False).aggregate(v=Max("entry_number"))["v"] or 0
    entry.entry_number = number + 1
    entry.status = JournalEntry.Status.POSTED
    entry._posting_authorized = True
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



@transaction.atomic
def close_accounting_period(period_id, user):
    period = AccountingPeriod.objects.select_for_update().select_related("fiscal_year", "fiscal_year__company").get(pk=period_id)
    year = FiscalYear.objects.select_for_update().get(pk=period.fiscal_year_id)
    if year.status != FiscalYear.Status.OPEN:
        raise ValidationError("لا يمكن إقفال فترة تابعة لسنة مالية مغلقة.")
    if period.status == AccountingPeriod.Status.CLOSED:
        raise ValidationError("الفترة مغلقة بالفعل.")
    if JournalEntry.objects.filter(period=period, status=JournalEntry.Status.DRAFT).exists():
        raise ValidationError("لا يمكن إقفال الفترة لوجود قيود مسودة. رحّل القيود أو عالجها أولاً.")
    period.status = AccountingPeriod.Status.CLOSED
    period.save(update_fields=["status", "updated_at"])
    AuditLog.objects.create(
        company=year.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="AccountingPeriod", object_id=str(period.pk),
        object_label=f"{year.name} — {period.name}",
        changes={"status": {"old": AccountingPeriod.Status.OPEN, "new": AccountingPeriod.Status.CLOSED}},
        reason="إقفال فترة محاسبية",
    )
    return period


@transaction.atomic
def reopen_accounting_period(period_id, user):
    period = AccountingPeriod.objects.select_for_update().select_related("fiscal_year", "fiscal_year__company").get(pk=period_id)
    year = FiscalYear.objects.select_for_update().get(pk=period.fiscal_year_id)
    if year.status != FiscalYear.Status.OPEN:
        raise ValidationError("أعد فتح السنة المالية أولاً قبل إعادة فتح إحدى فتراتها.")
    if period.status != AccountingPeriod.Status.CLOSED:
        raise ValidationError("الفترة مفتوحة بالفعل.")
    later_closed = AccountingPeriod.objects.filter(
        fiscal_year=year, period_number__gt=period.period_number,
        status=AccountingPeriod.Status.CLOSED,
    ).exists()
    if later_closed:
        raise ValidationError("أعد فتح الفترات اللاحقة أولاً، بدءاً من آخر فترة.")
    period.status = AccountingPeriod.Status.OPEN
    period.save(update_fields=["status", "updated_at"])
    AuditLog.objects.create(
        company=year.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="AccountingPeriod", object_id=str(period.pk),
        object_label=f"{year.name} — {period.name}",
        changes={"status": {"old": AccountingPeriod.Status.CLOSED, "new": AccountingPeriod.Status.OPEN}},
        reason="إعادة فتح فترة محاسبية",
    )
    return period


@transaction.atomic
def close_fiscal_year(year_id, retained_earnings_account_id, user):
    from django.db.models import Sum
    from .models import Account
    year = FiscalYear.objects.select_related("company").get(pk=year_id)
    periods = list(
        AccountingPeriod.objects.select_for_update().filter(fiscal_year_id=year_id).order_by("period_number")
    )
    year = FiscalYear.objects.select_for_update().select_related("company").get(pk=year_id)
    if year.status != FiscalYear.Status.OPEN:
        raise ValidationError("السنة المالية مغلقة بالفعل.")
    if not periods:
        raise ValidationError("لا يمكن إقفال سنة مالية بلا فترات محاسبية.")
    final_period = periods[-1]
    if not (final_period.start_date <= year.end_date <= final_period.end_date):
        raise ValidationError("يجب أن تغطي آخر فترة تاريخ نهاية السنة المالية حتى يمكن إنشاء قيد الإقفال.")
    if final_period.status != AccountingPeriod.Status.OPEN:
        raise ValidationError("يجب أن تبقى آخر فترة مفتوحة حتى يمكن ترحيل قيد الإقفال.")
    if JournalEntry.objects.filter(fiscal_year=year, status=JournalEntry.Status.DRAFT).exists():
        raise ValidationError("لا يمكن إقفال السنة لوجود قيود مسودة. رحّل القيود أو عالجها أولاً.")
    retained = Account.objects.filter(
        pk=retained_earnings_account_id, company=year.company,
        account_type="equity", is_group=False, allow_entries=True, is_active=True,
    ).first()
    if retained is None:
        raise ValidationError("اختر حساب أرباح محتجزة نشطاً من نوع حقوق الملكية تابعاً لهذه الشركة.")
    base_currency = Currency.objects.filter(code=year.company.base_currency, is_active=True).first()
    if base_currency is None:
        raise ValidationError("العملة الأساسية للشركة غير موجودة أو غير نشطة.")

    balances = list(
        JournalLine.objects.filter(
            entry__company=year.company,
            entry__fiscal_year=year,
            entry__status=JournalEntry.Status.POSTED,
            account__account_type__in=["revenue", "expense"],
            account__is_group=False,
        ).values(
            "account_id", "account__account_type",
        ).annotate(
            debit_total=Sum("base_debit"), credit_total=Sum("base_credit"),
        ).order_by("account_id")
    )
    closing_lines = []
    net_profit = Decimal("0")
    for item in balances:
        debit_total = item["debit_total"] or Decimal("0")
        credit_total = item["credit_total"] or Decimal("0")
        if item["account__account_type"] == "revenue":
            balance = credit_total - debit_total
            net_profit += balance
            debit, credit = (balance, Decimal("0")) if balance > 0 else (Decimal("0"), -balance)
        else:
            balance = debit_total - credit_total
            net_profit -= balance
            debit, credit = (Decimal("0"), balance) if balance > 0 else (-balance, Decimal("0"))
        if debit or credit:
            closing_lines.append((item["account_id"], debit, credit))

    closing_entry = None
    if closing_lines:
        closing_entry = JournalEntry.objects.create(
            company=year.company, fiscal_year=year, period=final_period,
            entry_date=year.end_date,
            reference=f"FINORA-YEAR-CLOSE:{year.code}",
            description=f"قيد إقفال السنة المالية {year.name} وترحيل النتيجة إلى الأرباح المحتجزة",
        )
        for account_id, debit, credit in closing_lines:
            line = JournalLine(
                entry=closing_entry,
                account_id=account_id,
                currency=base_currency,
                exchange_rate=Decimal("1"),
                debit=debit, credit=credit,
                base_debit=debit, base_credit=credit,
                description="تصفير حساب نتيجة السنة",
            )
            line.full_clean()
            line.save()
        if net_profit > 0:
            retained_debit, retained_credit = Decimal("0"), net_profit
        elif net_profit < 0:
            retained_debit, retained_credit = -net_profit, Decimal("0")
        else:
            retained_debit = retained_credit = Decimal("0")
        if retained_debit or retained_credit:
            line = JournalLine(
                entry=closing_entry,
                account=retained, currency=base_currency,
                exchange_rate=Decimal("1"),
                debit=retained_debit, credit=retained_credit,
                base_debit=retained_debit, base_credit=retained_credit,
                description="ترحيل صافي نتيجة السنة إلى الأرباح المحتجزة",
            )
            line.full_clean()
            line.save()
        post_journal_entry(closing_entry.pk, user)

    for period in periods:
        if period.status != AccountingPeriod.Status.CLOSED:
            period.status = AccountingPeriod.Status.CLOSED
            period.save(update_fields=["status", "updated_at"])
    year.status = FiscalYear.Status.CLOSED
    year.save(update_fields=["status", "updated_at"])
    AuditLog.objects.create(
        company=year.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="FiscalYear", object_id=str(year.pk),
        object_label=year.name,
        changes={
            "status": {"old": FiscalYear.Status.OPEN, "new": FiscalYear.Status.CLOSED},
            "closing_entry_id": closing_entry.pk if closing_entry else None,
            "retained_earnings_account_id": retained.pk,
            "net_profit_transferred": str(net_profit),
        },
        reason="إقفال السنة المالية وترحيل نتيجتها",
    )
    return year, closing_entry


@transaction.atomic
def reopen_fiscal_year(year_id, user):
    year = FiscalYear.objects.select_for_update().select_related("company").get(pk=year_id)
    if year.status != FiscalYear.Status.CLOSED:
        raise ValidationError("السنة المالية مفتوحة بالفعل.")
    year.status = FiscalYear.Status.OPEN
    year.save(update_fields=["status", "updated_at"])
    AuditLog.objects.create(
        company=year.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="FiscalYear", object_id=str(year.pk),
        object_label=year.name,
        changes={"status": {"old": FiscalYear.Status.CLOSED, "new": FiscalYear.Status.OPEN}},
        reason="إعادة فتح السنة المالية",
    )
    return year
