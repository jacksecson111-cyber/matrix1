from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.conf import settings
from django.http import JsonResponse
from django.db import connection
from django.core.management import call_command
from django.http import HttpResponseNotAllowed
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


def temporary_migrate(request):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    expected = os.environ.get("FINORA_MIGRATION_TOKEN", "")
    supplied = request.GET.get("token", "")
    if not expected or not supplied or not secrets.compare_digest(expected, supplied):
        return JsonResponse({"status": "forbidden"}, status=403)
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
