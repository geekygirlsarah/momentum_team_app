"""Regression tests for disabled global provisioning and profile email ownership."""

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from momentum.adapter import AccountAdapter, _find_or_provision_user_for_email
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, Student

User = get_user_model()

ALLAUTH_OVERRIDE = {
    "ACCOUNT_FORMS": {
        "request_login_code": "momentum.adapter.ProvisioningRequestLoginCodeForm"
    }
}


def _record_authentication(request, user, method, **extra_data):
    from allauth.account.internal.flows.login import record_authentication

    request.session = {}
    record_authentication(request, user, method=method, **extra_data)


class StudentLoginProvisioningTests(TestCase):
    """Tests global provisioning denial and profile email ownership safeguards."""

    def setUp(self):
        self.factory = RequestFactory()
        self.organization = Organization.objects.create(
            name="Login Tests", subdomain="login-tests"
        )
        self.other_organization = Organization.objects.create(
            name="Other Login Tests",
            subdomain="other-login-tests",
        )
        self.student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Alice",
            last_name="Smith",
            personal_email="alice@example.com",
        )

    def test_student_without_user_is_not_globally_provisioned(self):
        self.assertIsNone(self.student.user_id)
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)
        self.assertFalse(User.objects.filter(email="alice@example.com").exists())
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                organization=self.organization
            ).exists()
        )

    def test_pre_login_does_not_globally_provision_profile_addresses(self):
        alumni = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Alice",
            last_name="Smith",
            personal_email="alice@example.com",
            is_alumni=True,
            login_enabled=True,
        )
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")
        self.assertIsNone(self.student.user_id)
        self.assertIsNone(alumni.user_id)
        self.assertFalse(User.objects.filter(email="alice@example.com").exists())

    def test_forced_student_email_addresses_are_not_globally_provisioned(self):
        self.organization.set_setting("org_account_enabled", True, save=False)
        self.organization.set_setting(
            "org_email_domain", "students.example.test", save=False
        )
        self.organization.set_setting("force_student_org_email", True, save=False)
        from organizations.utils import (
            get_organization_settings,
            update_organization_settings,
        )

        update_organization_settings(
            self.organization, get_organization_settings(self.organization)
        )
        self.student.org_email = "alice@students.example.test"
        self.student.save(update_fields=["org_email"])

        for email in ("alice@example.com", "alice@students.example.test"):
            with self.subTest(email=email), self.assertRaises(PermissionDenied):
                _find_or_provision_user_for_email(email)
        self.assertFalse(
            User.objects.filter(
                email__in=("alice@example.com", "alice@students.example.test")
            ).exists()
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    def test_student_andrew_email_is_not_globally_provisioned(self):
        self.student.andrew_email = "alice@andrew.cmu.edu"
        self.student.save(update_fields=["andrew_email"])
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@andrew.cmu.edu")
        self.assertFalse(User.objects.filter(email="alice@andrew.cmu.edu").exists())
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    def test_unknown_email_is_denied_while_global_provisioning_is_disabled(self):
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("nobody@example.com")
        self.assertFalse(User.objects.filter(email="nobody@example.com").exists())

    def test_verified_profile_address_keeps_its_existing_owner(self):
        """A profile contact email cannot move a verified address to its linked user."""
        from allauth.account.models import EmailAddress

        # Set up Student with both emails, like in production.
        self.student.andrew_email = "alice@andrew.cmu.edu"
        self.student.personal_email = "alice@example.com"
        self.student.save(update_fields=["andrew_email", "personal_email"])

        # One User keyed by the andrew email — this is the one linked to the Student.
        andrew_user = User.objects.create_user(
            username="alice@andrew.cmu.edu", email="alice@andrew.cmu.edu"
        )
        EmailAddress.objects.create(
            user=andrew_user,
            email="alice@andrew.cmu.edu",
            verified=True,
            primary=True,
        )
        self.student.user = andrew_user
        self.student.save(update_fields=["user"])

        # A second, separate User keyed by the personal email — the source of the bug.
        personal_user = User.objects.create_user(
            username="alice@example.com", email="alice@example.com"
        )
        EmailAddress.objects.create(
            user=personal_user,
            email="alice@example.com",
            verified=True,
            primary=True,
        )

        # A verified address has one immutable owner. It must not move to the
        # User linked to a profile merely because the profile lists that email.
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")

        personal_ea = EmailAddress.objects.get(email="alice@example.com")
        self.assertEqual(personal_ea.user_id, personal_user.id)
        self.assertEqual(self.student.user_id, andrew_user.id)
        self.assertTrue(
            EmailAddress.objects.filter(
                user=personal_user, email="alice@example.com"
            ).exists()
        )
        self.assertTrue(
            EmailAddress.objects.filter(
                user=andrew_user, email="alice@andrew.cmu.edu"
            ).exists()
        )
        self.assertEqual(
            EmailAddress.objects.filter(email="alice@example.com").count(), 1
        )

    def test_verified_email_on_other_user_is_never_reassigned(self):
        """A verified email remains owned by its existing account."""
        from allauth.account.models import EmailAddress

        # A profile-linked account must not take over a verified email on another
        # account just because the profile lists it as contact information.
        user = User.objects.create_user(
            username="alice-owner", email="alice@example.com"
        )
        self.student.user = user
        self.student.save(update_fields=["user"])

        other_user = User.objects.create_user(
            username="alice-other", email="someoneelse@example.com"
        )
        EmailAddress.objects.create(
            user=other_user,
            email="alice@example.com",
            verified=True,
            primary=True,
        )

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")

        ea = EmailAddress.objects.get(email="alice@example.com")
        self.assertEqual(ea.user_id, other_user.id)
        self.assertEqual(
            EmailAddress.objects.filter(email="alice@example.com").count(), 1
        )
        self.assertEqual(self.student.user_id, user.id)

    def test_linked_profile_email_change_cannot_redirect_login(self):
        from allauth.account.models import EmailAddress

        victim = User.objects.create_user(
            username="victim", email="victim@example.com", is_superuser=True
        )
        EmailAddress.objects.create(
            user=victim,
            email="victim@example.com",
            verified=True,
            primary=True,
        )
        Adult.objects.create(
            organization=self.organization,
            legal_first_name="Victim",
            last_name="Mentor",
            personal_email="attacker@example.com",
            is_mentor=True,
            login_enabled=True,
            user=victim,
        )

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("attacker@example.com")
        self.assertFalse(
            EmailAddress.objects.filter(email="attacker@example.com").exists()
        )
        self.assertEqual(
            EmailAddress.objects.get(email="victim@example.com").user_id, victim.id
        )

    def test_cross_organization_linked_profile_email_change_cannot_redirect_login(self):
        from allauth.account.models import EmailAddress

        victim = User.objects.create_user(
            username="cross-org-victim", email="victim@example.com"
        )
        EmailAddress.objects.create(
            user=victim,
            email="victim@example.com",
            verified=True,
            primary=True,
        )
        Adult.objects.create(
            organization=self.other_organization,
            legal_first_name="Victim",
            last_name="Mentor",
            personal_email="attacker@example.com",
            is_mentor=True,
            login_enabled=True,
            user=victim,
        )

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("attacker@example.com")
        self.assertFalse(
            EmailAddress.objects.filter(email="attacker@example.com").exists()
        )
        self.assertEqual(
            EmailAddress.objects.get(email="victim@example.com").user_id, victim.id
        )

    @override_settings(
        ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"], EMAIL_ASYNC=False
    )
    def test_profile_email_change_cannot_seed_password_reset_persistence(self):
        from allauth.account.models import EmailAddress

        attacker_email = "attacker@example.com"
        victim = User.objects.create_user(
            username="password-reset-victim",
            email="victim@example.com",
            is_superuser=True,
        )
        victim.set_unusable_password()
        victim.save(update_fields=["password"])
        EmailAddress.objects.create(
            user=victim,
            email="victim@example.com",
            verified=True,
            primary=True,
        )
        Adult.objects.create(
            organization=self.organization,
            legal_first_name="Victim",
            last_name="Admin",
            personal_email=attacker_email,
            is_mentor=True,
            login_enabled=True,
            user=victim,
        )

        mail.outbox.clear()
        self.client.post(
            reverse("account_request_login_code"), {"email": attacker_email}
        )
        self.assertFalse(
            EmailAddress.objects.filter(
                user=victim, email=attacker_email, verified=True
            ).exists()
        )

        self.client.post(reverse("account_reset_password"), {"email": attacker_email})
        self.assertFalse(mail.outbox)
        victim.refresh_from_db()
        self.assertFalse(victim.has_usable_password())
        self.assertEqual(
            EmailAddress.objects.get(email="victim@example.com").user_id, victim.id
        )

    def test_unconfirmed_email_address_cannot_claim_unclaimed_profile(self):
        from allauth.account.models import EmailAddress

        attacker = User.objects.create_user(
            username="attacker", email="attacker@example.com"
        )
        EmailAddress.objects.create(
            user=attacker,
            email="alice@example.com",
            verified=False,
            primary=False,
        )

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)
        self.assertEqual(
            EmailAddress.objects.get(email="alice@example.com").user_id, attacker.id
        )

    def test_ambiguous_user_email_match_is_denied(self):
        User.objects.create_user(username="first-alice", email="alice@example.com")
        User.objects.create_user(username="second-alice", email="alice@example.com")

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    def test_user_email_match_does_not_promote_an_unconfirmed_address(self):
        from allauth.account.models import EmailAddress

        user = User.objects.create_user(
            username="legacy-alice", email="alice@example.com"
        )
        address = EmailAddress.objects.create(
            user=user,
            email="alice@example.com",
            verified=False,
            primary=True,
        )

        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("alice@example.com")
        address.refresh_from_db()
        self.assertFalse(address.verified)
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_request_form_does_not_select_unconfirmed_email_owner(self):
        from allauth.account.models import EmailAddress
        from allauth.core import context as allauth_context

        from momentum.adapter import ProvisioningRequestLoginCodeForm

        attacker = User.objects.create_user(
            username="unconfirmed-owner", email="attacker@example.com"
        )
        EmailAddress.objects.create(
            user=attacker,
            email="alice@example.com",
            verified=False,
            primary=False,
        )
        request = self.factory.post("/accounts/login/code/request/")
        request.session = {}
        form = ProvisioningRequestLoginCodeForm(data={"email": "alice@example.com"})

        with allauth_context.request_context(request):
            with self.assertRaises(PermissionDenied):
                form.is_valid()

        _record_authentication(request, attacker, "code", email="alice@example.com")
        AccountAdapter().pre_login(
            request,
            attacker,
            email_verification="mandatory",
            signal_kwargs=None,
            email="alice@example.com",
            signup=False,
            redirect_url=None,
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)
        self.assertEqual(
            EmailAddress.objects.get(email="alice@example.com").user_id, attacker.id
        )

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_code_request_does_not_mutate_a_linked_users_identity(self):
        from allauth.account.models import EmailAddress
        from allauth.core import context as allauth_context

        from momentum.adapter import ProvisioningRequestLoginCodeForm

        victim = User.objects.create_user(
            username="linked-victim", email="victim@example.com"
        )
        EmailAddress.objects.create(
            user=victim,
            email="victim@example.com",
            verified=True,
            primary=True,
        )
        adult = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Victim",
            last_name="Mentor",
            personal_email="attacker@example.com",
            is_mentor=True,
            login_enabled=True,
            user=victim,
        )
        request = self.factory.post("/accounts/login/code/request/")
        request.session = {}
        form = ProvisioningRequestLoginCodeForm(data={"email": "attacker@example.com"})

        with allauth_context.request_context(request):
            with self.assertRaises(PermissionDenied):
                form.is_valid()

        self.assertFalse(
            EmailAddress.objects.filter(email="attacker@example.com").exists()
        )
        self.assertEqual(adult.user_id, victim.id)
        self.assertEqual(
            EmailAddress.objects.get(email="victim@example.com").user_id, victim.id
        )

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_provisioning_form_denies_unclaimed_student_email(self):
        from momentum.adapter import ProvisioningRequestLoginCodeForm

        request = self.factory.post("/accounts/login/code/request/")
        request.session = {}

        form = ProvisioningRequestLoginCodeForm(data={"email": "alice@example.com"})
        # Patch context.request used by allauth ratelimit
        from allauth.core import context as allauth_context

        with allauth_context.request_context(request):
            with self.assertRaises(PermissionDenied):
                form.is_valid()

        self.assertFalse(User.objects.filter(email="alice@example.com").exists())
        self.assertIsNone(self.student.user_id)

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_provisioning_form_denies_unknown_email_without_creating_user(self):
        from momentum.adapter import ProvisioningRequestLoginCodeForm

        request = self.factory.post("/accounts/login/code/request/")
        request.session = {}

        form = ProvisioningRequestLoginCodeForm(data={"email": "nobody@example.com"})
        from allauth.core import context as allauth_context

        with allauth_context.request_context(request):
            with self.assertRaises(PermissionDenied):
                form.is_valid()

        self.assertFalse(User.objects.filter(email="nobody@example.com").exists())


class ParentLoginProvisioningTests(TestCase):
    """Unclaimed Adult profiles are not provisioned through global login."""

    def setUp(self):
        self.organization = Organization.objects.create(
            name="Parent Login Tests",
            subdomain="parent-login-tests",
        )
        self.parent = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Bob",
            last_name="Smith",
            personal_email="bob@example.com",
            is_parent=True,
        )

    def test_parent_without_user_is_not_globally_provisioned(self):
        self.assertIsNone(self.parent.user_id)
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("bob@example.com")
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.user_id)
        self.assertFalse(User.objects.filter(email="bob@example.com").exists())
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                organization=self.organization
            ).exists()
        )

    def test_mentor_profile_is_not_globally_provisioned(self):
        mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Casey",
            last_name="Mentor",
            personal_email="casey@example.com",
            is_mentor=True,
            mentor_active=True,
            login_enabled=True,
        )
        with self.assertRaises(PermissionDenied):
            _find_or_provision_user_for_email("casey@example.com")
        self.assertIsNone(mentor.user_id)
        self.assertFalse(User.objects.filter(email="casey@example.com").exists())
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                organization=self.organization
            ).exists()
        )
