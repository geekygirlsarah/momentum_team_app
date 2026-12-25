"""Regression tests for live code-login account resolution and profile linking.

An eligible unclaimed profile may receive a bare account at code-request time,
but it is not linked and gains no membership until allauth records successful
code authentication. Profile contact email changes never transfer login identity.
"""

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from GoSAdminPortal.adapter import AccountAdapter, _find_or_provision_user_for_email
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, Student

User = get_user_model()

ALLAUTH_OVERRIDE = {
    "ACCOUNT_FORMS": {
        "request_login_code": "GoSAdminPortal.adapter.ProvisioningRequestLoginCodeForm"
    }
}


def _record_authentication(request, user, method, **extra_data):
    from allauth.account.internal.flows.login import record_authentication

    request.session = {}
    record_authentication(request, user, method=method, **extra_data)


class StudentLoginProvisioningTests(TestCase):
    """Tests safe provisioning and post-authentication student profile linking."""

    def setUp(self):
        self.factory = RequestFactory()
        self.organization = Organization.objects.create(
            name="Login Tests", slug="login-tests", subdomain="login-tests"
        )
        self.other_organization = Organization.objects.create(
            name="Other Login Tests",
            slug="other-login-tests",
            subdomain="other-login-tests",
        )
        self.student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Alice",
            last_name="Smith",
            personal_email="alice@example.com",
        )

    def test_student_without_user_is_provisioned(self):
        """Provisioning creates a bare account; linking waits for verified login."""
        self.assertIsNone(self.student.user_id)
        result = _find_or_provision_user_for_email("alice@example.com")
        self.assertTrue(result)
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)
        user = User.objects.get(email="alice@example.com")
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.organization
            ).exists()
        )
        from allauth.account.models import EmailAddress

        self.assertTrue(
            EmailAddress.objects.filter(
                user=user, email="alice@example.com", verified=True
            ).exists()
        )

        request = self.factory.get("/accounts/login/")
        _record_authentication(request, user, "password", username=user.username)
        AccountAdapter().pre_login(
            request,
            user,
            email_verification="mandatory",
            signal_kwargs=None,
            email="alice@example.com",
            signup=False,
            redirect_url=None,
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

        _record_authentication(request, user, "code", email="alice@example.com")
        self.assertIsNone(
            AccountAdapter().pre_login(
                request,
                user,
                email_verification="mandatory",
                signal_kwargs=None,
                email="alice@example.com",
                signup=False,
                redirect_url=None,
            )
        )
        self.student.refresh_from_db()
        self.assertEqual(self.student.user_id, user.id)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user,
                organization=self.organization,
                role="Student",
                is_active=True,
            ).exists()
        )

    def test_pre_login_falls_back_to_verified_addresses(self):
        alumni = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Alice",
            last_name="Smith",
            personal_email="alice@example.com",
            is_alumni=True,
            login_enabled=True,
        )
        self.assertTrue(_find_or_provision_user_for_email("alice@example.com"))
        user = User.objects.get(email="alice@example.com")
        self.assertIsNone(self.student.user_id)
        self.assertIsNone(alumni.user_id)

        request = self.factory.get("/accounts/login/")
        _record_authentication(request, user, "code", email="alice@example.com")
        AccountAdapter().pre_login(
            request,
            user,
            email_verification="mandatory",
            signal_kwargs=None,
            email=None,
            signup=False,
            redirect_url=None,
        )

        self.student.refresh_from_db()
        alumni.refresh_from_db()
        self.assertEqual(self.student.user_id, user.id)
        self.assertEqual(alumni.user_id, user.id)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user,
                organization=self.organization,
                role="Student",
                is_active=True,
            ).exists()
        )
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.organization, role="Alumni", is_active=True
            ).exists()
        )

    def test_forced_student_email_policy_is_preserved(self):
        self.organization.set_setting("org_account_enabled", True, save=False)
        self.organization.set_setting(
            "org_email_domain", "students.example.test", save=False
        )
        self.organization.set_setting("force_student_org_email", True, save=False)
        self.organization.save(update_fields=["settings"])
        self.student.org_email = "alice@students.example.test"
        self.student.save(update_fields=["org_email"])

        self.assertFalse(_find_or_provision_user_for_email("alice@example.com"))
        self.assertTrue(
            _find_or_provision_user_for_email("alice@students.example.test")
        )
        self.assertTrue(
            User.objects.filter(email="alice@students.example.test").exists()
        )
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    def test_student_andrew_email_is_provisioned(self):
        """Students can also log in via their andrew email."""
        self.student.andrew_email = "alice@andrew.cmu.edu"
        self.student.save(update_fields=["andrew_email"])
        result = _find_or_provision_user_for_email("alice@andrew.cmu.edu")
        self.assertTrue(result)
        self.assertTrue(User.objects.filter(email="alice@andrew.cmu.edu").exists())
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    def test_unknown_email_returns_false(self):
        """An email not associated with any Student, Adult, or User returns False."""
        result = _find_or_provision_user_for_email("nobody@example.com")
        self.assertFalse(result)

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
        result = _find_or_provision_user_for_email("alice@example.com")
        self.assertTrue(result)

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

        result = _find_or_provision_user_for_email("alice@example.com")
        self.assertTrue(result)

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

        self.assertFalse(_find_or_provision_user_for_email("attacker@example.com"))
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

        self.assertFalse(_find_or_provision_user_for_email("attacker@example.com"))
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

        self.assertFalse(_find_or_provision_user_for_email("alice@example.com"))
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)
        self.assertEqual(
            EmailAddress.objects.get(email="alice@example.com").user_id, attacker.id
        )

    def test_ambiguous_user_email_match_is_denied(self):
        User.objects.create_user(username="first-alice", email="alice@example.com")
        User.objects.create_user(username="second-alice", email="alice@example.com")

        self.assertFalse(_find_or_provision_user_for_email("alice@example.com"))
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

        self.assertFalse(_find_or_provision_user_for_email("alice@example.com"))
        address.refresh_from_db()
        self.assertFalse(address.verified)
        self.student.refresh_from_db()
        self.assertIsNone(self.student.user_id)

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_request_form_does_not_select_unconfirmed_email_owner(self):
        from allauth.account.models import EmailAddress
        from allauth.core import context as allauth_context

        from GoSAdminPortal.adapter import ProvisioningRequestLoginCodeForm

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
            self.assertTrue(form.is_valid(), form.errors)

        self.assertIsNone(form._user)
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

        from GoSAdminPortal.adapter import ProvisioningRequestLoginCodeForm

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
            self.assertTrue(form.is_valid(), form.errors)

        self.assertIsNone(form._user)
        self.assertFalse(
            EmailAddress.objects.filter(email="attacker@example.com").exists()
        )
        self.assertEqual(adult.user_id, victim.id)
        self.assertEqual(
            EmailAddress.objects.get(email="victim@example.com").user_id, victim.id
        )

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_provisioning_form_clean_email_provisions_student(self):
        """ProvisioningRequestLoginCodeForm.clean_email provisions a User for a student."""
        from GoSAdminPortal.adapter import ProvisioningRequestLoginCodeForm

        request = self.factory.post("/accounts/login/code/request/")
        request.session = {}

        form = ProvisioningRequestLoginCodeForm(data={"email": "alice@example.com"})
        # Patch context.request used by allauth ratelimit
        from allauth.core import context as allauth_context

        with allauth_context.request_context(request):
            is_valid = form.is_valid()

        self.assertTrue(is_valid, form.errors)
        self.assertIsNotNone(form._user)
        self.assertEqual(form._user.email, "alice@example.com")

    @override_settings(ACCOUNT_FORMS=ALLAUTH_OVERRIDE["ACCOUNT_FORMS"])
    def test_provisioning_form_leaves_user_none_for_unknown_email(self):
        """ProvisioningRequestLoginCodeForm leaves _user=None for emails not in the system."""
        from GoSAdminPortal.adapter import ProvisioningRequestLoginCodeForm

        request = self.factory.post("/accounts/login/code/request/")
        request.session = {}

        form = ProvisioningRequestLoginCodeForm(data={"email": "nobody@example.com"})
        from allauth.core import context as allauth_context

        with allauth_context.request_context(request):
            is_valid = form.is_valid()

        # With PREVENT_ENUMERATION (allauth default), the form is still valid for
        # unknown emails — but _user must be None so allauth sends unknown_account mail.
        self.assertTrue(is_valid)
        self.assertIsNone(form._user)


class ParentLoginProvisioningTests(TestCase):
    """Tests post-authentication linking for Adult profiles and their roles."""

    def setUp(self):
        self.organization = Organization.objects.create(
            name="Parent Login Tests",
            slug="parent-login-tests",
            subdomain="parent-login-tests",
        )
        self.parent = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Bob",
            last_name="Smith",
            personal_email="bob@example.com",
            is_parent=True,
        )

    def test_parent_without_user_is_provisioned(self):
        """The parent profile links and gains membership only after code login."""
        self.assertIsNone(self.parent.user_id)
        result = _find_or_provision_user_for_email("bob@example.com")
        self.assertTrue(result)
        self.parent.refresh_from_db()
        self.assertIsNone(self.parent.user_id)
        user = User.objects.get(email="bob@example.com")
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.organization
            ).exists()
        )

        request = RequestFactory().get("/accounts/login/")
        _record_authentication(request, user, "code", email="bob@example.com")
        AccountAdapter().pre_login(
            request,
            user,
            email_verification="mandatory",
            signal_kwargs=None,
            email="bob@example.com",
            signup=False,
            redirect_url=None,
        )
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.user_id, user.id)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.organization, role="Parent", is_active=True
            ).exists()
        )

    def test_mentor_profile_is_linked_only_after_code_authentication(self):
        mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Casey",
            last_name="Mentor",
            personal_email="casey@example.com",
            is_mentor=True,
            mentor_active=True,
            login_enabled=True,
        )
        self.assertTrue(_find_or_provision_user_for_email("casey@example.com"))
        user = User.objects.get(email="casey@example.com")
        self.assertIsNone(mentor.user_id)
        self.assertFalse(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.organization
            ).exists()
        )

        request = RequestFactory().get("/accounts/login/")
        _record_authentication(request, user, "code", email="casey@example.com")
        AccountAdapter().pre_login(
            request,
            user,
            email_verification="mandatory",
            signal_kwargs=None,
            email="casey@example.com",
            signup=False,
            redirect_url=None,
        )

        mentor.refresh_from_db()
        self.assertEqual(mentor.user_id, user.id)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user, organization=self.organization, role="Mentor", is_active=True
            ).exists()
        )
