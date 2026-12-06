from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .forms import CompanyForm
from .models import AuditLog, Company, Employee, EmailLog, Membership, PayrollRun, Payslip

User = get_user_model()


class MembershipInline(admin.StackedInline):
    model = Membership
    can_delete = False
    max_num = 1


class UserAdmin(BaseUserAdmin):
    inlines = [MembershipInline]
    list_display = ("username", "email", "is_active", "is_superuser", "company_name")

    @admin.display(description="Company")
    def company_name(self, obj):
        m = getattr(obj, "membership", None)
        return m.company.name if m else "-"


admin.site.unregister(User)
admin.site.register(User, UserAdmin)


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    form = CompanyForm
    list_display = ("name", "gmail_sender", "daily_send_limit", "active")


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("company", "employee_id", "employee_name", "email", "active")
    search_fields = ("employee_id", "employee_name", "email")
    list_filter = ("company", "active")


@admin.register(PayrollRun)
class PayrollRunAdmin(admin.ModelAdmin):
    list_display = ("company", "label", "status", "created_by", "created_at")
    list_filter = ("company",)


@admin.register(Payslip)
class PayslipAdmin(admin.ModelAdmin):
    list_display = ("payroll_run", "extracted_employee_id", "matching_status", "email_status", "approved")
    list_filter = ("payroll_run__company", "matching_status", "email_status")
    search_fields = ("extracted_employee_id", "employee__employee_name", "employee__email")
    exclude = ("pdf_file",)


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    list_display = ("payslip", "recipient_email", "status", "attempted_at")
    list_filter = ("status",)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "company", "user", "action", "payroll_run")
    list_filter = ("company",)
    readonly_fields = [f.name for f in AuditLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# Only the main administrator (superuser) may enter the admin panel. Company logins never can,
# even if someone ticks "Staff status" by mistake.
admin.site.has_permission = lambda request: request.user.is_active and request.user.is_superuser
admin.site.site_header = "Payslip Automation: administrator"
