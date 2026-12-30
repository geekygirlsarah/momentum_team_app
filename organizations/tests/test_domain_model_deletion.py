from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationDomainRecovery,
    OrganizationSettings,
)


class OrganizationDomainDeletionTests(TestCase):
    def test_domain_reservations_protect_organizations_in_every_state(self):
        operator = User.objects.create_user(username="domain-operator")
        for status, _ in OrganizationDomain.STATUS_CHOICES:
            with self.subTest(status=status):
                organization = Organization.objects.create(
                    name=f"Team {status}",
                    slug=status,
                )
                fields = {
                    "organization": organization,
                    "hostname": f"{status.replace('_', '-')}.example.org",
                    "status": status,
                }
                if status in (
                    OrganizationDomain.STATUS_DNS_VERIFIED,
                    OrganizationDomain.STATUS_ACTIVE,
                ):
                    fields["dns_verified_at"] = timezone.now()
                if status == OrganizationDomain.STATUS_ACTIVE:
                    fields.update(activated_at=timezone.now(), activated_by=operator)
                domain = OrganizationDomain.objects.create(**fields)

                with self.assertRaises(ProtectedError) as error:
                    organization.delete()

                self.assertIn(domain, error.exception.protected_objects)
                self.assertTrue(
                    Organization.objects.filter(pk=organization.pk).exists()
                )
                self.assertTrue(
                    OrganizationDomain.objects.filter(pk=domain.pk).exists()
                )

    def test_recovery_history_protects_original_owner_new_owner_and_domain(self):
        original = Organization.objects.create(
            name="Original Team", slug="original-team"
        )
        new_owner = Organization.objects.create(name="New Team", slug="new-team")
        domain = OrganizationDomain.objects.create(
            organization=new_owner, hostname="recovered.example.org"
        )
        recovery = OrganizationDomainRecovery.objects.create(
            organization=new_owner,
            original_organization=original,
            domain=domain,
            hostname=domain.hostname,
            original_token_digest="a" * 64,
            status=OrganizationDomainRecovery.STATUS_APPROVED,
        )

        for record in (original, new_owner, domain):
            with self.subTest(record=record):
                with self.assertRaises(ProtectedError) as error:
                    record.delete()
                self.assertIn(recovery, error.exception.protected_objects)

        recovery.refresh_from_db()
        self.assertEqual(recovery.original_organization, original)
        self.assertEqual(recovery.organization, new_owner)
        self.assertEqual(recovery.domain, domain)


class SinglePortalAddressMigrationTests(TransactionTestCase):
    def test_removing_alias_preserves_team_id_settings_and_related_records(self):
        def restore_schema():
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        self.addCleanup(restore_schema)
        executor = MigrationExecutor(connection)
        before = [("organizations", "0028_organizationemaildomain")]
        executor.migrate(before)
        old_apps = executor.loader.project_state(before).apps
        OldOrganization = old_apps.get_model("organizations", "Organization")
        OldSettings = old_apps.get_model("organizations", "OrganizationSettings")
        OldDomain = old_apps.get_model("organizations", "OrganizationDomain")
        team_ids = []
        for slug, alias in (
            ("gos", "gos"),
            ("blank-alias", ""),
            ("null-alias", None),
            ("single-address", "retired-alias"),
        ):
            team, _ = OldOrganization.objects.update_or_create(
                slug=slug,
                defaults={
                    "name": f"Team {slug}",
                    "subdomain": alias,
                    "settings": {"contact_email": "support@example.test"},
                },
            )
            OldSettings.objects.update_or_create(
                organization=team, defaults={"data": {"portal_title": f"{slug} Portal"}}
            )
            OldDomain.objects.create(organization=team, hostname=f"{slug}.example.test")
            team_ids.append((team.pk, slug))

        restore_schema()

        for team_id, slug in team_ids:
            with self.subTest(slug=slug):
                team = Organization.objects.get(pk=team_id)
                self.assertEqual(team.slug, slug)
                self.assertEqual(
                    team.get_setting("contact_email"), "support@example.test"
                )
                self.assertEqual(
                    OrganizationSettings.objects.get(organization=team).data,
                    {"portal_title": f"{slug} Portal"},
                )
                self.assertTrue(
                    OrganizationDomain.objects.filter(
                        organization=team, hostname=f"{slug}.example.test"
                    ).exists()
                )
        self.assertNotIn(
            "subdomain", {field.name for field in Organization._meta.get_fields()}
        )
