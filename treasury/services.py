from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from accounting.models import FiscalYear, AccountingPeriod, JournalEntry
from accounting.services import add_journal_line, post_journal_entry
from audit.models import AuditLog
from .models import CashTransaction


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
            transfer.posted_by = user
            transfer.posted_at = timezone.now()
            transfer.save(update_fields=["journal_entry", "status", "posted_by", "posted_at", "updated_at"])
            return existing
        raise ValidationError("يوجد قيد سابق غير مرحّل لهذا التحويل؛ راجعه قبل المتابعة.")
    entry = JournalEntry(
        company=transfer.company, fiscal_year=year, period=period,
        entry_date=transfer.transfer_date, reference=reference,
        description=f"تحويل داخلي: {transfer.source_account.name} إلى {transfer.destination_account.name}",
    )
    entry.full_clean()
    entry.save()
    currency_id = transfer.source_account.currency_id
    add_journal_line(
        entry.pk, transfer.destination_account.gl_account_id,
        debit=transfer.amount, currency_id=currency_id,
        description=f"استلام تحويل من {transfer.source_account.name}",
    )
    add_journal_line(
        entry.pk, transfer.source_account.gl_account_id,
        credit=transfer.amount, currency_id=currency_id,
        description=f"تحويل إلى {transfer.destination_account.name}",
    )
    posted = post_journal_entry(entry.pk, user)
    transfer.journal_entry = posted
    transfer.status = TreasuryTransfer.Status.POSTED
    transfer.posted_by = user
    transfer.posted_at = timezone.now()
    transfer.save(update_fields=["journal_entry", "status", "posted_by", "posted_at", "updated_at"])
    AuditLog.objects.create(
        company=transfer.company, user=user, action=AuditLog.Action.POST,
        entity_type="TreasuryTransfer", object_id=str(transfer.pk),
        object_label=str(transfer),
        changes={"journal_entry": posted.pk, "amount": str(transfer.amount),
                 "source_account": transfer.source_account_id,
                 "destination_account": transfer.destination_account_id},
        reason="ترحيل تحويل داخلي بين حسابات الصندوق والبنك",
    )
    return posted
