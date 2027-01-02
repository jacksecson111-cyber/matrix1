from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from accounting.models import JournalEntry, FiscalYear, AccountingPeriod
from accounting.services import add_journal_line, post_journal_entry
from audit.models import AuditLog
from .models import Invoice, InvoiceAccountingProfile
from inventory.models import StockMovement, Item
from inventory.services import post_stock_movement


@transaction.atomic
def post_invoice_to_journal(invoice_id, user):
    """Create and post the balanced ledger entry for an issued invoice."""
    invoice = Invoice.objects.select_for_update().select_related(
        "company", "currency", "party"
    ).get(pk=invoice_id)
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError("يجب اعتماد الفاتورة قبل ترحيلها محاسبياً.")
    if not invoice.lines.exists() or invoice.grand_total <= 0:
        raise ValidationError("لا يمكن ترحيل فاتورة فارغة أو بصفر.")
    profile = InvoiceAccountingProfile.objects.select_related(
        "receivable_account", "payable_account", "sales_revenue_account",
        "purchase_expense_account", "output_tax_account", "input_tax_account",
        "inventory_account", "cost_of_goods_sold_account", "fx_gain_account", "fx_loss_account",
    ).filter(company=invoice.company).first()
    if profile is None:
        raise ValidationError("لم تُضبط حسابات ترحيل الفواتير لهذه الشركة.")
    profile.full_clean()

    reference = f"FINORA-INVOICE-{invoice.pk}"
    existing = JournalEntry.objects.filter(company=invoice.company, reference=reference).first()
    if existing:
        if existing.status == JournalEntry.Status.POSTED:
            # Legacy-safe idempotency: a posted invoice must already have its stock effects.
            return existing
        raise ValidationError("يوجد قيد سابق غير مرحّل لهذه الفاتورة؛ راجعه قبل المتابعة.")

    fiscal_year = FiscalYear.objects.filter(
        company=invoice.company, status=FiscalYear.Status.OPEN,
        start_date__lte=invoice.issue_date, end_date__gte=invoice.issue_date,
    ).first()
    if fiscal_year is None:
        raise ValidationError("لا توجد سنة مالية مفتوحة تشمل تاريخ الفاتورة.")
    period = AccountingPeriod.objects.filter(
        fiscal_year=fiscal_year, status=AccountingPeriod.Status.OPEN,
        start_date__lte=invoice.issue_date, end_date__gte=invoice.issue_date,
    ).first()
    if period is None:
        raise ValidationError("لا توجد فترة محاسبية مفتوحة تشمل تاريخ الفاتورة.")

    entry = JournalEntry(
        company=invoice.company, fiscal_year=fiscal_year, period=period,
        entry_date=invoice.issue_date, reference=reference,
        description=f"ترحيل {invoice.get_kind_display()} رقم {invoice.number or invoice.pk}",
    )
    entry.full_clean()
    entry.save()

    def add_invoice_line(*args, **kwargs):
        kwargs["exchange_rate"] = invoice.exchange_rate
        kwargs["use_rate_override"] = True
        return add_journal_line(*args, **kwargs)

    tax_amount = invoice.tax_total
    total_amount = invoice.grand_total
    # Inclusive tax is already contained in the line total. Revenue is always
    # the invoice total less the extracted tax, for both inclusive and exclusive lines.
    net_amount = total_amount - tax_amount
    if net_amount < 0:
        raise ValidationError("إجماليات الفاتورة غير متطابقة؛ أعد احتسابها قبل الترحيل.")

    lines = list(invoice.lines.select_related("item", "warehouse").order_by("pk"))
    stock_lines = [line for line in lines if line.item_id]
    stock_cost_total = Decimal("0")
    stock_movements = []
    if stock_lines:
        if not profile.inventory_account_id or not profile.cost_of_goods_sold_account_id:
            raise ValidationError("حدد حساب المخزون وحساب تكلفة البضاعة المباعة قبل ترحيل الفاتورة المخزنية.")
        for line in stock_lines:
            if line.item.company_id != invoice.company_id or line.warehouse.company_id != invoice.company_id:
                raise ValidationError("الصنف أو المستودع لا يتبع شركة الفاتورة.")
            if invoice.kind == Invoice.Kind.PURCHASE:
                taxable_cost = line.quantity * line.unit_price - line.discount_amount
                if line.tax_inclusive:
                    taxable_cost -= line.tax_amount
                if not line.tax_recoverable:
                    taxable_cost += line.tax_amount
                if taxable_cost < 0:
                    raise ValidationError("تكلفة بند الشراء بعد الخصم والضريبة غير صحيحة.")
                movement = StockMovement(
                    company=invoice.company, warehouse=line.warehouse, item=line.item,
                    movement_date=invoice.issue_date, direction=StockMovement.Direction.IN,
                    quantity=line.quantity, unit_cost=taxable_cost / line.quantity,
                    currency=invoice.currency, exchange_rate_override=invoice.exchange_rate, reference=f"FINORA-INVOICE-{invoice.pk}",
                    description=f"استلام مشتريات فاتورة {invoice.number or invoice.pk}",
                    created_by=user,
                )
            else:
                movement = StockMovement(
                    company=invoice.company, warehouse=line.warehouse, item=line.item,
                    movement_date=invoice.issue_date, direction=StockMovement.Direction.OUT,
                    quantity=line.quantity, unit_cost=Decimal("0"),
                    currency=invoice.currency, exchange_rate_override=invoice.exchange_rate, reference=f"FINORA-INVOICE-{invoice.pk}",
                    description=f"صرف مبيعات فاتورة {invoice.number or invoice.pk}",
                    created_by=user,
                )
            movement.full_clean()
            movement.save()
            stock_movements.append(movement)

    if invoice.kind == Invoice.Kind.SALES:
        add_invoice_line(entry.pk, profile.receivable_account_id,
                         debit=total_amount, currency_id=invoice.currency_id,
                         description="ذمم العميل", party_id=invoice.party_id)
        if net_amount:
            add_invoice_line(entry.pk, profile.sales_revenue_account_id,
                             credit=net_amount, currency_id=invoice.currency_id,
                             description="إيراد المبيعات بعد الخصم")
        if tax_amount:
            if not profile.output_tax_account_id:
                raise ValidationError("حدد حساب ضريبة المخرجات قبل ترحيل فاتورة خاضعة للضريبة.")
            add_invoice_line(entry.pk, profile.output_tax_account_id,
                             credit=tax_amount, currency_id=invoice.currency_id,
                             description="ضريبة المبيعات المستحقة")
    elif invoice.kind == Invoice.Kind.PURCHASE:
        def purchase_cost(line):
            net = line.quantity * line.unit_price - line.discount_amount
            if line.tax_inclusive:
                net -= line.tax_amount
            if not line.tax_recoverable:
                net += line.tax_amount
            return net

        stock_net = sum((purchase_cost(line) for line in stock_lines), Decimal("0"))
        service_net = sum((purchase_cost(line) for line in lines if not line.item_id), Decimal("0"))
        recoverable_tax = sum((
            line.tax_amount for line in lines if line.tax_recoverable
        ), Decimal("0"))
        if stock_net:
            add_invoice_line(entry.pk, profile.inventory_account_id,
                             debit=stock_net, currency_id=invoice.currency_id,
                             description="تكلفة الأصناف شاملة الضريبة غير القابلة للاسترداد")
        if service_net:
            add_invoice_line(entry.pk, profile.purchase_expense_account_id,
                             debit=service_net, currency_id=invoice.currency_id,
                             description="مشتريات الخدمات والمصروفات شاملة الضريبة غير القابلة للاسترداد")
        if recoverable_tax:
            if not profile.input_tax_account_id:
                raise ValidationError("حدد حساب ضريبة المدخلات القابلة للاسترداد قبل ترحيل الفاتورة.")
            add_invoice_line(entry.pk, profile.input_tax_account_id,
                             debit=recoverable_tax, currency_id=invoice.currency_id,
                             description="ضريبة مشتريات قابلة للاسترداد")
        add_invoice_line(entry.pk, profile.payable_account_id,
                         credit=total_amount, currency_id=invoice.currency_id,
                         description="ذمم المورد", party_id=invoice.party_id)
    else:
        raise ValidationError("نوع الفاتورة غير مدعوم للترحيل.")

    if invoice.kind == Invoice.Kind.SALES and stock_lines:
        for movement in stock_movements:
            post_stock_movement(movement_id=movement.pk, user=user)
            movement.refresh_from_db()
            stock_cost_total += movement.valuation_total
        if stock_cost_total:
            add_invoice_line(entry.pk, profile.cost_of_goods_sold_account_id,
                             debit=stock_cost_total, currency_id=None,
                             description="تكلفة البضاعة المباعة")
            add_invoice_line(entry.pk, profile.inventory_account_id,
                             credit=stock_cost_total, currency_id=None,
                             description="تخفيض قيمة المخزون")
    elif invoice.kind == Invoice.Kind.PURCHASE:
        for movement in stock_movements:
            post_stock_movement(movement_id=movement.pk, user=user)

    return post_journal_entry(entry.pk, user)

@transaction.atomic
def post_payment_to_journal(payment_id, user):
    """Post one immutable invoice payment as a balanced cash/bank journal."""
    from .models import Payment

    # Lock the invoice first, matching Payment.save()'s lock order. This
    # serializes settlement attempts for every payment belonging to one invoice.
    invoice_id = Payment.objects.only("invoice_id").get(pk=payment_id).invoice_id
    invoice = Invoice.objects.select_for_update().select_related(
        "company", "currency", "party"
    ).get(pk=invoice_id)
    payment = Payment.objects.select_for_update().select_related(
        "treasury_account__currency", "treasury_account__gl_account"
    ).get(pk=payment_id, invoice_id=invoice.pk)
    payment.invoice = invoice
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError("لا يمكن ترحيل دفعة لفاتورة غير معتمدة.")
    invoice_reference = f"FINORA-INVOICE-{invoice.pk}"
    invoice_entry = JournalEntry.objects.filter(
        company=invoice.company, reference=invoice_reference,
        status=JournalEntry.Status.POSTED,
    ).first()
    if invoice_entry is None:
        raise ValidationError("يجب ترحيل الفاتورة الأصلية إلى دفتر اليومية قبل ترحيل دفعاتها.")

    reference = f"FINORA-PAYMENT-{payment.pk}"
    existing = JournalEntry.objects.filter(company=invoice.company, reference=reference).first()
    if existing:
        if existing.status == JournalEntry.Status.POSTED:
            return existing
        raise ValidationError("يوجد قيد سابق غير مرحّل لهذه الدفعة؛ راجعه قبل المتابعة.")

    profile = InvoiceAccountingProfile.objects.filter(company=invoice.company).first()
    if profile is None:
        raise ValidationError("لم تُضبط حسابات ترحيل الفواتير لهذه الشركة.")
    profile.full_clean()
    treasury_account = payment.treasury_account
    if treasury_account:
        treasury_account = type(treasury_account).objects.select_for_update().select_related(
            "gl_account", "currency"
        ).get(pk=treasury_account.pk, company=invoice.company, is_active=True)
        if treasury_account.currency_id != invoice.currency_id:
            raise ValidationError("عملة حساب الصندوق أو البنك لا تطابق عملة الدفعة.")
        cash_account_id = treasury_account.gl_account_id
    else:
        if profile.cash_account_id is None:
            raise ValidationError("اختر حساب الصندوق أو اربط حساب الصندوق في إعدادات الفواتير.")
        cash_account_id = profile.cash_account_id

    fiscal_year = FiscalYear.objects.filter(
        company=invoice.company, status=FiscalYear.Status.OPEN,
        start_date__lte=payment.payment_date, end_date__gte=payment.payment_date,
    ).first()
    if fiscal_year is None:
        raise ValidationError("لا توجد سنة مالية مفتوحة تشمل تاريخ الدفعة.")
    period = AccountingPeriod.objects.filter(
        fiscal_year=fiscal_year, status=AccountingPeriod.Status.OPEN,
        start_date__lte=payment.payment_date, end_date__gte=payment.payment_date,
    ).first()
    if period is None:
        raise ValidationError("لا توجد فترة محاسبية مفتوحة تشمل تاريخ الدفعة.")

    entry = JournalEntry(
        company=invoice.company, fiscal_year=fiscal_year, period=period,
        entry_date=payment.payment_date, reference=reference,
        description=f"ترحيل دفعة فاتورة {invoice.number or invoice.pk} — {payment.reference or payment.pk}",
    )
    entry.full_clean()
    entry.save()

    from currencies.models import Currency
    base_currency = Currency.objects.get(code=invoice.company.base_currency, is_active=True)
    invoice_rate = invoice.exchange_rate
    payment_rate = payment.exchange_rate
    invoice_base = (payment.amount * invoice_rate).quantize(
        Decimal("1").scaleb(-base_currency.decimal_places)
    )
    payment_base = (payment.amount * payment_rate).quantize(
        Decimal("1").scaleb(-base_currency.decimal_places)
    )
    difference = payment_base - invoice_base

    if invoice.kind == Invoice.Kind.SALES:
        add_journal_line(entry.pk, cash_account_id,
                         debit=payment.amount, currency_id=invoice.currency_id,
                         exchange_rate=payment_rate, use_rate_override=True,
                         description="قبض من العميل بسعر تاريخ الدفعة")
        add_journal_line(entry.pk, profile.receivable_account_id,
                         credit=payment.amount, currency_id=invoice.currency_id,
                         exchange_rate=invoice_rate, use_rate_override=True,
                         description="تخفيض ذمم العميل بسعر الفاتورة", party_id=invoice.party_id)
        if difference > 0:
            if not profile.fx_gain_account_id:
                raise ValidationError("حدد حساب أرباح فروقات العملة قبل ترحيل هذه الدفعة.")
            add_journal_line(entry.pk, profile.fx_gain_account_id, credit=difference,
                             description="ربح محقق من فرق سعر الصرف")
        elif difference < 0:
            if not profile.fx_loss_account_id:
                raise ValidationError("حدد حساب خسائر فروقات العملة قبل ترحيل هذه الدفعة.")
            add_journal_line(entry.pk, profile.fx_loss_account_id, debit=abs(difference),
                             description="خسارة محققة من فرق سعر الصرف")
    else:
        add_journal_line(entry.pk, profile.payable_account_id,
                         debit=payment.amount, currency_id=invoice.currency_id,
                         exchange_rate=invoice_rate, use_rate_override=True,
                         description="تخفيض ذمم المورد بسعر الفاتورة", party_id=invoice.party_id)
        add_journal_line(entry.pk, cash_account_id,
                         credit=payment.amount, currency_id=invoice.currency_id,
                         exchange_rate=payment_rate, use_rate_override=True,
                         description="صرف للمورد بسعر تاريخ الدفعة")
        if difference > 0:
            if not profile.fx_loss_account_id:
                raise ValidationError("حدد حساب خسائر فروقات العملة قبل ترحيل هذه الدفعة.")
            add_journal_line(entry.pk, profile.fx_loss_account_id, debit=difference,
                             description="خسارة محققة من فرق سعر الصرف")
        elif difference < 0:
            if not profile.fx_gain_account_id:
                raise ValidationError("حدد حساب أرباح فروقات العملة قبل ترحيل هذه الدفعة.")
            add_journal_line(entry.pk, profile.fx_gain_account_id, credit=abs(difference),
                             description="ربح محقق من فرق سعر الصرف")

    posted = post_journal_entry(entry.pk, user)
    if treasury_account:
        from django.utils import timezone
        from treasury.models import CashTransaction
        direction = (
            CashTransaction.Direction.RECEIPT
            if invoice.kind == Invoice.Kind.SALES
            else CashTransaction.Direction.PAYMENT
        )
        counterpart_account_id = (
            profile.receivable_account_id
            if invoice.kind == Invoice.Kind.SALES
            else profile.payable_account_id
        )
        movement = CashTransaction(
            company=invoice.company,
            treasury_account=treasury_account,
            counterpart_account_id=counterpart_account_id,
            party=invoice.party,
            transaction_date=payment.payment_date,
            direction=direction,
            amount=payment.amount,
            reference=payment.reference or f"FINORA-PAYMENT-{payment.pk}",
            description=f"دفعة فاتورة {invoice.number or invoice.pk}",
            status=CashTransaction.Status.POSTED,
            journal_entry=posted,
            created_by=user,
            posted_by=user,
            posted_at=timezone.now(),
        )
        # The invoice payment journal is already posted above; this linked
        # treasury record is created through this trusted posting workflow.
        movement._posting_authorized = True
        movement.save()
        AuditLog.objects.create(
            company=invoice.company, user=user, action=AuditLog.Action.POST,
            entity_type="CashTransaction", object_id=str(movement.pk),
            object_label=str(movement),
            changes={
                "journal_entry": posted.pk, "payment": payment.pk,
                "amount": str(payment.amount), "direction": direction,
                "treasury_account": treasury_account.pk,
            },
            reason="ترحيل دفعة فاتورة وربطها بحساب الصندوق أو البنك",
        )
    return posted
