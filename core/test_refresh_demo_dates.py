from datetime import date, timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from focus.models import FocusSession, StudyLog
from notifications.models import Reminder
from planner.models import StudySession
from studies.models import Task


class RefreshDemoDatesTests(TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"DEMO_ACCOUNT_PASSWORD": "Synthetic-demo-password!"}), patch(
            "core.management.commands.seed_demo.timezone.localdate", return_value=date(2026, 11, 18)
        ):
            call_command("bootstrap_demo", stdout=StringIO())

    def refresh(self, **options):
        with patch("core.management.commands.refresh_demo_dates.timezone.localdate", return_value=date(2026, 12, 3)):
            call_command("refresh_demo_dates", stdout=StringIO(), **options)

    def test_preview_then_apply_keeps_weekdays_progress_credentials_and_other_accounts(self):
        task = Task.objects.first()
        old_deadline = task.deadline
        task.remaining_minutes = 30
        task.status = "in_progress"
        task.save()
        hashes = list(get_user_model().objects.values_list("pk", "password"))
        other = get_user_model().objects.create_user("personal")
        personal = Task.objects.create(owner=other, title="Personal", deadline=old_deadline,
                                       estimated_minutes=60, remaining_minutes=60)
        self.refresh()
        task.refresh_from_db()
        self.assertEqual(task.deadline, old_deadline)
        with patch("requests.sessions.Session.request") as external:
            self.refresh(apply=True)
        external.assert_not_called()
        task.refresh_from_db()
        personal.refresh_from_db()
        self.assertEqual(task.deadline, old_deadline + timedelta(days=14))
        self.assertEqual((task.remaining_minutes, task.status), (30, "in_progress"))
        self.assertEqual(personal.deadline, old_deadline)
        self.assertEqual(list(get_user_model().objects.exclude(pk=other.pk).values_list("pk", "password")), hashes)
        self.assertEqual(StudyLog.objects.latest("studied_on").studied_on, date(2026, 12, 2))
        for session in StudySession.objects.select_related("plan", "task"):
            session.full_clean()
            self.assertEqual(session.plan.week_start.weekday(), 0)
        reminder = Reminder.objects.select_related("study_session").first()
        self.assertEqual(reminder.target_at, reminder.study_session.starts_at)
        self.assertIn(timezone.localtime(reminder.target_at).strftime("%d/%m/%Y"), reminder.message)
        self.refresh(apply=True)
        task.refresh_from_db()
        self.assertEqual(task.deadline, old_deadline + timedelta(days=14))

    def test_failure_rolls_back_all_accounts(self):
        task = Task.objects.filter(owner__username="nguyen_van_a").first()
        deadline = task.deadline
        get_user_model().objects.filter(username="tran_thi_b").update(is_staff=True)
        with self.assertRaises(CommandError):
            self.refresh(apply=True)
        task.refresh_from_db()
        self.assertEqual(task.deadline, deadline)

    def test_recent_logs_prevent_moving_history_into_the_future(self):
        log = StudyLog.objects.filter(owner__username="nguyen_van_a").first()
        log.studied_on = date(2026, 12, 3)
        log.notes = "New personal progress"
        log.save()
        with self.assertRaisesMessage(CommandError, "in the future"):
            self.refresh(apply=True)

    def test_active_pomodoro_keeps_its_original_clock(self):
        task = Task.objects.filter(owner__username="nguyen_van_a").first()
        focus = FocusSession.objects.create(owner=task.owner, task=task, task_title=task.title,
                                            started_at=timezone.now(), resumed_at=timezone.now())
        before = (focus.started_at, focus.resumed_at, focus.status)
        self.refresh(apply=True)
        focus.refresh_from_db()
        self.assertEqual((focus.started_at, focus.resumed_at, focus.status), before)
