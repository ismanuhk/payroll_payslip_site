import logging
import threading
import time
from datetime import timedelta

from django.db import connection
from django.db.models import Q
from django.utils import timezone

from payroll.models import EmailLog, PayrollRun, Payslip

from . import gmail_service, sender
from .audit import audit_user

log = logging.getLogger(__name__)
STALE_AFTER = timedelta(minutes=2)
ES = Payslip.EmailStatus


def eligible(run):
    return run.payslips.filter(email_status=ES.PENDING, approved=True, matching_status=Payslip.MatchStatus.MATCHED,
                               needs_manual_split=False)


def sent_last_24h(company):
    """Rolling 24h count of what this company's sender account sent through the app (real + test)."""
    since = timezone.now() - timedelta(hours=24)
    return EmailLog.objects.filter(payslip__payroll_run__company=company, attempted_at__gte=since,
                                   status__in=[EmailLog.Status.SENT, EmailLog.Status.TEST_SENT]).count()


def remaining_quota(company):
    return max(0, company.daily_send_limit - sent_last_24h(company))


def is_running(run):
    return (run.runner_state == "RUNNING" and run.runner_heartbeat is not None
            and timezone.now() - run.runner_heartbeat < STALE_AFTER)


def prepare_batch(run, size):
    """Validate a batch request. Returns (clamped_size, error_message)."""
    from django.conf import settings

    company = run.company
    if size < 1:
        return 0, "Batch size must be at least 1."
    if not gmail_service.is_connected(company):
        return 0, "Gmail is not connected for this company."
    if is_running(run):
        return 0, "A batch is already running for this payroll run."
    available = eligible(run).count()
    if available == 0:
        return 0, "There are no approved, matched, pending payslips to send."
    if size > settings.TEST_BATCH_SIZE and not run.test_passed:
        return 0, (f"Send a test batch of {settings.TEST_BATCH_SIZE} or fewer first, check the results, "
                   "then confirm the test before sending larger batches.")
    remaining = remaining_quota(company)
    if remaining <= 0:
        return 0, f"The daily limit of {company.daily_send_limit} emails (rolling 24h) is used up. Try again later."
    return min(size, available, remaining), ""


def claim_run(run_id):
    now = timezone.now()
    claimed = (PayrollRun.objects.filter(pk=run_id)
               .filter(Q(runner_state="IDLE") | Q(runner_heartbeat__lt=now - STALE_AFTER) | Q(runner_heartbeat__isnull=True))
               .update(runner_state="RUNNING", runner_heartbeat=now, pause_requested=False))
    if claimed:
        # A previous runner died mid-send: those results are uncertain and must be checked by a human.
        Payslip.objects.filter(payroll_run_id=run_id, email_status=ES.SENDING).update(
            email_status=ES.REVIEW,
            error_message="Sending was interrupted. Check the Gmail Sent folder before retrying.")
    return bool(claimed)


def request_pause(run_id):
    PayrollRun.objects.filter(pk=run_id, runner_state="RUNNING").update(pause_requested=True)


def run_batch_sync(run_id, size, user_id=None, service=None):
    """Send up to `size` eligible payslips. The run must already be claimed with claim_run()."""
    from django.conf import settings

    done, stop_reason, uncertain_streak = 0, "", 0
    run = PayrollRun.objects.select_related("company").get(pk=run_id)
    company = run.company
    try:
        service = service or gmail_service.get_service(company)
        ids = list(eligible(run).order_by("source_page", "slice_index").values_list("pk", flat=True)[:size])
        PayrollRun.objects.filter(pk=run_id).update(batch_target=len(ids), batch_done=0,
                                                    status=PayrollRun.Status.SENDING, last_message="Sending...")
        for pid in ids:
            if PayrollRun.objects.filter(pk=run_id, pause_requested=True).exists():
                stop_reason = "Paused by administrator."
                break
            if sent_last_24h(company) >= company.daily_send_limit:
                stop_reason = f"Stopped: daily limit of {company.daily_send_limit} reached."
                break
            outcome = sender.send_payslip(service, pid)
            if outcome != "SKIPPED":
                done += 1
            uncertain_streak = uncertain_streak + 1 if outcome == "REVIEW" else 0
            PayrollRun.objects.filter(pk=run_id).update(batch_done=done, runner_heartbeat=timezone.now(),
                                                        last_message=f"Sending... {done}/{len(ids)}")
            if uncertain_streak >= 3:
                stop_reason = "Stopped: 3 uncertain results in a row. Check connectivity and the Gmail Sent folder."
                break
            if settings.SEND_DELAY_SECONDS:
                time.sleep(settings.SEND_DELAY_SECONDS)
    except sender.QuotaStop as exc:
        stop_reason = str(exc)
    except gmail_service.GmailNotConnected as exc:
        stop_reason = str(exc)
    except Exception as exc:  # noqa: BLE001
        log.exception("Batch crashed")
        stop_reason = f"Unexpected error: {exc}. Check payslips in SENDING/REVIEW before continuing."
    finally:
        remaining = eligible(run).exists()
        message = stop_reason or f"Batch finished: {done} processed."
        PayrollRun.objects.filter(pk=run_id).update(
            runner_state="IDLE", pause_requested=False, runner_heartbeat=None, last_message=message[:300],
            status=PayrollRun.Status.PAUSED if remaining else PayrollRun.Status.COMPLETED)
        audit_user(user_id, "batch_finished", run, f"processed={done}; {message}")
    return done, stop_reason


def _thread_entry(run_id, size, user_id):
    try:
        run_batch_sync(run_id, size, user_id)
    finally:
        connection.close()


def start_batch(run_id, size, user_id):
    if not claim_run(run_id):
        return False
    threading.Thread(target=_thread_entry, args=(run_id, size, user_id), daemon=True).start()
    return True
