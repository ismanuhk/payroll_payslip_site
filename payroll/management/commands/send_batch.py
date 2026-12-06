from django.core.management.base import BaseCommand, CommandError

from payroll.models import PayrollRun
from payroll.services import batch


class Command(BaseCommand):
    help = "Send a batch in the foreground (alternative to the web button; same safety rules)."

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=int)
        parser.add_argument("--size", type=int, default=50)

    def handle(self, *args, **opts):
        try:
            run = PayrollRun.objects.get(pk=opts["run_id"])
        except PayrollRun.DoesNotExist:
            raise CommandError("Run not found")
        size, error = batch.prepare_batch(run, opts["size"])
        if error:
            raise CommandError(error)
        if not batch.claim_run(run.pk):
            raise CommandError("A batch is already running for this run.")
        done, reason = batch.run_batch_sync(run.pk, size)
        self.stdout.write(self.style.SUCCESS(f"Processed {done}. {reason}"))
