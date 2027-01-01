"""Tests for outreach signup confirmation emails and ICS generation."""

from copy import copy
from datetime import date, time, timedelta
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core import mail
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.utils import get_organization_email_settings
from outreach.models import (
    OutreachEvent,
    OutreachMentorSignup,
    OutreachShift,
    OutreachSignup,
)
from outreach.services import (
    generate_shift_ics,
    notify_mentor_event_deleted,
    notify_mentor_outreach_reminder,
    notify_mentor_outreach_signup,
    notify_outreach_event_deleted,
    notify_outreach_reminder,
    notify_outreach_signup,
    notify_student_event_deleted,
)
from outreach.tests.factories import (
    add_gos_membership,
    create_outreach_event,
    scoped_test_login,
)
from programs.models import Adult, Enrollment, Program, ProgramFeature, School, Student


class OutreachNotificationsTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name="Test High School")
        self.feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program = Program.objects.create(name="GoS Robotics 2026")
        self.program.features.add(self.feature)

        # Student 1 with personal email
        self.student1_user = User.objects.create_user(
            username="student1",
            email="student1@example.com",
            password="password",  # nosec B106
        )
        self.student1 = Student.objects.create(
            user=self.student1_user,
            legal_first_name="Jane",
            last_name="Doe",
            personal_email="student1@example.com",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=self.student1, program=self.program, active=True
        )

        # Student 2
        self.student2_user = User.objects.create_user(
            username="student2",
            email="student2@example.com",
            password="password",  # nosec B106
        )
        self.student2 = Student.objects.create(
            user=self.student2_user,
            legal_first_name="Alice",
            last_name="Smith",
            personal_email="student2@example.com",
            school=self.school,
            graduation_year=2027,
        )
        Enrollment.objects.create(
            student=self.student2, program=self.program, active=True
        )

        # Mentor
        self.mentor_user = User.objects.create_user(
            username="mentor",
            email="mentor@example.com",
            password="password",  # nosec B106
        )
        self.mentor_adult = Adult.objects.create(
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="Bob",
            personal_email="mentor@example.com",
            is_mentor=True,
            mentor_active=True,
        )

        # Lead Mentor
        self.lead_mentor_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_user = User.objects.create_user(
            username="lead", email="lead@example.com", password="password"  # nosec B106
        )
        self.lead_user.groups.add(self.lead_mentor_group)
        add_gos_membership(self.lead_user, "LeadMentor")
        add_gos_membership(self.student1_user, "Student")
        add_gos_membership(self.student2_user, "Student")
        add_gos_membership(self.mentor_user, "Mentor")
        self.lead_adult = Adult.objects.create(
            user=self.lead_user,
            legal_first_name="Lead",
            last_name="Mentor",
            personal_email="lead@example.com",
            is_mentor=True,
            mentor_active=True,
        )

        # Event with shift
        self.shift_date = timezone.localdate() + timedelta(days=5)
        self.event = create_outreach_event(
            program=self.program,
            name="Robotics Workshop",
            description="Teaching kids robotics basics.",
            location_name="Carnegie Mellon University",
            location_address="5000 Forbes Ave, Pittsburgh, PA",
            start_date=self.shift_date,
            start_time=time(10, 0),
            end_time=time(13, 0),
        )
        self.shift = self.event.shifts.first()
        self.shift.max_champions = 2
        self.shift.max_helpers = 5
        self.shift.save()

    def test_generate_shift_ics(self):
        ics_text = generate_shift_ics(self.shift, role_label="Champion")
        self.assertIn("BEGIN:VCALENDAR", ics_text)
        self.assertIn("VERSION:2.0", ics_text)
        self.assertIn("BEGIN:VEVENT", ics_text)
        self.assertIn(f"SUMMARY:Robotics Workshop (Champion)", ics_text)
        self.assertIn("Teaching kids robotics basics", ics_text)
        self.assertIn("Carnegie Mellon University", ics_text)
        self.assertIn("END:VEVENT", ics_text)
        self.assertIn("END:VCALENDAR", ics_text)

    def test_student_direct_signup_sends_email_with_ics(self):
        # Pre-sign a helper and a mentor to test participant listing in the email
        OutreachSignup.objects.create(
            student=self.student2, shift=self.shift, role=OutreachSignup.HELPER
        )
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=self.shift)

        scoped_test_login(self.client, self.student1_user)
        url = reverse("outreach:shift_signup", args=[self.program.id, self.shift.pk])
        resp = self.client.post(url, {"role": OutreachSignup.CHAMPION})
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student1@example.com"])
        self.assertIn("Robotics Workshop", email.subject)
        self.assertIn("Champion", email.subject)
        self.assertIn("Jane Doe", email.body)
        self.assertIn("Carnegie Mellon University", email.body)
        self.assertIn("5000 Forbes Ave", email.body)

        # Verify kid-friendly calendar invite wording and portal login link
        self.assertIn(
            "We included a calendar invite if you haven't added it to your calendar yet.",
            email.body,
        )
        self.assertIn(
            f"Log in to the {self.program.organization.name} Portal", email.body
        )
        self.assertNotIn("A calendar event (.ics)", email.body)
        html_body, _ = email.alternatives[0]
        portal_url = get_organization_email_settings().get("portal_url", "").rstrip("/")
        expected_url = f"{portal_url}/programs/{self.program.id}/outreach/"
        self.assertIn(expected_url, html_body)

        # Verify other participants are listed in the email
        self.assertIn("Alice Smith", email.body)
        self.assertIn("Mentor Bob", email.body)

        # Verify ICS attachment
        self.assertEqual(len(email.attachments), 1)
        filename, content, mimetype = email.attachments[0]
        self.assertTrue(filename.endswith(".ics"))
        self.assertEqual(mimetype, "text/calendar")
        self.assertIn("BEGIN:VCALENDAR", content)
        self.assertIn("Robotics Workshop", content)

    def test_student_helper_signup_sends_email_with_ics(self):
        scoped_test_login(self.client, self.student2_user)
        url = reverse("outreach:shift_signup", args=[self.program.id, self.shift.pk])
        resp = self.client.post(url, {"role": OutreachSignup.HELPER})
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student2@example.com"])
        self.assertIn("Helper", email.subject)

    def test_student_creates_event_auto_champion_sends_email(self):
        scoped_test_login(self.client, self.student1_user)
        url = reverse("outreach:event_create", args=[self.program.id])
        post_data = {
            "name": "STEM Demo Day",
            "description": "Fun science demos",
            "location_name": "Library",
            "location_address": "100 Main St",
            "shifts-TOTAL_FORMS": "1",
            "shifts-INITIAL_FORMS": "0",
            "shifts-MIN_NUM_FORMS": "1",
            "shifts-MAX_NUM_FORMS": "1000",
            "shifts-0-date": (timezone.localdate() + timedelta(days=10)).isoformat(),
            "shifts-0-start_time": "14:00",
            "shifts-0-end_time": "16:00",
            "shifts-0-max_champions": "2",
            "shifts-0-max_helpers": "4",
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student1@example.com"])
        self.assertIn("STEM Demo Day", email.subject)
        self.assertIn("Champion", email.subject)

    def test_manage_signups_sends_emails_to_new_students_only(self):
        # Pre-sign student1
        OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        mail.outbox.clear()

        # Mentor adds student2 as helper, keeping student1 as champion
        scoped_test_login(self.client, self.mentor_user)
        url = reverse(
            "outreach:shift_manage_signups", args=[self.program.id, self.shift.pk]
        )
        resp = self.client.post(
            url,
            {"champions": [self.student1.pk], "helpers": [self.student2.pk]},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

        # Only student2 should receive a signup notification
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student2@example.com"])
        self.assertIn("Helper", email.subject)

    def test_mentor_direct_signup_sends_email_with_ics(self):
        # Pre-sign a student champion
        OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )

        scoped_test_login(self.client, self.mentor_user)
        url = reverse(
            "outreach:shift_mentor_signup", args=[self.program.id, self.shift.pk]
        )
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["mentor@example.com"])
        self.assertIn("Robotics Workshop", email.subject)
        self.assertIn("Mentor", email.subject)
        self.assertIn("Jane Doe", email.body)
        self.assertIn("Mentor Bob", email.body)
        self.assertIn(
            "We included a calendar invite if you haven't added it to your calendar yet.",
            email.body,
        )
        self.assertIn(
            f"Log in to the {self.program.organization.name} Portal", email.body
        )
        html_body, _ = email.alternatives[0]
        portal_url = get_organization_email_settings().get("portal_url", "").rstrip("/")
        expected_url = f"{portal_url}/programs/{self.program.id}/outreach/"
        self.assertIn(expected_url, html_body)

        # Verify ICS attachment
        self.assertEqual(len(email.attachments), 1)
        filename, content, mimetype = email.attachments[0]
        self.assertTrue(filename.endswith(".ics"))
        self.assertEqual(mimetype, "text/calendar")

    def test_lead_mentor_manage_mentor_signups_sends_email_to_new_mentors(self):
        scoped_test_login(self.client, self.lead_user)
        url = reverse(
            "outreach:shift_manage_mentor_signups",
            args=[self.program.id, self.shift.pk],
        )
        resp = self.client.post(
            url,
            {"mentors": [self.mentor_adult.pk]},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["mentor@example.com"])
        self.assertIn("Mentor", email.subject)

    @override_settings(
        MOMENTUM_ROOT_DOMAIN="momentumteam.app",
        ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
    )
    def test_notification_with_custom_organization_domain(self):
        org = Organization.objects.create(name="Custom Org", subdomain="custom")
        OrganizationSettings.objects.create(
            organization=org,
            data={
                "email_settings": {
                    "organization_name": "Custom Robotics Org",
                    "portal_url": "https://robotics.example.com",
                }
            },
        )
        self.program.organization = org
        self.program.save()
        self.shift.event.organization = org
        self.shift.event.save()
        self.shift.organization = org
        self.shift.save(update_fields=["organization"])
        self.student1.organization = org
        self.student1.save(update_fields=["organization"])
        UserOrganizationMembership.objects.get_or_create(
            user=self.student1_user,
            organization=org,
            role="Student",
            defaults={"is_active": True},
        )

        scoped_test_login(
            self.client,
            self.student1_user,
            organization=org,
            host="custom.momentumteam.app",
        )
        url = reverse("outreach:shift_signup", args=[self.program.id, self.shift.pk])
        resp = self.client.post(
            url,
            {"role": OutreachSignup.CHAMPION},
            HTTP_HOST="custom.momentumteam.app",
        )
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertIn("Log in to the Custom Org Portal", email.body)
        html_body, _ = email.alternatives[0]
        expected_url = (
            f"https://custom.momentumteam.app/programs/{self.program.id}/outreach/"
        )
        self.assertIn(expected_url, html_body)
        self.assertIn(
            'Log in to the <a href="https://custom.momentumteam.app/programs/',
            html_body,
        )
        self.assertNotIn("robotics.example.com", html_body)

    def _send_all_outreach_notifications(self):
        signup = OutreachSignup.objects.create(
            organization=self.event.organization,
            student=self.student1,
            shift=self.shift,
            role=OutreachSignup.CHAMPION,
        )
        mentor_signup = OutreachMentorSignup.objects.create(
            organization=self.event.organization,
            adult=self.mentor_adult,
            shift=self.shift,
        )
        for notify, recipient in (
            (notify_outreach_signup, signup),
            (notify_outreach_reminder, signup),
            (notify_student_event_deleted, signup),
            (notify_mentor_outreach_signup, mentor_signup),
            (notify_mentor_outreach_reminder, mentor_signup),
            (notify_mentor_event_deleted, mentor_signup),
        ):
            self.assertTrue(notify(recipient))
        self.assertEqual(len(mail.outbox), 6)
        return mail.outbox

    def _move_notification_fixture(self, organization):
        for instance in (
            self.program,
            self.event,
            self.shift,
            self.student1,
            self.mentor_adult,
        ):
            type(instance).objects.filter(pk=instance.pk).update(
                organization=organization
            )
            instance.organization = organization

    def test_notifications_use_profile_contacts_not_login_addresses(self):
        self.student1.personal_email = " student-contact@example.test "
        self.student1.org_email = "student-org@example.test"
        self.student1.save(update_fields=["personal_email", "org_email"])
        self.mentor_adult.personal_email = "  "
        self.mentor_adult.org_email = "mentor-org@example.test"
        self.mentor_adult.save(update_fields=["personal_email", "org_email"])

        messages = self._send_all_outreach_notifications()
        self.assertEqual(
            [message.to for message in messages],
            [["student-contact@example.test"]] * 3 + [["mentor-org@example.test"]] * 3,
        )

    def test_student_organization_and_mentor_personal_contacts_are_used(self):
        self.student1.personal_email = ""
        self.student1.org_email = "student-org@example.test"
        self.student1.save(update_fields=["personal_email", "org_email"])
        self.mentor_adult.personal_email = "mentor-contact@example.test"
        self.mentor_adult.org_email = "mentor-org@example.test"
        self.mentor_adult.save(update_fields=["personal_email", "org_email"])
        messages = self._send_all_outreach_notifications()
        self.assertEqual(
            [message.to for message in messages],
            [["student-org@example.test"]] * 3 + [["mentor-contact@example.test"]] * 3,
        )

    def test_notifications_skip_missing_contacts_and_log_ids_only(self):
        Student.objects.filter(pk=self.student1.pk).update(
            personal_email="", org_email=""
        )
        Adult.objects.filter(pk=self.mentor_adult.pk).update(
            personal_email="", org_email=""
        )
        self.student1.refresh_from_db()
        self.mentor_adult.refresh_from_db()
        signup = OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        mentor_signup = OutreachMentorSignup.objects.create(
            adult=self.mentor_adult, shift=self.shift
        )
        self.shift.event = self.event
        self.event.program = self.program
        calls = (
            (notify_outreach_signup, signup),
            (notify_outreach_reminder, signup),
            (notify_student_event_deleted, signup),
            (notify_mentor_outreach_signup, mentor_signup),
            (notify_mentor_outreach_reminder, mentor_signup),
            (notify_mentor_event_deleted, mentor_signup),
        )
        with self.assertLogs("outreach.services", level="WARNING") as logs:
            for notify, item in calls:
                with self.subTest(notify=notify.__name__):
                    self.assertFalse(notify(item))
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(len(logs.output), 6)
        for secret in ("student1@example.com", "mentor@example.com", "Jane", "Bob"):
            self.assertNotIn(secret, " ".join(logs.output))
        self.assertIn(f"student={self.student1.pk}", " ".join(logs.output))
        self.assertIn(f"adult={self.mentor_adult.pk}", " ".join(logs.output))

    def test_notifications_reject_inconsistent_ownership(self):
        foreign = Organization.objects.create(
            name="Foreign", subdomain="outreach-foreign"
        )
        signup = OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        mentor_signup = OutreachMentorSignup.objects.create(
            adult=self.mentor_adult, shift=self.shift
        )
        self.shift.event = self.event
        self.event.program = self.program
        calls = (
            (notify_outreach_signup, signup, self.student1),
            (notify_outreach_reminder, signup, self.student1),
            (notify_student_event_deleted, signup, self.student1),
            (notify_mentor_outreach_signup, mentor_signup, self.mentor_adult),
            (notify_mentor_outreach_reminder, mentor_signup, self.mentor_adult),
            (notify_mentor_event_deleted, mentor_signup, self.mentor_adult),
        )
        for notify, item, profile in calls:
            for changed in (item, profile, self.shift, self.event, self.program):
                with self.subTest(notify=notify.__name__, model=type(changed).__name__):
                    original = changed.organization_id
                    changed.organization_id = foreign.pk
                    try:
                        with self.assertLogs("outreach.services", level="WARNING"):
                            self.assertFalse(notify(item))
                    finally:
                        changed.organization_id = original
        self.assertEqual(len(mail.outbox), 0)

    def test_reminders_reject_inconsistent_supplied_shift(self):
        foreign = Organization.objects.create(
            name="Foreign", subdomain="outreach-foreign"
        )
        signup = OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        mentor_signup = OutreachMentorSignup.objects.create(
            adult=self.mentor_adult, shift=self.shift
        )
        supplied_shift = copy(self.shift)
        supplied_shift.organization_id = foreign.pk
        with self.assertLogs("outreach.services", level="WARNING"):
            self.assertFalse(
                notify_outreach_reminder(
                    signup, shifts_by_id={self.shift.pk: supplied_shift}
                )
            )
            self.assertFalse(
                notify_mentor_outreach_reminder(
                    mentor_signup, shifts_by_id={self.shift.pk: supplied_shift}
                )
            )
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app")
    def test_all_notifications_use_active_tenant_domain_not_overrides(self):
        org = Organization.objects.create(name="Tenant A", subdomain="tenant-a")
        other = Organization.objects.create(name="Tenant B", subdomain="tenant-b")
        now = timezone.now()
        for owner, hostname in (
            (org, "tenant-a.example.com"),
            (other, "tenant-b.example.com"),
        ):
            OrganizationDomain.objects.create(
                organization=owner,
                hostname=hostname,
                status=OrganizationDomain.STATUS_ACTIVE,
                dns_verified_at=now,
                activated_at=now,
                activated_by=self.lead_user,
            )
        OrganizationSettings.objects.create(
            organization=org,
            data={"email_settings": {"portal_url": "https://tenant-b.example.com"}},
        )
        self._move_notification_fixture(org)

        for email in self._send_all_outreach_notifications():
            html_body, _ = email.alternatives[0]
            self.assertIn(
                f'href="https://tenant-a.example.com/programs/{self.program.id}/outreach/"',
                html_body,
            )
            self.assertNotIn("tenant-b.example.com", html_body)
            self.assertNotIn("tenant-b.momentumteam.app", html_body)

    @override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app")
    def test_unverified_domain_and_malicious_override_use_tenant_subdomain(self):
        org = Organization.objects.create(name="Tenant A", subdomain="tenant-a")
        OrganizationDomain.objects.create(
            organization=org, hostname="pending.example.com"
        )
        OrganizationSettings.objects.create(
            organization=org,
            data={"email_settings": {"portal_url": "https://evil.example.com"}},
        )
        self._move_notification_fixture(org)

        for email in self._send_all_outreach_notifications():
            html_body, _ = email.alternatives[0]
            self.assertIn(
                f'href="https://tenant-a.momentumteam.app/programs/{self.program.id}/outreach/"',
                html_body,
            )
            self.assertNotIn("evil.example.com", html_body)
            self.assertNotIn("pending.example.com", html_body)

    @override_settings(MOMENTUM_ROOT_DOMAIN="")
    def test_all_notifications_omit_links_without_safe_host(self):
        org = Organization.objects.create(name="Tenant A", subdomain="tenant-a")
        OrganizationSettings.objects.create(
            organization=org,
            data={"email_settings": {"portal_url": "https://evil.example.com"}},
        )
        self._move_notification_fixture(org)

        for email in self._send_all_outreach_notifications():
            html_body, _ = email.alternatives[0]
            self.assertIn("Robotics Workshop", email.body)
            self.assertNotIn("Log in to the", email.body)
            self.assertNotIn(f"/programs/{self.program.id}/outreach/", html_body)
            self.assertNotIn("evil.example.com", html_body)
            self.assertNotIn("momentumteam.app", html_body)
            self.assertNotIn('href=""', html_body)

    @override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app")
    def test_all_notifications_omit_outreach_link_without_program(self):
        self.event.program = None
        self.event.save(update_fields=["program"])

        for email in self._send_all_outreach_notifications():
            html_body, _ = email.alternatives[0]
            self.assertIn("Robotics Workshop", email.body)
            self.assertNotIn("Log in to the", email.body)
            self.assertNotIn("/outreach/", html_body)

    @override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app")
    def test_all_notifications_refuse_other_tenants_program(self):
        other = Organization.objects.create(name="Tenant B", subdomain="tenant-b")
        self.program.organization = other
        self.program.save(update_fields=["organization"])
        signup = OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        mentor_signup = OutreachMentorSignup.objects.create(
            adult=self.mentor_adult, shift=self.shift
        )
        with self.assertLogs("outreach.services", level="WARNING"):
            for notify, item in (
                (notify_outreach_signup, signup),
                (notify_outreach_reminder, signup),
                (notify_student_event_deleted, signup),
                (notify_mentor_outreach_signup, mentor_signup),
                (notify_mentor_outreach_reminder, mentor_signup),
                (notify_mentor_event_deleted, mentor_signup),
            ):
                self.assertFalse(notify(item))
        self.assertEqual(len(mail.outbox), 0)

    def test_event_deletion_notifies_champions_helpers_and_mentors(self):
        # Setup champion, helper, and mentor
        OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        OutreachSignup.objects.create(
            student=self.student2, shift=self.shift, role=OutreachSignup.HELPER
        )
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=self.shift)

        mail.outbox.clear()

        scoped_test_login(self.client, self.lead_user)
        url = reverse("outreach:event_delete", args=[self.program.id, self.event.pk])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(OutreachEvent.objects.filter(pk=self.event.pk).exists())

        # Should send 3 notification emails
        self.assertEqual(len(mail.outbox), 3)

        recipients = {email.to[0] for email in mail.outbox}
        self.assertEqual(
            recipients,
            {"student1@example.com", "student2@example.com", "mentor@example.com"},
        )

        for email in mail.outbox:
            self.assertIn("Cancelled", email.subject)
            self.assertIn("Robotics Workshop", email.subject)
            self.assertIn("Robotics Workshop", email.body)
            self.assertIn("Carnegie Mellon University", email.body)
            self.assertIn(
                f"Log in to the {self.program.organization.name} Portal", email.body
            )

        # Verify role and specific greetings in each email
        student1_mail = next(e for e in mail.outbox if e.to == ["student1@example.com"])
        self.assertIn("Jane Doe", student1_mail.body)
        self.assertIn("Champion", student1_mail.body)

        student2_mail = next(e for e in mail.outbox if e.to == ["student2@example.com"])
        self.assertIn("Alice Smith", student2_mail.body)
        self.assertIn("Helper", student2_mail.body)

        mentor_mail = next(e for e in mail.outbox if e.to == ["mentor@example.com"])
        self.assertIn("Mentor Bob", mentor_mail.body)
        self.assertIn("Mentor Support", mentor_mail.body)

    def test_cancellation_ownership_queries_do_not_scale_with_recipients(self):
        OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=self.shift)
        with (
            patch("outreach.services.send_templated_notification"),
            patch("outreach.services.outreach_link", return_value=None),
        ):
            with CaptureQueriesContext(connection) as initial:
                self.assertEqual(notify_outreach_event_deleted(self.event), 2)
            OutreachSignup.objects.create(
                student=self.student2, shift=self.shift, role=OutreachSignup.HELPER
            )
            OutreachMentorSignup.objects.create(adult=self.lead_adult, shift=self.shift)
            with CaptureQueriesContext(connection) as expanded:
                self.assertEqual(notify_outreach_event_deleted(self.event), 4)
        self.assertEqual(len(expanded), len(initial), [q["sql"] for q in expanded])

    def test_event_deletion_with_no_signups_sends_no_emails(self):
        mail.outbox.clear()

        scoped_test_login(self.client, self.lead_user)
        url = reverse("outreach:event_delete", args=[self.program.id, self.event.pk])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(OutreachEvent.objects.filter(pk=self.event.pk).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_event_deletion_deduplicates_multi_shift_signups(self):
        # Create second shift on the event
        shift2 = OutreachShift.objects.create(
            event=self.event,
            date=self.shift_date,
            start_time=time(14, 0),
            end_time=time(17, 0),
            max_champions=2,
            max_helpers=5,
        )
        # Student1 signed up on shift 1 and shift 2
        OutreachSignup.objects.create(
            student=self.student1, shift=self.shift, role=OutreachSignup.CHAMPION
        )
        OutreachSignup.objects.create(
            student=self.student1, shift=shift2, role=OutreachSignup.HELPER
        )
        # Mentor signed up on shift 1 and shift 2
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=self.shift)
        OutreachMentorSignup.objects.create(adult=self.mentor_adult, shift=shift2)

        mail.outbox.clear()

        scoped_test_login(self.client, self.lead_user)
        url = reverse("outreach:event_delete", args=[self.program.id, self.event.pk])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)

        # Exactly 2 emails: 1 for student1, 1 for mentor_adult
        self.assertEqual(len(mail.outbox), 2)
        recipients = {email.to[0] for email in mail.outbox}
        self.assertEqual(recipients, {"student1@example.com", "mentor@example.com"})
