from django.urls import path
from . import views

app_name = "treasury"
urlpatterns = [
    path("", views.treasury_home, name="home"),
    path("accounts/new/", views.treasury_account_create, name="account_create"),
    path("transactions/new/", views.transaction_create, name="transaction_create"),
    path("transfers/new/", views.transfer_create, name="transfer_create"),
    path("transfers/<int:transfer_id>/post/", views.transfer_post, name="transfer_post"),
    path("transactions/<int:transaction_id>/post/", views.transaction_post, name="transaction_post"),
    path("transactions/export/<str:file_type>/", views.transaction_export, name="transaction_export"),
]
