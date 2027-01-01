import re
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
from decimal import Decimal
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.query import QuerySet
from django.db.models.signals import post_init
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import get_organization_url, update_organization_settings
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Fee,
    Payment,
    Program,
    ProgramFeature,
    RolePermission,
    School,
    Student,
)
from travel.forms import (
    TravelEventForm,
    TravelMentorStaffSignupForm,
    TravelParentChaperoneStaffForm,
    TravelSignupDepartureForm,
    TravelSignupForm,
    TravelStaffSignupForm,
)
from travel.models import (
    TravelCostOption,
    TravelDeparture,
    TravelEvent,
    TravelMentorSignup,
    TravelParentChaperoneSignup,
    TravelReminderDelivery,
    TravelSignup,
)


class TravelViewTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Test School")
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="travel", defaults={"name": "Travel"}
        )
        self.program = Program.objects.create(name="Test Program")
        self.program.features.add(self.feature)
        self.other_program = Program.objects.create(name="No Travel Program")

        self.organization = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.organization,
            dict(org_account_enabled=True, org_email_domain="example.com"),
        )
        self.lead = User.objects.create_user(
            username="lead", email="lead@example.com", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=self.lead,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )

        self.mentor_user = User.objects.create_user(
            username="mentor", password="password"
        )  # nosec B106
        self.mentor_adult = Adult.objects.create(
            user=self.mentor_user,
            is_mentor=True,
            mentor_active=True,
            login_enabled=True,
            email_updates=True,
            personal_email="mentor@example.com",
        )

        self.student_user = User.objects.create_user(
            username="student", email="student@example.com", password="password"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user,
            legal_first_name="Test",
            last_name="Student",
            personal_email="student@example.com",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

        self.parent_user = User.objects.create_user(
            username="parent", password="password"
        )  # nosec B106
        self.parent_adult = Adult.objects.create(
            user=self.parent_user,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="parent@example.com",
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult, student=self.student
        )

        for user, role in (
            (self.mentor_user, "Mentor"),
            (self.student_user, "Student"),
            (self.parent_user, "Parent"),
        ):
            UserOrganizationMembership.objects.get_or_create(
                user=user,
                organization=self.organization,
                defaults={"role": role, "is_active": True},
            )

        self.event = TravelEvent.objects.create(
            program=self.program,
            name="Competition Trip",
            start_date=timezone.now().date() + timedelta(days=30),
            end_date=timezone.now().date() + timedelta(days=34),
        )
        self.departure = TravelDeparture.objects.create(
            event=self.event,
            label="Bus 1",
            leave_date=timezone.now().date() + timedelta(days=30),
        )
        self.hotel = TravelCostOption.objects.create(
            event=self.event, name="Hotel", amount="300.00"
        )
        self.van = TravelCostOption.objects.create(
            event=self.event, name="Van", amount="50.00", is_required=False
        )

    def login_as_member(self, user, *, organization=None, host=None):
        organization = organization or self.organization
        return scoped_login(
            self.client,
            user,
            organization=organization,
            host=host or "testserver",
            login_email=user.email or f"{user.username}@example.com",
        )

    def login_as_username(self, username):
        users = {
            "lead": self.lead,
            "mentor": self.mentor_user,
            "student": self.student_user,
            "parent": self.parent_user,
        }
        return self.login_as_member(users[username])

    def tearDown(self):
        mail.outbox = []

    def test_travel_contact_recipients_use_profiles_and_skip_login_only(self):
        from travel.services import (
            build_trip_cancellation_notice,
            notify_approved_trip_changes,
            notify_mentor_signup_cancelled,
            notify_mentor_signup_created,
            notify_parent_chaperone_signup_cancelled,
            notify_parent_chaperone_signup_created,
            notify_signup_approved,
        )

        self.student.personal_email = "student-contact@example.test"
        self.student.org_email = "student-org@example.test"
        self.student.save(update_fields=["personal_email", "org_email"])
        self.mentor_adult.personal_email = " "
        self.mentor_adult.org_email = "mentor-org@example.test"
        self.mentor_adult.save(update_fields=["personal_email", "org_email"])
        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, status=TravelSignup.APPROVED
        )
        mentor = TravelMentorSignup.objects.create(
            adult=self.mentor_adult, event=self.event
        )
        chaperone = TravelParentChaperoneSignup.objects.create(
            adult=self.mentor_adult, event=self.event
        )
        self.assertTrue(notify_signup_approved(signup))
        for notify, item in (
            (notify_mentor_signup_created, mentor),
            (notify_mentor_signup_cancelled, mentor),
            (notify_parent_chaperone_signup_created, chaperone),
            (notify_parent_chaperone_signup_cancelled, chaperone),
        ):
            self.assertTrue(notify(item))
        recipients = {message.to[0] for message in mail.outbox}
        self.assertEqual(
            recipients,
            {
                "student-contact@example.test",
                "parent@example.com",
                "mentor-org@example.test",
            },
        )
        notice = build_trip_cancellation_notice(
            self.event, [signup], [mentor], [chaperone]
        )
        self.assertEqual(set(notice["recipients"]), recipients)
        mail.outbox.clear()
        notify_approved_trip_changes(
            self.event.pk,
            self.organization.pk,
            [
                {
                    "title": "Location",
                    "detail": "Updated",
                    "item_type": "event",
                    "field_name": "location_name",
                }
            ],
        )
        self.assertEqual({message.to[0] for message in mail.outbox}, recipients)
        mail.outbox.clear()

        Student.objects.filter(pk=self.student.pk).update(
            personal_email="", org_email=""
        )
        Adult.objects.filter(pk=self.mentor_adult.pk).update(
            personal_email="", org_email=""
        )
        self.student.refresh_from_db()
        self.mentor_adult.refresh_from_db()
        with self.assertLogs("travel", level="WARNING") as logs:
            self.assertTrue(notify_signup_approved(signup))
            self.assertFalse(notify_mentor_signup_created(mentor))
            self.assertFalse(notify_parent_chaperone_signup_created(chaperone))
        self.assertEqual(
            [message.to for message in mail.outbox], [["parent@example.com"]]
        )
        self.assertNotIn("student@example.com", " ".join(logs.output))
        self.assertNotIn("mentor@example.com", " ".join(logs.output))
        notice = build_trip_cancellation_notice(
            self.event, [signup], [mentor], [chaperone]
        )
        self.assertEqual(notice["recipients"], ["parent@example.com"])

    def test_travel_student_without_login_receives_profile_contact(self):
        from travel.services import notify_signup_approved

        self.student.user = None
        self.student.personal_email = "student-contact@example.test"
        self.student.save(update_fields=["user", "personal_email"])
        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, status=TravelSignup.APPROVED
        )

        self.assertTrue(notify_signup_approved(signup))
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student-contact@example.test", "parent@example.com"},
        )

    def test_last_reminder_shows_latest_confirmed_manual_or_automatic_delivery(self):
        update_organization_settings(
            self.organization, {"time_zone": "America/New_York"}
        )
        signup = TravelSignup.objects.create(
            event=self.event, student=self.student, status=TravelSignup.INTERESTED
        )
        self.login_as_member(self.lead)
        url = reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        self.assertContains(self.client.get(url), "No confirmed reminders recorded.")

        def delivery(reminder_type, completed_at, status):
            return TravelReminderDelivery.objects.create(
                organization=self.organization,
                signup=signup,
                reminder_type=reminder_type,
                target_date=self.event.start_date,
                status=status,
                completed_at=completed_at,
            )

        delivery(
            TravelReminderDelivery.ReminderType.SEVEN_DAYS,
            datetime(2026, 12, 8, 18, 30, tzinfo=datetime_timezone.utc),
            TravelReminderDelivery.Status.ACCEPTED,
        )
        manual = delivery(
            TravelReminderDelivery.ReminderType.MANUAL,
            datetime(2026, 12, 9, 18, 30, tzinfo=datetime_timezone.utc),
            TravelReminderDelivery.Status.ACCEPTED,
        )
        delivery(
            TravelReminderDelivery.ReminderType.ONE_DAY,
            datetime(2026, 12, 10, 18, 30, tzinfo=datetime_timezone.utc),
            TravelReminderDelivery.Status.UNKNOWN,
        )
        foreign = Organization.objects.create(
            name="Foreign reminder",
            subdomain="foreign-reminder",
        )
        inconsistent = delivery(
            TravelReminderDelivery.ReminderType.AFTER_SIGNUP,
            datetime(2026, 12, 11, 18, 30, tzinfo=datetime_timezone.utc),
            TravelReminderDelivery.Status.ACCEPTED,
        )
        TravelReminderDelivery.objects.filter(pk=inconsistent.pk).update(
            organization=foreign
        )

        with timezone.override("UTC"):
            page = self.client.get(url)
        self.assertContains(page, "Last reminder sent: 12/9/2026 at 1:30 PM")
        self.assertNotContains(page, "12/10/2026 at 1:30 PM")
        self.assertNotContains(page, "12/11/2026 at 1:30 PM")

        manual.status = TravelReminderDelivery.Status.FAILED
        manual.save(update_fields=["status"])
        with timezone.override("UTC"):
            page = self.client.get(url)
        self.assertContains(page, "Last reminder sent: 12/8/2026 at 1:30 PM")

        self.login_as_member(self.student_user)
        self.assertNotContains(self.client.get(url), "Last reminder sent:")

    def test_last_reminder_is_specific_to_each_trip(self):
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Other trip",
            start_date=self.event.start_date + timedelta(days=1),
            end_date=self.event.end_date + timedelta(days=1),
        )
        for event, when in (
            (self.event, datetime(2026, 12, 8, 18, 30, tzinfo=datetime_timezone.utc)),
            (other_event, datetime(2026, 12, 9, 18, 30, tzinfo=datetime_timezone.utc)),
        ):
            signup = TravelSignup.objects.create(
                event=event, student=self.student, status=TravelSignup.INTERESTED
            )
            TravelReminderDelivery.objects.create(
                organization=self.organization,
                signup=signup,
                reminder_type=TravelReminderDelivery.ReminderType.MANUAL,
                target_date=event.start_date,
                status=TravelReminderDelivery.Status.ACCEPTED,
                completed_at=when,
            )
        self.login_as_member(self.lead, host="gos.localhost")

        for event, expected in (
            (self.event, datetime(2026, 12, 8, 18, 30, tzinfo=datetime_timezone.utc)),
            (other_event, datetime(2026, 12, 9, 18, 30, tzinfo=datetime_timezone.utc)),
        ):
            page = self.client.get(
                reverse("travel:event_detail", args=[self.program.pk, event.pk])
            )
            self.assertEqual(len(page.context["events"]), 1)
            self.assertEqual(page.context["events"][0].last_reminder_sent_at, expected)

    def test_manual_reminder_requires_confirmation_and_lead_access(self):
        signup = TravelSignup.objects.create(
            event=self.event, student=self.student, status=TravelSignup.INTERESTED
        )
        url = reverse("travel:send_reminders", args=[self.program.pk, self.event.pk])
        self.login_as_member(self.lead)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, url)
        self.assertContains(
            page, "Automatic reminders are sent seven and one days before travel."
        )
        confirmation = self.client.get(url)
        self.assertContains(confirmation, "Send reminders")
        self.assertContains(
            confirmation,
            "Automatic reminders are sent seven and one days before travel.",
        )
        self.assertEqual(mail.outbox, [])

        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        self.assertSetEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        self.assertTrue(
            TravelReminderDelivery.objects.filter(
                signup=signup, reminder_type=TravelReminderDelivery.ReminderType.MANUAL
            ).exists()
        )
        self.client.post(url)
        self.assertEqual(len(mail.outbox), 2)

        with patch("travel.views.run_manual_travel_reminders") as send:
            for user in (self.mentor_user, self.parent_user, self.student_user):
                with self.subTest(user=user):
                    self.login_as_member(user)
                    self.client.post(url)
                    self.assertEqual(len(mail.outbox), 2)
            send.assert_not_called()

    def test_manual_reminder_rejects_event_from_another_organization(self):
        foreign = Organization.objects.create(
            name="Foreign reminders",
            subdomain="foreign-reminders",
        )
        foreign_program = Program.objects.create(organization=foreign, name="Foreign")
        foreign_event = TravelEvent.objects.create(
            organization=foreign,
            program=foreign_program,
            name="Foreign trip",
            start_date=timezone.localdate() + timedelta(days=2),
            end_date=timezone.localdate() + timedelta(days=3),
        )
        self.login_as_member(self.lead, host="gos.localhost")
        with patch("travel.views.run_manual_travel_reminders") as send:
            response = self.client.post(
                reverse(
                    "travel:send_reminders", args=[self.program.pk, foreign_event.pk]
                ),
                HTTP_HOST="gos.localhost",
            )
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        send.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def test_lead_can_edit_mentor_departure_but_not_select_another_trip_departure(self):
        mentor_signup = TravelMentorSignup.objects.create(
            adult=self.mentor_adult,
            event=self.event,
        )
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Another Trip",
            start_date=self.event.start_date + timedelta(days=60),
            end_date=self.event.end_date + timedelta(days=60),
        )
        other_departure = TravelDeparture.objects.create(
            event=other_event,
            label="Another trip bus",
            leave_date=other_event.start_date,
        )
        foreign_organization = Organization.objects.create(
            name="Foreign Travel",
            subdomain="foreign-travel",
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=self.event,
            label="Foreign bus",
            leave_date=self.event.start_date,
        )
        url = reverse(
            "travel:mentor_departure", args=[self.program.pk, mentor_signup.pk]
        )
        self.login_as_member(self.lead)
        roster_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(roster_response, "Edit departure")
        self.assertContains(
            roster_response, f"mentor-departure-modal-{mentor_signup.pk}"
        )

        for invalid_departure in (other_departure, foreign_departure):
            response = self.client.post(url, {"departure": invalid_departure.pk})
            self.assertEqual(response.status_code, 302)
            mentor_signup.refresh_from_db()
            self.assertIsNone(mentor_signup.departure)

        response = self.client.post(url, {"departure": self.departure.pk})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url, reverse("travel:event_list", args=[self.program.pk])
        )
        self.assertEqual(
            response.wsgi_request.POST["departure"], str(self.departure.pk)
        )
        mentor_signup.refresh_from_db()
        self.assertEqual(
            mentor_signup.departure,
            self.departure,
            [str(message) for message in response.wsgi_request._messages],
        )

    def test_non_lead_cannot_edit_mentor_departure(self):
        mentor_signup = TravelMentorSignup.objects.create(
            adult=self.mentor_adult,
            event=self.event,
        )
        url = reverse(
            "travel:mentor_departure", args=[self.program.pk, mentor_signup.pk]
        )
        self.login_as_member(self.mentor_user)

        response = self.client.post(url, {"departure": self.departure.pk})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        mentor_signup.refresh_from_db()
        self.assertIsNone(mentor_signup.departure)

    def test_required_trip_does_not_allow_clearing_mentor_departure(self):
        self.event.requires_departure = True
        self.event.save(update_fields=["requires_departure"])
        mentor_signup = TravelMentorSignup.objects.create(
            adult=self.mentor_adult,
            event=self.event,
            departure=self.departure,
        )
        url = reverse(
            "travel:mentor_departure", args=[self.program.pk, mentor_signup.pk]
        )
        self.login_as_member(self.lead)

        response = self.client.post(url, {"departure": ""})

        self.assertEqual(response.status_code, 302)
        mentor_signup.refresh_from_db()
        self.assertEqual(mentor_signup.departure, self.departure)

    def test_roster_shows_current_costs_parent_approval_and_readable_follow_up(self):
        self.event.requires_departure = True
        self.event.save(update_fields=["requires_departure"])
        TravelDeparture.objects.create(
            event=self.event,
            label="Bus 2",
            leave_date=self.event.start_date,
        )
        lunch = TravelCostOption.objects.create(
            event=self.event,
            name="Lunch",
            amount="20.00",
            is_required=False,
        )
        pending_signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        pending_signup.cost_items.set([self.van])

        approved_user = User.objects.create_user(
            username="approved-student",
            email="approved-student@example.com",
            password="password",
        )  # nosec B106
        approved_student = Student.objects.create(
            user=approved_user,
            legal_first_name="Approved",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=approved_student, program=self.program, active=True
        )
        approved_signup = TravelSignup.objects.create(
            student=approved_student,
            event=self.event,
            departure=self.departure,
        )
        approved_signup.cost_items.set([self.van])
        approved_signup.approve(self.parent_adult)
        approved_signup.save()
        self.van.amount = Decimal("60.00")
        self.van.save(update_fields=["amount"])

        self.login_as_member(self.lead)
        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn('<th scope="col">Cost</th>', html)
        self.assertNotIn('<th scope="col">Approved cost</th>', html)
        self.assertIn(
            '<span class="badge rounded-pill bg-warning text-dark">'
            "1 need follow-up.</span>",
            html,
        )
        self.assertIn("Parent approval pending", html)
        self.assertIn("Hotel", html)
        self.assertIn("Van", html)
        self.assertIn("Lunch", html)
        self.assertRegex(
            html,
            rf'id="staff_signup_cost_{pending_signup.pk}_{lunch.pk}"\s+>',
        )

        approved_row_start = html.index(f'id="travel-signup-{approved_signup.pk}"')
        approved_row_end = html.index("</tr>", approved_row_start)
        approved_row = html[approved_row_start:approved_row_end]
        cost_cell_start = approved_row.index("<td>")
        cost_cell_end = approved_row.index("</td>", cost_cell_start)
        cost_cell = approved_row[cost_cell_start:cost_cell_end]
        self.assertIn("$360.00", cost_cell)
        self.assertNotIn("$350.00", cost_cell)

    def test_lead_roster_shows_program_balance_and_posted_trip_charge(self):
        Fee.objects.create(
            organization=self.organization,
            program=self.program,
            name="Registration",
            amount="100.00",
        )
        paid_signup = TravelSignup.objects.create(
            organization=self.organization,
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="350.00",
            balance_effective_date=timezone.localdate(),
        )
        Payment.objects.create(
            organization=self.organization,
            student=self.student,
            program=self.program,
            amount="450.00",
            paid_on=timezone.localdate(),
        )

        owing_user = User.objects.create_user(
            username="owing-student", password="password"
        )  # nosec B106
        owing_student = Student.objects.create(
            user=owing_user,
            legal_first_name="Owing",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=owing_student, program=self.program, active=True
        )
        owing_signup = TravelSignup.objects.create(
            organization=self.organization,
            student=owing_student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="350.00",
            balance_effective_date=timezone.localdate(),
        )
        Payment.objects.create(
            organization=self.organization,
            student=owing_student,
            program=self.program,
            amount="400.00",
            paid_on=timezone.localdate(),
        )

        self.login_as_member(self.lead)
        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn('<th scope="col">Payment status</th>', html)
        self.assertIn("Payments are recorded at program level, not per trip", html)
        for signup, status in ((paid_signup, "Paid up"), (owing_signup, "$50.00 due")):
            row_start = html.index(f'id="travel-signup-{signup.pk}"')
            row_end = html.index("</tr>", row_start)
            row = html[row_start:row_end]
            self.assertIn(status, row)
            self.assertIn("Trip charge: $350.00", row)

    def test_lead_roster_withholds_balance_for_inconsistent_payment_ownership(self):
        signup = TravelSignup.objects.create(
            organization=self.organization,
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="350.00",
            balance_effective_date=timezone.localdate(),
        )
        foreign_organization = Organization.objects.create(
            name="Foreign Finance",
            subdomain="foreign-finance",
        )
        Payment.objects.create(
            organization=foreign_organization,
            student=self.student,
            program=self.program,
            amount="999.00",
            paid_on=timezone.localdate(),
        )

        self.login_as_member(self.lead)
        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        html = response.content.decode()
        row_start = html.index(f'id="travel-signup-{signup.pk}"')
        row_end = html.index("</tr>", row_start)
        row = html[row_start:row_end]

        self.assertEqual(response.status_code, 200)
        self.assertIn("Balance unavailable; review records", row)
        self.assertNotIn("$999.00", row)
        self.assertNotIn("Paid up", row)

    def test_departure_columns_only_show_for_organized_departures(self):
        departure_label = self.departure.label
        signup = TravelSignup.objects.create(
            organization=self.organization,
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        chaperone_signup = TravelParentChaperoneSignup.objects.create(
            organization=self.organization,
            adult=self.parent_adult,
            event=self.event,
            departure=self.departure,
        )
        mentor_signup = TravelMentorSignup.objects.create(
            organization=self.organization,
            adult=self.mentor_adult,
            event=self.event,
            departure=self.departure,
        )
        self.login_as_member(self.lead)
        url = reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        table_labels = (
            f"Student sign-ups for {self.event.name}",
            f"Parent chaperones for {self.event.name}",
            f"Mentors going to {self.event.name}",
        )

        def assert_departure_columns_visible(visible):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            html = response.content.decode()
            for label in table_labels:
                table_start = html.index(f'aria-label="{label}"')
                table_end = html.index("</table>", table_start)
                table_html = html[table_start:table_end]
                with self.subTest(table=label, visible=visible):
                    self.assertEqual(
                        '<th scope="col">Departure</th>' in table_html, visible
                    )
                    self.assertEqual(departure_label in table_html, visible)

        assert_departure_columns_visible(True)

        self.departure.delete()
        assert_departure_columns_visible(False)

        retained_departure = TravelDeparture.objects.create(
            event=self.event,
            label="Retained bus",
            leave_date=self.event.start_date,
        )
        signup.departure = retained_departure
        signup.save(update_fields=["departure"])
        chaperone_signup.departure = retained_departure
        chaperone_signup.save(update_fields=["departure"])
        mentor_signup.departure = retained_departure
        mentor_signup.save(update_fields=["departure"])
        self.event.has_organized_travel = False
        self.event.save(update_fields=["has_organized_travel"])

        assert_departure_columns_visible(False)
        self.assertEqual(signup.departure_id, retained_departure.pk)
        self.assertEqual(chaperone_signup.departure_id, retained_departure.pk)
        self.assertEqual(mentor_signup.departure_id, retained_departure.pk)

    def test_event_description_editor_and_rendering_are_safe_and_preserve_plain_text(
        self,
    ):
        self.login_as_member(self.lead)
        edit_response = self.client.get(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(edit_response, 'name="travel_fee_due_date"')
        edit_html = edit_response.content.decode()
        self.assertContains(edit_response, "data-email-editor")
        self.assertIn("email-editor.js", edit_html)
        self.assertIn("css/email_editor.css", edit_html)
        description_field = re.search(
            r'<textarea\b[^>]*name="description"[^>]*>', edit_html
        )
        self.assertIsNotNone(description_field)
        self.assertNotIn("d-none", description_field.group())

        rich_description = (
            '<h2>Itinerary</h2><p onclick="alert(1)">Meet <strong>here</strong>.</p>'
            "<script>alert('unsafe')</script>"
        )
        event_form = TravelEventForm(
            data={**self.event_edit_payload(), "description": rich_description},
            instance=self.event,
        )
        self.assertTrue(event_form.is_valid(), event_form.errors.as_json())
        self.assertIn("<h2", event_form.cleaned_data["description"])
        self.assertIn("Itinerary</h2>", event_form.cleaned_data["description"])
        self.assertNotIn("<script", event_form.cleaned_data["description"])
        self.assertNotIn("onclick", event_form.cleaned_data["description"])

        self.event.description = rich_description
        self.event.save(update_fields=["description"])
        rich_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        rich_html = rich_response.content.decode()
        self.assertIn("<h2", rich_html)
        self.assertIn("Itinerary</h2>", rich_html)
        self.assertNotIn("alert('unsafe')", rich_html)
        self.assertNotIn('onclick="alert(1)"', rich_html)

        self.event.description = (
            "Day 1\nBring lunch & stay together. Use <north> entrance."
        )
        self.event.save(update_fields=["description"])
        plain_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(
            plain_response,
            "Day 1<br>Bring lunch &amp; stay together. Use &lt;north&gt; entrance.",
        )

    def event_edit_payload(self):
        return {
            "name": self.event.name,
            "is_competition": "on" if self.event.is_competition else "",
            "has_organized_travel": "on" if self.event.has_organized_travel else "",
            "needs_hotel": "on" if self.event.needs_hotel else "",
            "start_date": self.event.start_date.isoformat(),
            "end_date": self.event.end_date.isoformat(),
            "requires_departure": "on" if self.event.requires_departure else "",
            "location_name": self.event.location_name,
            "location_address": self.event.location_address,
            "description": self.event.description,
            "departures-TOTAL_FORMS": "1",
            "departures-INITIAL_FORMS": "1",
            "departures-MIN_NUM_FORMS": "0",
            "departures-MAX_NUM_FORMS": "1000",
            "departures-0-id": str(self.departure.pk),
            "departures-0-label": self.departure.label,
            "departures-0-leave_date": self.departure.leave_date.isoformat(),
            "departures-0-leave_time": "",
            "departures-0-meeting_location": self.departure.meeting_location,
            "departures-0-notes": self.departure.notes,
            "costs-TOTAL_FORMS": "2",
            "costs-INITIAL_FORMS": "2",
            "costs-MIN_NUM_FORMS": "0",
            "costs-MAX_NUM_FORMS": "1000",
            "costs-0-id": str(self.hotel.pk),
            "costs-0-name": self.hotel.name,
            "costs-0-amount": str(self.hotel.amount),
            "costs-0-unit_label": self.hotel.unit_label,
            "costs-0-notes": self.hotel.notes,
            "costs-0-sort_order": str(self.hotel.sort_order),
            "costs-0-is_required": "on" if self.hotel.is_required else "",
            "costs-1-id": str(self.van.pk),
            "costs-1-name": self.van.name,
            "costs-1-amount": str(self.van.amount),
            "costs-1-unit_label": self.van.unit_label,
            "costs-1-notes": self.van.notes,
            "costs-1-sort_order": str(self.van.sort_order),
            "costs-1-is_required": "on" if self.van.is_required else "",
        }

    # ── Feature gating ────────────────────────────────────────────────────

    def test_list_redirects_for_program_without_travel_feature(self):
        self.login_as_member(self.student_user)
        url = reverse("travel:event_list", args=[self.other_program.id])
        resp = self.client.get(url)
        # The custom handler404 redirects to home with a message.
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("home"))

    def test_mentors_can_access_travel_pages_without_feature(self):
        for username in ("mentor", "lead"):
            self.login_as_username(username)
            url = reverse("travel:event_list", args=[self.other_program.id])
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, msg=username)

    def test_create_form_offers_add_another_departure_and_cost(self):
        self.login_as_member(self.lead)
        url = reverse("travel:event_create", args=[self.program.id])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("Add Another Departure", html)
        self.assertIn("Add Another Activity", html)
        self.assertIn("empty-departure-form-template", html)
        self.assertIn("empty-cost-form-template", html)
        self.assertIn("id_departures-TOTAL_FORMS", html)
        self.assertIn("id_costs-TOTAL_FORMS", html)
        self.assertIn("id_requires_departure", html)
        self.assertEqual(resp.context["cost_formset"].total_form_count(), 1)
        self.assertIn('class="form-control"', html)
        self.assertIn("Event details", html)

    def test_competition_defaults_on_for_new_events_and_can_be_toggled(self):
        self.login_as_member(self.lead)
        create_response = self.client.get(
            reverse("travel:event_create", args=[self.program.pk])
        )
        self.assertEqual(create_response.status_code, 200)
        self.assertTrue(create_response.context["form"]["is_competition"].value())
        self.assertContains(
            create_response,
            "Show the Competition badge and collect a separate student attendance response.",
        )

        edit_url = reverse("travel:event_edit", args=[self.program.pk, self.event.pk])
        edit_response = self.client.get(edit_url)
        self.assertFalse(edit_response.context["form"]["is_competition"].value())

        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                payload = self.event_edit_payload()
                payload["is_competition"] = "on" if enabled else ""
                response = self.client.post(edit_url, payload)
                self.assertEqual(response.status_code, 302)
                self.event.refresh_from_db()
                self.assertEqual(self.event.is_competition, enabled)

    def test_competition_rsvp_yes_keeps_guardian_approval_separate_from_no(self):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        self.hotel.is_required = False
        self.hotel.save(update_fields=["is_required"])
        url = reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk])
        self.login_as_member(self.student_user)

        response = self.client.post(url, {"response": "no"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(TravelSignup.objects.filter(student=self.student).exists())
        rsvp = TravelCompetitionRSVP.objects.get(student=self.student, event=self.event)
        self.assertEqual(rsvp.response, TravelCompetitionRSVP.NO)

        response = self.client.post(
            url,
            {
                "response": "yes",
                "departure": str(self.departure.pk),
            },
        )
        self.assertEqual(response.status_code, 302)
        rsvp.refresh_from_db()
        signup = TravelSignup.objects.get(student=self.student, event=self.event)
        self.assertEqual(rsvp.response, TravelCompetitionRSVP.YES)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.balance_amount)

    def test_competition_rsvp_accepts_linked_guardian_and_lead_but_not_other_guardian(
        self,
    ):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        url = reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk])
        self.login_as_member(self.parent_user)
        response = self.client.post(
            url, {"response": "no", "student": str(self.student.pk)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            TravelCompetitionRSVP.objects.filter(
                student=self.student,
                event=self.event,
                response=TravelCompetitionRSVP.NO,
            ).exists()
        )

        unrelated_parent = User.objects.create_user(
            username="unrelated-parent", password="password"
        )  # nosec B106
        Adult.objects.create(
            user=unrelated_parent,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="unrelated@example.com",
        )
        UserOrganizationMembership.objects.get_or_create(
            user=unrelated_parent,
            organization=self.organization,
            defaults={"role": "Parent", "is_active": True},
        )
        self.login_as_member(unrelated_parent)
        response = self.client.post(
            url, {"response": "yes", "student": str(self.student.pk)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            TravelCompetitionRSVP.objects.get(
                student=self.student, event=self.event
            ).response,
            TravelCompetitionRSVP.NO,
        )

        self.login_as_member(self.lead)
        response = self.client.post(
            url,
            {
                "response": "yes",
                "student": str(self.student.pk),
                "departure": str(self.departure.pk),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            TravelCompetitionRSVP.objects.get(
                student=self.student, event=self.event
            ).response,
            TravelCompetitionRSVP.YES,
        )
        self.assertEqual(
            TravelSignup.objects.get(student=self.student, event=self.event).status,
            TravelSignup.INTERESTED,
        )

    def test_competition_rsvp_notifies_family_and_suppresses_duplicate_notice(self):
        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        self.login_as_member(self.student_user)
        url = reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk])

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {"response": "no"})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        self.assertTrue(
            all("Attendance response" in message.subject for message in mail.outbox)
        )
        mail.outbox.clear()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {"response": "no"})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(mail.outbox, [])

    def test_competition_no_withdraws_active_signup_and_clears_approved_charge(self):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="350.00",
            balance_effective_date=timezone.localdate(),
            approved_by=self.parent_adult,
            approved_at=timezone.now(),
        )
        self.login_as_member(self.student_user)
        response = self.client.post(
            reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk]),
            {"response": TravelCompetitionRSVP.NO},
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)
        self.assertIsNone(signup.approved_total)
        self.assertIsNone(signup.balance_amount)
        self.assertEqual(
            TravelCompetitionRSVP.objects.get(
                student=self.student, event=self.event
            ).response,
            TravelCompetitionRSVP.NO,
        )

    def test_lead_competition_has_one_student_entry_form(self):
        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertContains(
            response,
            reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk]),
            count=1,
        )
        self.assertNotContains(
            response, reverse("travel:signup", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(response, "Add a student")
        self.assertContains(response, "Attendance response")

    def test_competition_student_lists_are_ordered_by_display_name(self):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        preferred = Student.objects.create(
            legal_first_name="Zoe",
            preferred_first_name="amy",
            last_name="Young",
            school=self.school,
            graduation_year=2027,
        )
        fallback = Student.objects.create(
            legal_first_name="Bob",
            last_name="Young",
            school=self.school,
            graduation_year=2027,
        )
        for student in (fallback, preferred):
            Enrollment.objects.create(
                student=student, program=self.program, active=True
            )
        for student in (self.student, fallback, preferred):
            TravelCompetitionRSVP.objects.create(
                organization=self.organization,
                event=self.event,
                student=student,
                response=TravelCompetitionRSVP.NO,
            )
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        event = next(
            e for e in response.context["upcoming_events"] if e.pk == self.event.pk
        )
        expected = [preferred.pk, fallback.pk, self.student.pk]
        with self.subTest("selector"):
            form = response.context["competition_rsvp_forms"][self.event.pk]
            self.assertEqual(
                list(form.fields["student"].queryset.values_list("pk", flat=True)),
                expected,
            )
        with self.subTest("responses"):
            self.assertEqual(
                [r.student_id for r in event.competition_rsvp_rows], expected
            )

    def test_lead_non_competition_retains_student_signup_form(self):
        self.event.is_competition = False
        self.event.save(update_fields=["is_competition"])
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertContains(
            response,
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            count=1,
        )
        self.assertNotContains(
            response,
            reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk]),
        )

    def test_competition_rsvp_controls_show_to_linked_parent_without_existing_signup(
        self,
    ):
        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        self.login_as_member(self.parent_user)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "competition attendance")
        self.assertContains(response, f'value="{self.student.pk}"')
        self.assertContains(response, 'value="no"')

    def test_parent_competition_and_chaperone_controls_are_spacious(self):
        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        TravelDeparture.objects.create(
            event=self.event,
            label="Bus 2",
            leave_date=self.departure.leave_date,
        )
        self.login_as_member(self.parent_user)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'class="parent-competition-rsvp card card-body bg-light mt-3"',
        )
        self.assertContains(
            response,
            f'class="form-select mb-3" name="departure" '
            f'id="parent_rsvp_departure_{self.event.pk}_{self.student.pk}"',
        )
        self.assertContains(
            response,
            'class="parent-chaperone-signup border rounded p-3 mt-3"',
        )
        self.assertContains(
            response,
            f'<select name="departure" class="form-select" '
            f'id="chaperone_departure_{self.event.pk}">',
        )
        self.assertContains(response, "Bus 2")

    def test_parent_competition_options_only_apply_to_new_or_withdrawn_signup(self):
        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        TravelDeparture.objects.create(
            event=self.event, label="Bus 2", leave_date=self.departure.leave_date
        )
        self.login_as_member(self.parent_user)
        url = reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        departure_id = f"parent_rsvp_departure_{self.event.pk}_{self.student.pk}"
        cost_id = f"parent_rsvp_cost_{self.event.pk}_{self.student.pk}_{self.van.pk}"

        response = self.client.get(url)
        self.assertContains(response, f'id="{departure_id}"')
        self.assertContains(response, f'id="{cost_id}"')

        signup = TravelSignup.objects.create(
            event=self.event, student=self.student, departure=self.departure
        )
        for status in (TravelSignup.INTERESTED, TravelSignup.APPROVED):
            with self.subTest(status=status):
                signup.status = status
                signup.save(update_fields=["status"])
                response = self.client.get(url)
                self.assertNotContains(response, f'id="{departure_id}"')
                self.assertNotContains(response, f'id="{cost_id}"')
                self.assertContains(response, "Update existing travel choices below")
                self.assertContains(
                    response,
                    f'action="{reverse("travel:signup_edit", args=[self.program.pk, signup.pk])}"',
                )

        signup.status = TravelSignup.WITHDRAWN
        signup.save(update_fields=["status"])
        response = self.client.get(url)
        self.assertContains(response, f'id="{departure_id}"')
        self.assertContains(response, f'id="{cost_id}"')

    def test_competition_roster_shows_respondents_not_all_enrolled_students(self):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        other_student = Student.objects.create(
            legal_first_name="No",
            last_name="Response",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=other_student, program=self.program, active=True
        )
        TravelCompetitionRSVP.objects.create(
            organization=self.organization,
            event=self.event,
            student=self.student,
            response=TravelCompetitionRSVP.NO,
            responded_by=self.lead,
        )
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertContains(response, self.student.display_name)
        self.assertContains(response, "Not attending")
        self.assertNotContains(
            response, '<span class="competition-rsvp-student">No Response</span>'
        )

    def test_signup_deadline_blocks_new_travel_mentor_and_chaperone_signups(self):
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["signup_deadline"])
        self.login_as_member(self.mentor_user)
        mentor_response = self.client.post(
            reverse("travel:mentor_signup", args=[self.program.pk, self.event.pk]),
            {"departure": self.departure.pk},
        )
        self.assertEqual(mentor_response.status_code, 302)
        self.assertFalse(
            TravelMentorSignup.objects.filter(
                adult=self.mentor_adult, event=self.event
            ).exists()
        )

        self.login_as_member(self.parent_user)
        chaperone_response = self.client.post(
            reverse("travel:chaperone_signup", args=[self.program.pk, self.event.pk]),
            {"departure": self.departure.pk},
        )
        self.assertEqual(chaperone_response.status_code, 302)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(
                adult=self.parent_adult, event=self.event
            ).exists()
        )

    def test_parent_chaperone_section_hides_when_closed_and_empty(self):
        url = reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        self.login_as_member(self.parent_user)
        response = self.client.get(url)
        self.assertContains(response, "I'd like to chaperone")

        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["signup_deadline"])
        response = self.client.get(url)
        self.assertNotContains(response, 'id="parent-chaperones-title"')

        self.login_as_member(self.lead)
        response = self.client.get(url)
        self.assertContains(response, "Add chaperone")

        TravelParentChaperoneSignup.objects.create(
            adult=self.parent_adult, event=self.event
        )
        self.login_as_member(self.parent_user)
        response = self.client.get(url)
        self.assertContains(response, 'id="parent-chaperones-title"')
        self.assertContains(response, "I'm no longer available")
        self.assertNotContains(response, "I'd like to chaperone")

        self.event.start_date = timezone.localdate() - timedelta(days=2)
        self.event.end_date = timezone.localdate() - timedelta(days=1)
        self.event.save(update_fields=["start_date", "end_date"])
        response = self.client.get(url)
        self.assertNotContains(response, 'id="parent-chaperones-title"')

    def test_signup_deadline_blocks_new_student_signup(self):
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["signup_deadline"])
        self.login_as_member(self.student_user)

        response = self.client.post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {"departure": self.departure.pk},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            TravelSignup.objects.filter(student=self.student, event=self.event).exists()
        )

    def test_parent_can_sign_up_child_without_student_account_or_approval(self):
        self.student.user = None
        self.student.personal_email = ""
        self.student.save(update_fields=["user", "personal_email"])
        self.event.requires_departure = True
        self.event.save(update_fields=["requires_departure"])
        self.van.default_selected = True
        self.van.save(update_fields=["default_selected"])
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup", args=[self.program.pk, self.event.pk])
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, f'action="{url}"')
        self.assertContains(page, f'name="student" value="{self.student.pk}"')
        self.assertContains(page, "Sign up Test Student")
        self.assertContains(
            page, "Approval and any signed permission form are separate"
        )
        self.assertRegex(
            page.content.decode(),
            rf'id="parent_signup_cost_{self.event.pk}_{self.student.pk}_{self.van.pk}" checked',
        )
        self.event.permission_form = "test-only-permission-form.pdf"
        self.event.save(update_fields=["permission_form"])
        with (
            patch("travel.views.notify_signup_created", return_value=True) as notice,
            patch("travel.views.notify_signup_approved") as approval_notice,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(
                url,
                {
                    "student": self.student.pk,
                    "departure": self.departure.pk,
                    "cost_items": [self.van.pk],
                },
            )
        self.assertEqual(response.status_code, 302)
        signup = TravelSignup.objects.get(student=self.student, event=self.event)
        self.assertEqual(signup.organization, self.organization)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(signup.departure, self.departure)
        self.assertEqual(set(signup.cost_items.all()), {self.hotel, self.van})
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approved_total)
        self.assertIsNone(signup.balance_amount)
        self.assertFalse(signup.permission_acknowledged)
        self.assertTrue(signup.needs_permission_acknowledgment)
        self.assertFalse(signup.signed_permission_forms.exists())
        notice.assert_called_once()
        approval_notice.assert_not_called()

    def test_parent_cannot_sign_up_unrelated_inactive_or_foreign_student(self):
        unrelated = Student.objects.create(
            legal_first_name="Unrelated", last_name="Student"
        )
        Enrollment.objects.create(student=unrelated, program=self.program)
        inactive = Student.objects.create(
            legal_first_name="Inactive", last_name="Child"
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult, student=inactive
        )
        Enrollment.objects.create(student=inactive, program=self.program, active=False)
        foreign_org = Organization.objects.create(
            name="Foreign Travel", subdomain="foreign-parent-signup"
        )
        foreign = Student.objects.create(
            organization=foreign_org, legal_first_name="Foreign", last_name="Child"
        )
        AdultStudentRelationship.objects.create(
            organization=foreign_org, adult=self.parent_adult, student=foreign
        )
        self.login_as_member(
            self.parent_user, host=f"{self.organization.subdomain}.localhost"
        )
        url = reverse("travel:signup", args=[self.program.pk, self.event.pk])
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertNotContains(page, "Sign up Unrelated Student")
        self.assertNotContains(page, "Sign up Inactive Child")
        self.assertNotContains(page, "Sign up Foreign Child")
        for student_id in (
            unrelated.pk,
            inactive.pk,
            foreign.pk,
            "not-a-number",
            "9" * 100,
            "",
        ):
            with self.subTest(student_id=student_id):
                self.client.post(
                    url, {"student": student_id, "cost_items": [self.hotel.pk]}
                )
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())

    def test_parent_signup_requires_local_relationship_and_enrollment(self):
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup", args=[self.program.pk, self.event.pk])
        foreign_org = Organization.objects.create(
            name="Other ownership", subdomain="foreign-travel-ownership"
        )
        relationship = AdultStudentRelationship.objects.get(
            adult=self.parent_adult, student=self.student
        )
        AdultStudentRelationship.objects.filter(pk=relationship.pk).update(
            organization=foreign_org
        )
        self.client.post(url, {"student": self.student.pk})
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Existing signup",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        signup = TravelSignup.objects.create(event=other_event, student=self.student)
        self.client.post(
            reverse("travel:signup_withdraw", args=[self.program.pk, signup.pk])
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        AdultStudentRelationship.objects.filter(pk=relationship.pk).update(
            organization=self.organization
        )
        Enrollment.objects.filter(student=self.student, program=self.program).update(
            organization=foreign_org
        )
        self.client.post(url, {"student": self.student.pk})
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())

    def test_parent_cannot_act_for_incomplete_student_profile(self):
        signup = TravelSignup.objects.create(event=self.event, student=self.student)
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Other trip",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        self.login_as_member(self.parent_user)
        withdraw = reverse("travel:signup_withdraw", args=[self.program.pk, signup.pk])
        Student.objects.filter(pk=self.student.pk).update(
            user=None, is_incomplete_application_profile=True
        )
        self.client.post(
            reverse("travel:signup", args=[self.program.pk, other_event.pk]),
            {"student": self.student.pk},
        )
        self.assertFalse(TravelSignup.objects.filter(event=other_event).exists())
        self.client.post(withdraw)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_parent_signup_respects_deadline_and_trip_options(self):
        self.event.requires_departure = True
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["requires_departure", "signup_deadline"])
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup", args=[self.program.pk, self.event.pk])
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertNotContains(page, "Sign up Test Student")
        self.client.post(
            url, {"student": self.student.pk, "departure": self.departure.pk}
        )
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())

        self.event.signup_deadline = None
        self.event.save(update_fields=["signup_deadline"])
        self.client.post(url, {"student": self.student.pk})
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Other trip",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        foreign_departure = TravelDeparture.objects.create(
            event=other_event, label="Other bus", leave_date=other_event.start_date
        )
        self.client.post(
            url, {"student": self.student.pk, "departure": foreign_departure.pk}
        )
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())
        foreign_cost = TravelCostOption.objects.create(
            event=other_event, name="Other activity", amount="20.00"
        )
        self.client.post(
            url,
            {
                "student": self.student.pk,
                "departure": self.departure.pk,
                "cost_items": [foreign_cost.pk],
            },
        )
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())

    def test_parent_signup_rejects_graduated_child_and_conflicting_foreign_signup(self):
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup", args=[self.program.pk, self.event.pk])
        self.student.graduated = True
        self.student.save(update_fields=["graduated"])
        self.client.post(url, {"student": self.student.pk})
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())
        self.student.graduated = False
        self.student.save(update_fields=["graduated"])
        foreign_org = Organization.objects.create(
            name="Conflicting signup", subdomain="foreign-travel-signup"
        )
        signup = TravelSignup.objects.create(
            organization=foreign_org, event=self.event, student=self.student
        )
        with patch("travel.views.notify_signup_created") as notice:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(url, {"student": self.student.pk})
        signup.refresh_from_db()
        self.assertEqual(signup.organization, foreign_org)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(TravelSignup.objects.filter(event=self.event).count(), 1)
        notice.assert_not_called()

    def test_nonparent_cannot_sign_up_another_student(self):
        self.login_as_member(self.mentor_user)
        self.client.post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {"student": self.student.pk},
        )
        self.assertFalse(TravelSignup.objects.filter(event=self.event).exists())

    def test_parent_cannot_edit_or_rejoin_after_deadline(self):
        signup = TravelSignup.objects.create(event=self.event, student=self.student)
        signup.cost_items.set([self.hotel])
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["signup_deadline"])
        self.login_as_member(self.parent_user)
        self.client.post(
            reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
            {"cost_items": [self.van.pk]},
        )
        self.assertEqual(set(signup.cost_items.all()), {self.hotel})
        signup.withdraw()
        signup.save()
        self.client.post(
            reverse("travel:signup_rejoin", args=[self.program.pk, signup.pk])
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)

    def test_parent_can_edit_withdraw_and_rejoin_without_approving(self):
        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, departure=self.departure
        )
        signup.cost_items.set([self.hotel])
        signup.approve(self.parent_adult)
        signup.save()
        self.login_as_member(self.parent_user)
        edit = reverse("travel:signup_edit", args=[self.program.pk, signup.pk])
        withdraw = reverse("travel:signup_withdraw", args=[self.program.pk, signup.pk])
        rejoin = reverse("travel:signup_rejoin", args=[self.program.pk, signup.pk])
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, f'action="{edit}"')
        self.assertContains(page, f'action="{withdraw}"')
        with (
            patch(
                "travel.views.notify_signup_choices_updated", return_value=True
            ) as notice,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.client.post(
                edit, {"departure": self.departure.pk, "cost_items": [self.van.pk]}
            )
        notice.assert_called_once()
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_total)
        self.assertEqual(signup.balance_amount, Decimal("350.00"))
        self.client.post(withdraw)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)
        self.assertIsNone(signup.balance_amount)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, f'action="{rejoin}"')
        self.client.post(rejoin)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approved_total)

    def test_parent_cannot_manage_unrelated_child_signup(self):
        other = Student.objects.create(legal_first_name="Other", last_name="Student")
        Enrollment.objects.create(student=other, program=self.program)
        signup = TravelSignup.objects.create(event=self.event, student=other)
        signup.cost_items.set([self.hotel])
        self.login_as_member(self.parent_user)
        edit = reverse("travel:signup_edit", args=[self.program.pk, signup.pk])
        withdraw = reverse("travel:signup_withdraw", args=[self.program.pk, signup.pk])
        rejoin = reverse("travel:signup_rejoin", args=[self.program.pk, signup.pk])
        response = self.client.post(edit, {"cost_items": [self.van.pk]})
        self.assertIn(response.status_code, (302, 404))
        with patch("travel.views.notify_signup_withdrawn") as notice:
            self.client.post(withdraw)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(set(signup.cost_items.all()), {self.hotel})
        notice.assert_not_called()
        signup.withdraw()
        signup.save()
        with patch("travel.views.notify_signup_created") as notice:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(rejoin)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)
        notice.assert_not_called()

    def test_parent_withdrawal_remains_available_after_enrollment_ends(self):
        signup = TravelSignup.objects.create(event=self.event, student=self.student)
        signup.cost_items.set([self.hotel])
        signup.approve(self.parent_adult)
        signup.save()
        Enrollment.objects.filter(student=self.student, program=self.program).update(
            active=False
        )
        self.login_as_member(self.parent_user)
        self.client.post(
            reverse("travel:signup_withdraw", args=[self.program.pk, signup.pk])
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)
        self.assertIsNone(signup.balance_amount)
        self.client.post(
            reverse("travel:signup_rejoin", args=[self.program.pk, signup.pk])
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)

    def test_parent_cannot_rejoin_declined_or_past_signup(self):
        signup = TravelSignup.objects.create(
            event=self.event, student=self.student, status=TravelSignup.DECLINED
        )
        self.login_as_member(self.parent_user)
        rejoin = reverse("travel:signup_rejoin", args=[self.program.pk, signup.pk])
        self.client.post(rejoin)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.DECLINED)
        signup.status = TravelSignup.WITHDRAWN
        signup.save()
        self.event.start_date = timezone.localdate() - timedelta(days=3)
        self.event.end_date = timezone.localdate() - timedelta(days=1)
        self.event.save(update_fields=["start_date", "end_date"])
        self.client.post(rejoin)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)

    def test_mentor_parent_can_sign_up_each_linked_child(self):
        self.parent_adult.is_mentor = True
        self.parent_adult.mentor_active = True
        self.parent_adult.save(update_fields=["is_mentor", "mentor_active"])
        UserOrganizationMembership.objects.get_or_create(
            user=self.parent_user,
            organization=self.organization,
            role="Mentor",
            defaults={"is_active": True},
        )
        second = Student.objects.create(legal_first_name="Second", last_name="Child")
        Enrollment.objects.create(student=second, program=self.program)
        AdultStudentRelationship.objects.create(adult=self.parent_adult, student=second)
        self.login_as_member(self.parent_user)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, "Sign up Test Student")
        self.assertContains(page, "Sign up Second Child")
        ids = re.findall(r'id="(parent_signup_cost_[^"]+)"', page.content.decode())
        self.assertEqual(len(ids), 4)
        self.assertEqual(len(ids), len(set(ids)))
        self.client.post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {"student": second.pk, "cost_items": [self.van.pk]},
        )
        self.assertTrue(
            TravelSignup.objects.filter(event=self.event, student=second).exists()
        )

    def test_default_selected_optional_activity_is_checked_for_new_signup(self):
        self.van.default_selected = True
        self.van.save(update_fields=["default_selected"])
        self.login_as_member(self.student_user)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertRegex(
            response.content.decode(),
            rf'name="cost_items" value="{self.van.pk}" id="student_cost_{self.event.pk}_{self.van.pk}" checked',
        )

    def test_student_cannot_edit_choices_after_signup_deadline(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        signup.cost_items.set([self.hotel, self.van])
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["signup_deadline"])
        self.login_as_member(self.student_user)

        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
                {"departure": self.departure.pk, "cost_items": [self.hotel.pk]},
            )

        self.assertNotContains(
            page,
            f'action="{reverse("travel:signup_edit", args=[self.program.pk, signup.pk])}"',
        )
        self.assertContains(page, "Contact a lead mentor to change your choices")
        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(set(signup.cost_items.all()), {self.hotel, self.van})
        self.assertEqual(mail.outbox, [])

    def test_lead_can_edit_student_choices_after_signup_deadline(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("300.00"),
            balance_amount=Decimal("300.00"),
        )
        signup.cost_items.set([self.hotel])
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["signup_deadline"])
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_costs", args=[self.program.pk, signup.pk]),
                {"cost_items": [self.van.pk]},
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(signup.balance_amount, Decimal("350.00"))
        self.assertEqual(set(signup.cost_items.all()), {self.hotel, self.van})

    def test_competition_response_cannot_create_signup_after_event_ends(self):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.start_date = timezone.localdate() - timedelta(days=1)
        self.event.end_date = self.event.start_date
        self.event.save(update_fields=["is_competition", "start_date", "end_date"])
        self.login_as_member(self.student_user)

        response = self.client.post(
            reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk]),
            {"response": TravelCompetitionRSVP.YES},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            TravelSignup.objects.filter(student=self.student, event=self.event).exists()
        )
        self.assertFalse(
            TravelCompetitionRSVP.objects.filter(
                student=self.student, event=self.event
            ).exists()
        )

    def test_lead_competition_roster_excludes_foreign_organization_responses(self):
        from travel.models import TravelCompetitionRSVP

        foreign_organization = Organization.objects.create(
            name="Foreign Competition RSVP",
            subdomain="foreign-competition-rsvp",
        )
        self.event.is_competition = True
        self.event.save(update_fields=["is_competition"])
        TravelCompetitionRSVP.objects.bulk_create(
            [
                TravelCompetitionRSVP(
                    organization=foreign_organization,
                    event=self.event,
                    student=self.student,
                    response=TravelCompetitionRSVP.YES,
                    responded_by=self.lead,
                )
            ]
        )
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Competition attendance responses")
        self.assertNotContains(
            response, '<span class="competition-rsvp-student">Test Student</span>'
        )
        self.assertContains(response, "No students have responded yet.")

    def test_competition_deadline_blocks_new_yes_but_not_no_or_guardian_approval(self):
        from travel.models import TravelCompetitionRSVP

        self.event.is_competition = True
        self.event.signup_deadline = timezone.now() - timedelta(minutes=1)
        self.event.save(update_fields=["is_competition", "signup_deadline"])
        url = reverse("travel:competition_rsvp", args=[self.program.pk, self.event.pk])
        self.login_as_member(self.student_user)

        response = self.client.post(
            url, {"response": "yes", "departure": str(self.departure.pk)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(TravelSignup.objects.filter(student=self.student).exists())

        response = self.client.post(url, {"response": "no"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            TravelCompetitionRSVP.objects.get(
                student=self.student, event=self.event
            ).response,
            TravelCompetitionRSVP.NO,
        )

        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, status=TravelSignup.INTERESTED
        )
        self.login_as_member(self.parent_user)
        response = self.client.post(
            reverse("travel:signup_approve", args=[self.program.pk, signup.pk]),
            {"approval_token": signup.approval_token},
        )
        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)

    def test_competition_times_and_deadline_render_and_validate(self):
        from datetime import time

        from travel.forms import TravelEventForm

        self.login_as_member(self.lead)
        response = self.client.get(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(response, "Travel &amp; Competitions")
        payload = self.event_edit_payload()
        payload.update(
            {
                "is_competition": "on",
                "start_time": "10:00",
                "end_time": "09:00",
                "end_date": payload["start_date"],
                "signup_deadline": f"{payload['start_date']}T08:00",
            }
        )
        form = TravelEventForm(payload, instance=self.event)
        self.assertFalse(form.is_valid())
        self.assertIn("end_time", form.errors)

        payload["end_time"] = "12:00"
        form = TravelEventForm(payload, instance=self.event)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["start_time"], time(10, 0))

    def test_mentor_sees_trips_read_only(self):
        Fee.objects.create(
            organization=self.organization,
            program=self.program,
            name="Registration",
            amount="100.00",
        )
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="350.00",
            balance_effective_date=timezone.localdate(),
            permission_acknowledged=True,
        )
        Payment.objects.create(
            organization=self.organization,
            student=self.student,
            program=self.program,
            amount="400.00",
            paid_on=timezone.localdate(),
        )
        self.login_as_member(self.mentor_user)
        url = reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["can_manage"])
        self.assertFalse(resp.context["can_add"])
        self.assertFalse(resp.context["can_edit"])
        html = resp.content.decode()
        self.assertNotIn(">Edit</a>", html)
        self.assertNotIn(">Delete</a>", html)
        self.assertNotIn("Add Event", html)
        self.assertIn("Student Sign-ups", html)
        self.assertIn(self.student.display_name, html)
        self.assertIn(signup.get_status_display(), html)
        self.assertIn(self.departure.display_label, html)
        self.assertNotIn("Payment status", html)
        self.assertNotIn("$50.00 due", html)
        self.assertNotIn("Trip charge: $350.00", html)
        self.assertNotIn("Approved cost: $350.00", html)
        self.assertNotIn("Permission form acknowledged", html)
        self.assertNotIn("Outstanding trip requirements", html)
        self.assertNotIn(">Withdraw</button>", html)
        self.assertNotIn("Add a student", html)
        self.assertNotIn("Add a mentor", html)
        self.assertRegex(
            html,
            r'(?s)<section class="card shadow-sm mt-3" '
            r'aria-labelledby="mentor-signups-title">.*?'
            r"Mentors are welcome to come along as chaperones:",
        )

        create_url = reverse("travel:event_create", args=[self.program.id])
        edit_url = reverse("travel:event_edit", args=[self.program.id, self.event.id])
        for url in (create_url, edit_url):
            self.assertEqual(self.client.get(url).status_code, 302)
            self.assertEqual(self.client.post(url, {}).status_code, 302)

        self.event.refresh_from_db()
        self.assertEqual(self.event.name, "Competition Trip")

    def test_trip_list_links_to_single_event_detail_for_each_role(self):
        second_event = TravelEvent.objects.create(
            program=self.program,
            name="Second Invitational",
            start_date=timezone.localdate() + timedelta(days=45),
            end_date=timezone.localdate() + timedelta(days=46),
        )
        list_url = reverse("travel:event_list", args=[self.program.pk])

        for username in ("lead", "mentor", "student", "parent"):
            with self.subTest(username=username):
                self.login_as_username(username)
                response = self.client.get(list_url)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertIn(self.event.name, html)
                self.assertIn(second_event.name, html)
                self.assertContains(
                    response,
                    reverse(
                        "travel:event_detail", args=[self.program.pk, self.event.pk]
                    ),
                )
                self.assertNotIn("Trip details and actions", html)
                for selected_event, other_event in (
                    (self.event, second_event),
                    (second_event, self.event),
                ):
                    detail_response = self.client.get(
                        reverse(
                            "travel:event_detail",
                            args=[self.program.pk, selected_event.pk],
                        )
                    )
                    self.assertEqual(detail_response.status_code, 200)
                    self.assertContains(
                        detail_response,
                        '<section class="travel-event-details mt-3"',
                    )
                    self.assertContains(detail_response, "Trip details and actions")
                    self.assertContains(detail_response, selected_event.name)
                    self.assertNotContains(detail_response, other_event.name)
                    self.assertNotContains(
                        detail_response, '<details class="travel-event-details'
                    )
                    self.assertNotContains(
                        detail_response, '<details class="past-trips-disclosure"'
                    )
                    self.assertNotContains(detail_response, "Upcoming Events")
                    self.assertNotContains(detail_response, "Travel History")
                    self.assertNotContains(detail_response, "Past trips (")
                    self.assertNotContains(
                        detail_response, "No upcoming events have been posted yet."
                    )

    def test_past_trip_follow_up_is_limited_to_each_viewers_role(self):
        today = timezone.localdate()
        self.event.start_date = today - timedelta(days=10)
        self.event.end_date = today - timedelta(days=8)
        self.event.save(update_fields=("start_date", "end_date"))
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        completed_event = TravelEvent.objects.create(
            program=self.program,
            name="Completed Past Trip",
            start_date=today - timedelta(days=20),
            end_date=today - timedelta(days=18),
        )
        TravelSignup.objects.create(
            student=self.student,
            event=completed_event,
            status=TravelSignup.APPROVED,
        )
        list_url = reverse("travel:event_list", args=[self.program.pk])
        detail_url = reverse(
            "travel:event_detail", args=[self.program.pk, self.event.pk]
        )

        for username, should_flag in (
            ("lead", True),
            ("mentor", False),
            ("student", True),
            ("parent", True),
        ):
            with self.subTest(username=username):
                self.login_as_username(username)
                response = self.client.get(list_url)
                self.assertEqual(response.status_code, 200)
                past_events = {
                    event.pk: event for event in response.context["past_events"]
                }
                self.assertEqual(
                    past_events[self.event.pk].viewer_past_trip_needs_attention,
                    should_flag,
                )
                self.assertFalse(
                    past_events[completed_event.pk].viewer_past_trip_needs_attention
                )
                self.assertEqual(
                    response.context["past_trip_attention_count"],
                    int(should_flag),
                )
                html = response.content.decode()
                self.assertIn(' <details class="past-trips-disclosure">', html)
                self.assertIn(self.event.name, html)
                self.assertIn(completed_event.name, html)
                self.assertEqual("Follow-up needed" in html, should_flag)
                detail_response = self.client.get(detail_url)
                self.assertEqual(detail_response.status_code, 200)
                detail_html = detail_response.content.decode()
                self.assertIn(f'id="past-trip-{self.event.pk}"', detail_html)
                self.assertNotIn(completed_event.name, detail_html)
                self.assertNotIn('<details class="travel-event-details', detail_html)
                self.assertNotIn('<details class="past-trips-disclosure"', detail_html)
                self.assertNotIn("Travel History", detail_html)
                self.assertNotIn("Past trips (", detail_html)
                self.assertNotIn(
                    "No upcoming events have been posted yet.", detail_html
                )
                if username == "lead":
                    self.assertIn(
                        f'id="past-trip-readiness-{self.event.pk}"', detail_html
                    )
                elif username == "parent":
                    self.assertIn(
                        f'id="past-trip-parent-signup-{signup.pk}"', detail_html
                    )
                    self.assertIn(
                        reverse(
                            "travel:signup_approve",
                            args=[self.program.pk, signup.pk],
                        ),
                        detail_html,
                    )
                elif username == "student":
                    self.assertIn(
                        f'id="past-trip-student-signup-{signup.pk}"', detail_html
                    )
                    self.assertIn("Your sign-up", detail_html)
                else:
                    self.assertNotIn(
                        f'id="past-trip-readiness-{self.event.pk}"', detail_html
                    )
                    self.assertNotIn('id="past-trip-parent-signup-', detail_html)
                    self.assertNotIn('id="past-trip-student-signup-', detail_html)

    def test_upcoming_trip_details_are_visible_for_affected_roles(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        url = reverse("travel:event_detail", args=[self.program.pk, self.event.pk])

        for username in ("lead", "parent", "student"):
            with self.subTest(username=username):
                self.login_as_username(username)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response,
                    '<section class="travel-event-details mt-3"',
                )
                self.assertContains(response, "Trip details and actions")
                self.assertNotContains(response, '<details class="travel-event-details')
                self.assertNotContains(
                    response, '<details class="past-trips-disclosure"'
                )
                if username == "lead":
                    self.assertContains(response, "0 of 1 active sign-up ready")
                    self.assertContains(response, "1 need follow-up")
                elif username == "parent":
                    self.assertContains(
                        response,
                        reverse(
                            "travel:signup_approve",
                            args=[self.program.pk, signup.pk],
                        ),
                    )

    def test_student_roster_groups_statuses_then_sorts_students_by_name(self):
        signup_data = [
            ("Zoe", "Zulu", "Zara", TravelSignup.APPROVED),
            ("Amy", "Alpha", "", TravelSignup.APPROVED),
            ("Ivy", "Beta", "Bea", TravelSignup.INTERESTED),
            ("Ben", "Alpha", "", TravelSignup.INTERESTED),
            ("Eve", "Zulu", "", TravelSignup.DECLINED),
            ("Drew", "Alpha", "", TravelSignup.DECLINED),
            ("Will", "Withdrawn", "", TravelSignup.WITHDRAWN),
        ]
        for legal_first_name, last_name, preferred_first_name, status in signup_data:
            student = Student.objects.create(
                organization=self.organization,
                legal_first_name=legal_first_name,
                preferred_first_name=preferred_first_name,
                last_name=last_name,
                school=self.school,
                graduation_year=2027,
            )
            TravelSignup.objects.create(
                student=student,
                event=self.event,
                status=status,
            )

        expected_statuses = (
            TravelSignup.APPROVED,
            TravelSignup.INTERESTED,
            TravelSignup.DECLINED,
            TravelSignup.WITHDRAWN,
        )
        expected_names = (
            "Amy Alpha",
            "Zara Zulu",
            "Bea Beta",
            "Ben Alpha",
            "Drew Alpha",
            "Eve Zulu",
            "Will Withdrawn",
        )
        for username in ("lead", "mentor"):
            self.login_as_username(username)
            response = self.client.get(
                reverse("travel:event_detail", args=[self.program.id, self.event.pk])
            )
            self.assertEqual(response.status_code, 200, msg=username)
            html = response.content.decode()
            roster_section_start = html.index('aria-labelledby="student-signups-title"')
            roster_section_end = html.index("</section>", roster_section_start)
            roster_section = html[roster_section_start:roster_section_end]
            roster_start = roster_section.index(
                '<div class="student-signup-status-group'
            )
            roster_html = roster_section[roster_start:]

            group_order = [
                roster_html.index(f'data-status="{status}"')
                for status in expected_statuses
            ]
            self.assertEqual(group_order, sorted(group_order), msg=username)
            for heading in ("Parent Approved", "Interested", "Declined", "Withdrawn"):
                self.assertIn(heading, roster_html)

            name_order = [roster_html.index(name) for name in expected_names]
            self.assertEqual(name_order, sorted(name_order), msg=username)

    def test_student_roster_groups_statuses_then_departures(self):
        duplicate_departure = TravelDeparture.objects.create(
            event=self.event,
            label=self.departure.label,
            leave_date=self.departure.leave_date,
        )
        signup_data = [
            ("Zoe", "Approved", TravelSignup.APPROVED, self.departure),
            ("Amy", "Approved", TravelSignup.APPROVED, self.departure),
            ("Cory", "Approved", TravelSignup.APPROVED, duplicate_departure),
            ("Noah", "Approved", TravelSignup.APPROVED, None),
            ("Eli", "Interested", TravelSignup.INTERESTED, self.departure),
            ("Bea", "Interested", TravelSignup.INTERESTED, self.departure),
            ("Tina", "Interested", TravelSignup.INTERESTED, duplicate_departure),
            ("Ari", "Interested", TravelSignup.INTERESTED, None),
        ]
        for first_name, last_name, status, departure in signup_data:
            student = Student.objects.create(
                organization=self.organization,
                legal_first_name=first_name,
                last_name=last_name,
                school=self.school,
                graduation_year=2027,
            )
            TravelSignup.objects.create(
                student=student,
                event=self.event,
                departure=departure,
                status=status,
            )

        for username in ("lead", "mentor"):
            with self.subTest(username=username):
                self.login_as_username(username)
                response = self.client.get(
                    reverse(
                        "travel:event_detail", args=[self.program.id, self.event.pk]
                    )
                )
                self.assertEqual(response.status_code, 200, msg=username)
                event = response.context["upcoming_events"][0]
                status_groups = event.signup_status_groups
                self.assertEqual(
                    [group["grouper"] for group in status_groups],
                    [TravelSignup.APPROVED, TravelSignup.INTERESTED],
                )
                self.assertEqual(
                    [
                        [
                            signup.student.display_name
                            for signup in departure_group["list"]
                        ]
                        for departure_group in status_groups[0]["departure_groups"]
                    ],
                    [
                        ["Amy Approved", "Zoe Approved"],
                        ["Cory Approved"],
                        ["Noah Approved"],
                    ],
                )
                self.assertEqual(
                    [
                        (
                            departure_group["departure"].pk
                            if departure_group["departure"]
                            else None
                        )
                        for departure_group in status_groups[0]["departure_groups"]
                    ],
                    [self.departure.pk, duplicate_departure.pk, None],
                )
                self.assertEqual(
                    [
                        [
                            signup.student.display_name
                            for signup in departure_group["list"]
                        ]
                        for departure_group in status_groups[1]["departure_groups"]
                    ],
                    [
                        ["Bea Interested", "Eli Interested"],
                        ["Tina Interested"],
                        ["Ari Interested"],
                    ],
                )
                self.assertTrue(
                    all(
                        not signup.readiness_action_labels
                        for signup in status_groups[0]["list"]
                    )
                )
                html = response.content.decode()
                sort_script_nonce = re.search(
                    r'<script src="/static/js/travel_roster_sort\.js" nonce="([^"]+)"></script>',
                    html,
                )
                self.assertIsNotNone(sort_script_nonce, msg=username)
                self.assertIn(
                    f"'nonce-{sort_script_nonce.group(1)}'",
                    response.headers["Content-Security-Policy"],
                    msg=username,
                )
                roster_start = html.index('aria-labelledby="student-signups-title"')
                roster_end = html.index("</section>", roster_start)
                roster_html = html[roster_start:roster_end]
                for status_group in status_groups:
                    signup_row_positions = [
                        roster_html.index(f'id="travel-signup-{signup.pk}"')
                        for signup in status_group["list"]
                    ]
                    self.assertEqual(
                        signup_row_positions,
                        sorted(signup_row_positions),
                        msg=username,
                    )
                self.assertIn('aria-label="Sort student sign-ups"', roster_html)
                self.assertIn('option value="name"', roster_html)
                self.assertIn('option value="departure"', roster_html)
                if username == "lead":
                    self.assertIn('option value="payment"', roster_html)
                    self.assertIn("data-payment-rank=", roster_html)
                else:
                    self.assertNotIn('option value="payment"', roster_html)
                    self.assertNotIn("data-payment-rank=", roster_html)
                self.assertIn(f'data-departure="{self.departure.pk}"', roster_html)
                self.assertIn(f'data-departure="{duplicate_departure.pk}"', roster_html)
                self.assertIn('data-departure="none"', roster_html)
                self.assertIn(
                    '<table class="table table-sm align-middle mb-0">', roster_html
                )
                self.assertIn('<th scope="col">Student</th>', roster_html)
                self.assertIn('<th scope="col">What\'s missing</th>', roster_html)
                self.assertIn('<th scope="col">Signed form</th>', roster_html)
                self.assertIn('role="region"', roster_html)
                self.assertNotIn("Interested (awaiting parent approval)", roster_html)
                self.assertNotIn("Guardian approval: Pending", roster_html)
                self.assertIn("<td>Bus 1</td>", roster_html)
                self.assertNotIn("<td>Bus 1 -", roster_html)
                self.assertIn(
                    'student-signup-status-group mb-4 mt-4" data-status="interested"',
                    roster_html,
                )
                self.assertIn("No departure selected", roster_html)
                self.assertNotIn("Tracked readiness:", roster_html)
                self.assertNotIn("Outstanding trip requirements", roster_html)
                if username == "lead":
                    self.assertIn("Lead follow-up:", roster_html)
                    self.assertIn(
                        'class="alert alert-warning text-dark py-2 px-3 small mt-2 mb-0"',
                        roster_html,
                    )
                    self.assertNotIn("text-warning mt-1", roster_html)
                    lead_signup = status_groups[0]["departure_groups"][0]["list"][0]
                    self.assertIn(
                        f'data-bs-target="#signup-edit-modal-{lead_signup.pk}"',
                        roster_html,
                    )
                    self.assertIn(
                        f'id="signup-edit-modal-{lead_signup.pk}"', roster_html
                    )
                    self.assertNotIn("signup-management-disclosure", roster_html)
                    self.assertIn(
                        reverse(
                            "travel:signup_departure",
                            args=[self.program.pk, lead_signup.pk],
                        ),
                        roster_html,
                    )
                    for signup in (
                        status_groups[0]["departure_groups"][0]["list"][0],
                        status_groups[1]["departure_groups"][0]["list"][0],
                    ):
                        row_start = roster_html.index(f'id="travel-signup-{signup.pk}"')
                        row_end = roster_html.index("</tr>", row_start)
                        row_content = roster_html[row_start:row_end]
                        self.assertLess(
                            row_content.index(signup.student.display_name),
                            row_content.index(
                                reverse(
                                    "travel:signup_withdraw",
                                    args=[self.program.pk, signup.pk],
                                )
                            ),
                        )
                else:
                    self.assertNotIn("Lead follow-up:", roster_html)

    def test_mentor_without_trip_read_permission_cannot_view_trips(self):
        from programs.models import RolePermission

        RolePermission.objects.update_or_create(
            organization=self.organization,
            role="Mentor",
            section="travel_details",
            defaults={"can_read": False, "can_write": False},
        )
        self.login_as_member(self.mentor_user)

        urls = (
            reverse("travel:event_list", args=[self.program.id]),
            reverse("travel:event_detail", args=[self.program.id, self.event.pk]),
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_students_and_parents_do_not_see_the_full_student_roster(self):
        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
        )
        other_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Other",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        TravelSignup.objects.create(
            student=other_student,
            event=self.event,
            status=TravelSignup.APPROVED,
        )

        urls = (
            reverse("travel:event_list", args=[self.program.id]),
            reverse("travel:event_detail", args=[self.program.id, self.event.pk]),
        )
        for username in ("student", "parent"):
            self.login_as_username(username)
            for url in urls:
                with self.subTest(username=username, url=url):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, 200, msg=username)
                    html = response.content.decode()
                    self.assertNotIn("Student Sign-ups", html, msg=username)
                    self.assertNotIn(other_student.display_name, html, msg=username)
                    self.assertNotIn(
                        "Outstanding trip requirements", html, msg=username
                    )

    def test_lead_roster_shows_outstanding_trip_requirements(self):
        self.event.permission_form = "travel/forms/blank.pdf"
        self.event.requires_departure = True
        self.event.save()
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)
        url = reverse("travel:event_detail", args=[self.program.id, self.event.pk])

        response = self.client.get(url)
        self.assertNotContains(response, "Outstanding trip requirements")
        self.assertNotContains(response, "Guardian approval: Pending")
        self.assertContains(response, "Signed permission form")
        self.assertContains(response, "Departure: Needed")
        self.assertContains(response, "Travel readiness")
        self.assertContains(response, "0 of 1 active sign-up ready")
        self.assertContains(response, f'id="travel-signup-{signup.pk}"')

        signup.status = TravelSignup.APPROVED
        signup.departure = self.departure
        signup.permission_acknowledged = True
        signup.save()
        response = self.client.get(url)
        self.assertContains(response, "Signed permission form")
        self.assertNotContains(response, "Guardian approval: Approved")
        self.assertNotContains(response, "Departure: Needed")
        self.assertNotContains(response, "Guardian approval: Pending")
        self.assertContains(response, "0 of 1 active sign-up ready")

        self.event.permission_form = ""
        self.event.requires_departure = False
        self.event.save()
        signup.departure = None
        signup.permission_acknowledged = False
        signup.save()
        response = self.client.get(url)
        self.assertNotContains(response, "No outstanding tracked trip requirements")
        self.assertNotContains(response, "Signed permission form: Current")
        self.assertNotContains(response, "Departure: Needed")
        self.assertNotContains(response, "Signed permission form: Needed")
        self.assertContains(response, "1 of 1 active sign-up ready")

        for status in (TravelSignup.DECLINED, TravelSignup.WITHDRAWN):
            signup.status = status
            signup.save()
            with self.subTest(status=status):
                response = self.client.get(url)
                self.assertNotContains(response, "Outstanding trip requirements")
                self.assertNotContains(
                    response, "No outstanding tracked trip requirements"
                )
                self.assertNotContains(response, "1 ready of 1 active sign-up")

    def test_family_readiness_is_visible_for_past_active_signups(self):
        past_date = timezone.localdate() - timedelta(days=2)
        past_event = TravelEvent.objects.create(
            program=self.program,
            name="Past Competition",
            start_date=past_date,
            end_date=past_date,
            requires_departure=True,
        )
        TravelSignup.objects.create(
            student=self.student,
            event=past_event,
            status=TravelSignup.INTERESTED,
        )
        url = reverse("travel:event_detail", args=[self.program.pk, past_event.pk])

        for username in ("student", "parent"):
            with self.subTest(username=username):
                self.login_as_username(username)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Past Competition")
                self.assertContains(response, "Guardian approval: Pending")
                self.assertContains(response, "Departure: Needed")

    def test_past_trip_outstanding_signups_are_sorted_by_display_name(self):
        past_date = timezone.localdate() - timedelta(days=2)
        past_event = TravelEvent.objects.create(
            program=self.program,
            name="Past Competition",
            start_date=past_date,
            end_date=past_date,
            requires_departure=True,
        )
        signup_data = [
            ("Zoe", "Zulu", "Zara", TravelSignup.APPROVED),
            ("Amy", "Alpha", "", TravelSignup.APPROVED),
            ("Ivy", "Beta", "Bea", TravelSignup.INTERESTED),
            ("Ben", "Alpha", "", TravelSignup.INTERESTED),
        ]
        for legal_first_name, last_name, preferred_first_name, status in signup_data:
            student = Student.objects.create(
                organization=self.organization,
                legal_first_name=legal_first_name,
                preferred_first_name=preferred_first_name,
                last_name=last_name,
                school=self.school,
                graduation_year=2027,
            )
            TravelSignup.objects.create(
                student=student,
                event=past_event,
                status=status,
            )
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, past_event.pk])
        )

        self.assertEqual(response.status_code, 200)
        event = response.context["past_events"][0]
        self.assertEqual(event.pk, past_event.pk)
        self.assertEqual(
            [
                signup.student.display_name
                for signup in event.travel_outstanding_signups
            ],
            ["Amy Alpha", "Bea Beta", "Ben Alpha", "Zara Zulu"],
        )

    def test_dashboard_shows_independent_readiness_only_for_local_signup(self):
        self.event.permission_form = "travel/forms/blank.pdf"
        self.event.requires_departure = True
        self.event.save()
        TravelSignup.objects.create(student=self.student, event=self.event)

        foreign_organization = Organization.objects.create(
            name="Foreign Dashboard Travel", subdomain="foreign-dashboard-travel"
        )
        foreign_event = TravelEvent.objects.create(
            organization=foreign_organization,
            program=self.program,
            name="Foreign Competition",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
            permission_form="travel/forms/foreign-blank.pdf",
            requires_departure=True,
        )
        TravelSignup.objects.create(
            organization=foreign_organization,
            student=self.student,
            event=foreign_event,
        )

        for username in ("student", "parent"):
            with self.subTest(username=username):
                self.login_as_username(username)
                response = self.client.get(reverse("profile_dashboard"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Guardian approval: Pending")
                self.assertContains(response, "Signed permission form: Needed")
                self.assertContains(response, "Departure: Needed")
                self.assertNotContains(response, "Foreign Competition")

    def test_student_highlights_prefetch_readiness_for_multiple_signups(self):
        from travel.utils import get_student_travel_highlights

        self.student.organization = self.organization
        self.event.permission_form = "travel/forms/blank.pdf"
        self.event.save(update_fields=["permission_form"])
        TravelSignup.objects.create(student=self.student, event=self.event)
        second_event = TravelEvent.objects.create(
            program=self.program,
            name="Second Competition",
            start_date=self.event.start_date + timedelta(days=10),
            end_date=self.event.end_date + timedelta(days=10),
            permission_form="travel/forms/blank.pdf",
        )
        TravelSignup.objects.create(student=self.student, event=second_event)

        with self.assertNumQueries(4):
            signups = get_student_travel_highlights(self.student, self.program)
            readiness = [signup.readiness_requirements for signup in signups]

        self.assertEqual(len(signups), 2)
        self.assertTrue(
            all("Guardian approval" in [r["label"] for r in row] for row in readiness)
        )

    def test_mentor_with_trip_write_can_edit_but_not_manage_rosters_or_delete(self):
        from programs.models import RolePermission

        RolePermission.objects.update_or_create(
            organization=self.organization,
            role="Mentor",
            section="travel_details",
            defaults={"can_read": True, "can_write": True},
        )
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
            status=TravelSignup.INTERESTED,
        )
        self.login_as_member(self.mentor_user)

        detail_url = reverse(
            "travel:event_detail", args=[self.program.id, self.event.pk]
        )
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_add"])
        self.assertTrue(response.context["can_edit"])
        self.assertFalse(response.context["can_manage"])
        html = response.content.decode()
        self.assertIn(">Edit</a>", html)
        self.assertNotIn(">Delete</a>", html)
        self.assertIn("Student Sign-ups", html)
        self.assertIn(self.student.display_name, html)
        self.assertIn('data-status="interested"', html)
        self.assertIn(">Interested</h5>", html)
        self.assertIn('<table class="table table-sm align-middle mb-0">', html)
        self.assertNotIn(signup.get_status_display(), html)
        self.assertNotIn("Add a student", html)
        self.assertNotIn(">Withdraw</button>", html)
        self.assertNotIn("Add a mentor", html)

        create_url = reverse("travel:event_create", args=[self.program.id])
        edit_url = reverse("travel:event_edit", args=[self.program.id, self.event.id])
        self.assertEqual(self.client.get(create_url).status_code, 200)
        self.assertEqual(self.client.get(edit_url).status_code, 200)

        payload = self.event_edit_payload()
        payload["name"] = "Mentor Updated Trip"
        response = self.client.post(edit_url, payload)
        self.assertEqual(response.status_code, 302)
        self.event.refresh_from_db()
        self.assertEqual(self.event.name, "Mentor Updated Trip")
        delete_url = reverse(
            "travel:event_delete", args=[self.program.id, self.event.id]
        )
        self.assertEqual(self.client.get(delete_url).status_code, 302)
        self.event.refresh_from_db()
        self.assertEqual(self.event.name, "Mentor Updated Trip")

    def test_mentor_trip_roster_omits_inconsistent_organization_links(self):
        other_organization = Organization.objects.create(
            name="Travel Beta",
            subdomain="travel-beta",
        )
        foreign_event = TravelEvent.objects.create(
            organization=other_organization,
            program=self.program,
            name="Foreign Trip",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=other_organization,
            event=foreign_event,
            label="Foreign Bus",
            leave_date=self.departure.leave_date,
        )
        foreign_student = Student.objects.create(
            organization=other_organization,
            legal_first_name="Foreign",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Student.objects.create(
            organization=self.organization,
            legal_first_name="Wrong Departure",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        wrong_departure_student = Student.objects.get(
            legal_first_name="Wrong Departure"
        )
        misowned_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Wrong Signup Owner",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        TravelSignup.objects.create(
            organization=self.organization,
            student=foreign_student,
            event=self.event,
            departure=self.departure,
        )
        TravelSignup.objects.create(
            organization=self.organization,
            student=wrong_departure_student,
            event=self.event,
            departure=foreign_departure,
        )
        TravelSignup.objects.create(
            organization=other_organization,
            student=misowned_student,
            event=self.event,
            departure=self.departure,
        )

        self.login_as_member(self.mentor_user)
        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        event = response.context["events"][0]
        self.assertEqual(list(event.signups.all()), [])

    def test_mentor_with_trip_write_cannot_manage_student_signups(self):
        from programs.models import RolePermission

        RolePermission.objects.update_or_create(
            organization=self.organization,
            role="Mentor",
            section="travel_details",
            defaults={"can_read": True, "can_write": True},
        )
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        self.login_as_member(self.mentor_user)

        add_url = reverse("travel:signup", args=[self.program.id, self.event.id])
        self.client.post(
            add_url,
            {"student": self.student.pk, "departure": self.departure.pk},
        )
        self.assertEqual(
            TravelSignup.objects.filter(event=self.event).count(),
            1,
        )

        withdraw_url = reverse(
            "travel:signup_withdraw", args=[self.program.id, signup.pk]
        )
        self.client.post(withdraw_url)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_membership_lead_sees_trip_management_controls(self):
        self.login_as_member(self.lead)
        url = reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["can_manage"])
        self.assertTrue(resp.context["can_add"])
        html = resp.content.decode()
        self.assertIn("Add Event", html)
        self.assertIn(">Edit</a>", html)
        self.assertIn(">Delete</a>", html)
        self.assertIn("Add a mentor", html)

    def test_lead_trip_rosters_and_add_forms_are_grouped_in_cards(self):
        self.event.permission_form = "travel/forms/blank.pdf"
        self.event.save(update_fields=["permission_form"])
        second_departure = TravelDeparture.objects.create(
            event=self.event,
            label="Bus 2",
            leave_date=self.departure.leave_date,
        )
        student_signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
        )
        student_signup.cost_items.add(self.van)
        unrecorded_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Unrecorded",
            last_name="Cost",
            school=self.school,
            graduation_year=2027,
        )
        TravelSignup.objects.create(
            student=unrecorded_student,
            event=self.event,
            status=TravelSignup.APPROVED,
        )
        parent = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Alex",
            last_name="Chaperone",
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=parent,
            student=self.student,
        )
        chaperone_signup = TravelParentChaperoneSignup.objects.create(
            organization=self.organization,
            adult=parent,
            event=self.event,
            departure=second_departure,
        )
        mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Casey",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )
        mentor_signup = TravelMentorSignup.objects.create(
            organization=self.organization,
            adult=mentor,
            event=self.event,
            departure=self.departure,
        )
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()

        def get_card_contents(card_id):
            match = re.search(
                rf'<section class="card shadow-sm mt-3" '
                rf'aria-labelledby="{card_id}">(.*?)</section>',
                page,
                re.DOTALL,
            )
            self.assertIsNotNone(match, f"Missing participant card {card_id}")
            return match.group(1)

        student_card = get_card_contents("student-signups-title")
        parent_card = get_card_contents("parent-chaperones-title")
        mentor_card = get_card_contents("mentor-signups-title")

        self.assertIn("Test Student", student_card)
        self.assertIn("Add a student", student_card)
        self.assertIn("Bus 2", student_card)
        self.assertIn(f'id="id_departure_{self.event.pk}"', student_card)
        self.assertIn('<th scope="col">Student</th>', student_card)
        self.assertIn('<th scope="col">Cost</th>', student_card)
        self.assertIn('<th scope="col">Departure</th>', student_card)
        self.assertIn('<th scope="col">Actions</th>', student_card)
        self.assertIn("$350.00", student_card)
        self.assertIn("Hotel ($300.00)", student_card)
        self.assertIn("Van ($50.00)", student_card)
        self.assertNotIn("Not recorded", student_card)
        self.assertRegex(student_card, r"<td>Bus 1</td>")
        self.assertIn('data-bs-toggle="modal"', student_card)
        self.assertIn(f'id="signup-edit-modal-{student_signup.pk}"', student_card)
        self.assertIn("Upload signed permission form", student_card)
        self.assertNotIn("Forms and departure", student_card)
        self.assertIn("Alex Chaperone", parent_card)
        self.assertIn("Add a parent", parent_card)
        self.assertIn("Bus 2", parent_card)
        self.assertIn('<table class="table table-sm align-middle mb-0">', parent_card)
        self.assertIn('<th scope="col">Parent chaperone</th>', parent_card)
        self.assertIn('<th scope="col">Departure</th>', parent_card)
        self.assertIn(
            reverse(
                "travel:chaperone_remove",
                args=[self.program.pk, chaperone_signup.pk],
            ),
            parent_card,
        )
        self.assertRegex(
            parent_card,
            r'(?s)<select name="departure"[^>]*>.*?<option[^>]*>Bus 2',
        )
        self.assertIn("Casey Mentor", mentor_card)
        self.assertIn("Add a mentor", mentor_card)
        self.assertIn("Bus 2", mentor_card)
        self.assertIn('<table class="table table-sm align-middle mb-0">', mentor_card)
        self.assertIn('<th scope="col">Mentor</th>', mentor_card)
        self.assertIn('<th scope="col">Actions</th>', mentor_card)
        self.assertNotIn('<th scope="col">Role</th>', mentor_card)
        self.assertRegex(mentor_card, r"<td>Bus 1</td>")
        self.assertIn(
            reverse("travel:mentor_remove", args=[self.program.pk, mentor_signup.pk]),
            mentor_card,
        )
        self.assertIn("Remove", mentor_card)
        self.assertIn(f'name="mentor-{self.event.pk}-departure"', mentor_card)
        self.assertLess(
            page.index("student-signups-title"), page.index("parent-chaperones-title")
        )
        self.assertLess(
            page.index("parent-chaperones-title"), page.index("mentor-signups-title")
        )

        self.login_as_member(self.mentor_user)
        mentor_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertEqual(mentor_response.status_code, 200)
        mentor_page = mentor_response.content.decode()
        self.assertNotIn('<th scope="col">Cost</th>', mentor_page)
        self.assertNotIn("Current included items:", mentor_page)
        self.assertNotIn("$350.00", mentor_page)

    def test_lead_sees_empty_student_parent_and_mentor_cards(self):
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        for card_id, action in (
            ("student-signups-title", "Add a student"),
            ("parent-chaperones-title", "Add a parent"),
            ("mentor-signups-title", "Add a mentor"),
        ):
            match = re.search(
                rf'<section class="card shadow-sm mt-3" '
                rf'aria-labelledby="{card_id}">(.*?)</section>',
                page,
                re.DOTALL,
            )
            self.assertIsNotNone(match, f"Missing participant card {card_id}")
            self.assertIn(action, match.group(1))

    def test_edit_form_groups_trip_fields_into_sections(self):
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        for heading in (
            "Event details",
            "Location",
            "Plans and details",
            "Permission form",
        ):
            self.assertIn(heading, page)

    def test_trip_form_places_location_and_dates_in_paired_columns(self):
        self.login_as_member(self.lead)
        urls = (
            reverse("travel:event_create", args=[self.program.pk]),
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
        )

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                trip_details = response.content.decode().split("</section>", 1)[0]
                fields = re.findall(
                    r'<div class="col-md-6">\s*<label for="id_([^"]+)"',
                    trip_details,
                )
                self.assertEqual(
                    fields,
                    [
                        "name",
                        "location_name",
                        "start_date",
                        "end_date",
                        "start_time",
                        "end_time",
                        "signup_deadline",
                    ],
                )

    def test_edit_notifies_approved_student_and_guardian_of_cost_change(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="300.00",
            balance_effective_date=self.event.start_date,
        )
        signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn("alert-info", page)
        self.assertIn("Trip updated.", page)
        self.assertIn("Email updates are limited to changes affecting trip plans", page)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(signup.approved_total, None)
        self.assertEqual(signup.balance_amount, Decimal("425.00"))
        audit_entry = AuditLog.objects.get(
            organization=self.organization,
            event="TRAVEL_CHARGE_UPDATED",
            resource_type="TravelSignup",
            resource_id=str(signup.pk),
        )
        self.assertEqual(audit_entry.before["balance_amount"], "300.00")
        self.assertEqual(audit_entry.before["approved_total"], "350.00")
        self.assertEqual(audit_entry.after["balance_amount"], "425.00")
        self.assertEqual(len(mail.outbox), 2)
        recipients = {message.to[0] for message in mail.outbox}
        self.assertEqual(recipients, {"student@example.com", "parent@example.com"})
        for message in mail.outbox:
            self.assertIn("425.00", message.body)
            self.assertIn("300.00", message.body)
            self.assertIn("approval", message.body.lower())

    def test_cost_repricing_locks_only_signups_with_nullable_departures(self):
        direct_signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
            balance_amount="300.00",
        )
        direct_signup.cost_items.set([self.hotel])
        departed_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Departed",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        departure_signup = TravelSignup.objects.create(
            student=departed_student,
            event=self.event,
            departure=self.departure,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
            balance_amount="300.00",
        )
        departure_signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        original_select_for_update = QuerySet.select_for_update
        lock_scopes = []

        def capture_select_for_update(queryset, *args, **kwargs):
            if queryset.model is TravelSignup:
                lock_scopes.append(kwargs.get("of"))
            return original_select_for_update(queryset, *args, **kwargs)

        with patch.object(QuerySet, "select_for_update", capture_select_for_update):
            with self.captureOnCommitCallbacks(execute=False):
                response = self.client.post(
                    reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                    payload,
                )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(lock_scopes, [("self",)])
        for signup in (direct_signup, departure_signup):
            signup.refresh_from_db()
            self.assertEqual(signup.status, TravelSignup.INTERESTED)
            self.assertIsNone(signup.approved_total)
            self.assertEqual(signup.balance_amount, Decimal("425.00"))

    def test_trip_cost_update_emails_keep_each_student_total_private(self):
        first_signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
            balance_amount="300.00",
        )
        first_signup.cost_items.set([self.hotel])

        second_student_user = User.objects.create_user(
            username="second-student",
            email="second-student@example.com",
        )
        second_student = Student.objects.create(
            organization=self.organization,
            user=second_student_user,
            legal_first_name="Second",
            last_name="Student",
            personal_email="second-student@example.com",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            organization=self.organization,
            student=second_student,
            program=self.program,
            active=True,
        )
        second_parent = Adult.objects.create(
            organization=self.organization,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="second-parent@example.com",
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=second_parent,
            student=second_student,
        )
        second_signup = TravelSignup.objects.create(
            organization=self.organization,
            student=second_student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="350.00",
            balance_amount="350.00",
        )
        second_signup.cost_items.set([self.hotel, self.van])

        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        messages_by_recipient = {message.to[0]: message.body for message in mail.outbox}
        self.assertEqual(
            set(messages_by_recipient),
            {
                "student@example.com",
                "parent@example.com",
                "second-student@example.com",
                "second-parent@example.com",
            },
        )
        for recipient in ("student@example.com", "parent@example.com"):
            self.assertIn("300.00", messages_by_recipient[recipient])
            self.assertIn("425.00", messages_by_recipient[recipient])
            self.assertNotIn("350.00", messages_by_recipient[recipient])
            self.assertNotIn("475.00", messages_by_recipient[recipient])
        for recipient in ("second-student@example.com", "second-parent@example.com"):
            self.assertIn("350.00", messages_by_recipient[recipient])
            self.assertIn("475.00", messages_by_recipient[recipient])
            self.assertNotIn("300.00", messages_by_recipient[recipient])
            self.assertNotIn("425.00", messages_by_recipient[recipient])

    def test_trip_edit_does_not_email_for_editorial_changes(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
            balance_amount="300.00",
        )
        signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["description"] = "Updated itinerary"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("300.00"))
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(mail.outbox, [])

    def test_cost_split_without_total_change_keeps_approval_and_sends_no_notice(self):
        self.hotel.amount = Decimal("180.00")
        self.hotel.save(update_fields=["amount"])
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="180.00",
            balance_amount="180.00",
        )
        signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "90.00"
        payload["costs-TOTAL_FORMS"] = "3"
        payload["costs-2-name"] = "Additional hotel charge"
        payload["costs-2-amount"] = "90.00"
        payload["costs-2-is_required"] = "on"
        payload["costs-2-sort_order"] = "2"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("180.00"))
        self.assertEqual(signup.balance_amount, Decimal("180.00"))
        self.assertEqual(signup.total_cost, Decimal("180.00"))
        self.assertEqual(mail.outbox, [])

    def test_trip_cost_restructuring_with_same_total_does_not_email(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            balance_amount=Decimal("350.00"),
        )
        signup.cost_items.set([self.hotel, self.van])
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "250.00"
        payload["costs-1-amount"] = "100.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.balance_amount, Decimal("350.00"))
        self.assertEqual(signup.total_cost, Decimal("350.00"))
        self.assertEqual(mail.outbox, [])

    def test_event_cost_decrease_notifies_without_reopening_approval(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            balance_amount=Decimal("350.00"),
        )
        signup.cost_items.set([self.hotel, self.van])
        payload = self.event_edit_payload()
        payload["costs-1-amount"] = "20.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.balance_amount, Decimal("320.00"))
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("350.00", message.body)
            self.assertIn("320.00", message.body)
            self.assertIn("approval is not needed again", message.body.lower())

    def test_material_trip_change_emails_participants_without_editorial_details(self):
        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("300.00"),
            balance_amount=Decimal("300.00"),
        )
        payload = self.event_edit_payload()
        payload["location_name"] = "New venue"
        payload["description"] = "Updated itinerary notes"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        for message in mail.outbox:
            self.assertIn("New venue", message.body)
            self.assertNotIn("Updated itinerary notes", message.body)

    def test_cost_change_notifies_pending_signup_of_its_new_total(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        signup.cost_items.add(self.hotel)
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_total)
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        for message in mail.outbox:
            self.assertIn("300.00", message.body)
            self.assertIn("425.00", message.body)
            self.assertIn("approval remains outstanding", message.body)

    def test_making_an_optional_fee_required_reprices_approved_signups(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
            balance_amount="300.00",
        )
        signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["costs-1-is_required"] = "on"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        self.van.refresh_from_db()
        signup.refresh_from_db()
        self.assertTrue(self.van.is_required)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(signup.balance_amount, Decimal("350.00"))
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("300.00", message.body)
            self.assertIn("350.00", message.body)

    def test_trip_edit_does_not_reprice_cross_organization_signups(self):
        other_organization = Organization.objects.create(
            name="Travel Other",
            subdomain="travel-other",
        )
        foreign_student = Student.objects.create(
            organization=other_organization,
            legal_first_name="Foreign",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        signup = TravelSignup.objects.create(
            organization=self.organization,
            student=foreign_student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
            balance_amount="300.00",
        )
        signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("300.00"))
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(mail.outbox, [])

    def test_student_signup_cannot_omit_a_required_cost(self):
        self.hotel.is_required = True
        self.hotel.save(update_fields=["is_required"])
        self.login_as_member(self.student_user)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, "Required")

        response = self.client.post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {},
        )

        self.assertEqual(response.status_code, 302)
        signup = TravelSignup.objects.get(student=self.student, event=self.event)
        self.assertEqual(list(signup.cost_items.all()), [self.hotel])
        self.assertEqual(signup.total_cost, Decimal("300.00"))

    def test_itinerary_only_edit_saves_without_sending_notification(self):
        payload = self.event_edit_payload()
        payload["description"] = "Updated itinerary"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.event.refresh_from_db()
        self.assertEqual(self.event.description, "Updated itinerary")
        self.assertEqual(mail.outbox, [])

    def test_cost_option_edit_does_not_email_adults_without_affected_students(self):
        self.mentor_user.email = "mentor@example.com"
        self.mentor_user.save(update_fields=["email"])
        self.mentor_adult.personal_email = ""
        self.mentor_adult.save(update_fields=["personal_email"])
        for model, adult in (
            (TravelMentorSignup, self.mentor_adult),
            (TravelParentChaperoneSignup, self.parent_adult),
        ):
            model.objects.create(
                organization=self.organization,
                event=self.event,
                adult=adult,
                departure=self.departure,
            )
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(mail.outbox, [])

    def test_material_edit_notifies_adults_with_profile_contacts_only(self):
        self.mentor_user.email = "login-only@example.com"
        self.mentor_user.save(update_fields=["email"])
        self.mentor_adult.personal_email = ""
        self.mentor_adult.save(update_fields=["personal_email"])
        for model, adult in (
            (TravelMentorSignup, self.mentor_adult),
            (TravelParentChaperoneSignup, self.parent_adult),
        ):
            model.objects.create(
                organization=self.organization,
                event=self.event,
                adult=adult,
                departure=self.departure,
            )
        payload = self.event_edit_payload()
        payload["location_name"] = "Updated location"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            [message.to for message in mail.outbox], [["parent@example.com"]]
        )
        self.assertIn("Updated location", mail.outbox[0].body)

    def test_edit_deduplicates_signed_up_guardian_and_mentor(self):
        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
        )
        self.parent_user.email = "other-parent-address@example.com"
        self.parent_user.save(update_fields=["email"])
        for model in (TravelMentorSignup, TravelParentChaperoneSignup):
            model.objects.create(
                organization=self.organization,
                event=self.event,
                adult=self.parent_adult,
                departure=self.departure,
            )
        shared_email_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Shared",
            last_name="Address",
            personal_email="PARENT@example.com",
            login_enabled=True,
            email_updates=True,
        )
        TravelMentorSignup.objects.create(
            organization=self.organization, event=self.event, adult=shared_email_mentor
        )
        payload = self.event_edit_payload()
        payload["location_name"] = "Updated venue"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )

    def test_edit_excludes_ineligible_or_foreign_adult_signups(self):
        foreign_org = Organization.objects.create(
            name="Foreign Trip Attendees",
            subdomain="foreign-trip-attendees",
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_org,
            event=self.event,
            label="Foreign departure",
            leave_date=self.departure.leave_date,
        )
        other_event = TravelEvent.objects.create(
            organization=self.organization,
            program=self.program,
            name="Other trip",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        other_departure = TravelDeparture.objects.create(
            organization=self.organization,
            event=other_event,
            label="Other departure",
            leave_date=self.departure.leave_date,
        )
        for model, label in (
            (TravelMentorSignup, "mentor"),
            (TravelParentChaperoneSignup, "parent"),
        ):
            for case, adult_org, signup_org, enabled, opted_in in (
                ("valid", self.organization, self.organization, True, True),
                ("opted-out", self.organization, self.organization, True, False),
                ("disabled", self.organization, self.organization, False, True),
                ("foreign-adult", foreign_org, self.organization, True, True),
                ("foreign-signup", self.organization, foreign_org, True, True),
            ):
                adult = Adult.objects.create(
                    organization=adult_org,
                    legal_first_name=case,
                    last_name=label,
                    personal_email=f"{case}-{label}@example.com",
                    login_enabled=enabled,
                    email_updates=opted_in,
                )
                model.objects.create(
                    organization=signup_org, event=self.event, adult=adult
                )
            for case, departure in (
                ("foreign-departure", foreign_departure),
                ("other-departure", other_departure),
                ("no-address", None),
            ):
                adult = Adult.objects.create(
                    organization=self.organization,
                    legal_first_name=case,
                    last_name=label,
                    personal_email=(
                        "" if case == "no-address" else f"{case}-{label}@example.com"
                    ),
                    login_enabled=True,
                    email_updates=True,
                )
                model.objects.create(
                    organization=self.organization,
                    event=self.event,
                    adult=adult,
                    departure=departure,
                )
        payload = self.event_edit_payload()
        payload["location_name"] = "Updated venue"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"valid-mentor@example.com", "valid-parent@example.com"},
        )

    def test_edit_notifies_approved_people_of_departure_and_permission_form_changes(
        self,
    ):
        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
        )
        payload = self.event_edit_payload()
        departure_date = self.departure.leave_date + timedelta(days=1)
        payload.update(
            {
                "departures-TOTAL_FORMS": "2",
                "departures-1-label": "Airport Group",
                "departures-1-leave_date": departure_date.isoformat(),
                "departures-1-leave_time": "08:30",
                "departures-1-meeting_location": "Main terminal",
                "departures-1-notes": "Meet at the main entrance",
            }
        )
        payload["departures-0-leave_date"] = departure_date.isoformat()
        payload["departures-0-leave_time"] = "07:30"
        payload["permission_form"] = SimpleUploadedFile(
            "new-permission.pdf", b"%PDF-1.4 travel permission", "application/pdf"
        )
        self.login_as_member(self.lead)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(
                        reverse(
                            "travel:event_edit", args=[self.program.pk, self.event.pk]
                        ),
                        payload,
                    )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("Permission form", message.body)
            self.assertIn("Departure", message.body)
            self.assertIn("Airport Group", message.body)
            self.assertNotIn("new-permission.pdf", message.body)

    def test_noop_or_invalid_edit_does_not_notify_approved_people(self):
        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
        )
        TravelMentorSignup.objects.create(
            organization=self.organization, event=self.event, adult=self.mentor_adult
        )
        TravelParentChaperoneSignup.objects.create(
            organization=self.organization, event=self.event, adult=self.parent_adult
        )
        self.login_as_member(self.lead)
        edit_url = reverse("travel:event_edit", args=[self.program.pk, self.event.pk])

        with self.captureOnCommitCallbacks(execute=True):
            unchanged_response = self.client.post(
                edit_url, self.event_edit_payload(), follow=True
            )
        self.assertEqual(unchanged_response.status_code, 200)
        self.assertNotIn("Trip updated.", unchanged_response.content.decode())
        self.assertEqual(mail.outbox, [])

        invalid_payload = self.event_edit_payload()
        invalid_payload["end_date"] = (
            self.event.start_date - timedelta(days=1)
        ).isoformat()
        with self.captureOnCommitCallbacks(execute=True):
            invalid_response = self.client.post(edit_url, invalid_payload, follow=True)
        self.assertEqual(invalid_response.status_code, 200)
        self.assertNotIn("Trip updated.", invalid_response.content.decode())
        self.assertEqual(mail.outbox, [])

    def test_edit_does_not_notify_guardians_from_another_organization(self):
        foreign_organization = Organization.objects.create(
            name="Foreign Travel Notification Organization",
            subdomain="foreign-travel-notification",
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_organization,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="foreign-parent@example.com",
        )
        AdultStudentRelationship.objects.create(
            organization=foreign_organization,
            adult=foreign_parent,
            student=self.student,
        )
        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total="300.00",
        )
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = "425.00"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        recipients = {message.to[0] for message in mail.outbox}
        self.assertEqual(recipients, {"student@example.com", "parent@example.com"})

    def test_list_view_accessible_to_all_roles(self):
        for username in ("student", "parent", "mentor", "lead"):
            self.login_as_username(username)
            url = reverse("travel:event_list", args=[self.program.id])
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, msg=username)

    def test_lead_role_is_scoped_to_the_current_organization(self):
        other = Organization.objects.create(
            name="Other Organization", subdomain="other"
        )
        UserOrganizationMembership.objects.create(
            user=self.lead,
            organization=other,
            role="Mentor",
            is_active=True,
        )
        program = Program.objects.create(name="Other Program", organization=other)
        program.features.add(self.feature)
        event = TravelEvent.objects.create(
            organization=other,
            program=program,
            name="Other Trip",
            start_date=timezone.now().date() + timedelta(days=30),
            end_date=timezone.now().date() + timedelta(days=34),
        )
        student = Student.objects.create(
            organization=other,
            legal_first_name="Other",
            last_name="Student",
            school=School.objects.create(
                organization=other, name="Other Organization School"
            ),
            graduation_year=2027,
        )
        Enrollment.objects.create(
            organization=other, student=student, program=program, active=True
        )
        other_mentor = User.objects.create_user(
            username="other-organization-mentor", email="other@example.com"
        )
        Adult.objects.create(
            organization=other,
            user=other_mentor,
            legal_first_name="Other",
            last_name="Mentor",
            is_mentor=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=other_mentor,
            organization=other,
            defaults={"role": "Mentor", "is_active": True},
        )
        RolePermission.objects.update_or_create(
            organization=other,
            role="Mentor",
            section="travel_details",
            defaults={"can_read": True, "can_write": False},
        )
        self.login_as_member(other_mentor, organization=other, host="other.localhost")

        list_url = reverse("travel:event_list", args=[program.id])
        response = self.client.get(list_url, HTTP_HOST="other.localhost")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_manage"])
        self.assertFalse(response.context["can_add"])
        self.assertNotContains(response, "Add Trip")
        self.assertNotContains(response, ">Edit</a>")

        signup_url = reverse("travel:signup", args=[program.id, event.id])
        self.client.post(
            signup_url,
            {"student": student.pk},
            HTTP_HOST="other.localhost",
        )
        self.assertFalse(
            TravelSignup.objects.filter(student=student, event=event).exists()
        )

    def test_foreign_organization_program_is_not_accessible(self):
        other = Organization.objects.create(name="Other", subdomain="other")
        program = Program.objects.create(name="Foreign Program", organization=other)
        program.features.add(self.feature)
        self.login_as_member(self.lead)

        response = self.client.get(
            reverse("travel:event_list", args=[program.id]), HTTP_HOST="testserver"
        )

        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    # ── Create / edit (lead only) ─────────────────────────────────────────

    def _create_payload(self):
        start = timezone.now().date() + timedelta(days=40)
        return {
            "name": "New Trip",
            "start_date": start.isoformat(),
            "end_date": (start + timedelta(days=4)).isoformat(),
            "departures-TOTAL_FORMS": "1",
            "departures-INITIAL_FORMS": "0",
            "departures-MIN_NUM_FORMS": "0",
            "departures-MAX_NUM_FORMS": "1000",
            "departures-0-label": "Bus A",
            "departures-0-leave_date": start.isoformat(),
            "costs-TOTAL_FORMS": "2",
            "costs-INITIAL_FORMS": "0",
            "costs-MIN_NUM_FORMS": "0",
            "costs-MAX_NUM_FORMS": "1000",
            "costs-0-name": "Hotel",
            "costs-0-amount": "300.00",
            "costs-0-unit_label": "per person",
            "costs-0-sort_order": "0",
            "costs-1-name": "Van",
            "costs-1-amount": "50.00",
            "costs-1-unit_label": "per person",
            "costs-1-sort_order": "1",
        }

    def test_lead_can_create_trip_with_departure_and_costs(self):
        self.login_as_member(self.lead)
        url = reverse("travel:event_create", args=[self.program.id])
        resp = self.client.post(url, self._create_payload())
        self.assertEqual(resp.status_code, 302)
        event = TravelEvent.objects.get(name="New Trip")
        self.assertEqual(event.program, self.program)
        self.assertEqual(event.departures.count(), 1)
        self.assertEqual(event.cost_options.count(), 2)

    def test_student_and_parent_cannot_create_trip(self):
        for username in ("student", "parent"):
            self.login_as_username(username)
            url = reverse("travel:event_create", args=[self.program.id])
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302, msg=username)

    def test_mentor_cannot_create_trip(self):
        self.login_as_member(self.mentor_user)
        url = reverse("travel:event_create", args=[self.program.id])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302)

    # ── Student signup lifecycle ──────────────────────────────────────────

    def test_student_signs_up_and_parents_are_emailed(self):
        self.assertEqual(
            {
                "program": self.program.organization_id,
                "event": self.event.organization_id,
                "student": self.student.organization_id,
                "parent": self.parent_adult.organization_id,
                "departure": self.departure.organization_id,
            },
            {
                key: self.organization.pk
                for key in ("program", "event", "student", "parent", "departure")
            },
        )
        self.login_as_member(self.student_user)
        url = reverse("travel:signup", args=[self.program.id, self.event.id])
        form = TravelSignupForm(
            {"departure": self.departure.id, "cost_items": [self.hotel.id]},
            instance=TravelSignup(event=self.event, organization=self.organization),
            departures=self.event.departures.all(),
            cost_options=self.event.cost_options.all(),
        )
        self.assertTrue(form.is_valid(), form.errors.as_json())
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                url,
                {"departure": self.departure.id, "cost_items": [self.hotel.id]},
            )
        self.assertEqual(resp.status_code, 302)
        signup = TravelSignup.objects.get(student=self.student, event=self.event)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertEqual(signup.departure, self.departure)

        subjects = {m.subject for m in mail.outbox}
        self.assertIn(
            "Travel: Test Student wants to go to Competition Trip - please approve",
            subjects,
        )
        self.assertIn("Travel: You signed up for Competition Trip", subjects)
        expected_trip_url = (
            f"{get_organization_url(self.organization)}"
            f"{reverse('travel:event_list', args=[self.program.pk])}"
        )
        for message in mail.outbox:
            self.assertIn(expected_trip_url, message.alternatives[0][0])

    def test_free_trip_can_be_created_and_students_can_sign_up(self):
        start = timezone.localdate() + timedelta(days=40)
        payload = {
            "name": "Free Competition",
            "start_date": start.isoformat(),
            "end_date": (start + timedelta(days=2)).isoformat(),
            "departures-TOTAL_FORMS": "1",
            "departures-INITIAL_FORMS": "0",
            "departures-MIN_NUM_FORMS": "0",
            "departures-MAX_NUM_FORMS": "1000",
            "departures-0-label": "",
            "departures-0-leave_date": "",
            "departures-0-leave_time": "",
            "departures-0-meeting_location": "",
            "departures-0-notes": "",
            "costs-TOTAL_FORMS": "1",
            "costs-INITIAL_FORMS": "0",
            "costs-MIN_NUM_FORMS": "0",
            "costs-MAX_NUM_FORMS": "1000",
            "costs-0-name": "",
            "costs-0-amount": "",
            "costs-0-unit_label": "per person",
            "costs-0-notes": "",
            "costs-0-sort_order": "0",
        }
        self.login_as_member(self.lead)
        response = self.client.post(
            reverse("travel:event_create", args=[self.program.pk]), payload
        )

        self.assertEqual(response.status_code, 302)
        event = TravelEvent.objects.get(name="Free Competition")
        self.assertEqual(event.cost_options.count(), 0)

        self.login_as_member(self.student_user)
        self.client.post(reverse("travel:signup", args=[self.program.pk, event.pk]))
        signup = TravelSignup.objects.get(event=event, student=self.student)
        self.assertEqual(signup.total_cost, Decimal("0.00"))

    def test_partially_filled_cost_option_is_still_validated(self):
        payload = self.event_edit_payload()
        payload["costs-0-amount"] = ""
        self.login_as_member(self.lead)

        response = self.client.post(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
            payload,
        )

        self.assertEqual(response.status_code, 200)
        self.hotel.refresh_from_db()
        self.assertEqual(self.hotel.amount, Decimal("300.00"))

    def test_required_departure_blocks_missing_selection_but_accepts_valid_choice(self):
        self.login_as_member(self.lead)
        payload = self.event_edit_payload()
        payload["requires_departure"] = "on"
        self.client.post(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
            payload,
        )
        self.event.refresh_from_db()
        self.assertTrue(self.event.requires_departure)

        self.login_as_member(self.student_user)
        list_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertIn(
            f'id="id_student_departure_{self.event.pk}" class="form-select form-select-sm" required',
            list_response.content.decode(),
        )
        self.assertIn("Choose a departure", list_response.content.decode())
        signup_url = reverse("travel:signup", args=[self.program.pk, self.event.pk])
        self.client.post(signup_url, {"cost_items": [self.hotel.pk]})
        self.assertFalse(
            TravelSignup.objects.filter(event=self.event, student=self.student).exists()
        )

        self.client.post(
            signup_url,
            {"departure": self.departure.pk, "cost_items": [self.hotel.pk]},
        )
        signup = TravelSignup.objects.get(event=self.event, student=self.student)
        self.assertEqual(signup.departure, self.departure)

    def test_enabling_required_departure_preserves_existing_signup_for_staff_update(
        self,
    ):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        self.login_as_member(self.lead)
        event_payload = self.event_edit_payload()
        event_payload["requires_departure"] = "on"
        self.client.post(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
            event_payload,
        )

        signup.refresh_from_db()
        self.assertIsNone(signup.departure)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_departure", args=[self.program.pk, signup.pk]),
                {"departure": self.departure.pk},
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.departure, self.departure)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_invalid_departure_choice_is_not_replaced_with_local_default(self):
        foreign_organization = Organization.objects.create(
            name="Foreign Travel", subdomain="foreign-travel"
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=self.event,
            label="Foreign Bus",
            leave_date=self.event.start_date,
        )
        self.login_as_member(self.student_user)

        self.client.post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {"departure": foreign_departure.pk, "cost_items": [self.hotel.pk]},
        )

        self.assertFalse(
            TravelSignup.objects.filter(event=self.event, student=self.student).exists()
        )

    def test_foreign_cost_choice_is_rejected(self):
        foreign_organization = Organization.objects.create(
            name="Foreign Cost Org",
            subdomain="foreign-cost-org",
        )
        foreign_cost = TravelCostOption.objects.create(
            organization=foreign_organization,
            event=self.event,
            name="Foreign Flight",
            amount="500.00",
        )
        self.login_as_member(self.student_user)

        self.client.post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {"departure": self.departure.pk, "cost_items": [foreign_cost.pk]},
        )

        self.assertFalse(
            TravelSignup.objects.filter(event=self.event, student=self.student).exists()
        )

    def test_student_can_edit_choices_and_changed_choices_need_parent_approval(self):
        second_departure = TravelDeparture.objects.create(
            event=self.event,
            label="Bus 2",
            leave_date=self.event.start_date + timedelta(days=1),
        )
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        signup.cost_items.set([self.hotel, self.van])
        signup.approve(self.parent_adult)
        signup.save()
        self.login_as_member(self.student_user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
                {"departure": second_departure.pk, "cost_items": [self.hotel.pk]},
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.departure, second_departure)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_total)
        self.assertIsNone(signup.approved_by)
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(set(signup.cost_items.all()), {self.hotel})
        self.assertEqual(
            AuditLog.objects.filter(
                organization=self.organization,
                event="TRAVEL_CHARGE_UPDATED",
                resource_id=str(signup.pk),
            ).count(),
            1,
        )
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        for message in mail.outbox:
            self.assertIn("approval", message.body.lower())
            self.assertIn("300.00", message.body)
            self.assertIn("350.00", message.body)

    def test_student_noop_edit_keeps_approval_and_sends_no_notice(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        signup.cost_items.set([self.hotel, self.van])
        signup.approve(self.parent_adult)
        signup.save()
        self.login_as_member(self.student_user)

        response = self.client.post(
            reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
            {
                "departure": self.departure.pk,
                "cost_items": [self.hotel.pk, self.van.pk],
            },
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(mail.outbox, [])

    def test_student_choice_decrease_notifies_without_reopening_approval(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        signup.cost_items.set([self.hotel, self.van])
        signup.approve(self.parent_adult)
        signup.save()
        self.login_as_member(self.student_user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
                {"departure": self.departure.pk},
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("approval is not needed again", message.body.lower())
            self.assertIn("350.00", message.body)
            self.assertIn("300.00", message.body)

    def test_same_total_activity_change_reopens_approval(self):
        alternative = TravelCostOption.objects.create(
            event=self.event,
            name="Alternate activity",
            amount=Decimal("50.00"),
            is_required=False,
        )
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        signup.cost_items.set([self.hotel, self.van])
        signup.approve(self.parent_adult)
        signup.save()
        self.login_as_member(self.student_user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
                {
                    "departure": self.departure.pk,
                    "cost_items": [alternative.pk],
                },
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_total)
        self.assertEqual(signup.balance_amount, Decimal("350.00"))
        self.assertEqual(signup.total_cost, Decimal("350.00"))
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("approve the trip again", message.body.lower())
            self.assertIn("350.00", message.body)

    def test_event_notes_edit_does_not_notify_or_reopen_approval(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            balance_amount=Decimal("300.00"),
        )
        signup.cost_items.set([self.hotel])
        payload = self.event_edit_payload()
        payload["description"] = "Minor itinerary wording update"
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
                payload,
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(mail.outbox, [])

    def test_student_cannot_edit_another_students_signup(self):
        other_user = User.objects.create_user(
            username="other-student", password="password"
        )  # nosec B106
        other_student = Student.objects.create(
            user=other_user,
            legal_first_name="Other",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(student=other_student, program=self.program)
        UserOrganizationMembership.objects.get_or_create(
            user=other_user,
            organization=self.organization,
            defaults={"role": "Student", "is_active": True},
        )
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(other_user)

        self.client.post(
            reverse("travel:signup_edit", args=[self.program.pk, signup.pk]),
            {"departure": self.departure.pk},
        )

        signup.refresh_from_db()
        self.assertIsNone(signup.departure)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_lead_can_lower_signup_cost_without_reopening_parent_approval(self):
        self.event.requires_departure = True
        self.event.save(update_fields=["requires_departure"])
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            approved_by=self.parent_adult,
            approved_at=timezone.now(),
            balance_amount=Decimal("350.00"),
            balance_effective_date=timezone.localdate(),
        )
        signup.cost_items.set([self.hotel, self.van])
        self.login_as_member(self.lead)
        url = reverse("travel:signup_costs", args=[self.program.pk, signup.pk])

        roster_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(roster_response, f'action="{url}"')
        self.assertRegex(
            roster_response.content.decode(),
            rf'name="cost_items" value="{self.van.pk}"[^>]*checked',
        )
        self.assertContains(
            roster_response, "Required activity · included automatically"
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, {"cost_items": []})

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertIsNone(signup.departure)
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.approved_by, self.parent_adult)
        self.assertIsNotNone(signup.approved_at)
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(set(signup.cost_items.all()), {self.hotel})
        self.assertEqual(
            AuditLog.objects.filter(
                organization=self.organization,
                event="TRAVEL_CHARGE_UPDATED",
                resource_id=str(signup.pk),
            ).count(),
            1,
        )
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        for message in mail.outbox:
            self.assertIn("approval", message.body.lower())
            self.assertIn("300.00", message.body)
            self.assertIn("350.00", message.body)
            self.assertIn("approval is not needed again", message.body.lower())

    def test_lead_can_bulk_edit_signup_costs_for_event(self):
        first_signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            approved_by=self.parent_adult,
            approved_at=timezone.now(),
            balance_amount=Decimal("350.00"),
        )
        first_signup.cost_items.set([self.hotel, self.van])
        second_user = User.objects.create_user(
            username="bulk-second-student",
            email="bulk-second-student@example.com",
            password="password",
        )  # nosec B106
        second_student = Student.objects.create(
            user=second_user,
            legal_first_name="Second",
            last_name="Student",
            personal_email="bulk-second-student@example.com",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(student=second_student, program=self.program)
        second_signup = TravelSignup.objects.create(
            student=second_student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        second_signup.cost_items.set([self.hotel])
        self.login_as_member(self.lead)
        url = reverse("travel:signup_costs_bulk", args=[self.program.pk, self.event.pk])

        roster_response = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(roster_response, f'action="{url}"')
        self.assertContains(roster_response, "Bulk edit optional activities")
        self.assertContains(roster_response, "Hotel")
        self.assertContains(roster_response, "Van")

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                url,
                {
                    "signup_ids": [str(first_signup.pk), str(second_signup.pk)],
                    f"signup-{first_signup.pk}-cost_items": [],
                    f"signup-{second_signup.pk}-cost_items": [str(self.van.pk)],
                },
            )

        self.assertEqual(response.status_code, 302)
        first_signup.refresh_from_db()
        second_signup.refresh_from_db()
        self.assertEqual(first_signup.status, TravelSignup.APPROVED)
        self.assertEqual(first_signup.approved_total, Decimal("350.00"))
        self.assertEqual(first_signup.approved_by, self.parent_adult)
        self.assertEqual(first_signup.balance_amount, Decimal("300.00"))
        self.assertEqual(set(first_signup.cost_items.all()), {self.hotel})
        self.assertEqual(set(second_signup.cost_items.all()), {self.hotel, self.van})
        audit = AuditLog.objects.get(
            organization=self.organization,
            event="TRAVEL_CHARGE_UPDATED",
            resource_id=str(first_signup.pk),
        )
        self.assertEqual(audit.after["approved_total"], "350.00")
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {
                "student@example.com",
                "parent@example.com",
                "bulk-second-student@example.com",
            },
        )

    def test_non_lead_cannot_bulk_edit_signup_costs(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.mentor_user)

        response = self.client.post(
            reverse("travel:signup_costs_bulk", args=[self.program.pk, self.event.pk]),
            {
                "signup_ids": [str(signup.pk)],
                f"signup-{signup.pk}-cost_items": [str(self.van.pk)],
            },
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(set(signup.cost_items.all()), set())

    def test_bulk_cost_edit_rejects_signups_outside_event_or_organization(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Other trip",
            start_date=self.event.start_date + timedelta(days=60),
            end_date=self.event.end_date + timedelta(days=60),
        )
        other_signup = TravelSignup.objects.create(
            student=self.student, event=other_event
        )
        foreign_org = Organization.objects.create(
            name="Foreign Bulk Travel",
            subdomain="foreign-bulk-travel",
        )
        foreign_program = Program.objects.create(
            organization=foreign_org, name="Foreign Program"
        )
        foreign_event = TravelEvent.objects.create(
            organization=foreign_org,
            program=foreign_program,
            name="Foreign trip",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        foreign_student = Student.objects.create(
            organization=foreign_org,
            legal_first_name="Foreign",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        foreign_signup = TravelSignup.objects.create(
            organization=foreign_org,
            student=foreign_student,
            event=foreign_event,
        )
        self.login_as_member(self.lead)
        url = reverse("travel:signup_costs_bulk", args=[self.program.pk, self.event.pk])

        response = self.client.post(
            url,
            {
                "signup_ids": [
                    str(signup.pk),
                    str(other_signup.pk),
                    str(foreign_signup.pk),
                ],
                f"signup-{signup.pk}-cost_items": [str(self.van.pk)],
                f"signup-{other_signup.pk}-cost_items": [str(self.van.pk)],
                f"signup-{foreign_signup.pk}-cost_items": [str(self.van.pk)],
            },
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        other_signup.refresh_from_db()
        foreign_signup.refresh_from_db()
        self.assertEqual(set(signup.cost_items.all()), set())
        self.assertEqual(set(other_signup.cost_items.all()), set())
        self.assertEqual(set(foreign_signup.cost_items.all()), set())

    def test_lead_cost_noop_preserves_approval_and_sends_no_notice(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            approved_by=self.parent_adult,
            approved_at=timezone.now(),
            balance_amount=Decimal("350.00"),
            balance_effective_date=timezone.localdate(),
        )
        signup.cost_items.set([self.hotel, self.van])
        self.login_as_member(self.lead)

        response = self.client.post(
            reverse("travel:signup_costs", args=[self.program.pk, signup.pk]),
            {"cost_items": [self.van.pk]},
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.balance_amount, Decimal("350.00"))
        self.assertEqual(set(signup.cost_items.all()), {self.hotel, self.van})
        self.assertEqual(mail.outbox, [])
        self.assertFalse(
            AuditLog.objects.filter(
                event="TRAVEL_CHARGE_UPDATED", resource_id=str(signup.pk)
            ).exists()
        )

    def test_lead_cost_edit_rejects_foreign_or_other_trip_costs(self):
        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, departure=self.departure
        )
        signup.cost_items.set([self.hotel])
        other_event = TravelEvent.objects.create(
            program=self.program,
            name="Another Cost Trip",
            start_date=self.event.start_date + timedelta(days=60),
            end_date=self.event.end_date + timedelta(days=60),
        )
        other_trip_cost = TravelCostOption.objects.create(
            event=other_event,
            name="Other trip cost",
            amount="10.00",
            is_required=False,
        )
        foreign_organization = Organization.objects.create(
            name="Foreign Travel Costs",
            subdomain="foreign-travel-costs",
        )
        foreign_cost = TravelCostOption.objects.create(
            organization=foreign_organization,
            event=self.event,
            name="Foreign cost",
            amount="20.00",
            is_required=False,
        )
        self.login_as_member(self.lead)
        url = reverse("travel:signup_costs", args=[self.program.pk, signup.pk])

        for invalid_cost in (other_trip_cost, foreign_cost):
            response = self.client.post(
                url, {"cost_items": [self.van.pk, invalid_cost.pk]}
            )
            self.assertEqual(response.status_code, 302)
            signup.refresh_from_db()
            self.assertEqual(set(signup.cost_items.all()), {self.hotel})
            self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_non_lead_cannot_edit_signup_costs(self):
        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, departure=self.departure
        )
        signup.cost_items.set([self.hotel])
        self.login_as_member(self.mentor_user)

        response = self.client.post(
            reverse("travel:signup_costs", args=[self.program.pk, signup.pk]),
            {"cost_items": [self.van.pk]},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        signup.refresh_from_db()
        self.assertEqual(set(signup.cost_items.all()), {self.hotel})

    def test_lead_can_change_departure_without_reapproval_and_notifies_family(self):
        second_departure = TravelDeparture.objects.create(
            event=self.event,
            label="Airport Group",
            leave_date=self.event.start_date + timedelta(days=1),
        )
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("300.00"),
            balance_amount=Decimal("300.00"),
            approved_by=self.parent_adult,
        )
        departure_form = TravelSignupDepartureForm(
            {"departure": second_departure.pk},
            instance=signup,
            departures=self.event.departures.all(),
        )
        self.assertTrue(departure_form.is_valid(), departure_form.errors.as_json())
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:signup_departure", args=[self.program.pk, signup.pk]),
                {"departure": second_departure.pk},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url, reverse("travel:event_list", args=[self.program.pk])
        )
        signup.refresh_from_db()
        self.assertEqual(
            signup.departure,
            second_departure,
            [str(message) for message in response.wsgi_request._messages],
        )
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_total)
        self.assertIsNone(signup.approved_by)
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        for message in mail.outbox:
            self.assertIn(self.departure.display_label, message.body)
            self.assertIn(second_departure.display_label, message.body)
            self.assertIn("approval", message.body.lower())

        mail.outbox = []
        response = self.client.post(
            reverse("travel:signup_departure", args=[self.program.pk, signup.pk]),
            {"departure": second_departure.pk},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(mail.outbox, [])

    def test_non_lead_cannot_change_a_students_departure(self):
        second_departure = TravelDeparture.objects.create(
            event=self.event,
            label="Airport Group",
            leave_date=self.event.start_date + timedelta(days=1),
        )
        signup = TravelSignup.objects.create(
            student=self.student, event=self.event, departure=self.departure
        )
        self.login_as_member(self.mentor_user)

        self.client.post(
            reverse("travel:signup_departure", args=[self.program.pk, signup.pk]),
            {"departure": second_departure.pk},
        )

        signup.refresh_from_db()
        self.assertEqual(signup.departure, self.departure)
        self.assertEqual(mail.outbox, [])

    def test_student_with_foreign_profile_cannot_sign_up(self):
        other_org = Organization.objects.create(
            name="Other Organization", subdomain="other-travel"
        )
        user = User.objects.create_user(
            username="foreign-profile-student", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.organization,
            role="Student",
            is_active=True,
        )
        student = Student.objects.create(
            organization=other_org,
            user=user,
            legal_first_name="Foreign",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            organization=self.organization,
            student=student,
            program=self.program,
            active=True,
        )

        self.login_as_member(user)
        self.client.post(
            reverse("travel:signup", args=[self.program.id, self.event.id]),
            {"departure": self.departure.id},
        )

        self.assertFalse(
            TravelSignup.objects.filter(student=student, event=self.event).exists()
        )

    def test_student_without_active_enrollment_cannot_sign_up(self):
        user = User.objects.create_user(
            username="unenrolled-student", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.organization,
            role="Student",
            is_active=True,
        )
        student = Student.objects.create(
            organization=self.organization,
            user=user,
            legal_first_name="Unenrolled",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )

        self.login_as_member(user)
        self.client.post(
            reverse("travel:signup", args=[self.program.id, self.event.id]),
            {"departure": self.departure.id},
        )

        self.assertFalse(
            TravelSignup.objects.filter(student=student, event=self.event).exists()
        )

    def test_lead_can_add_student_still_needs_approval(self):
        self.login_as_member(self.lead)
        url = reverse("travel:signup", args=[self.program.id, self.event.id])
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                url,
                {
                    "student": self.student.id,
                    "departure": self.departure.id,
                    "cost_items": [self.hotel.id],
                },
            )
        self.assertEqual(resp.status_code, 302)
        signup = TravelSignup.objects.get(student=self.student, event=self.event)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIn(
            "Travel: Test Student wants to go to Competition Trip - please approve",
            {m.subject for m in mail.outbox},
        )

    def test_second_student_cannot_sign_up_for_another(self):
        other_user = User.objects.create_user(
            username="other", password="password"
        )  # nosec B106
        Student.objects.create(
            user=other_user,
            legal_first_name="Other",
            last_name="Kid",
            school=self.school,
            graduation_year=2027,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=other_user,
            organization=self.organization,
            defaults={"role": "Student", "is_active": True},
        )
        self.login_as_member(other_user)
        url = reverse("travel:signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url, {"departure": self.departure.id})
        self.assertEqual(resp.status_code, 302)

        # Targeting a different student's signup id must not withdraw anyone.
        target = TravelSignup.objects.create(student=self.student, event=self.event)
        withdraw_url = reverse(
            "travel:signup_withdraw", args=[self.program.id, target.id]
        )
        resp = self.client.post(withdraw_url)
        target.refresh_from_db()
        self.assertEqual(target.status, TravelSignup.INTERESTED)

    def test_parent_approves_and_record_is_snapshotted(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            departure=self.departure,
        )
        signup.cost_items.set([self.hotel, self.van])
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup_approve", args=[self.program.id, signup.id])
        resp = self.client.post(url, {"approval_token": signup.approval_token})
        self.assertEqual(resp.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_total, 350)
        self.assertEqual(signup.approval_recorded_by, self.parent_adult.user)

    def test_parent_cannot_approve_other_parents_student(self):
        other_parent_user = User.objects.create_user(
            username="other_parent", password="password"
        )  # nosec B106
        Adult.objects.create(
            user=other_parent_user,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="other@example.com",
        )
        UserOrganizationMembership.objects.get_or_create(
            user=other_parent_user,
            organization=self.organization,
            defaults={"role": "Parent", "is_active": True},
        )
        self.login_as_member(other_parent_user)
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        url = reverse("travel:signup_approve", args=[self.program.id, signup.id])
        resp = self.client.post(url, {"approval_token": signup.approval_token})
        self.assertEqual(resp.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_lead_cannot_approve_signup(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)
        url = reverse("travel:signup_approve", args=[self.program.id, signup.id])
        self.client.post(url, {"approval_token": signup.approval_token})
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_lead_can_record_parent_approval_in_person(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)
        url = reverse("travel:signup_staff_approve", args=[self.program.id, signup.id])

        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertContains(page, "Record or change parent decision")
        response = self.client.post(
            url,
            {
                "decision": "approve",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_by, self.parent_adult)
        self.assertEqual(signup.approval_recorded_by, self.lead)

    def test_staff_parent_decision_is_in_edit_modal_and_bulk_editor_is_available(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)

        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )

        self.assertContains(page, "Bulk edit students")
        self.assertContains(page, f'id="signup-edit-modal-{signup.pk}"')
        self.assertNotContains(page, f'id="staff-decision-modal-{signup.pk}"')
        self.assertContains(page, "Parent/guardian decision")
        self.assertContains(page, 'class="travel-bulk-students"')
        self.assertNotContains(page, f'name="signup-{signup.pk}-record_decision"')

    def test_both_bulk_editors_preserve_contact_and_decrease_rules(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("350.00"),
            approved_by=self.parent_adult,
            balance_amount=Decimal("350.00"),
        )
        signup.cost_items.set([self.hotel, self.van])
        self.student.personal_email = "contact@example.test"
        self.student.save(update_fields=["personal_email"])
        self.login_as_member(self.lead)
        bulk_url = reverse(
            "travel:event_bulk_edit", args=[self.program.pk, self.event.pk]
        )
        costs_url = reverse(
            "travel:signup_costs_bulk", args=[self.program.pk, self.event.pk]
        )

        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )
        self.assertContains(page, f'action="{bulk_url}"')
        self.assertContains(page, f'action="{costs_url}"')
        self.assertContains(page, "Record or change parent decision")

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                bulk_url,
                {f"signup-{signup.pk}-update_choices": "on"},
            )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_by, self.parent_adult)
        self.assertEqual(signup.approved_total, Decimal("350.00"))
        self.assertEqual(signup.balance_amount, Decimal("300.00"))
        self.assertEqual(set(signup.cost_items.all()), {self.hotel})
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"contact@example.test", "parent@example.com"},
        )

    def test_bulk_editor_invalid_parent_decision_rolls_back_other_student_choices(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        other_student = Student.objects.create(
            legal_first_name="Other", last_name="Student", school=self.school
        )
        Enrollment.objects.create(student=other_student, program=self.program)
        other_signup = TravelSignup.objects.create(
            student=other_student, event=self.event
        )
        self.login_as_member(self.lead)

        response = self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{signup.pk}-decision": "approve",
                f"signup-{signup.pk}-approving_parent": str(self.parent_adult.pk),
                f"signup-{other_signup.pk}-update_choices": "on",
                f"signup-{other_signup.pk}-cost_items": str(self.van.pk),
            },
        )

        self.assertEqual(response.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_by)
        self.assertFalse(other_signup.cost_items.exists())

    def test_bulk_editor_updates_choices_and_records_each_students_parent_decision(
        self,
    ):
        self.event.has_organized_travel = True
        self.event.save(update_fields=["has_organized_travel"])
        choice_signup = TravelSignup.objects.create(
            student=self.student, event=self.event
        )
        other_student = Student.objects.create(
            legal_first_name="Other",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=other_student, program=self.program, active=True
        )
        costs_signup = TravelSignup.objects.create(
            student=other_student, event=self.event
        )
        self.login_as_member(self.lead)

        response = self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{choice_signup.pk}-decision": "approve",
                f"signup-{choice_signup.pk}-approving_parent": str(
                    self.parent_adult.pk
                ),
                f"signup-{choice_signup.pk}-in_person_confirmation": "on",
                f"signup-{costs_signup.pk}-update_choices": "on",
                f"signup-{costs_signup.pk}-cost_items": str(self.van.pk),
                f"signup-{costs_signup.pk}-departure": str(self.departure.pk),
            },
        )

        self.assertEqual(response.status_code, 302)
        choice_signup.refresh_from_db()
        costs_signup.refresh_from_db()
        self.assertEqual(choice_signup.status, TravelSignup.APPROVED)
        self.assertEqual(choice_signup.approved_by, self.parent_adult)
        self.assertEqual(choice_signup.approval_recorded_by, self.lead)
        self.assertEqual(costs_signup.departure, self.departure)
        self.assertEqual(
            set(costs_signup.cost_items.values_list("pk", flat=True)),
            {self.hotel.pk, self.van.pk},
        )

    def test_bulk_edit_does_not_require_departure_for_an_unmodified_student(self):
        self.event.has_organized_travel = True
        self.event.requires_departure = True
        self.event.save(update_fields=["has_organized_travel", "requires_departure"])
        unmodified_signup = TravelSignup.objects.create(
            student=self.student, event=self.event
        )
        other_student = Student.objects.create(
            legal_first_name="Other",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=other_student, program=self.program, active=True
        )
        edited_signup = TravelSignup.objects.create(
            student=other_student, event=self.event
        )
        self.login_as_member(self.lead)

        response = self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{edited_signup.pk}-update_choices": "on",
                f"signup-{edited_signup.pk}-cost_items": str(self.van.pk),
                f"signup-{edited_signup.pk}-departure": str(self.departure.pk),
            },
        )

        self.assertEqual(response.status_code, 302)
        edited_signup.refresh_from_db()
        unmodified_signup.refresh_from_db()
        self.assertEqual(edited_signup.departure, self.departure)
        self.assertEqual(unmodified_signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(unmodified_signup.departure)

    def test_bulk_edit_rejects_cost_and_parent_decision_changes_for_same_student(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        initial_cost_ids = set(signup.cost_items.values_list("pk", flat=True))
        self.login_as_member(self.lead)

        self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{signup.pk}-update_choices": "on",
                f"signup-{signup.pk}-cost_items": str(self.van.pk),
                f"signup-{signup.pk}-decision": "approve",
                f"signup-{signup.pk}-approving_parent": str(self.parent_adult.pk),
                f"signup-{signup.pk}-in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approval_recorded_by)
        self.assertEqual(
            set(signup.cost_items.values_list("pk", flat=True)), initial_cost_ids
        )

    def test_bulk_parent_decision_requires_in_person_confirmation(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)

        self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{signup.pk}-decision": "approve",
                f"signup-{signup.pk}-approving_parent": str(self.parent_adult.pk),
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approval_recorded_by)

    def test_bulk_approval_requires_permission_form_acknowledgment(self):
        self.event.permission_form = SimpleUploadedFile(
            "permission.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
        )
        self.event.save(update_fields=["permission_form"])
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)
        url = reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk])
        decision_data = {
            f"signup-{signup.pk}-decision": "approve",
            f"signup-{signup.pk}-approving_parent": str(self.parent_adult.pk),
            f"signup-{signup.pk}-in_person_confirmation": "on",
        }

        self.client.post(url, decision_data)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertFalse(signup.permission_acknowledged)

        self.client.post(
            url,
            {**decision_data, f"signup-{signup.pk}-permission_acknowledged": "on"},
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertTrue(signup.permission_acknowledged)

    def test_bulk_parent_decision_rejects_an_unlinked_foreign_parent(self):
        foreign_org = Organization.objects.create(
            name="Foreign Bulk Organization",
            subdomain="foreign-bulk-organization",
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_org,
            is_parent=True,
            legal_first_name="Foreign",
            last_name="Parent",
        )
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)

        self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{signup.pk}-decision": "approve",
                f"signup-{signup.pk}-approving_parent": str(foreign_parent.pk),
                f"signup-{signup.pk}-in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approval_recorded_by)

    def test_declined_signup_parent_decision_is_inside_edit_dialog(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.DECLINED,
        )
        self.login_as_member(self.lead)

        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )

        self.assertContains(page, f'id="signup-edit-modal-{signup.pk}"')
        self.assertContains(page, "Record or change parent decision")
        self.assertNotContains(page, f'id="staff-decision-modal-{signup.pk}"')

    def test_non_lead_cannot_use_bulk_student_editor(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.mentor_user)

        response = self.client.post(
            reverse("travel:event_bulk_edit", args=[self.program.pk, self.event.pk]),
            {
                f"signup-{signup.pk}-decision": "approve",
                f"signup-{signup.pk}-approving_parent": str(self.parent_adult.pk),
                f"signup-{signup.pk}-in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approval_recorded_by)

    def test_staff_approval_rejects_an_unlinked_foreign_parent(self):
        foreign_org = Organization.objects.create(
            name="Foreign Travel Organization",
            subdomain="foreign-travel-approval",
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_org,
            is_parent=True,
            legal_first_name="Foreign",
            last_name="Parent",
        )
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "approve",
                "approving_parent": foreign_parent.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approval_recorded_by)

    def test_lead_cannot_record_approval_for_a_foreign_signup(self):
        from programs.permission_views import user_is_lead_mentor

        foreign_org = Organization.objects.create(
            name="Foreign Signup Organization",
            subdomain="foreign-travel-signup",
        )
        foreign_program = Program.objects.create(
            organization=foreign_org,
            name="Foreign Travel Program",
        )
        foreign_program.features.add(self.feature)
        foreign_student = Student.objects.create(
            organization=foreign_org,
            legal_first_name="Foreign",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        foreign_event = TravelEvent.objects.create(
            organization=foreign_org,
            program=foreign_program,
            name="Foreign Trip",
            start_date=self.event.start_date,
            end_date=self.event.end_date,
        )
        foreign_signup = TravelSignup.objects.create(
            organization=foreign_org,
            student=foreign_student,
            event=foreign_event,
        )
        self.assertEqual(foreign_signup.organization_id, foreign_org.pk)
        self.assertEqual(foreign_signup.event.organization_id, foreign_org.pk)
        self.assertEqual(foreign_signup.student.organization_id, foreign_org.pk)
        self.assertNotEqual(foreign_org, self.organization)
        self.assertTrue(user_is_lead_mentor(self.lead, org=self.organization))
        self.login_as_member(self.lead)

        response = self.client.post(
            reverse(
                "travel:signup_staff_approve", args=[self.program.id, foreign_signup.id]
            ),
            {
                "decision": "approve",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        self.assertEqual(response.wsgi_request.organization, self.organization)
        self.assertEqual(response.wsgi_request.user, self.lead)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        foreign_signup.refresh_from_db()
        self.assertEqual(foreign_signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(foreign_signup.approval_recorded_by)

    def test_non_lead_cannot_record_in_person_parent_approval(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.mentor_user)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertNotContains(page, "Record or change parent decision")

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "approve",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approval_recorded_by)

    def test_lead_can_record_parent_decline_in_person(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "decline",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.DECLINED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approval_recorded_by)

    def test_lead_can_change_parent_approval_to_decline(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        signup.approve(self.parent_adult, recorded_by=self.parent_adult.user)
        signup.save()
        self.login_as_member(self.lead)

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "decline",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.DECLINED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approval_recorded_by)
        self.assertIsNone(signup.approved_total)
        self.assertIsNone(signup.balance_amount)

    def test_lead_can_change_parent_decline_to_approval(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        signup.decline()
        signup.save()
        self.login_as_member(self.lead)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertContains(page, "Change decision to approved")

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "approve",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_by, self.parent_adult)
        self.assertEqual(signup.approval_recorded_by, self.lead)

    def test_lead_can_reopen_parent_decision(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        signup.decline()
        signup.save()
        self.login_as_member(self.lead)
        page = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertContains(page, "Reopen for parent decision")

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "reopen",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertIsNone(signup.approved_by)
        self.assertIsNone(signup.approval_recorded_by)

    def test_non_lead_cannot_change_existing_parent_decision(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        signup.approve(self.parent_adult, recorded_by=self.parent_adult.user)
        signup.save()
        self.login_as_member(self.mentor_user)

        self.client.post(
            reverse("travel:signup_staff_approve", args=[self.program.id, signup.id]),
            {
                "decision": "decline",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )

        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertEqual(signup.approved_by, self.parent_adult)
        self.assertEqual(signup.approval_recorded_by, self.parent_adult.user)

    def test_staff_approval_requires_in_person_and_permission_form_confirmation(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.event.permission_form = SimpleUploadedFile(
            "permission.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
        )
        self.event.save()
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.lead)
        url = reverse("travel:signup_staff_approve", args=[self.program.id, signup.id])
        base_data = {
            "decision": "approve",
            "approving_parent": self.parent_adult.pk,
        }

        self.client.post(url, base_data)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

        self.client.post(url, {**base_data, "in_person_confirmation": "on"})
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

        self.client.post(
            url,
            {
                **base_data,
                "in_person_confirmation": "on",
                "permission_acknowledged": "on",
            },
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertTrue(signup.permission_acknowledged)
        self.assertEqual(
            signup.permission_acknowledged_by, self.parent_adult.display_name
        )
        self.assertEqual(signup.approval_recorded_by, self.lead)

        self.client.post(
            url,
            {
                "decision": "reopen",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)
        self.assertFalse(signup.permission_acknowledged)

        self.client.post(
            url,
            {
                "decision": "approve",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
            },
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

        self.client.post(
            url,
            {
                "decision": "approve",
                "approving_parent": self.parent_adult.pk,
                "in_person_confirmation": "on",
                "permission_acknowledged": "on",
            },
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertTrue(signup.permission_acknowledged)

    def test_approval_requires_permission_acknowledgement_when_form_attached(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.event.permission_form = SimpleUploadedFile(
            "permission.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
        )
        self.event.save()
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup_approve", args=[self.program.id, signup.id])

        # Without the checkbox -> stays interested, no approval.
        resp = self.client.post(url, {"approval_token": signup.approval_token})
        self.assertEqual(resp.status_code, 302)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

        # With the checkbox -> approved and acked.
        resp = self.client.post(
            url,
            {"permission_acknowledged": "1", "approval_token": signup.approval_token},
        )
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.APPROVED)
        self.assertTrue(signup.permission_acknowledged)
        self.assertEqual(
            signup.permission_acknowledged_by, self.parent_adult.display_name
        )

    def test_parent_can_decline(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup_decline", args=[self.program.id, signup.id])
        self.client.post(url)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.DECLINED)

    def test_parent_can_undo_decision(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        signup.decline()
        signup.save()
        self.login_as_member(self.parent_user)
        url = reverse("travel:signup_undo", args=[self.program.id, signup.id])
        self.client.post(url)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_student_can_withdraw_and_rejoin(self):
        signup = TravelSignup.objects.create(student=self.student, event=self.event)
        self.login_as_member(self.student_user)
        url = reverse("travel:signup_withdraw", args=[self.program.id, signup.id])
        self.client.post(url)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.WITHDRAWN)
        self.assertIn(
            "Travel: Test Student is no longer going to Competition Trip",
            {m.subject for m in mail.outbox},
        )

        rejoin_url = reverse("travel:signup_rejoin", args=[self.program.id, signup.id])
        self.client.post(rejoin_url)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_signup_is_preserved_when_notification_fails_after_commit(self):
        url = reverse("travel:signup", args=[self.program.id, self.event.id])

        with patch(
            "travel.views.notify_signup_created",
            side_effect=RuntimeError("mail transport failed"),
        ):
            with self.assertLogs("travel.views", level="ERROR") as log:
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    self.login_as_member(self.student_user)
                    response = self.client.post(url)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(callbacks), 1)
        self.assertTrue(
            TravelSignup.objects.filter(student=self.student, event=self.event).exists()
        )
        self.assertIn("error_type=RuntimeError", log.output[0])
        self.assertNotIn("mail transport failed", log.output[0])
        self.assertTrue(
            any(
                "could not be confirmed" in str(message)
                for message in response.wsgi_request._messages
            )
        )

    def test_rejoin_is_preserved_when_notification_fails_after_commit(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.WITHDRAWN,
        )
        self.login_as_member(self.lead)
        url = reverse("travel:signup_rejoin", args=[self.program.id, signup.id])

        with patch(
            "travel.views.notify_signup_created",
            side_effect=RuntimeError("mail transport failed"),
        ):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(url)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(callbacks), 1)
        signup.refresh_from_db()
        self.assertEqual(signup.status, TravelSignup.INTERESTED)

    def test_signup_actions_reject_a_local_signup_linked_to_foreign_student(self):
        foreign_organization = Organization.objects.create(
            name="Travel Action Foreign",
            subdomain="travel-action-foreign",
        )
        foreign_student = Student.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Student",
        )
        withdrawn_signup = TravelSignup.objects.create(
            organization=self.organization,
            student=foreign_student,
            event=self.event,
            status=TravelSignup.WITHDRAWN,
        )
        self.assertEqual(
            (
                withdrawn_signup.organization_id,
                withdrawn_signup.event.organization_id,
                withdrawn_signup.event.program.organization_id,
                withdrawn_signup.student.organization_id,
            ),
            (
                self.organization.pk,
                self.organization.pk,
                self.organization.pk,
                foreign_organization.pk,
            ),
        )
        self.login_as_member(self.lead)

        rejoin_response = self.client.post(
            reverse("travel:signup_rejoin", args=[self.program.id, withdrawn_signup.id])
        )
        withdrawn_signup.refresh_from_db()
        self.assertEqual(
            withdrawn_signup.status,
            TravelSignup.WITHDRAWN,
            rejoin_response.get("Location"),
        )
        withdrawn_signup.status = TravelSignup.INTERESTED
        withdrawn_signup.save(update_fields=["status"])
        withdraw_response = self.client.post(
            reverse(
                "travel:signup_withdraw", args=[self.program.id, withdrawn_signup.id]
            )
        )

        self.assertEqual(rejoin_response.status_code, 302)
        self.assertEqual(withdraw_response.status_code, 302)
        withdrawn_signup.refresh_from_db()
        self.assertEqual(withdrawn_signup.status, TravelSignup.INTERESTED)

        valid_signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.WITHDRAWN,
        )
        valid_rejoin_response = self.client.post(
            reverse("travel:signup_rejoin", args=[self.program.id, valid_signup.id])
        )
        self.assertEqual(valid_rejoin_response.status_code, 302)
        valid_signup.refresh_from_db()
        self.assertEqual(valid_signup.status, TravelSignup.INTERESTED)

    def test_signup_notifications_fail_closed_for_inconsistent_organization(self):
        from travel.services import (
            notify_mentor_signup_cancelled,
            notify_mentor_signup_created,
            notify_parent_chaperone_signup_cancelled,
            notify_parent_chaperone_signup_created,
            notify_signup_approved,
            notify_signup_created,
            notify_signup_decision_undone,
            notify_signup_declined,
            notify_signup_withdrawn,
        )

        foreign_organization = Organization.objects.create(
            name="Travel Notice Foreign",
            subdomain="travel-notice-foreign",
        )
        signup = TravelSignup.objects.create(
            organization=foreign_organization,
            student=self.student,
            event=self.event,
        )

        for notifier in (
            notify_signup_created,
            notify_signup_approved,
            notify_signup_declined,
            notify_signup_decision_undone,
            notify_signup_withdrawn,
        ):
            with self.subTest(notifier=notifier.__name__):
                with patch("travel.services.send_templated_notification") as send:
                    notifier(signup)
                send.assert_not_called()

        mentor_signup = TravelMentorSignup.objects.create(
            organization=foreign_organization,
            adult=self.mentor_adult,
            event=self.event,
        )
        chaperone_signup = TravelParentChaperoneSignup.objects.create(
            organization=foreign_organization,
            adult=self.parent_adult,
            event=self.event,
        )
        for notifier, adult_signup in (
            (notify_mentor_signup_created, mentor_signup),
            (notify_mentor_signup_cancelled, mentor_signup),
            (notify_parent_chaperone_signup_created, chaperone_signup),
            (notify_parent_chaperone_signup_cancelled, chaperone_signup),
        ):
            with self.subTest(notifier=notifier.__name__):
                with patch("travel.services.send_templated_notification") as send:
                    notifier(adult_signup)
                send.assert_not_called()

    # ── Mentor signups & drivers ──────────────────────────────────────────

    def test_mentor_can_sign_up_and_cancel(self):
        self.login_as_member(self.mentor_user)
        url = reverse("travel:mentor_signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url, {"departure": self.departure.id})
        self.assertEqual(resp.status_code, 302)
        signup = TravelMentorSignup.objects.get(
            adult=self.mentor_adult, event=self.event
        )
        self.assertFalse(signup.is_driver)
        self.assertIn(
            "Travel: You're going to Competition Trip",
            {m.subject for m in mail.outbox},
        )

        cancel_url = reverse(
            "travel:mentor_cancel", args=[self.program.id, self.event.id]
        )
        resp = self.client.post(cancel_url)
        self.assertFalse(
            TravelMentorSignup.objects.filter(
                adult=self.mentor_adult, event=self.event
            ).exists()
        )

    def test_student_cannot_sign_up_as_mentor(self):
        self.login_as_member(self.student_user)
        url = reverse("travel:mentor_signup", args=[self.program.id, self.event.id])
        self.client.post(url, {"departure": self.departure.id})
        self.assertFalse(TravelMentorSignup.objects.filter(event=self.event).exists())

    def test_driver_toggle_is_lead_only(self):
        mentor_signup = TravelMentorSignup.objects.create(
            adult=self.mentor_adult, event=self.event
        )
        url = reverse(
            "travel:mentor_driver_toggle", args=[self.program.id, mentor_signup.id]
        )
        for username in ("student", "parent", "mentor"):
            self.login_as_username(username)
            self.client.post(url)
            mentor_signup.refresh_from_db()
            self.assertFalse(mentor_signup.is_driver, msg=username)

        self.login_as_member(self.lead)
        self.client.post(url)
        mentor_signup.refresh_from_db()
        self.assertTrue(mentor_signup.is_driver)

    def test_lead_can_remove_mentor_and_audit_and_notify(self):
        signup = TravelMentorSignup.objects.create(
            adult=self.mentor_adult, event=self.event
        )
        signup_id = signup.pk
        self.login_as_member(self.lead)
        url = reverse("travel:mentor_remove", args=[self.program.id, signup.pk])

        with (
            patch("travel.views.log_deletion") as log_deletion,
            patch(
                "travel.views.notify_mentor_signup_cancelled", return_value=True
            ) as notify,
        ):
            response = self.client.post(url)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(TravelMentorSignup.objects.filter(pk=signup_id).exists())
        log_deletion.assert_called_once()
        self.assertEqual(
            log_deletion.call_args.kwargs["before"],
            {"adult": str(signup.adult), "event": self.event.name},
        )
        notify.assert_called_once()
        notified_signup = notify.call_args.args[0]
        self.assertEqual(notified_signup.adult_id, self.mentor_adult.pk)
        self.assertEqual(notified_signup.event_id, self.event.pk)

    def test_mentor_remove_is_lead_only_post_only_and_program_scoped(self):
        signup = TravelMentorSignup.objects.create(
            adult=self.mentor_adult, event=self.event
        )
        url = reverse("travel:mentor_remove", args=[self.program.id, signup.pk])

        for username in ("student", "parent", "mentor"):
            self.login_as_username(username)
            self.client.post(url)
            self.assertTrue(TravelMentorSignup.objects.filter(pk=signup.pk).exists())

        self.login_as_member(self.lead)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 405)

        wrong_program_url = reverse(
            "travel:mentor_remove", args=[self.other_program.pk, signup.pk]
        )
        response = self.client.post(wrong_program_url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        self.assertTrue(TravelMentorSignup.objects.filter(pk=signup.pk).exists())

    # ── Parent chaperones ─────────────────────────────────────────────────

    def test_eligible_parent_signs_up_to_chaperone_and_is_emailed(self):
        self.login_as_member(self.parent_user)
        url = reverse("travel:chaperone_signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url, {"departure": self.departure.id})
        self.assertEqual(resp.status_code, 302)
        signup = TravelParentChaperoneSignup.objects.get(
            adult=self.parent_adult, event=self.event
        )
        self.assertEqual(signup.departure, self.departure)
        self.assertIn(
            "Travel: You're signed up to chaperone Competition Trip",
            {m.subject for m in mail.outbox},
        )

    def test_parent_without_student_in_program_cannot_chaperone(self):
        other_parent_user = User.objects.create_user(
            username="other_parent", password="password"
        )  # nosec B106
        other_parent = Adult.objects.create(
            user=other_parent_user,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="other@example.com",
        )
        UserOrganizationMembership.objects.get_or_create(
            user=other_parent_user,
            organization=self.organization,
            defaults={"role": "Parent", "is_active": True},
        )
        self.login_as_member(other_parent_user)
        url = reverse("travel:chaperone_signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(
                adult=other_parent, event=self.event
            ).exists()
        )

    def test_lead_can_add_eligible_parent(self):
        self.login_as_member(self.lead)
        url = reverse("travel:chaperone_signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url, {"adult": self.parent_adult.id})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            TravelParentChaperoneSignup.objects.filter(
                adult=self.parent_adult, event=self.event
            ).exists()
        )

    def test_lead_cannot_add_ineligible_parent(self):
        other_parent_user = User.objects.create_user(
            username="other_parent", password="password"
        )  # nosec B106
        other_parent = Adult.objects.create(
            user=other_parent_user,
            is_parent=True,
            login_enabled=True,
            email_updates=True,
            personal_email="other@example.com",
        )
        self.login_as_member(self.lead)
        url = reverse("travel:chaperone_signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url, {"adult": other_parent.id})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(
                adult=other_parent, event=self.event
            ).exists()
        )

    def test_student_cannot_sign_up_as_chaperone(self):
        self.login_as_member(self.student_user)
        url = reverse("travel:chaperone_signup", args=[self.program.id, self.event.id])
        self.client.post(url)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(event=self.event).exists()
        )

    def test_duplicate_signup_updates_departure(self):
        TravelParentChaperoneSignup.objects.create(
            adult=self.parent_adult, event=self.event
        )
        other_departure = TravelDeparture.objects.create(
            event=self.event,
            label="Bus 2",
            leave_date=timezone.now().date() + timedelta(days=31),
        )
        self.login_as_member(self.parent_user)
        url = reverse("travel:chaperone_signup", args=[self.program.id, self.event.id])
        resp = self.client.post(url, {"departure": other_departure.id})
        self.assertEqual(resp.status_code, 302)
        signup = TravelParentChaperoneSignup.objects.get(
            adult=self.parent_adult, event=self.event
        )
        self.assertEqual(signup.departure, other_departure)
        self.assertEqual(
            TravelParentChaperoneSignup.objects.filter(
                adult=self.parent_adult, event=self.event
            ).count(),
            1,
        )

    def test_chaperone_signup_blocked_for_past_event(self):
        past_event = TravelEvent.objects.create(
            program=self.program,
            name="Old Trip",
            start_date=timezone.now().date() - timedelta(days=20),
            end_date=timezone.now().date() - timedelta(days=16),
        )
        self.login_as_member(self.parent_user)
        url = reverse("travel:chaperone_signup", args=[self.program.id, past_event.id])
        self.client.post(url)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(
                adult=self.parent_adult, event=past_event
            ).exists()
        )

    def test_parent_can_cancel_own_chaperone_signup(self):
        signup = TravelParentChaperoneSignup.objects.create(
            adult=self.parent_adult, event=self.event
        )
        self.login_as_member(self.parent_user)
        url = reverse("travel:chaperone_cancel", args=[self.program.id, self.event.id])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(pk=signup.pk).exists()
        )
        self.assertIn(
            "Travel: You're no longer chaperoning Competition Trip",
            {m.subject for m in mail.outbox},
        )

    def test_lead_can_remove_chaperone(self):
        signup = TravelParentChaperoneSignup.objects.create(
            adult=self.parent_adult, event=self.event
        )
        self.login_as_member(self.lead)
        url = reverse("travel:chaperone_remove", args=[self.program.id, signup.pk])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(pk=signup.pk).exists()
        )

    def test_mentor_cannot_remove_chaperone(self):
        signup = TravelParentChaperoneSignup.objects.create(
            adult=self.parent_adult, event=self.event
        )
        self.login_as_member(self.mentor_user)
        url = reverse("travel:chaperone_remove", args=[self.program.id, signup.pk])
        self.client.post(url)
        self.assertTrue(
            TravelParentChaperoneSignup.objects.filter(pk=signup.pk).exists()
        )

    def test_list_shows_chaperone_ui_by_role(self):
        self.login_as_member(self.parent_user)
        url = reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        resp = self.client.get(url)
        html = resp.content.decode()
        self.assertIn("I'd like to chaperone", html)
        self.assertContains(
            resp,
            '<button type="submit" class="btn btn-primary">'
            '<i class="bi bi-person-plus me-1"></i>I\'d like to chaperone</button>',
            html=True,
        )

        # After signing up, the parent sees the cancel button instead.
        TravelParentChaperoneSignup.objects.create(
            adult=self.parent_adult, event=self.event
        )
        resp = self.client.get(url)
        html = resp.content.decode()
        self.assertNotIn("I'd like to chaperone", html)
        self.assertIn("I'm no longer available", html)
        self.assertIn(
            'class="btn btn-sm btn-outline-secondary js-confirm" '
            'data-confirm="Back out of chaperoning Competition Trip?"',
            html,
        )

        # Mentors see neither, leads see an inline add form.
        self.login_as_member(self.mentor_user)
        resp = self.client.get(url)
        html = resp.content.decode()
        self.assertNotIn("I'd like to chaperone", html)
        self.assertNotIn("I'm no longer available", html)

        self.login_as_member(self.lead)
        resp = self.client.get(url)
        html = resp.content.decode()
        self.assertIn("Add a parent", html)
        self.assertIn("Add chaperone", html)
        self.assertIn(
            'class="btn btn-sm btn-outline-secondary">Add chaperone</button>', html
        )

    # ── Delete ────────────────────────────────────────────────────────────

    def test_delete_is_lead_only(self):
        url = reverse("travel:event_delete", args=[self.program.id, self.event.id])
        for username in ("student", "mentor", "parent"):
            self.login_as_username(username)
            self.client.post(url)
            self.assertTrue(
                TravelEvent.objects.filter(pk=self.event.id).exists(), msg=username
            )

        self.login_as_member(self.lead)
        self.client.post(url)
        self.assertFalse(TravelEvent.objects.filter(pk=self.event.id).exists())

    # ── Sorting tests ─────────────────────────────────────────────────────

    def test_student_signups_sorted_by_preferred_name(self):
        s1 = Student.objects.create(
            legal_first_name="Zachary",
            preferred_first_name="Aaron",
            last_name="Smith",
            school=self.school,
            graduation_year=2027,
        )
        s2 = Student.objects.create(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
            school=self.school,
            graduation_year=2027,
        )
        s3 = Student.objects.create(
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Brown",
            school=self.school,
            graduation_year=2027,
        )
        for s in (s1, s2, s3):
            Enrollment.objects.create(student=s, program=self.program, active=True)

        # Create signups in reverse alphabetical order: Zachary (Aaron), Bob, Charles (Alice)
        TravelSignup.objects.create(student=s1, event=self.event)
        TravelSignup.objects.create(student=s2, event=self.event)
        TravelSignup.objects.create(student=s3, event=self.event)

        self.login_as_member(self.lead)
        resp = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertEqual(resp.status_code, 200)

        event = resp.context["events"][0]
        signup_names = [s.student.display_name for s in event.signups.all()]
        self.assertEqual(
            signup_names,
            ["Aaron Smith", "Alice Brown", "Bob Jones"],
        )

    def test_mentor_signups_sorted_by_preferred_name(self):
        m1 = Adult.objects.create(
            legal_first_name="Zachary",
            preferred_first_name="Aaron",
            last_name="Smith",
            is_mentor=True,
            mentor_active=True,
            personal_email="m1@example.com",
        )
        m2 = Adult.objects.create(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
            is_mentor=True,
            mentor_active=True,
            personal_email="m2@example.com",
        )
        m3 = Adult.objects.create(
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Brown",
            is_mentor=True,
            mentor_active=True,
            personal_email="m3@example.com",
        )

        # Create mentor signups in non-alphabetical order
        TravelMentorSignup.objects.create(adult=m1, event=self.event)
        TravelMentorSignup.objects.create(adult=m2, event=self.event)
        TravelMentorSignup.objects.create(adult=m3, event=self.event)

        self.login_as_member(self.lead)
        resp = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertEqual(resp.status_code, 200)

        event = resp.context["events"][0]
        mentor_names = [s.adult.display_name for s in event.mentor_signups.all()]
        self.assertEqual(
            mentor_names,
            ["Aaron Smith", "Alice Brown", "Bob Jones"],
        )

    def test_parent_chaperones_sorted_by_preferred_name(self):
        p1 = Adult.objects.create(
            legal_first_name="Zachary",
            preferred_first_name="Aaron",
            last_name="Smith",
            is_parent=True,
            personal_email="p1@example.com",
        )
        p2 = Adult.objects.create(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
            is_parent=True,
            personal_email="p2@example.com",
        )
        p3 = Adult.objects.create(
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Brown",
            is_parent=True,
            personal_email="p3@example.com",
        )

        # Create chaperone signups in non-alphabetical order
        TravelParentChaperoneSignup.objects.create(adult=p1, event=self.event)
        TravelParentChaperoneSignup.objects.create(adult=p2, event=self.event)
        TravelParentChaperoneSignup.objects.create(adult=p3, event=self.event)

        self.login_as_member(self.lead)
        resp = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertEqual(resp.status_code, 200)

        event = resp.context["events"][0]
        chaperone_names = [s.adult.display_name for s in event.parent_chaperones.all()]
        self.assertEqual(
            chaperone_names,
            ["Aaron Smith", "Alice Brown", "Bob Jones"],
        )

    def test_staff_signup_form_students_sorted_by_preferred_name(self):
        s1 = Student.objects.create(
            legal_first_name="Zachary",
            preferred_first_name="Aaron",
            last_name="Smith",
            school=self.school,
            graduation_year=2027,
        )
        s2 = Student.objects.create(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
            school=self.school,
            graduation_year=2027,
        )
        s3 = Student.objects.create(
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Brown",
            school=self.school,
            graduation_year=2027,
        )
        for s in (s1, s2, s3):
            Enrollment.objects.create(student=s, program=self.program, active=True)

        form = TravelStaffSignupForm(program=self.program)
        student_names = [s.display_name for s in form.fields["student"].queryset]
        self.assertEqual(
            student_names,
            ["Aaron Smith", "Alice Brown", "Bob Jones", "Test Student"],
        )

    def test_chaperone_staff_form_adults_sorted_by_preferred_name(self):
        self.parent_adult.legal_first_name = "David"
        self.parent_adult.last_name = "Parent"
        self.parent_adult.save()

        p1 = Adult.objects.create(
            legal_first_name="Zachary",
            preferred_first_name="Aaron",
            last_name="Smith",
            is_parent=True,
            personal_email="p1@example.com",
        )
        p2 = Adult.objects.create(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
            is_parent=True,
            personal_email="p2@example.com",
        )
        p3 = Adult.objects.create(
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Brown",
            is_parent=True,
            personal_email="p3@example.com",
        )
        for p in (p1, p2, p3):
            AdultStudentRelationship.objects.create(adult=p, student=self.student)

        form = TravelParentChaperoneStaffForm(program=self.program)
        adult_names = [a.display_name for a in form.fields["adult"].queryset]
        self.assertEqual(
            adult_names,
            ["Aaron Smith", "Alice Brown", "Bob Jones", "David Parent"],
        )

    def test_parent_view_children_sorted_by_preferred_name(self):
        s1 = Student.objects.create(
            legal_first_name="Zachary",
            preferred_first_name="Aaron",
            last_name="Smith",
            school=self.school,
            graduation_year=2027,
        )
        s2 = Student.objects.create(
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
            school=self.school,
            graduation_year=2027,
        )
        s3 = Student.objects.create(
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Brown",
            school=self.school,
            graduation_year=2027,
        )
        for s in (s1, s2, s3):
            AdultStudentRelationship.objects.create(adult=self.parent_adult, student=s)

        self.login_as_member(self.parent_user)
        resp = self.client.get(
            reverse("travel:event_detail", args=[self.program.id, self.event.pk])
        )
        self.assertEqual(resp.status_code, 200)

        parent_rows = resp.context["parent_rows"]
        child_names = [r["student"].display_name for r in parent_rows]
        self.assertEqual(
            child_names,
            ["Aaron Smith", "Alice Brown", "Bob Jones", "Test Student"],
        )

    def test_decision_notification_reaches_student_and_each_eligible_guardian(self):
        signup = TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )
        self.login_as_member(self.parent_user)

        self.client.post(
            reverse("travel:signup_approve", args=[self.program.pk, signup.pk]),
            {"approval_token": signup.approval_token},
        )

        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )

    def test_event_update_notifies_pending_signup_without_exposing_other_families(self):
        from travel.services import notify_approved_trip_changes

        TravelSignup.objects.create(
            student=self.student,
            event=self.event,
            status=TravelSignup.INTERESTED,
        )

        notify_approved_trip_changes(
            self.event.pk,
            self.organization.pk,
            [
                {
                    "title": "Departure",
                    "detail": "Changed schedule",
                    "item_type": "departure",
                    "field_name": "leave_date",
                }
            ],
        )

        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {"student@example.com", "parent@example.com"},
        )
        self.assertTrue(
            all("Changed schedule" in message.body for message in mail.outbox)
        )

    def test_event_cancellation_notifies_active_families_and_signed_adults(self):
        signup = TravelSignup.objects.create(
            organization=self.organization,
            student=self.student,
            event=self.event,
            status=TravelSignup.APPROVED,
            approved_total=Decimal("300.00"),
            balance_amount=Decimal("300.00"),
        )
        TravelMentorSignup.objects.create(
            organization=self.organization,
            adult=self.mentor_adult,
            event=self.event,
        )
        TravelParentChaperoneSignup.objects.create(
            organization=self.organization,
            adult=self.parent_adult,
            event=self.event,
        )
        self.login_as_member(self.lead)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("travel:event_delete", args=[self.program.pk, self.event.pk])
            )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(TravelEvent.objects.filter(pk=self.event.pk).exists())
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {
                "student@example.com",
                "parent@example.com",
                "mentor@example.com",
            },
        )
        for message in mail.outbox:
            self.assertIn("cancelled", message.subject.lower())
            self.assertIn(self.event.name, message.body)
            self.assertNotIn("/travel/", message.body)


class TravelOrganizationCreationTests(TestCase):
    organization_owned_models = (
        TravelEvent,
        TravelDeparture,
        TravelCostOption,
        TravelMentorSignup,
        TravelParentChaperoneSignup,
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._default_org_hook_models = []
        for model in cls.organization_owned_models:
            if post_init.disconnect(
                dispatch_uid=f"default-test-org-{model._meta.label}", sender=model
            ):
                cls._default_org_hook_models.append(model)

    @classmethod
    def tearDownClass(cls):
        try:
            if cls._default_org_hook_models:
                from momentum.test_runner import install_default_test_org_hook

                install_default_test_org_hook()
        finally:
            super().tearDownClass()

    def setUp(self):
        self.organization = Organization.objects.create(
            name="Travel Ownership Org",
            subdomain="travel-ownership",
        )
        self.host = "travel-ownership.localhost"
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="travel", defaults={"name": "Travel"}
        )
        self.program = Program.objects.create(
            organization=self.organization, name="Travel Ownership Program"
        )
        self.program.features.add(self.feature)
        self.lead = User.objects.create_user(
            username="travel-ownership-lead", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=self.lead,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        self.lead_adult = Adult.objects.create(
            organization=self.organization,
            user=self.lead,
            legal_first_name="Taylor",
            last_name="Mentor",
            is_mentor=True,
        )
        self.parent_user = User.objects.create_user(
            username="travel-ownership-parent", password="password"
        )  # nosec B106
        self.parent = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parker",
            last_name="Parent",
            is_parent=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.parent_user,
            organization=self.organization,
            defaults={"role": "Parent", "is_active": True},
        )
        self.school = School.objects.create(name="Travel Ownership School")
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Sam",
            last_name="Student",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            organization=self.organization,
            student=self.student,
            program=self.program,
            active=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=self.parent,
            student=self.student,
        )
        self.start_date = timezone.localdate() + timedelta(days=30)
        self.event = TravelEvent.objects.create(
            organization=self.organization,
            program=self.program,
            name="Existing Ownership Trip",
            start_date=self.start_date,
            end_date=self.start_date + timedelta(days=2),
        )
        self.departure = TravelDeparture.objects.create(
            organization=self.organization,
            event=self.event,
            label="Existing Bus",
            leave_date=self.start_date,
        )
        self.cost_option = TravelCostOption.objects.create(
            organization=self.organization,
            event=self.event,
            name="Existing Hotel",
            amount="100.00",
        )

    def login_as_member(self, user, *, organization=None, host=None):
        organization = organization or self.organization
        return scoped_login(
            self.client,
            user,
            organization=organization,
            host=host or self.host,
            login_email=user.email or f"{user.username}@example.test",
        )

    def tenant_post(self, url, data=None, user=None, organization=None):
        login_organization = organization or self.organization
        login_host = (
            f"{login_organization.subdomain}.localhost"
            if login_organization != self.organization
            else self.host
        )
        self.login_as_member(
            user or self.lead,
            organization=login_organization,
            host=login_host,
        )
        return self.client.post(url, data=data or {}, HTTP_HOST=self.host)

    def tenant_get(self, url, user=None):
        self.login_as_member(user or self.lead, host=self.host)
        return self.client.get(url, HTTP_HOST=self.host)

    def test_mentor_remove_rejects_foreign_and_inconsistent_signups(self):
        foreign_organization = Organization.objects.create(
            name="Travel Remove Foreign",
            subdomain="travel-remove-foreign",
        )
        foreign_program = Program.objects.create(organization=foreign_organization)
        foreign_event = TravelEvent.objects.create(
            organization=foreign_organization,
            program=foreign_program,
            name="Foreign Removal Trip",
            start_date=self.start_date,
            end_date=self.start_date + timedelta(days=2),
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=foreign_event,
            label="Foreign departure",
            leave_date=self.start_date,
        )
        foreign_adult = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Mentor",
            is_mentor=True,
        )
        local_adult = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Local",
            last_name="Mentor",
            is_mentor=True,
        )
        signups = [
            TravelMentorSignup.objects.create(
                organization=foreign_organization,
                adult=local_adult,
                event=self.event,
            ),
            TravelMentorSignup.objects.create(
                organization=self.organization,
                adult=foreign_adult,
                event=self.event,
            ),
            TravelMentorSignup.objects.create(
                organization=self.organization,
                adult=self.lead_adult,
                event=self.event,
                departure=foreign_departure,
            ),
        ]

        with (
            patch("travel.views.log_deletion") as log_deletion,
            patch("travel.views.notify_mentor_signup_cancelled") as notify,
        ):
            for signup in signups:
                response = self.tenant_post(
                    reverse("travel:mentor_remove", args=[self.program.pk, signup.pk])
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse("home"))
                self.assertTrue(
                    TravelMentorSignup.objects.filter(pk=signup.pk).exists()
                )

        log_deletion.assert_not_called()
        notify.assert_not_called()

    def test_mentor_departure_edit_rejects_foreign_and_inconsistent_signups(self):
        foreign_organization = Organization.objects.create(
            name="Travel Departure Foreign",
            subdomain="travel-departure-foreign",
        )
        foreign_program = Program.objects.create(organization=foreign_organization)
        foreign_event = TravelEvent.objects.create(
            organization=foreign_organization,
            program=foreign_program,
            name="Foreign Departure Trip",
            start_date=self.start_date,
            end_date=self.start_date + timedelta(days=2),
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=foreign_event,
            label="Foreign departure",
            leave_date=self.start_date,
        )
        foreign_adult = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Mentor",
            is_mentor=True,
        )
        local_adult = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Local",
            last_name="Mentor",
            is_mentor=True,
        )
        signups = [
            TravelMentorSignup.objects.create(
                organization=foreign_organization,
                adult=foreign_adult,
                event=foreign_event,
            ),
            TravelMentorSignup.objects.create(
                organization=foreign_organization,
                adult=self.lead_adult,
                event=self.event,
            ),
            TravelMentorSignup.objects.create(
                organization=self.organization,
                adult=foreign_adult,
                event=self.event,
            ),
            TravelMentorSignup.objects.create(
                organization=self.organization,
                adult=local_adult,
                event=self.event,
                departure=foreign_departure,
            ),
        ]

        expected_departure_ids = [None, None, None, foreign_departure.pk]
        for signup, expected_departure_id in zip(signups, expected_departure_ids):
            response = self.tenant_post(
                reverse("travel:mentor_departure", args=[self.program.pk, signup.pk]),
                {"departure": self.departure.pk},
            )

            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, reverse("home"))
            signup.refresh_from_db()
            self.assertEqual(signup.departure_id, expected_departure_id)

    def test_signup_mutation_views_reject_foreign_owned_signup(self):
        foreign_organization = Organization.objects.create(
            name="Travel Mutation Beta",
            subdomain="travel-mutation-beta",
        )
        foreign_program = Program.objects.create(organization=foreign_organization)
        foreign_program.features.add(self.feature)
        foreign_user = User.objects.create_user(
            username="travel-mutation-foreign-student", password="password"
        )  # nosec B106
        foreign_student = Student.objects.create(
            organization=foreign_organization,
            user=foreign_user,
            legal_first_name="Foreign",
            last_name="Student",
        )
        UserOrganizationMembership.objects.get_or_create(
            user=foreign_user,
            organization=foreign_organization,
            defaults={"role": "Student", "is_active": True},
        )
        Enrollment.objects.create(
            organization=foreign_organization,
            student=foreign_student,
            program=foreign_program,
            active=True,
        )
        foreign_event = TravelEvent.objects.create(
            organization=foreign_organization,
            program=foreign_program,
            name="Foreign Trip",
            start_date=self.start_date,
            end_date=self.start_date + timedelta(days=2),
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=foreign_event,
            label="Foreign Bus",
            leave_date=self.start_date,
        )
        foreign_signup = TravelSignup.objects.create(
            organization=foreign_organization,
            student=foreign_student,
            event=foreign_event,
            departure=foreign_departure,
            status=TravelSignup.APPROVED,
        )

        self.tenant_post(
            reverse(
                "travel:signup_departure", args=[self.program.pk, foreign_signup.pk]
            ),
            {"departure": self.departure.pk},
        )
        self.tenant_post(
            reverse("travel:signup_edit", args=[self.program.pk, foreign_signup.pk]),
            {"departure": self.departure.pk},
            user=foreign_user,
            organization=foreign_organization,
        )

        foreign_signup.refresh_from_db()
        self.assertEqual(foreign_signup.departure, foreign_departure)
        self.assertEqual(foreign_signup.status, TravelSignup.APPROVED)
        self.assertEqual(mail.outbox, [])

    def create_foreign_event_children(self):
        foreign_organization = Organization.objects.create(
            name="Travel Child Beta",
            subdomain="travel-child-beta",
        )
        departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=self.event,
            label="Beta Private Departure",
            leave_date=self.start_date + timedelta(days=1),
            meeting_location="Beta Private Location",
        )
        cost_option = TravelCostOption.objects.create(
            organization=foreign_organization,
            event=self.event,
            name="Beta Private Cost",
            amount="300.00",
            sort_order=99,
        )
        return departure, cost_option

    def test_event_delete_refuses_foreign_cascades_and_related_link_changes(self):
        foreign_organization = Organization.objects.create(
            name="Travel Delete Beta",
            subdomain="travel-delete-beta",
        )
        foreign_departure, foreign_cost = self.create_foreign_event_children()
        foreign_student = Student.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Signup Student",
        )
        foreign_student_with_departure = Student.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Departure Student",
        )
        foreign_student_with_cost = Student.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Cost Student",
        )
        foreign_program = Program.objects.create(
            organization=foreign_organization, name="Foreign Travel Program"
        )
        foreign_event = TravelEvent.objects.create(
            organization=foreign_organization,
            program=foreign_program,
            name="Foreign Trip",
            start_date=self.start_date,
            end_date=self.start_date + timedelta(days=2),
        )
        direct_signup = TravelSignup.objects.create(
            organization=foreign_organization,
            student=foreign_student,
            event=self.event,
        )
        departure_signup = TravelSignup.objects.create(
            organization=foreign_organization,
            student=foreign_student_with_departure,
            event=foreign_event,
            departure=self.departure,
        )
        cost_signup = TravelSignup.objects.create(
            organization=foreign_organization,
            student=foreign_student_with_cost,
            event=foreign_event,
        )
        cost_signup.cost_items.add(self.cost_option)
        foreign_mentor = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Mentor",
            is_mentor=True,
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Parent",
            is_parent=True,
        )
        mentor_signup = TravelMentorSignup.objects.create(
            organization=foreign_organization,
            adult=foreign_mentor,
            event=self.event,
        )
        parent_signup = TravelParentChaperoneSignup.objects.create(
            organization=foreign_organization,
            adult=foreign_parent,
            event=self.event,
        )

        with patch("audit.mixins.log_deletion") as log_deletion:
            response = self.tenant_post(
                reverse("travel:event_delete", args=[self.program.pk, self.event.pk])
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(TravelEvent.objects.filter(pk=self.event.pk).exists())
        self.assertTrue(
            TravelDeparture.objects.filter(pk=foreign_departure.pk).exists()
        )
        self.assertTrue(TravelCostOption.objects.filter(pk=foreign_cost.pk).exists())
        self.assertTrue(TravelSignup.objects.filter(pk=direct_signup.pk).exists())
        departure_signup.refresh_from_db()
        self.assertEqual(departure_signup.departure_id, self.departure.pk)
        cost_signup.refresh_from_db()
        self.assertTrue(cost_signup.cost_items.filter(pk=self.cost_option.pk).exists())
        self.assertTrue(TravelMentorSignup.objects.filter(pk=mentor_signup.pk).exists())
        self.assertTrue(
            TravelParentChaperoneSignup.objects.filter(pk=parent_signup.pk).exists()
        )
        log_deletion.assert_not_called()

    def test_event_edit_hides_foreign_departures_and_costs(self):
        self.create_foreign_event_children()

        response = self.tenant_get(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Beta Private Departure")
        self.assertNotContains(response, "Beta Private Cost")

    def test_event_edit_cannot_modify_foreign_departures_and_costs(self):
        foreign_departure, foreign_cost = self.create_foreign_event_children()
        payload = {
            "name": self.event.name,
            "start_date": self.start_date.isoformat(),
            "end_date": (self.start_date + timedelta(days=2)).isoformat(),
            "location_name": self.event.location_name,
            "location_address": self.event.location_address,
            "description": self.event.description,
            "departures-TOTAL_FORMS": "2",
            "departures-INITIAL_FORMS": "2",
            "departures-MIN_NUM_FORMS": "0",
            "departures-MAX_NUM_FORMS": "1000",
            "departures-0-id": str(self.departure.pk),
            "departures-0-label": self.departure.label,
            "departures-0-leave_date": self.departure.leave_date.isoformat(),
            "departures-0-leave_time": "",
            "departures-0-meeting_location": self.departure.meeting_location,
            "departures-0-notes": self.departure.notes,
            "departures-1-id": str(foreign_departure.pk),
            "departures-1-label": "Tampered Foreign Departure",
            "departures-1-leave_date": foreign_departure.leave_date.isoformat(),
            "departures-1-leave_time": "",
            "departures-1-meeting_location": foreign_departure.meeting_location,
            "departures-1-notes": foreign_departure.notes,
            "costs-TOTAL_FORMS": "2",
            "costs-INITIAL_FORMS": "2",
            "costs-MIN_NUM_FORMS": "0",
            "costs-MAX_NUM_FORMS": "1000",
            "costs-0-id": str(self.cost_option.pk),
            "costs-0-name": self.cost_option.name,
            "costs-0-amount": str(self.cost_option.amount),
            "costs-0-unit_label": self.cost_option.unit_label,
            "costs-0-notes": self.cost_option.notes,
            "costs-0-sort_order": str(self.cost_option.sort_order),
            "costs-1-id": str(foreign_cost.pk),
            "costs-1-name": "Tampered Foreign Cost",
            "costs-1-amount": "999.00",
            "costs-1-unit_label": foreign_cost.unit_label,
            "costs-1-notes": foreign_cost.notes,
            "costs-1-sort_order": str(foreign_cost.sort_order),
        }

        self.tenant_post(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
            payload,
        )

        foreign_departure.refresh_from_db()
        foreign_cost.refresh_from_db()
        self.assertEqual(foreign_departure.label, "Beta Private Departure")
        self.assertEqual(foreign_cost.name, "Beta Private Cost")
        self.assertEqual(foreign_cost.amount, 300)

    def test_mentor_signup_rejects_foreign_adult_profile(self):
        foreign_organization = Organization.objects.create(
            name="Travel Mentor Profile Beta",
            subdomain="travel-mentor-profile-beta",
        )
        foreign_mentor = User.objects.create_user(
            username="foreign-profile-lead", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=foreign_mentor,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        foreign_adult = Adult.objects.create(
            organization=foreign_organization,
            user=foreign_mentor,
            legal_first_name="Foreign",
            last_name="Mentor",
            is_mentor=True,
        )

        self.tenant_post(
            reverse("travel:mentor_signup", args=[self.program.pk, self.event.pk]),
            user=foreign_mentor,
        )

        self.assertFalse(
            TravelMentorSignup.objects.filter(
                event=self.event, adult=foreign_adult
            ).exists()
        )

    def create_foreign_parent_linked_to_local_student(self):
        foreign_organization = Organization.objects.create(
            name="Travel Parent Profile Beta",
            subdomain="travel-parent-profile-beta",
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Parent",
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=foreign_parent,
            student=self.student,
        )
        return foreign_parent

    def test_parent_eligibility_form_excludes_foreign_adult(self):
        foreign_parent = self.create_foreign_parent_linked_to_local_student()
        form = TravelParentChaperoneStaffForm(program=self.program)

        self.assertIn(self.parent, form.fields["adult"].queryset)
        self.assertNotIn(foreign_parent, form.fields["adult"].queryset)

    def test_mentor_staff_form_offers_only_active_local_mentors(self):
        active_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Active",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )
        inactive_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Inactive",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=False,
        )
        foreign_organization = Organization.objects.create(
            name="Foreign Mentor Organization",
            subdomain="foreign-mentor-organization",
        )
        foreign_mentor = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )

        form = TravelMentorStaffSignupForm(
            program=self.program,
            departures=self.event.departures.all(),
        )

        self.assertIn(active_mentor, form.fields["adult"].queryset)
        self.assertNotIn(inactive_mentor, form.fields["adult"].queryset)
        self.assertNotIn(foreign_mentor, form.fields["adult"].queryset)

    def test_lead_can_add_active_local_mentor_to_trip(self):
        active_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="New",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )

        response = self.tenant_post(
            reverse("travel:mentor_add", args=[self.program.pk, self.event.pk]),
            {f"mentor-{self.event.pk}-adult": str(active_mentor.pk)},
        )

        self.assertEqual(response.status_code, 302)
        signup = TravelMentorSignup.objects.for_organization(self.organization).get(
            event=self.event, adult=active_mentor
        )
        self.assertEqual(signup.organization, self.organization)
        self.assertEqual(signup.departure, self.departure)

    def test_non_lead_cannot_add_mentor_to_trip(self):
        active_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="New",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )

        response = self.tenant_post(
            reverse("travel:mentor_add", args=[self.program.pk, self.event.pk]),
            {f"mentor-{self.event.pk}-adult": str(active_mentor.pk)},
            user=self.parent_user,
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            TravelMentorSignup.objects.filter(
                event=self.event, adult=active_mentor
            ).exists()
        )

    def test_lead_cannot_add_foreign_mentor_to_trip(self):
        foreign_organization = Organization.objects.create(
            name="Foreign Mentor Organization",
            subdomain="foreign-mentor-organization",
        )
        foreign_mentor = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )

        response = self.tenant_post(
            reverse("travel:mentor_add", args=[self.program.pk, self.event.pk]),
            {f"mentor-{self.event.pk}-adult": str(foreign_mentor.pk)},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            TravelMentorSignup.objects.filter(
                event=self.event, adult=foreign_mentor
            ).exists()
        )

    def test_lead_cannot_add_foreign_parent_as_chaperone(self):
        foreign_parent = self.create_foreign_parent_linked_to_local_student()

        self.tenant_post(
            reverse("travel:chaperone_signup", args=[self.program.pk, self.event.pk]),
            {"adult": str(foreign_parent.pk)},
        )

        self.assertFalse(
            TravelParentChaperoneSignup.objects.filter(
                event=self.event, adult=foreign_parent
            ).exists()
        )

    def test_event_detail_hides_foreign_adult_and_child_links(self):
        foreign_departure, foreign_cost = self.create_foreign_event_children()
        foreign_organization = foreign_departure.organization
        foreign_mentor = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Mentor Roster",
            is_mentor=True,
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Parent Roster",
            is_parent=True,
        )
        TravelMentorSignup.objects.create(
            organization=self.organization,
            adult=foreign_mentor,
            event=self.event,
        )
        TravelParentChaperoneSignup.objects.create(
            organization=self.organization,
            adult=foreign_parent,
            event=self.event,
        )

        response = self.tenant_get(
            reverse("travel:event_detail", args=[self.program.pk, self.event.pk])
        )

        self.assertEqual(response.status_code, 200)
        for foreign_value in (
            "Beta Private Departure",
            "Beta Private Cost",
            "Foreign Mentor Roster",
            "Foreign Parent Roster",
        ):
            with self.subTest(value=foreign_value):
                self.assertNotContains(response, foreign_value)

    def test_cancel_views_do_not_mutate_mismatched_adult_signups(self):
        foreign_organization = Organization.objects.create(
            name="Travel Cancel Beta",
            subdomain="travel-cancel-beta",
        )
        foreign_parent_user = User.objects.create_user(
            username="foreign-parent-cancel", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=foreign_parent_user,
            organization=self.organization,
            role="Parent",
            is_active=True,
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_organization,
            user=foreign_parent_user,
            legal_first_name="Foreign",
            last_name="Cancel Parent",
            is_parent=True,
        )
        parent_signup = TravelParentChaperoneSignup.objects.create(
            organization=self.organization,
            adult=foreign_parent,
            event=self.event,
        )
        foreign_mentor_user = User.objects.create_user(
            username="foreign-mentor-cancel", password="password"
        )  # nosec B106
        UserOrganizationMembership.objects.create(
            user=foreign_mentor_user,
            organization=self.organization,
            role="Mentor",
            is_active=True,
        )
        foreign_mentor = Adult.objects.create(
            organization=foreign_organization,
            user=foreign_mentor_user,
            legal_first_name="Foreign",
            last_name="Cancel Mentor",
            is_mentor=True,
        )
        mentor_signup = TravelMentorSignup.objects.create(
            organization=self.organization,
            adult=foreign_mentor,
            event=self.event,
        )

        with (
            patch(
                "travel.views.notify_parent_chaperone_signup_cancelled"
            ) as notify_parent,
            patch("travel.views.notify_mentor_signup_cancelled") as notify_mentor,
        ):
            self.tenant_post(
                reverse(
                    "travel:chaperone_cancel", args=[self.program.pk, self.event.pk]
                ),
                user=foreign_parent_user,
            )
            self.tenant_post(
                reverse("travel:mentor_cancel", args=[self.program.pk, self.event.pk]),
                user=foreign_mentor_user,
            )

        self.assertTrue(
            TravelParentChaperoneSignup.objects.filter(pk=parent_signup.pk).exists()
        )
        self.assertTrue(TravelMentorSignup.objects.filter(pk=mentor_signup.pk).exists())
        notify_parent.assert_not_called()
        notify_mentor.assert_not_called()

    def test_lead_actions_ignore_mismatched_adult_signups(self):
        foreign_organization = Organization.objects.create(
            name="Travel Lead Action Beta",
            subdomain="travel-lead-action-beta",
        )
        foreign_mentor = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Driver",
            is_mentor=True,
        )
        foreign_parent = Adult.objects.create(
            organization=foreign_organization,
            legal_first_name="Foreign",
            last_name="Removed Parent",
            is_parent=True,
        )
        mentor_signup = TravelMentorSignup.objects.create(
            organization=self.organization,
            adult=foreign_mentor,
            event=self.event,
        )
        parent_signup = TravelParentChaperoneSignup.objects.create(
            organization=self.organization,
            adult=foreign_parent,
            event=self.event,
        )

        self.tenant_post(
            reverse(
                "travel:mentor_driver_toggle",
                args=[self.program.pk, mentor_signup.pk],
            )
        )
        self.tenant_post(
            reverse(
                "travel:chaperone_remove",
                args=[self.program.pk, parent_signup.pk],
            )
        )

        mentor_signup.refresh_from_db()
        self.assertFalse(mentor_signup.is_driver)
        self.assertTrue(
            TravelParentChaperoneSignup.objects.filter(pk=parent_signup.pk).exists()
        )

    def test_mentor_signup_refuses_foreign_ownership_collision(self):
        foreign_organization = Organization.objects.create(
            name="Travel Mentor Collision Beta",
            subdomain="travel-mentor-collision-beta",
        )
        foreign_signup = TravelMentorSignup.objects.create(
            organization=foreign_organization,
            adult=self.lead_adult,
            event=self.event,
        )

        self.tenant_post(
            reverse("travel:mentor_signup", args=[self.program.pk, self.event.pk])
        )

        self.assertTrue(
            TravelMentorSignup.objects.filter(pk=foreign_signup.pk).exists()
        )
        self.assertFalse(
            TravelMentorSignup.objects.for_organization(self.organization)
            .filter(adult=self.lead_adult, event=self.event)
            .exists()
        )

    def test_parent_signup_refuses_foreign_ownership_collision(self):
        foreign_organization = Organization.objects.create(
            name="Travel Parent Collision Beta",
            subdomain="travel-parent-collision-beta",
        )
        foreign_signup = TravelParentChaperoneSignup.objects.create(
            organization=foreign_organization,
            adult=self.parent,
            event=self.event,
        )

        self.tenant_post(
            reverse("travel:chaperone_signup", args=[self.program.pk, self.event.pk]),
            {"adult": str(self.parent.pk)},
        )

        self.assertTrue(
            TravelParentChaperoneSignup.objects.filter(pk=foreign_signup.pk).exists()
        )
        self.assertFalse(
            TravelParentChaperoneSignup.objects.for_organization(self.organization)
            .filter(adult=self.parent, event=self.event)
            .exists()
        )

    def test_signup_paths_do_not_attach_foreign_departure(self):
        foreign_organization = Organization.objects.create(
            name="Travel Departure Beta",
            subdomain="travel-departure-beta",
        )
        foreign_departure = TravelDeparture.objects.create(
            organization=foreign_organization,
            event=self.event,
            label="Beta Private Departure",
            leave_date=self.start_date + timedelta(days=1),
        )

        self.tenant_post(
            reverse("travel:mentor_signup", args=[self.program.pk, self.event.pk]),
            {"departure": str(foreign_departure.pk)},
        )
        self.tenant_post(
            reverse("travel:chaperone_signup", args=[self.program.pk, self.event.pk]),
            {
                "adult": str(self.parent.pk),
                "departure": str(foreign_departure.pk),
            },
        )
        self.tenant_post(
            reverse("travel:signup", args=[self.program.pk, self.event.pk]),
            {
                "student": str(self.student.pk),
                "departure": str(foreign_departure.pk),
            },
            user=self.lead,
        )

        mentor_signup = TravelMentorSignup.objects.for_organization(
            self.organization
        ).get(event=self.event, adult=self.lead_adult)
        parent_signup = TravelParentChaperoneSignup.objects.for_organization(
            self.organization
        ).get(event=self.event, adult=self.parent)
        self.assertEqual(mentor_signup.departure, self.departure)
        self.assertEqual(parent_signup.departure, self.departure)
        self.assertFalse(
            TravelSignup.objects.for_organization(self.organization)
            .filter(event=self.event, student=self.student)
            .exists()
        )

    def test_lead_creates_trip_departures_and_costs_with_tenant_ownership(self):
        payload = {
            "name": "New Ownership Trip",
            "start_date": self.start_date.isoformat(),
            "end_date": (self.start_date + timedelta(days=2)).isoformat(),
            "location_name": "Local Venue",
            "location_address": "1 Local Street",
            "description": "",
            "departures-TOTAL_FORMS": "1",
            "departures-INITIAL_FORMS": "0",
            "departures-MIN_NUM_FORMS": "0",
            "departures-MAX_NUM_FORMS": "1000",
            "departures-0-label": "New Bus",
            "departures-0-leave_date": self.start_date.isoformat(),
            "departures-0-leave_time": "",
            "departures-0-meeting_location": "School",
            "departures-0-notes": "",
            "costs-TOTAL_FORMS": "1",
            "costs-INITIAL_FORMS": "0",
            "costs-MIN_NUM_FORMS": "0",
            "costs-MAX_NUM_FORMS": "1000",
            "costs-0-name": "New Hotel",
            "costs-0-amount": "125.00",
            "costs-0-unit_label": "per person",
            "costs-0-notes": "",
            "costs-0-sort_order": "0",
        }

        response = self.tenant_post(
            reverse("travel:event_create", args=[self.program.pk]), payload
        )

        self.assertEqual(response.status_code, 302)
        event = TravelEvent.objects.for_organization(self.organization).get(
            name="New Ownership Trip"
        )
        self.assertEqual(event.program, self.program)
        self.assertEqual(
            event.departures.get(label="New Bus").organization, self.organization
        )
        self.assertEqual(
            event.cost_options.get(name="New Hotel").organization, self.organization
        )

    def test_event_update_assigns_organization_only_to_new_inline_rows(self):
        payload = {
            "name": self.event.name,
            "start_date": self.start_date.isoformat(),
            "end_date": (self.start_date + timedelta(days=2)).isoformat(),
            "location_name": "",
            "location_address": "",
            "description": "",
            "departures-TOTAL_FORMS": "2",
            "departures-INITIAL_FORMS": "1",
            "departures-MIN_NUM_FORMS": "0",
            "departures-MAX_NUM_FORMS": "1000",
            "departures-0-id": str(self.departure.pk),
            "departures-0-label": "Existing Bus Updated",
            "departures-0-leave_date": self.start_date.isoformat(),
            "departures-0-leave_time": "",
            "departures-0-meeting_location": "School",
            "departures-0-notes": "",
            "departures-1-label": "Added Bus",
            "departures-1-leave_date": self.start_date.isoformat(),
            "departures-1-leave_time": "",
            "departures-1-meeting_location": "Other Location",
            "departures-1-notes": "",
            "costs-TOTAL_FORMS": "2",
            "costs-INITIAL_FORMS": "1",
            "costs-MIN_NUM_FORMS": "0",
            "costs-MAX_NUM_FORMS": "1000",
            "costs-0-id": str(self.cost_option.pk),
            "costs-0-name": "Existing Hotel Updated",
            "costs-0-amount": "100.00",
            "costs-0-unit_label": "per person",
            "costs-0-notes": "",
            "costs-0-sort_order": "0",
            "costs-1-name": "Added Cost",
            "costs-1-amount": "25.00",
            "costs-1-unit_label": "per person",
            "costs-1-notes": "",
            "costs-1-sort_order": "1",
        }

        response = self.tenant_post(
            reverse("travel:event_edit", args=[self.program.pk, self.event.pk]),
            payload,
        )

        self.assertEqual(response.status_code, 302)
        self.departure.refresh_from_db()
        self.cost_option.refresh_from_db()
        self.assertEqual(self.departure.organization, self.organization)
        self.assertEqual(self.cost_option.organization, self.organization)
        self.assertEqual(
            self.event.departures.get(label="Added Bus").organization,
            self.organization,
        )
        self.assertEqual(
            self.event.cost_options.get(name="Added Cost").organization,
            self.organization,
        )

    def test_mentor_and_parent_signup_creation_is_tenant_owned_and_idempotent(self):
        mentor_url = reverse(
            "travel:mentor_signup", args=[self.program.pk, self.event.pk]
        )
        parent_url = reverse(
            "travel:chaperone_signup", args=[self.program.pk, self.event.pk]
        )

        self.tenant_post(mentor_url)
        self.tenant_post(mentor_url)
        self.tenant_post(parent_url, user=self.parent_user)
        self.tenant_post(parent_url, user=self.parent_user)

        mentor_signup = TravelMentorSignup.objects.for_organization(
            self.organization
        ).get(event=self.event, adult__user=self.lead)
        parent_signup = TravelParentChaperoneSignup.objects.for_organization(
            self.organization
        ).get(event=self.event, adult=self.parent)
        self.assertEqual(mentor_signup.organization, self.organization)
        self.assertEqual(parent_signup.organization, self.organization)
        self.assertEqual(
            TravelMentorSignup.objects.for_organization(self.organization)
            .filter(event=self.event)
            .count(),
            1,
        )
        self.assertEqual(
            TravelParentChaperoneSignup.objects.for_organization(self.organization)
            .filter(event=self.event)
            .count(),
            1,
        )
