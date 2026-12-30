from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from audit.events import AuditEvent
from audit.forms import OrganizationAuditFilterForm
from audit.models import AuditLog, LoginAddressAuditDetail
from audit.service import log_event
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    UserOrganizationMembership,
)


@override_settings(
    FILE_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[".momentumteam.app", "testserver"],
)
class LoginAddressAuditEventTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Audit",
            slug="audit-login-address",
            subdomain="audit-login-address",
        )
        self.host = f"{self.organization.subdomain}.momentumteam.app"
        self.user = get_user_model().objects.create_user(username="audit-login-user")
        self.owner = AccountOwnership.objects.create(
            user=self.user, organization=self.organization
        )
        self.address = ScopedLoginAddress.objects.create(
            ownership=self.owner,
            organization=self.organization,
            kind="personal",
            email="person@example.test",
            email_key="person@example.test",
        )

    def test_event_choices_distinguish_verification_and_replacement(self):
        events = (
            AuditEvent.LOGIN_ADDRESS_VERIFIED,
            AuditEvent.LOGIN_ADDRESS_REPLACED,
        )
        self.assertNotEqual(*events)
        for event in events:
            with self.subTest(event=event):
                entry = log_event(
                    event=event,
                    resource=self.address,
                    organization=self.organization,
                    after={"ownership_id": self.owner.pk, "kind": self.address.kind},
                )
                self.assertIsNotNone(entry)
                entry.full_clean()
                self.assertEqual(entry.organization_id, self.organization.pk)
                self.assertEqual(entry.resource_id, str(self.address.pk))
                self.assertEqual(entry.get_event_display(), event.label)
                self.assertNotIn(self.address.email, entry.resource_repr)
                self.assertNotIn(self.address.email, str(entry.after))
                form = OrganizationAuditFilterForm({"event": event, "page_size": "50"})
                self.assertTrue(form.is_valid(), form.errors)

    def test_platform_event_has_no_organization(self):
        user = get_user_model().objects.create_superuser(username="audit-platform")
        owner = AccountOwnership.objects.create(user=user, organization=None)
        address = ScopedLoginAddress.objects.create(
            ownership=owner,
            organization=None,
            kind="personal",
            email="platform@example.test",
            email_key="platform@example.test",
        )
        entry = log_event(
            event=AuditEvent.LOGIN_ADDRESS_REPLACED,
            resource=address,
            after={"ownership_id": owner.pk, "kind": address.kind},
        )
        self.assertIsNotNone(entry)
        self.assertIsNone(entry.organization_id)
        self.assertIsNone(entry.actor_id)

    def test_foreign_request_is_not_attributed_to_either_tenant(self):
        foreign = Organization.objects.create(name="Other", slug="audit-login-other")
        request = RequestFactory().get("/")
        request.organization = foreign
        request.user = self.user
        entry = log_event(
            event=AuditEvent.LOGIN_ADDRESS_VERIFIED,
            resource=self.address,
            request=request,
            organization=self.organization,
        )
        self.assertIsNotNone(entry)
        self.assertIsNone(entry.organization_id)

    def test_event_write_can_rollback_with_transaction(self):
        with self.assertRaisesMessage(ValidationError, "rollback"):
            with transaction.atomic():
                entry = log_event(
                    event=AuditEvent.LOGIN_ADDRESS_VERIFIED,
                    resource=self.address,
                    organization=self.organization,
                )
                self.assertIsNotNone(entry)
                raise ValidationError("rollback")
        self.assertFalse(
            AuditLog.objects.filter(event=AuditEvent.LOGIN_ADDRESS_VERIFIED).exists()
        )

    def test_address_history_is_visible_only_in_platform_audit_admin(self):
        entry = log_event(
            event=AuditEvent.LOGIN_ADDRESS_REPLACED,
            resource=self.address,
            organization=self.organization,
        )
        detail = LoginAddressAuditDetail.objects.create(
            audit_log=entry,
            old_address="old@example.test",
            new_address="new@example.test",
        )
        with self.assertRaises(ValueError):
            detail.save()
        with self.assertRaises(ValueError):
            detail.delete()

        url = reverse("admin:audit_auditlog_change", args=[entry.pk])
        lead = get_user_model().objects.create_user(
            username="audit-lead", is_staff=True
        )
        UserOrganizationMembership.objects.create(
            user=lead, organization=self.organization, role="LeadMentor"
        )
        scoped_login(
            self.client,
            lead,
            organization=self.organization,
            host=self.host,
        )
        self.assertEqual(self.client.get(url, HTTP_HOST=self.host).status_code, 404)
        self.assertFalse(
            AuditLog.objects.filter(
                event=AuditEvent.SENSITIVE_DATA_VIEW,
                resource_type="LoginAddressAuditDetail",
            ).exists()
        )
        admin = get_user_model().objects.create_superuser(username="audit-admin")
        admin_email = f"audit-platform-admin-{admin.pk}@example.test"
        scoped_login(
            self.client,
            admin,
            platform=True,
            login_email=admin_email,
        )
        with self.assertLogs("audit", level="INFO") as logs:
            response = self.client.get(url)
        self.assertContains(response, "old@example.test")
        self.assertContains(response, "new@example.test")
        self.assertNotIn("old@example.test", " ".join(logs.output))
        self.assertNotIn("new@example.test", " ".join(logs.output))
        access = AuditLog.objects.get(
            event=AuditEvent.SENSITIVE_DATA_VIEW,
            resource_type="LoginAddressAuditDetail",
            resource_id=str(detail.pk),
        )
        self.assertEqual(access.actor_id, admin.pk)
        self.assertNotIn("old@example.test", access.notes)
        self.assertNotIn("new@example.test", access.notes)

        with patch("audit.admin.log_event", return_value=None):
            with self.assertRaisesMessage(
                RuntimeError, "Login-address history access audit failed."
            ):
                self.client.get(url)
