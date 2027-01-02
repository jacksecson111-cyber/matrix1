from decimal import Decimal, ROUND_HALF_UP
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from accounting.models import FiscalYear, AccountingPeriod, JournalEntry
from accounting.services import add_journal_line, post_journal_entry
from audit.models import AuditLog
from currencies.models import Currency, ExchangeRate
from .models import CashTransaction, TreasuryAccountingProfile


@transaction.atomic
def post_cash_transaction(transaction_id, user):
    movement = CashTransaction.objects.select_for_update().select_related(
        "company", "treasury_account__gl_account", "treasury_account__currency",
        "counterpart_account", "party",
    ).get(pk=transaction_id)
    if movement.status != CashTransaction.Status.DRAFT:
        if movement.journal_entry_id and movement.journal_entry.status == JournalEntry.Status.POSTED:
            return movement.journal_entry
        raise ValidationError("حالة حركة الخزينة غير صالحة للترحيل.")
    movement.full_clean()
    if not movement.treasury_account.is_active:
        raise ValidationError("حساب الصندوق أو البنك غير نشط.")
    year = FiscalYear.objects.filter(
        company=movement.company, status=FiscalYear.Status.OPEN,
        start_date__lte=movement.transaction_date, end_date__gte=movement.transaction_date,
    ).first()
    if year is None:
        raise ValidationError("لا توجد سنة مالية مفتوحة تشمل تاريخ الحركة.")
    period = AccountingPeriod.objects.filter(
        fiscal_year=year, status=AccountingPeriod.Status.OPEN,
        start_date__lte=movement.transaction_date, end_date__gte=movement.transaction_date,
    ).first()
    if period is None:
        raise ValidationError("لا توجد فترة محاسبية مفتوحة تشمل تاريخ الحركة.")
    reference = f"FINORA-TREASURY-{movement.pk}"
    existing = JournalEntry.objects.filter(company=movement.company, reference=reference).first()
    if existing:
        if existing.status == JournalEntry.Status.POSTED:
            movement.journal_entry = existing
            movement.status = CashTransaction.Status.POSTED
            movement._posting_authorized = True
            movement.posted_by = user
            movement.posted_at = timezone.now()
            movement.save(update_fields=["journal_entry", "status", "posted_by", "posted_at", "updated_at"])
            return existing
        raise ValidationError("يوجد قيد سابق غير مرحّل لهذه الحركة؛ راجعه قبل المتابعة.")
    entry = JournalEntry(
        company=movement.company, fiscal_year=year, period=period,
        entry_date=movement.transaction_date, reference=reference,
        description=f"{movement.get_direction_display()} — {movement.description}",
    )
    entry.full_clean()
    entry.save()
    currency_id = movement.treasury_account.currency_id
    if movement.direction == CashTransaction.Direction.RECEIPT:
        add_journal_line(entry.pk, movement.treasury_account.gl_account_id,
                         debit=movement.amount, currency_id=currency_id,
                         description="إيداع في الصندوق أو البنك")
        add_journal_line(entry.pk, movement.counterpart_account_id,
                         credit=movement.amount, currency_id=currency_id,
                         description=movement.description, party_id=movement.party_id)
    else:
        add_journal_line(entry.pk, movement.counterpart_account_id,
                         debit=movement.amount, currency_id=currency_id,
                         description=movement.description, party_id=movement.party_id)
        add_journal_line(entry.pk, movement.treasury_account.gl_account_id,
                         credit=movement.amount, currency_id=currency_id,
                         description="سحب من الصندوق أو البنك")
    posted = post_journal_entry(entry.pk, user)
    movement.journal_entry = posted
    movement.status = CashTransaction.Status.POSTED
    movement._posting_authorized = True
    movement.posted_by = user
    movement.posted_at = timezone.now()
    movement.save(update_fields=["journal_entry", "status", "posted_by", "posted_at", "updated_at"])
    AuditLog.objects.create(
        company=movement.company, user=user, action=AuditLog.Action.POST,
        entity_type="CashTransaction", object_id=str(movement.pk),
        object_label=str(movement), changes={"journal_entry": posted.pk, "amount": str(movement.amount), "direction": movement.direction},
        reason="ترحيل حركة صندوق أو بنك إلى اليومية",
    )
    return posted


def _treasury_rate(company, currency, base_currency, effective_date):
    if currency.pk == base_currency.pk:
        return Decimal("1")
    stored = ExchangeRate.objects.filter(
        company=company, from_currency=currency, to_currency=base_currency,
        effective_date__lte=effective_date,
    ).order_by("-effective_date", "-id").first()
    if stored is None:
        raise ValidationError(
            f"لا يوجد سعر صرف {currency.code} مقابل {base_currency.code} في تاريخ التحويل أو قبله."
        )
    return stored.rate


def _currency_round(value, currency):
    return Decimal(value).quantize(
        Decimal("1").scaleb(-currency.decimal_places), rounding=ROUND_HALF_UP
    )


@transaction.atomic
def post_treasury_transfer(transfer_id, user):
    from .models import TreasuryTransfer

    transfer = TreasuryTransfer.objects.select_for_update().select_related(
        "company", "source_account__gl_account", "source_account__currency",
        "destination_account__gl_account", "destination_account__currency",
    ).get(pk=transfer_id)
    if transfer.status != TreasuryTransfer.Status.DRAFT:
        if transfer.journal_entry_id and transfer.journal_entry.status == JournalEntry.Status.POSTED:
            return transfer.journal_entry
        raise ValidationError("حالة التحويل غير صالحة للترحيل.")
    transfer.full_clean()
    if not transfer.source_account.is_active or not transfer.destination_account.is_active:
        raise ValidationError("حسابا التحويل يجب أن يكونا نشطين.")
    base_currency = Currency.objects.filter(code=transfer.company.base_currency, is_active=True).first()
    if base_currency is None:
        raise ValidationError("العملة الأساسية للشركة غير موجودة أو غير نشطة.")
    source_currency = transfer.source_account.currency
    destination_currency = transfer.destination_account.currency
    source_rate = _treasury_rate(transfer.company, source_currency, base_currency, transfer.transfer_date)
    destination_rate = _treasury_rate(transfer.company, destination_currency, base_currency, transfer.transfer_date)
    if source_rate <= 0 or destination_rate <= 0:
        raise ValidationError("أسعار الصرف يجب أن تكون موجبة.")
    # Convert through the company's base currency and round to destination precision.
    destination_amount = _currency_round(
        Decimal(transfer.amount) * source_rate / destination_rate, destination_currency
    )
    if destination_amount <= 0:
        raise ValidationError("قيمة التحويل بعد التحويل إلى عملة الوجهة تساوي صفراً.")
    transfer.source_exchange_rate = source_rate
    transfer.destination_exchange_rate = destination_rate
    transfer.destination_amount = destination_amount
    transfer.save(update_fields=[
        "source_exchange_rate", "destination_exchange_rate", "destination_amount", "updated_at"
    ])
    year = FiscalYear.objects.filter(
        company=transfer.company, status=FiscalYear.Status.OPEN,
        start_date__lte=transfer.transfer_date, end_date__gte=transfer.transfer_date,
    ).first()
    if year is None:
        raise ValidationError("لا توجد سنة مالية مفتوحة تشمل تاريخ التحويل.")
    period = AccountingPeriod.objects.filter(
        fiscal_year=year, status=AccountingPeriod.Status.OPEN,
        start_date__lte=transfer.transfer_date, end_date__gte=transfer.transfer_date,
    ).first()
    if period is None:
        raise ValidationError("لا توجد فترة محاسبية مفتوحة تشمل تاريخ التحويل.")
    reference = f"FINORA-TRANSFER-{transfer.pk}"
    existing = JournalEntry.objects.filter(company=transfer.company, reference=reference).first()
    if existing:
        if existing.status == JournalEntry.Status.POSTED:
            transfer.journal_entry = existing
            transfer.status = TreasuryTransfer.Status.POSTED
            transfer._posting_authorized = True
            transfer.posted_by = user
            transfer.posted_at = timezone.now()
            transfer.save(update_fields=["journal_entry", "status", "posted_by", "posted_at", "updated_at"])
            return existing
        raise ValidationError("يوجد قيد سابق غير مرحّل لهذا التحويل؛ راجعه قبل المتابعة.")
    source_base = (Decimal(transfer.amount) * source_rate).quantize(
        Decimal("1").scaleb(-base_currency.decimal_places), rounding=ROUND_HALF_UP
    )
    destination_base = (destination_amount * destination_rate).quantize(
        Decimal("1").scaleb(-base_currency.decimal_places), rounding=ROUND_HALF_UP
    )
    difference = source_base - destination_base
    profile = TreasuryAccountingProfile.objects.filter(company=transfer.company).first()
    if difference and profile is None:
        raise ValidationError("يلزم إعداد حساب أرباح وخسائر فروق الصرف للشركة قبل ترحيل هذا التحويل.")
    entry = JournalEntry(
        company=transfer.company, fiscal_year=year, period=period,
        entry_date=transfer.transfer_date, reference=reference,
        description=f"تحويل داخلي: {transfer.source_account.name} إلى {transfer.destination_account.name}",
    )
    entry.full_clean()
    entry.save()
    add_journal_line(
        entry.pk, transfer.destination_account.gl_account_id,
        debit=destination_amount, currency_id=destination_currency.pk,
        exchange_rate=destination_rate, use_rate_override=True,
        description=f"استلام تحويل من {transfer.source_account.name}",
    )
    add_journal_line(
        entry.pk, transfer.source_account.gl_account_id,
        credit=transfer.amount, currency_id=source_currency.pk,
        exchange_rate=source_rate, use_rate_override=True,
        description=f"تحويل إلى {transfer.destination_account.name}",
    )
    if difference > 0:
        add_journal_line(
            entry.pk, profile.fx_loss_account_id, debit=difference,
            currency_id=base_currency.pk, description="خسائر فروق تحويل عملات الخزينة",
        )
    elif difference < 0:
        add_journal_line(
            entry.pk, profile.fx_gain_account_id, credit=abs(difference),
            currency_id=base_currency.pk, description="أرباح فروق تحويل عملات الخزينة",
        )
    posted = post_journal_entry(entry.pk, user)
    transfer.journal_entry = posted
    transfer.status = TreasuryTransfer.Status.POSTED
    transfer._posting_authorized = True
    transfer.posted_by = user
    transfer.posted_at = timezone.now()
    transfer.save(update_fields=["journal_entry", "status", "posted_by", "posted_at", "updated_at"])
    AuditLog.objects.create(
        company=transfer.company, user=user, action=AuditLog.Action.POST,
        entity_type="TreasuryTransfer", object_id=str(transfer.pk),
        object_label=str(transfer),
        changes={
            "journal_entry": posted.pk, "source_amount": str(transfer.amount),
            "source_currency": source_currency.code, "destination_amount": str(destination_amount),
            "destination_currency": destination_currency.code,
            "source_exchange_rate": str(source_rate), "destination_exchange_rate": str(destination_rate),
            "base_difference": str(difference),
        },
        reason="ترحيل تحويل داخلي بين حسابات الخزينة مع تثبيت أسعار الصرف",
    )
    return posted
