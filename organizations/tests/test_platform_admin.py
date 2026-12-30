"""Tests for Platform Administration Dashboard, Org Health, Metrics, Impersonation, and Support Tools."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import StringIO
from threading import Event
from unittest.mock import patch

from allauth.account.models import EmailAddress
from cryptography.fernet import Fernet
from django.apps import apps
from django.contrib.auth.models import Group, Permission, User
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import close_old_connections, connection
from django.http import Http404
from django.test import (
    Client,
    RequestFactory,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone

from applications.models import Application
from audit.events import AuditEvent
from audit.models import AuditLog
from calendar_feeds.models import UserCalendarToken
from momentum.adapter import link_unclaimed_profiles
from momentum.tests.scoped_auth import scoped_login
from organizations.account_investigation import (
    investigate_user,
    predict_code_login_links,
)
from organizations.account_repair import (
    RepairRefused,
    account_fingerprint,
    apply_legacy_group_removal,
    apply_retirement,
    plan_legacy_group_removal,
    plan_retirement,
)
from organizations.models import (
    AccountOwnership,
    LoginEmailChangeRequest,
    Organization,
    OrganizationInvitation,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.platform_forms import PlatformOrganizationForm
from organizations.platform_views import (
    PlatformDashboardView,
    PlatformMetricsView,
    PlatformOrganizationListView,
    calculate_org_health,
)
from organizations.profile_repair import (
    apply_membership_backfill,
    apply_membership_deactivation,
    membership_gaps,
    membership_gaps_fingerprint,
)
from organizations.scoped_auth_session import bind_authenticated_session
from organizations.tests.factories import create_organization
from organizations.utils import (
    get_organization_email_settings,
    get_organization_settings,
    update_organization_settings,
)
from programs.models import (
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
    MentorAgreement,
    MentorAgreementAcceptance,
    Program,
    ProgramFeature,
    Student,
)
from programs.utils.email_coordination import claim_profile_emails


def _platform_login(client, user):
    return scoped_login(client, user, platform=True)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformAccountReadinessTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username="review-admin")
        self.user = User.objects.create_user(
            username="review-subject", email="private@example.test"
        )
        self.org = Organization.objects.create(
            name="Review team", subdomain="review-team"
        )
        _platform_login(self.client, self.admin)
        self.url = reverse("platform_admin:account_readiness")

    def test_findings_are_filterable_private_and_link_to_user_support(self):
        response = self.client.get(
            self.url, {"kind": "UNASSIGNED_USER"}, HTTP_HOST="momentumteam.app"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"user={self.user.pk}")
        self.assertContains(response, f"?account_id={self.user.pk}")
        self.assertNotContains(response, "private@example.test")
        self.assertContains(response, "not proof of identity")
        self.assertContains(response, "Usually an old or duplicate")
        self.assertContains(response, "How to fix:")
        self.assertIn("no-store", response["Cache-Control"])

        support = self.client.get(
            reverse("platform_admin:user_support"),
            {"account_id": self.user.pk},
            HTTP_HOST="momentumteam.app",
        )
        self.assertContains(support, "review-subject")
        self.assertEqual(list(support.context["users"]), [self.user])

    def test_support_id_filter_rejects_invalid_values(self):
        response = self.client.get(
            reverse("platform_admin:user_support"),
            {"account_id": "invalid"},
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(list(response.context["users"]), [])

    def test_invalid_filter_does_not_show_other_findings(self):
        response = self.client.get(
            self.url, {"kind": "NOT_A_FINDING"}, HTTP_HOST="momentumteam.app"
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f"user={self.user.pk}")

    def test_owner_findings_link_to_the_account_without_disclosing_address(self):
        owner = AccountOwnership.objects.create(
            user=self.user,
            organization=self.org,
            login_email="invalid",
            login_email_key="invalid",
        )
        response = self.client.get(
            self.url,
            {"kind": "STAGED_LEGACY_LOGIN_INVALID"},
            HTTP_HOST="momentumteam.app",
        )
        self.assertContains(response, f"ownership={owner.pk}")
        self.assertContains(response, f"?account_id={self.user.pk}")
        self.assertNotContains(response, "private@example.test")

    def test_findings_are_paginated(self):
        User.objects.bulk_create(
            [User(username=f"page-subject-{index}") for index in range(52)]
        )
        response = self.client.get(
            self.url, {"kind": "UNASSIGNED_USER"}, HTTP_HOST="momentumteam.app"
        )
        self.assertTrue(response.context["is_paginated"])
        self.assertEqual(len(response.context["findings"]), 50)
        next_page = self.client.get(
            self.url,
            {"kind": "UNASSIGNED_USER", "page": 2},
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(len(next_page.context["findings"]), 3)

    def test_summary_groups_blockers_with_fix_and_lists_no_rows(self):
        member = User.objects.create_user(username="member-no-login")
        UserOrganizationMembership.objects.create(user=member, organization=self.org)
        response = self.client.get(self.url, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        blockers = response.context["summary"][0]
        self.assertEqual(blockers["key"], "blocker")
        self.assertEqual(
            [item["code"] for item in blockers["types"]], ["NO_LOGIN_ADDRESS"]
        )
        self.assertContains(response, "Fix before the switch-over")
        self.assertContains(response, "backfill_account_ownership")
        self.assertContains(response, "?kind=NO_LOGIN_ADDRESS")
        self.assertNotContains(response, f"user={member.pk}")

        detail = self.client.get(
            self.url, {"kind": "NO_LOGIN_ADDRESS"}, HTTP_HOST="momentumteam.app"
        )
        self.assertContains(detail, f"user={member.pk}")
        self.assertContains(
            detail, reverse("platform_admin:account_ownership", args=[member.pk])
        )

    def test_tenant_host_cannot_access_even_as_superuser(self):
        response = self.client.get(self.url, HTTP_HOST="review-team.momentumteam.app")
        self.assertNotEqual(response.status_code, 200)

    def test_page_rejects_writes(self):
        response = self.client.post(self.url, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 405)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_unlinked_profile_can_be_inspected_from_findings(self):
        profile = Adult.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Guardian",
            personal_email="guardian@example.test",
        )
        url = reverse("platform_admin:readiness_profile", args=["adult", profile.pk])
        report = self.client.get(
            self.url, {"kind": "UNLINKED_PROFILE"}, HTTP_HOST="momentumteam.app"
        )
        self.assertContains(report, url)
        self.assertNotContains(report, "guardian@example.test")
        response = self.client.get(url, HTTP_HOST="momentumteam.app")
        self.assertContains(response, "Example Guardian")
        self.assertContains(response, "guardian@example.test")
        self.assertContains(response, "Not linked")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                event=AuditEvent.SENSITIVE_DATA_VIEW,
                resource_id=str(profile.pk),
                resource_type="Adult",
            ).exists()
        )
        response = self.client.post(
            url,
            {
                "personal_email": "corrected@example.test",
                "org_email": "",
                "profile_revision": profile.profile_revision,
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 302)
        profile.refresh_from_db()
        self.assertIsNone(profile.user_id)
        self.assertEqual(profile.personal_email, "corrected@example.test")

    def test_profile_review_requires_platform_superuser_and_recognized_type(self):
        profile = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
        )
        url = reverse("platform_admin:readiness_profile", args=["student", profile.pk])
        self.assertEqual(
            self.client.get(url, HTTP_HOST="momentumteam.app").status_code, 200
        )
        self.assertNotEqual(
            self.client.get(url, HTTP_HOST="review-team.momentumteam.app").status_code,
            200,
        )
        tenant_post = self.client.post(
            url,
            {
                "personal_email": "tenant-host@example.test",
                "org_email": "",
                "profile_revision": profile.profile_revision,
            },
            HTTP_HOST="review-team.momentumteam.app",
        )
        self.assertNotEqual(tenant_post.status_code, 200)
        profile.refresh_from_db()
        self.assertIsNone(profile.personal_email)
        invalid_url = reverse(
            "platform_admin:readiness_profile", args=["invalid", profile.pk]
        )
        self.assertNotEqual(
            self.client.get(invalid_url, HTTP_HOST="momentumteam.app").status_code, 200
        )
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Student", is_active=True
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.org,
            host="review-team.momentumteam.app",
            login_email="review-subject@example.test",
        )
        self.assertNotEqual(
            self.client.get(url, HTTP_HOST="momentumteam.app").status_code, 200
        )
        self.assertNotEqual(
            self.client.post(
                url,
                {
                    "personal_email": "changed@example.test",
                    "org_email": "",
                    "profile_revision": profile.profile_revision,
                },
                HTTP_HOST="momentumteam.app",
            ).status_code,
            302,
        )
        profile.refresh_from_db()
        self.assertIsNone(profile.personal_email)
        self.client.logout()
        self.assertNotEqual(
            self.client.get(url, HTTP_HOST="momentumteam.app").status_code, 200
        )

    def test_profile_contact_update_preserves_scoped_login_and_recovery(self):
        user = User.objects.create_user(
            username="linked-profile", email="legacy-login@example.test"
        )
        profile = Adult.objects.create(
            organization=self.org,
            user=user,
            legal_first_name="Linked",
            last_name="Profile",
            personal_email="old-contact@example.test",
        )
        owner = AccountOwnership.objects.create(
            user=user,
            organization=self.org,
            login_email="scoped-login@example.test",
            login_email_key="scoped-login@example.test",
        )
        url = reverse("platform_admin:readiness_profile", args=["adult", profile.pk])

        response = self.client.post(
            url,
            {
                "personal_email": "new-contact@example.test",
                "org_email": "",
                "profile_revision": profile.profile_revision,
            },
            HTTP_HOST="momentumteam.app",
        )

        self.assertEqual(response.status_code, 302)
        profile.refresh_from_db()
        user.refresh_from_db()
        owner.refresh_from_db()
        self.assertEqual(profile.personal_email, "new-contact@example.test")
        self.assertEqual(user.email, "legacy-login@example.test")
        self.assertEqual(owner.login_email, "scoped-login@example.test")
        self.assertEqual(owner.login_email_key, "scoped-login@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        self.assertEqual(
            LoginEmailChangeRequest.objects.filter(ownership=owner).count(), 0
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                event=AuditEvent.CONTACT_INFO_UPDATED,
                resource_id=str(profile.pk),
                resource_type="Adult",
                before__isnull=True,
                after={"changed_fields": ["personal_email"]},
            ).exists()
        )

    def test_profile_contact_update_rolls_back_when_audit_fails(self):
        profile = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="old-student@example.test",
        )
        url = reverse("platform_admin:readiness_profile", args=["student", profile.pk])
        with patch("organizations.platform_views.log_event", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "audit logging failed"):
                self.client.post(
                    url,
                    {
                        "personal_email": "new-student@example.test",
                        "org_email": "",
                        "profile_revision": profile.profile_revision,
                    },
                    HTTP_HOST="momentumteam.app",
                )
        profile.refresh_from_db()
        self.assertEqual(profile.personal_email, "old-student@example.test")

    def test_profile_contact_update_rejects_invalid_email(self):
        profile = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="old-student@example.test",
        )
        url = reverse("platform_admin:readiness_profile", args=["student", profile.pk])

        response = self.client.post(
            url,
            {
                "personal_email": "not-an-email",
                "org_email": "",
                "profile_revision": profile.profile_revision,
            },
            HTTP_HOST="momentumteam.app",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid email address.")
        profile.refresh_from_db()
        self.assertEqual(profile.personal_email, "old-student@example.test")

    def test_profile_contact_update_reports_missing_revision(self):
        profile = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="old-student@example.test",
        )
        response = self.client.post(
            reverse("platform_admin:readiness_profile", args=["student", profile.pk]),
            {"personal_email": "new-student@example.test", "org_email": ""},
            HTTP_HOST="momentumteam.app",
        )
        self.assertContains(response, "Reload the page and try again.")
        profile.refresh_from_db()
        self.assertEqual(profile.personal_email, "old-student@example.test")

    def test_profile_contact_update_rejects_duplicate_within_org_but_not_other_org(
        self,
    ):
        other_org = Organization.objects.create(
            name="Other Review", subdomain="other-review"
        )
        conflicting_adult = Adult.objects.create(
            organization=self.org,
            legal_first_name="Existing",
            last_name="Guardian",
            personal_email="shared@example.test",
        )
        profile = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="student@example.test",
        )
        other_profile = Student.objects.create(
            organization=other_org,
            legal_first_name="Other",
            last_name="Student",
            personal_email="other@example.test",
        )
        url = reverse("platform_admin:readiness_profile", args=["student", profile.pk])
        response = self.client.post(
            url,
            {
                "personal_email": "SHARED@example.test",
                "org_email": "",
                "profile_revision": profile.profile_revision,
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already in use by a parent or mentor")
        profile.refresh_from_db()
        self.assertEqual(profile.personal_email, "student@example.test")

        other_url = reverse(
            "platform_admin:readiness_profile", args=["student", other_profile.pk]
        )
        response = self.client.post(
            other_url,
            {
                "personal_email": "SHARED@example.test",
                "org_email": "",
                "profile_revision": other_profile.profile_revision,
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 302)
        other_profile.refresh_from_db()
        self.assertEqual(other_profile.personal_email, "SHARED@example.test")
        self.assertEqual(conflicting_adult.personal_email, "shared@example.test")

    def test_profile_contact_update_rejects_stale_profile_revision(self):
        profile = Student.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Student",
            personal_email="original@example.test",
        )
        stale_revision = profile.profile_revision
        Student.objects.filter(pk=profile.pk).update(
            personal_email="concurrent-change@example.test"
        )
        url = reverse("platform_admin:readiness_profile", args=["student", profile.pk])

        response = self.client.post(
            url,
            {
                "personal_email": "stale-edit@example.test",
                "org_email": "",
                "profile_revision": stale_revision,
            },
            HTTP_HOST="momentumteam.app",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed after you opened it")
        profile.refresh_from_db()
        self.assertEqual(profile.personal_email, "concurrent-change@example.test")

    def test_profile_review_fails_closed_when_audit_logging_fails(self):
        profile = Adult.objects.create(
            organization=self.org,
            legal_first_name="Example",
            last_name="Guardian",
            personal_email="guardian@example.test",
        )
        url = reverse("platform_admin:readiness_profile", args=["adult", profile.pk])
        with patch("organizations.platform_views.log_event", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "audit logging failed"):
                self.client.get(url, HTTP_HOST="momentumteam.app")

    def test_platform_superuser_can_prepare_verified_later_ownership(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Mentor"
        )
        url = reverse("platform_admin:account_ownership", args=[self.user.pk])
        response = self.client.post(
            url,
            {
                "organization": self.org.pk,
                "login_email": "selected@example.test",
                "confirmed_identity": "on",
                "confirmed_quiescent": "on",
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 302)
        owner = AccountOwnership.objects.get(user=self.user)
        self.assertEqual(owner.organization, self.org)
        self.assertEqual(owner.login_email, "selected@example.test")
        self.assertIsNone(owner.login_email_verified_at)
        self.assertTrue(AuditLog.objects.filter(actor=self.admin).exists())
        self.assertNotEqual(owner.login_email, self.user.email)

    def test_ownership_requires_confirmation_scope_and_platform_superuser(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Mentor"
        )
        other = Organization.objects.create(name="Other", subdomain="assignment-other")
        url = reverse("platform_admin:account_ownership", args=[self.user.pk])
        data = {
            "organization": self.org.pk,
            "login_email": "selected@example.test",
            "confirmed_identity": "on",
        }
        response = self.client.post(url, data, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())
        data["confirmed_quiescent"] = "on"
        data["organization"] = other.pk
        response = self.client.post(url, data, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())
        data["organization"] = self.org.pk
        self.client.post(url, data, HTTP_HOST="review-team.momentumteam.app")
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())
        tenant_actor = User.objects.create_user(username="ownership-tenant-actor")
        UserOrganizationMembership.objects.create(
            user=tenant_actor,
            organization=self.org,
            role="Mentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            tenant_actor,
            organization=self.org,
            host="review-team.momentumteam.app",
        )
        self.assertEqual(
            self.client.post(url, data, HTTP_HOST="momentumteam.app").status_code, 403
        )
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_ownership_reports_audit_failure_without_assigning(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Mentor"
        )
        url = reverse("platform_admin:account_ownership", args=[self.user.pk])
        with patch(
            "programs.management.commands.assign_account_ownership.log_event",
            return_value=None,
        ):
            response = self.client.post(
                url,
                {
                    "organization": self.org.pk,
                    "login_email": "selected@example.test",
                    "confirmed_identity": "on",
                    "confirmed_quiescent": "on",
                },
                HTTP_HOST="momentumteam.app",
            )
        self.assertContains(response, "Audit logging failed")
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_ownership_rejects_superuser_target_and_requires_csrf(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Mentor"
        )
        data = {
            "organization": self.org.pk,
            "login_email": "selected@example.test",
            "confirmed_identity": "on",
            "confirmed_quiescent": "on",
        }
        client = Client(enforce_csrf_checks=True)
        _platform_login(client, self.admin)
        url = reverse("platform_admin:account_ownership", args=[self.user.pk])
        self.assertEqual(
            client.post(url, data, HTTP_HOST="momentumteam.app").status_code, 403
        )
        superuser_url = reverse(
            "platform_admin:account_ownership", args=[self.admin.pk]
        )
        self.assertNotEqual(
            self.client.get(superuser_url, HTTP_HOST="momentumteam.app").status_code,
            200,
        )
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())

    def test_ownership_denies_local_address_conflicts(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.org, role="Mentor"
        )
        other = User.objects.create_user(username="other-owner")
        AccountOwnership.objects.create(
            user=other,
            organization=self.org,
            login_email="taken@example.test",
            login_email_key="taken@example.test",
        )
        response = self.client.post(
            reverse("platform_admin:account_ownership", args=[self.user.pk]),
            {
                "organization": self.org.pk,
                "login_email": "TAKEN@example.test",
                "confirmed_identity": "on",
                "confirmed_quiescent": "on",
            },
            HTTP_HOST="momentumteam.app",
        )
        self.assertContains(response, "conflicts with an existing identity")
        self.assertFalse(AccountOwnership.objects.filter(user=self.user).exists())


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[
        "localhost",
        ".localhost",
        "127.0.0.1",
        "testserver",
        "momentumteam.app",
        ".momentumteam.app",
        "portal.girlsofsteelrobotics.org",
    ],
)
class PlatformAdminAccessControlTests(TestCase):
    """Test superuser access restrictions across all platform admin endpoints."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin", email="admin@example.com"
        )
        self.lead_mentor = User.objects.create_user(
            username="lead_mentor", email="lead@example.com"
        )
        self.regular_user = User.objects.create_user(
            username="student_user", email="student@example.com"
        )
        self.org = Organization.objects.create(
            name="Steel City", subdomain="steel-city"
        )

    def test_anonymous_redirected_to_login(self):
        """Anonymous requests to platform admin views must redirect to login."""
        urls = [
            reverse("platform_admin:dashboard"),
            reverse("platform_admin:organization_list"),
            reverse("platform_admin:organization_create"),
            reverse("platform_admin:organization_detail", kwargs={"pk": self.org.pk}),
            reverse("platform_admin:metrics"),
            reverse("platform_admin:health"),
            reverse("platform_admin:user_support"),
            reverse("platform_admin:account_readiness"),
            reverse("platform_admin:audit_logs"),
        ]
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, f"Failed for {url}")
            self.assertIn("/platform-admin/login/", response.url)

    def test_non_superuser_denied_access(self):
        """Authenticated non-superusers (including Lead Mentors) must receive 403 Forbidden."""
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor,
            organization=self.org,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            self.lead_mentor,
            organization=self.org,
            host="steel-city.momentumteam.app",
        )
        urls = [
            reverse("platform_admin:dashboard"),
            reverse("platform_admin:organization_list"),
            reverse("platform_admin:organization_create"),
            reverse("platform_admin:organization_detail", kwargs={"pk": self.org.pk}),
            reverse("platform_admin:metrics"),
            reverse("platform_admin:health"),
            reverse("platform_admin:user_support"),
            reverse("platform_admin:account_readiness"),
            reverse("platform_admin:audit_logs"),
        ]
        for url in urls:
            response = self.client.get(url, HTTP_HOST="momentumteam.app")
            self.assertEqual(response.status_code, 403, f"Non-superuser accessed {url}")

    def test_superuser_allowed_access(self):
        """Active superusers can access all platform admin views."""
        _platform_login(self.client, self.superuser)
        urls = [
            reverse("platform_admin:dashboard"),
            reverse("platform_admin:organization_list"),
            reverse("platform_admin:organization_create"),
            reverse("platform_admin:organization_detail", kwargs={"pk": self.org.pk}),
            reverse("platform_admin:metrics"),
            reverse("platform_admin:health"),
            reverse("platform_admin:user_support"),
            reverse("platform_admin:account_readiness"),
            reverse("platform_admin:audit_logs"),
        ]
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, f"Superuser denied for {url}")

    def test_platform_admin_navbar_excludes_public_marketing_links(self):
        _platform_login(self.client, self.superuser)
        response = self.client.get(
            reverse("platform_admin:dashboard"), HTTP_HOST="momentumteam.app"
        )

        self.assertEqual(response.status_code, 200)
        navbar = response.content.decode().split("<nav", 1)[1].split("</nav>", 1)[0]
        for label in ("Features", "Pricing", "About", "Getting Started"):
            with self.subTest(label=label):
                self.assertNotIn(f">{label}</a>", navbar)
        self.assertIn(">Overview", navbar)

    def test_platform_admin_denied_on_tenant_subdomain(self):
        """Platform admin views must raise Http404 with generic message when requested via tenant subdomain."""
        factory = RequestFactory()
        request = factory.get(
            reverse("platform_admin:dashboard"),
            HTTP_HOST="steel-city.momentumteam.app",
        )
        request.user = self.superuser
        request.organization = self.org
        view = PlatformDashboardView.as_view()
        with self.assertRaises(Http404) as ctx:
            view(request)
        self.assertEqual(str(ctx.exception), "This page does not exist")

        # In full test client, handler404 catches Http404 and redirects to home
        response = self.client.get(
            reverse("platform_admin:dashboard"),
            HTTP_HOST="steel-city.momentumteam.app",
        )
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_platform_admin_denied_on_tenant_custom_domain(self):
        """Platform admin views must raise Http404 when requested via tenant custom domain."""
        from organizations.models import OrganizationDomain

        OrganizationDomain.objects.create(
            organization=self.org,
            hostname="portal.girlsofsteelrobotics.org",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=timezone.now(),
            activated_at=timezone.now(),
            activated_by=self.superuser,
        )
        factory = RequestFactory()
        request = factory.get(
            reverse("platform_admin:dashboard"),
            HTTP_HOST="portal.girlsofsteelrobotics.org",
        )
        request.user = self.superuser
        request.organization = self.org
        view = PlatformDashboardView.as_view()
        with self.assertRaises(Http404) as ctx:
            view(request)
        self.assertEqual(str(ctx.exception), "This page does not exist")

        response = self.client.get(
            reverse("platform_admin:dashboard"),
            HTTP_HOST="portal.girlsofsteelrobotics.org",
        )
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_platform_admin_denied_with_tenant_host(self):
        """Platform admin views must raise Http404 when requested through a tenant host."""
        factory = RequestFactory()
        request = factory.get(
            reverse("platform_admin:dashboard"),
            HTTP_HOST="steel-city.momentumteam.app",
        )
        request.user = self.superuser
        request.organization = self.org
        view = PlatformDashboardView.as_view()
        with self.assertRaises(Http404) as ctx:
            view(request)
        self.assertEqual(str(ctx.exception), "This page does not exist")

        response = self.client.get(
            reverse("platform_admin:dashboard"),
            HTTP_HOST="steel-city.momentumteam.app",
        )
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_platform_admin_navbar_shows_admin_items_for_lead_mentor_admin(self):
        """Dual-role users (Superuser + Lead Mentor) see platform admin navbar items on platform pages."""
        from django.contrib.auth.models import Group

        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.superuser.groups.add(lm_group)
        UserOrganizationMembership.objects.create(
            user=self.superuser,
            organization=self.org,
            role="LeadMentor",
            is_active=True,
        )
        _platform_login(self.client, self.superuser)

        # On platform admin dashboard
        response = self.client.get(reverse("platform_admin:dashboard"))
        self.assertEqual(response.status_code, 200)

        # Should contain platform admin navigation items
        self.assertContains(response, "Platform Admin")
        self.assertContains(response, "Overview")
        self.assertContains(response, "Organizations")
        self.assertContains(response, "Usage Metrics")
        self.assertContains(response, "System Health")
        self.assertContains(response, "User Support")
        self.assertContains(response, "Audit Logs")
        self.assertContains(response, "Django Admin")
        self.assertContains(response, "Return to Team Portal")

        # Should NOT contain team Lead Mentor dropdowns
        self.assertContains(response, 'id="platformOperationsDropdown"')
        self.assertNotContains(response, 'id="peopleDropdown"')
        self.assertNotContains(response, 'id="adminDropdown"')

    def test_lead_mentor_navbar_does_not_link_to_platform_admin(self):
        """Tenant Lead Mentors do not receive a platform-admin navigation link."""
        team_lead = User.objects.create_user(username="team-navbar-lead")
        UserOrganizationMembership.objects.create(
            user=team_lead,
            organization=self.org,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            team_lead,
            organization=self.org,
            host="steel-city.momentumteam.app",
        )
        response = self.client.get(reverse("profile_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("platform_admin:dashboard"))


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformDashboardAndHealthTests(TestCase):
    """Test dashboard metrics calculation and isolation health checks."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin", email="admin@example.com"
        )
        _platform_login(self.client, self.superuser)

        self.org1 = Organization.objects.create(
            name="Alpha Org", subdomain="alpha", is_active=True
        )
        self.org2 = Organization.objects.create(
            name="Beta Org", subdomain="beta", is_active=False
        )

        # Create members for org1
        self.lead = User.objects.create_user(
            username="alpha_lead", email="alpha_lead@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=self.lead, organization=self.org1, role="LeadMentor", is_active=True
        )
        self.lead_adult = Adult.objects.create(
            user=self.lead,
            legal_first_name="Alpha",
            last_name="Lead",
            is_mentor=True,
            organization=self.org1,
        )
        self.mentor = User.objects.create_user(
            username="alpha_mentor", email="alpha_mentor@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor, organization=self.org1, role="Mentor", is_active=True
        )
        self.mentor_adult = Adult.objects.create(
            user=self.mentor,
            legal_first_name="Alpha",
            last_name="Mentor",
            is_mentor=True,
            organization=self.org1,
        )

        # Programs
        self.program = Program.objects.create(
            name="Alpha FRC", organization=self.org1, active=True
        )

    def test_dashboard_context(self):
        """Dashboard renders executive totals and organization health diagnostics."""
        response = self.client.get(reverse("platform_admin:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(response.context["total_orgs"], 2)
        self.assertGreaterEqual(response.context["active_orgs"], 1)
        self.assertEqual(response.context["inactive_orgs"], 1)
        self.assertGreaterEqual(response.context["total_users"], 3)

        health_data = response.context["org_health_data"]
        alpha_health = next(h for h in health_data if h["org"] == self.org1)
        self.assertEqual(alpha_health["lead_mentors_count"], 1)
        self.assertEqual(alpha_health["active_programs_count"], 1)

        beta_health = next(h for h in health_data if h["org"] == self.org2)
        self.assertEqual(beta_health["lead_mentors_count"], 0)
        self.assertEqual(beta_health["status"], "danger")

    def test_organization_list_health_and_compliance(self):
        """Organization list view calculates health diagnostics with agreements and clearances."""
        # Create an active agreement
        agreement = MentorAgreement.objects.create(
            title="Code of Conduct",
            slug="code-of-conduct",
            version=1,
            is_active=True,
            effective_date=timezone.now().date(),
            organization=self.org1,
        )

        # Before acceptance: missing agreements issue flagged
        response = self.client.get(reverse("platform_admin:organization_list"))
        self.assertEqual(response.status_code, 200)
        org_items = response.context["org_items"]
        alpha_item = next(item for item in org_items if item["org"] == self.org1)
        self.assertEqual(alpha_item["health"]["agreed_mentors_count"], 0)
        self.assertEqual(alpha_item["health"]["clearances_count"], 0)
        self.assertIn(
            "2 mentor(s) missing accepted agreements", alpha_item["health"]["issues"]
        )

        # Accept agreement for lead mentor
        MentorAgreementAcceptance.objects.create(
            adult=self.lead_adult, agreement=agreement, organization=self.org1
        )

        # Add background check for mentor
        bct = BackgroundCheckType.objects.create(
            name="PA State Police",
            organization=self.org1,
            applies_to_mentors=True,
            validity_years=5,
        )
        BackgroundCheck.objects.create(
            adult=self.mentor_adult,
            check_type=bct,
            cleared=True,
            obtained_date=timezone.now().date(),
            organization=self.org1,
        )

        response = self.client.get(reverse("platform_admin:organization_list"))
        self.assertEqual(response.status_code, 200)
        alpha_item = next(
            item for item in response.context["org_items"] if item["org"] == self.org1
        )
        self.assertEqual(alpha_item["health"]["agreed_mentors_count"], 1)
        self.assertEqual(alpha_item["health"]["clearances_count"], 1)

    def test_health_check_view_and_isolation_audit(self):
        """Health diagnostics detects isolation status and compliance metrics."""
        response = self.client.get(reverse("platform_admin:health"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["db_ok"])
        self.assertFalse(response.context["has_isolation_issues"])

    def test_health_ignores_foreign_profiles_agreements_and_clearances(self):
        self.mentor_adult.organization = self.org2
        self.mentor_adult.save(update_fields=["organization"])
        MentorAgreement.objects.create(
            title="Other organization's agreement",
            slug="other-agreement",
            version=1,
            is_active=True,
            effective_date=timezone.now().date(),
            organization=self.org2,
        )
        check_type = BackgroundCheckType.objects.create(
            name="Other clearance", organization=self.org2
        )
        BackgroundCheck.objects.create(
            adult=self.lead_adult,
            check_type=check_type,
            cleared=True,
            obtained_date=timezone.now().date(),
            organization=self.org2,
        )

        health = calculate_org_health(self.org1)

        self.assertEqual(health["agreed_mentors_count"], health["mentors_count"])
        self.assertEqual(health["clearances_count"], 0)
        self.assertIn("1 mentor(s) missing a local adult profile", health["issues"])
        self.assertFalse(
            any("missing accepted agreements" in issue for issue in health["issues"])
        )

    def test_health_excludes_disabled_accounts(self):
        self.lead.is_active = False
        self.lead.save(update_fields=["is_active"])

        health = calculate_org_health(self.org1)

        self.assertEqual(health["lead_mentors_count"], 0)
        self.assertEqual(health["mentors_count"], 1)
        self.assertEqual(health["status"], "danger")

    def test_health_does_not_count_acceptance_of_foreign_agreement(self):
        MentorAgreement.objects.create(
            title="Local agreement",
            slug="local-agreement",
            version=1,
            is_active=True,
            effective_date=timezone.now().date(),
            organization=self.org1,
        )
        foreign = MentorAgreement.objects.create(
            title="Foreign agreement",
            slug="foreign-agreement",
            version=1,
            is_active=True,
            effective_date=timezone.now().date(),
            organization=self.org2,
        )
        MentorAgreementAcceptance.objects.create(
            organization=self.org1, adult=self.lead_adult, agreement=foreign
        )

        health = calculate_org_health(self.org1)

        self.assertEqual(health["agreed_mentors_count"], 0)
        self.assertIn("2 mentor(s) missing accepted agreements", health["issues"])


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformOrganizationManagementTests(TestCase):
    """Test creating, editing, and managing organizations and members."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin", email="admin@example.com"
        )
        _platform_login(self.client, self.superuser)

    def test_create_organization_with_settings(self):
        """Creating an organization automatically creates its OrganizationSettings and logs audit event."""
        url = reverse("platform_admin:organization_create")
        data = {
            "name": "Robo Knights",
            "subdomain": "robo-knights",
            "is_active": True,
            "contact_email": "team@roboknights.org",
            "time_zone": "America/New_York",
            "primary_color": "#ff0000",
        }
        response = self.client.post(url, data)
        org = Organization.objects.filter(subdomain="robo-knights").first()
        self.assertIsNotNone(org)
        self.assertRedirects(
            response,
            reverse("platform_admin:organization_detail", kwargs={"pk": org.pk}),
        )

        # Verify settings
        branding = get_organization_email_settings(org)
        self.assertEqual(branding["organization_name"], "Robo Knights")
        self.assertEqual(branding["contact_email"], "team@roboknights.org")
        self.assertEqual(branding["primary_color"], "#ff0000")
        self.assertNotIn("contact_email", get_organization_settings(org))
        self.assertNotIn("theme_color", get_organization_settings(org))

        # Verify audit log
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.ORGANIZATION_CREATED,
                actor=self.superuser,
            ).exists()
        )

    def test_new_teams_get_independent_feature_choices_without_copying_other_teams(
        self,
    ):
        existing = Organization.objects.get(subdomain="gos")
        ProgramFeature.objects.create(
            organization=existing,
            key="private-feature",
            name="Private Existing Feature",
        )
        ProgramFeature.objects.filter(organization=existing, key="attendance").update(
            name="Customized Existing Attendance"
        )
        existing_features = list(
            ProgramFeature.objects.for_organization(existing).values()
        )
        teams = []
        expected_keys = {
            "attendance",
            "discord",
            "background-checks",
            "cmu-andrew",
            "signout-sheet",
            "tshirt-size",
            "outreach",
            "badges",
            "orders",
            "travel",
        }
        for subdomain in ("first-feature-team", "second-feature-team"):
            response = self.client.post(
                reverse("platform_admin:organization_create"),
                {
                    "name": subdomain,
                    "subdomain": subdomain,
                    "is_active": True,
                    "time_zone": "America/New_York",
                },
            )
            self.assertEqual(response.status_code, 302)
            team = Organization.objects.get(subdomain=subdomain)
            teams.append(team)
            features = ProgramFeature.objects.for_organization(team)
            self.assertSetEqual(
                set(features.values_list("key", flat=True)), expected_keys
            )
            self.assertEqual(features.get(key="attendance").name, "Attendance")
            self.assertFalse(Program.objects.for_organization(team).exists())
            self.assertFalse(team.get_setting("org_account_enabled"))

        self.assertFalse(
            ProgramFeature.objects.for_organization(teams[0])
            .filter(
                pk__in=ProgramFeature.objects.for_organization(teams[1]).values("pk")
            )
            .exists()
        )
        self.assertEqual(
            list(ProgramFeature.objects.for_organization(existing).values()),
            existing_features,
        )

    def test_platform_organization_form_rejects_invalid_time_zone(self):
        form = PlatformOrganizationForm(
            data={
                "name": "Invalid Time Zone Organization",
                "subdomain": "invalid-time-zone",
                "is_active": True,
                "primary_color": "#0056b3",
                "time_zone": "Invalid/Zone",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("time_zone", form.errors)

    def test_platform_organization_form_preserves_structured_time_zone(self):
        organization = Organization.objects.create(
            name="Structured Time Zone Organization",
            subdomain="structured-time-zone",
        )
        OrganizationSettings.objects.create(
            organization=organization, data={"time_zone": "Europe/London"}
        )

        form = PlatformOrganizationForm(instance=organization)

        self.assertEqual(form.fields["time_zone"].initial, "Europe/London")

    def test_detail_and_editor_use_the_teams_current_branding(self):
        organization = create_organization(
            name="Shared Branding Team",
            subdomain="shared-branding",
            settings={
                "theme_color": "#000000",
                "contact_email": "obsolete@example.test",
            },
        )
        update_organization_settings(
            organization,
            {
                "email_settings": {
                    "primary_color": "#abcdef",
                    "contact_email": "current@example.test",
                    "phone": "555-0101",
                    "footer_text": "Current footer",
                }
            },
        )
        for route in ("organization_detail", "organization_update"):
            with self.subTest(route=route):
                response = self.client.get(
                    reverse(f"platform_admin:{route}", args=[organization.pk])
                )
                self.assertContains(response, "#abcdef")
                self.assertContains(response, "current@example.test")
                self.assertContains(response, "555-0101")
                self.assertNotContains(response, "obsolete@example.test")

    def test_quick_start_edit_preserves_unsubmitted_policy_and_email_settings(self):
        policy = {
            "org_account_enabled": True,
            "org_account_name": "School account",
            "org_email_domain": "school.example.test",
            "force_mentor_org_email": True,
            "force_student_org_email": True,
            "force_parent_org_email": True,
            "force_alumni_org_email": True,
            "allowed_domains": "legacy.example.test",
        }
        org = create_organization(
            name="Established team", subdomain="established", settings=policy
        )
        config = update_organization_settings(
            org,
            {
                **policy,
                "email_settings": {
                    "reply_to_email": "original@example.test",
                    "notification_from_email": "sender@example.test",
                    "logo_url": "https://example.test/logo.png",
                },
            },
        )
        form = PlatformOrganizationForm(
            data={
                "name": org.name,
                "subdomain": org.subdomain,
                "is_active": True,
                "time_zone": "Europe/London",
                "primary_color": "#123456",
            },
            instance=org,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        org.refresh_from_db()
        config.refresh_from_db()

        for key, value in policy.items():
            self.assertEqual(get_organization_settings(org)[key], value)
            self.assertEqual(config.data[key], value)
        self.assertEqual(
            config.data["email_settings"]["reply_to_email"], "original@example.test"
        )
        self.assertEqual(
            config.data["email_settings"]["notification_from_email"],
            "sender@example.test",
        )

    def test_quick_start_saves_reply_to_without_changing_sender(self):
        org = Organization.objects.create(name="Mail team", subdomain="mail-team")
        config = OrganizationSettings.objects.create(
            organization=org,
            data={"email_settings": {"notification_from_email": "sender@example.test"}},
        )
        response = self.client.post(
            reverse("platform_admin:organization_update", args=[org.pk]),
            {
                "name": org.name,
                "subdomain": org.subdomain,
                "is_active": True,
                "time_zone": "America/Chicago",
                "primary_color": "#123456",
                "reply_to_email": "replies@example.test",
            },
        )
        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertEqual(
            config.data["email_settings"]["reply_to_email"], "replies@example.test"
        )
        self.assertEqual(
            config.data["email_settings"]["notification_from_email"],
            "sender@example.test",
        )
        form = PlatformOrganizationForm(instance=org)
        self.assertEqual(form["reply_to_email"].value(), "replies@example.test")

    def test_quick_start_rejects_invalid_contact_reply_to_and_color(self):
        form = PlatformOrganizationForm(
            data={
                "name": "Invalid settings",
                "subdomain": "invalid-settings",
                "time_zone": "Europe/London",
                "contact_email": "not-an-email",
                "reply_to_email": "also-invalid",
                "primary_color": "red; background: url(example.test)",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertEqual(
            set(form.errors), {"contact_email", "reply_to_email", "primary_color"}
        )

    def test_quick_start_edit_keeps_policy_and_sender_updated_after_form_loaded(self):
        org = Organization.objects.create(
            name="Concurrent settings", subdomain="concurrent-settings"
        )
        config = OrganizationSettings.objects.create(organization=org)
        form = PlatformOrganizationForm(
            data={
                "name": org.name,
                "subdomain": org.subdomain,
                "is_active": True,
                "time_zone": "Europe/London",
                "primary_color": "#123456",
                "reply_to_email": "replies@example.test",
            },
            instance=org,
        )
        self.assertTrue(form.is_valid(), form.errors)
        updated_policy = {"org_account_enabled": True, "force_mentor_org_email": True}
        update_organization_settings(org, updated_policy)
        config.data = {
            **updated_policy,
            "email_settings": {"notification_from_email": "latest@example.test"},
            "payment_settings": {"instructions": "Keep latest instructions"},
        }
        config.save(update_fields=["data"])

        form.save()
        org.refresh_from_db()
        config.refresh_from_db()

        self.assertTrue(org.get_setting("force_mentor_org_email"))
        self.assertTrue(config.data["force_mentor_org_email"])
        self.assertEqual(
            config.data["email_settings"]["notification_from_email"],
            "latest@example.test",
        )
        self.assertEqual(
            config.data["payment_settings"]["instructions"], "Keep latest instructions"
        )

    def test_quick_start_template_explains_deferred_invitation_and_advanced_setup(self):
        response = self.client.get(reverse("platform_admin:organization_create"))
        self.assertContains(response, "Create team")
        self.assertContains(response, 'name="reply_to_email"')
        self.assertContains(response, "invitation will be prepared")
        self.assertContains(response, "Advanced setup can wait")
        self.assertNotContains(response, 'name="allowed_domains"')
        self.assertNotContains(response, "assigned immediately")
        self.assertNotContains(response, ".momentum</span>")
        self.assertContains(response, "Team subdomain")
        self.assertContains(response, 'name="subdomain"', count=1)
        self.assertNotContains(response, 'name="slug"')
        self.assertNotContains(response, "Different subdomain")

    @override_settings(
        SCOPED_AUTH_ROUTES_ENABLED=True,
        NOTIFICATION_FROM_EMAIL="momentum@example.test",
        DEFAULT_REPLY_TO_EMAIL="support@example.test",
    )
    def test_launch_checklist_separates_configuration_from_verified_login(self):
        org = create_organization(
            name="Launch team",
            subdomain="launch-team",
            settings={"contact_email": "team@example.test"},
        )
        lead = User.objects.create_user(username="launch-lead")
        UserOrganizationMembership.objects.create(
            organization=org, user=lead, role="LeadMentor"
        )
        owner = AccountOwnership.objects.create(
            organization=org,
            user=lead,
            login_email="lead@example.test",
            login_email_key="lead@example.test",
        )
        url = reverse("platform_admin:organization_detail", args=[org.pk])

        response = self.client.get(url)
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertTrue(checklist["portal"]["complete"])
        self.assertTrue(checklist["sender"]["complete"])
        self.assertFalse(checklist["lead_login"]["complete"])
        self.assertFalse(checklist["program"]["complete"])
        self.assertEqual(
            response.context["tenant_login_url"],
            "https://launch-team.momentumteam.app/login/",
        )
        self.assertContains(response, "not proof of inbox delivery")
        self.assertContains(response, "No active agreements")
        self.assertNotContains(response, "Ready & Healthy")

        owner.login_email_verified_at = timezone.now()
        owner.save(update_fields=["login_email_verified_at"])
        response = self.client.get(url)
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertTrue(checklist["lead_login"]["complete"])
        self.assertFalse(checklist["program"]["complete"])

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_launch_identity_check_respects_policy_and_revoked_membership(self):
        org = Organization.objects.create(
            name="Policy launch", subdomain="policy-launch"
        )
        lead = User.objects.create_user(username="policy-lead")
        UserOrganizationMembership.objects.create(
            organization=org, user=lead, role="LeadMentor"
        )
        AccountOwnership.objects.create(
            organization=org,
            user=lead,
            login_email="lead@example.test",
            login_email_key="lead@example.test",
            login_email_verified_at=timezone.now(),
        )
        url = reverse("platform_admin:organization_detail", args=[org.pk])
        update_organization_settings(
            org,
            dict(
                org_account_enabled=True,
                org_email_domain="school.example.test",
                force_mentor_org_email=True,
            ),
        )
        response = self.client.get(url)
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertFalse(checklist["lead_login"]["complete"])
        org.set_setting("org_email_domain", "example.test")
        response = self.client.get(url)
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertTrue(checklist["lead_login"]["complete"])
        UserOrganizationMembership.objects.filter(organization=org, user=lead).update(
            is_active=False
        )
        response = self.client.get(url)
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertFalse(checklist["lead_login"]["complete"])

    @override_settings(
        SCOPED_AUTH_ROUTES_ENABLED=True,
        NOTIFICATION_FROM_EMAIL="momentum@example.test",
        DEFAULT_REPLY_TO_EMAIL="support@example.test",
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            }
        },
    )
    def test_create_then_explicitly_send_delivers_one_tenant_invitation(self):
        mail.outbox.clear()
        response = self.client.post(
            reverse("platform_admin:organization_create"),
            {
                "name": "Quick launch",
                "subdomain": "quick-launch",
                "is_active": True,
                "time_zone": "America/Chicago",
                "primary_color": "#123456",
                "reply_to_email": "team@example.test",
                "initial_lead_mentor_email": "invitee@example.test",
            },
        )
        self.assertEqual(response.status_code, 302)
        org = Organization.objects.get(subdomain="quick-launch")
        invitation = OrganizationInvitation.objects.get(organization=org)
        self.assertEqual(len(mail.outbox), 0)
        response = self.client.post(
            reverse("platform_admin:organization_detail", args=[org.pk]),
            {"invitation_id": invitation.pk},
            follow=True,
        )
        self.assertContains(response, "accepted by the email backend")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["invitee@example.test"])
        self.assertEqual(message.reply_to, ["team@example.test"])
        self.assertIn(
            "https://quick-launch.momentumteam.app"
            + reverse("organizations:accept_invitation", args=[invitation.token]),
            message.body,
        )
        self.assertFalse(
            UserOrganizationMembership.objects.filter(organization=org).exists()
        )

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_launch_checklist_rejects_foreign_ownership_and_unapproved_sender(self):
        org = Organization.objects.create(name="Local launch", subdomain="local-launch")
        other = Organization.objects.create(
            name="Foreign launch", subdomain="foreign-launch"
        )
        lead = User.objects.create_user(username="foreign-owned-lead")
        UserOrganizationMembership.objects.create(
            organization=org, user=lead, role="LeadMentor"
        )
        AccountOwnership.objects.create(
            organization=other,
            user=lead,
            login_email="lead@example.test",
            login_email_key="lead@example.test",
            login_email_verified_at=timezone.now(),
        )
        OrganizationSettings.objects.create(
            organization=org,
            data={
                "email_settings": {"notification_from_email": "team@unapproved.test"}
            },
        )
        response = self.client.get(
            reverse("platform_admin:organization_detail", args=[org.pk])
        )
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertFalse(checklist["sender"]["complete"])
        self.assertFalse(checklist["lead_login"]["complete"])

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_launch_checklist_marks_expired_invitation_for_retry(self):
        org = Organization.objects.create(
            name="Expired launch", subdomain="expired-launch"
        )
        invitation = OrganizationInvitation.objects.create(
            organization=org,
            email="lead@example.test",
            role="LeadMentor",
            invited_by=self.superuser,
            expires_at=timezone.now() - timedelta(days=1),
        )
        response = self.client.get(
            reverse("platform_admin:organization_detail", args=[org.pk])
        )
        checklist = {item["key"]: item for item in response.context["launch_checklist"]}
        self.assertFalse(checklist["invitation"]["complete"])
        self.assertContains(response, "Expired")
        self.assertContains(response, f'value="{invitation.pk}"')
        self.assertContains(response, "Send or resend")

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_platform_can_prepare_invitation_after_creation_without_sending(self):
        org = Organization.objects.create(name="Later invite", subdomain="later-invite")
        url = reverse("platform_admin:organization_detail", args=[org.pk])
        with patch("organizations.services.send_invitation_email") as send:
            response = self.client.post(
                url,
                {"action": "prepare_invitation", "email": "new-lead@example.test"},
            )
        self.assertEqual(response.status_code, 302)
        invitation = OrganizationInvitation.objects.get(organization=org)
        self.assertEqual(invitation.role, "LeadMentor")
        self.assertEqual(invitation.invited_by, self.superuser)
        send.assert_not_called()
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.superuser,
                event=AuditEvent.ROLE_CHANGED,
                resource_id=str(invitation.pk),
                resource_type="OrganizationInvitation",
            ).exists()
        )
        self.client.post(
            url, {"action": "prepare_invitation", "email": "NEW-LEAD@example.test"}
        )
        self.assertEqual(
            OrganizationInvitation.objects.filter(organization=org).count(), 1
        )
        response = self.client.post(
            url, {"action": "prepare_invitation", "email": "invalid"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid email address.")
        self.assertEqual(
            OrganizationInvitation.objects.filter(organization=org).count(), 1
        )

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_preparing_invitation_requires_active_team_and_platform_access(self):
        org = Organization.objects.create(
            name="Protected invite", subdomain="protected-invite", is_active=False
        )
        url = reverse("platform_admin:organization_detail", args=[org.pk])
        data = {"action": "prepare_invitation", "email": "lead@example.test"}
        response = self.client.post(url, data, follow=True)
        self.assertContains(response, "Activate the team")
        self.assertFalse(
            OrganizationInvitation.objects.filter(organization=org).exists()
        )
        org.is_active = True
        org.save(update_fields=["is_active"])
        response = self.client.post(
            url, data, HTTP_HOST="protected-invite.momentumteam.app"
        )
        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(
            OrganizationInvitation.objects.filter(organization=org).exists()
        )
        self.client.logout()
        response = self.client.post(url, data)
        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(
            OrganizationInvitation.objects.filter(organization=org).exists()
        )
        member = User.objects.create_user(username="not-platform-admin")
        UserOrganizationMembership.objects.create(
            organization=org, user=member, role="LeadMentor"
        )
        scoped_login(
            self.client,
            member,
            organization=org,
            host="protected-invite.momentumteam.app",
        )
        response = self.client.post(url, data, HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            OrganizationInvitation.objects.filter(organization=org).exists()
        )

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_onboarding_writes_roll_back_when_audit_fails(self):
        feature_count = ProgramFeature.objects.count()
        create_data = {
            "name": "Atomic create",
            "subdomain": "atomic-create",
            "is_active": True,
            "time_zone": "Europe/London",
            "primary_color": "#123456",
            "initial_lead_mentor_email": "lead@example.test",
        }
        with patch("organizations.platform_views.log_event", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "audit logging failed"):
                self.client.post(
                    reverse("platform_admin:organization_create"), create_data
                )
        self.assertFalse(
            Organization.objects.filter(subdomain="atomic-create").exists()
        )
        self.assertFalse(
            OrganizationInvitation.objects.filter(email="lead@example.test").exists()
        )
        self.assertEqual(ProgramFeature.objects.count(), feature_count)
        org = Organization.objects.create(
            name="Atomic update", subdomain="atomic-update"
        )
        with patch("organizations.platform_views.log_event", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "audit logging failed"):
                self.client.post(
                    reverse("platform_admin:organization_update", args=[org.pk]),
                    {**create_data, "subdomain": org.subdomain},
                )
            with self.assertRaisesRegex(RuntimeError, "audit logging failed"):
                self.client.post(
                    reverse("platform_admin:organization_detail", args=[org.pk]),
                    {"action": "prepare_invitation", "email": "lead@example.test"},
                )
        org.refresh_from_db()
        self.assertEqual(org.name, "Atomic update")
        self.assertFalse(OrganizationSettings.objects.filter(organization=org).exists())
        self.assertFalse(
            OrganizationInvitation.objects.filter(organization=org).exists()
        )

    @override_settings(SCOPED_AUTH_ROUTES_ENABLED=True)
    def test_create_organization_with_initial_lead_mentor(self):
        """Scoped creation invites an existing global-email user without linking them."""
        mentor_user = User.objects.create_user(
            username="lead_dev", email="leaddev@example.test"
        )
        data = {
            "name": "Cyber Hawks",
            "subdomain": "cyber-hawks",
            "is_active": True,
            "initial_lead_mentor_email": "leaddev@example.test",
            "time_zone": "America/New_York",
            "primary_color": "#0056b3",
        }
        with patch(
            "organizations.services.send_invitation_email", return_value=True
        ) as send:
            response = self.client.post(
                reverse("platform_admin:organization_create"), data
            )
        org = Organization.objects.get(subdomain="cyber-hawks")
        invitation = OrganizationInvitation.objects.get(
            organization=org, email="leaddev@example.test"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(invitation.role, "LeadMentor")
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                organization=org, user=mentor_user
            ).exists()
        )
        send.assert_not_called()

    @override_settings(
        SCOPED_AUTH_ROUTES_ENABLED=True,
        MOMENTUM_ROOT_DOMAIN="momentumteam.app",
        ALLOWED_HOSTS=[".momentumteam.app"],
    )
    def test_scoped_organization_creation_invites_without_matching_global_email(self):
        _platform_login(self.client, self.superuser)
        existing = User.objects.create_user(username="other", email="lead@example.test")
        data = {
            "name": "Invited Team",
            "subdomain": "invited-team",
            "is_active": True,
            "initial_lead_mentor_email": "lead@example.test",
            "time_zone": "America/New_York",
            "primary_color": "#0056b3",
        }
        with patch(
            "organizations.services.send_invitation_email", return_value=True
        ) as send:
            response = self.client.post(
                reverse("platform_admin:organization_create"),
                data,
                HTTP_HOST="momentumteam.app",
            )
        self.assertEqual(response.status_code, 302)
        org = Organization.objects.get(subdomain="invited-team")
        invitation = OrganizationInvitation.objects.get(organization=org)
        self.assertEqual(invitation.role, "LeadMentor")
        self.assertEqual(invitation.invited_by, self.superuser)
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=existing, organization=org
            ).exists()
        )
        send.assert_not_called()

    @override_settings(
        SCOPED_AUTH_ROUTES_ENABLED=True,
        MOMENTUM_ROOT_DOMAIN="momentumteam.app",
        ALLOWED_HOSTS=[".momentumteam.app"],
    )
    def test_failed_initial_invitation_can_be_resent_by_platform_admin(self):
        _platform_login(self.client, self.superuser)
        data = {
            "name": "Retry Team",
            "subdomain": "retry-team",
            "is_active": True,
            "initial_lead_mentor_email": "lead@example.test",
            "time_zone": "America/New_York",
            "primary_color": "#0056b3",
        }
        with patch("organizations.services.send_invitation_email", return_value=False):
            response = self.client.post(
                reverse("platform_admin:organization_create"),
                data,
                HTTP_HOST="momentumteam.app",
            )
        org = Organization.objects.get(subdomain="retry-team")
        invitation = OrganizationInvitation.objects.get(organization=org)
        self.assertEqual(response.status_code, 302)
        url = reverse("platform_admin:organization_detail", kwargs={"pk": org.pk})
        with patch("organizations.services.send_invitation_email", return_value=False):
            response = self.client.post(
                url, {"invitation_id": invitation.pk}, HTTP_HOST="momentumteam.app"
            )
        self.assertEqual(response.status_code, 302)
        page = self.client.get(url, HTTP_HOST="momentumteam.app")
        self.assertContains(page, "could not be sent")
        self.assertContains(page, "Send or resend")
        with patch(
            "organizations.services.send_invitation_email", return_value=True
        ) as send:
            response = self.client.post(
                url, {"invitation_id": invitation.pk}, HTTP_HOST="momentumteam.app"
            )
        self.assertEqual(response.status_code, 302)
        send.assert_called_once()
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.superuser,
                event=AuditEvent.ROLE_CHANGED,
                resource_type="OrganizationInvitation",
                resource_id=str(invitation.pk),
            ).exists()
        )
        other = Organization.objects.create(name="Other", subdomain="other-retry")
        with patch("organizations.services.send_invitation_email") as send:
            response = self.client.post(
                reverse("platform_admin:organization_detail", kwargs={"pk": other.pk}),
                {"invitation_id": invitation.pk},
                HTTP_HOST="momentumteam.app",
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/")
        send.assert_not_called()
        invitation.status = OrganizationInvitation.STATUS_ACCEPTED
        invitation.save(update_fields=["status"])
        with patch("organizations.services.send_invitation_email") as send:
            response = self.client.post(
                url, {"invitation_id": invitation.pk}, HTTP_HOST="momentumteam.app"
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/")
        send.assert_not_called()
        invitation.status = OrganizationInvitation.STATUS_PENDING
        invitation.save(update_fields=["status"])
        self.client.logout()
        with patch("organizations.services.send_invitation_email") as send:
            response = self.client.post(
                url, {"invitation_id": invitation.pk}, HTTP_HOST="momentumteam.app"
            )
        self.assertIn(response.status_code, (302, 403))
        send.assert_not_called()
        self.client.force_login(User.objects.create_user(username="not-admin"))
        with patch("organizations.services.send_invitation_email") as send:
            response = self.client.post(
                url, {"invitation_id": invitation.pk}, HTTP_HOST="momentumteam.app"
            )
        self.assertIn(response.status_code, (302, 403))
        send.assert_not_called()

    def test_create_organization_with_unregistered_lead_mentor_invites(self):
        """Creating an organization with unknown email generates an invitation."""
        data = {
            "name": "Quantum Bots",
            "subdomain": "quantum-bots",
            "is_active": True,
            "initial_lead_mentor_email": "future_lead@example.com",
            "time_zone": "America/New_York",
            "primary_color": "#0056b3",
        }
        self.client.post(reverse("platform_admin:organization_create"), data)
        org = Organization.objects.get(subdomain="quantum-bots")

        inv = OrganizationInvitation.objects.filter(
            organization=org, email="future_lead@example.com"
        ).first()
        self.assertIsNotNone(inv)
        self.assertEqual(inv.role, "LeadMentor")

    def test_toggle_organization_status(self):
        """Toggling organization active status updates flag and logs audit event."""
        org = Organization.objects.create(
            name="Delta Team", subdomain="delta", is_active=True
        )
        url = reverse(
            "platform_admin:organization_toggle_status", kwargs={"pk": org.pk}
        )

        self.client.post(url)
        org.refresh_from_db()
        self.assertFalse(org.is_active)

        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.ORGANIZATION_STATUS_CHANGED,
                actor=self.superuser,
            ).exists()
        )

        # Toggle back to active
        self.client.post(url)
        org.refresh_from_db()
        self.assertTrue(org.is_active)

    def test_manage_organization_members(self):
        """Add, edit, and remove members in an organization."""
        org = Organization.objects.create(name="Echo Team", subdomain="echo")
        target_user = User.objects.create_user(
            username="member1", email="member1@example.com"
        )

        # 1. Add member
        add_url = reverse(
            "platform_admin:organization_member_add", kwargs={"pk": org.pk}
        )
        self.client.post(
            add_url,
            {
                "user_identifier": "member1@example.com",
                "role": "Mentor",
                "is_active": True,
            },
        )
        membership = UserOrganizationMembership.objects.filter(
            organization=org, user=target_user
        ).first()
        self.assertIsNotNone(membership)
        self.assertEqual(membership.role, "Mentor")

        # 2. Update member role
        update_url = reverse(
            "platform_admin:organization_member_update",
            kwargs={"pk": org.pk, "member_id": membership.pk},
        )
        self.client.post(
            update_url,
            {
                "role": "LeadMentor",
                "is_active": "on",
            },
        )
        membership.refresh_from_db()
        self.assertEqual(membership.role, "LeadMentor")

        # 3. Delete member
        delete_url = reverse(
            "platform_admin:organization_member_delete",
            kwargs={"pk": org.pk, "member_id": membership.pk},
        )
        self.client.post(delete_url)
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                organization=org, user=target_user
            ).exists()
        )


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformUserSupportAndImpersonationTests(TestCase):
    """Test user directory, search, support status toggling, and impersonation workflows."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin", email="admin@example.com"
        )
        self.target_user = User.objects.create_user(
            username="janedoe", email="jane@example.com"
        )
        self.org = Organization.objects.create(name="Team Alpha", subdomain="alpha")
        self.membership = UserOrganizationMembership.objects.create(
            user=self.target_user, organization=self.org, role="Mentor", is_active=True
        )
        AccountOwnership.objects.create(
            user=self.target_user,
            organization=self.org,
            login_email="jane@example.test",
            login_email_key="jane@example.test",
            login_email_verified_at=timezone.now(),
        )

    def test_user_search_and_filtering(self):
        """User directory allows searching by username, email, and filters."""
        _platform_login(self.client, self.superuser)
        url = reverse("platform_admin:user_support")

        # Search by username
        response = self.client.get(url, {"q": "janedoe"})
        self.assertContains(response, "jane@example.com")

        # Filter by role
        response_role = self.client.get(url, {"role": "Mentor"})
        self.assertContains(response_role, "jane@example.com")

    def test_user_toggle_status(self):
        """Support tool toggles regular user active status."""
        _platform_login(self.client, self.superuser)
        url = reverse(
            "platform_admin:user_toggle_status", kwargs={"pk": self.target_user.pk}
        )

        self.client.post(url)
        self.target_user.refresh_from_db()
        self.assertFalse(self.target_user.is_active)

        self.client.post(url)
        self.target_user.refresh_from_db()
        self.assertTrue(self.target_user.is_active)

    @override_settings(
        MOMENTUM_ROOT_DOMAIN="momentumteam.app",
        ALLOWED_HOSTS=["momentumteam.app", ".momentumteam.app"],
        SITE_URL="https://momentumteam.app",
    )
    def test_impersonation_lifecycle(self):
        """Support access uses a separate tenant session and never elevates there."""
        _platform_login(self.client, self.superuser)

        # 1. Start impersonation
        start_url = reverse(
            "platform_admin:impersonate_user", kwargs={"pk": self.target_user.pk}
        )
        response = self.client.post(
            start_url,
            {"organization_id": self.org.pk},
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.superuser.pk)

        tenant_client = Client()
        prepared = tenant_client.post(
            reverse("organizations:support_impersonation_handoff"),
            {
                "handoff_id": str(response.context["handoff_id"]),
                "handoff_token": response.context["handoff_token"],
            },
            HTTP_HOST="alpha.momentumteam.app",
        )
        self.assertEqual(prepared.status_code, 200)
        tenant_stage = tenant_client.post(
            reverse("organizations:support_impersonation_redeem"),
            {
                "handoff_id": str(prepared.context["handoff_id"]),
                "handoff_token": prepared.context["handoff_token"],
                "csrfmiddlewaretoken": str(prepared.context["csrf_token"]),
            },
            HTTP_HOST="alpha.momentumteam.app",
        )
        self.assertEqual(tenant_stage.status_code, 200)
        authorize_url = reverse(
            "platform_admin:impersonation_authorize",
            kwargs={"handoff_id": prepared.context["handoff_id"]},
        )
        self.assertEqual(
            self.client.get(authorize_url, HTTP_HOST="momentumteam.app").status_code,
            200,
        )
        platform_return = self.client.post(authorize_url, HTTP_HOST="momentumteam.app")
        self.assertEqual(platform_return.status_code, 200)
        return_prepared = tenant_client.post(
            reverse("organizations:support_impersonation_handoff"),
            {
                "stage": "platform_return",
                "handoff_id": str(prepared.context["handoff_id"]),
                "handoff_token": platform_return.context["handoff_token"],
            },
            HTTP_HOST="alpha.momentumteam.app",
        )
        self.assertEqual(return_prepared.status_code, 200)
        tenant_client.post(
            reverse("organizations:support_impersonation_resume"),
            {
                "handoff_id": str(return_prepared.context["handoff_id"]),
                "handoff_token": return_prepared.context["handoff_token"],
                "csrfmiddlewaretoken": str(return_prepared.context["csrf_token"]),
            },
            HTTP_HOST="alpha.momentumteam.app",
        )
        confirmation = tenant_client.get(
            reverse("organizations:support_impersonation_confirm"),
            HTTP_HOST="alpha.momentumteam.app",
        )
        self.assertEqual(confirmation.status_code, 200)
        confirm_resp = tenant_client.post(
            reverse("organizations:support_impersonation_confirm"),
            HTTP_HOST="alpha.momentumteam.app",
        )
        self.assertRedirects(
            confirm_resp,
            reverse("profile_dashboard"),
            fetch_redirect_response=False,
        )

        home_resp = tenant_client.get(
            reverse("profile_dashboard"), HTTP_HOST="alpha.momentumteam.app"
        )
        self.assertEqual(home_resp.status_code, 200)
        self.assertEqual(home_resp.wsgi_request.user, self.target_user)
        self.assertTrue(home_resp.context.get("is_impersonating"))

        # Verify banner in rendered HTML
        self.assertContains(home_resp, "Impersonation Active")
        self.assertContains(home_resp, "Exit Impersonation")

        # Verify audit log recorded
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.USER_IMPERSONATED,
                actor=self.superuser,
            ).exists()
        )

        # 2. Stop impersonation
        stop_url = reverse("platform_admin:impersonate_stop")
        stop_resp = tenant_client.post(stop_url, HTTP_HOST="alpha.momentumteam.app")
        self.assertRedirects(
            stop_resp,
            f"https://momentumteam.app{reverse('platform_admin:dashboard')}",
            fetch_redirect_response=False,
        )

        # Stopping clears only the tenant session; the platform session is untouched.
        dash_resp = self.client.get(
            reverse("platform_admin:dashboard"), HTTP_HOST="momentumteam.app"
        )
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp.wsgi_request.user, self.superuser)
        self.assertNotIn("_auth_user_id", tenant_client.session)

        # Verify stop audit log recorded
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.IMPERSONATION_ENDED,
                actor=self.superuser,
            ).exists()
        )

    def test_cannot_impersonate_another_superuser(self):
        """Superusers cannot impersonate other superusers."""
        other_admin = User.objects.create_superuser(
            username="admin2", email="admin2@example.com"
        )
        _platform_login(self.client, self.superuser)

        url = reverse("platform_admin:impersonate_user", kwargs={"pk": other_admin.pk})
        response = self.client.post(url)
        self.assertRedirects(response, reverse("platform_admin:user_support"))

        # Session should still be original superuser
        self.assertNotIn("impersonator_id", self.client.session)

    def test_switch_organization_context(self):
        """Superuser can switch their active tenant organization context."""
        _platform_login(self.client, self.superuser)
        url = reverse(
            "platform_admin:organization_switch_context", kwargs={"pk": self.org.pk}
        )

        response = self.client.post(url)
        self.assertEqual(self.client.session.get("active_organization_id"), self.org.pk)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformAuditLogExplorerTests(TestCase):
    """Test viewing and filtering audit logs."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin", email="admin@example.com"
        )
        _platform_login(self.client, self.superuser)

        AuditLog.objects.create(
            actor=self.superuser,
            event=AuditEvent.ORGANIZATION_CREATED,
            resource_type="Organization",
            resource_id="1",
            notes="Created test organization",
            outcome="success",
        )

    def test_audit_logs_explorer_view_and_filtering(self):
        """Audit logs view displays events and supports event filtering."""
        url = reverse("platform_admin:audit_logs")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Created test organization")

        # Filter by event
        filtered_resp = self.client.get(url, {"event": AuditEvent.ORGANIZATION_CREATED})
        self.assertEqual(len(filtered_resp.context["logs"]), 1)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app"],
)
class PlatformProfileContactConcurrencyTests(TransactionTestCase):
    def test_competing_profile_edits_do_not_claim_the_same_local_address(self):
        admin = User.objects.create_superuser(username="concurrent-review-admin")
        organization = Organization.objects.create(
            name="Concurrency team", subdomain="concurrency-team"
        )
        profiles = [
            Student.objects.create(
                organization=organization,
                legal_first_name=name,
                last_name="Example",
                personal_email=email,
            )
            for name, email in (
                ("First", "first-old@example.test"),
                ("Second", "second-old@example.test"),
            )
        ]
        claimed = Event()
        second_waiting = Event()
        release = Event()
        _platform_login(self.client, admin)

        def claim_with_pause(org, emails):
            if "first-old@example.test" in emails:
                claims = claim_profile_emails(org, emails)
                claimed.set()
                if not release.wait(10):
                    raise TimeoutError("Second edit did not reach email coordination.")
                return claims
            second_waiting.set()
            return claim_profile_emails(org, emails)

        def edit(profile):
            close_old_connections()
            try:
                client = Client()
                _platform_login(client, admin)
                response = client.post(
                    reverse(
                        "platform_admin:readiness_profile",
                        args=["student", profile.pk],
                    ),
                    {
                        "personal_email": "competing@example.test",
                        "org_email": "",
                        "profile_revision": profile.profile_revision,
                    },
                    HTTP_HOST="momentumteam.app",
                )
                return response.status_code
            finally:
                close_old_connections()

        if connection.vendor == "postgresql":
            with patch(
                "organizations.platform_views.claim_profile_emails",
                side_effect=claim_with_pause,
            ):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(edit, profiles[0])
                    try:
                        self.assertTrue(claimed.wait(10))
                        second = pool.submit(edit, profiles[1])
                        self.assertTrue(second_waiting.wait(10))
                    finally:
                        release.set()
                    results = [first.result(timeout=15), second.result(timeout=15)]
        else:
            results = [edit(profile) for profile in profiles]

        self.assertEqual(sorted(results), [200, 302])
        self.assertEqual(
            Student.all_objects.filter(
                organization=organization, personal_email="competing@example.test"
            ).count(),
            1,
        )


class FloatingStudentAccountFixture:
    """A floating former student login whose family address matches a parent."""

    host = "momentumteam.app"
    family_address = "family@example.test"

    def setUp(self):
        self.admin = User.objects.create_superuser(username="investigator")
        self.org = Organization.objects.create(
            name="Review team", subdomain="review-team"
        )
        self.old_account = User.objects.create_user(
            username="old-student-login", email=self.family_address
        )
        EmailAddress.objects.create(
            user=self.old_account,
            email=self.family_address,
            verified=True,
            primary=True,
        )
        self.current_account = User.objects.create_user(
            username="current-student-login", email="student@example.test"
        )
        self.student = Student.objects.create(
            organization=self.org,
            legal_first_name="Sam",
            last_name="Example",
            personal_email="student@example.test",
            user=self.old_account,
        )
        self.record_link(self.student, self.old_account)
        self.student.user = self.current_account
        self.student.save()
        self.record_link(self.student, self.current_account)
        UserOrganizationMembership.objects.filter(user=self.old_account).delete()
        self.old_account.groups.add(Group.objects.get_or_create(name="Student")[0])
        self.parent = Adult.objects.create(
            organization=self.org,
            legal_first_name="Pat",
            last_name="Example",
            personal_email=self.family_address,
            is_parent=True,
        )
        _platform_login(self.client, self.admin)

    def login_tenant_member(self, user):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.org,
            defaults={"role": "Student", "is_active": True},
        )
        return scoped_login(
            self.client,
            user,
            organization=self.org,
            host=f"{self.org.subdomain}.momentumteam.app",
            login_email=f"tenant-member-{user.pk}@example.test",
        )

    @staticmethod
    def record_link(profile, user):
        # SQLite test runs have no pghistory triggers, so record the snapshot.
        event_model = apps.get_model("programs", f"{type(profile).__name__}Event")
        names = {field.attname for field in event_model._meta.fields}
        data = {
            field.attname: getattr(profile, field.attname)
            for field in type(profile)._meta.fields
            if field.attname in names
        }
        data.update(pgh_label="investigation-test", pgh_obj=profile, user_id=user.pk)
        event_model._base_manager.create(**data)

    def get(self, name, *args, **kwargs):
        return self.client.get(
            reverse(f"platform_admin:{name}", args=args),
            HTTP_HOST=kwargs.get("host", self.host),
        )


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformAccountInvestigationTests(FloatingStudentAccountFixture, TestCase):
    def test_user_investigation_explains_floating_account_and_pending_link(self):
        response = self.get("investigate_user", self.old_account.pk)

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        investigation = response.context["investigation"]
        self.assertEqual(investigation.linked_profiles, [])
        self.assertEqual(
            [(link.type, link.profile_id) for link in investigation.history],
            [("student", self.student.pk)],
        )
        self.assertFalse(investigation.history[0].currently_linked)
        [link_entry] = investigation.link_audit
        self.assertEqual(link_entry.before["user_id"], self.old_account.pk)
        self.assertEqual(link_entry.after["user_id"], self.current_account.pk)
        self.assertIn(
            ("Student", self.org.pk),
            {(role, org.pk) for org, role in investigation.legacy_roles},
        )
        [outcome] = investigation.code_login
        self.assertTrue(outcome.would_link)
        self.assertEqual(outcome.candidates[0].profile, self.parent)
        danger = [f.message for f in investigation.findings if f.level == "danger"]
        self.assertTrue(
            any(
                f"would automatically link Adult #{self.parent.pk}" in message
                and "never linked this account" in message
                for message in danger
            )
        )
        self.assertTrue(any("legacy profile/group fallback" in m for m in danger))
        self.assertContains(response, f"user #{self.current_account.pk}")
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                event=AuditEvent.SENSITIVE_DATA_VIEW,
                resource_type="User",
                resource_id=str(self.old_account.pk),
            ).exists()
        )
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.user_id)
        self.assertContains(
            self.get("user_support"),
            reverse("platform_admin:investigate_user", args=[self.old_account.pk]),
        )

    def test_prediction_matches_live_code_login_linking(self):
        [outcome] = predict_code_login_links(self.old_account)
        self.assertEqual(outcome.candidates[0].profile, self.parent)

        link_unclaimed_profiles(self.old_account, self.family_address)

        self.parent.refresh_from_db()
        self.assertEqual(self.parent.user_id, self.old_account.pk)

    def test_prediction_reports_shared_address_as_ambiguous_like_live_login(self):
        second_parent = Adult.objects.create(
            organization=self.org,
            legal_first_name="Robin",
            last_name="Example",
            personal_email=self.family_address,
            is_parent=True,
        )

        [outcome] = predict_code_login_links(self.old_account)
        self.assertFalse(outcome.would_link)
        self.assertEqual(len(outcome.candidates), 2)

        link_unclaimed_profiles(self.old_account, self.family_address)
        self.assertFalse(
            Adult.all_objects.filter(
                pk__in=[self.parent.pk, second_parent.pk], user__isnull=False
            ).exists()
        )

    def test_profile_investigation_shows_matching_accounts_and_history(self):
        response = self.get("investigate_profile", "adult", self.parent.pk)

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        investigation = response.context["investigation"]
        [entry] = investigation.matching_accounts
        self.assertEqual(entry["user"], self.old_account)
        self.assertTrue(entry["would_link"])
        self.assertTrue(
            any(
                f"User #{self.old_account.pk} would be linked" in f.message
                for f in investigation.findings
                if f.level == "danger"
            )
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                event=AuditEvent.SENSITIVE_DATA_VIEW,
                resource_type="Adult",
                resource_id=str(self.parent.pk),
            ).exists()
        )

        student_page = self.get("investigate_profile", "student", self.student.pk)
        history_users = {
            link.user_id for link in student_page.context["investigation"].history
        }
        self.assertEqual(history_users, {self.old_account.pk, self.current_account.pk})
        self.assertTrue(
            any(
                f"user #{self.old_account.pk}" in f.message
                for f in student_page.context["investigation"].findings
            )
        )

    def test_disconnected_report_flags_suggestion_contradicted_by_history(self):
        response = self.get("disconnected_accounts")

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        [suggestion] = [
            s for s in response.context["suggestions"] if s.user == self.old_account
        ]
        self.assertEqual(suggestion.ref.profile, self.parent)
        self.assertEqual(suggestion.assessment, "contradicted")
        self.assertIn(f"Student #{self.student.pk}", suggestion.detail)
        [row] = [
            r for r in response.context["floating"] if r["user"] == self.old_account
        ]
        self.assertTrue(row["legacy_role_risk"])
        self.assertEqual(
            [(link.type, link.profile_id) for link in row["history"]],
            [("student", self.student.pk)],
        )
        self.assertNotContains(response, self.family_address)

    def test_pages_require_platform_superuser_and_are_read_only(self):
        urls = [
            reverse("platform_admin:investigate_user", args=[self.old_account.pk]),
            reverse(
                "platform_admin:investigate_profile", args=["adult", self.parent.pk]
            ),
            reverse("platform_admin:disconnected_accounts"),
        ]
        member = User.objects.create_user(username="tenant-member")
        for url in urls:
            with self.subTest(url=url):
                _platform_login(self.client, self.admin)
                self.assertNotEqual(
                    self.client.get(
                        url, HTTP_HOST="review-team.momentumteam.app"
                    ).status_code,
                    200,
                )
                self.assertEqual(
                    self.client.post(url, HTTP_HOST=self.host).status_code, 405
                )
                self.login_tenant_member(member)
                self.assertEqual(
                    self.client.get(url, HTTP_HOST=self.host).status_code, 403
                )
                self.client.logout()
                self.assertEqual(
                    self.client.get(url, HTTP_HOST=self.host).status_code, 302
                )
        _platform_login(self.client, self.admin)
        # The project's handler404 redirects unknown profile types to home.
        self.assertRedirects(
            self.get("investigate_profile", "invalid", self.parent.pk),
            "/",
            fetch_redirect_response=False,
        )


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformAccountRepairTests(FloatingStudentAccountFixture, TestCase):
    reason = "Duplicate login from before the student changed address."

    def post(self, name, *args, data=None, query="", host=None):
        return self.client.post(
            reverse(f"platform_admin:{name}", args=args) + query,
            data or {},
            HTTP_HOST=host or self.host,
        )

    def repair_data(self, user, **extra):
        data = {
            "reason": self.reason,
            "confirmed": "on",
            "fingerprint": account_fingerprint(user),
        }
        data.update(extra)
        return data

    def test_retire_previews_then_retires_floating_account(self):
        self.old_account.user_permissions.add(
            Permission.objects.filter(codename="view_student").first()
        )
        UserCalendarToken.objects.create(user=self.old_account)
        preview = self.get("retire_user", self.old_account.pk)

        self.assertEqual(preview.status_code, 200)
        self.assertIn("no-store", preview["Cache-Control"])
        self.assertTrue(preview.context["plan"].allowed)
        self.assertContains(preview, self.family_address)
        self.assertTrue(
            self.get("investigate_user", self.old_account.pk).context["can_retire"]
        )
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.is_active)

        missing_reason = self.post(
            "retire_user",
            self.old_account.pk,
            data=self.repair_data(self.old_account, reason=""),
        )
        self.assertEqual(missing_reason.status_code, 200)
        self.assertTrue(EmailAddress.objects.filter(user=self.old_account).exists())

        response = self.post(
            "retire_user", self.old_account.pk, data=self.repair_data(self.old_account)
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:investigate_user", args=[self.old_account.pk]),
            fetch_redirect_response=False,
        )
        self.old_account.refresh_from_db()
        self.assertFalse(self.old_account.is_active)
        self.assertEqual(
            self.old_account.username, f"retired-user-{self.old_account.pk}"
        )
        self.assertEqual(self.old_account.email, "")
        self.assertFalse(self.old_account.has_usable_password())
        self.assertFalse(EmailAddress.objects.filter(user=self.old_account).exists())
        self.assertFalse(self.old_account.groups.exists())
        self.assertFalse(self.old_account.user_permissions.exists())
        self.assertFalse(
            UserCalendarToken.objects.filter(user=self.old_account).exists()
        )
        self.assertEqual(predict_code_login_links(self.old_account), [])
        # History snapshots keep the account id.
        self.assertTrue(
            apps.get_model("programs", "StudentEvent")
            ._base_manager.filter(user_id=self.old_account.pk)
            .exists()
        )

        deactivation = AuditLog.objects.get(
            event=AuditEvent.ACCOUNT_DEACTIVATED,
            actor=self.admin,
            resource_id=str(self.old_account.pk),
            notes__contains=self.reason,
        )
        self.assertEqual(deactivation.before["groups"], ["Student"])
        self.assertEqual(deactivation.before["calendar_token"], "[REDACTED]")
        self.assertEqual(deactivation.after["calendar_token"], "[REDACTED]")
        removed = AuditLog.objects.filter(
            event=AuditEvent.LOGIN_ADDRESS_REPLACED,
            actor=self.admin,
            resource_id=str(self.old_account.pk),
        )
        self.assertEqual(
            {entry.login_address_detail.old_address for entry in removed},
            {self.family_address},
        )
        for entry in [deactivation, *removed]:
            self.assertNotIn(self.family_address, str(entry.before))
            self.assertNotIn(self.family_address, str(entry.after))
            self.assertNotIn(self.family_address, entry.notes)

        self.assertFalse(
            self.get("investigate_user", self.old_account.pk).context["can_retire"]
        )

    def test_retire_refuses_stale_preview_and_protected_accounts(self):
        stale = self.repair_data(self.old_account)
        EmailAddress.objects.create(
            user=self.old_account, email="other@example.test", verified=False
        )

        response = self.post("retire_user", self.old_account.pk, data=stale)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed after the preview")
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.is_active)

        staff = User.objects.create_user(username="staff-login", is_staff=True)
        owned = User.objects.create_user(username="owned-login")
        AccountOwnership.objects.create(user=owned, organization=self.org)
        for user in (self.admin, staff, self.current_account, owned):
            with self.subTest(user=user.username):
                plan = plan_retirement(user)
                self.assertFalse(plan.allowed)
                with self.assertRaises(RepairRefused):
                    apply_retirement(
                        user.pk,
                        reason=self.reason,
                        expected_fingerprint=plan.fingerprint,
                        actor=self.admin,
                    )
                user.refresh_from_db()
                self.assertTrue(user.is_active)

    def test_retirement_and_legacy_group_removal_roll_back_on_audit_failure(self):
        with patch("organizations.account_repair.log_event", return_value=None):
            with self.assertRaises(RepairRefused):
                apply_retirement(
                    self.old_account.pk,
                    reason=self.reason,
                    expected_fingerprint=account_fingerprint(self.old_account),
                    actor=self.admin,
                )
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.is_active)
        self.assertTrue(EmailAddress.objects.filter(user=self.old_account).exists())

        plan = plan_legacy_group_removal(self.old_account)
        with self.assertRaises(RepairRefused):
            apply_legacy_group_removal(
                self.old_account.pk,
                reason="",
                expected_fingerprint=plan.fingerprint,
                actor=self.admin,
            )
        with self.assertRaises(RepairRefused):
            apply_legacy_group_removal(
                self.old_account.pk,
                reason=self.reason,
                expected_fingerprint="0" * 64,
                actor=self.admin,
            )
        with patch("organizations.account_repair.log_event", return_value=None):
            with self.assertRaises(RepairRefused):
                apply_legacy_group_removal(
                    self.old_account.pk,
                    reason=self.reason,
                    expected_fingerprint=plan.fingerprint,
                    actor=self.admin,
                )
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.groups.filter(name="Student").exists())

    def test_clear_legacy_groups_ends_fallback_roles(self):
        preview = self.get("clear_legacy_groups", self.old_account.pk)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["plan"].groups, ["Student"])
        self.assertTrue(
            self.get("investigate_user", self.old_account.pk).context[
                "can_clear_legacy_groups"
            ]
        )

        response = self.post(
            "clear_legacy_groups",
            self.old_account.pk,
            data=self.repair_data(self.old_account),
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.old_account.groups.exists())
        self.assertEqual(
            investigate_user(User.objects.get(pk=self.old_account.pk)).legacy_roles,
            [],
        )
        entry = AuditLog.objects.get(
            event=AuditEvent.ROLE_CHANGED,
            actor=self.admin,
            resource_id=str(self.old_account.pk),
        )
        self.assertEqual(entry.before["groups"], ["Student"])
        self.assertEqual(entry.after["groups"], [])
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.is_active)

        UserOrganizationMembership.objects.create(
            user=self.old_account, organization=self.org, role="Student"
        )
        self.old_account.groups.add(Group.objects.get(name="Student"))
        self.assertFalse(plan_legacy_group_removal(self.old_account).allowed)

    def test_link_requires_history_acknowledgement_and_records_actor(self):
        query = f"?user_id={self.old_account.pk}"
        preview = self.client.get(
            reverse("platform_admin:link_profile", args=["adult", self.parent.pk])
            + query,
            HTTP_HOST=self.host,
        )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["plan"].assessment, "contradicted")

        data = self.repair_data(
            self.old_account,
            user_id=self.old_account.pk,
            confirmed_identity="on",
            confirmed_quiescent="on",
            profile_revision=self.parent.profile_revision,
        )
        unacknowledged = self.post("link_profile", "adult", self.parent.pk, data=data)
        self.assertEqual(unacknowledged.status_code, 200)
        self.assertIn("acknowledge_history", unacknowledged.context["form"].errors)
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.user_id)

        stale = self.post(
            "link_profile",
            "adult",
            self.parent.pk,
            data={
                **data,
                "acknowledge_history": "on",
                "profile_revision": self.parent.profile_revision + 1,
            },
        )
        self.assertContains(stale, "profile changed after it was reviewed")
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.user_id)

        response = self.post(
            "link_profile",
            "adult",
            self.parent.pk,
            data={**data, "acknowledge_history": "on"},
        )

        self.assertRedirects(
            response,
            reverse(
                "platform_admin:investigate_profile", args=["adult", self.parent.pk]
            ),
            fetch_redirect_response=False,
        )
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.user_id, self.old_account.pk)
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.PROFILE_LINK_CHANGED,
                actor=self.admin,
                resource_id=str(self.parent.pk),
                notes__contains=self.reason,
            ).exists()
        )

    def test_retired_account_cannot_be_linked(self):
        apply_retirement(
            self.old_account.pk,
            reason=self.reason,
            expected_fingerprint=account_fingerprint(self.old_account),
            actor=self.admin,
        )
        with self.assertRaisesMessage(CommandError, "Retired accounts"):
            call_command(
                "find_disconnected_accounts",
                fix=True,
                organization_id=self.org.pk,
                profile_type="adult",
                profile_id=self.parent.pk,
                user_id=self.old_account.pk,
                confirm_link=True,
                confirm_quiescent=True,
                stdout=StringIO(),
            )

    def test_retire_command_previews_and_requires_reason(self):
        out = StringIO()
        call_command("retire_user_account", user_id=self.old_account.pk, stdout=out)
        self.assertIn(account_fingerprint(self.old_account), out.getvalue())
        self.assertIn("Dry run", out.getvalue())
        with self.assertRaisesMessage(CommandError, "--reason"):
            call_command(
                "retire_user_account",
                user_id=self.old_account.pk,
                execute=True,
                expected_fingerprint=account_fingerprint(self.old_account),
                actor_id=self.admin.pk,
                stdout=StringIO(),
            )
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.is_active)

    def test_repair_pages_require_platform_superuser(self):
        urls = [
            reverse("platform_admin:retire_user", args=[self.old_account.pk]),
            reverse("platform_admin:clear_legacy_groups", args=[self.old_account.pk]),
            reverse("platform_admin:link_profile", args=["adult", self.parent.pk])
            + f"?user_id={self.old_account.pk}",
        ]
        member = User.objects.create_user(username="tenant-member")
        data = self.repair_data(self.old_account)
        for url in urls:
            with self.subTest(url=url):
                _platform_login(self.client, self.admin)
                for method in (self.client.get, self.client.post):
                    self.assertNotEqual(
                        method(
                            url, data, HTTP_HOST="review-team.momentumteam.app"
                        ).status_code,
                        200,
                    )
                self.login_tenant_member(member)
                self.assertEqual(
                    self.client.get(url, HTTP_HOST=self.host).status_code, 403
                )
                self.assertEqual(
                    self.client.post(url, data, HTTP_HOST=self.host).status_code, 403
                )
                self.client.logout()
                self.assertEqual(
                    self.client.post(url, data, HTTP_HOST=self.host).status_code, 302
                )
        self.old_account.refresh_from_db()
        self.assertTrue(self.old_account.is_active)
        self.assertTrue(self.old_account.groups.exists())
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.user_id)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformProfileCleanupTests(FloatingStudentAccountFixture, TestCase):
    reason = "Cleaning up duplicate records found in review."

    def post(self, name, *args, data=None, query=""):
        return self.client.post(
            reverse(f"platform_admin:{name}", args=args) + query,
            data or {},
            HTTP_HOST=self.host,
        )

    def confirm(self, **extra):
        data = {"reason": self.reason, "confirmed": "on"}
        data.update(extra)
        return data

    def test_membership_repairs_validate_preview_and_roll_back_audit_failure(self):
        UserOrganizationMembership.objects.filter(
            user=self.current_account, organization=self.org, role="Student"
        ).delete()
        profile_filter = ("student", self.student.pk)
        gaps = membership_gaps(profile_filter)
        fingerprint = membership_gaps_fingerprint(gaps)

        for reason, expected_fingerprint in (
            ("", fingerprint),
            (self.reason, "0" * 64),
        ):
            with self.subTest(reason=reason, fingerprint=expected_fingerprint):
                with self.assertRaises(RepairRefused):
                    apply_membership_backfill(
                        expected_fingerprint=expected_fingerprint,
                        reason=reason,
                        actor=self.admin,
                        profile=profile_filter,
                    )

        with patch("organizations.profile_repair.log_event", return_value=None):
            with self.assertRaises(RepairRefused):
                apply_membership_backfill(
                    expected_fingerprint=fingerprint,
                    reason=self.reason,
                    actor=self.admin,
                    profile=profile_filter,
                )
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=self.current_account, organization=self.org, role="Student"
            ).exists()
        )

        stray = UserOrganizationMembership.objects.create(
            user=self.old_account, organization=self.org, role="Parent"
        )
        with self.assertRaises(RepairRefused):
            apply_membership_deactivation(stray.pk, reason="", actor=self.admin)
        with patch("organizations.profile_repair.log_event", return_value=None):
            with self.assertRaises(RepairRefused):
                apply_membership_deactivation(
                    stray.pk, reason=self.reason, actor=self.admin
                )
        stray.refresh_from_db()
        self.assertTrue(stray.is_active)

    # --- account merge -----------------------------------------------------
    def spare_account(self):
        spare = User.objects.create_user(username="spare-login")
        EmailAddress.objects.create(
            user=spare, email="spare@example.test", verified=True, primary=True
        )
        for membership in UserOrganizationMembership.objects.filter(
            user=self.current_account
        ):
            UserOrganizationMembership.objects.create(
                user=spare,
                organization=membership.organization,
                role=membership.role,
                is_active=membership.is_active,
            )
        return spare

    def test_account_merge_previews_then_merges_with_actor_and_reason(self):
        spare = self.spare_account()
        investigate = self.get("investigate_user", spare.pk)
        self.assertTrue(investigate.context["can_merge"])
        self.assertEqual(self.get("merge_user", spare.pk).context["plan"], None)

        preview = self.client.get(
            reverse("platform_admin:merge_user", args=[spare.pk]),
            {"target": self.current_account.pk},
            HTTP_HOST=self.host,
        )
        self.assertEqual(preview.status_code, 200)
        self.assertIn("no-store", preview["Cache-Control"])
        plan = preview.context["plan"]
        self.assertTrue(plan.allowed)
        self.assertTrue(User.objects.filter(pk=spare.pk).exists())

        response = self.post(
            "merge_user",
            spare.pk,
            data=self.confirm(
                target=self.current_account.pk, fingerprint=plan.fingerprint
            ),
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:investigate_user", args=[self.current_account.pk]),
            fetch_redirect_response=False,
        )
        self.assertFalse(User.objects.filter(pk=spare.pk).exists())
        self.assertTrue(
            EmailAddress.objects.filter(
                user=self.current_account, email="spare@example.test"
            ).exists()
        )
        entry = AuditLog.objects.get(
            event=AuditEvent.RECORDS_MERGED,
            resource_id=str(self.current_account.pk),
        )
        self.assertEqual(entry.actor, self.admin)
        self.assertIn(self.reason, entry.notes)

    def test_account_merge_refuses_stale_preview_and_membership_mismatch(self):
        spare = self.spare_account()
        preview = self.client.get(
            reverse("platform_admin:merge_user", args=[spare.pk]),
            {"target": self.current_account.pk},
            HTTP_HOST=self.host,
        )
        stale = self.confirm(
            target=self.current_account.pk,
            fingerprint=preview.context["plan"].fingerprint,
        )
        EmailAddress.objects.create(user=spare, email="late@example.test")

        response = self.post("merge_user", spare.pk, data=stale)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed")
        self.assertTrue(User.objects.filter(pk=spare.pk).exists())

        mismatch = self.client.get(
            reverse("platform_admin:merge_user", args=[self.old_account.pk]),
            {"target": self.current_account.pk},
            HTTP_HOST=self.host,
        )
        self.assertFalse(mismatch.context["plan"].allowed)
        self.assertFalse(mismatch.context["plan"].memberships_match)
        self.assertContains(
            mismatch,
            reverse("platform_admin:retire_user", args=[self.old_account.pk]),
        )
        response = self.post(
            "merge_user",
            self.old_account.pk,
            data=self.confirm(
                target=self.current_account.pk,
                fingerprint=mismatch.context["plan"].fingerprint,
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(User.objects.filter(pk=self.old_account.pk).exists())
        self.assertFalse(
            AuditLog.objects.filter(event=AuditEvent.RECORDS_MERGED).exists()
        )

    # --- duplicate parents -------------------------------------------------
    def duplicate_parent(self):
        duplicate = Adult.objects.create(
            organization=self.org,
            legal_first_name="Pat",
            last_name="Example",
            personal_email=self.family_address,
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.org, adult=duplicate, student=self.student
        )
        return duplicate

    def merge_parent_data(self, keep, source, **extra):
        keep.refresh_from_db()
        source.refresh_from_db()
        return self.confirm(
            keep=keep.pk,
            source=source.pk,
            confirmed_identity="on",
            keep_revision=keep.profile_revision,
            source_revision=source.profile_revision,
            **extra,
        )

    def test_duplicate_parent_report_and_merge(self):
        duplicate = self.duplicate_parent()
        report = self.get("duplicate_parents")
        self.assertEqual(report.status_code, 200)
        grouped = {
            row["adult"].pk
            for group in report.context["strong"]
            for row in group["rows"]
        }
        self.assertEqual(grouped, {self.parent.pk, duplicate.pk})
        self.assertContains(report, reverse("platform_admin:merge_parents"))

        query = f"?keep={self.parent.pk}&source={duplicate.pk}"
        preview = self.client.get(
            reverse("platform_admin:merge_parents") + query, HTTP_HOST=self.host
        )
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.context["plan"].allowed)

        missing_identity = self.merge_parent_data(self.parent, duplicate)
        del missing_identity["confirmed_identity"]
        self.assertEqual(
            self.post("merge_parents", data=missing_identity).status_code, 200
        )
        self.assertTrue(Adult.all_objects.filter(pk=duplicate.pk).exists())

        response = self.post(
            "merge_parents", data=self.merge_parent_data(self.parent, duplicate)
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:duplicate_parents"),
            fetch_redirect_response=False,
        )
        self.assertFalse(Adult.all_objects.filter(pk=duplicate.pk).exists())
        self.assertTrue(
            AdultStudentRelationship.objects.filter(
                adult=self.parent, student=self.student
            ).exists()
        )
        entry = AuditLog.objects.get(
            event=AuditEvent.RECORDS_MERGED, resource_id=str(self.parent.pk)
        )
        self.assertEqual(entry.actor, self.admin)
        self.assertEqual(entry.organization, self.org)
        self.assertIn(self.reason, entry.notes)

    def test_parent_merge_refuses_stale_preview_and_two_logins(self):
        duplicate = self.duplicate_parent()
        stale = self.merge_parent_data(self.parent, duplicate)
        self.parent.city = "Pittsburgh"
        self.parent.save()

        response = self.post("merge_parents", data=stale)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "changed after the preview")
        self.assertTrue(Adult.all_objects.filter(pk=duplicate.pk).exists())

        self.parent.user = User.objects.create_user(username="parent-login")
        self.parent.save()
        duplicate.user = User.objects.create_user(username="duplicate-login")
        duplicate.save()
        response = self.post(
            "merge_parents", data=self.merge_parent_data(self.parent, duplicate)
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Both records have login accounts")
        self.assertTrue(Adult.all_objects.filter(pk=duplicate.pk).exists())

    # --- disassociated parents ---------------------------------------------
    def converted_application(self):
        program = Program.objects.create(
            organization=self.org, name="Summer", start_date=timezone.localdate()
        )
        return Application.objects.create(
            organization=self.org,
            applicant_type=Application.Type.STUDENT,
            program=program,
            status=Application.Status.CONVERTED,
            converted_student=self.student,
            email="student@example.test",
            data={
                "step7-primaryparent": {
                    "legal_first_name": "Pat",
                    "last_name": "Example",
                    "email": self.family_address,
                    "relationship_to_student": "parent",
                }
            },
        )

    def test_disassociated_parent_report_and_relink(self):
        application = self.converted_application()
        report = self.get("disassociated_parents")
        self.assertEqual(report.status_code, 200)
        rows = [
            row
            for item in report.context["applications"]
            if item["application"].pk == application.pk
            for row in item["rows"]
        ]
        self.assertTrue(rows[0]["relinkable"])
        self.assertEqual(rows[0]["adult"], self.parent)

        url = reverse("platform_admin:relink_parent", args=[application.pk, "primary"])
        preview = self.client.get(url, {"adult": self.parent.pk}, HTTP_HOST=self.host)
        self.assertTrue(preview.context["plan"].allowed)

        response = self.client.post(
            url, self.confirm(adult=self.parent.pk), HTTP_HOST=self.host
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:disassociated_parents"),
            fetch_redirect_response=False,
        )
        self.assertTrue(
            AdultStudentRelationship.objects.filter(
                adult=self.parent, student=self.student
            ).exists()
        )
        entry = AuditLog.objects.get(event=AuditEvent.GUARDIAN_ADDED)
        self.assertEqual(entry.actor, self.admin)
        self.assertEqual(entry.organization, self.org)

        again = self.client.post(
            url, self.confirm(adult=self.parent.pk), HTTP_HOST=self.host
        )
        self.assertEqual(again.status_code, 200)
        self.assertFalse(again.context["plan"].allowed)
        self.assertEqual(
            AuditLog.objects.filter(event=AuditEvent.GUARDIAN_ADDED).count(), 1
        )

    def test_relink_refuses_other_adults_and_unknown_slots(self):
        application = self.converted_application()
        other = Adult.objects.create(
            organization=self.org,
            legal_first_name="Other",
            last_name="Person",
            is_parent=True,
        )
        url = reverse("platform_admin:relink_parent", args=[application.pk, "primary"])
        response = self.client.post(
            url, self.confirm(adult=other.pk), HTTP_HOST=self.host
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AdultStudentRelationship.objects.filter(adult=other).exists())
        bad_slot = reverse(
            "platform_admin:relink_parent", args=[application.pk, "tertiary"]
        )
        self.assertNotEqual(
            self.client.get(
                bad_slot, {"adult": self.parent.pk}, HTTP_HOST=self.host
            ).status_code,
            200,
        )

    # --- membership gaps ---------------------------------------------------
    def test_membership_gaps_preview_and_apply(self):
        UserOrganizationMembership.objects.filter(user=self.current_account).delete()
        preview = self.get("membership_gaps")
        self.assertEqual(preview.status_code, 200)
        gaps = preview.context["gaps"]
        self.assertEqual(
            [(gap.profile_type, gap.profile.pk) for gap in gaps],
            [("student", self.student.pk)],
        )
        fingerprint = preview.context["form"].initial["fingerprint"]

        stale = self.post("membership_gaps", data=self.confirm(fingerprint="0" * 64))
        self.assertEqual(stale.status_code, 200)
        self.assertContains(stale, "changed after the preview")
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=self.current_account
            ).exists()
        )

        response = self.post(
            "membership_gaps", data=self.confirm(fingerprint=fingerprint)
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:membership_gaps"),
            fetch_redirect_response=False,
        )
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.current_account,
                organization=self.org,
                role="Student",
                is_active=True,
            ).exists()
        )
        entry = AuditLog.objects.get(event=AuditEvent.ROLE_CHANGED, actor=self.admin)
        self.assertEqual(entry.organization, self.org)
        self.assertEqual(entry.before, {"memberships": []})
        self.assertEqual(self.get("membership_gaps").context["gaps"], [])

    def test_membership_gaps_offers_and_applies_reactivation(self):
        UserOrganizationMembership.objects.filter(
            user=self.current_account, role="Student"
        ).update(is_active=False)
        preview = self.get("membership_gap", "student", self.student.pk)
        self.assertEqual(
            [gap.changes for gap in preview.context["gaps"]],
            [[("activate", "Student", True)]],
        )
        self.assertContains(preview, "Reactivate Student")

        self.post(
            "membership_gap",
            "student",
            self.student.pk,
            data=self.confirm(
                fingerprint=preview.context["form"].initial["fingerprint"]
            ),
        )

        self.assertTrue(
            UserOrganizationMembership.objects.get(
                user=self.current_account, organization=self.org, role="Student"
            ).is_active
        )
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.ROLE_CHANGED, actor=self.admin
            ).exists()
        )

    def test_membership_gaps_never_reactivates_inactive_account(self):
        UserOrganizationMembership.objects.filter(
            user=self.current_account, role="Student"
        ).update(is_active=False)
        self.current_account.is_active = False
        self.current_account.save(update_fields=["is_active"])

        page = self.get("membership_gap", "student", self.student.pk)

        self.assertEqual(page.context["gaps"], [])

    def test_single_profile_membership_scope(self):
        UserOrganizationMembership.objects.filter(user=self.current_account).delete()
        other_user = User.objects.create_user(username="other-student-login")
        other = Student.objects.create(
            organization=self.org,
            legal_first_name="Other",
            last_name="Student",
            user=other_user,
        )
        UserOrganizationMembership.objects.filter(user=other_user).delete()
        page = self.get("membership_gap", "student", self.student.pk)
        self.assertEqual(
            [gap.profile.pk for gap in page.context["gaps"]], [self.student.pk]
        )

        self.post(
            "membership_gap",
            "student",
            self.student.pk,
            data=self.confirm(fingerprint=page.context["form"].initial["fingerprint"]),
        )

        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=self.current_account
            ).exists()
        )
        self.assertFalse(
            UserOrganizationMembership.objects.filter(user=other_user).exists()
        )
        self.assertNotEqual(
            self.get("membership_gap", "mentor", other.pk).status_code, 200
        )

    # --- access --------------------------------------------------------------
    def test_cleanup_pages_require_platform_superuser(self):
        spare = self.spare_account()
        duplicate = self.duplicate_parent()
        application = self.converted_application()
        UserOrganizationMembership.objects.filter(user=self.current_account).delete()
        urls = [
            reverse("platform_admin:merge_user", args=[spare.pk])
            + f"?target={self.current_account.pk}",
            reverse("platform_admin:duplicate_parents"),
            reverse("platform_admin:merge_parents")
            + f"?keep={self.parent.pk}&source={duplicate.pk}",
            reverse("platform_admin:disassociated_parents"),
            reverse("platform_admin:relink_parent", args=[application.pk, "primary"])
            + f"?adult={self.parent.pk}",
            reverse("platform_admin:membership_gaps"),
            reverse("platform_admin:membership_gap", args=["student", self.student.pk]),
        ]
        member = User.objects.create_user(username="tenant-member")
        data = self.confirm(
            target=self.current_account.pk,
            keep=self.parent.pk,
            source=duplicate.pk,
            adult=self.parent.pk,
            confirmed_identity="on",
            keep_revision=self.parent.profile_revision,
            source_revision=duplicate.profile_revision,
            fingerprint="x",
        )
        for url in urls:
            with self.subTest(url=url):
                for method in (self.client.get, self.client.post):
                    _platform_login(self.client, self.admin)
                    self.assertNotEqual(
                        method(
                            url, data, HTTP_HOST="review-team.momentumteam.app"
                        ).status_code,
                        200,
                    )
                    self.login_tenant_member(member)
                    self.assertEqual(
                        method(url, data, HTTP_HOST=self.host).status_code, 403
                    )
                    self.client.logout()
                    self.assertEqual(
                        method(url, data, HTTP_HOST=self.host).status_code, 302
                    )
        self.assertTrue(User.objects.filter(pk=spare.pk).exists())
        self.assertTrue(Adult.all_objects.filter(pk=duplicate.pk).exists())
        self.assertFalse(
            AdultStudentRelationship.objects.filter(adult=self.parent).exists()
        )
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=self.current_account
            ).exists()
        )


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class PlatformAccountHealthTests(FloatingStudentAccountFixture, TestCase):
    reason = "Cleaning up access found in the account health review."

    def confirm(self):
        return {"reason": self.reason, "confirmed": "on"}

    def linked_adult(self, username, organization=None, **flags):
        user = User.objects.create_user(username=username)
        adult = Adult.objects.create(
            organization=organization or self.org,
            legal_first_name=username.title(),
            last_name="Adult",
            user=user,
            **flags,
        )
        return user, adult

    # --- address conflicts -------------------------------------------------
    def test_address_conflicts_report(self):
        other = User.objects.create_user(username="other-login")
        EmailAddress.objects.create(user=other, email="FAMILY@example.test")
        parent_user = User.objects.create_user(username="parent-login")
        self.parent.user = parent_user
        self.parent.save()
        other_org = Organization.objects.create(
            name="Second team", subdomain="second-team"
        )
        foreign = Adult.objects.create(
            organization=other_org,
            legal_first_name="Pat",
            last_name="Example",
            personal_email=self.family_address,
            is_parent=True,
        )

        response = self.get("address_conflicts")

        self.assertEqual(response.status_code, 200)
        shared = {
            item["address"]: {row["user_id"] for row in item["accounts"]}
            for item in response.context["shared_logins"]
        }
        self.assertEqual(shared, {self.family_address: {self.old_account.pk, other.pk}})
        claimed = response.context["claimed_elsewhere"]
        self.assertEqual(
            [(row["profile"].pk, row["owner_ids"]) for row in claimed],
            [(self.parent.pk, [self.old_account.pk])],
        )
        cross = response.context["cross_organization"]
        self.assertEqual(
            {match["profile"].pk for match in cross[0]["profiles"]},
            {self.parent.pk, foreign.pk},
        )

    # --- legacy role groups ------------------------------------------------
    def test_legacy_group_report_lists_only_fallback_accounts(self):
        self.current_account.groups.add(Group.objects.get(name="Student"))
        lead_user, lead_adult = self.linked_adult("lead", is_mentor=True)
        UserOrganizationMembership.objects.filter(user=lead_user).delete()
        lead_user.groups.add(Group.objects.get_or_create(name="LeadMentor")[0])

        response = self.get("legacy_group_accounts")

        self.assertEqual(response.status_code, 200)
        rows = {row["user"].pk: row for row in response.context["rows"]}
        self.assertEqual(set(rows), {self.old_account.pk, lead_user.pk})
        self.assertEqual(rows[self.old_account.pk]["profiles"], [])
        self.assertEqual(
            rows[lead_user.pk]["profiles"], [("adult", lead_adult.pk, self.org.name)]
        )
        self.assertEqual(response.context["inert_count"], 1)
        self.assertContains(
            response,
            reverse("platform_admin:clear_legacy_groups", args=[self.old_account.pk]),
        )
        self.assertContains(
            response,
            reverse("platform_admin:membership_gap", args=["adult", lead_adult.pk]),
        )
        self.assertContains(response, "first add a Lead Mentor membership")

    def test_membership_gap_warns_before_ending_lead_mentor_fallback(self):
        lead_user, lead_adult = self.linked_adult("lead", is_mentor=True)
        UserOrganizationMembership.objects.filter(user=lead_user).delete()
        lead_user.groups.add(Group.objects.get_or_create(name="LeadMentor")[0])

        response = self.get("membership_gap", "adult", lead_adult.pk)

        self.assertTrue(response.context["gaps"][0].ends_lead_mentor_fallback)
        self.assertContains(response, "legacy LeadMentor group")

    # --- unused accounts ---------------------------------------------------
    def test_abandoned_accounts_lists_only_unused_floating_accounts(self):
        old = timezone.now() - timedelta(days=400)
        User.objects.filter(pk=self.old_account.pk).update(
            last_login=old, date_joined=old
        )
        staff = User.objects.create_user(username="old-staff", is_staff=True)
        retired = User.objects.create_user(username="to-retire")
        retired.username = f"retired-user-{retired.pk}"
        retired.save(update_fields=["username"])
        recent = User.objects.create_user(username="recent-login")
        User.objects.filter(
            pk__in=[staff.pk, retired.pk, self.current_account.pk]
        ).update(last_login=old, date_joined=old)

        response = self.get("abandoned_accounts")
        listed = [account.pk for account in response.context["page_obj"]]

        self.assertEqual(listed, [self.old_account.pk])
        self.assertNotIn(recent.pk, listed)
        self.assertContains(
            response, reverse("platform_admin:retire_user", args=[self.old_account.pk])
        )
        longer = self.client.get(
            reverse("platform_admin:abandoned_accounts"),
            {"days": "730"},
            HTTP_HOST=self.host,
        )
        self.assertEqual(list(longer.context["page_obj"]), [])
        invalid = self.client.get(
            reverse("platform_admin:abandoned_accounts"),
            {"days": "-5"},
            HTTP_HOST=self.host,
        )
        self.assertEqual(invalid.context["days"], 365)

    # --- duplicate students ------------------------------------------------
    def test_duplicate_students_grouped_within_organization_without_dob(self):
        birthday = date(2008, 5, 17)
        Student.objects.filter(pk=self.student.pk).update(date_of_birth=birthday)
        twin = Student.objects.create(
            organization=self.org,
            legal_first_name="Sam",
            last_name="Example",
            date_of_birth=birthday,
        )
        other_org = Organization.objects.create(
            name="Second team", subdomain="second-team"
        )
        Student.objects.create(
            organization=other_org, legal_first_name="Sam", last_name="Example"
        )

        response = self.get("duplicate_students")

        self.assertEqual(response.status_code, 200)
        strong = response.context["strong"]
        self.assertEqual(
            [[s.pk for s in group["students"]] for group in strong],
            [[self.student.pk, twin.pk]],
        )
        self.assertTrue(strong[0]["same_dob"])
        self.assertTrue(strong[0]["merge_url"].endswith(reverse("student_merge")))
        self.assertIn("review-team", strong[0]["merge_url"])
        self.assertEqual(response.context["review"], [])
        self.assertNotContains(response, "2008-05-17")
        self.assertNotContains(response, "May 17")

    # --- unbacked memberships ----------------------------------------------
    def test_unbacked_membership_listed_and_deactivated_with_audit(self):
        stray = UserOrganizationMembership.objects.create(
            user=self.old_account, organization=self.org, role="Parent"
        )

        report = self.get("unbacked_memberships")
        self.assertEqual(
            [row["membership"].pk for row in report.context["rows"]], [stray.pk]
        )

        preview = self.get("deactivate_membership", stray.pk)
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.context["plan"].allowed)
        self.assertContains(preview, "only active membership")
        stray.refresh_from_db()
        self.assertTrue(stray.is_active)

        url = reverse("platform_admin:deactivate_membership", args=[stray.pk])
        missing_reason = self.client.post(url, {"confirmed": "on"}, HTTP_HOST=self.host)
        self.assertEqual(missing_reason.status_code, 200)
        stray.refresh_from_db()
        self.assertTrue(stray.is_active)

        response = self.client.post(url, self.confirm(), HTTP_HOST=self.host)

        self.assertRedirects(
            response,
            reverse("platform_admin:unbacked_memberships"),
            fetch_redirect_response=False,
        )
        stray.refresh_from_db()
        self.assertFalse(stray.is_active)
        entry = AuditLog.objects.get(event=AuditEvent.ROLE_CHANGED, actor=self.admin)
        self.assertEqual(entry.organization, self.org)
        self.assertEqual(entry.resource_id, str(self.old_account.pk))
        self.assertIn(self.reason, entry.notes)
        self.assertEqual(self.get("unbacked_memberships").context["rows"], [])

        again = self.client.post(url, self.confirm(), HTTP_HOST=self.host)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(
            AuditLog.objects.filter(event=AuditEvent.ROLE_CHANGED).count(), 1
        )

    def test_backed_or_direct_memberships_cannot_be_deactivated(self):
        backed = UserOrganizationMembership.objects.get(
            user=self.current_account, role="Student"
        )
        lead = UserOrganizationMembership.objects.create(
            user=self.old_account, organization=self.org, role="LeadMentor"
        )
        self.assertEqual(self.get("unbacked_memberships").context["rows"], [])
        for membership in (backed, lead):
            with self.subTest(role=membership.role):
                response = self.client.post(
                    reverse(
                        "platform_admin:deactivate_membership", args=[membership.pk]
                    ),
                    self.confirm(),
                    HTTP_HOST=self.host,
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["plan"].allowed)
                membership.refresh_from_db()
                self.assertTrue(membership.is_active)

    # --- access --------------------------------------------------------------
    def test_account_health_pages_require_platform_superuser(self):
        stray = UserOrganizationMembership.objects.create(
            user=self.old_account, organization=self.org, role="Parent"
        )
        urls = [
            reverse("platform_admin:address_conflicts"),
            reverse("platform_admin:legacy_group_accounts"),
            reverse("platform_admin:abandoned_accounts"),
            reverse("platform_admin:duplicate_students"),
            reverse("platform_admin:unbacked_memberships"),
            reverse("platform_admin:deactivate_membership", args=[stray.pk]),
        ]
        member = User.objects.create_user(username="tenant-member")
        for url in urls:
            with self.subTest(url=url):
                for method in (self.client.get, self.client.post):
                    _platform_login(self.client, self.admin)
                    self.assertNotEqual(
                        method(
                            url,
                            self.confirm(),
                            HTTP_HOST="review-team.momentumteam.app",
                        ).status_code,
                        200,
                    )
                    self.login_tenant_member(member)
                    self.assertEqual(
                        method(url, self.confirm(), HTTP_HOST=self.host).status_code,
                        403,
                    )
                    self.client.logout()
                    self.assertEqual(
                        method(url, self.confirm(), HTTP_HOST=self.host).status_code,
                        302,
                    )
        stray.refresh_from_db()
        self.assertTrue(stray.is_active)
