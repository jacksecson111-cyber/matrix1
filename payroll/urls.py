from django.urls import path
from . import views
app_name="payroll"
urlpatterns=[path("export/<str:file_type>/",views.export,name="export"),path("settings/accounting/",views.accounting_setup,name="accounting_setup"),path("employee/<int:employee_id>/salary/",views.employee_salary_setup,name="employee_salary_setup"),path("",views.home,name="home"),path("run/new/",views.run_create,name="run_create"),path("run/<int:run_id>/approve/",views.run_approve,name="run_approve"),path("run/<int:run_id>/post/",views.run_post,name="run_post"),path("run/<int:run_id>/",views.run_detail,name="run_detail"),path("line/<int:line_id>/pay/",views.line_pay,name="line_pay")]
