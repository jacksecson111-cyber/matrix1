import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("sales", "0010_company_tax_codes_and_invoice_snapshots"),
    ]

    operations = [
        migrations.AlterField(
            model_name="draftnote",
            name="author",
            field=models.ForeignKey(
                db_index=False,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="finora_draft_notes",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddIndex(
            model_name="draftnote",
            index=models.Index(fields=["author"], name="sales_draftnote_author_idx"),
        ),
    ]
