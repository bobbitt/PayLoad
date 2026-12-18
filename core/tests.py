"""Automated tests: authentication, authorization, time calculations, pause handling, billing, reports.

Run:  SECRET_KEY=test DB_ENGINE=sqlite python manage.py test
"""
import re
from datetime import datetime, timedelta, timezone as dtz
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core import mail
from django.test import Client as WebClient
from django.test import SimpleTestCase, TestCase, override_settings

from core import accounts, services
from core.models import AuditRecord, Client, PauseInterval, Project, Role, Task, TimeEntry, User
from core.services import EntryError, OperationError

UTC = dtz.utc
PW = "Correct-Horse-Battery-9"
FAST = dict(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"], ALERTS_SYNC=True)


def T(h, m=0, day=1, month=1, year=2026):
    return datetime(year, month, day, h, m, tzinfo=UTC)


# --------------------------------------------------------------- pure maths
class CalculationTests(SimpleTestCase):
    def test_simple_value(self):
        m, _ = services.compute_metrics(T(9), T(11), [], Decimal("100"))
        self.assertEqual(m.elapsed, timedelta(hours=2))
        self.assertEqual(m.value_rounded, Decimal("200.00"))

    def test_paused_time_is_not_billable(self):
        m, pauses = services.compute_metrics(T(9), T(11), [(T(9, 30), T(10))], Decimal("80"))
        self.assertEqual((m.elapsed, m.paused, m.billable), (timedelta(hours=2), timedelta(minutes=30), timedelta(minutes=90)))
        self.assertEqual(m.value_rounded, Decimal("120.00"))
        self.assertEqual(pauses, [(T(9, 30), T(10))])

    def test_zero_rate(self):
        m, _ = services.compute_metrics(T(9), T(10), [], Decimal("0"))
        self.assertEqual(m.value_rounded, Decimal("0.00"))

    def test_rounding_only_at_display(self):
        # 1200 one-second entries at $10/h: rounding each to cents would give $0.00; true total is $3.33
        total = services.Totals()
        for _ in range(1200):
            m, _ = services.compute_metrics(T(9), T(9) + timedelta(seconds=1), [], Decimal("10"))
            total.add(m)
        self.assertEqual(total.value_rounded, Decimal("3.33"))

    def test_open_entry_uses_now_and_open_pause_runs_to_now(self):
        m, _ = services.compute_metrics(T(9), None, [(T(9, 30), None)], Decimal("60"), now=T(10))
        self.assertEqual((m.elapsed, m.paused, m.billable), (timedelta(hours=1), timedelta(minutes=30), timedelta(minutes=30)))
        self.assertEqual(m.value_rounded, Decimal("30.00"))

    def test_window_prorates_entry_and_pauses(self):
        start, end = T(22, day=1), T(2, day=2)
        pauses = [(T(23, day=1), T(1, day=2))]
        m, clipped = services.compute_metrics(start, end, pauses, Decimal("100"), window=(T(0, day=2), T(0, day=3)))
        self.assertEqual((m.elapsed, m.paused, m.billable), (timedelta(hours=2), timedelta(hours=1), timedelta(hours=1)))
        self.assertEqual(clipped, [(T(0, day=2), T(1, day=2))])

    def test_dst_transition_uses_real_elapsed_time(self):
        tz = ZoneInfo("America/Halifax")  # clocks jump forward 2026-03-08 02:00 -> 03:00
        start = datetime(2026, 3, 8, 0, 0, tzinfo=tz).astimezone(UTC)
        end = datetime(2026, 3, 8, 6, 0, tzinfo=tz).astimezone(UTC)
        m, _ = services.compute_metrics(start, end, [], Decimal("10"))
        self.assertEqual(m.elapsed, timedelta(hours=5))

    def test_validation_rules(self):
        S = TimeEntry.Status
        with self.assertRaises(EntryError):
            services.validate_times(T(10), T(9), [], S.STOPPED, now=T(12))
        with self.assertRaises(EntryError):  # pause outside the entry
            services.validate_times(T(9), T(10), [(T(8), T(9, 30))], S.STOPPED, now=T(12))
        with self.assertRaises(EntryError):  # overlap
            services.validate_times(T(9), T(12), [(T(9, 10), T(10)), (T(9, 50), T(10, 30))], S.STOPPED, now=T(13))
        with self.assertRaises(EntryError):  # two open pauses
            services.validate_times(T(9), None, [(T(9, 10), None), (T(9, 20), None)], S.PAUSED, now=T(13))
        with self.assertRaises(EntryError):  # stopped entry with open pause
            services.validate_times(T(9), T(10), [(T(9, 10), None)], S.STOPPED, now=T(13))
        services.validate_times(T(9), T(12), [(T(9, 10), T(10)), (T(10), T(10, 30))], S.STOPPED, now=T(13))  # touching ok


# ------------------------------------------------------------------ fixtures
@override_settings(**FAST)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        mk = lambda name, role: User.objects.create_user(name, f"{name}@example.com", PW, role=role)
        cls.admin, cls.user, cls.user2, cls.auditor = (mk("admin", Role.ADMIN), mk("alice", Role.USER),
                                                       mk("bob", Role.USER), mk("audrey", Role.AUDITOR))
        cls.acme, cls.globex = Client.objects.create(name="Acme"), Client.objects.create(name="Globex")
        cls.proj = Project.objects.create(name="Pentest")
        cls.task = Task.objects.create(name="Testing", hourly_rate=Decimal("100.00"))
        cls.task2 = Task.objects.create(name="Reporting", hourly_rate=Decimal("50.00"))

    def login(self, user):
        c = WebClient()
        self.assertTrue(c.login(username=user.username, password=PW))
        return c

    def entry(self, user, start, end, client=None, task=None, **kw):
        task = task or self.task
        return TimeEntry.objects.create(user=user, client=client or self.acme, project=self.proj, task=task,
                                        start=start, end=end, rate=task.hourly_rate, status="stopped", **kw)


# ----------------------------------------------------------- pause handling
class TimeEntryFlowTests(Base):
    def test_start_copies_current_rate_and_enforces_single_open_entry(self):
        e, created = services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        self.assertTrue(created)
        self.assertEqual(e.rate, Decimal("100.00"))
        with self.assertRaises(OperationError):
            services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9, 5))
        other, _ = services.start_entry(self.user2, self.acme, self.proj, self.task, now=T(9))  # other users unaffected
        self.assertIsNotNone(other.pk)

    def test_duplicate_token_is_idempotent(self):
        e1, c1 = services.start_entry(self.user, self.acme, self.proj, self.task, token="abc", now=T(9))
        e2, c2 = services.start_entry(self.user, self.acme, self.proj, self.task, token="abc", now=T(9, 1))
        self.assertEqual((e1.pk, c1, c2), (e2.pk, True, False))
        self.assertEqual(TimeEntry.objects.count(), 1)

    def test_multiple_pause_cycles_and_stop_closes_open_pause(self):
        e, _ = services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        services.pause_entry(e.pk, now=T(9, 30))
        services.resume_entry(e.pk, now=T(9, 45))
        services.pause_entry(e.pk, now=T(10, 15))
        e = services.stop_entry(e.pk, end=T(10, 30), now=T(10, 30))
        self.assertEqual(e.status, "stopped")
        self.assertEqual(e.pauses.count(), 2)
        self.assertFalse(e.pauses.filter(end__isnull=True).exists())
        m, _ = services.entry_metrics(e)
        self.assertEqual((m.elapsed, m.paused, m.billable), (timedelta(minutes=90), timedelta(minutes=30), timedelta(minutes=60)))
        self.assertEqual(m.value_rounded, Decimal("100.00"))

    def test_state_machine_rejects_invalid_transitions(self):
        e, _ = services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        with self.assertRaises(OperationError):
            services.resume_entry(e.pk, now=T(9, 1))          # not paused
        services.pause_entry(e.pk, now=T(9, 5))
        with self.assertRaises(OperationError):
            services.pause_entry(e.pk, now=T(9, 6))           # already paused
        services.stop_entry(e.pk, end=T(9, 10), now=T(9, 10))
        with self.assertRaises(OperationError):
            services.resume_entry(e.pk, now=T(9, 11))         # stopped entries cannot be resumed
        with self.assertRaises(OperationError):
            services.stop_entry(e.pk, end=T(9, 12), now=T(9, 12))

    def test_stop_time_cannot_precede_start_or_pauses(self):
        e, _ = services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        services.pause_entry(e.pk, now=T(9, 30))
        services.resume_entry(e.pk, now=T(9, 40))
        with self.assertRaises(OperationError):
            services.stop_entry(e.pk, end=T(8), now=T(10))
        with self.assertRaises(OperationError):
            services.stop_entry(e.pk, end=T(9, 35), now=T(10))

    def test_rate_change_is_not_retroactive_and_task_change_takes_new_rate(self):
        e, _ = services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        self.task.hourly_rate = Decimal("999.00")
        self.task.save()
        e.refresh_from_db()
        self.assertEqual(e.rate, Decimal("100.00"))
        cleaned = dict(start=e.start, client=e.client, project=e.project, task=self.task2, notes="", submitted=False)
        saved, changed = services.save_entry(e, cleaned, [], self.user, now=T(10))
        self.assertEqual(saved.rate, Decimal("50.00"))
        self.assertIn("rate", changed)

    def test_edit_with_pauses_validates_and_derives_status(self):
        e, _ = services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        cleaned = dict(start=T(8, 30), client=e.client, project=e.project, task=e.task, notes="n", submitted=False)
        saved, _ = services.save_entry(e, cleaned, [{"id": None, "start": T(9), "end": None}], self.user, now=T(10))
        self.assertEqual(saved.status, "paused")
        with self.assertRaises(EntryError):  # start moved after an existing pause
            services.save_entry(saved, dict(cleaned, start=T(9, 30)),
                                [{"id": saved.pauses.first().pk, "start": T(9), "end": None}], self.user, now=T(10))
        pid = saved.pauses.first().pk
        saved, _ = services.save_entry(saved, cleaned, [{"id": pid, "start": T(9), "end": T(9, 20)}], self.user, now=T(10))
        self.assertEqual(saved.status, "active")

    def test_database_blocks_second_open_entry(self):
        services.start_entry(self.user, self.acme, self.proj, self.task, now=T(9))
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            TimeEntry.objects.create(user=self.user, client=self.acme, project=self.proj, task=self.task,
                                     start=T(9, 1), rate=1, status="active")


# --------------------------------------------------------- authentication
class AuthenticationTests(Base):
    def test_anonymous_access_is_denied(self):
        c = WebClient()
        for path in ("/", "/reports/", "/manage/", "/audit/", "/entries/new/", "/account/"):
            r = c.get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertIn("/login/", r["Location"])
        self.assertEqual(c.get("/api/current/").status_code, 401)
        self.assertEqual(c.post("/start/").status_code, 302)

    def test_login_logout_and_session_rotation(self):
        c = WebClient()
        c.get("/login/")
        r = c.post("/login/", {"username": "alice", "password": PW})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/").status_code, 200)
        self.assertEqual(c.get("/logout/").status_code, 405)  # logout is POST-only
        c.post("/logout/")
        self.assertEqual(c.get("/").status_code, 302)

    def test_failed_logins_do_not_reveal_which_part_was_wrong(self):
        self.user2.is_active = False
        self.user2.save()
        c = WebClient()
        msgs = {c.post("/login/", {"username": u, "password": p}).context["error"]
                for u, p in (("alice", "wrong-password-1"), ("nobody", "wrong-password-1"), ("bob", PW))}
        self.assertEqual(msgs, {"Invalid username or password."})

    def test_account_lockout_after_repeated_failures(self):
        c = WebClient()
        for _ in range(5):
            c.post("/login/", {"username": "alice", "password": "bad-password-x"})
        r = c.post("/login/", {"username": "alice", "password": PW})
        self.assertEqual(r.status_code, 429)

    def test_brute_force_alerts_administrators(self):
        c = WebClient()
        for i in range(20):
            c.post("/login/", {"username": f"user{i}", "password": "bad-password-x"})
        self.assertTrue(any("brute-force" in m.subject.lower() for m in mail.outbox))
        self.assertIn(self.admin.email, mail.outbox[0].to)

    def test_password_reset_flow_is_enumeration_safe_and_single_use(self):
        c = WebClient()
        r1 = c.post("/password/forgot/", {"email": "alice@example.com"})
        r2 = c.post("/password/forgot/", {"email": "nobody@example.com"})
        self.assertEqual(r1.context["message"], r2.context["message"])
        self.assertEqual(len(mail.outbox), 1)
        token = re.search(r"/password/reset/([^/\s]+)/", mail.outbox[0].body).group(1)
        new_pw = "A-Brand-New-Passphrase-42"
        self.assertEqual(c.get(f"/password/reset/{token}/").status_code, 200)
        self.assertEqual(c.post(f"/password/reset/{token}/", {"new_password1": new_pw, "new_password2": new_pw}).status_code, 302)
        self.assertEqual(c.get(f"/password/reset/{token}/").status_code, 400)  # single use
        self.assertTrue(WebClient().login(username="alice", password=new_pw))

    def test_reset_token_expires(self):
        raw = accounts.issue_token(self.user)
        from core.models import PasswordResetToken
        PasswordResetToken.objects.update(expires_at=T(0))
        self.assertEqual(WebClient().get(f"/password/reset/{raw}/").status_code, 400)

    def test_token_stored_hashed(self):
        raw = accounts.issue_token(self.user)
        from core.models import PasswordResetToken
        self.assertNotEqual(PasswordResetToken.objects.get().token_hash, raw)

    def test_force_reset_invalidates_sessions(self):
        victim = self.login(self.user)
        self.assertEqual(victim.get("/").status_code, 200)
        self.login(self.admin).post(f"/manage/users/{self.user.pk}/force-reset/")
        self.assertEqual(victim.get("/").status_code, 302)
        self.assertFalse(WebClient().login(username="alice", password=PW))

    def test_deactivated_user_loses_access(self):
        c = self.login(self.user)
        self.login(self.admin).post(f"/manage/users/{self.user.pk}/active/")
        self.assertEqual(c.get("/").status_code, 302)

    def test_last_admin_cannot_be_removed(self):
        with self.assertRaises(OperationError):
            accounts.ensure_admin_remains(self.admin, new_active=False)
        with self.assertRaises(OperationError):
            accounts.ensure_admin_remains(self.admin, new_role=Role.USER)
        r = self.login(self.admin).post(f"/manage/users/{self.admin.pk}/active/", follow=True)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)


@override_settings(ALERTS_SYNC=True)
class PasswordStorageTests(TestCase):
    def test_passwords_use_argon2id(self):
        u = User.objects.create_user("zed", "zed@example.com", PW)
        self.assertTrue(u.password.startswith("argon2$argon2id$"))


# ----------------------------------------------------------- authorization
class AuthorizationTests(Base):
    def test_role_matrix_for_pages(self):
        admin, user, auditor = self.login(self.admin), self.login(self.user), self.login(self.auditor)
        self.assertEqual(admin.get("/manage/clients/").status_code, 200)
        self.assertEqual(user.get("/manage/clients/").status_code, 403)
        self.assertEqual(auditor.get("/manage/users/").status_code, 403)
        for c in (admin, user, auditor):
            self.assertEqual(c.get("/reports/").status_code, 200)
        self.assertEqual(auditor.get("/audit/").status_code, 200)
        self.assertEqual(user.get("/audit/").status_code, 403)
        self.assertEqual(admin.get("/audit/").status_code, 403)  # audit log is Auditor-only per specification

    def test_admin_nav_only_for_admin(self):
        self.assertContains(self.login(self.admin).get("/"), 'href="/manage/"')
        self.assertNotContains(self.login(self.user).get("/"), 'href="/manage/"')

    def test_auditor_is_read_only(self):
        c = self.login(self.auditor)
        e = self.entry(self.user, T(9), T(10))
        self.assertEqual(c.post("/start/", {"client": self.acme.pk, "project": self.proj.pk, "task": self.task.pk}).status_code, 403)
        self.assertEqual(c.get(f"/entries/{e.pk}/edit/").status_code, 403)
        self.assertEqual(c.post(f"/entries/{e.pk}/delete/").status_code, 403)
        self.assertEqual(c.post(f"/entries/{e.pk}/submitted/").status_code, 403)
        self.assertEqual(c.get("/entries/new/").status_code, 403)
        self.assertTrue(TimeEntry.objects.filter(pk=e.pk).exists())

    def test_user_cannot_touch_other_users_entries(self):
        e = self.entry(self.user2, T(9), T(10))
        c = self.login(self.user)
        self.assertEqual(c.get(f"/entries/{e.pk}/edit/").status_code, 404)
        self.assertEqual(c.post(f"/entries/{e.pk}/delete/").status_code, 404)
        self.assertEqual(c.post(f"/entries/{e.pk}/submitted/").status_code, 404)
        e.refresh_from_db()
        self.assertFalse(e.submitted)

    def test_admin_can_edit_any_entry(self):
        e = self.entry(self.user2, T(9), T(10))
        self.assertEqual(self.login(self.admin).get(f"/entries/{e.pk}/edit/").status_code, 200)

    def test_user_cannot_change_rate_via_forged_post(self):
        e = self.entry(self.user, T(9), T(10))
        self.login(self.user).post(f"/entries/{e.pk}/edit/", {
            "start": "2026-01-01T09:00:00", "end": "2026-01-01T10:00:00", "client": self.acme.pk, "project": self.proj.pk,
            "task": self.task.pk, "rate": "9999", "notes": "", "pauses-TOTAL_FORMS": 0, "pauses-INITIAL_FORMS": 0})
        e.refresh_from_db()
        self.assertEqual(e.rate, Decimal("100.00"))

    def test_denied_requests_are_audited(self):
        self.login(self.user).get("/manage/clients/")
        self.assertTrue(AuditRecord.objects.filter(event_type="security.denied").exists())


# ------------------------------------------------------------ main screen
class MainScreenTests(Base):
    def test_first_start_requires_manual_selection_then_one_tap_next_time(self):
        c = self.login(self.user)
        self.assertEqual(c.post("/start/", {"token": "t1"}).status_code, 200)  # no history -> choose manually
        self.assertEqual(TimeEntry.objects.count(), 0)
        sel = {"client": self.acme.pk, "project": self.proj.pk, "task": self.task.pk}
        c.post("/start/", {"token": "t1", **sel})
        c.post("/start/", {"token": "t1", **sel})  # double submit
        self.assertEqual(TimeEntry.objects.filter(user=self.user).count(), 1)
        e = TimeEntry.objects.get()
        services.stop_entry(e.pk, end=timezone_now_plus(0))
        c.post("/start/", {"token": "t2"})  # defaults from most recent entry
        self.assertEqual(TimeEntry.objects.filter(user=self.user).count(), 2)

    def test_unsubmitted_count_and_congratulation(self):
        e = self.entry(self.user, T(9), T(10))
        c = self.login(self.user)
        self.assertContains(c.get("/"), "not yet submitted")
        c.post(f"/entries/{e.pk}/submitted/")
        self.assertContains(c.get("/"), "keeping up")

    def test_recent_list_shows_five_then_more(self):
        for i in range(7):
            self.entry(self.user, T(9, day=1 + i), T(10, day=1 + i))
        c = self.login(self.user)
        self.assertEqual(len(c.get("/").context["rows"]), 5)
        self.assertEqual(len(c.get("/?limit=15").context["rows"]), 7)


def timezone_now_plus(minutes):
    from django.utils import timezone
    return timezone.now() + timedelta(minutes=minutes)


# ----------------------------------------------------------------- reports
class ReportTests(Base):
    def test_overlap_proration_and_filters(self):
        self.entry(self.user, T(22, day=31, month=12, year=2025), T(2, day=1))                 # straddles range start
        self.entry(self.user, T(9, day=2), T(11, day=2), client=self.globex, submitted=True)
        self.entry(self.user, T(9, day=5), T(10, day=5), task=self.task2)
        W = (T(0, day=1), T(0, day=1, month=2))
        r = services.build_report(*W)
        self.assertEqual(r.totals.elapsed, timedelta(hours=2 + 2 + 1))
        self.assertEqual(r.totals.value_rounded, Decimal("200.00") + Decimal("200.00") + Decimal("50.00"))
        self.assertEqual(services.build_report(*W, clients=[self.globex]).totals.value_rounded, Decimal("200.00"))
        self.assertEqual(services.build_report(*W, submitted="yes").totals.value_rounded, Decimal("200.00"))
        self.assertEqual(services.build_report(*W, submitted="no").totals.value_rounded, Decimal("250.00"))
        self.assertEqual(services.build_report(*W, tasks=[self.task2], clients=[self.acme]).totals.value_rounded, Decimal("50.00"))
        self.assertEqual(services.build_report(*W, clients=[self.globex], tasks=[self.task2]).rows, [])  # AND across categories
        self.assertEqual(services.build_report(*W, clients=[self.globex, self.acme]).totals.elapsed, timedelta(hours=5))  # OR within
        self.assertEqual(r.by_client["Acme"].elapsed, timedelta(hours=3))

    def test_historical_rate_used_in_report(self):
        self.entry(self.user, T(9), T(10))
        self.task.hourly_rate = Decimal("500")
        self.task.save()
        self.assertEqual(services.build_report(T(0), T(23)).totals.value_rounded, Decimal("100.00"))

    def test_pause_prorated_in_detail(self):
        e = self.entry(self.user, T(9), T(12))
        PauseInterval.objects.create(entry=e, start=T(10), end=T(11))
        r = services.build_report(T(10, 30), T(23))
        self.assertEqual(r.rows[0].pauses, [(T(10, 30), T(11))])
        self.assertEqual(r.totals.billable, timedelta(hours=1))

    def test_user_sees_only_own_rows_but_admin_and_auditor_see_all(self):
        self.entry(self.user, T(9), T(10))
        self.entry(self.user2, T(9), T(11))
        q = "?f=1&start=2026-01-01T00:00:00&end=2026-02-01T00:00:00&detail=1"
        self.assertEqual(len(self.login(self.user).get("/reports/" + q).context["report"].rows), 1)
        self.assertEqual(len(self.login(self.admin).get("/reports/" + q).context["report"].rows), 2)
        self.assertEqual(len(self.login(self.auditor).get("/reports/" + q).context["report"].rows), 2)

    def test_default_filters_apply_without_query_string(self):
        r = self.login(self.user).get("/reports/")
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.context["report"])

    def test_csv_export_respects_filters_and_neutralises_formulas(self):
        self.entry(self.user, T(9, day=10), T(10, day=10), notes="=HYPERLINK(\"http://x\")")
        self.entry(self.user, T(9, day=11), T(10, day=11), client=self.globex)
        c = self.login(self.user)
        q = f"?f=1&start=2026-01-01T00:00:00&end=2026-02-01T00:00:00&client={self.acme.pk}&submitted=both&detail=1"
        r = c.get("/reports/export/" + q)
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        body = r.content.decode("utf-8-sig")
        self.assertIn("Generated", body)
        self.assertIn("Client filter,Acme", body)
        self.assertNotIn("Globex,Pentest", body)
        self.assertIn("'=HYPERLINK", body)
        self.assertIn("100.00", body)
        s = c.get("/reports/export/" + q.replace("&detail=1", "")).content.decode("utf-8-sig")
        self.assertIn("Section,Name,Elapsed (h)", s)

    def test_auditor_can_export(self):
        self.assertEqual(self.login(self.auditor).get("/reports/export/?f=1&start=2026-01-01T00:00:00&end=2026-02-01T00:00:00").status_code, 200)


# ---------------------------------------------------------------- auditing
class AuditTests(Base):
    def test_records_are_immutable(self):
        rec = AuditRecord.objects.create(event_type="x")
        rec.event_type = "y"
        with self.assertRaises(PermissionError):
            rec.save()
        with self.assertRaises(PermissionError):
            rec.delete()
        with self.assertRaises(PermissionError):
            AuditRecord.objects.all().update(event_type="z")
        with self.assertRaises(PermissionError):
            AuditRecord.objects.all().delete()

    def test_security_and_admin_events_are_logged_without_secrets(self):
        WebClient().post("/login/", {"username": "alice", "password": PW})
        WebClient().post("/login/", {"username": "alice", "password": "bad-password-x"})
        adm = self.login(self.admin)
        adm.post("/manage/tasks/", {"name": "Audit", "hourly_rate": "10.00"})
        t = Task.objects.get(name="Audit")
        adm.post(f"/manage/tasks/{t.pk}/edit/", {"name": "Audit", "hourly_rate": "12.00"})
        events = set(AuditRecord.objects.values_list("event_type", flat=True))
        self.assertTrue({"auth.login_success", "auth.login_failed", "task.created", "task.rate_changed"} <= events)
        dump = " ".join(AuditRecord.objects.values_list("detail", flat=True)) + " ".join(
            AuditRecord.objects.values_list("object_id", flat=True))
        self.assertNotIn(PW, dump)
        self.assertNotIn("bad-password-x", dump)


class AdminManagementTests(Base):
    def test_task_rate_validation_and_reference_uniqueness(self):
        adm = self.login(self.admin)
        r = adm.post("/manage/tasks/", {"name": "Neg", "hourly_rate": "-5"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Task.objects.filter(name="Neg").exists())
        adm.post("/manage/tasks/", {"name": "Zero", "hourly_rate": "0"})
        self.assertTrue(Task.objects.filter(name="Zero", hourly_rate=0).exists())
        adm.post("/manage/clients/", {"name": "Acme"})
        self.assertEqual(Client.objects.filter(name="Acme").count(), 1)

    def test_create_user_sends_invitation_without_password(self):
        self.login(self.admin).post("/manage/users/new/", {"username": "carol", "email": "Carol@Example.com",
                                                            "role": "user", "timezone": "America/Toronto"})
        carol = User.objects.get(username="carol")
        self.assertEqual(carol.email, "carol@example.com")
        self.assertFalse(carol.has_usable_password())
        self.assertEqual(len(mail.outbox), 1)

    def test_deactivated_reference_data_kept_for_history(self):
        e = self.entry(self.user, T(9), T(10))
        self.login(self.admin).post(f"/manage/clients/{self.acme.pk}/active/")
        self.acme.refresh_from_db()
        self.assertFalse(self.acme.is_active)
        self.assertEqual(services.build_report(T(0), T(23)).totals.value_rounded, Decimal("100.00"))
        from django.db.models import ProtectedError
        with self.assertRaises(ProtectedError):
            self.acme.delete()
