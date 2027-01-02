from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from audit.models import AuditLog
from .models import CashTransaction, TreasuryTransfer, BankStatement, BankStatementLine


@transaction.atomic
def match_statement_line(line_id, user, *, transaction_id=None, transfer_id=None):
    if bool(transaction_id) == bool(transfer_id):
        raise ValidationError("اختر حركة خزينة واحدة أو تحويلاً داخلياً واحداً للمطابقة.")
    statement_id = BankStatementLine.objects.values_list("statement_id", flat=True).get(pk=line_id)
    statement = BankStatement.objects.select_for_update().select_related(
        "treasury_account", "company"
    ).get(pk=statement_id)
    line = BankStatementLine.objects.select_for_update().get(pk=line_id)
    line.statement = statement
    if statement.status != BankStatement.Status.DRAFT:
        raise ValidationError("كشف المطابقة مغلق.")
    if line.status != BankStatementLine.Status.UNMATCHED:
        raise ValidationError("سطر الكشف تمت معالجته مسبقاً.")
    line.status = BankStatementLine.Status.MATCHED
    line.matched_by = user
    line.matched_at = timezone.now()
    if transaction_id:
        line.matched_transaction_id = transaction_id
    else:
        # Serialize matching attempts for the same transfer. This makes the
        # per-statement duplicate check in BankStatementLine.clean reliable
        # even when two users match separate lines concurrently.
        TreasuryTransfer.objects.select_for_update().get(pk=transfer_id)
        line.matched_transfer_id = transfer_id
    line.full_clean()
    line.save()
    AuditLog.objects.create(
        company=line.statement.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="BankStatementLine", object_id=str(line.pk),
        object_label=line.description or line.external_reference or str(line.pk),
        changes={"status": "matched", "transaction_id": transaction_id, "transfer_id": transfer_id},
        reason="مطابقة سطر كشف بنكي مع حركة خزينة مرحلة",
    )
    return line


@transaction.atomic
def ignore_statement_line(line_id, user, reason):
    statement_id = BankStatementLine.objects.values_list("statement_id", flat=True).get(pk=line_id)
    statement = BankStatement.objects.select_for_update().get(pk=statement_id)
    line = BankStatementLine.objects.select_for_update().get(pk=line_id)
    line.statement = statement
    if statement.status != BankStatement.Status.DRAFT:
        raise ValidationError("كشف المطابقة مغلق.")
    if line.status != BankStatementLine.Status.UNMATCHED:
        raise ValidationError("سطر الكشف تمت معالجته مسبقاً.")
    line.status = BankStatementLine.Status.IGNORED
    line.ignore_reason = (reason or "").strip()
    line.matched_by = user
    line.matched_at = timezone.now()
    line.full_clean()
    line.save()
    AuditLog.objects.create(
        company=line.statement.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="BankStatementLine", object_id=str(line.pk),
        object_label=line.description or line.external_reference or str(line.pk),
        changes={"status": "ignored", "reason": line.ignore_reason},
        reason="استبعاد سطر كشف مع توثيق السبب",
    )
    return line



@transaction.atomic
def restore_ignored_statement_line(line_id, user):
    statement_id = BankStatementLine.objects.values_list("statement_id", flat=True).get(pk=line_id)
    statement = BankStatement.objects.select_for_update().get(pk=statement_id)
    line = BankStatementLine.objects.select_for_update().get(pk=line_id)
    if statement.status != BankStatement.Status.DRAFT:
        raise ValidationError("كشف المطابقة مغلق.")
    if line.status != BankStatementLine.Status.IGNORED:
        raise ValidationError("هذا السطر ليس مستبعداً.")
    previous_reason = line.ignore_reason
    line.status = BankStatementLine.Status.UNMATCHED
    line.ignore_reason = ""
    line.matched_by = None
    line.matched_at = None
    line.save()
    AuditLog.objects.create(
        company=statement.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="BankStatementLine", object_id=str(line.pk),
        object_label=line.description or line.external_reference or str(line.pk),
        changes={"status": "unmatched", "previous_ignore_reason": previous_reason},
        reason="إعادة سطر مستبعد إلى قائمة المطابقة",
    )
    return line


def reconciliation_differences(statement):
    account = statement.treasury_account
    posted_cash = CashTransaction.objects.filter(
        company=statement.company, treasury_account=account,
        status=CashTransaction.Status.POSTED,
        transaction_date__range=(statement.period_start, statement.period_end),
    )
    unmatched_cash = posted_cash.exclude(statement_match__statement=statement)
    posted_transfers = TreasuryTransfer.objects.filter(
        company=statement.company, status=TreasuryTransfer.Status.POSTED,
        transfer_date__range=(statement.period_start, statement.period_end),
    ).filter(Q(source_account=account) | Q(destination_account=account))
    unmatched_transfers = posted_transfers.exclude(
        statement_matches__statement=statement,
    )
    # Every bank statement line affects the bank balance, including ignored lines.
    # Ignoring a line means it is intentionally not matched, not that it vanishes
    # from the statement arithmetic.
    statement_total = statement.lines.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    calculated_closing = statement.opening_balance + statement_total

    # Compare balances with posted ledger movements in the treasury account currency.
    ledger_lines = statement.treasury_account.gl_account.journal_lines.filter(
        entry__company=statement.company,
        entry__status="posted",
        currency=statement.currency,
    )
    opening_total = ledger_lines.filter(
        entry__entry_date__lt=statement.period_start,
    ).aggregate(debit=Sum("debit"), credit=Sum("credit"))
    period_total = ledger_lines.filter(
        entry__entry_date__gte=statement.period_start,
        entry__entry_date__lte=statement.period_end,
    ).aggregate(debit=Sum("debit"), credit=Sum("credit"))
    ledger_opening_balance = (opening_total["debit"] or Decimal("0")) - (opening_total["credit"] or Decimal("0"))
    period_net = (period_total["debit"] or Decimal("0")) - (period_total["credit"] or Decimal("0"))
    ledger_closing_balance = ledger_opening_balance + period_net
    return {
        "unmatched_statement_lines": statement.lines.filter(status=BankStatementLine.Status.UNMATCHED).count(),
        "ignored_statement_lines": statement.lines.filter(status=BankStatementLine.Status.IGNORED).count(),
        "unmatched_cash_transactions": unmatched_cash.count(),
        "unmatched_transfers": unmatched_transfers.count(),
        "calculated_closing_balance": calculated_closing,
        "closing_balance_difference": statement.closing_balance - calculated_closing,
        "ledger_opening_balance": ledger_opening_balance,
        "opening_balance_difference": statement.opening_balance - ledger_opening_balance,
        "ledger_closing_balance": ledger_closing_balance,
        "ledger_closing_difference": statement.closing_balance - ledger_closing_balance,
    }


@transaction.atomic
def complete_reconciliation(statement_id, user):
    statement = BankStatement.objects.select_for_update().select_related(
        "company", "treasury_account"
    ).get(pk=statement_id)
    if statement.status != BankStatement.Status.DRAFT:
        raise ValidationError("كشف المطابقة مكتمل مسبقاً.")
    differences = reconciliation_differences(statement)
    blockers = []
    if differences["unmatched_statement_lines"]:
        blockers.append(f"{differences['unmatched_statement_lines']} سطر كشف غير مطابق")
    if differences["unmatched_cash_transactions"]:
        blockers.append(f"{differences['unmatched_cash_transactions']} حركة خزينة غير ظاهرة في الكشف")
    if differences["unmatched_transfers"]:
        blockers.append(f"{differences['unmatched_transfers']} تحويل داخلي غير مطابق")
    if differences["closing_balance_difference"] != 0:
        blockers.append("رصيد الإقفال لا يساوي رصيد الافتتاح مضافاً إليه صافي حركات الكشف")
    if differences["opening_balance_difference"] != 0:
        blockers.append("رصيد افتتاح الكشف لا يطابق رصيد دفتر الأستاذ قبل بداية الفترة")
    if differences["ledger_closing_difference"] != 0:
        blockers.append("رصيد إقفال الكشف لا يطابق رصيد دفتر الأستاذ في نهاية الفترة")
    if blockers:
        raise ValidationError("لا يمكن إكمال المطابقة: " + "؛ ".join(blockers) + ".")
    statement.status = BankStatement.Status.RECONCILED
    statement.reconciled_by = user
    statement.reconciled_at = timezone.now()
    statement.save(update_fields=["status", "reconciled_by", "reconciled_at"])
    AuditLog.objects.create(
        company=statement.company, user=user, action=AuditLog.Action.UPDATE,
        entity_type="BankStatement", object_id=str(statement.pk),
        object_label=statement.reference,
        changes={"status": "reconciled", "currency": statement.currency.code,
                 "closing_balance": str(statement.closing_balance)},
        reason="إكمال مطابقة كشف البنك أو الصندوق",
    )
    return statement
