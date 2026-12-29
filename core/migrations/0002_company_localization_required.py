from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [
        migrations.AlterField(
            model_name="company",
            name="country",
            field=models.CharField(max_length=2),
        ),
        migrations.AlterField(
            model_name="company",
            name="base_currency",
            field=models.CharField(max_length=3),
        ),
        migrations.AlterField(
            model_name="company",
            name="timezone",
            field=models.CharField(max_length=64),
        ),
    ]
