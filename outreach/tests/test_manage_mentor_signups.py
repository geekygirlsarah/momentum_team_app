"""Tests for Lead Mentor management of mentor support signups.

Mentors can manage which *students* are signed up to a shift, but only
Lead Mentors can edit which *mentors* are supporting a shift (the
``shift_manage_mentor_signups`` view and ``OutreachManageMentorSignupsForm``).
"""

from datetime import date, time, timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils.formats import localize

from organizations.models import Organization, UserOrganizationMembership
from outreach.forms import OutreachManageMentorSignupsForm
from outreach.models import OutreachMentorSignup, OutreachShift
from outreach.tests.factories import (
    add_gos_membership,
    create_outreach_event,
    scoped_test_login,
)
from programs.models import Adult, Program, ProgramFeature, School


def _next_year_month_day():
    return date.today() + timedelta(days=180)


class OutreachManageMentorSignupsViewTest(TestCase):
    def setUp(self):
        self.lead_mentor_group, _ = Group.objects.get_or_create(name="LeadMentor")

        self.school = School.objects.create(name="Test School")
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program = Program.objects.create(name="Test Program")
        self.program.features.add(self.feature)

        self.lead_user = User.objects.create_user(
            username="lead", password="password"  # nosec B106
        )
        self.lead_user.groups.add(self.lead_mentor_group)
        add_gos_membership(self.lead_user, "LeadMentor")
        self.lead_adult = Adult.objects.create(
            user=self.lead_user,
            legal_first_name="Laura",
            last_name="Lead",
            is_mentor=True,
            mentor_active=True,
        )

        self.mentor_user = User.objects.create_user(
            username="mentor", password="password"  # nosec B106
        )
        self.mentor_adult = Adult.objects.create(
            user=self.mentor_user,
            legal_first_name="Molly",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )
        add_gos_membership(self.mentor_user, "Mentor")

        self.mentor2_user = User.objects.create_user(
            username="mentor2", password="password"  # nosec B106
        )
        self.mentor2_adult = Adult.objects.create(
            user=self.mentor2_user,
            legal_first_name="Olive",
            last_name="Other",
            is_mentor=True,
            mentor_active=True,
        )
        add_gos_membership(self.mentor2_user, "Mentor")

        self.event = create_outreach_event(
            program=self.program,
            name="Test Event",
            location_name="Test Location",
            location_address="123 Test St",
            start_date=_next_year_month_day(),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        self.shift = self.event.shifts.first()
        self.manage_url = reverse(
            "outreach:shift_manage_mentor_signups",
            args=[self.program.id, self.shift.pk],
        )
        self.list_url = reverse("outreach:event_list", args=[self.program.id])
        self.detail_url = reverse(
            "outreach:event_detail", args=[self.program.id, self.event.pk]
        )

    def test_lead_mentor_can_access_manage_view(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.get(self.manage_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Supporting Mentors")

    def test_manage_dialog_shows_friendly_date(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.get(self.manage_url)
        html = resp.content.decode()
        self.assertIn(f"({localize(self.shift.date)})", html)
        self.assertNotIn(str(self.shift.date), html)

    def test_success_message_shows_friendly_date(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.post(
            self.manage_url, {"mentors": [self.mentor_adult.pk]}, follow=True
        )
        html = resp.content.decode()
        self.assertIn(localize(self.shift.date), html)
        self.assertNotIn(str(self.shift.date), html)

    def test_success_message_shown_once(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.post(
            self.manage_url, {"mentors": [self.mentor_adult.pk]}, follow=True
        )
        html = resp.content.decode()
        message = (
            f"Mentor signups for {self.event.name} on {localize(self.shift.date)} "
            "updated successfully."
        )
        self.assertEqual(html.count(message), 1)

    def test_regular_mentor_is_denied(self):
        scoped_test_login(self.client, self.mentor_user)
        resp = self.client.get(self.manage_url)
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp.url, self.manage_url)

    def test_group_and_other_organization_lead_cannot_manage_signups(self):
        self.mentor_user.groups.add(self.lead_mentor_group)
        other = Organization.objects.create(
            name="Other Organization", slug="other", subdomain="other"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor_user, organization=other, role="LeadMentor", is_active=True
        )
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.mentor_user,
                organization__slug="gos",
                role="Mentor",
                is_active=True,
            ).exists()
        )
        scoped_test_login(self.client, self.mentor_user)
        resp = self.client.get(self.manage_url)
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp.url, self.manage_url)
        self.assertNotContains(self.client.get(self.detail_url), self.manage_url)
        self.client.post(self.manage_url, {"mentors": [self.mentor_adult.pk]})
        self.assertFalse(self.shift.mentor_signups.exists())

    def test_student_is_denied(self):
        student_user = User.objects.create_user(
            username="student", password="password"  # nosec B106
        )
        from programs.models import Enrollment, Student

        student = Student.objects.create(
            user=student_user,
            legal_first_name="S",
            last_name="T",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)
        from organizations.models import UserOrganizationMembership

        UserOrganizationMembership.objects.get_or_create(
            user=student_user,
            organization=self.program.organization,
            defaults={"role": "Student", "is_active": True},
        )
        scoped_test_login(self.client, student_user)
        resp = self.client.get(self.manage_url)
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp.url, self.manage_url)

    def test_anonymous_redirected_to_login(self):
        resp = self.client.get(self.manage_url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp.url)

    def test_lead_mentor_can_add_mentors(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.post(
            self.manage_url, {"mentors": [self.mentor_adult.pk, self.mentor2_adult.pk]}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.shift.mentor_signups.count(), 2)
        self.assertTrue(
            OutreachMentorSignup.objects.filter(
                adult=self.mentor_adult, shift=self.shift
            ).exists()
        )
        self.assertTrue(
            OutreachMentorSignup.objects.filter(
                adult=self.mentor2_adult, shift=self.shift
            ).exists()
        )

    def test_lead_mentor_can_remove_mentors(self):
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=self.shift)
        OutreachMentorSignup.objects.create(adult=self.mentor2_adult, shift=self.shift)
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.post(self.manage_url, {"mentors": [self.mentor_adult.pk]})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.shift.mentor_signups.count(), 1)
        self.assertFalse(
            OutreachMentorSignup.objects.filter(
                adult=self.mentor2_adult, shift=self.shift
            ).exists()
        )

    def test_submitting_mentor_twice_is_idempotent(self):
        scoped_test_login(self.client, self.lead_user)
        self.client.post(self.manage_url, {"mentors": [self.mentor_adult.pk]})
        self.client.post(self.manage_url, {"mentors": [self.mentor_adult.pk]})
        self.assertEqual(
            OutreachMentorSignup.objects.filter(
                adult=self.mentor_adult, shift=self.shift
            ).count(),
            1,
        )

    def test_regular_mentor_cannot_post(self):
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=self.shift)
        scoped_test_login(self.client, self.mentor_user)
        resp = self.client.post(self.manage_url, {"mentors": []})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            OutreachMentorSignup.objects.filter(
                adult=self.mentor_adult, shift=self.shift
            ).exists()
        )

    def test_event_list_shows_manage_button_to_lead_mentor_only(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.get(self.detail_url)
        self.assertContains(resp, self.manage_url)

        self.client.logout()
        scoped_test_login(self.client, self.mentor_user)
        resp = self.client.get(self.detail_url)
        self.assertNotContains(resp, self.manage_url)


class MentorSignupDuplicatePickerTest(TestCase):
    """A mentor supporting several shifts is never shown more than once."""

    def setUp(self):
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program = Program.objects.create(name="Test Program")
        self.program.features.add(self.feature)

        self.lead_user = User.objects.create_user(
            username="lead", password="password"  # nosec B106
        )
        self.lead_user.groups.add(self.lead_group)
        add_gos_membership(self.lead_user, "LeadMentor")

        self.event = create_outreach_event(
            program=self.program,
            name="Test Event",
            location_name="Test Location",
            location_address="123 Test St",
            start_date=_next_year_month_day(),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )
        self.first_shift = self.event.shifts.first()
        self.second_shift = OutreachShift.objects.create(
            event=self.event,
            date=_next_year_month_day(),
            start_time=time(13, 0),
            end_time=time(15, 0),
        )

        # A mentor who supports BOTH shifts of the event.
        self.mentor_adult = Adult.objects.create(
            legal_first_name="Molly",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=True,
        )
        self.shift1_signup = OutreachMentorSignup.objects.create(
            adult=self.mentor_adult, shift=self.first_shift
        )
        self.shift2_signup = OutreachMentorSignup.objects.create(
            adult=self.mentor_adult, shift=self.second_shift
        )

        self.manage_url = reverse(
            "outreach:shift_manage_mentor_signups",
            args=[self.program.id, self.first_shift.pk],
        )

    def test_picker_queryset_lists_mentor_once(self):
        form = OutreachManageMentorSignupsForm(shift=self.first_shift)
        queryset = form.fields["mentors"].queryset
        pks = [adult.pk for adult in queryset]
        self.assertEqual(pks.count(self.mentor_adult.pk), 1)

    def test_dialog_renders_mentor_once(self):
        scoped_test_login(self.client, self.lead_user)
        resp = self.client.get(self.manage_url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertEqual(html.count(self.mentor_adult.display_name), 1)
