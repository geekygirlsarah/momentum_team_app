from django.db import connection, models
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class OrganizationSettingsRetirementMigrationTests(TransactionTestCase):
    before = [("organizations", "0031_consolidate_organization_branding")]
    after = [("organizations", "0032_retire_legacy_organization_settings")]

    def setUp(self):
        def restore_schema():
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        self.addCleanup(restore_schema)
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        self.old_apps = executor.loader.project_state(self.before).apps
        self.Organization = self.old_apps.get_model("organizations", "Organization")
        self.Settings = self.old_apps.get_model("organizations", "OrganizationSettings")

    def migrate_forward(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.after)
        return executor.loader.project_state(self.after).apps

    def test_retirement_preserves_effective_values_relationships_and_current_rollback_data(
        self,
    ):
        team = self.Organization.objects.create(
            name="Migration Team",
            subdomain="single-settings-migration",
            is_active=False,
            settings={
                "org_account_enabled": True,
                "force_mentor_org_email": True,
                "org_email_domain": "school.example.test",
                "time_zone": "Europe/London",
                "custom_domain": {"enabled": False, "domain": "old.example.test"},
                "champion_label": "Team Captain",
                "clearance_types": ["Custom clearance"],
                "custom_value": {"keep": True},
                "email_settings": {"primary_color": "#111111"},
            },
        )
        self.Settings.objects.create(
            organization=team,
            data={
                "org_account_enabled": False,
                "force_mentor_org_email": False,
                "org_email_domain": "stale.example.test",
                "time_zone": "America/Chicago",
                "email_settings": {
                    "primary_color": "#abcdef",
                    "contact_email": "team@example.test",
                },
                "payment_settings": {"instructions": "Pay by check"},
            },
        )
        domain = self.old_apps.get_model(
            "organizations", "OrganizationDomain"
        ).objects.create(organization=team, hostname="claimed.example.test")
        member = self.old_apps.get_model("auth", "User").objects.create(
            username="migration-member"
        )
        membership = self.old_apps.get_model(
            "organizations", "UserOrganizationMembership"
        ).objects.create(organization=team, user=member, role="LeadMentor")
        new_apps = self.migrate_forward()
        NewOrganization = new_apps.get_model("organizations", "Organization")
        NewSettings = new_apps.get_model("organizations", "OrganizationSettings")
        migrated_team = NewOrganization.objects.get(pk=team.pk)
        self.assertNotIn(
            "settings", {field.name for field in NewOrganization._meta.fields}
        )
        self.assertEqual(migrated_team.subdomain, team.subdomain)
        self.assertEqual(migrated_team.name, "Migration Team")
        self.assertFalse(migrated_team.is_active)
        config = NewSettings.objects.get(organization_id=team.pk)
        self.assertTrue(config.data["org_account_enabled"])
        self.assertTrue(config.data["force_mentor_org_email"])
        self.assertEqual(config.data["org_email_domain"], "school.example.test")
        self.assertEqual(config.data["time_zone"], "Europe/London")
        self.assertEqual(config.data["champion_label"], "Team Captain")
        self.assertEqual(config.data["clearance_types"], ["Custom clearance"])
        self.assertEqual(config.data["custom_value"], {"keep": True})
        self.assertEqual(
            config.data["custom_domain"],
            {"enabled": False, "domain": "old.example.test"},
        )
        self.assertEqual(
            config.data["email_settings"],
            {"primary_color": "#abcdef", "contact_email": "team@example.test"},
        )
        self.assertEqual(
            config.data["payment_settings"], {"instructions": "Pay by check"}
        )
        self.assertEqual(
            new_apps.get_model("organizations", "OrganizationDomain")
            .objects.get(pk=domain.pk)
            .organization_id,
            team.pk,
        )
        self.assertEqual(
            new_apps.get_model("organizations", "UserOrganizationMembership")
            .objects.get(pk=membership.pk)
            .organization_id,
            team.pk,
        )
        config.data["champion_label"] = "Updated Captain"
        config.save(update_fields=["data"])
        MigrationExecutor(connection).migrate(self.before)
        restored = self.Organization.objects.get(pk=team.pk)
        self.assertEqual(restored.settings, config.data)
        self.migrate_forward()
        self.assertEqual(NewSettings.objects.get(pk=config.pk).data, config.data)

    def test_missing_and_null_documents_preserve_neutral_defaults(self):
        missing = self.Organization.objects.create(
            name="Missing", subdomain="missing-settings-migration"
        )
        null = self.Organization.objects.create(
            name="Null", subdomain="null-settings-migration"
        )
        self.Organization.objects.filter(pk=null.pk).update(
            settings=models.Value(None, output_field=models.JSONField())
        )
        row = self.Settings.objects.create(organization=null)
        self.Settings.objects.filter(pk=row.pk).update(
            data=models.Value(None, output_field=models.JSONField())
        )
        new_apps = self.migrate_forward()
        NewSettings = new_apps.get_model("organizations", "OrganizationSettings")
        self.assertEqual(NewSettings.objects.get(organization_id=missing.pk).data, {})
        self.assertEqual(NewSettings.objects.get(organization_id=null.pk).data, {})

    def test_ambiguous_or_malformed_data_aborts_without_changing_security_or_routing(
        self,
    ):
        for legacy, canonical in (
            ({}, {"org_account_enabled": True}),
            ({}, {"force_mentor_org_email": True}),
            ({}, {"profile_rate_limit_count": 5}),
            ({}, {"custom_domain": "unused.example.test"}),
            ({"feature_flags": {"travel": False}}, {"feature_flags": {"travel": True}}),
            (
                {"email_settings": {"notification_from_email": "unused@example.test"}},
                {},
            ),
            ({}, []),
            ([], {}),
        ):
            with self.subTest(legacy=legacy, canonical=canonical):
                team = self.Organization.objects.create(
                    name="Ambiguous",
                    subdomain=f"ambiguous-settings-{self.Organization.objects.count()}",
                )
                self.Organization.objects.filter(pk=team.pk).update(settings=legacy)
                config = self.Settings.objects.create(organization=team, data=canonical)
                try:
                    with self.assertRaisesRegex(
                        RuntimeError, f"Organization {team.pk} has"
                    ):
                        self.migrate_forward()
                    team.refresh_from_db()
                    config.refresh_from_db()
                    self.assertEqual(team.settings, legacy)
                    self.assertEqual(config.data, canonical)
                finally:
                    self.Organization.objects.filter(pk=team.pk).update(settings={})
                    self.Settings.objects.filter(pk=config.pk).update(data={})
