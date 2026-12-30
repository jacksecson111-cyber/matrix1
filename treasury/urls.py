from django.urls import path
from . import views

app_name = "treasury"
urlpatterns = [
    path("", views.treasury_home, name="home"),
    path("accounts/new/", views.treasury_account_create, name="account_create"),
    path("transactions/new/", views.transaction_create, name="transaction_create"),
    path("transactions/<int:transaction_id>/post/", views.transaction_post, name="transaction_post"),
    path("transactions/export/<str:file_type>/", views.transaction_export, name="transaction_export"),
]
