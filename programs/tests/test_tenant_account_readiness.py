from io import StringIO

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from organizations.utils import update_organization_settings
from programs.models import Adult, Student

User = get_user_model()


class TenantAccountReadinessTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Alpha", subdomain="readiness-alpha"
        )
        self.beta = Organization.objects.create(name="Beta", subdomain="readiness-beta")

    def run_report(self):
        output = StringIO()
        call_command("report_tenant_account_readiness", stdout=output)
        return output.getvalue()

    def test_active_members_without_login_address_are_blockers(self):
        missing = User.objects.create_user(username="missing-login")
        UserOrganizationMembership.objects.create(user=missing, organization=self.alpha)
        owned = User.objects.create_user(username="owned-login")
        UserOrganizationMembership.objects.create(user=owned, organization=self.alpha)
        AccountOwnership.objects.create(
            user=owned,
            organization=self.alpha,
            login_email="owned@example.test",
            login_email_key="owned@example.test",
        )
        inactive_membership = User.objects.create_user(username="left-team")
        UserOrganizationMembership.objects.create(
            user=inactive_membership, organization=self.alpha, is_active=False
        )
        inactive_user = User.objects.create_user(username="disabled", is_active=False)
        UserOrganizationMembership.objects.create(
            user=inactive_user, organization=self.alpha
        )
        admin = User.objects.create_superuser(username="admin-member")
        UserOrganizationMembership.objects.create(user=admin, organization=self.alpha)

        output = self.run_report()
        self.assertIn(
            f"NO_LOGIN_ADDRESS user={missing.pk} organizations={self.alpha.pk}", output
        )
        self.assertEqual(output.count("NO_LOGIN_ADDRESS"), 1)
        self.assertIn("== Fix before the switch-over (1) ==", output)
        self.assertIn("- Team member without a login address: 1", output)
        self.assertIn("How to fix: Run backfill_account_ownership", output)

    def test_members_whose_emails_break_role_policy_are_flagged(self):
        update_organization_settings(
            self.alpha,
            {
                "org_account_enabled": True,
                "org_email_domain": "school.example",
                "force_mentor_org_email": True,
            },
        )
        mentor_parent = User.objects.create_user(username="mentor-parent")
        for role in ("Mentor", "Parent"):
            UserOrganizationMembership.objects.create(
                user=mentor_parent, organization=self.alpha, role=role
            )
        EmailAddress.objects.create(
            user=mentor_parent, email="mp@example.test", verified=True, primary=True
        )
        school = User.objects.create_user(username="school-mentor")
        UserOrganizationMembership.objects.create(
            user=school, organization=self.alpha, role="Mentor"
        )
        EmailAddress.objects.create(
            user=school, email="sm@school.example", verified=True, primary=True
        )
        parent = User.objects.create_user(username="owned-parent")
        UserOrganizationMembership.objects.create(
            user=parent, organization=self.alpha, role="Parent"
        )
        owner = AccountOwnership.objects.create(
            user=parent,
            organization=self.alpha,
            login_email="p@example.test",
            login_email_key="p@example.test",
        )

        output = self.run_report()
        self.assertIn(
            f"NO_ALLOWED_LOGIN_ADDRESS user={mentor_parent.pk} "
            f"organizations={self.alpha.pk}",
            output,
        )
        self.assertNotIn(f"NO_LOGIN_ADDRESS user={mentor_parent.pk}", output)
        self.assertIn(f"NO_LOGIN_ADDRESS user={school.pk}", output)
        self.assertNotIn("STAGED_OWNER_LOGIN_NOT_ALLOWED", output)

        self.alpha.set_setting("force_parent_org_email", True)
        output = self.run_report()
        self.assertIn(
            f"STAGED_OWNER_LOGIN_NOT_ALLOWED ownership={owner.pk} user={parent.pk} "
            f"organization={self.alpha.pk}",
            output,
        )
        self.assertNotIn("p@example.test", output)

    def test_summary_only_omits_per_id_lines(self):
        unassigned = User.objects.create_user(username="summary-only")
        output = StringIO()
        call_command("report_tenant_account_readiness", "--summary-only", stdout=output)
        self.assertNotIn(f"user={unassigned.pk}", output.getvalue())
        self.assertIn("- Account with no organization: 1", output.getvalue())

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

    def test_reports_multiple_complete_local_profiles_without_changing_records(self):
        user = User.objects.create_user(
            username="ambiguous", email="login@example.test"
        )
        adult = Adult.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Adult",
            last_name="Private",
            personal_email="adult@example.test",
        )
        student = Student.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Student",
            last_name="Private",
            personal_email="student@example.test",
        )
        User.objects.filter(pk=user.pk).update(is_active=False)
        UserOrganizationMembership.objects.filter(user=user).update(is_active=False)
        before_adult = list(
            Adult.all_objects.filter(pk=adult.pk).values(
                "user_id", "organization_id", "personal_email", "profile_revision"
            )
        )
        before_student = list(
            Student.all_objects.filter(pk=student.pk).values(
                "user_id", "organization_id", "personal_email", "profile_revision"
            )
        )
        with CaptureQueriesContext(connection) as queries:
            output = self.run_report()
        finding = (
            f"AMBIGUOUS_LOCAL_PROFILES user={user.pk} organization={self.alpha.pk} "
            f"adult={adult.pk} student={student.pk}"
        )
        self.assertEqual(output.count(finding), 1)
        self.assertNotIn("example.test", output)
        self.assertNotIn("Private", output)
        self.assertTrue(queries)
        self.assertTrue(
            all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries)
        )
        self.assertEqual(
            before_adult,
            list(
                Adult.all_objects.filter(pk=adult.pk).values(
                    "user_id", "organization_id", "personal_email", "profile_revision"
                )
            ),
        )
        self.assertEqual(
            before_student,
            list(
                Student.all_objects.filter(pk=student.pk).values(
                    "user_id", "organization_id", "personal_email", "profile_revision"
                )
            ),
        )

    def test_foreign_and_unlinked_incomplete_profiles_are_not_local_ambiguity(self):
        user = User.objects.create_user(username="cross-tenant")
        Adult.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Local",
            last_name="Adult",
        )
        Student.objects.create(
            organization=self.beta,
            user=user,
            legal_first_name="Foreign",
            last_name="Student",
        )
        Student.all_objects.create(
            organization=self.alpha,
            legal_first_name="Incomplete",
            last_name="Student",
            is_incomplete_application_profile=True,
        )
        output = self.run_report()
        self.assertIn(f"MULTI_ORGANIZATION user={user.pk}", output)
        self.assertNotIn(f"AMBIGUOUS_LOCAL_PROFILES user={user.pk}", output)

    def test_historical_alumni_pair_is_distinguished_from_ambiguous_pairs(self):
        user = User.objects.create_user(username="alumni")
        student = Student.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Historical",
            last_name="Student",
            graduated=True,
        )
        adult = Adult.objects.create(
            organization=self.alpha,
            user=user,
            legal_first_name="Current",
            last_name="Adult",
            is_alumni=True,
        )
        output = self.run_report()
        self.assertIn(
            f"ALUMNI_LOCAL_PROFILES user={user.pk} organization={self.alpha.pk} "
            f"adult={adult.pk} student={student.pk}",
            output,
        )
        self.assertNotIn(f"AMBIGUOUS_LOCAL_PROFILES user={user.pk}", output)

    def test_reports_invalid_staged_addresses_without_disclosing_them(self):
        user = User.objects.create_user(username="legacy-staged")
        owner = AccountOwnership.objects.create(
            user=user,
            organization=self.alpha,
            login_email="legacy@example.test",
            login_email_key="different@example.test",
        )
        address = ScopedLoginAddress.objects.create(
            ownership=owner,
            organization=self.alpha,
            kind="personal",
            email="not-an-address",
            email_key="reserved@example.test",
        )
        replacement = ScopedLoginAddress.objects.create(
            ownership=owner,
            organization=self.alpha,
            kind="personal",
            is_replacement=True,
            email=" replacement@example.test ",
            email_key="replacement@example.test",
        )
        valid = ScopedLoginAddress.objects.create(
            ownership=owner,
            organization=self.alpha,
            kind="organization",
            email="Valid@Example.test",
            email_key="valid@example.test",
        )
        valid_user = User.objects.create_user(username="valid-legacy")
        valid_owner = AccountOwnership.objects.create(
            user=valid_user,
            organization=None,
            login_email="Person@Example.test",
            login_email_key="person@example.test",
        )
        empty_user = User.objects.create_user(username="empty-legacy")
        empty_owner = AccountOwnership.objects.create(
            user=empty_user, organization=None
        )
        invalid_user = User.objects.create_user(
            username="invalid-legacy", is_active=False
        )
        invalid_owner = AccountOwnership.objects.create(
            user=invalid_user,
            organization=None,
            login_email="invalid-address",
            login_email_key="invalid-address",
        )
        before = list(
            ScopedLoginAddress.objects.order_by("pk").values_list(
                "pk", "email", "email_key", "organization_id"
            )
        )
        with CaptureQueriesContext(connection) as queries:
            output = self.run_report()
        self.assertIn(
            f"STAGED_LEGACY_LOGIN_INVALID ownership={owner.pk} organization={self.alpha.pk}",
            output,
        )
        self.assertIn(
            f"STAGED_LEGACY_LOGIN_INVALID ownership={invalid_owner.pk} organization=platform",
            output,
        )
        for item in (valid_owner, empty_owner):
            self.assertNotIn(
                f"STAGED_LEGACY_LOGIN_INVALID ownership={item.pk} ", output
            )
        for item in (address, replacement):
            self.assertIn(
                f"STAGED_RESERVED_LOGIN_INVALID address={item.pk} "
                f"ownership={owner.pk} organization={self.alpha.pk}",
                output,
            )
        self.assertNotIn(f"STAGED_RESERVED_LOGIN_INVALID address={valid.pk} ", output)
        self.assertNotIn("example.test", output)
        self.assertNotIn("not-an-address", output)
        self.assertTrue(
            all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries)
        )
        self.assertEqual(
            before,
            list(
                ScopedLoginAddress.objects.order_by("pk").values_list(
                    "pk", "email", "email_key", "organization_id"
                )
            ),
        )

    def test_staged_identity_checks_do_not_query_per_record(self):
        def add_address(index):
            user = User.objects.create_user(username=f"query-{index}")
            owner = AccountOwnership.objects.create(user=user, organization=self.alpha)
            UserOrganizationMembership.objects.create(
                user=user, organization=self.alpha, role="Mentor"
            )
            Adult.objects.create(
                user=user,
                organization=self.alpha,
                legal_first_name="Query",
                last_name="Person",
            )
            ScopedLoginAddress.objects.create(
                ownership=owner,
                organization=self.alpha,
                kind="personal",
                email=f"query-{index}@example.test",
                email_key=f"query-{index}@example.test",
            )

        add_address(0)
        with CaptureQueriesContext(connection) as initial:
            self.run_report()
        for index in range(1, 10):
            add_address(index)
        with CaptureQueriesContext(connection) as expanded:
            self.run_report()
        self.assertEqual(len(initial), len(expanded))

    def test_reports_staged_ownership_conflicts_without_changing_records(self):
        foreign_member = User.objects.create_user(
            username="foreign-member", email="private@example.test", is_active=False
        )
        foreign_owner = AccountOwnership.objects.create(
            user=foreign_member, organization=self.alpha
        )
        UserOrganizationMembership.objects.create(
            user=foreign_member,
            organization=self.beta,
            role="Mentor",
            is_active=False,
        )
        foreign_profile_user = User.objects.create_user(username="foreign-profile")
        profile_owner = AccountOwnership.objects.create(
            user=foreign_profile_user, organization=self.alpha
        )
        Adult.objects.create(
            user=foreign_profile_user,
            organization=self.beta,
            legal_first_name="Private",
            last_name="Person",
        )
        foreign_student_user = User.objects.create_user(username="foreign-student")
        student_owner = AccountOwnership.objects.create(
            user=foreign_student_user, organization=self.alpha
        )
        Student.all_objects.create(
            user=foreign_student_user,
            organization=self.beta,
            legal_first_name="Private",
            last_name="Student",
        )
        platform_user = User.objects.create_superuser(username="platform-owned")
        platform_owner = AccountOwnership.objects.create(user=platform_user)
        UserOrganizationMembership.objects.create(
            user=platform_user, organization=self.beta, role="Mentor"
        )
        before = list(
            AccountOwnership.objects.order_by("pk").values_list(
                "pk", "user_id", "organization_id"
            )
        )

        with CaptureQueriesContext(connection) as queries:
            output = self.run_report()

        for owner in (foreign_owner, profile_owner, student_owner, platform_owner):
            scope = owner.organization_id or "platform"
            self.assertIn(
                f"STAGED_OWNER_ASSOCIATION_MISMATCH ownership={owner.pk} "
                f"user={owner.user_id} organization={scope} "
                f"associated_organization={self.beta.pk}",
                output,
            )
        for owner in (foreign_owner, profile_owner, student_owner):
            self.assertIn(
                f"STAGED_OWNER_MISSING_MEMBERSHIP ownership={owner.pk} "
                f"user={owner.user_id} organization={self.alpha.pk}",
                output,
            )
        self.assertNotIn(
            f"STAGED_OWNER_MISSING_MEMBERSHIP ownership={platform_owner.pk} ", output
        )
        self.assertNotIn("private@example.test", output)
        self.assertNotIn("Private", output)
        self.assertTrue(
            all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries)
        )
        self.assertEqual(
            before,
            list(
                AccountOwnership.objects.order_by("pk").values_list(
                    "pk", "user_id", "organization_id"
                )
            ),
        )

    def test_foreign_profile_and_membership_are_reported_once_per_organization(self):
        user = User.objects.create_user(username="multiple-associations")
        owner = AccountOwnership.objects.create(user=user, organization=self.alpha)
        UserOrganizationMembership.objects.create(
            user=user, organization=self.alpha, role="Mentor"
        )
        UserOrganizationMembership.objects.create(
            user=user, organization=self.beta, role="Mentor", is_active=False
        )
        Adult.objects.create(
            user=user,
            organization=self.beta,
            legal_first_name="Foreign",
            last_name="Person",
        )

        output = self.run_report()

        self.assertEqual(
            output.count(
                f"STAGED_OWNER_ASSOCIATION_MISMATCH ownership={owner.pk} "
                f"user={user.pk} organization={self.alpha.pk} "
                f"associated_organization={self.beta.pk}"
            ),
            1,
        )
        self.assertNotIn(
            f"STAGED_OWNER_MISSING_MEMBERSHIP ownership={owner.pk}", output
        )

    def test_reports_wrong_staged_owner_roles_but_accepts_consistent_scopes(self):
        tenant_admin = User.objects.create_superuser(username="tenant-superuser")
        tenant_admin_owner = AccountOwnership.objects.create(
            user=tenant_admin, organization=self.alpha
        )
        UserOrganizationMembership.objects.create(
            user=tenant_admin, organization=self.alpha, role="LeadMentor"
        )
        platform_member = User.objects.create_user(username="platform-nonadmin")
        platform_member_owner = AccountOwnership.objects.create(user=platform_member)
        local_user = User.objects.create_user(username="valid-local")
        local_owner = AccountOwnership.objects.create(
            user=local_user, organization=self.alpha
        )
        UserOrganizationMembership.objects.create(
            user=local_user,
            organization=self.alpha,
            role="Mentor",
            is_active=False,
        )
        platform_admin = User.objects.create_superuser(username="valid-platform")
        platform_owner = AccountOwnership.objects.create(user=platform_admin)

        output = self.run_report()

        for owner in (tenant_admin_owner, platform_member_owner):
            scope = owner.organization_id or "platform"
            self.assertIn(
                f"STAGED_OWNER_ROLE_MISMATCH ownership={owner.pk} "
                f"user={owner.user_id} organization={scope}",
                output,
            )
        for owner in (local_owner, platform_owner):
            for finding in (
                "STAGED_OWNER_ROLE_MISMATCH",
                "STAGED_OWNER_MISSING_MEMBERSHIP",
                "STAGED_OWNER_ASSOCIATION_MISMATCH",
            ):
                self.assertNotIn(f"{finding} ownership={owner.pk} ", output)

    def test_reports_reserved_scope_mismatches_including_platform(self):
        for index, (owner_org, address_org) in enumerate(
            (
                (self.alpha, self.beta),
                (self.alpha, None),
                (None, self.alpha),
                (self.alpha, self.alpha),
                (None, None),
            )
        ):
            user = User.objects.create_user(username=f"scope-{index}", is_active=False)
            owner = AccountOwnership.objects.create(user=user, organization=owner_org)
            address = ScopedLoginAddress.objects.create(
                ownership=owner,
                organization=address_org,
                kind="personal",
                email=f"scope-{index}@example.test",
                email_key=f"scope-{index}@example.test",
            )
            with self.subTest(owner_org=owner_org, address_org=address_org):
                output = self.run_report()
                address_scope = address_org.pk if address_org else "platform"
                owner_scope = owner_org.pk if owner_org else "platform"
                finding = (
                    f"STAGED_RESERVED_SCOPE_MISMATCH address={address.pk} "
                    f"ownership={owner.pk} address_organization={address_scope} "
                    f"owner_organization={owner_scope}"
                )
                if owner_org != address_org:
                    self.assertIn(finding, output)
                else:
                    self.assertNotIn(
                        f"STAGED_RESERVED_SCOPE_MISMATCH address={address.pk} ", output
                    )
                self.assertNotIn("example.test", output)
