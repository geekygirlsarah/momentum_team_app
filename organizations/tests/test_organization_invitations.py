"""Tests for organization invitation management.

Verifies that Lead Mentors can create, manage, and revoke Lead Mentor invitations
with proper email validation, case-insensitive matching, and safety checks.
"""

from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    OrganizationDomain,
    OrganizationInvitation,
    UserOrganizationMembership,
)
from organizations.services import send_invitation_email
from organizations.utils import get_organization_url
from programs.models import Adult
from programs.permission_views import (
    get_user_role,
    user_is_lead_mentor,
    user_is_mentor_or_lead,
)

User = get_user_model()


def create_verified_ownership(user, organization, email):
    return AccountOwnership.objects.create(
        user=user,
        organization=organization,
        login_email=email,
        login_email_key=normalize_login_email(email),
        login_email_verified_at=timezone.now(),
    )


def _login_org_member(client, user, organization, *, login_email=None):
    settings = dict(organization.settings or {})
    settings.update(
        org_account_enabled=True,
        org_email_domain="example.com",
    )
    organization.settings = settings
    organization.save(update_fields=["settings"])
    if login_email is None:
        try:
            login_email = user.account_ownership.login_email or None
        except AccountOwnership.DoesNotExist:
            login_email = None
        login_email = login_email or user.email or f"{user.username}@example.com"
    return scoped_login(
        client,
        user,
        organization=organization,
        login_email=login_email,
    )


class OrganizationInvitationTests(TestCase):
    """Tests for organization invitation creation and management."""

    def setUp(self):
        self.gos = Organization.objects.get(slug="gos")
        self.other_org = Organization.objects.create(
            name="Other Robotics", slug="other", subdomain="other"
        )

        # Standard non-superuser, non-staff user
        self.user = User.objects.create_user(
            username="lead_coach",
            email="lead@example.com",
            first_name="Lead",
            last_name="Coach",
            is_staff=False,
            is_superuser=False,
        )
        self.lead_adult = Adult.objects.create(
            user=self.user,
            legal_first_name="Lead",
            last_name="Coach",
            personal_email="lead@example.com",
            is_mentor=True,
            organization=self.gos,
        )
        # Grant org-level LeadMentor role
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.gos,
            role="LeadMentor",
            is_active=True,
        )

        # Regular mentor user (not lead mentor)
        self.mentor_user = User.objects.create_user(
            username="regular_mentor",
            email="mentor@example.com",
            first_name="Regular",
            last_name="Mentor",
            is_staff=False,
            is_superuser=False,
        )
        self.mentor_adult = Adult.objects.create(
            user=self.mentor_user,
            legal_first_name="Regular",
            last_name="Mentor",
            personal_email="mentor@example.com",
            is_mentor=True,
            organization=self.gos,
        )
        # The Adult post_save sync already creates this membership; get_or_create
        # keeps the fixture explicit without colliding with the unique constraint.
        UserOrganizationMembership.objects.get_or_create(
            user=self.mentor_user,
            organization=self.gos,
            role="Mentor",
            defaults={"is_active": True},
        )

        # Superuser (system admin)
        self.admin_user = User.objects.create_superuser(
            username="sysadmin",
            email="admin@example.com",
            password="adminpassword123",  # nosec B106
        )

        self.client = Client()

    def test_org_lead_mentor_detected_by_helpers(self):
        """A user with UserOrganizationMembership(role='LeadMentor') is recognized as Lead Mentor."""
        self.assertEqual(get_user_role(self.user, org=self.gos), "LeadMentor")
        self.assertTrue(user_is_lead_mentor(self.user, org=self.gos))
        self.assertTrue(user_is_mentor_or_lead(self.user, org=self.gos))

        # But NOT a lead mentor in other_org
        self.assertIsNone(get_user_role(self.user, org=self.other_org))
        self.assertFalse(user_is_lead_mentor(self.user, org=self.other_org))

    def test_regular_mentor_not_lead_mentor(self):
        """Regular mentor is not recognized as Lead Mentor."""
        self.assertEqual(get_user_role(self.mentor_user, org=self.gos), "Mentor")
        self.assertFalse(user_is_lead_mentor(self.mentor_user, org=self.gos))
        self.assertTrue(user_is_mentor_or_lead(self.mentor_user, org=self.gos))

    def test_superuser_is_lead_mentor_everywhere(self):
        """System admin (superuser) retains lead mentor status across all orgs."""
        self.assertEqual(get_user_role(self.admin_user, org=self.gos), "LeadMentor")
        self.assertTrue(user_is_lead_mentor(self.admin_user, org=self.gos))
        self.assertTrue(user_is_lead_mentor(self.admin_user, org=self.other_org))

    def test_org_lead_mentor_can_access_portal_settings(self):
        """An org Lead Mentor can access Portal Settings without being superuser or staff."""
        _login_org_member(self.client, self.user, self.gos)
        response = self.client.get(reverse("portal_settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lead Mentors")

    def test_regular_mentor_denied_portal_settings(self):
        """A regular mentor is denied access to Portal Settings."""
        _login_org_member(self.client, self.mentor_user, self.gos)
        response = self.client.get(reverse("portal_settings"))
        # Should redirect to home or return 403
        self.assertIn(response.status_code, (302, 403))

    def test_lead_mentor_selector_only_displays_local_members_and_profiles(self):
        foreign = User.objects.create_user(
            username="foreignuser", email="foreign@example.com"
        )
        Adult.objects.create(
            user=foreign,
            organization=self.other_org,
            legal_first_name="ForeignPrivate",
            last_name="Person",
        )
        UserOrganizationMembership.objects.create(
            user=foreign, organization=self.other_org, role="Staff"
        )
        shared = User.objects.create_user(
            username="shareduser", email="shared@example.com"
        )
        shared_adult = Adult.objects.create(
            user=shared,
            organization=self.other_org,
            legal_first_name="PrivateProfile",
            last_name="Name",
        )
        UserOrganizationMembership.objects.create(
            user=shared, organization=self.gos, role="Staff"
        )
        UserOrganizationMembership.objects.create(
            user=shared, organization=self.gos, role="Parent"
        )
        inactive = User.objects.create_user(
            username="inactive-member", email="inactive-member@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=inactive, organization=self.gos, role="Staff", is_active=False
        )
        OrganizationInvitation.objects.create(
            organization=self.gos,
            email="invited@example.com",
            role="LeadMentor",
            invited_by=shared,
        )
        shared.refresh_from_db()
        self.assertEqual(shared_adult.organization_id, self.other_org.pk)
        self.assertEqual(shared.get_full_name(), "PrivateProfile Name")
        _login_org_member(self.client, self.user, self.gos)
        response = self.client.get(reverse("portal_settings") + "?tab=lead_mentors")
        self.assertContains(response, "mentor@example.com")
        self.assertContains(response, "shared@example.com")
        self.assertNotContains(response, "foreign@example.com")
        self.assertNotContains(response, "inactive-member@example.com")
        self.assertNotContains(response, "ForeignPrivate")
        self.assertNotContains(response, "PrivateProfile")
        eligible = list(response.context["eligible_lead_mentor_users"])
        self.assertEqual(sum(user.pk == shared.pk for user in eligible), 1)

        response = self.client.post(
            reverse("portal_lead_mentors"),
            {"action": "add_lead_mentor", "user_id": foreign.pk},
            follow=True,
        )
        self.assertContains(response, "Selected user was not found")
        self.assertFalse(
            OrganizationInvitation.objects.filter(
                organization=self.gos, email=foreign.email
            ).exists()
        )

        UserOrganizationMembership.objects.create(
            user=shared, organization=self.gos, role="LeadMentor"
        )
        response = self.client.get(reverse("portal_settings") + "?tab=lead_mentors")
        self.assertNotContains(response, "PrivateProfile")

    @override_settings(
        MOMENTUM_ROOT_DOMAIN="localhost",
        ALLOWED_HOSTS=[".localhost", "testserver"],
    )
    def test_other_org_invitation_cannot_use_global_email_or_foreign_profile(self):
        user = User.objects.create_user(
            username="other_invitee", email="other-invitee@example.com"
        )
        adult = Adult.objects.create(
            organization=self.gos,
            user=user,
            legal_first_name="Other",
            last_name="Invitee",
            is_mentor=False,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.gos,
            defaults={"role": "Student", "is_active": True},
        )
        create_verified_ownership(user, self.gos, user.email)
        invitation = OrganizationInvitation.objects.create(
            organization=self.other_org, email=user.email, role="LeadMentor"
        )
        _login_org_member(
            self.client,
            user,
            self.gos,
            login_email=user.email,
        )
        response = self.client.post(
            reverse("organizations:accept_invitation", args=[invitation.token]),
            HTTP_HOST="other.localhost",
        )
        self.assertEqual(response.status_code, 403)
        invitation.refresh_from_db()
        adult.refresh_from_db()
        self.assertFalse(adult.is_mentor)
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.gos, role="Mentor"
            ).exists()
        )
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.other_org
            ).exists()
        )
        self.assertEqual(invitation.status, OrganizationInvitation.STATUS_PENDING)

    def test_accepting_local_invitation_updates_local_adult(self):
        user = User.objects.create_user(
            username="local_invitee", email="local-invitee@example.com"
        )
        adult = Adult.objects.create(
            organization=self.gos,
            user=user,
            legal_first_name="Local",
            last_name="Invitee",
            is_mentor=False,
        )
        invitation = OrganizationInvitation.objects.create(
            organization=self.gos, email=user.email, role="LeadMentor"
        )
        create_verified_ownership(user, self.gos, user.email)
        invitation.accept(user)
        adult.refresh_from_db()
        self.assertTrue(adult.is_mentor)

    def test_anonymous_invitation_redirect_preserves_continuation(self):
        invitation = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="invitee@example.com",
            role="Mentor",
        )
        invitation_path = reverse(
            "organizations:accept_invitation", args=[invitation.token]
        )

        response = self.client.get(f"{invitation_path}?source=mail")

        parsed_url = urlsplit(response.url)
        self.assertEqual(parsed_url.path, reverse("tenant_login"))
        self.assertEqual(
            parse_qs(parsed_url.query)["next"],
            [f"{invitation_path}?source=mail"],
        )

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_scoped_invitation_redirect_preserves_continuation(self):
        invitation = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="invitee@example.com",
            role="Mentor",
        )
        invitation_path = reverse(
            "organizations:accept_invitation", args=[invitation.token]
        )

        response = self.client.get(f"{invitation_path}?source=mail")

        parsed_url = urlsplit(response.url)
        self.assertEqual(parsed_url.path, reverse("tenant_login"))
        self.assertEqual(
            parse_qs(parsed_url.query)["next"],
            [f"{invitation_path}?source=mail"],
        )


class OrganizationInvitationCRUDTests(TestCase):
    """Tests for organization invitation CRUD operations."""

    def setUp(self):
        self.gos = Organization.objects.get(slug="gos")
        self.lead_user = User.objects.create_user(
            username="lead_coach",
            email="lead@example.com",
            first_name="Lead",
            last_name="Coach",
            is_staff=False,
            is_superuser=False,
        )
        self.lead_membership = UserOrganizationMembership.objects.create(
            user=self.lead_user,
            organization=self.gos,
            role="LeadMentor",
            is_active=True,
        )

        self.candidate_user = User.objects.create_user(
            username="candidate_mentor",
            email="candidate@example.com",
            first_name="Candidate",
            last_name="Mentor",
            is_staff=False,
            is_superuser=False,
        )
        Adult.objects.create(
            user=self.candidate_user,
            legal_first_name="Candidate",
            last_name="Mentor",
            personal_email="candidate@example.com",
            is_mentor=True,
        )
        # Already created by the Adult post_save sync (default org); keep the
        # fixture explicit without violating the unique constraint.
        UserOrganizationMembership.objects.get_or_create(
            user=self.candidate_user,
            organization=self.gos,
            role="Mentor",
            defaults={"is_active": True},
        )
        create_verified_ownership(
            self.candidate_user, self.gos, self.candidate_user.email
        )

        self.client = Client()

    @patch("organizations.services.send_invitation_email", return_value=False)
    def test_delivery_failure_is_reported_for_all_invitation_actions(self, send_email):
        _login_org_member(self.client, self.lead_user, self.gos)
        cases = (
            ("add_lead_mentor", False),
            ("add_lead_mentor", True),
            ("invite_lead_mentor", False),
            ("invite_lead_mentor", True),
            ("resend_invitation", True),
        )
        for index, (action, existing) in enumerate(cases):
            with self.subTest(action=action, existing=existing):
                email = f"delivery-{index}@example.com"
                target = User.objects.create_user(
                    username=f"delivery-{index}", email=email
                )
                UserOrganizationMembership.objects.create(
                    user=target, organization=self.gos, role="Staff"
                )
                if action == "add_lead_mentor":
                    create_verified_ownership(target, self.gos, email)
                invitation = None
                if existing:
                    invitation = OrganizationInvitation.objects.create(
                        organization=self.gos,
                        email=email,
                        role="LeadMentor",
                        invited_by=self.lead_user,
                    )
                data = {"action": action, "email": email, "user_id": target.pk}
                if invitation:
                    data["invitation_id"] = invitation.pk

                response = self.client.post(
                    reverse("portal_lead_mentors"), data, follow=True
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "could not be sent")
                self.assertTrue(
                    OrganizationInvitation.objects.filter(
                        organization=self.gos, email=email, status="pending"
                    ).exists()
                )
                log = AuditLog.objects.filter(
                    event=AuditEvent.ROLE_CHANGED, actor=self.lead_user
                ).latest("id")
                self.assertIn("not sent", log.notes)
        self.assertEqual(send_email.call_count, len(cases))

    def test_add_lead_mentor_action_sends_invitation_email(self):
        """Assigning an existing user sends a Lead Mentor invitation email."""
        mail.outbox.clear()
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {
                "action": "add_lead_mentor",
                "user_id": self.candidate_user.id,
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lead Mentor invitation sent to Candidate Mentor")

        # Check membership was NOT immediately created as active
        active_lead = UserOrganizationMembership.objects.filter(
            user=self.candidate_user,
            organization=self.gos,
            role="LeadMentor",
            is_active=True,
        ).exists()
        self.assertFalse(active_lead)

        # Verify invitation created
        invite = OrganizationInvitation.objects.filter(
            organization=self.gos,
            email=self.candidate_user.email,
            role="LeadMentor",
            status="pending",
        ).first()
        self.assertIsNotNone(invite)
        self.assertEqual(invite.invited_by, self.lead_user)

        # Verify email was dispatched
        self.assertEqual(len(mail.outbox), 1)
        sent_email = mail.outbox[0]
        self.assertIn(self.candidate_user.email, sent_email.to)
        self.assertIn("Lead Mentor", sent_email.subject)
        self.assertIn(invite.token, sent_email.body)

        # Verify audit log
        audit_entry = AuditLog.objects.filter(
            event=AuditEvent.ROLE_CHANGED,
            actor=self.lead_user,
        ).first()
        self.assertIsNotNone(audit_entry)

    def test_add_lead_mentor_acceptance_activates_role(self):
        """When the assigned existing user accepts the invitation, their role is activated."""
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        self.client.post(
            url,
            {"action": "add_lead_mentor", "user_id": self.candidate_user.id},
            follow=True,
        )
        invite = OrganizationInvitation.objects.get(
            organization=self.gos,
            email=self.candidate_user.email,
            role="LeadMentor",
            status="pending",
        )

        # Candidate logs in and accepts the invitation
        _login_org_member(self.client, self.candidate_user, self.gos)
        accept_url = reverse(
            "organizations:accept_invitation", kwargs={"token": invite.token}
        )
        # Check acceptance page details
        get_res = self.client.get(accept_url)
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, "Lead Mentor Authority")

        # Accept
        post_res = self.client.post(accept_url, follow=True)
        self.assertEqual(post_res.status_code, 200)

        invite.refresh_from_db()
        self.assertEqual(invite.status, "accepted")
        self.assertTrue(user_is_lead_mentor(self.candidate_user, org=self.gos))

    def test_add_lead_mentor_existing_pending_invitation_refreshes_and_resends(self):
        """Assigning an existing user who already has a pending invitation refreshes expiry."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="pending@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        pending_user = User.objects.create_user(
            username="pending_user", email="pending@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=pending_user, organization=self.gos, role="Staff"
        )
        create_verified_ownership(pending_user, self.gos, pending_user.email)
        mail.outbox.clear()
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "add_lead_mentor", "user_id": pending_user.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lead Mentor invitation sent")
        self.assertEqual(len(mail.outbox), 1)
        invite.refresh_from_db()
        self.assertTrue(invite.is_valid())
        self.assertEqual(
            OrganizationInvitation.objects.filter(
                organization=self.gos,
                email="pending@example.com",
                role="LeadMentor",
            ).count(),
            1,
        )

    def test_add_lead_mentor_already_active_lead_mentor_error(self):
        """Assigning a user who is already an active Lead Mentor returns an error."""
        UserOrganizationMembership.objects.create(
            user=self.candidate_user,
            organization=self.gos,
            role="LeadMentor",
            is_active=True,
        )
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "add_lead_mentor", "user_id": self.candidate_user.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already an active Lead Mentor")

    def test_add_lead_mentor_missing_email_error(self):
        """Assigning a user without an email address returns an error message."""
        no_email_user = User.objects.create_user(
            username="no_email_user",
            email="",
            first_name="No",
            last_name="Email",
        )
        UserOrganizationMembership.objects.create(
            user=no_email_user, organization=self.gos, role="Staff"
        )
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "add_lead_mentor", "user_id": no_email_user.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "does not have a valid verified login address configured"
        )

    def test_remove_lead_mentor_action(self):
        """Lead mentor can demote another Lead Mentor."""
        # Promote candidate first
        UserOrganizationMembership.objects.create(
            user=self.candidate_user,
            organization=self.gos,
            role="LeadMentor",
            is_active=True,
        )

        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "remove_lead_mentor", "user_id": self.candidate_user.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)

        # Check membership was deactivated or deleted
        active_lead = UserOrganizationMembership.objects.filter(
            user=self.candidate_user,
            organization=self.gos,
            role="LeadMentor",
            is_active=True,
        ).exists()
        self.assertFalse(active_lead)

    def test_prevent_sole_lead_mentor_lockout(self):
        """A sole lead mentor cannot remove themselves and leave the organization with no admins."""
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "remove_lead_mentor", "user_id": self.lead_user.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cannot remove the only Lead Mentor")

        # Membership should still be active
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.lead_user,
                organization=self.gos,
                role="LeadMentor",
                is_active=True,
            ).exists()
        )

    def test_invalid_actions_and_missing_user(self):
        """View gracefully handles empty inputs and unknown actions."""
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")

        # Missing user_id for add
        r1 = self.client.post(
            url, {"action": "add_lead_mentor", "user_id": ""}, follow=True
        )
        self.assertEqual(r1.status_code, 200)
        self.assertContains(r1, "Please select a user")

        # Inactive / non-existent user
        r2 = self.client.post(
            url, {"action": "add_lead_mentor", "user_id": "999999"}, follow=True
        )
        self.assertEqual(r2.status_code, 200)
        self.assertContains(r2, "Selected user was not found")

        # Missing user_id for remove
        r3 = self.client.post(
            url, {"action": "remove_lead_mentor", "user_id": ""}, follow=True
        )
        self.assertEqual(r3.status_code, 200)
        self.assertContains(r3, "Target user not specified")

        # Unknown action
        r4 = self.client.post(url, {"action": "unknown_action"}, follow=True)
        self.assertEqual(r4.status_code, 200)
        self.assertContains(r4, "Unknown action")

    def test_invite_lead_mentor_by_email(self):
        """Lead mentor can invite a new user by email with 14-day expiry."""
        mail.outbox.clear()
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "invite_lead_mentor", "email": "newlead@example.com"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Successfully sent Lead Mentor invitation to newlead@example.com"
        )

        # Verify invitation row created
        invite = OrganizationInvitation.objects.filter(
            organization=self.gos,
            email="newlead@example.com",
            role="LeadMentor",
            status="pending",
        ).first()
        self.assertIsNotNone(invite)
        self.assertEqual(invite.invited_by, self.lead_user)
        self.assertTrue(invite.is_valid())

        # Verify notification email sent
        self.assertEqual(len(mail.outbox), 1)
        sent_email = mail.outbox[0]
        self.assertIn("newlead@example.com", sent_email.to)
        self.assertIn(
            "Invitation to join Girls of Steel as Lead Mentor", sent_email.subject
        )
        self.assertIn(invite.token, sent_email.body)

    def test_invite_lead_mentor_already_active_lead_mentor(self):
        """Inviting someone who is already an active Lead Mentor returns an error."""
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "invite_lead_mentor", "email": "lead@example.com"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already an active Lead Mentor")
        self.assertEqual(
            OrganizationInvitation.objects.filter(email="lead@example.com").count(),
            0,
        )

    def test_invite_lead_mentor_existing_pending_invitation_refreshes_and_resends(self):
        """Inviting an email that already has a pending invitation refreshes its 14-day expiry."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="pending@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        pending_user = User.objects.create_user(
            username="pending_user", email="pending@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=pending_user, organization=self.gos, role="Staff"
        )
        create_verified_ownership(pending_user, self.gos, pending_user.email)
        mail.outbox.clear()
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "add_lead_mentor", "user_id": pending_user.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lead Mentor invitation sent")
        self.assertEqual(len(mail.outbox), 1)
        invite.refresh_from_db()
        self.assertTrue(invite.is_valid())
        self.assertEqual(
            OrganizationInvitation.objects.filter(
                organization=self.gos,
                email="pending@example.com",
                role="LeadMentor",
            ).count(),
            1,
        )

    def test_resend_lead_mentor_invitation(self):
        """Lead mentor can resend an existing pending invitation."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="resendme@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        mail.outbox.clear()
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "resend_invitation", "invitation_id": invite.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Resent Lead Mentor invitation to resendme@example.com"
        )
        self.assertEqual(len(mail.outbox), 1)
        invite.refresh_from_db()
        self.assertTrue(invite.is_valid())

    def test_revoke_lead_mentor_invitation(self):
        """Lead mentor can revoke a pending invitation."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="revokeme@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        _login_org_member(self.client, self.lead_user, self.gos)
        url = reverse("portal_lead_mentors")
        response = self.client.post(
            url,
            {"action": "revoke_invitation", "invitation_id": invite.id},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Revoked Lead Mentor invitation for revokeme@example.com"
        )

        invite.refresh_from_db()
        self.assertFalse(invite.is_valid())
        self.assertEqual(invite.status, "declined")

    def test_pending_invitations_table_and_buttons_rendered_on_settings(self):
        """Settings page displays pending invitations and both Assign & Invite header buttons."""
        OrganizationInvitation.objects.create(
            organization=self.gos,
            email="waiting@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        _login_org_member(self.client, self.lead_user, self.gos)
        response = self.client.get(reverse("portal_settings") + "?tab=lead_mentors")
        self.assertEqual(response.status_code, 200)

        # Header buttons
        self.assertContains(response, "Assign Existing User")
        self.assertContains(response, "Invite by Email")

        # Pending invitations table
        self.assertContains(response, "Pending Lead Mentor Invitations")
        self.assertContains(response, "waiting@example.com")
        self.assertContains(response, "Resend")
        self.assertContains(response, "Revoke")

    def test_accept_lead_mentor_invitation_flow(self):
        """Invited user accepts email invite and is granted LeadMentor role."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="invitedcoach@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        new_coach = User.objects.create_user(
            username="invitedcoach",
            email="invitedcoach@example.com",
            first_name="Invited",
            last_name="Coach",
            password="password123",  # nosec B106
        )
        create_verified_ownership(new_coach, self.gos, "invitedcoach@example.com")
        UserOrganizationMembership.objects.create(
            user=new_coach, organization=self.gos, role="Student", is_active=True
        )
        _login_org_member(self.client, new_coach, self.gos)
        accept_url = reverse(
            "organizations:accept_invitation", kwargs={"token": invite.token}
        )
        res = self.client.post(accept_url, follow=True)
        self.assertEqual(res.status_code, 200)

        invite.refresh_from_db()
        self.assertEqual(invite.status, "accepted")
        self.assertTrue(user_is_lead_mentor(new_coach, org=self.gos))

    def test_accept_invitation_mismatched_user_rejected_and_not_consumed(self):
        """User logged in with a different email cannot accept an invitation sent to someone else."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="intended@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        wrong_user = User.objects.create_user(
            username="wronguser",
            email="wrong@example.com",
            first_name="Wrong",
            last_name="Person",
            password="password123",  # nosec B106
        )
        UserOrganizationMembership.objects.create(
            user=wrong_user, organization=self.gos, role="Student", is_active=True
        )
        create_verified_ownership(wrong_user, self.gos, wrong_user.email)
        _login_org_member(self.client, wrong_user, self.gos)
        accept_url = reverse(
            "organizations:accept_invitation", kwargs={"token": invite.token}
        )

        # GET should warn about account mismatch and hide/disable accept button
        get_res = self.client.get(accept_url)
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, "intended@example.com")
        self.assertNotContains(get_res, "wrong@example.com")
        self.assertContains(get_res, "verified login address")
        self.assertContains(get_res, "Sign Out & Switch Account")
        self.assertContains(get_res, "Account Mismatch")

        # POST should fail to accept and not create membership or consume the invite
        post_res = self.client.post(accept_url, follow=True)
        self.assertEqual(post_res.status_code, 200)
        self.assertContains(post_res, "verified login identity")
        self.assertNotContains(post_res, "wrong@example.com")

        # Verify invite is STILL pending and not accepted
        invite.refresh_from_db()
        self.assertEqual(invite.status, "pending")
        self.assertIsNone(invite.accepted_at)
        self.assertIsNone(invite.accepted_by)

        # Verify wrong user was NOT granted LeadMentor role
        self.assertFalse(user_is_lead_mentor(wrong_user, org=self.gos))
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=wrong_user,
                organization=self.gos,
                role="Student",
                is_active=True,
            ).exists()
        )
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=wrong_user,
                organization=self.gos,
                role="LeadMentor",
            ).exists()
        )

    def test_invitation_accept_method_requires_verified_scoped_identity(self):
        """OrganizationInvitation.accept rejects global email matches without ownership."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="intended@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        wrong_user = User.objects.create_user(
            username="wronguser2",
            email="wrong2@example.com",
            password="password123",  # nosec B106
        )
        with self.assertRaises(ValueError) as ctx:
            invite.accept(wrong_user)
        self.assertIn("verified login identity", str(ctx.exception))
        self.assertNotIn("intended@example.com", str(ctx.exception))
        self.assertNotIn("wrong2@example.com", str(ctx.exception))
        self.assertEqual(invite.status, "pending")

    def test_matching_user_email_without_scoped_ownership_is_not_enough(self):
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="invited@example.com",
            role="Mentor",
        )
        user = User.objects.create_user(
            username="global-email-only", email="invited@example.com"
        )

        self.assertFalse(invite.matches_user(user))
        with self.assertRaises(ValueError):
            invite.accept(user)
        self.assertEqual(invite.status, OrganizationInvitation.STATUS_PENDING)

    def test_allauth_email_address_alone_is_not_invitation_identity(self):
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="alias@example.com",
            role="Mentor",
        )
        user = User.objects.create_user(username="allauth-alias-only", email="")
        EmailAddress.objects.create(user=user, email="alias@example.com", verified=True)

        self.assertFalse(invite.matches_user(user))
        with self.assertRaises(ValueError):
            invite.accept(user)
        self.assertEqual(invite.status, OrganizationInvitation.STATUS_PENDING)

    def test_verified_scoped_login_email_matches_case_insensitively(self):
        """A verified scoped login address, not global/profile email, authorizes acceptance."""
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="Mentor.User@Example.COM",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        user_with_adult = User.objects.create_user(
            username="mentorwithadult",
            email="",  # empty user email
            password="password123",  # nosec B106
        )
        create_verified_ownership(user_with_adult, self.gos, "mentor.user@example.com")
        membership = invite.accept(user_with_adult)
        self.assertEqual(membership.user, user_with_adult)
        self.assertEqual(invite.status, "accepted")

    def test_profile_email_alone_cannot_accept_invitation(self):
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="mentor.user@example.com",
            role="LeadMentor",
            invited_by=self.lead_user,
        )
        user_with_adult = User.objects.create_user(
            username="profileonly",
            email="",
            password="password123",  # nosec B106
        )
        Adult.objects.create(
            user=user_with_adult,
            legal_first_name="Mentor",
            last_name="User",
            personal_email="mentor.user@example.com",
            organization=self.gos,
        )

        self.assertFalse(invite.matches_user(user_with_adult))
        with self.assertRaises(ValueError):
            invite.accept(user_with_adult)
        self.assertEqual(invite.status, OrganizationInvitation.STATUS_PENDING)

    def test_unverified_scoped_login_email_cannot_accept_invitation(self):
        invite = OrganizationInvitation.objects.create(
            organization=self.gos,
            email="pending@example.com",
            role="Mentor",
        )
        user = User.objects.create_user(username="pending-owner")
        AccountOwnership.objects.create(
            user=user,
            organization=self.gos,
            login_email="pending@example.com",
            login_email_key=normalize_login_email("pending@example.com"),
        )

        self.assertFalse(invite.matches_user(user))
        with self.assertRaises(ValueError):
            invite.accept(user)
        self.assertEqual(invite.status, OrganizationInvitation.STATUS_PENDING)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=["hostile.example.org", "another.momentumteam.app"],
)
class InvitationEmailServiceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Robotigers", slug="robotigers", subdomain="robotigers-team"
        )
        self.invitation = OrganizationInvitation.objects.create(
            organization=self.organization,
            email="invitee@example.com",
            role="LeadMentor",
        )
        self.accept_path = reverse(
            "organizations:accept_invitation", kwargs={"token": self.invitation.token}
        )

    def make_domain(self, status):
        now = timezone.now()
        operator = User.objects.create_user(username="domain-operator")
        return OrganizationDomain.objects.create(
            organization=self.organization,
            hostname="robotigers.example.org",
            status=status,
            dns_verified_at=now,
            activated_at=now if status == OrganizationDomain.STATUS_ACTIVE else None,
            activated_by=(
                operator if status == OrganizationDomain.STATUS_ACTIVE else None
            ),
        )

    def assert_invitation_sent_to(self, send_notification, base_url):
        send_notification.assert_called_once()
        kwargs = send_notification.call_args.kwargs
        self.assertEqual(kwargs["recipient_list"], [self.invitation.email])
        self.assertEqual(kwargs["organization"], self.organization)
        self.assertEqual(
            kwargs["template_name"], "organizations/emails/invitation.html"
        )
        self.assertEqual(
            kwargs["context"]["invitation_url"], base_url + self.accept_path
        )

    @patch("organizations.services.send_templated_notification", return_value=1)
    def test_active_custom_domain_is_used(self, send_notification):
        self.make_domain(OrganizationDomain.STATUS_ACTIVE)
        request = RequestFactory().get("/", HTTP_HOST="hostile.example.org")

        self.assertTrue(send_invitation_email(self.invitation, request=request))

        self.assert_invitation_sent_to(
            send_notification, "https://robotigers.example.org"
        )

    @patch("organizations.services.send_templated_notification", return_value=1)
    def test_disabled_custom_domain_falls_back_to_safe_tenant_url(
        self, send_notification
    ):
        self.make_domain(OrganizationDomain.STATUS_DISABLED)

        self.assertTrue(send_invitation_email(self.invitation))

        self.assert_invitation_sent_to(
            send_notification, "https://robotigers-team.momentumteam.app"
        )

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    @patch("programs.utils.email_history.send_messages_with_history", return_value=0)
    def test_delivery_not_confirmed_is_reported_as_failure(self, send_messages):
        self.assertFalse(send_invitation_email(self.invitation))
        send_messages.assert_called_once()

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_delivery_reports_backend_acceptance(self):
        mail.outbox.clear()
        self.assertTrue(send_invitation_email(self.invitation))
        self.assertEqual(len(mail.outbox), 1)

    @patch(
        "organizations.services.send_templated_notification",
        side_effect=RuntimeError("private@example.test delivery details"),
    )
    def test_delivery_exception_log_omits_recipient_and_exception_details(
        self, send_notification
    ):
        with self.assertLogs("organizations.services", level="ERROR") as captured:
            self.assertFalse(send_invitation_email(self.invitation))

        self.assertEqual(send_notification.call_count, 1)
        self.assertEqual(len(captured.records), 1)
        record = captured.records[0]
        self.assertIn("error_type=RuntimeError", record.getMessage())
        self.assertNotIn(self.invitation.email, record.getMessage())
        self.assertNotIn("private@example.test", record.getMessage())
        self.assertIsNone(record.exc_info)

    @patch("organizations.services.send_templated_notification")
    def test_missing_safe_tenant_url_never_sends(self, send_notification):
        Organization.objects.create(
            name="Collision Team", slug="robotigers-team", subdomain="robotigers"
        )
        other = Organization.objects.create(
            name="Another Team", slug="another", subdomain="another"
        )
        self.assertEqual(get_organization_url(self.organization), "")
        self.assertEqual(
            get_organization_url(other), "https://another.momentumteam.app"
        )

        for host in (None, "hostile.example.org", "another.momentumteam.app"):
            with self.subTest(host=host):
                request = RequestFactory().get("/", HTTP_HOST=host) if host else None
                if request:
                    request.build_absolute_uri = Mock(wraps=request.build_absolute_uri)
                self.assertFalse(
                    send_invitation_email(self.invitation, request=request)
                )
                send_notification.assert_not_called()
                if request:
                    request.build_absolute_uri.assert_not_called()
