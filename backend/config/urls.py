from django.contrib import admin
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth import views as auth_views
from django.contrib.auth.password_validation import validate_password
from django.conf import settings
from django.db import connection, transaction
from django.http import JsonResponse, HttpResponse
from django.shortcuts import redirect, render
from django.urls import include, path
import hmac
import os


def _secure_setup_response(response):
    response["Cache-Control"] = "no-store, max-age=0"
    response["Pragma"] = "no-cache"
    # Django requires a same-origin Referer on HTTPS POSTs when Origin is absent.
    # "no-referrer" can cause browsers to send Origin: null, which must be rejected.
    response["Referrer-Policy"] = "same-origin"
    response["X-Content-Type-Options"] = "nosniff"
    return response



def csrf_failure(request, reason=""):
    # Print only non-secret CSRF diagnostics; never log tokens or submitted values.
    origin = request.META.get("HTTP_ORIGIN", "")
    referer = request.META.get("HTTP_REFERER", "")
    origin_host = origin.split("://", 1)[-1].split("/", 1)[0] if origin else ""
    referer_origin = referer.split("://", 1)[0] + "://" + referer.split("://", 1)[-1].split("/", 1)[0] if referer else ""
    print(
        "FINORA_CSRF_REJECTED "
        f"reason={reason!r} method={request.method} host={request.get_host()} "
        f"origin_host={origin_host!r} referer_origin={referer_origin!r} "
        f"csrf_cookie_present={bool(request.COOKIES.get('csrftoken'))} "
        f"csrf_form_present={bool(request.POST.get('csrfmiddlewaretoken'))}",
        flush=True,
    )
    response = HttpResponse("تم رفض الطلب لأسباب تتعلق بحماية CSRF. أعد تحميل الصفحة وحاول مجدداً.")
    response.status_code = 403
    return _secure_setup_response(response)


def first_owner_setup(request):
    User = get_user_model()
    if User.objects.filter(is_superuser=True).exists():
        return HttpResponse("تم إغلاق إعداد المالك الأول بالفعل.", status=410)

    expected_token = os.environ.get("FINORA_BOOTSTRAP_TOKEN", "")
    if not expected_token:
        return HttpResponse("إعداد إنشاء المالك الأول غير مفعّل.", status=503)

    if request.method == "POST":
        supplied_token = request.POST.get("setup_token", "")
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")
        password_confirm = request.POST.get("password_confirm", "")
        if not hmac.compare_digest(supplied_token, expected_token):
            messages.error(request, "رمز التفعيل غير صحيح.")
        elif username != "MidoA25":
            messages.error(request, "اسم المستخدم المعتمد هو MidoA25.")
        elif password != password_confirm:
            messages.error(request, "كلمتا المرور غير متطابقتين.")
        else:
            try:
                with transaction.atomic():
                    if connection.vendor == "postgresql":
                        with connection.cursor() as cursor:
                            cursor.execute("SELECT pg_advisory_xact_lock(724190261)")
                    if User.objects.filter(is_superuser=True).exists():
                        return HttpResponse("تم إغلاق إعداد المالك الأول بالفعل.", status=410)
                    user = User(username=username, email=email, is_staff=True, is_superuser=True, is_active=True)
                    validate_password(password, user)
                    user.set_password(password)
                    user.save()
                login(request, user)
                response = redirect("dashboard:home")
                return _secure_setup_response(response)
            except Exception as exc:
                from django.core.exceptions import ValidationError
                if isinstance(exc, ValidationError):
                    messages.error(request, "كلمة المرور غير مقبولة: " + " ".join(exc.messages))
                else:
                    messages.error(request, "تعذر إنشاء الحساب. تحقق من البيانات وحاول مجدداً.")
    response = render(request, "registration/first_owner_setup.html", {"username": "MidoA25"})
    response["X-Robots-Tag"] = "noindex, nofollow"
    return _secure_setup_response(response)


def readiness(request):
    if connection.vendor != "postgresql":
        return JsonResponse({"status": "not_ready", "reason": "postgresql_not_configured"}, status=503)
    try:
        connection.ensure_connection()
    except Exception:
        return JsonResponse({"status": "not_ready", "reason": "database_unavailable"}, status=503)
    return JsonResponse({"status": "ready", "application": "FINORA", "database": "connected"})


def health(request):
    database_engine = settings.DATABASES["default"]["ENGINE"]
    return JsonResponse({
        "status": "ok",
        "application": "FINORA",
        "database_configured": database_engine != "django.db.backends.sqlite3",
    })


urlpatterns = [
    path("health/", health, name="health"),
    path("health/ready/", readiness, name="readiness"),
    path("_setup/first-owner/", first_owner_setup, name="first_owner_setup"),
    path("admin/", admin.site.urls),
    path("accounts/login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("companies/<int:company_id>/sales/", include("sales.urls")),
    path("companies/<int:company_id>/treasury/", include("treasury.urls")),
    path("companies/<int:company_id>/inventory/", include("inventory.urls")),
    path("companies/<int:company_id>/employees/", include("employees.urls")),
    path("companies/<int:company_id>/payroll/", include("payroll.urls")),
    path("", include("dashboard.urls")),
]
