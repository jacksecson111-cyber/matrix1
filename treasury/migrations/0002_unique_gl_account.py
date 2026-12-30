from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("treasury", "0001_initial"),
    ]
    operations = [
        migrations.AddConstraint(
            model_name="treasuryaccount",
            constraint=models.UniqueConstraint(fields=("company", "gl_account"), name="unique_treasury_gl_account_per_company"),
        ),
    ]
