import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from outreach.models import OutreachMentorSignup
from outreach.tests.factories import create_outreach_event
from programs.models import Adult, Program, ProgramFeature, RolePermission
from travel.models import TravelEvent, TravelMentorSignup


class MentorDashboardOutreachTests(TestCase):
    """The mentor dashboard lists upcoming outreach shifts the mentor supports."""

    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program = Program.objects.create(
            name="Test Program", active=True, organization=self.organization
        )
        self.program.features.add(self.feature)

        self.mentor_user = User.objects.create_user(
            username="mentor", password="password", email="mentor@example.com"
        )  # nosec B106
        self.mentor = Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Molly",
            last_name="Mentor",
            is_mentor=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.mentor_user,
            organization=self.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

        today = datetime.date.today()
        self.upcoming_event = create_outreach_event(
            program=self.program,
            name="Future Expo",
            location_name="Science Center",
            location_address="1 Science St",
            start_date=today + datetime.timedelta(days=14),
            start_time=datetime.time(10, 0),
            end_time=datetime.time(12, 0),
        )
        self.past_event = create_outreach_event(
            program=self.program,
            name="Past Expo",
            location_name="Old Hall",
            location_address="2 Old St",
            start_date=today - datetime.timedelta(days=14),
            start_time=datetime.time(10, 0),
            end_time=datetime.time(12, 0),
        )

    def _signup(self, event):
        return OutreachMentorSignup.objects.create(
            adult=self.mentor, shift=event.shifts.first()
        )

    def _travel_dashboard(self, location_name):
        start_date = datetime.date.today() + datetime.timedelta(days=14)
        event = TravelEvent.objects.create(
            organization=self.program.organization,
            program=self.program,
            name="Future Travel Event",
            start_date=start_date,
            end_date=start_date + datetime.timedelta(days=2),
            location_name=location_name,
        )
        TravelMentorSignup.objects.create(
            organization=self.program.organization,
            adult=self.mentor,
            event=event,
        )
        self._login_as(self.mentor_user, "Mentor")
        return self.client.get(reverse("profile_dashboard"))

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_shows_upcoming_support_signups(self):
        signup = self._signup(self.upcoming_event)
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "My Outreach Signups")
        self.assertContains(resp, "Future Expo")
        self.assertContains(
            resp,
            reverse("outreach:event_list", args=[self.program.id]),
        )
        # The shift's own cancel URL appears so mentors can back out quickly.
        self.assertContains(
            resp,
            reverse(
                "outreach:shift_mentor_cancel", args=[self.program.id, signup.shift_id]
            ),
        )

    def test_hides_past_signups(self):
        self._signup(self.past_event)
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Past Expo")

    def test_empty_state_when_no_signups(self):
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "My Outreach Signups")
        self.assertContains(resp, "not signed up to support any upcoming")

    def test_section_hidden_for_non_mentors(self):
        parent_user = User.objects.create_user(
            username="parent", password="password", email="parent@example.com"
        )  # nosec B106
        Adult.objects.create(
            organization=self.organization,
            user=parent_user,
            legal_first_name="Paula",
            last_name="Parent",
            is_parent=True,
        )
        self._login_as(parent_user, "Parent")
        resp = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "My Outreach Signups")

    def test_signups_ordered_by_shift_date(self):
        far_event = create_outreach_event(
            program=self.program,
            name="Far Event",
            location_name="Loc",
            location_address="Addr",
            start_date=datetime.date.today() + datetime.timedelta(days=30),
            start_time=datetime.time(10, 0),
            end_time=datetime.time(12, 0),
        )
        first_signup = self._signup(self.upcoming_event)
        second_signup = self._signup(far_event)

        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.get(reverse("profile_dashboard"))
        content = resp.content.decode()
        self.assertLess(content.index("Future Expo"), content.index("Far Event"))

        # Sanity-check the fixtures actually differ in date so the assertion
        # above is meaningful.
        self.assertNotEqual(first_signup.shift.date, second_signup.shift.date)

    def test_travel_signup_shows_location_name(self):
        response = self._travel_dashboard("Robotics Center")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Robotics Center")
        self.assertNotContains(response, "Location TBD")

    def test_travel_signup_uses_fallback_when_location_is_blank(self):
        response = self._travel_dashboard("")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Location TBD")

    def test_travel_signup_summary_respects_trip_details_read_permission(self):
        RolePermission.objects.update_or_create(
            organization=self.program.organization,
            role="Mentor",
            section="travel_details",
            defaults={"can_read": False, "can_write": False},
        )

        response = self._travel_dashboard("Private Trip Location")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Future Travel Event")
        self.assertNotContains(response, "Private Trip Location")
