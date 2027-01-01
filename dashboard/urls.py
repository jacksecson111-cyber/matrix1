from django.urls import path
from . import views

app_name = "dashboard"
urlpatterns = [
    path("", views.home, name="home"),
    path("companies/", views.companies, name="companies"),
    path("companies/create/", views.company_create, name="company_create"),
    path("companies/<int:company_id>/", views.company_overview, name="company_overview"),
    path("companies/<int:company_id>/accounts/", views.accounts, name="accounts"),
    path("companies/<int:company_id>/currencies/", views.company_currencies, name="company_currencies"),
    path("companies/<int:company_id>/parties/", views.parties, name="parties"),
    path("companies/<int:company_id>/reports/trial-balance/", views.trial_balance, name="trial_balance"),
    path("companies/<int:company_id>/reports/trial-balance/excel/", views.trial_balance_export_excel, name="trial_balance_export_excel"),
    path("companies/<int:company_id>/reports/trial-balance/word/", views.trial_balance_export_word, name="trial_balance_export_word"),
    path("companies/<int:company_id>/reports/general-ledger/", views.general_ledger, name="general_ledger"),
    path("companies/<int:company_id>/reports/general-ledger/export/<str:file_type>/", views.general_ledger_export, name="general_ledger_export"),
    path("companies/<int:company_id>/reports/income-statement/", views.income_statement, name="income_statement"),
    path("companies/<int:company_id>/reports/income-statement/export/<str:file_type>/", views.income_statement_export, name="income_statement_export"),
    path("companies/<int:company_id>/reports/balance-sheet/", views.balance_sheet, name="balance_sheet"),
    path("companies/<int:company_id>/reports/balance-sheet/export/<str:file_type>/", views.balance_sheet_export, name="balance_sheet_export"),
    path("companies/<int:company_id>/periods/<int:period_id>/close/", views.accounting_period_close, name="accounting_period_close"),
    path("companies/<int:company_id>/periods/<int:period_id>/reopen/", views.accounting_period_reopen, name="accounting_period_reopen"),
    path("companies/<int:company_id>/fiscal-years/<int:year_id>/close/", views.fiscal_year_close, name="fiscal_year_close"),
    path("companies/<int:company_id>/fiscal-years/<int:year_id>/reopen/", views.fiscal_year_reopen, name="fiscal_year_reopen"),
    path("companies/<int:company_id>/journals/", views.journals, name="journals"),
    path("companies/<int:company_id>/journals/<int:entry_id>/", views.journal_detail, name="journal_detail"),
    path("companies/<int:company_id>/journals/<int:entry_id>/post/", views.journal_post, name="journal_post"),
]
