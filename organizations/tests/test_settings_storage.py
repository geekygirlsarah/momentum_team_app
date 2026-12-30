from django.test import TestCase

from organizations.models import Organization, OrganizationSettings
from organizations.utils import get_organization_settings, update_organization_settings


class OrganizationSettingsStorageTests(TestCase):
    def test_missing_settings_are_read_without_creating_a_row(self):
        organization = Organization.objects.create(
            name="New Team", subdomain="new-settings"
        )
        with self.assertNumQueries(1):
            self.assertFalse(organization.get_setting("org_account_enabled"))
            self.assertEqual(organization.settings.champion_label, "Champion")
        self.assertFalse(
            OrganizationSettings.objects.filter(organization=organization).exists()
        )
        self.assertNotIn(
            "settings", {field.name for field in Organization._meta.fields}
        )

    def test_both_model_interfaces_and_utilities_use_the_same_document(self):
        organization = Organization.objects.create(
            name="Shared Team", subdomain="one-settings"
        )
        config = update_organization_settings(
            organization, {"org_account_enabled": True, "champion_label": "Captain"}
        )
        self.assertTrue(organization.get_setting("org_account_enabled"))
        self.assertTrue(config.get_setting("org_account_enabled"))
        self.assertEqual(
            get_organization_settings(organization)["champion_label"], "Captain"
        )
        config.set_setting("champion_label", "Team Captain")
        self.assertEqual(organization.get_setting("champion_label"), "Team Captain")
        organization.set_setting("org_account_enabled", False)
        config.refresh_from_db()
        self.assertFalse(config.get_setting("org_account_enabled"))

    def test_partial_writes_merge_latest_data_and_leave_other_teams_untouched(self):
        organization = Organization.objects.create(
            name="Shared Team", subdomain="merge-settings"
        )
        other = Organization.objects.create(
            name="Other Team", subdomain="other-settings"
        )
        update_organization_settings(other, {"champion_label": "Other Captain"})
        update_organization_settings(organization, {"champion_label": "Captain"})
        stale = Organization.objects.get(pk=organization.pk)
        self.assertEqual(stale.settings.champion_label, "Captain")
        update_organization_settings(
            organization, {"payment_settings": {"instructions": "Pay by check"}}
        )
        stale.set_setting("champion_label", "Updated Captain")
        organization.refresh_from_db()
        self.assertEqual(
            organization.settings["payment_settings"]["instructions"], "Pay by check"
        )
        self.assertEqual(other.settings.champion_label, "Other Captain")

    def test_unsaved_setting_changes_do_not_write_to_the_database(self):
        organization = Organization.objects.create(
            name="Draft Team", subdomain="draft-settings"
        )
        with self.assertNumQueries(1):
            organization.set_setting("org_account_enabled", True, save=False)
            self.assertTrue(organization.get_setting("org_account_enabled"))
        self.assertFalse(
            OrganizationSettings.objects.filter(organization=organization).exists()
        )
