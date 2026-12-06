"""Who may see what: every payroll page works on exactly one company."""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from .models import Company


def get_company(request):
    """Company users are locked to their own company. Superusers pick one (stored in the session)."""
    user = request.user
    if not user.is_authenticated:
        return None
    membership = getattr(user, "membership", None)
    if membership is not None:
        return membership.company if membership.company.active else None
    if user.is_superuser:
        cid = request.session.get("company_id")
        if cid:
            return Company.objects.filter(pk=cid, active=True).first()
    return None


def company_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        company = get_company(request)
        if company is None:
            if request.user.is_superuser:
                return redirect("companies")
            raise PermissionDenied
        request.company = company
        return view(request, *args, **kwargs)
    return wrapper


def superuser_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper
