from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext


class LoginClaimMigrationTests(TransactionTestCase):
    before = ("organizations", "0020_loginidentityclaim")
    after = ("organizations", "0021_backfill_login_identity_claims")

    def setUp(self):
        executor = MigrationExecutor(connection)
        executor.migrate([self.before])
        self.before_apps = executor.loader.project_state([self.before]).apps
        self.after_apps = executor.loader.project_state([self.after]).apps
        self.Organization = self.before_apps.get_model("organizations", "Organization")
        self.AccountOwnership = self.before_apps.get_model(
            "organizations", "AccountOwnership"
        )
        self.ScopedLoginAddress = self.before_apps.get_model(
            "organizations", "ScopedLoginAddress"
        )
        self.OrganizationLoginIdentityClaim = self.after_apps.get_model(
            "organizations", "OrganizationLoginIdentityClaim"
        )
        self.PlatformLoginIdentityClaim = self.after_apps.get_model(
            "organizations", "PlatformLoginIdentityClaim"
        )
        self.user_ids = []
        self.addCleanup(self.restore_schema)

    def restore_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate([self.before])
        user_label = get_user_model()._meta.label.split(".")
        historical_user = self.before_apps.get_model(*user_label)
        historical_user.objects.filter(pk__in=self.user_ids).delete()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def owner(self, username, organization, email=None):
        user = get_user_model().objects.create_user(username=username)
        self.user_ids.append(user.pk)
        return self.AccountOwnership.objects.create(
            user_id=user.pk,
            organization=organization,
            login_email=email,
            login_email_key=email,
        )

    def test_backfills_all_scopes_and_preserves_source_data(self):
        organization = self.Organization.objects.create(
            name="Alpha", slug="claim-migrate"
        )
        legacy = self.owner("legacy-migrate", organization, "shared@example.test")
        other = self.owner("reserved-migrate", None)
        address = self.ScopedLoginAddress.objects.create(
            ownership=other,
            organization=None,
            kind="personal",
            email="shared@example.test",
            email_key="shared@example.test",
        )
        MigrationExecutor(connection).migrate([self.after])
        legacy.refresh_from_db()
        address.refresh_from_db()
        self.assertEqual(legacy.login_email, "shared@example.test")
        self.assertEqual(address.email, "shared@example.test")
        self.assertIsNone(address.verified_at)
        self.assertTrue(
            self.OrganizationLoginIdentityClaim.objects.filter(
                source="legacy",
                source_id=legacy.pk,
                organization_id=organization.pk,
                email_key="shared@example.test",
            ).exists()
        )
        self.assertTrue(
            self.PlatformLoginIdentityClaim.objects.filter(
                source="reserved", source_id=address.pk, email_key="shared@example.test"
            ).exists()
        )
        self.assertIsNotNone(legacy.organization_claim_id)
        self.assertIsNotNone(address.platform_claim_id)

    def assert_collision_refuses_migration(self, organization):
        legacy = self.owner("collision-migrate", organization, "private@example.test")
        address = self.ScopedLoginAddress.objects.create(
            ownership=legacy,
            organization=organization,
            kind="personal",
            email="private@example.test",
            email_key="private@example.test",
        )
        with self.assertRaises(RuntimeError) as error:
            MigrationExecutor(connection).migrate([self.after])
        self.assertIn(f"ownership={legacy.pk}", str(error.exception))
        self.assertIn(f"address={address.pk}", str(error.exception))
        self.assertNotIn("private@example.test", str(error.exception))
        legacy.refresh_from_db()
        address.refresh_from_db()
        self.assertEqual(legacy.login_email, "private@example.test")
        self.assertEqual(address.email, "private@example.test")
        self.assertIsNone(legacy.organization_claim_id)
        self.assertIsNone(legacy.platform_claim_id)
        self.assertIsNone(address.organization_claim_id)
        self.assertIsNone(address.platform_claim_id)
        self.assertEqual(self.OrganizationLoginIdentityClaim.objects.count(), 0)
        self.assertEqual(self.PlatformLoginIdentityClaim.objects.count(), 0)

        address.email = "different@example.test"
        address.email_key = "different@example.test"
        address.save(update_fields=["email", "email_key"])
        MigrationExecutor(connection).migrate([self.after])
        total = (
            self.OrganizationLoginIdentityClaim.objects.count()
            + self.PlatformLoginIdentityClaim.objects.count()
        )
        self.assertEqual(total, 2)

    def test_tenant_collision_aborts_without_changing_sources(self):
        organization = self.Organization.objects.create(
            name="Alpha", slug="claim-conflict"
        )
        self.assert_collision_refuses_migration(organization)

    def test_platform_collision_aborts_without_changing_sources(self):
        self.assert_collision_refuses_migration(None)

    def test_inactive_other_owner_pending_collision_aborts(self):
        organization = self.Organization.objects.create(
            name="Alpha", slug="claim-pending"
        )
        legacy = self.owner("pending-legacy", organization, "private@example.test")
        legacy.user.is_active = False
        legacy.user.save(update_fields=["is_active"])
        other = self.owner("pending-reserved", organization)
        self.ScopedLoginAddress.objects.create(
            ownership=other,
            organization=organization,
            kind="personal",
            email="old@example.test",
            email_key="old@example.test",
        )
        pending = self.ScopedLoginAddress.objects.create(
            ownership=other,
            organization=organization,
            kind="personal",
            email="private@example.test",
            email_key="private@example.test",
            is_replacement=True,
        )
        with self.assertRaises(RuntimeError) as error:
            MigrationExecutor(connection).migrate([self.after])
        self.assertIn(f"ownership={legacy.pk}", str(error.exception))
        self.assertIn(f"address={pending.pk}", str(error.exception))
        self.assertNotIn("private@example.test", str(error.exception))
        self.assertEqual(self.OrganizationLoginIdentityClaim.objects.count(), 0)
        self.assertEqual(self.PlatformLoginIdentityClaim.objects.count(), 0)
        pending.refresh_from_db()
        self.assertTrue(pending.is_replacement)

    def test_preflight_reports_only_same_scope_collisions_without_addresses(self):
        organization = self.Organization.objects.create(
            name="Alpha", slug="claim-report"
        )
        other_org = self.Organization.objects.create(
            name="Beta", slug="claim-report-beta"
        )
        legacy = self.owner("report-legacy", organization, "private@example.test")
        legacy.user.is_active = False
        legacy.user.save(update_fields=["is_active"])
        other = self.owner("report-reserved", organization)
        foreign = self.owner("report-foreign", other_org)
        address = self.ScopedLoginAddress.objects.create(
            ownership=other,
            organization=organization,
            kind="personal",
            email="private@example.test",
            email_key="private@example.test",
        )
        self.ScopedLoginAddress.objects.create(
            ownership=foreign,
            organization=other_org,
            kind="personal",
            email="private@example.test",
            email_key="private@example.test",
        )
        output = StringIO()
        with CaptureQueriesContext(connection) as queries:
            call_command("report_tenant_account_readiness", stdout=output)
        finding = (
            f"STAGED_LOGIN_IDENTITY_COLLISION ownership={legacy.pk} "
            f"address={address.pk} organization={organization.pk}"
        )
        self.assertEqual(output.getvalue().count(finding), 1)
        self.assertEqual(output.getvalue().count("STAGED_LOGIN_IDENTITY_COLLISION"), 1)
        self.assertNotIn("private@example.test", output.getvalue())
        self.assertTrue(
            all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries)
        )

    def test_preflight_reports_platform_collisions(self):
        legacy = self.owner("report-platform", None, "platform@example.test")
        address = self.ScopedLoginAddress.objects.create(
            ownership=legacy,
            organization=None,
            kind="personal",
            email="platform@example.test",
            email_key="platform@example.test",
        )
        output = StringIO()
        call_command("report_tenant_account_readiness", stdout=output)
        self.assertIn(
            f"STAGED_LOGIN_IDENTITY_COLLISION ownership={legacy.pk} "
            f"address={address.pk} organization=platform",
            output.getvalue(),
        )
        self.assertNotIn("platform@example.test", output.getvalue())

    def test_preflight_runs_before_claim_schema_is_installed(self):
        before_claims = ("organizations", "0019_reservedloginchallenge")
        executor = MigrationExecutor(connection)
        executor.migrate([before_claims])
        try:
            user = get_user_model().objects.create_user(username="preflight-before")
            self.user_ids.append(user.pk)
            historical_owner = executor.loader.project_state(
                [before_claims]
            ).apps.get_model("organizations", "AccountOwnership")
            owner = historical_owner.objects.create(
                user_id=user.pk,
                login_email="actual@example.test",
                login_email_key="different@example.test",
            )
            output = StringIO()
            call_command("report_tenant_account_readiness", stdout=output)
            self.assertIn(
                f"STAGED_LEGACY_LOGIN_INVALID ownership={owner.pk} organization=platform",
                output.getvalue(),
            )
            self.assertNotIn("example.test", output.getvalue())
        finally:
            MigrationExecutor(connection).migrate([self.before])

    def test_reverse_preserves_original_identities(self):
        organization = self.Organization.objects.create(
            name="Alpha", slug="claim-reverse"
        )
        legacy = self.owner("reverse-legacy", organization, "legacy@example.test")
        other = self.owner("reverse-reserved", organization)
        address = self.ScopedLoginAddress.objects.create(
            ownership=other,
            organization=organization,
            kind="personal",
            email="reserved@example.test",
            email_key="reserved@example.test",
        )
        MigrationExecutor(connection).migrate([self.after])
        MigrationExecutor(connection).migrate([self.before])
        legacy.refresh_from_db()
        address.refresh_from_db()
        self.assertEqual(legacy.login_email, "legacy@example.test")
        self.assertEqual(address.email, "reserved@example.test")
        self.assertIsNone(legacy.organization_claim_id)
        self.assertIsNone(address.organization_claim_id)
        self.assertFalse(self.OrganizationLoginIdentityClaim.objects.exists())
        self.assertFalse(self.PlatformLoginIdentityClaim.objects.exists())
