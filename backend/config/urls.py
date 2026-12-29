from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.conf import settings
from django.http import JsonResponse
from django.db import connection
from django.core.management import call_command
from django.http import HttpResponse, HttpResponseNotAllowed
from django.views.decorators.csrf import csrf_exempt
import os
import secrets
from django.urls import include, path


def readiness(request):
    if connection.vendor != "postgresql":
        return JsonResponse({"status": "not_ready", "reason": "postgresql_not_configured"}, status=503)
    try:
        connection.ensure_connection()
    except Exception:
        return JsonResponse({"status": "not_ready", "reason": "database_unavailable"}, status=503)
    return JsonResponse({"status": "ready", "application": "FINORA", "database": "connected"})


@csrf_exempt
def temporary_migrate(request):
    if request.method == "GET":
        return HttpResponse("""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>تهيئة قاعدة FINORA</title><body style="font-family:Arial;max-width:520px;margin:60px auto;padding:24px;background:#f7faf9;color:#18332c"><h2>تهيئة قاعدة بيانات FINORA</h2><p>أدخل رمز التهيئة المؤقت الذي أعددته في Vercel. يرسل الرمز داخل طلب POST ولا يظهر في عنوان الصفحة.</p><form method="post"><label for="token">رمز التهيئة</label><input id="token" name="token" type="password" required autocomplete="off" style="display:block;width:100%;padding:12px;margin:12px 0 20px;box-sizing:border-box"><button type="submit" style="padding:12px 20px;background:#176b54;color:white;border:0;border-radius:8px">تنفيذ التهيئة</button></form></body></html>""")
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    expected = os.environ.get("FINORA_MIGRATION_TOKEN", "")
    supplied = request.POST.get("token", "")
    if not expected or not supplied or not secrets.compare_digest(expected, supplied):
        return JsonResponse({"status": "forbidden", "token_configured": bool(expected), "expected_length": len(expected), "received_length": len(supplied)}, status=403)
    try:
        call_command("migrate", interactive=False, verbosity=0)
    except Exception:
        return JsonResponse({"status": "migration_failed"}, status=500)
    return JsonResponse({"status": "migrations_applied", "application": "FINORA"})

def health(request):
    database_engine = settings.DATABASES["default"]["ENGINE"]
    return JsonResponse({
        "status": "ok",
        "application": "FINORA",
        "database_configured": database_engine != "django.db.backends.sqlite3",
    })


urlpatterns = [
    path("_internal/migrate/", temporary_migrate, name="temporary_migrate"),
    path("health/", health, name="health"),
    path("health/ready/", readiness, name="readiness"),
    path("admin/", admin.site.urls),
    path("accounts/login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("dashboard.urls")),
]
