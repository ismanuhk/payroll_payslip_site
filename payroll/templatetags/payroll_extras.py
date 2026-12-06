from django import template

register = template.Library()

BADGES = {
    "MATCHED": "success", "SENT": "success", "PENDING": "secondary", "SENDING": "info",
    "FAILED": "danger", "REVIEW": "warning", "FILE_NOT_FOUND": "danger", "UNMATCHED": "danger",
    "DUPLICATE": "warning", "NO_EMAIL": "warning", "INACTIVE": "warning",
    "COMPLETED": "success", "PAUSED": "warning", "DRAFT": "secondary",
}


@register.filter
def badge(value):
    return BADGES.get(value, "secondary")
