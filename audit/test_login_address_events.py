from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import RequestFactory, TestCase

from audit.events import AuditEvent
from audit.forms import OrganizationAuditFilterForm
from audit.models import AuditLog
from audit.service import log_event
from organizations.models import AccountOwnership, Organization, ScopedLoginAddress


class LoginAddressAuditEventTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Audit", slug="audit-login-address"
        )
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
