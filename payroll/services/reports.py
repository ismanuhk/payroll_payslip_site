from io import BytesIO

from django.db.models import Count
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font

from payroll.models import EmailLog


def _s(v):
    """Neutralise spreadsheet formulas coming from untrusted cells."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        return "'" + v
    return v


def _dt(v):
    return timezone.localtime(v).replace(tzinfo=None) if v else None


def _sheet(wb, title, header, rows, first=False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append(r)
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(60, max(len(str(c.value or "")) for c in col[:200]) + 2)
    ws.freeze_panes = "A2"
    return ws


def build_report(run):
    wb = Workbook()
    summary = [["Payroll month", run.label], ["Total payslips", run.payslips.count()], []]
    summary.append(["Email status", "Count"])
    for row in run.payslips.values("email_status").annotate(c=Count("id")).order_by("email_status"):
        summary.append([row["email_status"], row["c"]])
    summary += [[], ["Matching status", "Count"]]
    for row in run.payslips.values("matching_status").annotate(c=Count("id")).order_by("matching_status"):
        summary.append([row["matching_status"], row["c"]])
    _sheet(wb, "Summary", ["Item", "Value"], summary, first=True)

    rows = []
    for p in run.payslips.select_related("employee"):
        e = p.employee
        rows.append([
            _s(p.extracted_employee_id), _s(e.employee_name if e else ""), _s(p.recipient_email or (e.email if e else "")),
            _s(p.filename), p.get_matching_status_display(), p.get_email_status_display(), p.source_page,
            _dt(p.sent_at), p.attempts, _s(p.matching_note), _s(p.error_message),
        ])
    _sheet(wb, "Payslips", ["Employee ID", "Name", "Email", "Filename", "Matching", "Email status", "PDF page",
                            "Sent at", "Attempts", "Matching note", "Error details"], rows)

    logs = [[_s(l.payslip.extracted_employee_id), _s(l.recipient_email), l.get_status_display(), _dt(l.attempted_at),
             _s(l.provider_message_id), _s(l.error_message)]
            for l in EmailLog.objects.filter(payslip__payroll_run=run).select_related("payslip").order_by("attempted_at")]
    _sheet(wb, "Email log", ["Employee ID", "Recipient", "Result", "Attempted at", "Gmail message ID", "Error"], logs)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
