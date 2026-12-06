import logging

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import forms
from .access import company_required, superuser_required
from .models import AuditLog, Company, EmailLog, PayrollRun, Payslip
from .services import batch, gmail_service, matcher, pdf_pipeline, reports, sender
from .services.audit import audit
from .services.excel_import import ExcelImportError, import_employees

log = logging.getLogger(__name__)
ES, MS = Payslip.EmailStatus, Payslip.MatchStatus


def _run(request, run_id):
    """A run, but only if it belongs to the signed-in user's company."""
    return get_object_or_404(PayrollRun, pk=run_id, company=request.company)


def _slip(request, payslip_id, *related):
    qs = Payslip.objects.filter(payroll_run__company=request.company)
    if related:
        qs = qs.select_related(*related)
    return get_object_or_404(qs, pk=payslip_id)


# ------------------------------------------------------------------ companies (superuser only)
@superuser_required
def companies(request):
    """Superuser only: pick which company to open. Companies and logins are created in /admin/."""
    return render(request, "payroll/companies.html", {
        "companies": Company.objects.annotate(run_count=Count("runs", distinct=True), user_count=Count("members", distinct=True)),
        "selected_id": request.session.get("company_id"),
    })


@superuser_required
@require_POST
def select_company(request, company_id):
    company = get_object_or_404(Company, pk=company_id, active=True)
    request.session["company_id"] = company.pk
    return redirect("dashboard")


# ------------------------------------------------------------------ dashboard
@company_required
def dashboard(request):
    if request.method == "POST":
        form = forms.RunForm(request.POST)
        if form.is_valid():
            m, y = form.cleaned_data["payroll_month"], form.cleaned_data["payroll_year"]
            if PayrollRun.objects.filter(company=request.company, payroll_month=m, payroll_year=y).exists():
                form.add_error(None, "A payroll run for this month already exists.")
            else:
                run = form.save(commit=False)
                run.company, run.created_by = request.company, request.user
                run.save()
                audit(request, "run_created", run, run.label)
                return redirect("run_detail", run.pk)
    else:
        now = timezone.localdate()
        form = forms.RunForm(initial={"payroll_month": now.month, "payroll_year": now.year})
    runs = PayrollRun.objects.filter(company=request.company).annotate(
        total=Count("payslips"), sent=Count("payslips", filter=Q(payslips__email_status=ES.SENT)))
    return render(request, "payroll/dashboard.html", {"runs": runs, "form": form})


# ------------------------------------------------------------------ run detail
@company_required
def run_detail(request, run_id):
    run = _run(request, run_id)
    company = request.company
    slips = run.payslips.select_related("employee")
    mcounts = dict(run.payslips.values_list("matching_status").annotate(c=Count("id")))
    ecounts = dict(run.payslips.values_list("email_status").annotate(c=Count("id")))
    match_summary = [{"code": c, "label": l, "count": mcounts.get(c, 0)} for c, l in MS.choices]
    email_summary = [{"code": c, "label": l, "count": ecounts.get(c, 0)} for c, l in ES.choices]

    f_match, f_email, q = request.GET.get("match", ""), request.GET.get("email", ""), request.GET.get("q", "").strip()
    if f_match in MS.values:
        slips = slips.filter(matching_status=f_match)
    if f_email in ES.values:
        slips = slips.filter(email_status=f_email)
    if q:
        slips = slips.filter(Q(extracted_employee_id__icontains=q) | Q(employee__employee_name__icontains=q)
                             | Q(employee__email__icontains=q))
    page = Paginator(slips, 50).get_page(request.GET.get("page"))

    ctx = {
        "run": run, "page": page, "match_summary": match_summary, "email_summary": email_summary,
        "f_match": f_match, "f_email": f_email, "q": q,
        "total": run.payslips.count(),
        "approved_count": run.payslips.filter(approved=True, email_status=ES.PENDING).count(),
        "eligible_count": batch.eligible(run).count(),
        "approvable_count": run.payslips.filter(matching_status=MS.MATCHED, email_status=ES.PENDING, approved=False).count(),
        "gmail_connected": gmail_service.is_connected(company),
        "sent_24h": batch.sent_last_24h(company), "daily_limit": company.daily_send_limit,
        "test_batch_size": settings.TEST_BATCH_SIZE, "running": batch.is_running(run),
        "excel_form": forms.ExcelUploadForm(), "pdf_form": forms.PdfUploadForm(),
        "batch_form": forms.BatchForm(initial={"size": settings.TEST_BATCH_SIZE}),
    }
    return render(request, "payroll/run_detail.html", ctx)


@company_required
@require_POST
def upload_excel(request, run_id):
    run = _run(request, run_id)
    form = forms.ExcelUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, " ".join(form.errors["file"]) if "file" in form.errors else "Invalid upload.")
        return redirect("run_detail", run.pk)
    f = form.cleaned_data["file"]
    try:
        result = import_employees(f, request.company)
    except ExcelImportError as exc:
        messages.error(request, str(exc))
        return redirect("run_detail", run.pk)
    run.source_excel.save(f"{run.payroll_year}-{run.payroll_month:02d}_employees.xlsx", f, save=False)
    run.import_report = result.as_dict()
    if run.status == PayrollRun.Status.DRAFT:
        run.status = PayrollRun.Status.EXCEL_LOADED
    run.save()
    if run.payslips.exists():
        matcher.match_run(run)  # only payslips that are still PENDING are re-matched; sent ones are never touched
        # Emails may have changed, so every pending payslip must be approved again.
        run.payslips.filter(email_status=ES.PENDING, approved=True).update(
            approved=False, approved_by=None, approved_at=None)
    audit(request, "excel_uploaded", run, f"rows={result.total_rows} errors={len(result.errors)}")
    level = messages.WARNING if result.errors else messages.SUCCESS
    messages.add_message(request, level, f"Imported {result.created + result.updated} employees "
                         f"({result.created} new, {result.updated} updated, {result.deactivated} deactivated); "
                         f"{len(result.errors)} errors, {len(result.warnings)} warnings.")
    return redirect("run_detail", run.pk)


@company_required
@require_POST
def upload_pdf(request, run_id):
    run = _run(request, run_id)
    form = forms.PdfUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, " ".join(form.errors["file"]) if "file" in form.errors else "Invalid upload.")
        return redirect("run_detail", run.pk)
    if run.payslips.exclude(email_status=ES.PENDING).exists():
        messages.error(request, "Sending has started; the PDF can no longer be replaced for this run.")
        return redirect("run_detail", run.pk)
    run.source_pdf.save(form.cleaned_data["file"].name, form.cleaned_data["file"], save=True)
    try:
        report = pdf_pipeline.process_pdf(run)
    except pdf_pipeline.ProcessingError as exc:
        messages.error(request, str(exc))
        return redirect("run_detail", run.pk)
    audit(request, "pdf_uploaded", run, report)
    messages.success(request, f"Processed {report['pages']} pages into {report['payslips']} payslips "
                     f"({report['blocked']} could not be split, {report['review']} need review).")
    return redirect("run_detail", run.pk)


@company_required
@require_POST
def rematch(request, run_id):
    run = _run(request, run_id)
    n = matcher.match_run(run)
    audit(request, "rematched", run, f"{n} payslips")
    messages.success(request, f"Re-ran matching for {n} payslips.")
    return redirect("run_detail", run.pk)


@company_required
@require_POST
def approve_matched(request, run_id):
    run = _run(request, run_id)
    n = run.payslips.filter(matching_status=MS.MATCHED, email_status=ES.PENDING, approved=False).update(
        approved=True, approved_by=request.user, approved_at=timezone.now())
    audit(request, "approved_all_matched", run, f"{n} payslips")
    messages.success(request, f"Approved {n} matched payslips.")
    return redirect("run_detail", run.pk)


# ------------------------------------------------------------------ sending
@company_required
@require_POST
def start_send(request, run_id):
    run = _run(request, run_id)
    form = forms.BatchForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid batch size.")
        return redirect("run_detail", run.pk)
    size, error = batch.prepare_batch(run, form.cleaned_data["size"])
    if error:
        messages.error(request, error)
        return redirect("run_detail", run.pk)
    if not batch.start_batch(run.pk, size, request.user.pk):
        messages.error(request, "A batch is already running for this payroll run.")
        return redirect("run_detail", run.pk)
    audit(request, "batch_started", run, f"size={size}")
    messages.success(request, f"Started sending a batch of {size}.")
    return redirect("run_detail", run.pk)


@company_required
@require_POST
def pause_send(request, run_id):
    run = _run(request, run_id)
    batch.request_pause(run.pk)
    audit(request, "pause_requested", run)
    messages.info(request, "Pause requested. The batch stops after the email currently being sent.")
    return redirect("run_detail", run.pk)


@company_required
@require_POST
def mark_test_passed(request, run_id):
    run = _run(request, run_id)
    if not EmailLog.objects.filter(payslip__payroll_run=run,
                                   status__in=[EmailLog.Status.SENT, EmailLog.Status.TEST_SENT]).exists():
        messages.error(request, "Send at least one test email or test batch first.")
    else:
        run.test_passed = True
        run.save(update_fields=["test_passed"])
        audit(request, "test_confirmed", run)
        messages.success(request, "Test confirmed. Larger batches are now allowed.")
    return redirect("run_detail", run.pk)


@company_required
def progress(request, run_id):
    run = _run(request, run_id)
    return JsonResponse({
        "runner_state": run.runner_state if batch.is_running(run) else "IDLE", "status": run.status,
        "batch_target": run.batch_target, "batch_done": run.batch_done, "last_message": run.last_message,
        "sent": run.payslips.filter(email_status=ES.SENT).count(),
    })


@company_required
def export_report(request, run_id):
    run = _run(request, run_id)
    audit(request, "report_exported", run)
    resp = HttpResponse(reports.build_report(run),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="payslip_report_{run.payroll_year}-{run.payroll_month:02d}.xlsx"'
    resp["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------------ single payslip
@company_required
def payslip_detail(request, payslip_id):
    p = _slip(request, payslip_id, "employee", "payroll_run")
    return render(request, "payroll/payslip_detail.html", {
        "p": p, "run": p.payroll_run, "logs": p.logs.all()[:50],
        "test_form": forms.TestSendForm(company=request.company),
        "can_approve": p.matching_status == MS.MATCHED and p.email_status == ES.PENDING,
        "can_confirm_split": p.needs_review and not p.needs_manual_split and not p.manually_resolved
                             and p.email_status == ES.PENDING,
        "can_test": p.employee is not None and not p.needs_manual_split,
    })


@company_required
def payslip_pdf(request, payslip_id):
    p = _slip(request, payslip_id, "payroll_run")
    if not p.file_exists():
        raise Http404("File not found")
    audit(request, "payslip_viewed", p.payroll_run, f"payslip={p.pk}")
    resp = FileResponse(p.pdf_file.open("rb"), content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="{p.pk}.pdf"'
    resp["Cache-Control"] = "no-store"
    return resp


@company_required
@require_POST
def toggle_approval(request, payslip_id):
    p = _slip(request, payslip_id, "payroll_run")
    if p.matching_status != MS.MATCHED or p.email_status != ES.PENDING:
        messages.error(request, "Only matched, pending payslips can be approved.")
    elif p.approved:
        p.approved, p.approved_by, p.approved_at = False, None, None
        p.save(update_fields=["approved", "approved_by", "approved_at"])
        audit(request, "approval_removed", p.payroll_run, f"payslip={p.pk} {p.extracted_employee_id}")
    else:
        p.approved, p.approved_by, p.approved_at = True, request.user, timezone.now()
        p.save(update_fields=["approved", "approved_by", "approved_at"])
        audit(request, "approved", p.payroll_run, f"payslip={p.pk} {p.extracted_employee_id}")
    return redirect("payslip_detail", p.pk)


@company_required
@require_POST
def confirm_split(request, payslip_id):
    p = _slip(request, payslip_id, "payroll_run")
    if p.needs_manual_split or p.email_status != ES.PENDING:
        messages.error(request, "This payslip cannot be confirmed. Fix the source PDF and re-upload.")
    else:
        p.manually_resolved = True
        p.save(update_fields=["manually_resolved"])
        matcher.match_run(p.payroll_run)
        audit(request, "split_confirmed", p.payroll_run, f"payslip={p.pk} {p.extracted_employee_id}")
        messages.success(request, "Split confirmed. The payslip was re-matched; approve it when ready.")
    return redirect("payslip_detail", p.pk)


@company_required
@require_POST
def test_send(request, payslip_id):
    p = _slip(request, payslip_id, "employee", "payroll_run__company")
    company = request.company
    form = forms.TestSendForm(request.POST, company=company)
    if not form.is_valid() or p.employee is None or p.needs_manual_split:
        messages.error(request, "Choose an approved test address (and a payslip that is matched to an employee).")
        return redirect("payslip_detail", p.pk)
    if batch.remaining_quota(company) <= 0:
        messages.error(request, "Daily sending limit reached.")
        return redirect("payslip_detail", p.pk)
    try:
        sender.send_test(gmail_service.get_service(company), p, form.cleaned_data["recipient"])
    except Exception as exc:  # noqa: BLE001
        messages.error(request, f"Test email failed: {exc}")
    else:
        audit(request, "test_sent", p.payroll_run, f"payslip={p.pk} to={form.cleaned_data['recipient']}")
        messages.success(request, f"Test email sent to {form.cleaned_data['recipient']}. The payslip's own status is unchanged.")
    return redirect("payslip_detail", p.pk)


@company_required
@require_POST
def resolve_send(request, payslip_id):
    p = _slip(request, payslip_id, "payroll_run")
    action = request.POST.get("action")
    try:
        sender.resolve_review(p, action)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        audit(request, f"review_resolved_{action}", p.payroll_run, f"payslip={p.pk} {p.extracted_employee_id}")
        messages.success(request, "Marked as sent." if action == "sent" else "Returned to PENDING for a retry.")
    return redirect("payslip_detail", p.pk)


# ------------------------------------------------------------------ Gmail OAuth (per company)
@company_required
def gmail_status(request):
    c = request.company
    return render(request, "payroll/gmail.html", {
        "connected": gmail_service.is_connected(c), "email": gmail_service.connected_email(c),
        "sender": c.gmail_sender, "sent_24h": batch.sent_last_24h(c), "limit": c.daily_send_limit,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
    })


@company_required
def gmail_connect(request):
    try:
        return redirect(gmail_service.begin_authorization(request.session, request.company))
    except gmail_service.GmailNotConnected as exc:
        messages.error(request, str(exc))
        return redirect("gmail_status")


@company_required
def gmail_callback(request):
    if request.GET.get("error"):
        messages.error(request, f"Google returned an error: {request.GET['error']}")
        return redirect("gmail_status")
    if request.GET.get("state") != request.session.get("gmail_oauth_state"):
        messages.error(request, "OAuth state mismatch. Start the connection again.")
        return redirect("gmail_status")
    try:
        email = gmail_service.finish_authorization(request.session, request.META.get("QUERY_STRING", ""),
                                                   request.company)
    except (gmail_service.GmailNotConnected, gmail_service.WrongAccount) as exc:
        messages.error(request, str(exc))
    except Exception as exc:  # noqa: BLE001
        log.exception("OAuth callback failed")
        messages.error(request, f"Could not complete Google sign-in: {exc}")
    else:
        audit(request, "gmail_connected", None, email)
        messages.success(request, f"Gmail connected as {email}.")
    return redirect("gmail_status")


@company_required
@require_POST
def gmail_disconnect(request):
    gmail_service.disconnect(request.company)
    audit(request, "gmail_disconnected")
    messages.info(request, "Gmail disconnected.")
    return redirect("gmail_status")


@company_required
def audit_log(request):
    entries = AuditLog.objects.filter(company=request.company).select_related("user", "payroll_run")[:300]
    return render(request, "payroll/audit.html", {"entries": entries})
