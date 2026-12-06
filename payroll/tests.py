import shutil
import tempfile
from io import BytesIO
from unittest.mock import MagicMock, patch

try:
    import pymupdf as fitz
except ImportError:
    import fitz
import httplib2
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from googleapiclient.errors import HttpError
from openpyxl import Workbook

from .models import Company, Employee, EmailLog, Membership, PayrollRun, Payslip
from .services import matcher, sender
from .services.excel_import import ExcelImportError, import_employees
from .services.ids import normalize_employee_id
from .services.pdf_splitter import ids_in_text, split_page

TMP = tempfile.mkdtemp()


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def make_company(name="Acme", sender_email="sender@gmail.com"):
    return Company.objects.create(name=name, gmail_sender=sender_email)


def make_xlsx(rows, header=("Employee ID", "Employee Name", "Email")):
    wb = Workbook()
    ws = wb.active
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def make_pdf(pages):
    """pages: list of lists of employee IDs (one list per page, stacked top to bottom)."""
    doc = fitz.open()
    for ids in pages:
        page = doc.new_page(width=595, height=842)
        h = 842 / len(ids)
        for i, eid in enumerate(ids):
            top = i * h
            page.insert_text((50, top + 50), f"Employee ID: {eid}", fontsize=11)
            for j in range(12):
                page.insert_text((50, top + 80 + j * 14), f"Earnings line {j} for {eid} amount {1000 + j}", fontsize=9)
    data = doc.tobytes()
    doc.close()
    return fitz.open(stream=data, filetype="pdf")


class IdTests(TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_employee_id(" ab 12 "), "AB12")
        self.assertEqual(normalize_employee_id("1234.0"), "1234")
        self.assertEqual(normalize_employee_id(None), "")

    def test_regex_default(self):
        self.assertEqual(ids_in_text("Emp Code : E-1001\nName: X"), ["E-1001"])
        self.assertEqual(ids_in_text("Employee ID 55"), ["55"])
        self.assertEqual(ids_in_text("Trainee I'D 10005055 Paid Days 24"), ["10005055"])
        self.assertEqual(ids_in_text("Trainee Name ASHWATH Paid Days 24"), [])


class EnsureSuperuserCommandTests(TestCase):
    @patch.dict("os.environ", {
        "DJANGO_SUPERUSER_USERNAME": "Manu",
        "DJANGO_SUPERUSER_PASSWORD": "N0tCommon!Value987",
    })
    def test_creates_configured_superuser(self):
        call_command("ensure_superuser")
        user = get_user_model().objects.get(username="Manu")
        self.assertTrue(user.is_active)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.check_password("N0tCommon!Value987"))

    @patch.dict("os.environ", {
        "DJANGO_SUPERUSER_USERNAME": "Manu",
        "DJANGO_SUPERUSER_PASSWORD": "N0tCommon!Value987",
    })
    def test_updates_existing_user_password(self):
        user = get_user_model().objects.create_user("Manu", password="old-password-value")
        call_command("ensure_superuser")
        user.refresh_from_db()
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.check_password("N0tCommon!Value987"))

    @patch.dict("os.environ", {
        "DJANGO_SUPERUSER_USERNAME": "Manu",
        "DJANGO_SUPERUSER_PASSWORD": "Manu@1234",
    })
    def test_rejects_password_that_violates_project_policy(self):
        with self.assertRaises(CommandError):
            call_command("ensure_superuser")

    def test_layout_lines_ignore_stream_order(self):
        from .services.layout import find_ids
        from .services.pdf_splitter import id_pattern
        words = [  # stream order is scrambled: the value comes before its label
            (300, 100, 360, 110, "10005055", 0, 0, 0), (10, 100, 50, 110, "Trainee", 0, 0, 1),
            (52, 100, 70, 110, "I'D", 0, 0, 2), (10, 120, 60, 130, "AP-Code", 0, 0, 3),
            (300, 120, 380, 130, "A062520789", 0, 0, 4)]
        self.assertEqual(find_ids(words, "", id_pattern()), ["10005055"])

    def test_company_specific_regex(self):
        from .services.pdf_splitter import id_pattern
        c = Company(name="X", gmail_sender="x@gmail.com", id_regex=r"Staff\s*#\s*(\d+)")
        self.assertEqual(ids_in_text("Staff # 4455", id_pattern(c)), ["4455"])


class ExcelTests(TestCase):
    def test_import_and_validation(self):
        company = make_company()
        Employee.objects.create(company=company, employee_id="OLD1", employee_name="Old", email="old@x.com")
        f = make_xlsx([
            ("E1", "Asha", "asha@example.com"),
            ("E2", "Bala", "not-an-email"),
            ("E3", "Chitra", ""),
            ("E4", "Dev", "d1@example.com"),
            ("E4", "Dev Dup", "d2@example.com"),
        ])
        res = import_employees(f, company)
        self.assertEqual(res.created, 3)
        self.assertTrue(any("duplicate employee ID E4" in e for e in res.errors))
        self.assertTrue(any("invalid email" in e for e in res.errors))
        self.assertFalse(Employee.objects.filter(company=company, employee_id="E4").exists())
        self.assertEqual(Employee.objects.get(company=company, employee_id="E2").email, "")
        self.assertFalse(Employee.objects.get(company=company, employee_id="OLD1").active)

    def test_missing_column(self):
        with self.assertRaises(ExcelImportError):
            import_employees(make_xlsx([("E1", "A")], header=("Employee ID", "Name")), make_company())

    def test_import_never_touches_other_company(self):
        a, b = make_company("A", "a@gmail.com"), make_company("B", "b@gmail.com")
        Employee.objects.create(company=b, employee_id="E1", employee_name="Bee", email="bee@x.com")
        import_employees(make_xlsx([("E1", "Alpha person", "alpha@x.com")]), a)
        bee = Employee.objects.get(company=b, employee_id="E1")
        self.assertEqual((bee.employee_name, bee.email, bee.active), ("Bee", "bee@x.com", True))
        self.assertEqual(Employee.objects.get(company=a, employee_id="E1").email, "alpha@x.com")


class SplitterTests(TestCase):
    def check_split(self, ids):
        src = make_pdf([ids])
        slices = split_page(src, 0)
        self.assertEqual([s.employee_id for s in slices], ids)
        for s in slices:
            self.assertFalse(s.needs_manual_split, s.note)
            out = fitz.open(stream=s.pdf_bytes, filetype="pdf")
            text = out[0].get_text()
            self.assertIn(s.employee_id, text)
            for other in ids:
                if other != s.employee_id:
                    self.assertNotIn(other, text, "another employee's data leaked into this slice")
            out.close()

    def test_one_per_page(self):
        self.check_split(["A100"])

    def test_two_per_page(self):
        self.check_split(["A100", "A101"])

    def test_three_per_page(self):
        self.check_split(["A100", "A101", "A102"])

    def test_blank_page_is_skipped(self):
        doc = fitz.open()
        doc.new_page()
        self.assertEqual(split_page(doc, 0), [])

    def test_page_without_id_is_blocked(self):
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Cover page")
        slices = split_page(doc, 0)
        self.assertTrue(slices[0].needs_manual_split)

    def test_uneven_layout_is_blocked_not_guessed(self):
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 60), "Employee ID: B1")
        page.insert_text((50, 120), "Employee ID: B2")  # both IDs in the top half
        for j in range(20):
            page.insert_text((50, 150 + j * 14), "some line of text for the slip")
        slices = split_page(doc, 0)
        self.assertEqual(len(slices), 1)
        self.assertTrue(slices[0].needs_manual_split)


@override_settings(PRIVATE_STORAGE_ROOT=TMP, SEND_DELAY_SECONDS=0)
class MatcherAndSenderTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("admin", password="x" * 12)
        self.company = make_company()
        self.run = PayrollRun.objects.create(company=self.company, payroll_month=9, payroll_year=2026)
        self.emp = Employee.objects.create(company=self.company, employee_id="E1", employee_name="Asha",
                                           email="asha@example.com")

    def slip(self, eid="E1", **kw):
        p = Payslip(payroll_run=self.run, extracted_employee_id=eid, source_page=1, **kw)
        p.pdf_file.save(f"{eid}.pdf", ContentFile(b"%PDF-1.4 fake"), save=False)
        p.save()
        return p

    def service(self, *, result=None, error=None):
        svc = MagicMock()
        ex = svc.users.return_value.messages.return_value.send.return_value.execute
        if error:
            ex.side_effect = error
        else:
            ex.return_value = result or {"id": "gm-1"}
        return svc

    def http_error(self, status, reason=""):
        body = ('{"error":{"errors":[{"reason":"%s"}]}}' % reason).encode()
        return HttpError(httplib2.Response({"status": status}), body)

    # --- matching
    def test_matching_statuses(self):
        a, b, c = self.slip("E1"), self.slip("ZZZ"), self.slip("")
        d1, d2 = self.slip("E9"), self.slip("E9")
        Employee.objects.create(company=self.company, employee_id="E9", employee_name="Nine", email="n@example.com")
        matcher.match_run(self.run)
        for p in (a, b, c, d1, d2):
            p.refresh_from_db()
        self.assertEqual(a.matching_status, "MATCHED")
        self.assertEqual(b.matching_status, "UNMATCHED")
        self.assertEqual(c.matching_status, "UNMATCHED")
        self.assertEqual(d1.matching_status, "DUPLICATE")
        self.assertEqual(d2.matching_status, "DUPLICATE")

    def test_employee_of_another_company_never_matches(self):
        other = make_company("Other", "o@gmail.com")
        Employee.objects.create(company=other, employee_id="ONLYOTHER", employee_name="X", email="x@example.com")
        p = self.slip("ONLYOTHER")
        matcher.match_run(self.run)
        p.refresh_from_db()
        self.assertEqual(p.matching_status, "UNMATCHED")

    def test_blocked_split_never_matches(self):
        p = self.slip("E1", needs_manual_split=True)
        matcher.match_run(self.run)
        p.refresh_from_db()
        self.assertEqual(p.matching_status, "REVIEW")

    def approved(self, eid="E1"):
        p = self.slip(eid)
        matcher.match_run(self.run)
        p.refresh_from_db()
        p.approved = True
        p.save()
        return p

    # --- sending
    def test_send_success_and_no_duplicate(self):
        p = self.approved()
        svc = self.service()
        self.assertEqual(sender.send_payslip(svc, p.pk), "SENT")
        self.assertEqual(sender.send_payslip(svc, p.pk), "SKIPPED")
        self.assertEqual(svc.users.return_value.messages.return_value.send.call_count, 1)
        p.refresh_from_db()
        self.assertEqual(p.email_status, "SENT")
        self.assertEqual(EmailLog.objects.filter(status="SENT").count(), 1)

    def test_unapproved_is_not_sent(self):
        p = self.slip()
        matcher.match_run(self.run)
        self.assertEqual(sender.send_payslip(self.service(), p.pk), "SKIPPED")

    def test_quota_error_stops_and_keeps_pending(self):
        p = self.approved()
        with self.assertRaises(sender.QuotaStop):
            sender.send_payslip(self.service(error=self.http_error(403, "rateLimitExceeded")), p.pk)
        p.refresh_from_db()
        self.assertEqual(p.email_status, "PENDING")

    def test_server_error_is_held_for_review(self):
        p = self.approved()
        self.assertEqual(sender.send_payslip(self.service(error=self.http_error(503)), p.pk), "REVIEW")
        p.refresh_from_db()
        self.assertEqual(p.email_status, "REVIEW")
        self.assertEqual(sender.send_payslip(self.service(), p.pk), "SKIPPED")  # never auto-retried

    def test_timeout_is_held_for_review(self):
        p = self.approved()
        self.assertEqual(sender.send_payslip(self.service(error=TimeoutError("boom")), p.pk), "REVIEW")

    def test_bad_request_fails(self):
        p = self.approved()
        self.assertEqual(sender.send_payslip(self.service(error=self.http_error(400, "invalidArgument")), p.pk), "FAILED")

    def test_missing_file(self):
        p = self.approved()
        p.pdf_file.storage.delete(p.pdf_file.name)
        self.assertEqual(sender.send_payslip(self.service(), p.pk), "FILE_NOT_FOUND")

    def test_same_employee_twice_in_run_is_blocked(self):
        p1 = self.approved()
        sender.send_payslip(self.service(), p1.pk)
        p2 = self.slip("E1")
        p2.employee, p2.matching_status, p2.approved = self.emp, "MATCHED", True
        p2.save()
        self.assertEqual(sender.send_payslip(self.service(), p2.pk), "REVIEW")

    def test_resolve_review(self):
        p = self.approved()
        sender.send_payslip(self.service(error=self.http_error(500)), p.pk)
        p.refresh_from_db()
        sender.resolve_review(p, "retry")
        p.refresh_from_db()
        self.assertEqual(p.email_status, "PENDING")

    def test_email_uses_the_companys_own_sender_and_name(self):
        self.company.email_subject_template = "Salary slip {month} {year} - {company}"
        self.company.save()
        p = self.approved()
        raw, _, subject = sender.build_message(p, "asha@example.com")
        self.assertEqual(subject, "Salary slip September 2026 - Acme")
        import base64
        text = base64.urlsafe_b64decode(raw.encode()).decode(errors="ignore")
        self.assertIn("From: sender@gmail.com", text)

    def test_test_email_only_to_company_test_addresses(self):
        p = self.approved()
        with self.assertRaises(ValueError):
            sender.send_test(self.service(), p, "stranger@example.com")


@override_settings(PRIVATE_STORAGE_ROOT=TMP, SECURE_SSL_REDIRECT=False)
class CompanyIsolationTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.a, self.b = make_company("Alpha", "a@gmail.com"), make_company("Beta", "b@gmail.com")
        self.ua = User.objects.create_user("alice", password="x" * 12)
        Membership.objects.create(user=self.ua, company=self.a)
        self.ub = User.objects.create_user("bob", password="x" * 12)
        Membership.objects.create(user=self.ub, company=self.b)
        self.run_a = PayrollRun.objects.create(company=self.a, payroll_month=9, payroll_year=2026)
        self.run_b = PayrollRun.objects.create(company=self.b, payroll_month=9, payroll_year=2026)
        self.slip_b = Payslip.objects.create(payroll_run=self.run_b, extracted_employee_id="B1", source_page=1)
        self.client.force_login(self.ua)

    def test_dashboard_lists_only_own_runs(self):
        r = self.client.get("/")
        self.assertEqual([x.pk for x in r.context["runs"]], [self.run_a.pk])

    def test_other_companys_run_is_not_found(self):
        for url in (f"/runs/{self.run_b.pk}/", f"/runs/{self.run_b.pk}/report/", f"/runs/{self.run_b.pk}/progress/"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        for url in (f"/payslips/{self.slip_b.pk}/", f"/payslips/{self.slip_b.pk}/pdf/"):
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_other_companys_actions_are_not_found(self):
        self.assertEqual(self.client.post(f"/runs/{self.run_b.pk}/approve-matched/").status_code, 404)
        self.assertEqual(self.client.post(f"/payslips/{self.slip_b.pk}/approve/").status_code, 404)
        self.assertEqual(self.client.post(f"/runs/{self.run_b.pk}/send/", {"size": 1}).status_code, 404)

    def test_company_user_cannot_use_companies_page(self):
        self.assertEqual(self.client.get("/companies/").status_code, 403)
        self.assertEqual(self.client.post(f"/companies/{self.b.pk}/select/").status_code, 403)

    def test_audit_log_is_per_company(self):
        from .models import AuditLog
        AuditLog.objects.create(company=self.b, action="secret_b_action")
        r = self.client.get("/audit/")
        self.assertNotContains(r, "secret_b_action")

    def test_superuser_must_pick_a_company(self):
        su = get_user_model().objects.create_superuser("root", password="x" * 12)
        self.client.force_login(su)
        self.assertEqual(self.client.get("/").status_code, 302)
        self.client.post(f"/companies/{self.b.pk}/select/")
        r = self.client.get("/")
        self.assertEqual([x.pk for x in r.context["runs"]], [self.run_b.pk])

    def test_same_month_allowed_in_two_companies(self):
        r = self.client.post("/", {"payroll_month": 10, "payroll_year": 2026})
        self.assertEqual(r.status_code, 302)
        self.client.force_login(self.ub)
        r = self.client.post("/", {"payroll_month": 10, "payroll_year": 2026})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(PayrollRun.objects.filter(payroll_month=10).count(), 2)

    def test_company_login_cannot_enter_admin_even_if_staff(self):
        self.ua.is_staff = True
        self.ua.save()
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])

    def test_login_without_company_gets_no_access(self):
        orphan = get_user_model().objects.create_user("orphan", password="x" * 12)
        self.client.force_login(orphan)
        self.assertEqual(self.client.get("/").status_code, 403)
