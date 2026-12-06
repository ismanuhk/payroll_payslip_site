from django.core.management.base import BaseCommand, CommandError

from payroll.services.pdf_splitter import inspect_pdf


class Command(BaseCommand):
    help = "Show which employee IDs are found on each page of a PDF (use it to check splitting before uploading)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--pages", type=int, default=None, help="only check the first N pages")
        parser.add_argument("--debug", action="store_true", help="print the text lines the app sees on page 1")

    def handle(self, *args, **opts):
        try:
            report, lines = inspect_pdf(opts["path"], opts["pages"], opts["debug"])
        except Exception as exc:  # noqa: BLE001
            raise CommandError(str(exc))
        if opts["debug"]:
            self.stdout.write("---- visual lines on page 1 ----")
            for y, text in lines:
                self.stdout.write(f"y={y:7.1f}  {text}")
            self.stdout.write("---------------------------------")
        total = blocked = 0
        for page_no, slices in report:
            if not slices:
                self.stdout.write(f"page {page_no:>4}  (blank page skipped)")
            for eid, blk, rev, note in slices:
                total += 1
                blocked += int(blk)
                flag = "BLOCKED" if blk else ("review" if rev else "ok")
                self.stdout.write(f"page {page_no:>4}  {eid or '-':<20} {flag:<8} {note}")
        self.stdout.write(self.style.SUCCESS(f"{total} payslips, {blocked} blocked"))
