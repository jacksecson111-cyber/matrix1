from django.urls import path
from . import views

app_name = "sales"
urlpatterns = [
    path("", views.invoice_list, name="invoice_list"),
    path("export/excel/", views.invoice_export_excel, name="invoice_export_excel"),
    path("export/word/", views.invoice_export_word, name="invoice_export_word"),
    path("notes/", views.draft_notes, name="draft_notes"),
    path("reports/", views.sales_reports, name="sales_reports"),
    path("reports/export/<str:file_type>/", views.sales_reports_export, name="sales_reports_export"),
    path("reports/aging/", views.receivables_payables_aging, name="receivables_payables_aging"),
    path("reports/aging/export/<str:file_type>/", views.receivables_payables_aging_export, name="receivables_payables_aging_export"),
    path("parties/<int:party_id>/statement/", views.party_statement, name="party_statement"),
    path("parties/<int:party_id>/statement/excel/", views.party_statement_export_excel, name="party_statement_export_excel"),
    path("parties/<int:party_id>/statement/word/", views.party_statement_export_word, name="party_statement_export_word"),
    path("notes/<int:note_id>/", views.draft_note_detail, name="draft_note_detail"),
    path("new/", views.invoice_create, name="invoice_create"),
    path("tax-codes/", views.tax_code_list, name="tax_code_list"),
    path("accounting-settings/", views.invoice_accounting_settings, name="invoice_accounting_settings"),
    path("<int:invoice_id>/print/", views.invoice_print, name="invoice_print"),
    path("<int:invoice_id>/word/", views.invoice_export_single_word, name="invoice_export_single_word"),
    path("<int:invoice_id>/excel/", views.invoice_export_single_excel, name="invoice_export_single_excel"),
    path("<int:invoice_id>/", views.invoice_detail, name="invoice_detail"),
]
