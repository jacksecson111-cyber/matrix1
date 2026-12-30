from django.urls import path
from . import views

app_name = "sales"
urlpatterns = [
    path("", views.invoice_list, name="invoice_list"),
    path("new/", views.invoice_create, name="invoice_create"),
    path("accounting-settings/", views.invoice_accounting_settings, name="invoice_accounting_settings"),
    path("<int:invoice_id>/print/", views.invoice_print, name="invoice_print"),
    path("<int:invoice_id>/", views.invoice_detail, name="invoice_detail"),
]
