from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from core.models import Company, CompanyMembership
from audit.models import AuditLog
from currencies.models import Currency, CompanyCurrency, ExchangeRate
from inventory.models import Item, Warehouse, StockBalance, StockMovement
from inventory.services import post_stock_movement


class InventoryWorkflowTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="inventory_owner", password="Strong-test-pass-928!")
        self.viewer = User.objects.create_user(username="inventory_viewer", password="Strong-test-pass-928!")
        self.outsider = User.objects.create_user(username="inventory_outsider", password="Strong-test-pass-928!")
        self.company = Company.objects.create(code="IV-01", name="Inventory Co", country="IT", base_currency="EUR", timezone="Europe/Rome")
        self.other_company = Company.objects.create(code="IV-02", name="Other Inventory Co", country="BE", base_currency="EUR", timezone="Europe/Brussels")
        CompanyMembership.objects.create(company=self.company, user=self.owner, role=CompanyMembership.OWNER)
        CompanyMembership.objects.create(company=self.company, user=self.viewer, role=CompanyMembership.VIEWER)
        self.eur = Currency.objects.create(code="EUR", name_ar="يورو", name_en="Euro")
        CompanyCurrency.objects.create(company=self.company, currency=self.eur, is_enabled=True, is_default=True)
        self.warehouse = Warehouse.objects.create(company=self.company, code="WH1", name="Main Warehouse")
        self.item = Item.objects.create(company=self.company, code="SKU-1", name="Test item")
    
    def make_movement(self, direction=StockMovement.Direction.IN, quantity="10", cost="2"):
        return StockMovement.objects.create(
            company=self.company, warehouse=self.warehouse, item=self.item,
            movement_date=date(2026, 1, 15), direction=direction,
            quantity=Decimal(quantity), unit_cost=Decimal(cost), currency=self.eur,
            created_by=self.owner,
        )

    def test_posted_receipt_updates_only_company_warehouse_item_balance(self):
        movement = self.make_movement()
        post_stock_movement(movement_id=movement.pk, user=self.owner)
        movement.refresh_from_db()
        self.assertEqual(movement.status, StockMovement.Status.POSTED)
        self.assertEqual(StockBalance.objects.get(company=self.company, warehouse=self.warehouse, item=self.item).quantity, Decimal("10"))
        self.assertEqual(post_stock_movement(movement_id=movement.pk, user=self.owner).pk, movement.pk)

    def test_stock_movement_cannot_be_marked_posted_directly(self):
        movement = self.make_movement()
        movement.status = StockMovement.Status.POSTED
        with self.assertRaises(ValidationError):
            movement.save()
        movement.refresh_from_db()
        self.assertEqual(movement.status, StockMovement.Status.DRAFT)
        self.assertFalse(StockBalance.objects.filter(company=self.company).exists())

    def test_posting_stock_movement_writes_one_immutable_audit_record(self):
        movement = self.make_movement()
        post_stock_movement(movement_id=movement.pk, user=self.owner)
        post_stock_movement(movement_id=movement.pk, user=self.owner)
        logs = AuditLog.objects.filter(
            company=self.company, entity_type="StockMovement",
            object_id=str(movement.pk), action=AuditLog.Action.POST,
        )
        self.assertEqual(logs.count(), 1)
        log = logs.get()
        self.assertEqual(log.user, self.owner)
        self.assertEqual(Decimal(log.changes["valuation_total"]), Decimal("20.00"))
        self.assertEqual(Decimal(log.changes["balance_quantity"]), Decimal("10.0000"))

    def test_posting_rejects_invalid_movement_direction_even_if_database_was_bypassed(self):
        movement = self.make_movement()
        StockMovement.objects.filter(pk=movement.pk).update(direction="invalid")
        with self.assertRaises(ValidationError):
            post_stock_movement(movement_id=movement.pk, user=self.owner)
        self.assertFalse(StockBalance.objects.filter(company=self.company).exists())
        self.assertFalse(AuditLog.objects.filter(
            company=self.company, entity_type="StockMovement",
            object_id=str(movement.pk),
        ).exists())

    def test_stock_issue_cannot_exceed_available_quantity(self):
        movement = self.make_movement(direction=StockMovement.Direction.OUT, quantity="1")
        with self.assertRaises(ValidationError):
            post_stock_movement(movement_id=movement.pk, user=self.owner)
        self.assertFalse(StockBalance.objects.filter(company=self.company).exists())

    def test_posted_movement_cannot_be_edited_or_deleted(self):
        movement = self.make_movement()
        post_stock_movement(movement_id=movement.pk, user=self.owner)
        movement.description = "Changed"
        with self.assertRaises(ValidationError):
            movement.save()
        with self.assertRaises(ValidationError):
            movement.delete()

    def test_cross_company_warehouse_or_item_is_rejected(self):
        foreign_warehouse = Warehouse.objects.create(company=self.other_company, code="WH1", name="Foreign")
        with self.assertRaises(ValidationError):
            StockMovement.objects.create(
                company=self.company, warehouse=foreign_warehouse, item=self.item,
                movement_date=date(2026, 1, 15), direction=StockMovement.Direction.IN,
                quantity=Decimal("1"), currency=self.eur, created_by=self.owner,
            )
        foreign_item = Item.objects.create(company=self.other_company, code="SKU-1", name="Foreign item")
        with self.assertRaises(ValidationError):
            StockBalance.objects.create(company=self.company, warehouse=self.warehouse, item=foreign_item)

    def test_service_is_not_stock_tracked(self):
        service = Item.objects.create(company=self.company, code="SVC-1", name="Consulting", kind=Item.Kind.SERVICE)
        self.assertFalse(service.track_stock)
        with self.assertRaises(ValidationError):
            StockMovement.objects.create(
                company=self.company, warehouse=self.warehouse, item=service,
                movement_date=date(2026, 1, 15), direction=StockMovement.Direction.IN,
                quantity=Decimal("1"), currency=self.eur, created_by=self.owner,
            )

    def test_viewer_can_read_but_cannot_create_or_post(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse("inventory:home", args=[self.company.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("inventory:item_create", args=[self.company.pk])).status_code, 403)
        movement = self.make_movement()
        response = self.client.post(reverse("inventory:movement_post", args=[self.company.pk, movement.pk]))
        self.assertEqual(response.status_code, 403)
        movement.refresh_from_db()
        self.assertEqual(movement.status, StockMovement.Status.DRAFT)

    def test_non_member_cannot_open_company_inventory(self):
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("inventory:home", args=[self.company.pk])).status_code, 404)

    def test_weighted_average_cost_recalculates_after_receipts_and_issue(self):
        first = self.make_movement(direction=StockMovement.Direction.IN, quantity="10", cost="2")
        post_stock_movement(movement_id=first.pk, user=self.owner)
        second = self.make_movement(direction=StockMovement.Direction.IN, quantity="10", cost="4")
        post_stock_movement(movement_id=second.pk, user=self.owner)
        balance = StockBalance.objects.get(company=self.company, warehouse=self.warehouse, item=self.item)
        self.assertEqual(balance.quantity, Decimal("20"))
        self.assertEqual(balance.average_unit_cost, Decimal("3.000000"))
        self.assertEqual(balance.inventory_value, Decimal("60.00"))

        issue = self.make_movement(direction=StockMovement.Direction.OUT, quantity="5", cost="0.01")
        post_stock_movement(movement_id=issue.pk, user=self.owner)
        balance.refresh_from_db()
        issue.refresh_from_db()
        self.assertEqual(balance.quantity, Decimal("15"))
        self.assertEqual(balance.average_unit_cost, Decimal("3.000000"))
        self.assertEqual(balance.inventory_value, Decimal("45.00"))
        self.assertEqual(issue.valuation_unit_cost, Decimal("3.000000"))
        self.assertEqual(issue.valuation_total, Decimal("15.00"))

    def test_foreign_currency_receipt_uses_historical_company_rate(self):
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True)
        ExchangeRate.objects.create(
            company=self.company, from_currency=usd, to_currency=self.eur,
            rate=Decimal("0.92"), effective_date=date(2026, 1, 1),
        )
        movement = StockMovement.objects.create(
            company=self.company, warehouse=self.warehouse, item=self.item,
            movement_date=date(2026, 1, 15), direction=StockMovement.Direction.IN,
            quantity=Decimal("2"), unit_cost=Decimal("10"), currency=usd,
            created_by=self.owner,
        )
        post_stock_movement(movement_id=movement.pk, user=self.owner)
        movement.refresh_from_db()
        balance = StockBalance.objects.get(company=self.company, warehouse=self.warehouse, item=self.item)
        self.assertEqual(movement.valuation_exchange_rate, Decimal("0.92"))
        self.assertEqual(movement.valuation_unit_cost, Decimal("9.200000"))
        self.assertEqual(movement.valuation_total, Decimal("18.40"))
        self.assertEqual(balance.inventory_value, Decimal("18.40"))



    def test_inactive_currency_cannot_be_used_for_new_stock_draft(self):
        inactive = Currency.objects.create(code="GBP", name_ar="جنيه", name_en="Pound", is_active=False)
        with self.assertRaises(ValidationError):
            StockMovement.objects.create(
                company=self.company, warehouse=self.warehouse, item=self.item,
                movement_date=date(2026, 1, 15), direction=StockMovement.Direction.IN,
                quantity=Decimal("1"), unit_cost=Decimal("10"), currency=inactive,
                created_by=self.owner,
            )

    def test_posting_rejects_currency_disabled_after_draft_creation(self):
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        company_currency = CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True)
        movement = StockMovement.objects.create(
            company=self.company, warehouse=self.warehouse, item=self.item,
            movement_date=date(2026, 1, 15), direction=StockMovement.Direction.IN,
            quantity=Decimal("1"), unit_cost=Decimal("10"), currency=usd,
            created_by=self.owner,
        )
        CompanyCurrency.objects.filter(pk=company_currency.pk).update(is_enabled=False)
        with self.assertRaises(ValidationError):
            post_stock_movement(movement_id=movement.pk, user=self.owner)
        movement.refresh_from_db()
        self.assertEqual(movement.status, StockMovement.Status.DRAFT)
        self.assertFalse(StockBalance.objects.filter(company=self.company).exists())

    def test_foreign_currency_receipt_requires_historical_exchange_rate(self):
        usd = Currency.objects.create(code="USD", name_ar="دولار", name_en="US Dollar")
        CompanyCurrency.objects.create(company=self.company, currency=usd, is_enabled=True)
        movement = StockMovement.objects.create(
            company=self.company, warehouse=self.warehouse, item=self.item,
            movement_date=date(2026, 1, 15), direction=StockMovement.Direction.IN,
            quantity=Decimal("1"), unit_cost=Decimal("10"), currency=usd,
            created_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            post_stock_movement(movement_id=movement.pk, user=self.owner)
        movement.refresh_from_db()
        self.assertEqual(movement.status, StockMovement.Status.DRAFT)
        self.assertFalse(StockBalance.objects.filter(company=self.company).exists())

    def test_final_issue_clears_quantity_and_value_without_manual_cost(self):
        receipt = self.make_movement(direction=StockMovement.Direction.IN, quantity="3", cost="0.3333")
        post_stock_movement(movement_id=receipt.pk, user=self.owner)
        issue = self.make_movement(direction=StockMovement.Direction.OUT, quantity="3", cost="0")
        post_stock_movement(movement_id=issue.pk, user=self.owner)
        balance = StockBalance.objects.get(company=self.company, warehouse=self.warehouse, item=self.item)
        self.assertEqual(balance.quantity, Decimal("0"))
        self.assertEqual(balance.inventory_value, Decimal("0"))
        self.assertEqual(balance.average_unit_cost, Decimal("0"))
        issue.refresh_from_db()
        self.assertEqual(issue.valuation_total, Decimal("1.00"))

    def test_viewer_can_export_inventory_but_cannot_create_or_post_movements(self):
        movement = self.make_movement()
        self.client.force_login(self.viewer)
        for file_type in ("excel", "word"):
            response = self.client.get(
                reverse("inventory:export", args=[self.company.pk, file_type])
            )
            self.assertEqual(response.status_code, 200)
        for route, args in (
            ("inventory:item_create", [self.company.pk]),
            ("inventory:warehouse_create", [self.company.pk]),
            ("inventory:movement_create", [self.company.pk]),
            ("inventory:movement_post", [self.company.pk, movement.pk]),
        ):
            with self.subTest(route=route):
                response = self.client.post(reverse(route, args=args), {})
                self.assertEqual(response.status_code, 403)
        movement.refresh_from_db()
        self.assertEqual(movement.status, StockMovement.Status.DRAFT)
        self.assertFalse(StockBalance.objects.filter(company=self.company).exists())
