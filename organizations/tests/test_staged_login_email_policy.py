from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from organizations.login_email_policy import (
    login_email_policy_problem,
    organization_login_email_allowed,
)
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from organizations.tests.factories import create_organization
from organizations.utils import get_organization_setting


class StagedLoginEmailPolicyTests(TestCase):
    def setUp(self):
        self.organization = create_organization(
            name="School",
            subdomain="login-policy-school",
            settings={
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        self.other = Organization.objects.create(
            name="Other", subdomain="login-policy-other"
        )
        self.user = get_user_model().objects.create_user(username="policy-user")
        AccountOwnership.objects.create(user=self.user, organization=self.organization)
        self.membership = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Student"
        )

    def allowed(self, email):
        return organization_login_email_allowed(self.user, self.organization, email)

    def test_student_may_use_either_address_when_not_restricted(self):
        self.assertTrue(self.allowed("person@example.test"))
        self.assertTrue(self.allowed("person@school.example"))

    def test_any_active_mentor_role_requires_organization_email(self):
        mentor = UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Mentor"
        )
        self.assertFalse(self.allowed("person@example.test"))
        self.assertTrue(self.allowed("Person@school.example"))
        self.assertTrue(self.allowed("person@dept.school.example"))
        self.assertFalse(self.allowed("person@school.example.attacker.test"))
        mentor.is_active = False
        mentor.save(update_fields=["is_active"])
        self.assertTrue(self.allowed("person@example.test"))

    def test_lead_mentor_uses_mentor_requirement(self):
        self.membership.role = "LeadMentor"
        self.membership.save(update_fields=["role"])
        self.assertFalse(self.allowed("person@example.test"))
        self.assertTrue(self.allowed("person@school.example"))

    def test_foreign_roles_do_not_affect_local_policy(self):
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.other, role="Mentor"
        )
        self.assertTrue(self.allowed("person@example.test"))
        self.assertFalse(
            organization_login_email_allowed(
                self.user, self.other, "person@example.test"
            )
        )

    def test_inactive_accounts_memberships_and_organizations_fail_closed(self):
        for obj in (self.user, self.membership, self.organization):
            with self.subTest(model=obj.__class__.__name__):
                obj.is_active = False
                obj.save(update_fields=["is_active"])
                self.assertFalse(self.allowed("person@school.example"))
                obj.is_active = True
                obj.save(update_fields=["is_active"])

    def test_tenant_superuser_is_denied(self):
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        self.assertFalse(self.allowed("person@school.example"))

    def test_staff_role_does_not_override_another_roles_requirement(self):
        self.membership.role = "Staff"
        self.membership.save(update_fields=["role"])
        self.assertTrue(self.allowed("person@example.test"))
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.organization, role="Mentor"
        )
        self.assertFalse(self.allowed("person@example.test"))

    def test_invalid_inputs_and_missing_owner_do_not_allow(self):
        with self.assertRaises(ValidationError):
            self.allowed("not-an-address")
        other_user = get_user_model().objects.create_user(username="no-owner")
        UserOrganizationMembership.objects.create(
            user=other_user, organization=self.organization, role="Student"
        )
        self.assertFalse(
            organization_login_email_allowed(
                other_user, self.organization, "person@example.test"
            )
        )
        with self.assertRaises(ValueError):
            organization_login_email_allowed(self.user, None, "person@example.test")

    def test_required_org_email_fails_closed_when_configuration_is_incomplete(self):
        self.membership.role = "Mentor"
        self.membership.save(update_fields=["role"])
        for key, value in (("org_account_enabled", False), ("org_email_domain", "")):
            with self.subTest(key=key):
                original = get_organization_setting(self.organization, key)
                self.organization.set_setting(key, value)
                self.assertFalse(self.allowed("person@example.test"))
                self.assertFalse(self.allowed("person@school.example"))
                self.organization.set_setting(key, original)

    def test_each_role_uses_its_own_setting(self):
        for role, setting in (
            ("Student", "force_student_org_email"),
            ("Parent", "force_parent_org_email"),
            ("Alumni", "force_alumni_org_email"),
        ):
            with self.subTest(role=role):
                self.membership.role = role
                self.membership.save(update_fields=["role"])
                self.organization.set_setting(setting, True)
                self.assertFalse(self.allowed("person@example.test"))
                self.assertTrue(self.allowed("person@school.example"))
                self.organization.set_setting(setting, False)

    def test_policy_reads_current_settings_not_cached_organization(self):
        self.membership.role = "Mentor"
        self.membership.save(update_fields=["role"])
        stale = Organization.objects.get(pk=self.organization.pk)
        self.organization.set_setting("force_mentor_org_email", False)
        self.assertTrue(
            organization_login_email_allowed(self.user, stale, "person@example.test")
        )

    def test_policy_problem_names_strictest_role_and_domain_without_address(self):
        self.assertIsNone(
            login_email_policy_problem(
                self.organization, ["Mentor", "Parent"], "person@school.example"
            )
        )
        problem = login_email_policy_problem(
            self.organization, ["Mentor", "Parent"], "person@example.test"
        )
        self.assertIn("School requires Mentors to sign in", problem)
        self.assertIn("(@school.example)", problem)
        self.assertNotIn("Parents", problem)
        self.assertNotIn("person@example.test", problem)

    def test_policy_problem_covers_each_role_setting(self):
        self.organization.set_setting("force_mentor_org_email", False)
        for role, setting, label in (
            ("Student", "force_student_org_email", "Students"),
            ("Parent", "force_parent_org_email", "Parents"),
            ("Alumni", "force_alumni_org_email", "Alumni"),
        ):
            with self.subTest(role=role):
                self.organization.set_setting(setting, True)
                problem = login_email_policy_problem(
                    self.organization, [role], "person@example.test"
                )
                self.assertIn(f"requires {label} to sign in", problem)
                self.organization.set_setting(setting, False)

    def test_policy_problem_explains_unconfigured_organization_email(self):
        self.organization.set_setting("org_account_enabled", False)
        problem = login_email_policy_problem(
            self.organization, ["Mentor"], "person@school.example"
        )
        self.assertIn("organization email accounts are not set up", problem)

    def test_unknown_roles_are_denied(self):
        self.membership.role = "Unrecognized"
        self.membership.save(update_fields=["role"])
        with self.assertLogs("organizations.login_email_policy", level="WARNING"):
            self.assertFalse(self.allowed("person@school.example"))
