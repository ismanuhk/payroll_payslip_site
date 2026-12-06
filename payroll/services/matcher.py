from collections import Counter

from django.db import transaction

from payroll.models import Employee, Payslip

M = Payslip.MatchStatus


def classify(slip, employees, counts):
    """Return (match_status, note, employee) for one payslip."""
    if slip.needs_manual_split:
        return M.REVIEW, slip.split_note or "Could not be split safely; fix the source PDF and re-upload", None
    eid = slip.extracted_employee_id
    if not eid:
        return M.UNMATCHED, "No employee ID extracted", None
    emp = employees.get(eid)
    if counts[eid] > 1:
        return M.DUPLICATE, f"Employee ID {eid} appears {counts[eid]} times in the PDF", emp
    if emp is None:
        return M.UNMATCHED, f"Employee ID {eid} is not in the Excel file", None
    if not emp.active:
        return M.INACTIVE, "Employee is inactive / not in the latest Excel file", emp
    if not emp.email:
        return M.NO_EMAIL, "Employee has no valid email address in the Excel file", emp
    if slip.needs_review and not slip.manually_resolved:
        return M.REVIEW, slip.split_note or "Unusual split; confirm the preview", emp
    return M.MATCHED, "", emp


@transaction.atomic
def match_run(run):
    """(Re)classify every payslip that has not entered the sending stage yet."""
    employees = {e.employee_id: e for e in Employee.objects.filter(company=run.company)}
    slips = list(run.payslips.select_related("employee"))
    counts = Counter(s.extracted_employee_id for s in slips if s.extracted_employee_id)
    changed = []
    for s in slips:
        if s.email_status != Payslip.EmailStatus.PENDING:
            continue
        status, note, emp = classify(s, employees, counts)
        old_emp_id = s.employee_id
        s.matching_status, s.matching_note, s.employee = status, note, emp
        if status != M.MATCHED or (emp.pk if emp else None) != old_emp_id:
            s.approved, s.approved_by, s.approved_at = False, None, None
        changed.append(s)
    Payslip.objects.bulk_update(
        changed, ["employee", "matching_status", "matching_note", "approved", "approved_by", "approved_at"],
        batch_size=500,
    )
    return len(changed)
