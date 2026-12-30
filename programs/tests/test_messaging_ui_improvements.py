"""Tests for the unified Program Messaging interface and group filtering.

Covers:
- Unified ProgramEmailView accessible from Admin (global) and Program Detail.
- Role-based program visibility (Lead Mentors see all programs, Mentors see readable programs).
- Pre-selection of program via URL parameter or query string.
- Assignment filtering by Team and Group for Students and Parents.
- Management command get_program_emails with group filtering flags.
- UI elements, confirmation modal markers, and CSP nonce compliance.
"""

from io import StringIO

from django.contrib.auth.models import Group, User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Adult,
    Enrollment,
)
from programs.models import Group as ProgramGroup
from programs.models import (
    Program,
    Student,
    Team,
)


class MessagingUIImprovementsTests(TestCase):
    def setUp(self):
        mail.outbox = []
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        # Create groups
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.mentor_group, _ = Group.objects.get_or_create(name="Mentor")

        # Create users
        self.lead_user = User.objects.create_user(
            username="lead_mentor",
            email="lead@example.com",
            password="password123",  # nosec B106
        )
        self.lead_user.groups.add(self.lead_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        self.mentor_user = User.objects.create_user(
            username="mentor_user",
            email="mentor@example.com",
            password="password123",  # nosec B106
        )
        self.mentor_user.groups.add(self.mentor_group)
        UserOrganizationMembership.objects.create(
            user=self.mentor_user,
            organization=self.organization,
            role="Mentor",
            is_active=True,
        )

        # Create programs
        self.active_program = Program.objects.create(
            name="FRC 2026-2027", active=True, organization=self.organization
        )
        self.upcoming_program = Program.objects.create(
            name="Summer Camp 2027", active=True, organization=self.organization
        )
        self.inactive_program = Program.objects.create(
            name="Past Season 2024", active=False, organization=self.organization
        )

        # Create teams and groups.
        self.team_frc = Team.objects.create(
            team_type="FRC", number=3504, name="Girls of Steel"
        )
        self.team_ftc = Team.objects.create(
            team_type="FTC", number=8911, name="Junior Steel"
        )

        self.group_mech = ProgramGroup.objects.create(
            name="Mechanical", program=self.active_program
        )
        self.group_soft = ProgramGroup.objects.create(
            name="Software", program=self.active_program
        )

        # Create students
        self.student_mech = Student.objects.create(
            organization=self.organization,
            legal_first_name="Maya",
            last_name="Mech",
            personal_email="maya@example.com",
        )
        self.student_soft = Student.objects.create(
            organization=self.organization,
            legal_first_name="Sofia",
            last_name="Soft",
            personal_email="sofia@example.com",
        )
        self.student_unassigned = Student.objects.create(
            organization=self.organization,
            legal_first_name="Uma",
            last_name="Unassigned",
            personal_email="uma@example.com",
        )

        # Enrollments
        mech_enrollment = Enrollment.objects.create(
            student=self.student_mech,
            program=self.active_program,
            team=self.team_frc,
            active=True,
        )
        soft_enrollment = Enrollment.objects.create(
            student=self.student_soft,
            program=self.active_program,
            team=self.team_ftc,
            active=True,
        )
        Enrollment.objects.create(
            student=self.student_unassigned,
            program=self.active_program,
            active=True,
        )
        mech_enrollment.groups.add(self.group_mech, self.group_soft)
        soft_enrollment.groups.add(self.group_soft)

        # Parents
        self.parent_mech = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Peter",
            last_name="Mech",
            personal_email="peter_parent@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        self.parent_mech.students.add(self.student_mech)

        self.parent_soft = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Sarah",
            last_name="Soft",
            personal_email="sarah_parent@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        self.parent_soft.students.add(self.student_soft)

        # Mentor adult
        self.adult_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Mitch",
            last_name="Mentor",
            personal_email="mitch_mentor@example.com",
            is_mentor=True,
            mentor_active=True,
            login_enabled=True,
        )

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        if role in ("LeadMentor", "Mentor"):
            group, _ = Group.objects.get_or_create(name=role)
            user.groups.add(group)
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_lead_mentor_sees_all_programs_in_dropdown(self):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "FRC 2026-2027")
        self.assertContains(response, "Summer Camp 2027")
        self.assertContains(response, "Past Season 2024")

    def test_mentor_only_sees_active_readable_programs(self):
        self._login_as(self.mentor_user, "Mentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "FRC 2026-2027")
        self.assertContains(response, "Summer Camp 2027")
        self.assertNotContains(response, "Past Season 2024")

    def test_mentor_does_not_see_past_programs_toggle(self):
        self._login_as(self.mentor_user, "Mentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Show past &amp; archived programs")
        self.assertNotContains(response, "js-toggle-past-programs")

    def test_mentor_cannot_email_inactive_program(self):
        self._login_as(self.mentor_user, "Mentor")
        response = self.client.get(
            reverse("program_email", args=[self.inactive_program.pk])
        )
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_preselection_via_program_email_url(self):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(
            reverse("program_email", args=[self.active_program.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{self.active_program.pk}"')
        self.assertContains(response, "FRC 2026-2027")

    def test_preselection_via_query_param(self):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(
            f"{reverse('program_messaging')}?program={self.active_program.pk}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{self.active_program.pk}"')

    def test_send_email_all_students_and_parents(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "program": self.active_program.pk,
            "recipient_groups": ["students", "parents"],
            "subject": "All Hands Meeting",
            "body": "<p>Hello all!</p>",
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        # 3 students + 2 parents = 5 recipients
        self.assertContains(response, "Email sent to 5 recipient(s)")

    def test_group_filter_by_group(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "program": self.active_program.pk,
            "recipient_groups": ["students", "parents"],
            "groups": [self.group_mech.pk],
            "subject": "Mechanical Group Meeting",
            "body": "<p>Mech meeting today</p>",
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        # Maya (student) + Peter (parent) = 2 recipients
        self.assertContains(response, "Email sent to 2 recipient(s)")

    def test_team_filter_by_team(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "program": self.active_program.pk,
            "recipient_groups": ["students"],
            "teams": [self.team_ftc.pk],
            "subject": "FTC Team Notice",
            "body": "<p>FTC announcement</p>",
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        # Only Sofia (student on FTC 8911)
        self.assertContains(response, "Email sent to 1 recipient(s)")

    def test_multiple_group_filters_use_or_without_duplicates(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "program": self.active_program.pk,
            "recipient_groups": ["students", "parents"],
            "groups": [self.group_mech.pk, self.group_soft.pk],
            "subject": "Build Group Notice",
            "body": "<p>Chassis announcement</p>",
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        # Maya belongs to both groups but receives only one email.
        self.assertContains(response, "Email sent to 4 recipient(s)")
        self.assertEqual(
            {message.to[0] for message in mail.outbox},
            {
                "maya@example.com",
                "sofia@example.com",
                "peter_parent@example.com",
                "sarah_parent@example.com",
            },
        )

    def test_group_and_team_filters_are_combined(self):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.post(
            reverse("program_messaging"),
            {
                "program": self.active_program.pk,
                "recipient_groups": ["students"],
                "groups": [self.group_mech.pk, self.group_soft.pk],
                "teams": [self.team_ftc.pk],
                "subject": "Team update",
                "body": "<p>Hello</p>",
                "from_account": "DEFAULT",
            },
            follow=True,
        )
        self.assertContains(response, "Email sent to 1 recipient(s)")
        self.assertEqual(
            [message.to for message in mail.outbox], [["sofia@example.com"]]
        )

    def test_sent_email_uses_normalized_wrapped_and_text_alternative(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "program": self.active_program.pk,
            "recipient_groups": ["students"],
            "subject": "Word Paste Check",
            # Word-style paste: an mso gutter span is allowed through nh3's
            # sanitizer, so bulk email must be wrapped in a full document with
            # the sanitized/normalized HTML body and a real plain-text part.
            "body": (
                "<p>Intro</p>"
                '<p style="mso-list:l0 level1 lfo1"><span style="mso-list:'
                'Ignore">-<span>&nbsp;</span></span>First</p>'
                '<p style="mso-list:l0 level1 lfo1"><span style="mso-list:'
                'Ignore">-<span>&nbsp;</span></span>Second</p>'
            ),
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Email sent to 3 recipient(s)")
        self.assertEqual(len(mail.outbox), 3)
        sent = mail.outbox[0]
        html_part = sent.alternatives[0][0]
        self.assertEqual(sent.alternatives[0][1], "text/html")
        self.assertIn("<!DOCTYPE html>", html_part)
        self.assertIn("<ul><li>First</li><li>Second</li></ul>", html_part)
        self.assertNotIn("mso-list", html_part)
        self.assertIn("\u2022 First", sent.body)
        self.assertIn("\u2022 Second", sent.body)
        self.assertNotIn("<p>", sent.body)

    def test_command_get_program_emails_with_group_filters(self):
        out = StringIO()
        call_command(
            "get_program_emails",
            "--program-id",
            self.active_program.pk,
            "--students",
            "--group-id",
            self.group_mech.pk,
            stdout=out,
        )
        output = out.getvalue().strip()
        emails = [e.strip() for e in output.split(",")]
        self.assertIn("maya@example.com", emails)
        self.assertNotIn("sofia@example.com", emails)
        self.assertNotIn("uma@example.com", emails)

    def test_ui_contains_assignment_filter_sections_and_csp_nonce(self):
        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Audience Type")
        self.assertContains(response, "Broadcast to Program")
        self.assertContains(response, "Send Test / Preview Email")
        self.assertContains(
            response,
            "Parents of students matching the selected team and group filters who opted in to email updates.",
        )
        self.assertContains(response, "Filter by Teams and Groups")
        self.assertContains(response, "Teams")
        self.assertContains(response, "Groups")
        self.assertNotContains(response, "Crews / Projects")
        self.assertNotContains(response, "SubTeams")
        self.assertContains(response, 'id="emailSendConfirmModal"')
        # Ensure scripts have nonce
        self.assertContains(response, 'nonce="')
        self.assertNotContains(response, "onclick=")

    def test_assignment_filters_without_assigned_students_are_hidden(self):
        Team.objects.create(team_type="FLL", number=303, name="Orphan FLL")
        ProgramGroup.objects.create(name="Orphan Group", program=self.active_program)

        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        # Assignments with enrolled students still render.
        self.assertContains(response, "Girls of Steel")
        self.assertContains(response, "Mechanical")
        self.assertContains(response, "Software")
        # Assignments with no students are hidden.
        self.assertNotContains(response, "Orphan FLL")
        self.assertNotContains(response, "Orphan Group")

    def test_assignment_filter_hidden_when_only_graduated_student_assigned(self):
        graduated = Student.objects.create(
            legal_first_name="Grad",
            last_name="Alumna",
            personal_email="grad@example.com",
            graduated=True,
        )
        team_grad = Team.objects.create(
            team_type="FTC", number=999, name="Graduated Team"
        )
        Enrollment.objects.create(
            student=graduated,
            program=self.active_program,
            team=team_grad,
            active=True,
        )

        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Graduated Team")

    def test_assignment_filter_hidden_when_enrollment_inactive(self):
        inactive_team = Team.objects.create(
            team_type="FTC", number=998, name="Dropped Out Team"
        )
        dropout = Student.objects.create(
            legal_first_name="Dee",
            last_name="Dropped",
            personal_email="dee@example.com",
        )
        Enrollment.objects.create(
            student=dropout,
            program=self.active_program,
            team=inactive_team,
            active=False,
        )

        self._login_as(self.lead_user, "LeadMentor")
        response = self.client.get(reverse("program_messaging"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Dropped Out Team")

    def test_send_test_email_without_program_or_recipient_groups(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "test_email": "preview@example.com",
            "subject": "Formatting Preview",
            "body": "<p>Previewing email</p>",
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Email sent to 1 recipient(s) (test only).")

    def test_send_broadcast_validation_requires_program_and_groups(self):
        self._login_as(self.lead_user, "LeadMentor")
        post_data = {
            "subject": "Missing Program and Groups",
            "body": "<p>Test body</p>",
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Program is required when sending a broadcast.")
        self.assertContains(
            response,
            "Please select at least one recipient group when sending a broadcast.",
        )

    def test_send_email_with_pasted_image_attaches_cid_image(self):
        self._login_as(self.lead_user, "LeadMentor")
        png_data_url = (
            "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
            "hKmMIQAAAABJRU5ErkJggg=="
        )
        post_data = {
            "test_email": "preview@example.com",
            "subject": "Email with Image",
            "body": f'<p>Announcement with photo</p><img src="{png_data_url}" alt="Team photo">',
            "from_account": "DEFAULT",
        }
        response = self.client.post(
            reverse("program_messaging"), data=post_data, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        sent_email = mail.outbox[0]
        # Inlined HTML should reference CID instead of huge data URL
        self.assertIn('src="cid:img_0@gos"', sent_email.alternatives[0][0])
        self.assertNotIn("data:image", sent_email.alternatives[0][0])
        # Attachment should be present with matching Content-ID
        self.assertEqual(len(sent_email.attachments), 1)
        self.assertEqual(sent_email.attachments[0]["Content-ID"], "<img_0@gos>")
        self.assertEqual(
            sent_email.attachments[0]["Content-Disposition"],
            'inline; filename="img_0.jpg"',
        )
