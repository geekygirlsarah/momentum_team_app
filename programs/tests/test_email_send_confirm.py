"""Confirm-before-send modal on the bulk email pages.

Each "Email Program"-style page (program messaging, applicant messaging,
and balance-sheet email) must render a confirmation modal that summarizes
the audience, the outgoing sender address, and the subject, previews the
message, and requires an explicit "written on behalf of the team"
acknowledgment before the send can be confirmed.
"""

from django.contrib.auth.models import ContentType, Group, Permission, User
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import Program

MODAL_MARKERS = [
    # The modal itself
    'id="emailSendConfirmModal"',
    # Audience summary row
    'id="email-confirm-audience-label"',
    "data-email-confirm-audience",
    # Sender address row
    'id="email-confirm-sender-label"',
    "data-email-confirm-sender",
    # Subject row
    'id="email-confirm-subject-label"',
    "data-email-confirm-subject",
    # Message preview + on-behalf acknowledgment
    "data-email-confirm-preview",
    'id="email-confirm-on-behalf"',
    # Confirm/cancel buttons
    'id="email-confirm-send"',
]


class EmailSendConfirmModalTests(TestCase):
    def _organization(self):
        organization = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            organization,
            {
                "org_account_enabled": True,
                "org_email_domain": "example.com",
            },
        )
        return organization

    def _login_as(self, username, role, email):
        organization = self._organization()
        user = User.objects.create_user(username=username, email=email)
        if role in ("Mentor", "LeadMentor"):
            group, _ = Group.objects.get_or_create(name=role)
            user.groups.add(group)
        UserOrganizationMembership.objects.create(
            user=user,
            organization=organization,
            role=role,
            is_active=True,
        )
        scoped_login(
            self.client,
            user,
            organization=organization,
            login_email=user.email,
        )
        return user

    def _assert_modal_present(self, response):
        self.assertEqual(response.status_code, 200)
        for marker in MODAL_MARKERS:
            with self.subTest(marker=marker):
                self.assertContains(response, marker)

    def _assert_on_behalf_organization(self, response, organization):
        self.assertContains(
            response,
            f"This message is written on behalf of {organization.name}.",
        )

    def _login_reviewer(self):
        """Create a tenant Lead Mentor who can review applications."""
        organization = self._organization()
        ct, _ = ContentType.objects.get_or_create(
            app_label="applications", model="application"
        )
        perm, _ = Permission.objects.get_or_create(
            content_type=ct,
            codename="review_application",
            defaults={"name": "Can review applications"},
        )
        user = User.objects.create_user(
            username="reviewer",
            email="reviewer@example.com",
        )
        user.user_permissions.add(perm)
        UserOrganizationMembership.objects.create(
            user=user,
            organization=organization,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            user,
            organization=organization,
            login_email=user.email,
        )

    def test_program_email_page_shows_confirm_modal(self):
        organization = Organization.objects.get(subdomain="gos")
        program = Program.objects.create(
            name="Test Program", active=True, organization=organization
        )
        self._login_as("mentor_user", "Mentor", "mentor@example.com")
        response = self.client.get(reverse("program_email", args=[program.pk]))
        self._assert_modal_present(response)
        self._assert_on_behalf_organization(response, organization)

    def test_program_messaging_page_shows_confirm_modal(self):
        organization = Organization.objects.get(subdomain="gos")
        self._login_as("lead_mentor", "LeadMentor", "lead@example.com")
        response = self.client.get(reverse("program_messaging"))
        self._assert_modal_present(response)
        self._assert_on_behalf_organization(response, organization)

    def test_program_email_balances_page_shows_confirm_modal(self):
        organization = Organization.objects.get(subdomain="gos")
        program = Program.objects.create(
            name="Test Program", active=True, organization=organization
        )
        self._login_as("lead_mentor", "LeadMentor", "lead@example.com")
        response = self.client.get(reverse("program_dues_email", args=[program.pk]))
        self._assert_modal_present(response)
        self._assert_on_behalf_organization(response, organization)

    def test_application_review_messaging_shows_confirm_modal(self):
        organization = Organization.objects.get(subdomain="gos")
        self._login_reviewer()
        response = self.client.get(reverse("application_review_messaging"))
        self._assert_modal_present(response)
        self._assert_on_behalf_organization(response, organization)

    def test_confirm_modal_uses_generic_fallback_without_organization_name(self):
        rendered = render_to_string("programs/_email_send_confirm_modal.html", {})

        self.assertIn(
            "This message is written on behalf of the team.",
            rendered,
        )

    def test_confirm_modal_escapes_organization_name(self):
        rendered = render_to_string(
            "programs/_email_send_confirm_modal.html",
            {"email_confirm_organization_name": "A <team> & B"},
        )

        self.assertIn(
            "This message is written on behalf of A &lt;team&gt; &amp; B.",
            rendered,
        )

    def test_compose_pages_use_tiptap_editor_not_quill(self):
        organization = self._organization()
        program = Program.objects.create(
            name="Test Program", active=True, organization=organization
        )
        cases = [
            (reverse("application_review_messaging"), "reviewer"),
            (
                reverse("program_email", args=[program.pk]),
                "Mentor",
            ),
            (reverse("program_messaging"), "LeadMentor"),
            (
                reverse("program_dues_email", args=[program.pk]),
                "LeadMentor",
            ),
        ]
        for url, role in cases:
            with self.subTest(url=url):
                if role == "reviewer":
                    self._login_reviewer()
                else:
                    self._login_as(
                        f"{role.lower()}_user_{User.objects.count()}",
                        role,
                        f"{role.lower()}-{User.objects.count()}@example.com",
                    )
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response, "data-email-editor", msg_prefix=f"{url}: "
                )
                self.assertContains(response, "email-editor.js", msg_prefix=f"{url}: ")
                self.assertNotContains(response, "vendor/quill", msg_prefix=f"{url}: ")
                self.assertNotContains(
                    response, "quill-better-table", msg_prefix=f"{url}: "
                )
