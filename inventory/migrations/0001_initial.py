import django.db.models.deletion
import django.utils.timezone
from decimal import Decimal
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0003_company_details_and_branch"),
        ("currencies", "0001_initial"),
    ]
    operations = [
        migrations.CreateModel(
            name="Item",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=50)),
                ("barcode", models.CharField(blank=True, max_length=100)),
                ("name", models.CharField(max_length=200)),
                ("description", models.TextField(blank=True)),
                ("kind", models.CharField(choices=[("product", "صنف مخزني"), ("service", "خدمة")], default="product", max_length=10)),
                ("unit_name", models.CharField(default="قطعة", max_length=40)),
                ("track_stock", models.BooleanField(default=True)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="inventory_items", to="core.company")),
            ],
            options={"ordering": ["company_id", "code"]},
        ),
        migrations.CreateModel(
            name="Warehouse",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=30)),
                ("name", models.CharField(max_length=150)),
                ("address", models.TextField(blank=True)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("branch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="warehouses", to="core.branch")),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="warehouses", to="core.company")),
            ],
            options={"ordering": ["company_id", "code"]},
        ),
        migrations.CreateModel(
            name="StockBalance",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity", models.DecimalField(decimal_places=4, default=Decimal("0"), max_digits=20)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_balances", to="core.company")),
                ("item", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="balances", to="inventory.item")),
                ("warehouse", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="balances", to="inventory.warehouse")),
            ],
        ),
        migrations.CreateModel(
            name="StockMovement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("movement_date", models.DateField()),
                ("direction", models.CharField(choices=[("in", "إدخال"), ("out", "إخراج"), ("adjustment", "تسوية موجبة")], max_length=12)),
                ("quantity", models.DecimalField(decimal_places=4, max_digits=20)),
                ("unit_cost", models.DecimalField(decimal_places=4, default=Decimal("0"), max_digits=20)),
                ("reference", models.CharField(blank=True, max_length=100)),
                ("description", models.CharField(blank=True, max_length=255)),
                ("status", models.CharField(choices=[("draft", "مسودة"), ("posted", "مرحّلة")], default="draft", max_length=10)),
                ("posted_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_movements", to="core.company")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_stock_movements", to=settings.AUTH_USER_MODEL)),
                ("currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="stock_movements", to="currencies.currency")),
                ("item", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="movements", to="inventory.item")),
                ("posted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="posted_stock_movements", to=settings.AUTH_USER_MODEL)),
                ("warehouse", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="movements", to="inventory.warehouse")),
            ],
            options={"ordering": ["-movement_date", "-id"]},
        ),
        migrations.AddConstraint(model_name="item", constraint=models.UniqueConstraint(fields=("company", "code"), name="inventory_unique_item_code")),
        migrations.AddConstraint(model_name="item", constraint=models.UniqueConstraint(condition=~models.Q(barcode=""), fields=("company", "barcode"), name="inventory_unique_item_barcode")),
        migrations.AddConstraint(model_name="item", constraint=models.CheckConstraint(condition=models.Q(("kind", "product"), ("track_stock", True)) | models.Q(("kind", "service"), ("track_stock", False)), name="inventory_service_not_stock_tracked")),
        migrations.AddConstraint(model_name="warehouse", constraint=models.UniqueConstraint(fields=("company", "code"), name="inventory_unique_warehouse_code")),
        migrations.AddConstraint(model_name="stockbalance", constraint=models.UniqueConstraint(fields=("warehouse", "item"), name="inventory_unique_warehouse_item_balance")),
        migrations.AddConstraint(model_name="stockbalance", constraint=models.CheckConstraint(condition=models.Q(("quantity__gte", 0)), name="inventory_stock_balance_nonnegative")),
        migrations.AddConstraint(model_name="stockmovement", constraint=models.CheckConstraint(condition=models.Q(("quantity__gt", 0)), name="inventory_movement_quantity_positive")),
        migrations.AddConstraint(model_name="stockmovement", constraint=models.CheckConstraint(condition=models.Q(("unit_cost__gte", 0)), name="inventory_movement_cost_nonnegative")),
    ]
