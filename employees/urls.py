from django.urls import path
from . import views

app_name = "employees"
urlpatterns = [
    path("", views.home, name="home"),
    path("new/", views.employee_create, name="employee_create"),
    path("shifts/new/", views.shift_create, name="shift_create"),
    path("attendance/new/", views.attendance_create, name="attendance_create"),
    path("attendance/monthly/", views.attendance_monthly, name="attendance_monthly"),
    path("attendance/<int:record_id>/confirm/", views.attendance_confirm, name="attendance_confirm"),
    path("export/<str:file_type>/", views.export, name="export"),
]
