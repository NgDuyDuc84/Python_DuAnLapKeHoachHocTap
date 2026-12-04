from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.management.commands.bootstrap_demo import DEMO_ACCOUNTS
from core.management.commands.seed_demo import DEMO_SUBJECT
from focus.models import FocusSession, StudyLog
from integrations.models import CalendarSyncJob
from notifications.models import Reminder
from notifications.services import reminder_text
from planner.models import BusyEvent, StudyPlan, StudySession
from studies.models import Subject, Task


class Command(BaseCommand):
    help = "Preview moving the presentation accounts into the current Vietnam week; use --apply to save."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        today = timezone.localdate()
        monday = today - timedelta(days=today.weekday())
        for username, _ in DEMO_ACCOUNTS:
            user = get_user_model().objects.select_for_update().filter(username=username).first()
            if not user or not user.is_active or user.is_staff or user.is_superuser:
                raise CommandError(f"{username}: expected an active non-staff presentation account.")
            if not Subject.objects.filter(owner=user, name=DEMO_SUBJECT).exists():
                raise CommandError(f"{username}: demo data not found.")
            anchor = StudyLog.objects.filter(
                owner=user, notes="Đã luyện bài tập và ghi lại các ý chưa nắm chắc."
            ).order_by("-studied_on").first()
            if not anchor:
                raise CommandError(f"{username}: original demo study logs not found.")
            delta = monday - (anchor.studied_on - timedelta(days=anchor.studied_on.weekday()))
            self.stdout.write(f"{username}: shift {delta.days:+d} days; week {monday.isoformat()}.")
            if not delta.days:
                continue
            if delta.days < 0:
                raise CommandError(f"{username}: demo data is already in a future week.")
            if StudyLog.objects.filter(owner=user, studied_on__gt=today - delta).exists():
                raise CommandError(f"{username}: moving dates would put a study log in the future.")
            if CalendarSyncJob.objects.filter(connection__owner=user, status__in=["pending", "running"]).exists():
                raise CommandError(f"{username}: wait for the Calendar sync job to finish.")
            if not options["apply"]:
                continue
            for model, fields in (
                (Task, ("deadline",)),
                (BusyEvent, ("starts_at", "ends_at", "repeat_until")),
                (StudyPlan, ("week_start", "applied_at")),
                (StudySession, ("starts_at", "ends_at")),
                (FocusSession, ("started_at", "resumed_at", "finished_at")),
                (StudyLog, ("studied_on",)),
            ):
                objects = model.objects.filter(owner=user)
                if model is FocusSession:
                    objects = objects.exclude(status__in=["running", "paused"])
                for obj in objects:
                    for field in fields:
                        value = getattr(obj, field)
                        if value is not None:
                            setattr(obj, field, value + delta)
                    obj.save(update_fields=fields)
            for reminder in Reminder.objects.filter(owner=user, dedup_key__startswith="demo-session-").select_related("task"):
                fields = ("target_at", "remind_at", "delivered_at", "read_at", "next_attempt_at")
                for field in fields:
                    value = getattr(reminder, field)
                    if value is not None:
                        setattr(reminder, field, value + delta)
                reminder.title, reminder.message = reminder_text(reminder.kind, reminder.task, reminder.target_at)
                reminder.save(update_fields=(*fields, "title", "message"))
        self.stdout.write("Dates updated; progress and credentials preserved." if options["apply"]
                          else "Preview only; no changes made. Run with --apply to save.")
