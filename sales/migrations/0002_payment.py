import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q

class Migration(migrations.Migration):
    dependencies = [("sales", "0001_initial")]
    operations = [
        migrations.CreateModel(name="Payment", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("payment_date", models.DateField()),
            ("amount", models.DecimalField(decimal_places=4, max_digits=24)),
            ("reference", models.CharField(blank=True, max_length=100)),
            ("notes", models.TextField(blank=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("invoice", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payments", to="sales.invoice")),
        ], options={"ordering":["-payment_date","-id"]}),
        migrations.AddConstraint(model_name="payment", constraint=models.CheckConstraint(condition=Q(amount__gt=0), name="invoice_payment_amount_positive")),
    ]
