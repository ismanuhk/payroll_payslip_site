from .access import get_company


def company_context(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {"current_company": get_company(request)}
