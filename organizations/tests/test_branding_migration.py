from importlib import import_module
from types import SimpleNamespace

from django.db import connection, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class SharedBrandingMigrationTests(TransactionTestCase):
    def test_existing_branding_wins_and_legacy_values_only_fill_missing_fields(self):
        def restore_schema():
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        self.addCleanup(restore_schema)
        executor = MigrationExecutor(connection)
        before = [("organizations", "0030_rename_organization_slug_subdomain")]
        executor.migrate(before)
        old_apps = executor.loader.project_state(before).apps
        Organization = old_apps.get_model("organizations", "Organization")
        Settings = old_apps.get_model("organizations", "OrganizationSettings")
        existing = Organization.objects.create(
            name="Old Name",
            subdomain="existing-branding",
            settings={
                "portal_title": "Old Portal",
                "theme_color": "#111111",
                "contact_email": "old@example.test",
                "phone": "555-0100",
                "footer_tagline": "Old footer",
                "unrelated": "keep",
            },
        )
        Settings.objects.create(
            organization=existing,
            data={
                "email_settings": {
                    "organization_name": "Current Name",
                    "primary_color": "#abcdef",
                    "contact_email": "current@example.test",
                    "footer_text": "",
                    "reply_to_email": "reply@example.test",
                    "sender_accounts": [{"key": "lead", "email": "lead@example.test"}],
                },
                "payment_settings": {"instructions": "Preserve payments"},
                "theme_color": "#222222",
            },
        )
        legacy = Organization.objects.create(
            name="Legacy Name",
            subdomain="legacy-branding",
            settings={"contact_email": "legacy@example.test", "theme_color": "#123456"},
        )
        Settings.objects.create(
            organization=legacy,
            data={
                "portal_title": "Legacy Portal",
                "phone": "555-0200",
                "footer_tagline": "Legacy footer",
                "email_settings": {"primary_color": None},
            },
        )
        empty = Organization.objects.create(
            name="Empty Team", subdomain="empty-branding"
        )

        MigrationExecutor(connection).migrate(
            [("organizations", "0031_consolidate_organization_branding")]
        )

        existing.refresh_from_db()
        legacy.refresh_from_db()
        empty.refresh_from_db()
        current = Settings.objects.get(organization_id=existing.pk).data
        self.assertEqual(existing.name, "Current Name")
        self.assertEqual(existing.subdomain, "existing-branding")
        self.assertEqual(existing.settings, {"unrelated": "keep"})
        self.assertNotIn("theme_color", current)
        self.assertNotIn("organization_name", current["email_settings"])
        self.assertEqual(current["email_settings"]["primary_color"], "#abcdef")
        self.assertEqual(
            current["email_settings"]["contact_email"], "current@example.test"
        )
        self.assertEqual(current["email_settings"]["footer_text"], "")
        self.assertEqual(current["email_settings"]["phone"], "555-0100")
        self.assertEqual(
            current["email_settings"]["sender_accounts"],
            [{"key": "lead", "email": "lead@example.test"}],
        )
        self.assertEqual(
            current["payment_settings"], {"instructions": "Preserve payments"}
        )
        migrated = Settings.objects.get(organization_id=legacy.pk).data
        self.assertEqual(legacy.name, "Legacy Portal")
        self.assertEqual(legacy.settings, {})
        self.assertEqual(
            migrated["email_settings"],
            {
                "primary_color": "#123456",
                "contact_email": "legacy@example.test",
                "phone": "555-0200",
                "footer_text": "Legacy footer",
            },
        )
        self.assertEqual(empty.name, "Empty Team")
        self.assertEqual(
            Settings.objects.get(organization_id=empty.pk).data, {"email_settings": {}}
        )
        migration = import_module(
            "organizations.migrations.0031_consolidate_organization_branding"
        )
        migration.consolidate_branding(old_apps, SimpleNamespace(connection=connection))
        self.assertEqual(
            Settings.objects.get(organization_id=existing.pk).data, current
        )

        updated = {
            **current,
            "email_settings": {**current["email_settings"], "primary_color": "#fedcba"},
        }
        Settings.objects.filter(organization_id=existing.pk).update(data=updated)
        MigrationExecutor(connection).migrate(before)
        self.assertEqual(
            Settings.objects.get(organization_id=existing.pk).data, updated
        )


class SharedBrandingReconciliationTests(TransactionTestCase):
    def setUp(self):
        def restore_schema():
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        self.addCleanup(restore_schema)
        MigrationExecutor(connection).migrate(
            [("organizations", "0030_rename_organization_slug_subdomain")]
        )
        self.apps = (
            MigrationExecutor(connection)
            .loader.project_state(
                [("organizations", "0030_rename_organization_slug_subdomain")]
            )
            .apps
        )
        self.Organization = self.apps.get_model("organizations", "Organization")
        self.Settings = self.apps.get_model("organizations", "OrganizationSettings")
        self.migration = import_module(
            "organizations.migrations.0031_consolidate_organization_branding"
        )

    def migrate_branding(self):
        self.migration.consolidate_branding(
            self.apps, SimpleNamespace(connection=connection)
        )

    def test_null_json_and_null_email_settings_preserve_organization_identity(self):
        for value in (None, {"email_settings": None}):
            with self.subTest(value=value):
                team = self.Organization.objects.create(
                    name="Null Settings Team",
                    subdomain=f"null-branding-{self.Organization.objects.count()}",
                    is_active=False,
                )
                self.Organization.objects.filter(pk=team.pk).update(
                    settings=models.Value(None, output_field=models.JSONField())
                )
                config = self.Settings.objects.create(organization=team)
                self.Settings.objects.filter(pk=config.pk).update(
                    data=models.Value(value, output_field=models.JSONField())
                )
                self.migrate_branding()
                team.refresh_from_db()
                config.refresh_from_db()
                self.assertEqual(team.name, "Null Settings Team")
                self.assertFalse(team.is_active)
                self.assertEqual(team.settings, {})
                self.assertEqual(config.data, {"email_settings": {}})

    def test_malformed_settings_fail_explicitly_without_partially_reconciling_data(
        self,
    ):
        for data in (
            [],
            {"email_settings": []},
            {"email_settings": {"organization_name": ["invalid"]}},
        ):
            with self.subTest(data=data):
                team = self.Organization.objects.create(
                    name="Malformed Settings",
                    subdomain=f"malformed-branding-{self.Organization.objects.count()}",
                    settings={"contact_email": "keep@example.test"},
                )
                config = self.Settings.objects.create(organization=team, data=data)
                with self.assertRaisesRegex(
                    RuntimeError, f"Organization {team.pk} has"
                ):
                    with transaction.atomic():
                        self.migrate_branding()
                team.refresh_from_db()
                config.refresh_from_db()
                self.assertEqual(team.settings, {"contact_email": "keep@example.test"})
                self.assertEqual(config.data, data)
                self.Settings.objects.filter(pk=config.pk).update(data={})
