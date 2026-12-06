from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("login/", auth_views.LoginView.as_view(template_name="payroll/login.html", redirect_authenticated_user=True), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", views.dashboard, name="dashboard"),
    path("companies/", views.companies, name="companies"),
    path("companies/<int:company_id>/select/", views.select_company, name="select_company"),
    path("runs/<int:run_id>/", views.run_detail, name="run_detail"),
    path("runs/<int:run_id>/excel/", views.upload_excel, name="upload_excel"),
    path("runs/<int:run_id>/pdf/", views.upload_pdf, name="upload_pdf"),
    path("runs/<int:run_id>/rematch/", views.rematch, name="rematch"),
    path("runs/<int:run_id>/approve-matched/", views.approve_matched, name="approve_matched"),
    path("runs/<int:run_id>/send/", views.start_send, name="start_send"),
    path("runs/<int:run_id>/pause/", views.pause_send, name="pause_send"),
    path("runs/<int:run_id>/test-passed/", views.mark_test_passed, name="mark_test_passed"),
    path("runs/<int:run_id>/progress/", views.progress, name="progress"),
    path("runs/<int:run_id>/report/", views.export_report, name="export_report"),
    path("payslips/<int:payslip_id>/", views.payslip_detail, name="payslip_detail"),
    path("payslips/<int:payslip_id>/pdf/", views.payslip_pdf, name="payslip_pdf"),
    path("payslips/<int:payslip_id>/approve/", views.toggle_approval, name="toggle_approval"),
    path("payslips/<int:payslip_id>/confirm-split/", views.confirm_split, name="confirm_split"),
    path("payslips/<int:payslip_id>/test-send/", views.test_send, name="test_send"),
    path("payslips/<int:payslip_id>/resolve/", views.resolve_send, name="resolve_send"),
    path("gmail/", views.gmail_status, name="gmail_status"),
    path("gmail/connect/", views.gmail_connect, name="gmail_connect"),
    path("gmail/callback/", views.gmail_callback, name="gmail_callback"),
    path("gmail/disconnect/", views.gmail_disconnect, name="gmail_disconnect"),
    path("audit/", views.audit_log, name="audit_log"),
]
