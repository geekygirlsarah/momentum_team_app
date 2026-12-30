from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from attendance.models import AttendanceSession
from organizations.models import Organization, UserOrganizationMembership
from outreach import utils as outreach_utils
from outreach.models import OutreachShift, OutreachSignup
from outreach.tests.factories import (
    create_outreach_event,
    record_full_attendance,
    scoped_test_login,
)
from outreach.utils import get_outreach_stats_by_student, get_student_outreach_stats
from programs.models import Adult, Enrollment, Program, ProgramFeature, School, Student


class OutreachAttendanceOverlapCalculationTests(TestCase):
    def at(self, hour, minute=0):
        return timezone.make_aware(datetime(2026, 8, 1, hour, minute))

    def signup(self, start, end, finalized=True):
        return SimpleNamespace(
            checked_in_at=start,
            checked_out_at=end,
            is_finalized=finalized,
        )

    def session(self, start, end):
        return SimpleNamespace(check_in=start, check_out=end)

    def test_overlap_unions_multiple_signups_and_sessions(self):
        signups = [
            self.signup(self.at(10), self.at(12)),
            self.signup(self.at(11), self.at(13)),
            self.signup(self.at(10), self.at(12), finalized=False),
        ]
        sessions = [
            self.session(self.at(9, 30), self.at(11)),
            self.session(self.at(10, 30), self.at(11, 30)),
            self.session(self.at(12, 30), self.at(14)),
            self.session(self.at(13), self.at(14)),
        ]

        overlap_hours = outreach_utils.compute_attendance_overlap_hours(
            signups, sessions
        )

        self.assertEqual(overlap_hours, 2.0)

    def test_boundary_touching_intervals_do_not_overlap(self):
        signups = [self.signup(self.at(10), self.at(11))]
        sessions = [self.session(self.at(9), self.at(10))]

        overlap_hours = outreach_utils.compute_attendance_overlap_hours(
            signups, sessions
        )

        self.assertEqual(overlap_hours, 0.0)

    def test_full_overlap_and_no_attendance(self):
        signups = [self.signup(self.at(10), self.at(12))]

        full_overlap_hours = outreach_utils.compute_attendance_overlap_hours(
            signups, [self.session(self.at(10), self.at(12))]
        )
        no_overlap_hours = outreach_utils.compute_attendance_overlap_hours(signups, [])

        self.assertEqual(full_overlap_hours, 2.0)
        self.assertEqual(no_overlap_hours, 0.0)

    def test_open_attendance_session_is_capped_at_now(self):
        signups = [self.signup(self.at(10), self.at(12))]
        sessions = [self.session(self.at(11), None)]

        overlap_hours = outreach_utils.compute_attendance_overlap_hours(
            signups, sessions, now=self.at(11, 30)
        )

        self.assertEqual(overlap_hours, 0.5)

    def test_incomplete_or_invalid_intervals_do_not_add_overlap(self):
        signups = [
            self.signup(self.at(10), None, finalized=False),
            self.signup(self.at(12), self.at(11)),
        ]
        sessions = [self.session(self.at(10), self.at(12))]

        overlap_hours = outreach_utils.compute_attendance_overlap_hours(
            signups, sessions
        )

        self.assertEqual(overlap_hours, 0.0)


class OutreachSignupHoursOverlapTests(TestCase):
    def at(self, hour):
        return timezone.make_aware(datetime(2026, 8, 1, hour))

    def signup(self, start_hour, end_hour, *, finalized, is_past=True):
        shift = SimpleNamespace(
            event_id=start_hour,
            is_past=is_past,
            date=date(2026, 8, 1),
            start_time=time(start_hour),
            end_time=time(end_hour),
            duration_hours=end_hour - start_hour,
        )
        return SimpleNamespace(
            role=OutreachSignup.HELPER,
            shift=shift,
            is_finalized=finalized,
            checked_in_at=self.at(start_hour) if finalized else None,
            checked_out_at=self.at(end_hour) if finalized else None,
            attended_hours=end_hour - start_hour if finalized else None,
        )

    def test_completed_hours_do_not_double_count_overlapping_signups(self):
        stats = outreach_utils.compute_outreach_stats(
            [
                self.signup(10, 12, finalized=True),
                self.signup(11, 13, finalized=True),
            ]
        )

        self.assertEqual(stats["total_outreach_hours"], 3.0)

    def test_pending_hours_do_not_double_count_overlapping_signups(self):
        stats = outreach_utils.compute_outreach_stats(
            [
                self.signup(10, 12, finalized=False),
                self.signup(11, 13, finalized=False),
            ]
        )

        self.assertEqual(stats["pending_outreach_hours"], 3.0)
        self.assertEqual(stats["unconfirmed_count"], 2)

    def test_pending_hours_exclude_overlap_with_completed_hours(self):
        stats = outreach_utils.compute_outreach_stats(
            [
                self.signup(10, 12, finalized=True),
                self.signup(11, 13, finalized=False),
            ]
        )

        self.assertEqual(stats["total_outreach_hours"], 2.0)
        self.assertEqual(stats["pending_outreach_hours"], 1.0)


class OutreachStatsTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Test School")
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program = Program.objects.create(name="Test Program")
        self.program.features.add(self.feature)

        self.mentor_user = User.objects.create_user(
            username="mentor", password="password"
        )  # nosec B106
        self.mentor_adult = Adult.objects.create(
            user=self.mentor_user, is_mentor=True, mentor_active=True
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.mentor_user,
            organization=self.program.organization,
            defaults={"role": "Mentor", "is_active": True},
        )

        self.student_user = User.objects.create_user(
            username="student1", password="password"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user,
            legal_first_name="Alice",
            last_name="Zuberg",
            school=self.school,
            graduation_year=2027,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.student_user,
            organization=self.program.organization,
            defaults={"role": "Student", "is_active": True},
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

        # 2 hour event, championed (PAST)
        self.event1 = create_outreach_event(
            program=self.program,
            name="Event 1",
            location_name="Loc 1",
            location_address="Addr 1",
            start_date=date(2026, 8, 1),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=self.event1.shifts.first(),
            role=OutreachSignup.CHAMPION,
        )
        record_full_attendance(
            OutreachSignup.objects.get(
                student=self.student, shift=self.event1.shifts.first()
            ),
            self.event1.shifts.first(),
        )

        # 3 hour event, helped (PAST)
        self.event2 = create_outreach_event(
            program=self.program,
            name="Event 2",
            location_name="Loc 2",
            location_address="Addr 2",
            start_date=date(2026, 8, 2),
            start_time=time(13, 0),
            end_time=time(16, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=self.event2.shifts.first(),
            role=OutreachSignup.HELPER,
        )
        record_full_attendance(
            OutreachSignup.objects.get(
                student=self.student, shift=self.event2.shifts.first()
            ),
            self.event2.shifts.first(),
        )

    def test_batch_outreach_stats_match_per_student_stats_and_fail_closed(self):
        organization = self.program.organization
        stats = get_outreach_stats_by_student(
            [self.student.pk, self.student.pk], self.program, organization
        )[self.student.pk]

        self.assertEqual(stats["championed_count"], 1)
        self.assertEqual(stats["total_outreach_hours"], 5.0)
        self.assertEqual(stats["pending_outreach_hours"], 0.0)
        self.assertEqual(stats["shifts_attended"], 2)
        self.assertEqual(stats["shifts_signed_up"], 2)

        other_organization = Organization.objects.create(
            name="Other Outreach Organization",
            slug="other-outreach-organization",
            subdomain="other-outreach-organization",
        )
        isolated = get_outreach_stats_by_student(
            [self.student.pk], self.program, other_organization
        )[self.student.pk]
        self.assertEqual(isolated["shifts_signed_up"], 0)
        self.assertEqual(isolated["total_outreach_hours"], 0.0)

    def test_event_duration_hours(self):
        self.assertEqual(self.event1.duration_hours, 2.0)
        self.assertEqual(self.event2.duration_hours, 3.0)

    def test_student_outreach_stats_in_context(self):
        scoped_test_login(self.client, self.student_user)
        url = reverse("outreach:event_list", args=[self.program.id])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        # We expect these keys in context or rendered in HTML
        self.assertContains(resp, "1")  # Championed count
        self.assertContains(resp, "Events Championed")
        self.assertContains(resp, "5.0")  # Outreach hours (floatformat:1)
        self.assertContains(resp, "Completed Hours")

    def test_mentor_can_see_student_stats_button(self):
        scoped_test_login(self.client, self.mentor_user)
        url = reverse("outreach:event_list", args=[self.program.id])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'href="{reverse("outreach:student_stats", args=[self.program.id])}"',
        )
        self.assertContains(resp, "Student Stats")

    def test_mentor_student_stats_page_content(self):
        scoped_test_login(self.client, self.mentor_user)
        url = reverse("outreach:student_stats", args=[self.program.id])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        # Check alphabetization and columns
        self.assertContains(resp, "Student Outreach Stats")
        self.assertContains(resp, "Alice Zuberg")
        self.assertContains(resp, "1")  # Championed
        self.assertContains(resp, "5")  # Hours
        self.assertContains(resp, "<strong>Completed hours</strong>")
        self.assertContains(
            resp,
            "use recorded check-in and check-out times for past shifts.",
        )
        self.assertContains(resp, "<strong>Pending hours</strong>")
        self.assertContains(
            resp,
            "use scheduled shift time for upcoming shifts and past shifts missing either check-in or check-out.",
        )
        self.assertContains(resp, "<strong>Overlapping time</strong>")
        self.assertContains(
            resp,
            "is counted once in completed totals first.",
        )
        self.assertContains(
            resp,
            reverse(
                "outreach:student_stats_detail",
                args=[self.program.pk, self.student.pk],
            ),
        )

    def test_mentor_can_filter_student_detail_by_event_name(self):
        robotics_event = create_outreach_event(
            program=self.program,
            name="Youth Robotics",
            location_name="Loc 3",
            location_address="Addr 3",
            start_date=date(2026, 8, 3),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        robotics_signup = OutreachSignup.objects.create(
            student=self.student,
            shift=robotics_event.shifts.first(),
            role=OutreachSignup.HELPER,
        )
        record_full_attendance(robotics_signup, robotics_event.shifts.first())
        overlap_event = create_outreach_event(
            program=self.program,
            name="Overlapping Workshop",
            location_name="Loc 4",
            location_address="Addr 4",
            start_date=date(2026, 8, 1),
            start_time=time(11, 0),
            end_time=time(13, 0),
        )
        overlap_signup = OutreachSignup.objects.create(
            student=self.student,
            shift=overlap_event.shifts.first(),
            role=OutreachSignup.HELPER,
        )
        record_full_attendance(overlap_signup, overlap_event.shifts.first())

        scoped_test_login(self.client, self.mentor_user)
        url = reverse(
            "outreach:student_stats_detail",
            args=[self.program.pk, self.student.pk],
        )

        unfiltered = self.client.get(url)
        self.assertEqual(unfiltered.status_code, 200)
        self.assertContains(unfiltered, "Event 1")
        self.assertContains(unfiltered, "Event 2")
        self.assertContains(unfiltered, "Youth Robotics")
        self.assertContains(unfiltered, "<strong>Overlapping time</strong>")
        self.assertContains(unfiltered, "is counted once in completed totals first.")
        self.assertContains(
            unfiltered,
            "use scheduled shift time for upcoming shifts and past shifts missing either check-in or check-out.",
        )
        self.assertEqual(unfiltered.context["completed_hours"], 8.0)
        self.assertEqual(unfiltered.context["pending_hours"], 0.0)
        self.assertEqual(unfiltered.context["total_hours"], 8.0)
        self.assertEqual(
            sum(entry["hours"] for entry in unfiltered.context["entries"]), 9.0
        )

        filtered = self.client.get(url, {"event_name": "rObOtIcS"})
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Youth Robotics")
        self.assertNotContains(filtered, "Event 1")
        self.assertNotContains(filtered, "Event 2")
        self.assertEqual(filtered.context["completed_hours"], 2.0)
        self.assertEqual(filtered.context["pending_hours"], 0.0)

        empty = self.client.get(url, {"event_name": "no matching event"})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.context["entries"], [])
        self.assertEqual(empty.context["total_hours"], 0.0)
        self.assertContains(empty, "No outreach shifts match this filter.")

    def test_student_detail_separates_completed_pending_and_unconfirmed_hours(self):
        today = timezone.localdate()
        unconfirmed_event = create_outreach_event(
            program=self.program,
            name="Unconfirmed Workshop",
            location_name="Loc 3",
            location_address="Addr 3",
            start_date=today - timedelta(days=2),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=unconfirmed_event.shifts.first(),
            role=OutreachSignup.HELPER,
        )
        upcoming_event = create_outreach_event(
            program=self.program,
            name="Upcoming Workshop",
            location_name="Loc 4",
            location_address="Addr 4",
            start_date=today + timedelta(days=2),
            start_time=time(10, 0),
            end_time=time(13, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=upcoming_event.shifts.first(),
            role=OutreachSignup.HELPER,
        )

        scoped_test_login(self.client, self.mentor_user)
        response = self.client.get(
            reverse(
                "outreach:student_stats_detail",
                args=[self.program.pk, self.student.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["completed_hours"], 5.0)
        self.assertEqual(response.context["pending_hours"], 5.0)
        self.assertEqual(response.context["unconfirmed_count"], 1)
        self.assertContains(response, "Awaiting confirmation")
        self.assertContains(response, "Upcoming")

    def test_student_can_open_only_their_own_outreach_detail(self):
        other_student = Student.objects.create(
            legal_first_name="Bob",
            last_name="Private",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=other_student, program=self.program, active=True
        )
        other_event = create_outreach_event(
            program=self.program,
            name="Other Student Only Event",
            location_name="Loc 3",
            location_address="Addr 3",
            start_date=timezone.localdate() + timedelta(days=2),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        OutreachSignup.objects.create(
            student=other_student,
            shift=other_event.shifts.first(),
            role=OutreachSignup.HELPER,
        )

        scoped_test_login(self.client, self.student_user)
        event_list = self.client.get(
            reverse("outreach:event_list", args=[self.program.pk])
        )
        self.assertEqual(event_list.status_code, 200)
        self.assertContains(event_list, "My Outreach Hours")

        own_detail = self.client.get(
            reverse("outreach:my_student_stats", args=[self.program.pk])
        )
        self.assertEqual(own_detail.status_code, 200)
        self.assertEqual(own_detail.context["student"], self.student)
        self.assertEqual(own_detail.context["completed_hours"], 5.0)
        self.assertContains(own_detail, "Event 1")
        self.assertContains(own_detail, "<strong>Completed hours</strong>")
        self.assertContains(own_detail, "<strong>Pending hours</strong>")
        self.assertNotContains(own_detail, "Other Student Only Event")

        mentor_detail = self.client.get(
            reverse(
                "outreach:student_stats_detail",
                args=[self.program.pk, self.student.pk],
            )
        )
        self.assertNotEqual(mentor_detail.status_code, 200)

    def test_stats_page_uses_bulk_same_organization_sessions_across_programs(self):
        organization = self.program.organization
        attendance_program = Program.objects.create(
            name="Attendance Program", organization=organization
        )
        other_organization = Organization.objects.create(
            name="Other Organization", slug="other-organization"
        )
        other_program = Program.objects.create(
            name="Other Program", organization=other_organization
        )
        other_student = Student.objects.create(
            legal_first_name="Bea",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=other_student, program=self.program, active=True
        )
        other_signup = OutreachSignup.objects.create(
            student=other_student,
            shift=self.event1.shifts.first(),
            role=OutreachSignup.HELPER,
        )
        record_full_attendance(other_signup, self.event1.shifts.first())

        AttendanceSession.objects.create(
            program=attendance_program,
            student=self.student,
            organization=organization,
            check_in=self.at_time(10, 30),
            check_out=self.at_time(11, 30),
        )
        AttendanceSession.objects.create(
            program=attendance_program,
            student=other_student,
            organization=organization,
            check_in=self.at_time(10, 30),
            check_out=self.at_time(11, 30),
        )
        AttendanceSession.objects.create(
            program=other_program,
            student=self.student,
            organization=other_organization,
            check_in=self.at_time(10, 30),
            check_out=self.at_time(11, 30),
        )

        scoped_test_login(self.client, self.mentor_user)
        url = reverse("outreach:student_stats", args=[self.program.id])
        with CaptureQueriesContext(connection) as captured_queries:
            resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Overlap Hours")
        self.assertContains(resp, "1.0")
        student_stats = {stat["name"]: stat for stat in resp.context["student_stats"]}
        self.assertEqual(student_stats["Alice Zuberg"]["overlap_hours"], 1.0)
        self.assertEqual(student_stats["Alice Zuberg"]["hours"], 5.0)
        self.assertEqual(student_stats["Bea Student"]["overlap_hours"], 1.0)
        attendance_queries = [
            query
            for query in captured_queries.captured_queries
            if AttendanceSession._meta.db_table in query["sql"]
        ]
        self.assertEqual(len(attendance_queries), 1)

    def at_time(self, hour, minute=0):
        return timezone.make_aware(datetime(2026, 8, 1, hour, minute))

    def test_overlap_cache_reuses_calculation_and_refreshes_after_bulk_update(self):
        cache.clear()
        attendance_program = Program.objects.create(
            name="Attendance Program", organization=self.program.organization
        )
        session = AttendanceSession.objects.create(
            program=attendance_program,
            student=self.student,
            organization=self.program.organization,
            check_in=self.at_time(10, 30),
            check_out=self.at_time(11, 30),
        )

        with patch.object(
            outreach_utils,
            "compute_attendance_overlap_hours",
            wraps=outreach_utils.compute_attendance_overlap_hours,
        ) as calculate:
            overlap = outreach_utils.get_attendance_overlap_hours_by_student(
                [self.student.pk], self.program, self.program.organization
            )
            cached_overlap = outreach_utils.get_attendance_overlap_hours_by_student(
                [self.student.pk], self.program, self.program.organization
            )

            self.assertEqual(overlap[self.student.pk], 1.0)
            self.assertEqual(cached_overlap[self.student.pk], 1.0)
            self.assertEqual(calculate.call_count, 1)

            AttendanceSession.objects.filter(pk=session.pk).update(
                check_in=self.at_time(10, 30), check_out=self.at_time(11)
            )
            updated_overlap = outreach_utils.get_attendance_overlap_hours_by_student(
                [self.student.pk], self.program, self.program.organization
            )

        self.assertEqual(updated_overlap[self.student.pk], 0.5)
        self.assertEqual(calculate.call_count, 2)

    def test_open_attendance_overlap_is_recalculated_at_each_time(self):
        attendance_program = Program.objects.create(
            name="Attendance Program", organization=self.program.organization
        )
        AttendanceSession.objects.create(
            program=attendance_program,
            student=self.student,
            organization=self.program.organization,
            check_in=self.at_time(10, 30),
        )
        AttendanceSession.objects.create(
            program=attendance_program,
            student=self.student,
            organization=self.program.organization,
            check_in=self.at_time(10, 30),
            check_out=self.at_time(11),
        )

        with patch.object(
            outreach_utils,
            "compute_attendance_overlap_hours",
            wraps=outreach_utils.compute_attendance_overlap_hours,
        ) as calculate:
            first_overlap = outreach_utils.get_attendance_overlap_hours_by_student(
                [self.student.pk],
                self.program,
                self.program.organization,
                now=self.at_time(11),
            )
            later_overlap = outreach_utils.get_attendance_overlap_hours_by_student(
                [self.student.pk],
                self.program,
                self.program.organization,
                now=self.at_time(11, 30),
            )

        self.assertEqual(first_overlap[self.student.pk], 0.5)
        self.assertEqual(later_overlap[self.student.pk], 1.0)
        self.assertEqual(calculate.call_count, 2)

    def test_overlap_recalculates_when_shift_becomes_finalized(self):
        event_date = timezone.localdate() + timedelta(days=1)
        event = create_outreach_event(
            program=self.program,
            organization=self.program.organization,
            name="Future Event",
            location_name="Loc F",
            location_address="Addr F",
            start_date=event_date,
            start_time=time(10),
            end_time=time(12),
        )
        shift = event.shifts.first()
        check_in = timezone.make_aware(datetime.combine(event_date, time(10)))
        check_out = timezone.make_aware(datetime.combine(event_date, time(11)))
        OutreachSignup.objects.create(
            organization=self.program.organization,
            student=self.student,
            shift=shift,
            role=OutreachSignup.HELPER,
            checked_in_at=check_in,
            checked_out_at=check_out,
        )
        attendance_program = Program.objects.create(
            name="Attendance Program", organization=self.program.organization
        )
        AttendanceSession.objects.create(
            program=attendance_program,
            student=self.student,
            organization=self.program.organization,
            check_in=check_in,
            check_out=check_out,
        )

        not_finalized = outreach_utils.get_attendance_overlap_hours_by_student(
            [self.student.pk], self.program, self.program.organization
        )
        shift.date = timezone.localdate() - timedelta(days=1)
        shift.save(update_fields=["date"])
        finalized = outreach_utils.get_attendance_overlap_hours_by_student(
            [self.student.pk], self.program, self.program.organization
        )

        self.assertEqual(not_finalized[self.student.pk], 0.0)
        self.assertEqual(finalized[self.student.pk], 1.0)


class OutreachStatsUpcomingAndPendingHoursTests(TestCase):
    """Verify stats separation: championed includes upcoming, hours split past/pending.

    Integrated from outreach/tests/test_issue_reproduction.py.
    """

    def setUp(self):
        self.school = School.objects.create(name="Test School")
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program = Program.objects.create(name="Test Program")
        self.program.features.add(self.feature)

        self.student_user = User.objects.create_user(
            username="student1", password="password"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user,
            legal_first_name="Alice",
            last_name="Zuberg",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

        today = timezone.now().date()

        # Past event (1 hour) - championed
        self.past_event = create_outreach_event(
            program=self.program,
            name="Past Event",
            location_name="Loc 1",
            location_address="Addr 1",
            start_date=today - timedelta(days=2),
            start_time=time(10, 0),
            end_time=time(11, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=self.past_event.shifts.first(),
            role=OutreachSignup.CHAMPION,
        )
        record_full_attendance(
            OutreachSignup.objects.get(
                student=self.student, shift=self.past_event.shifts.first()
            ),
            self.past_event.shifts.first(),
        )

        # Upcoming event (2 hours) - helper
        self.upcoming_event = create_outreach_event(
            program=self.program,
            name="Upcoming Event",
            location_name="Loc 2",
            location_address="Addr 2",
            start_date=today + timedelta(days=2),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=self.upcoming_event.shifts.first(),
            role=OutreachSignup.HELPER,
        )

    def test_stats_include_upcoming_champions_but_hours_split(self):
        """championed_count includes upcoming events, hours remain past-only."""
        today = timezone.now().date()
        upcoming_champ = create_outreach_event(
            program=self.program,
            name="Upcoming Champ Event",
            location_name="Loc U",
            location_address="Addr U",
            start_date=today + timedelta(days=5),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=upcoming_champ.shifts.first(),
            role=OutreachSignup.CHAMPION,
        )

        # Direct util check - more precise than HTML contains
        stats = get_student_outreach_stats(self.student, self.program)
        self.assertEqual(stats["championed_count"], 2)  # 1 past + 1 upcoming
        self.assertEqual(stats["total_outreach_hours"], 1.0)  # past only
        self.assertEqual(stats["pending_outreach_hours"], 4.0)  # 2h + 2h

        # Also verify rendered view still reflects the split
        scoped_test_login(self.client, self.student_user)
        url = reverse("outreach:event_list", args=[self.program.id])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "2")  # championed
        self.assertContains(resp, "1.0")  # completed
        self.assertContains(resp, "4.0")  # pending

    def test_champion_count_distinct_events_not_shifts(self):
        """Championing two shifts of same event counts as 1, not 2."""
        event = create_outreach_event(
            program=self.program,
            name="Multi-shift Event",
            location_name="Loc M",
            location_address="Addr M",
            start_date=date(2026, 9, 1),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        shift2 = OutreachShift.objects.create(
            event=event,
            date=date(2026, 9, 1),
            start_time=time(13, 0),
            end_time=time(15, 0),
        )

        OutreachSignup.objects.create(
            student=self.student,
            shift=event.shifts.first(),
            role=OutreachSignup.CHAMPION,
        )
        OutreachSignup.objects.create(
            student=self.student,
            shift=shift2,
            role=OutreachSignup.CHAMPION,
        )

        stats = get_student_outreach_stats(self.student, self.program)
        # setUp has 1 championed (past_event), plus this multi-shift event = 2
        self.assertEqual(stats["championed_count"], 2)
