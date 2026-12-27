from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationEmailDomain,
    UserOrganizationMembership,
)


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=["testserver", "momentumteam.app", ".momentumteam.app"],
)
class EmailDomainRegistryTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="One", slug="one", subdomain="one")
        self.other = Organization.objects.create(
            name="Two", slug="two", subdomain="two"
        )
        self.lead = User.objects.create_user(username="lead")
        self.mentor = User.objects.create_user(username="mentor")
        self.operator = User.objects.create_superuser(
            username="operator", email="op@example.test"
        )
        for user, role in ((self.lead, "LeadMentor"), (self.mentor, "Mentor")):
            UserOrganizationMembership.objects.create(
                user=user, organization=self.org, role=role, is_active=True
            )
        self.request_url = reverse("email_sending_domain_request")
        self.confirm = {
            "action": "approve",
            "confirm_tenant_authorization": "on",
            "confirm_tosend_verification": "on",
            "confirm_sending_key_permission": "on",
        }

    def action_url(self, org, domain):
        return reverse(
            "platform_admin:organization_email_domain_action",
            kwargs={"pk": org.pk, "domain_pk": domain.pk},
        )

    def login_tenant(self, user, organization):
        return scoped_login(
            self.client,
            user,
            organization=organization,
            host=f"{organization.subdomain}.momentumteam.app",
            login_email=user.email or f"{user.username}@example.test",
        )

    def login_platform(self):
        return scoped_login(self.client, self.operator, platform=True)

    def test_lead_can_request_normalized_domain_and_audits_without_email(self):
        self.login_tenant(self.lead, self.org)
        with patch("django.core.mail.send_mail") as send:
            response = self.client.post(
                self.request_url,
                {
                    "hostname": "Mail.Example.org.",
                    "status": "approved",
                    "organization": self.other.pk,
                    "approved_by": self.operator.pk,
                },
                HTTP_HOST="one.momentumteam.app",
            )
        self.assertRedirects(
            response,
            reverse("portal_settings") + "?tab=email",
            fetch_redirect_response=False,
        )
        domain = OrganizationEmailDomain.objects.get()
        self.assertEqual(
            (domain.organization, domain.hostname, domain.status, domain.requested_by),
            (self.org, "mail.example.org", "pending", self.lead),
        )
        self.assertIsNotNone(domain.requested_at)
        self.assertTrue(
            AuditLog.objects.filter(
                resource_type="OrganizationEmailDomain",
                resource_id=str(domain.pk),
                after__status="pending",
            ).exists()
        )
        send.assert_not_called()

    def test_tenant_denial_invalid_duplicate_and_foreign_host(self):
        self.login_tenant(self.mentor, self.org)
        self.client.post(
            self.request_url,
            {"hostname": "mail.example.org"},
            HTTP_HOST="one.momentumteam.app",
        )
        self.assertFalse(OrganizationEmailDomain.objects.exists())
        self.login_tenant(self.lead, self.org)
        self.client.post(
            self.request_url,
            {"hostname": "mail.example.org"},
            HTTP_HOST="two.momentumteam.app",
        )
        self.assertFalse(OrganizationEmailDomain.objects.exists())
        for hostname in (
            "https://example.org",
            "127.0.0.1",
            "mail.example.org",
            "MAIL.EXAMPLE.ORG.",
        ):
            self.client.post(
                self.request_url,
                {"hostname": hostname},
                HTTP_HOST="one.momentumteam.app",
            )
        self.assertEqual(OrganizationEmailDomain.objects.count(), 1)

    def test_unverified_claims_do_not_reserve_and_db_approval_is_unique(self):
        first = OrganizationEmailDomain.objects.create(
            organization=self.org, hostname="shared.example.org"
        )
        second = OrganizationEmailDomain.objects.create(
            organization=self.other, hostname="shared.example.org"
        )
        OrganizationEmailDomain.objects.filter(pk=first.pk).update(
            status="approved", approved_at=timezone.now(), approved_by=self.operator
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            OrganizationEmailDomain.objects.filter(pk=second.pk).update(
                status="approved", approved_at=timezone.now(), approved_by=self.operator
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            OrganizationEmailDomain.objects.bulk_create(
                [
                    OrganizationEmailDomain(
                        organization=self.other, hostname="UPPER.example.org"
                    )
                ]
            )
        first.refresh_from_db()
        first.organization = self.other
        with self.assertRaises(ValidationError):
            first.save()
        first.refresh_from_db()
        first.hostname = "new.example.org"
        with self.assertRaises(ValidationError):
            first.save()

    def test_approval_requires_all_evidence_and_respects_host_role_and_org(self):
        domain = OrganizationEmailDomain.objects.create(
            organization=self.org, hostname="mail.example.org"
        )
        url = self.action_url(self.org, domain)
        self.login_tenant(self.lead, self.org)
        self.assertEqual(
            self.client.post(
                url, self.confirm, HTTP_HOST="momentumteam.app"
            ).status_code,
            403,
        )
        self.login_platform()
        self.assertIn(
            self.client.post(
                url, self.confirm, HTTP_HOST="one.momentumteam.app"
            ).status_code,
            (302, 403, 404),
        )
        domain.refresh_from_db()
        self.assertEqual(domain.status, "pending")
        self.login_platform()
        foreign_response = self.client.post(
            self.action_url(self.other, domain),
            self.confirm,
            HTTP_HOST="momentumteam.app",
        )
        self.assertEqual(foreign_response.status_code, 302)
        domain.refresh_from_db()
        self.assertEqual(domain.status, "pending")
        for key in list(self.confirm)[1:]:
            missing = self.confirm.copy()
            missing.pop(key)
            self.client.post(url, missing, HTTP_HOST="momentumteam.app")
            domain.refresh_from_db()
            self.assertEqual(domain.status, "pending")
        self.client.post(url, self.confirm, HTTP_HOST="momentumteam.app")
        domain.refresh_from_db()
        self.assertEqual(domain.status, "approved")
        self.assertEqual(domain.approved_by, self.operator)
        self.assertIsNotNone(domain.approved_at)
        audit = AuditLog.objects.filter(
            resource_type="OrganizationEmailDomain",
            resource_id=str(domain.pk),
            after__status="approved",
        ).get()
        self.assertEqual(audit.before["status"], "pending")
        self.assertEqual(audit.actor, self.operator)
        self.client.post(url, {"action": "disable"}, HTTP_HOST="momentumteam.app")
        domain.refresh_from_db()
        self.assertEqual(domain.status, "disabled")
        self.assertTrue(
            AuditLog.objects.filter(
                resource_type="OrganizationEmailDomain",
                resource_id=str(domain.pk),
                before__status="approved",
                after__status="disabled",
            ).exists()
        )

    def test_collision_and_audit_failure_leave_state_unchanged(self):
        first = OrganizationEmailDomain.objects.create(
            organization=self.org, hostname="shared.example.org"
        )
        second = OrganizationEmailDomain.objects.create(
            organization=self.other, hostname="shared.example.org"
        )
        self.login_platform()
        self.client.post(
            self.action_url(self.org, first), self.confirm, HTTP_HOST="momentumteam.app"
        )
        self.client.post(
            self.action_url(self.other, second),
            self.confirm,
            HTTP_HOST="momentumteam.app",
        )
        second.refresh_from_db()
        self.assertEqual(second.status, "pending")
        with patch("organizations.email_domain_views.log_event", return_value=None):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    self.action_url(self.org, first),
                    {"action": "disable"},
                    HTTP_HOST="momentumteam.app",
                )
        first.refresh_from_db()
        self.assertEqual(first.status, "approved")
        self.client.post(
            self.action_url(self.org, first),
            {"action": "disable"},
            HTTP_HOST="momentumteam.app",
        )
        self.client.post(
            self.action_url(self.other, second),
            self.confirm,
            HTTP_HOST="momentumteam.app",
        )
        second.refresh_from_db()
        self.assertEqual(second.status, "approved")

    def test_request_audit_failure_rolls_back(self):
        self.login_tenant(self.lead, self.org)
        with patch("organizations.email_domain_views.log_event", return_value=None):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    self.request_url,
                    {"hostname": "mail.example.org"},
                    HTTP_HOST="one.momentumteam.app",
                )
        self.assertFalse(OrganizationEmailDomain.objects.exists())

    def test_organization_detail_shows_review_controls(self):
        domain = OrganizationEmailDomain.objects.create(
            organization=self.org, hostname="mail.example.org"
        )
        self.login_platform()
        response = self.client.get(
            reverse("platform_admin:organization_detail", kwargs={"pk": self.org.pk}),
            HTTP_HOST="momentumteam.app",
        )
        self.assertContains(response, domain.hostname)
        for key in list(self.confirm)[1:]:
            self.assertContains(response, 'name="%s"' % key)
