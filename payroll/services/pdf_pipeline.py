import re

try:
    import pymupdf as fitz
except ImportError:
    import fitz
from django.core.files.base import ContentFile

from payroll.models import PayrollRun, Payslip

from . import matcher
from .pdf_splitter import id_pattern, split_page


class ProcessingError(Exception):
    pass


def _safe(value):
    return re.sub(r"[^A-Za-z0-9_-]", "_", value)[:40]


def process_pdf(run):
    if run.payslips.exclude(email_status=Payslip.EmailStatus.PENDING).exists():
        raise ProcessingError("Sending has already started for this run; the PDF can no longer be reprocessed.")
    if not run.source_pdf:
        raise ProcessingError("No PDF uploaded.")
    try:
        src = fitz.open(run.source_pdf.path)
    except Exception as exc:  # noqa: BLE001
        raise ProcessingError(f"Could not open the PDF: {exc}") from exc
    if src.needs_pass:
        src.close()
        raise ProcessingError("The PDF is password protected.")

    for old in run.payslips.all():
        old.pdf_file.delete(save=False)
    run.payslips.all().delete()

    pattern = id_pattern(run.company)
    report = {"pages": len(src), "payslips": 0, "blocked": 0, "review": 0}
    batch = []
    try:
        for pno in range(len(src)):
            for s in split_page(src, pno, pattern):
                p = Payslip(
                    payroll_run=run, extracted_employee_id=s.employee_id, source_page=s.page_number,
                    slice_index=s.index, needs_review=s.needs_review, needs_manual_split=s.needs_manual_split,
                    split_note=s.note,
                )
                p.pdf_file.save(f"{_safe(s.employee_id) or 'page'}_p{s.page_number}_{s.index}.pdf",
                                ContentFile(s.pdf_bytes), save=False)
                batch.append(p)
                report["payslips"] += 1
                report["blocked"] += int(s.needs_manual_split)
                report["review"] += int(s.needs_review and not s.needs_manual_split)
                if len(batch) >= 200:
                    Payslip.objects.bulk_create(batch)
                    batch = []
        if batch:
            Payslip.objects.bulk_create(batch)
    finally:
        src.close()

    matcher.match_run(run)
    run.pdf_report = report
    run.status = PayrollRun.Status.PDF_PROCESSED
    run.test_passed = False
    run.save(update_fields=["pdf_report", "status", "test_passed"])
    return report
