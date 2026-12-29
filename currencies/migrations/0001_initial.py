from django.db import migrations, models
import django.core.validators

class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="Currency",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=3, unique=True, validators=[django.core.validators.RegexValidator(regex="^[A-Z]{3}$", message="رمز العملة يجب أن يتكون من ثلاثة أحرف إنجليزية كبيرة.")])),
                ("name_ar", models.CharField(max_length=100)),
                ("name_en", models.CharField(blank=True, max_length=100)),
                ("symbol", models.CharField(blank=True, max_length=10)),
                ("decimal_places", models.PositiveSmallIntegerField(default=2, validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(4)])),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={"ordering": ["code"], "verbose_name": "عملة", "verbose_name_plural": "كتالوج العملات"},
        ),
    ]
