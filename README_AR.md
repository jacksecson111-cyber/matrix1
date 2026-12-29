# FINORA — تأسيس Django على Vercel

هذا الفرع يضيف نقطة تشغيل Django إلى مشروع FINORA، مع إعدادات قاعدة بيانات عبر DATABASE_URL وطبقة أولية للشركات والعضويات مع تصفية الشركات حسب عضوية المستخدم.

## التشغيل المحلي
```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cd backend
python manage.py check
python manage.py makemigrations core
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

## متغيرات Vercel المطلوبة قبل استخدام الإنتاج
- DJANGO_SECRET_KEY: مفتاح عشوائي قوي.
- DJANGO_DEBUG=0
- DJANGO_ALLOWED_HOSTS: نطاق Vercel الفعلي والنطاق المخصص.
- DJANGO_CSRF_TRUSTED_ORIGINS: أصول HTTPS المسموح بها.
- DATABASE_URL: اتصال PostgreSQL مُدار ودائم.

لا تستخدم SQLite في Vercel للإنتاج؛ نظام الملفات هناك غير دائم. لا توجد بيانات أو أسرار مرفقة بهذا المستودع.

## الحالة
هذا هو أساس تشغيل Django وواجهة دخول/عرض الشركات. لم تُنقل بعد بقية تطبيقات SYR ولا تعتبر المحاسبة أو العملات أو الفواتير أو المخزون أو الرواتب مكتملة. يجب استيرادها ومراجعتها وإضافة migrations واختبارات العزل قبل اعتماد النظام.
