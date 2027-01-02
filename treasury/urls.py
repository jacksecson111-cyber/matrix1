from django.urls import path
from . import views

app_name = "treasury"
urlpatterns = [
    path("", views.treasury_home, name="home"),
    path("accounts/new/", views.treasury_account_create, name="account_create"),
    path("fx-settings/", views.treasury_fx_settings, name="fx_settings"),
    path("transactions/new/", views.transaction_create, name="transaction_create"),
    path("transfers/new/", views.transfer_create, name="transfer_create"),
    path("transfers/<int:transfer_id>/post/", views.transfer_post, name="transfer_post"),
    path("transactions/<int:transaction_id>/post/", views.transaction_post, name="transaction_post"),
    path("transactions/export/<str:file_type>/", views.transaction_export, name="transaction_export"),
    path("statements/new/", views.statement_create, name="statement_create"),
    path("statements/<int:statement_id>/", views.statement_detail, name="statement_detail"),
    path("statements/<int:statement_id>/export/<str:file_type>/", views.statement_export, name="statement_export"),
    path("statements/<int:statement_id>/lines/<int:line_id>/match/", views.statement_match, name="statement_match"),
    path("statements/<int:statement_id>/lines/<int:line_id>/ignore/", views.statement_ignore, name="statement_ignore"),
    path("statements/<int:statement_id>/lines/<int:line_id>/restore/", views.statement_restore_ignored, name="statement_restore_ignored"),
    path("statements/<int:statement_id>/complete/", views.statement_complete, name="statement_complete"),
]
