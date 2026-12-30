import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q

class Migration(migrations.Migration):
    initial = True
    dependencies = [
        ("core", "0003_company_details_and_branch"),
        ("parties", "0001_initial"),
        ("currencies", "0002_company_scoped_currencies"),
    ]
    operations = [
        migrations.CreateModel(name="Invoice", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("kind", models.CharField(choices=[("sales","مبيعات"),("purchase","مشتريات")], max_length=10)),
            ("status", models.CharField(choices=[("draft","مسودة"),("issued","معتمدة"),("void","ملغاة")], default="draft", max_length=10)),
            ("number", models.PositiveIntegerField(blank=True, null=True)),
            ("issue_date", models.DateField()),
            ("due_date", models.DateField(blank=True, null=True)),
            ("exchange_rate", models.DecimalField(decimal_places=10, default=1, max_digits=24)),
            ("subtotal", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("discount_total", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("tax_total", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("grand_total", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("notes", models.TextField(blank=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("updated_at", models.DateTimeField(auto_now=True)),
            ("company", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoices", to="core.company")),
            ("currency", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoices", to="currencies.currency")),
            ("party", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="invoices", to="parties.party")),
        ], options={"ordering":["-issue_date","-id"]}),
        migrations.AddConstraint(model_name="invoice", constraint=models.UniqueConstraint(fields=("company","kind","number"), condition=Q(number__isnull=False), name="unique_invoice_number_per_company_kind")),
        migrations.AddConstraint(model_name="invoice", constraint=models.CheckConstraint(condition=Q(exchange_rate__gt=0), name="invoice_exchange_rate_positive")),
        migrations.AddConstraint(model_name="invoice", constraint=models.CheckConstraint(condition=Q(subtotal__gte=0) & Q(discount_total__gte=0) & Q(tax_total__gte=0) & Q(grand_total__gte=0), name="invoice_totals_nonnegative")),
        migrations.CreateModel(name="InvoiceLine", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("description", models.CharField(max_length=255)),
            ("quantity", models.DecimalField(decimal_places=4, max_digits=20)),
            ("unit_price", models.DecimalField(decimal_places=4, max_digits=24)),
            ("discount_amount", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("tax_rate", models.DecimalField(decimal_places=4, default=0, max_digits=9)),
            ("tax_amount", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("line_total", models.DecimalField(decimal_places=4, default=0, max_digits=24)),
            ("invoice", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="lines", to="sales.invoice")),
        ]),
        migrations.AddConstraint(model_name="invoiceline", constraint=models.CheckConstraint(condition=Q(quantity__gt=0), name="invoice_line_quantity_positive")),
        migrations.AddConstraint(model_name="invoiceline", constraint=models.CheckConstraint(condition=Q(unit_price__gte=0) & Q(discount_amount__gte=0) & Q(tax_rate__gte=0) & Q(tax_amount__gte=0) & Q(line_total__gte=0), name="invoice_line_amounts_nonnegative")),
    ]
