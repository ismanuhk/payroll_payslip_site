"""Sending logic with duplicate-send protection.

State machine per payslip:  PENDING -> SENDING -> SENT | FAILED | REVIEW | FILE_NOT_FOUND
  * SENDING is committed to the database BEFORE the Gmail call.
  * Only a definite success becomes SENT; only a definite rejection becomes FAILED.
  * Anything uncertain (timeout, 5xx, crash) becomes REVIEW and is never retried automatically.
  * Quota/auth rejections are definite non-sends: the payslip goes back to PENDING and the batch stops.
"""
import base64
import calendar
import json
import re
from email.message import EmailMessage
from email.utils import make_msgid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone
from googleapiclient.errors import HttpError

from payroll.models import EmailLog, Payslip

ES = Payslip.EmailStatus
LS = EmailLog.Status
QUOTA_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "quotaExceeded"}


class QuotaStop(Exception):
    """Batch must stop: Gmail refused for quota/authentication reasons (message NOT sent)."""


def _safe_filename(payslip):
    run = payslip.payroll_run
    eid = re.sub(r"[^A-Za-z0-9_.-]", "_", payslip.employee.employee_id)
    return f"Payslip_{calendar.month_name[run.payroll_month]}_{run.payroll_year}_{eid}.pdf"


def build_message(payslip, recipient, subject_prefix=""):
    run, emp = payslip.payroll_run, payslip.employee
    company = run.company
    ctx = {"month": calendar.month_name[run.payroll_month], "year": run.payroll_year,
           "employee_id": emp.employee_id, "employee_name": emp.employee_name, "company": company.name}
    subject = subject_prefix + company.email_subject_template.format(**ctx)
    with payslip.pdf_file.open("rb") as fh:
        pdf_bytes = fh.read()
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("Stored payslip is not a valid PDF")
    domain = company.gmail_sender.split("@")[-1]
    rfc_id = make_msgid(idstring=f"payslip{payslip.pk}", domain=domain)
    msg = EmailMessage()
    msg["From"] = company.gmail_sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["Message-ID"] = rfc_id
    msg.set_content(
        f"Dear {emp.employee_name},\n\n"
        f"Please find attached your payslip for {ctx['month']} {ctx['year']}.\n\n"
        "This email contains confidential information intended only for you. If you received it by "
        "mistake, please delete it and notify the sender.\n\n"
        f"Regards,\n{company.name} \n People Management Service \n"
    )
    msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename=_safe_filename(payslip))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return raw, rfc_id, subject


def _reason(exc):
    try:
        return json.loads(exc.content.decode())["error"]["errors"][0]["reason"]
    except Exception:  # noqa: BLE001
        return ""


def _log(payslip, status, recipient, subject="", rfc_id="", provider_id="", error=""):
    EmailLog.objects.create(payslip=payslip, recipient_email=recipient, subject=subject, rfc_message_id=rfc_id,
                            provider_message_id=provider_id, status=status, error_message=error[:1000])


def send_payslip(service, payslip_id):
    """Returns SENT | FAILED | REVIEW | FILE_NOT_FOUND | SKIPPED. Raises QuotaStop."""
    with transaction.atomic():
        p = (Payslip.objects.select_for_update(of=("self",))
             .select_related("employee", "payroll_run__company").get(pk=payslip_id))
        if (p.email_status != ES.PENDING or not p.approved or p.employee is None
                or p.matching_status != Payslip.MatchStatus.MATCHED or p.needs_manual_split):
            return "SKIPPED"
        clash = (Payslip.objects.filter(payroll_run=p.payroll_run, employee=p.employee,
                                        email_status__in=[ES.SENT, ES.SENDING, ES.REVIEW]).exclude(pk=p.pk))
        if clash.exists():
            p.email_status, p.error_message = ES.REVIEW, "Another payslip for this employee was already sent or is in review."
            p.save(update_fields=["email_status", "error_message"])
            return "REVIEW"
        recipient = p.employee.email
        try:
            validate_email(recipient)
        except ValidationError:
            p.email_status, p.error_message = ES.FAILED, f"Invalid recipient email: {recipient!r}"
            p.save(update_fields=["email_status", "error_message"])
            return "FAILED"
        if not p.file_exists():
            p.email_status, p.error_message = ES.FILE_NOT_FOUND, "Payslip PDF is missing from storage."
            p.save(update_fields=["email_status", "error_message"])
            return "FILE_NOT_FOUND"
        p.email_status, p.recipient_email, p.error_message = ES.SENDING, recipient, ""
        p.attempts += 1
        p.save(update_fields=["email_status", "recipient_email", "error_message", "attempts"])
    # SENDING is committed here, before the network call.

    try:
        raw, rfc_id, subject = build_message(p, recipient)
    except Exception as exc:  # noqa: BLE001
        p.email_status, p.error_message = ES.FAILED, f"Could not build email: {exc}"
        p.save(update_fields=["email_status", "error_message"])
        _log(p, LS.FAILED, recipient, error=p.error_message)
        return "FAILED"

    try:
        resp = service.users().messages().send(userId="me", body={"raw": raw}).execute(num_retries=0)
    except HttpError as exc:
        status = getattr(exc.resp, "status", 0)
        reason = _reason(exc)
        detail = f"HTTP {status} {reason}: {str(exc)[:300]}"
        if status == 429 or (status == 403 and reason in QUOTA_REASONS) or status == 401:
            p.email_status, p.error_message = ES.PENDING, ""
            p.save(update_fields=["email_status", "error_message"])
            _log(p, LS.DEFERRED, recipient, subject, rfc_id, error=detail)
            raise QuotaStop(("Gmail quota/rate limit reached" if status != 401 else "Gmail authorisation failed")
                            + f" ({detail}). Nothing was sent for this payslip.") from exc
        if 400 <= status < 500:
            p.email_status, p.error_message = ES.FAILED, detail
            p.save(update_fields=["email_status", "error_message"])
            _log(p, LS.FAILED, recipient, subject, rfc_id, error=detail)
            return "FAILED"
        p.email_status = ES.REVIEW
        p.error_message = f"Uncertain result ({detail}). Check the Gmail Sent folder before retrying."
        p.save(update_fields=["email_status", "error_message"])
        _log(p, LS.UNCERTAIN, recipient, subject, rfc_id, error=detail)
        return "REVIEW"
    except Exception as exc:  # noqa: BLE001  (timeouts, connection resets, ...)
        p.email_status = ES.REVIEW
        p.error_message = f"Uncertain result ({type(exc).__name__}: {exc}). Check the Gmail Sent folder before retrying."
        p.save(update_fields=["email_status", "error_message"])
        _log(p, LS.UNCERTAIN, recipient, subject, rfc_id, error=p.error_message)
        return "REVIEW"

    p.email_status, p.sent_at, p.error_message = ES.SENT, timezone.now(), ""
    p.save(update_fields=["email_status", "sent_at", "error_message"])
    _log(p, LS.SENT, recipient, subject, rfc_id, provider_id=resp.get("id", ""))
    return "SENT"


def send_test(service, payslip, recipient):
    """Send a payslip to an approved TEST address. Does not change the payslip's own status."""
    if recipient not in payslip.payroll_run.company.test_recipient_list():
        raise ValueError("Recipient is not an approved test address for this company")
    raw, rfc_id, subject = build_message(payslip, recipient, subject_prefix="[TEST] ")
    try:
        resp = service.users().messages().send(userId="me", body={"raw": raw}).execute(num_retries=0)
    except Exception as exc:  # noqa: BLE001
        _log(payslip, LS.TEST_FAILED, recipient, subject, rfc_id, error=str(exc))
        raise
    _log(payslip, LS.TEST_SENT, recipient, subject, rfc_id, provider_id=resp.get("id", ""))
    return resp.get("id", "")


def resolve_review(payslip, action):
    """Admin decision for REVIEW / FAILED sends. 'sent' = verified in Gmail Sent; 'retry' = verified NOT sent."""
    if payslip.email_status not in (ES.REVIEW, ES.FAILED):
        raise ValueError("Only REVIEW or FAILED payslips can be resolved.")
    if action == "sent":
        payslip.email_status, payslip.sent_at = ES.SENT, payslip.sent_at or timezone.now()
        payslip.error_message = "Confirmed as sent by administrator."
    elif action == "retry":
        payslip.email_status, payslip.error_message = ES.PENDING, ""
    else:
        raise ValueError("Unknown action")
    payslip.save(update_fields=["email_status", "sent_at", "error_message"])
