import calendar
import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class PrivateStorage(FileSystemStorage):
    """Files live outside any web root and are never exposed through a URL."""

    @property
    def base_location(self):
        return str(settings.PRIVATE_STORAGE_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    @property
    def base_url(self):
        return None


def private_storage():
    return PrivateStorage()


def source_path(instance, filename):
    return f"sources/run_{instance.pk}/{filename}"


def payslip_path(instance, filename):
    return f"payslips/run_{instance.payroll_run_id}/{filename}"


class Company(models.Model):
    """One customer company. Its users only ever see this company's data."""
    name = models.CharField(max_length=150, unique=True)
    gmail_sender = models.EmailField(help_text="Gmail address this company's payslips are sent from")
    test_recipients = models.CharField(max_length=500, blank=True,
                                       help_text="Comma separated addresses allowed for test emails")
    email_subject_template = models.CharField(max_length=200, default="Payslip for {month} {year}")
    daily_send_limit = models.PositiveIntegerField(default=400)
    id_regex = models.CharField(max_length=500, blank=True,
                                help_text="Optional: regex with one group that captures the employee ID")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def test_recipient_list(self):
        items = [x.strip() for x in self.test_recipients.split(",") if x.strip()]
        return items or [self.gmail_sender]

    def __str__(self):
        return self.name


class Membership(models.Model):
    """Links a login to exactly one company."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="membership")
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="members")

    def __str__(self):
        return f"{self.user} @ {self.company}"


class Employee(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="employees")
    employee_id = models.CharField(max_length=50)
    employee_name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["employee_id"]
        constraints = [
            models.UniqueConstraint(fields=["company", "employee_id"], name="unique_employee_per_company")
        ]

    def __str__(self):
        return f"{self.employee_id} - {self.employee_name}"


class PayrollRun(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        EXCEL_LOADED = "EXCEL_LOADED", "Excel loaded"
        PDF_PROCESSED = "PDF_PROCESSED", "PDF processed"
        SENDING = "SENDING", "Sending"
        PAUSED = "PAUSED", "Paused"
        COMPLETED = "COMPLETED", "Completed"

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="runs")
    payroll_month = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(12)])
    payroll_year = models.PositiveSmallIntegerField(validators=[MinValueValidator(2000), MaxValueValidator(2100)])
    source_pdf = models.FileField(upload_to=source_path, storage=private_storage, blank=True)
    source_excel = models.FileField(upload_to=source_path, storage=private_storage, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    import_report = models.JSONField(default=dict, blank=True)
    pdf_report = models.JSONField(default=dict, blank=True)

    # Test batch gate + background sender state
    test_passed = models.BooleanField(default=False)
    runner_state = models.CharField(max_length=10, default="IDLE")  # IDLE | RUNNING
    runner_heartbeat = models.DateTimeField(null=True, blank=True)
    pause_requested = models.BooleanField(default=False)
    batch_target = models.PositiveIntegerField(default=0)
    batch_done = models.PositiveIntegerField(default=0)
    last_message = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-payroll_year", "-payroll_month"]
        constraints = [
            models.UniqueConstraint(fields=["company", "payroll_month", "payroll_year"],
                                    name="unique_run_per_company_month")
        ]

    @property
    def label(self):
        return f"{calendar.month_name[self.payroll_month]} {self.payroll_year}"

    def __str__(self):
        return self.label


class Payslip(models.Model):
    class MatchStatus(models.TextChoices):
        MATCHED = "MATCHED", "Matched"
        UNMATCHED = "UNMATCHED", "Unmatched"
        DUPLICATE = "DUPLICATE", "Duplicate"
        NO_EMAIL = "NO_EMAIL", "Missing email"
        INACTIVE = "INACTIVE", "Inactive employee"
        REVIEW = "REVIEW", "Needs review"

    class EmailStatus(models.TextChoices):
        PENDING = "PENDING", "PENDING"
        SENDING = "SENDING", "SENDING"
        SENT = "SENT", "SENT"
        FAILED = "FAILED", "FAILED"
        REVIEW = "REVIEW", "REVIEW"
        FILE_NOT_FOUND = "FILE_NOT_FOUND", "FILE NOT FOUND"

    payroll_run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="payslips")
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.PROTECT, related_name="payslips")
    extracted_employee_id = models.CharField(max_length=50, blank=True)
    source_page = models.PositiveIntegerField(default=0)
    slice_index = models.PositiveSmallIntegerField(default=1)
    pdf_file = models.FileField(upload_to=payslip_path, storage=private_storage, blank=True, max_length=300)

    split_note = models.CharField(max_length=300, blank=True)
    needs_review = models.BooleanField(default=False)        # unusual split, admin must confirm visually
    needs_manual_split = models.BooleanField(default=False)  # could not be split safely, never sendable
    manually_resolved = models.BooleanField(default=False)

    matching_status = models.CharField(max_length=12, choices=MatchStatus.choices, default=MatchStatus.UNMATCHED)
    matching_note = models.CharField(max_length=300, blank=True)
    approved = models.BooleanField(default=False)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    email_status = models.CharField(max_length=16, choices=EmailStatus.choices, default=EmailStatus.PENDING)
    recipient_email = models.EmailField(blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["source_page", "slice_index"]
        indexes = [
            models.Index(fields=["payroll_run", "email_status"]),
            models.Index(fields=["payroll_run", "matching_status"]),
        ]

    @property
    def filename(self):
        return os.path.basename(self.pdf_file.name) if self.pdf_file else ""

    def file_exists(self):
        return bool(self.pdf_file) and self.pdf_file.storage.exists(self.pdf_file.name)

    def __str__(self):
        return f"{self.payroll_run} / {self.extracted_employee_id or 'page ' + str(self.source_page)}"


class EmailLog(models.Model):
    class Status(models.TextChoices):
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        UNCERTAIN = "UNCERTAIN", "Uncertain"
        DEFERRED = "DEFERRED", "Not sent (quota/auth stop)"
        TEST_SENT = "TEST_SENT", "Test sent"
        TEST_FAILED = "TEST_FAILED", "Test failed"

    payslip = models.ForeignKey(Payslip, on_delete=models.CASCADE, related_name="logs")
    recipient_email = models.EmailField(blank=True)
    subject = models.CharField(max_length=300, blank=True)
    provider_message_id = models.CharField(max_length=100, blank=True)
    rfc_message_id = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices)
    attempted_at = models.DateTimeField(auto_now_add=True, db_index=True)
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["-attempted_at"]


class AuditLog(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    action = models.CharField(max_length=60)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    payroll_run = models.ForeignKey(PayrollRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    details = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
