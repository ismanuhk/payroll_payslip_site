from payroll.models import AuditLog


def audit(request, action, run=None, details=""):
    user = request.user if request is not None and request.user.is_authenticated else None
    ip = request.META.get("REMOTE_ADDR") if request is not None else None
    company = run.company if run is not None else getattr(request, "company", None)
    AuditLog.objects.create(user=user, company=company, action=action, payroll_run=run,
                            details=str(details)[:2000], ip_address=ip)


def audit_user(user_id, action, run=None, details=""):
    AuditLog.objects.create(user_id=user_id, company=run.company if run is not None else None,
                            action=action, payroll_run=run, details=str(details)[:2000])
