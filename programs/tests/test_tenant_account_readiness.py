from io import StringIO

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, Student

User = get_user_model()


class TenantAccountReadinessTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(name="Alpha", slug="readiness-alpha")
        self.beta = Organization.objects.create(name="Beta", slug="readiness-beta")

    def run_report(self):
        output = StringIO()
        call_command("report_tenant_account_readiness", stdout=output)
        return output.getvalue()

    def test_reports_cross_tenant_and_platform_accounts_without_modifying_them(self):
        shared = User.objects.create_user(
            username="shared", email="shared@example.test"
        )
        UserOrganizationMembership.objects.create(
            user=shared, organization=self.alpha, role="Mentor"
        )
        UserOrganizationMembership.objects.create(
            user=shared, organization=self.beta, role="Parent", is_active=False
        )
        admin = User.objects.create_superuser(
            username="platform", email="platform@example.test"
        )
        UserOrganizationMembership.objects.create(
            user=admin, organization=self.alpha, role="LeadMentor"
        )
        unassigned = User.objects.create_user(username="unassigned")

        before = list(
            UserOrganizationMembership.objects.order_by("pk").values_list(
                "pk", "user_id", "organization_id", "role", "is_active"
            )
        )
        output = self.run_report()
        self.assertIn(
            f"MULTI_ORGANIZATION user={shared.pk} organizations={self.alpha.pk},{self.beta.pk}",
            output,
        )
        self.assertIn(f"PLATFORM_AND_ORGANIZATION user={admin.pk}", output)
        self.assertIn(f"UNASSIGNED_USER user={unassigned.pk}", output)
        self.assertNotIn("shared@example.test", output)
        self.assertEqual(
            before,
            list(
                UserOrganizationMembership.objects.order_by("pk").values_list(
                    "pk", "user_id", "organization_id", "role", "is_active"
                )
            ),
        )

    def test_reports_profile_ownership_and_login_email_conflicts(self):
        user = User.objects.create_user(username="profile", email="old@example.test")
        student = Student.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Student",
            last_name="Example",
            personal_email="new@example.test",
        )
        UserOrganizationMembership.objects.filter(user=user).delete()
        unlinked = Adult.objects.create(
            organization=self.beta, legal_first_name="Adult", last_name="Example"
        )
        other = User.objects.create_user(username="other", email="other@example.test")
        EmailAddress.objects.create(
            user=other, email="OLD@example.test", verified=False
        )
        output = self.run_report()
        self.assertIn(
            f"PROFILE_WITHOUT_MEMBERSHIP type=student profile={student.pk} user={user.pk} organization={self.alpha.pk}",
            output,
        )
        self.assertIn(
            f"PROFILE_EMAIL_MISMATCH type=student profile={student.pk} user={user.pk} organization={self.alpha.pk}",
            output,
        )
        self.assertIn(
            f"UNLINKED_PROFILE type=adult profile={unlinked.pk} organization={self.beta.pk}",
            output,
        )
        self.assertIn(f"SHARED_LOGIN_ADDRESS users={user.pk},{other.pk}", output)
        self.assertNotIn("old@example.test", output.lower())
        self.assertNotIn("new@example.test", output.lower())

    def test_inactive_memberships_and_alternate_profile_email_are_accounted_for(self):
        user = User.objects.create_user(username="local", email="local@example.test")
        adult = Adult.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Local",
            last_name="Person",
            org_email="local@example.test",
            personal_email="different@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=self.alpha, role="Mentor", is_active=False
        )
        output = self.run_report()
        self.assertNotIn(f"UNASSIGNED_USER user={user.pk}", output)
        self.assertNotIn(
            f"PROFILE_WITHOUT_MEMBERSHIP type=adult profile={adult.pk}", output
        )
        self.assertNotIn(
            f"PROFILE_EMAIL_MISMATCH type=adult profile={adult.pk}", output
        )

    def test_multiple_email_alias_collisions_are_reported_only_once(self):
        first = User.objects.create_user(username="first", email="one@example.test")
        second = User.objects.create_user(username="second", email="one@example.test")
        EmailAddress.objects.create(user=first, email="two@example.test")
        EmailAddress.objects.create(user=second, email="two@example.test")

        output = self.run_report()
        self.assertEqual(
            output.count(f"SHARED_LOGIN_ADDRESS users={first.pk},{second.pk}"), 1
        )
