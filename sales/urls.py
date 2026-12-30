from django.urls import path
from . import views

app_name = "sales"
urlpatterns = [
    path("", views.invoice_list, name="invoice_list"),
    path("new/", views.invoice_create, name="invoice_create"),
    path("<int:invoice_id>/", views.invoice_detail, name="invoice_detail"),
]
