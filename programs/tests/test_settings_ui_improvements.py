import datetime
import io
from unittest.mock import DEFAULT, patch

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from PIL import Image

from momentum.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationEmailDomain,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.utils import get_organization_settings, update_organization_settings
from programs.models import (
    Adult,
    Fee,
)
from programs.models import Group as ProgramGroup
from programs.models import (
    MentorAgreement,
    Program,
    ProgramDocument,
    ProgramFeature,
    RolePermission,
    SlidingScale,
    SlidingScaleSettings,
    Student,
    Team,
)
from programs.views.portal_settings import SETTINGS_SECTION_GROUPS, PortalSettingsView


class SettingsUIImprovementsTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        update_organization_settings(
            self.organization,
            dict(org_account_enabled=True, org_email_domain="example.com"),
        )
        lead_mentor_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_user = User.objects.create_user(
            username="lead_mentor",
            email="lead@example.com",
            password="password123",  # nosec B106
        )
        self.lead_user.groups.add(lead_mentor_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )

        # Standard mentor
        mentor_group, _ = Group.objects.get_or_create(name="Mentor")
        self.mentor_user = User.objects.create_user(
            username="regular_mentor",
            email="mentor@example.com",
            password="password123",  # nosec B106
        )
        self.mentor_user.groups.add(mentor_group)
        UserOrganizationMembership.objects.create(
            user=self.mentor_user,
            organization=self.organization,
            role="Mentor",
            is_active=True,
        )

        # Get or create features
        self.feat_orders, _ = ProgramFeature.objects.get_or_create(
            key="orders", defaults={"name": "Orders", "display_order": 1}
        )
        self.feat_attendance, _ = ProgramFeature.objects.get_or_create(
            key="attendance", defaults={"name": "Attendance", "display_order": 2}
        )

        # Create program
        self.program = Program.objects.create(
            organization=self.organization,
            name="Girls of Steel FRC",
            description="High school robotics competition team.",
            start_date=datetime.date(2026, 9, 1),
            end_date=datetime.date(2027, 5, 30),
            applications_open=datetime.date(2026, 8, 1),
            applications_close=datetime.date(2026, 9, 15),
            grade_range_start=9,
            grade_range_end=12,
            cost="$350",
            active=True,
        )
        self.program.features.add(self.feat_orders, self.feat_attendance)

        # Create a team and a program group.
        self.team = Team.objects.create(
            team_type="FRC", number=3504, name="Girls of Steel", color="#e83e8c"
        )
        self.program_group = ProgramGroup.objects.create(
            organization=self.program.organization,
            program=self.program,
            name="Chassis & Drivetrain",
            color="#0d6efd",
        )

    def test_mentor_attendance_export_permission_is_off_and_configurable(self):
        self._login(self.lead_user)
        response = self.client.get(
            reverse("role_permission_settings"), {"tab": "permissions"}
        )
        permission = RolePermission.objects.get(
            organization=self.organization, role="Mentor", section="attendance_export"
        )
        self.assertFalse(permission.can_read)
        self.assertContains(response, f'name="perm_{permission.pk}"')
        self.assertContains(response, "Attendance export")
        row = next(
            item
            for item in response.context["grouped_permissions"]
            if item["name"] == "Student - Attendance export"
        )
        self.assertIsNone(row["parent"])
        self.assertIsNone(row["student"])
        self.assertTrue(row["uses_read"])
        self.assertFalse(row["uses_write"])
        self.client.post(
            reverse("portal_permissions_update"),
            {f"perm_{permission.pk}": "read"},
        )
        permission.refresh_from_db()
        self.assertTrue(permission.can_read)
        self.assertFalse(permission.can_write)
        self.client.post(
            reverse("portal_permissions_update"),
            {f"perm_{permission.pk}": "none"},
        )
        permission.refresh_from_db()
        self.assertFalse(permission.can_read)

    def _login(self, user, organization=None, host=None):
        organization = organization or self.organization
        update_organization_settings(
            organization, dict(org_account_enabled=True, org_email_domain="example.com")
        )
        scoped_login(
            self.client,
            user,
            organization=organization,
            host=host,
            login_email=user.email,
        )

    def _active_sender_domain(self, organization, hostname):
        now = timezone.now()
        return OrganizationEmailDomain.objects.create(
            organization=organization,
            hostname=hostname,
            status="approved",
            approved_at=now,
            approved_by=self.lead_user,
        )

    def _post_email_settings(self, data, *, follow=True):
        return self.client.post(reverse("portal_email_settings"), data, follow=follow)

    def _stored_email_settings(self, organization=None):
        organization = organization or self.program.organization
        settings_obj = OrganizationSettings.objects.filter(
            organization=organization
        ).first()
        if not settings_obj or not isinstance(settings_obj.data, dict):
            return {}
        return settings_obj.data.get("email_settings", {})

    def test_settings_explain_purpose_and_important_consequences(self):
        self._login(self.lead_user)
        explanations = {
            "teams": "Teams help identify students",
            "groups": "Groups organize students within a program",
            "lead_mentors": "Assign this role only to trusted, authorized administrators",
            "org_accounts": "require selected roles to use an approved organization email address",
            "permissions": "Parents and Students are restricted to their own linked records",
            "profile_access": "directory browsing and authorized exports are not included",
            "kiosk_configs": "The link is public",
            "imports": "No template download is required",
            "onboarding": "they do not restrict mentoring or change portal access",
            "agreements": "all its versions and acceptance records",
            "background_checks": "which roles or student ages they apply to",
            "sliding_scale_settings": "including the first",
            "payment_instructions": "the portal does not collect the payment",
            "portal_address": "You can keep using the Momentum address",
            "branding": "the small icon on the browser tab",
            "email": "Staff can choose one when composing a message",
        }
        for tab, explanation in explanations.items():
            with self.subTest(tab=tab):
                response = self.client.get(reverse("portal_settings"), {"tab": tab})
                self.assertContains(response, explanation)

    def test_portal_time_zone_setting_is_editable_and_organization_scoped(self):
        self._login(self.lead_user)
        organization = self.program.organization
        other_organization = Organization.objects.create(
            name="Other Time Zone Organization", subdomain="other-time-zone"
        )
        update_organization_settings(other_organization, {"time_zone": "Europe/London"})

        settings_response = self.client.get(
            reverse("portal_settings"), {"tab": "portal_address"}
        )
        self.assertEqual(settings_response.status_code, 200)
        self.assertContains(settings_response, "<select")
        self.assertContains(settings_response, 'id="organization_time_zone"')
        self.assertContains(settings_response, '<option value="America/New_York"')
        self.assertContains(settings_response, 'name="time_zone"')
        self.assertContains(settings_response, "America/New_York")

        response = self.client.post(
            reverse("portal_time_zone_settings"),
            {"time_zone": "America/Chicago"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        organization.refresh_from_db()
        other_organization.refresh_from_db()
        self.assertEqual(
            get_organization_settings(organization).get("time_zone"), "America/Chicago"
        )
        self.assertEqual(
            get_organization_settings(other_organization).get("time_zone"),
            "Europe/London",
        )

        invalid_response = self.client.post(
            reverse("portal_time_zone_settings"),
            {"time_zone": "Invalid/Zone"},
            follow=True,
        )
        organization.refresh_from_db()
        self.assertContains(invalid_response, "Enter a valid IANA time zone.")
        self.assertEqual(
            get_organization_settings(organization).get("time_zone"), "America/Chicago"
        )

    def test_portal_time_zone_setting_requires_lead_mentor(self):
        self._login(self.mentor_user)

        response = self.client.post(
            reverse("portal_time_zone_settings"),
            {"time_zone": "America/Chicago"},
        )

        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_portal_settings_page_ui_and_sections(self):
        """Portal Settings renders the grouped rail and only the requested section."""
        self._login(self.lead_user)
        url = reverse("portal_settings")
        response = self.client.get(url, {"tab": "teams"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "teams")
        self.assertEqual(
            response.context["active_section_template"],
            "programs/partials/settings/teams.html",
        )

        # Verify page header and title
        self.assertContains(response, "Portal Settings")

        # Verify all tabs exist
        self.assertContains(response, 'id="permissions-tab"')
        self.assertContains(response, 'id="portal_address-tab"')
        self.assertContains(response, 'id="branding-tab"')
        self.assertContains(response, 'id="teams-tab"')
        self.assertContains(response, 'id="groups-tab"')
        self.assertContains(response, 'id="imports-tab"')
        self.assertContains(response, 'id="kiosk_configs-tab"')
        self.assertContains(response, 'id="sliding_scale_settings-tab"')
        self.assertContains(response, 'id="agreements-tab"')
        self.assertContains(response, "nav nav-pills flex-column")
        nav_groups = response.context["settings_nav_groups"]
        self.assertEqual(
            [group["label"] for group in nav_groups],
            [
                "People & Access",
                "Program Operations",
                "Finance",
                "Organization",
            ],
        )
        tab_order = [
            "teams",
            "groups",
            "lead_mentors",
            "org_accounts",
            "permissions",
            "profile_access",
            "kiosk_configs",
            "imports",
            "onboarding",
            "agreements",
            "background_checks",
            "sliding_scale_settings",
            "payment_instructions",
            "portal_address",
            "branding",
            "email",
        ]
        nav_sections = [
            section for group in nav_groups for section in group["sections"]
        ]
        self.assertEqual([section["key"] for section in nav_sections], tab_order)
        for group in nav_groups:
            self.assertContains(response, escape(group["label"]))
            for section in group["sections"]:
                self.assertContains(response, f'id="{section["key"]}-tab"')
                self.assertContains(response, f'href="{url}?tab={section["key"]}"')

        tab_positions = [
            response.content.index(f'id="{tab_id}-tab"'.encode())
            for tab_id in tab_order
        ]
        self.assertEqual(tab_positions, sorted(tab_positions))

        # Only the requested section is rendered; the others stay off the page.
        self.assertContains(response, 'id="teams"')
        self.assertNotContains(response, 'id="settings-index"')
        self.assertNotContains(response, 'id="permissions"')
        self.assertNotContains(response, 'id="imports"')

        # Verify teams section items
        self.assertContains(response, "3504")
        self.assertContains(response, "Girls of Steel")
        self.assertContains(response, "Add New Team")

        permissions_response = self.client.get(url, {"tab": "permissions"})
        self.assertEqual(permissions_response.context["active_tab"], "permissions")
        self.assertContains(permissions_response, 'id="permissions"')
        self.assertNotContains(permissions_response, 'id="teams"')
        self.assertLess(
            permissions_response.content.index(
                b"Permission Rules &amp; Security Guardrails"
            ),
            permissions_response.content.index(b'name="perm_'),
        )

        # Verify role headers and permission controls
        self.assertContains(permissions_response, "Lead Mentor")
        self.assertContains(permissions_response, "Mentor")
        self.assertContains(permissions_response, "Full Access")
        self.assertContains(permissions_response, "None: No Access")
        self.assertContains(permissions_response, "Read: View Only")
        self.assertContains(permissions_response, "R / W: Full Management")
        self.assertContains(permissions_response, "Save Permissions")

        permission_groups = permissions_response.context["permission_groups"]
        permissions = [
            item for group in permission_groups for item in group["permissions"]
        ]
        self.assertEqual(len(permissions), len(RolePermission.SECTION_CHOICES))
        self.assertEqual(
            [group["name"] for group in permission_groups],
            [
                "Student",
                "Adult",
                "Payments",
                "Programs",
                "Messaging",
                "Badges",
                "Orders",
                "Calendar",
                "Travel",
            ],
        )
        self.assertTrue(all(item["description"] for item in permissions))
        self.assertContains(
            permissions_response,
            "bg-primary-subtle text-primary fw-bold text-uppercase",
        )
        self.assertContains(permissions_response, "Student health conditions")
        self.assertContains(
            permissions_response, "Program fees and student fee assignments."
        )
        self.assertContains(permissions_response, "See requested orders")
        self.assertNotContains(permissions_response, "Student - Info (General)")

        groups_response = self.client.get(url, {"tab": "groups"})
        self.assertEqual(groups_response.context["active_tab"], "groups")

        # Verify imports section cards
        imports_response = self.client.get(url, {"tab": "imports"})
        self.assertContains(imports_response, "Students")
        self.assertContains(imports_response, "Parents")
        self.assertContains(imports_response, "Student-Parent Relationships")
        self.assertContains(imports_response, "Mentors")
        self.assertContains(imports_response, "Schools")
        self.assertContains(imports_response, "Attendance")

        # An unknown section opens the settings landing page.
        unknown_response = self.client.get(url, {"tab": "not-a-real-section"})
        self.assertEqual(unknown_response.status_code, 200)
        self.assertIsNone(unknown_response.context["active_tab"])
        self.assertContains(unknown_response, 'id="settings-index"')
        self.assertNotContains(unknown_response, 'id="teams"')

        empty_tab_response = self.client.get(url, {"tab": ""})
        self.assertEqual(empty_tab_response.status_code, 200)
        self.assertIsNone(empty_tab_response.context["active_tab"])
        self.assertContains(empty_tab_response, 'id="settings-index"')

        # Verify CSP nonce in script tags
        self.assertIn("csp_nonce", response.context)
        self.assertContains(response, f'nonce="{response.context["csp_nonce"]}"')

    def test_portal_settings_landing_page_shows_all_section_tiles(self):
        """The default settings page groups every section with its description."""
        self._login(self.lead_user)

        response = self.client.get(reverse("portal_settings"))

        self.assertEqual(response.status_code, 200)
        response_html = response.content.decode()
        self.assertContains(response, 'id="settingsSearch"')
        self.assertContains(response, 'type="search"')
        self.assertContains(
            response,
            '<label class="visually-hidden" for="settingsSearch">Search settings</label>',
        )
        self.assertContains(response, 'aria-controls="settingsTabs"')
        self.assertContains(response, 'aria-describedby="settingsSearchHelp"')
        self.assertRegex(
            response_html,
            r'<script src="[^"]*js/settings_search\.js" nonce="[^"]*"></script>',
        )
        self.assertEqual(response_html.count("data-settings-search-item"), 16)
        sections = [
            section
            for group in SETTINGS_SECTION_GROUPS
            for section in group["sections"]
        ]
        self.assertEqual(len(sections), 16)
        for section in sections:
            self.assertTrue(section["keywords"])
            self.assertIn(
                f'data-settings-keywords="{" ".join(section["keywords"])}"',
                response_html,
            )

        self.assertIsNone(response.context["active_tab"])
        self.assertEqual(
            response.context["active_section_template"],
            "programs/partials/settings/_index.html",
        )
        self.assertContains(response, 'id="settings-index"')
        self.assertEqual(
            response.content.decode().count('class="settings-index-tile'), 16
        )
        self.assertEqual(
            response.content.decode().count('data-settings-group="true"'), 4
        )
        self.assertNotContains(response, 'aria-current="page"')
        self.assertNotContains(response, 'id="teams"')

        nav_groups = response.context["settings_nav_groups"]
        self.assertEqual(
            [group["label"] for group in nav_groups],
            ["People & Access", "Program Operations", "Finance", "Organization"],
        )
        for group in nav_groups:
            self.assertContains(response, escape(group["label"]))
            for section in group["sections"]:
                self.assertTrue(section["description"].strip())
                self.assertIn(f'id="{section["key"]}-tab"', response_html)
                self.assertContains(response, escape(section["label"]))
                self.assertContains(response, escape(section["description"]))
                self.assertContains(response, section["icon"])
                self.assertContains(
                    response,
                    f'href="{reverse("portal_settings")}?tab={section["key"]}"',
                )

    def test_portal_settings_landing_page_does_not_build_section_context(self):
        """The landing page renders using only the base context and navigation."""
        self._login(self.lead_user)
        builder_names = (
            "_teams_context",
            "_groups_context",
            "_lead_mentors_context",
            "_org_accounts_context",
            "_permissions_context",
            "_profile_access_context",
            "_kiosk_configs_context",
            "_imports_context",
            "_onboarding_context",
            "_agreements_context",
            "_background_checks_context",
            "_sliding_scale_context",
            "_payment_instructions_context",
            "_portal_address_context",
            "_branding_context",
            "_email_context",
        )

        with patch.multiple(
            PortalSettingsView,
            **{name: DEFAULT for name in builder_names},
        ) as builders:
            response = self.client.get(reverse("portal_settings"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(not builder.called for builder in builders.values()))
        self.assertNotIn("teams", response.context)
        self.assertNotIn("grouped_permissions", response.context)

    def test_portal_settings_builds_context_only_for_the_active_section(self):
        """Only the requested section's data is prepared and rendered."""
        self._login(self.lead_user)
        url = reverse("portal_settings")

        inactive_section_keys = (
            "grouped_permissions",
            "lead_mentor_memberships",
            "background_check_types",
            "mentor_agreements",
            "mentor_onboarding_step_forms",
            "organization_domains",
            "kiosk_configs",
            "payment_settings",
        )

        teams_response = self.client.get(url, {"tab": "teams"})
        self.assertEqual(teams_response.status_code, 200)
        self.assertIn("teams", teams_response.context)
        for key in inactive_section_keys:
            self.assertNotIn(key, teams_response.context)

        agreements_response = self.client.get(url, {"tab": "agreements"})
        self.assertEqual(agreements_response.status_code, 200)
        self.assertIn("mentor_agreements", agreements_response.context)
        self.assertNotIn("grouped_permissions", agreements_response.context)
        self.assertNotIn("lead_mentor_memberships", agreements_response.context)

        # The full navigation remains available from every section.
        for section_key in (
            "teams",
            "permissions",
            "agreements",
            "email",
        ):
            self.assertContains(agreements_response, f'id="{section_key}-tab"')

    def test_program_groups_can_be_created_updated_and_deleted(self):
        self._login(self.lead_user)
        url = reverse("portal_groups")
        response = self.client.post(
            url,
            {
                "action": "add_group",
                "program_id": self.program.pk,
                "name": "Outreach",
                "color": "#123456",
            },
        )
        self.assertEqual(response.status_code, 302)
        group = ProgramGroup.objects.get(
            organization=self.program.organization,
            program=self.program,
            name="Outreach",
        )

        self.client.post(
            url,
            {
                "action": "update_group",
                "group_id": group.pk,
                "name": "Community Outreach",
                "color": "#654321",
            },
        )
        group.refresh_from_db()
        self.assertEqual(group.name, "Community Outreach")
        self.assertEqual(group.color, "#654321")

        self.client.post(url, {"action": "delete_group", "group_id": group.pk})
        self.assertFalse(ProgramGroup.objects.filter(pk=group.pk).exists())

    def test_program_groups_reject_foreign_organization_program(self):
        self._login(self.lead_user)
        other_org = Organization.objects.create(
            subdomain="other-groups", name="Other Groups Organization"
        )
        other_program = Program.objects.create(
            name="Other Program", organization=other_org
        )

        response = self.client.post(
            reverse("portal_groups"),
            {
                "action": "add_group",
                "program_id": other_program.pk,
                "name": "Private Group",
                "color": "#123456",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ProgramGroup.objects.filter(program=other_program).exists())
        self.assertContains(response, "Choose a program")

    @override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app")
    def test_portal_address_tab_shows_momentum_address_and_setup_guidance(self):
        org, _ = Organization.objects.get_or_create(
            subdomain="gos", defaults={"name": "Girls of Steel Robotics"}
        )
        OrganizationDomain.objects.create(
            organization=org,
            hostname="gos-portal.example.org",
        )
        self._login(self.lead_user)

        response = self.client.get(reverse("portal_settings") + "?tab=portal_address")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your portal addresses")
        self.assertContains(response, 'href="https://gos.momentumteam.app"')
        self.assertContains(
            response,
            "The Momentum address and any active custom domains can be used to reach your portal.",
        )
        self.assertLess(
            response.content.index(b"Requested domains"),
            response.content.index(
                b"Your Momentum address keeps working after you connect a domain."
            ),
        )
        self.assertContains(
            response,
            "Your Momentum address keeps working after you connect a domain.",
        )
        self.assertContains(response, "Request a domain you own")
        self.assertContains(response, "How to connect a custom address")
        self.assertContains(response, "ask your DNS provider or domain administrator")
        self.assertContains(response, "for the CNAME target")
        self.assertContains(
            response, "another organization reserved but never verified"
        )
        self.assertContains(response, "Reservations do not expire automatically")
        self.assertContains(response, "Check TXT record")
        self.assertContains(
            response,
            "Your portal address and your email sending domain are configured separately.",
        )

    def test_program_groups_are_managed_within_their_program(self):
        self._login(self.lead_user)
        url = reverse("portal_settings")
        response = self.client.get(url, {"tab": "groups"})
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Program Groups")
        self.assertContains(response, "Girls of Steel FRC")
        self.assertContains(response, "1 group")
        self.assertNotContains(response, "Crews / Projects")
        self.assertNotContains(response, "SubTeams")

    def test_program_groups_page_separates_and_sorts_programs(self):
        self._login(self.lead_user)
        today = timezone.now().date()
        organization = self.program.organization
        past_earlier = Program.objects.create(
            name="Past earlier",
            organization=organization,
            start_date=today - datetime.timedelta(days=60),
            end_date=today - datetime.timedelta(days=40),
        )
        past_recent = Program.objects.create(
            name="Past recent",
            organization=organization,
            start_date=today - datetime.timedelta(days=30),
            end_date=today - datetime.timedelta(days=5),
        )
        upcoming_later = Program.objects.create(
            name="Upcoming later",
            organization=organization,
            start_date=today + datetime.timedelta(days=40),
            end_date=today + datetime.timedelta(days=60),
        )
        upcoming_sooner = Program.objects.create(
            name="Upcoming sooner",
            organization=organization,
            start_date=today + datetime.timedelta(days=5),
            end_date=today + datetime.timedelta(days=20),
        )
        inactive_upcoming = Program.objects.create(
            name="Inactive upcoming",
            organization=organization,
            active=False,
            start_date=today + datetime.timedelta(days=1),
            end_date=today + datetime.timedelta(days=10),
        )
        undated_active = Program.objects.create(
            name="Undated active",
            organization=organization,
        )
        undated_inactive = Program.objects.create(
            name="Undated inactive",
            organization=organization,
            active=False,
        )

        response = self.client.get(reverse("portal_settings"), {"tab": "groups"})

        self.assertEqual(response.status_code, 200)
        active_upcoming_names = [
            program.name for program in response.context["active_upcoming_programs"]
        ]
        inactive_past_names = [
            program.name for program in response.context["inactive_past_programs"]
        ]
        self.assertLess(
            active_upcoming_names.index(upcoming_sooner.name),
            active_upcoming_names.index(upcoming_later.name),
        )
        self.assertGreater(
            active_upcoming_names.index(undated_active.name),
            active_upcoming_names.index(upcoming_later.name),
        )
        self.assertNotIn(inactive_upcoming.name, active_upcoming_names)
        self.assertLess(
            inactive_past_names.index(inactive_upcoming.name),
            inactive_past_names.index(past_recent.name),
        )
        self.assertLess(
            inactive_past_names.index(past_recent.name),
            inactive_past_names.index(past_earlier.name),
        )
        self.assertGreater(
            inactive_past_names.index(undated_inactive.name),
            inactive_past_names.index(past_earlier.name),
        )
        self.assertContains(response, "Active and Upcoming Programs")
        self.assertContains(response, "Inactive and Past Programs")

    def test_student_and_mentor_photo_crop_assets_rendering(self):
        """Photo crop modal renders local Cropper assets with a showing crop box."""
        student = Student.objects.create(
            legal_first_name="Jane",
            last_name="Doe",
            graduation_year=2028,
        )
        self._login(self.lead_user)

        # Student create + edit forms
        resp_create = self.client.get(reverse("student_create"))
        resp_student = self.client.get(reverse("student_edit", args=[student.pk]))
        for resp in (resp_create, resp_student):
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Crop Photo")
            # CropperJS must be served from local static files so it can never be
            # blocked by CSP or CDN availability (previously gray modal + dead JS).
            self.assertContains(
                resp,
                'src="/static/vendor/cropperjs/1.6.2/cropper.min.js"',
            )
            self.assertContains(
                resp,
                'href="/static/vendor/cropperjs/1.6.2/cropper.min.css"',
            )
            # The crop image must NOT be wrapped in Bootstrap's .ratio. CropperJS
            # positions its container with inline `position: relative`, which
            # overrides `.ratio > *`'s absolute positioning and pushes the crop
            # area below the visible modal (gray box, unclickable confirm).
            self.assertNotContains(resp, 'class="ratio ratio-1x1 bg-light"')
            self.assertContains(resp, 'class="cropper-wrap"')
            # The modal dialog must NOT be tagged `cropper-modal`: CropperJS ships
            # an unscoped `.cropper-modal { background-color:#000; opacity:.5 }`
            # rule, which would render the entire dialog 50% transparent black
            # (whole screen gray, UI grayed out) by class-name collision.
            self.assertNotContains(resp, '"cropper-modal"')
            self.assertContains(
                resp,
                'class="modal-dialog modal-lg modal-dialog-centered crop-modal-dialog"',
            )

        # Adult forms (mentors/parents/adults edit their profile here) must offer
        # the same photo cropping instead of a bare file input.
        resp_adult = self.client.get(reverse("adult_create"))
        self.assertEqual(resp_adult.status_code, 200)
        self.assertContains(resp_adult, "Crop Photo")
        self.assertContains(
            resp_adult,
            'src="/static/vendor/cropperjs/1.6.2/cropper.min.js"',
        )
        self.assertContains(
            resp_adult,
            'href="/static/vendor/cropperjs/1.6.2/cropper.min.css"',
        )
        self.assertContains(resp_adult, 'class="cropper-wrap"')
        self.assertNotContains(resp_adult, '"cropper-modal"')
        self.assertContains(
            resp_adult,
            'class="modal-dialog modal-lg modal-dialog-centered crop-modal-dialog"',
        )

    def test_program_edit_settings_ui(self):
        """Program edit form should render structured cards for identity, schedule, eligibility, and features."""
        self._login(self.lead_user)
        url = reverse("program_edit", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Edit Program")
        self.assertContains(response, "Girls of Steel FRC")
        self.assertContains(response, "High school robotics competition team.")
        self.assertContains(response, "Order Requests")
        self.assertContains(response, "Attendance")
        self.assertContains(response, "Save")

    def test_program_create_ui(self):
        """Program create form should render structured cards cleanly."""
        self._login(self.lead_user)
        url = reverse("program_create")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Create a New Program")
        self.assertContains(response, "Save")

    def test_program_fee_management_ui(self):
        """Program fee select page should render modern fee cards and add buttons."""
        Fee.objects.create(
            program=self.program,
            name="Fall Registration Fee",
            amount="250.00",
            effective_date=datetime.date(2026, 9, 15),
            due_date=datetime.date(2026, 10, 1),
        )
        self._login(self.lead_user)
        url = reverse("program_fee_select", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Manage Fees")
        self.assertContains(response, "Fall Registration Fee")
        self.assertContains(response, "$250.00")
        self.assertContains(response, "Add Fee")

    def test_tenant_from_address_uses_approved_sending_domain(self):
        self._login(self.lead_user)
        organization = self.program.organization
        self._active_sender_domain(organization, "mail.settings-team.example")

        response = self._post_email_settings(
            {
                "action": "update_email_settings",
                "sender_display_name": "Settings Team",
                "reply_to_email": "replies@external.example",
                "notification_from_email": "notices@mail.settings-team.example",
            }
        )

        self.assertEqual(response.status_code, 200)
        email_settings = self._stored_email_settings(organization)
        self.assertEqual(
            email_settings["notification_from_email"],
            "notices@mail.settings-team.example",
        )
        self.assertNotIn("custom_domain", email_settings)

    def test_sending_domain_page_shows_status_and_legacy_sender_warning(self):
        self._login(self.lead_user)
        organization = self.program.organization
        self._active_sender_domain(organization, "approved.settings-team.example")
        other = Organization.objects.create(
            name="Other Email Organization", subdomain="other-email-org"
        )
        self._active_sender_domain(other, "private.other.example")
        OrganizationSettings.objects.update_or_create(
            organization=organization,
            defaults={
                "data": {
                    "email_settings": {
                        "notification_from_email": "sender@old.settings-team.example",
                        "sender_accounts": [
                            {
                                "key": "old",
                                "display_name": "Old",
                                "email": "sender@old.settings-team.example",
                            }
                        ],
                    }
                }
            },
        )

        response = self.client.get(reverse("portal_settings"), {"tab": "email"})

        self.assertContains(response, "approved.settings-team.example")
        self.assertNotContains(response, "private.other.example")
        self.assertContains(response, "This saved address is not approved for sending")
        self.assertContains(response, "Sending domain not approved")
        self.assertContains(response, "does not contact support")
        self.assertNotContains(response, 'name="custom_domain_enabled"')

    def test_unverified_and_foreign_from_domains_are_rejected(self):
        self._login(self.lead_user)
        organization = self.program.organization
        pending = OrganizationDomain.objects.create(
            organization=organization,
            hostname="pending.settings-team.example",
        )
        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=organization,
            hostname="portal-only.settings-team.example",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.lead_user,
        )
        other = Organization.objects.create(
            name="Foreign Sender Organization", subdomain="foreign-sender-org"
        )
        self._active_sender_domain(other, "mail.foreign-sender.example")

        for address in (
            "notices@pending.settings-team.example",
            "notices@portal-only.settings-team.example",
            "notices@mail.foreign-sender.example",
        ):
            with self.subTest(address=address):
                response = self._post_email_settings(
                    {
                        "action": "update_email_settings",
                        "notification_from_email": address,
                        "reply_to_email": "reply@example.test",
                    }
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "sending domain approved")
                self.assertNotEqual(
                    self._stored_email_settings(organization).get(
                        "notification_from_email"
                    ),
                    address,
                )

        self.assertEqual(pending.status, OrganizationDomain.STATUS_PENDING_VERIFICATION)

    def test_email_settings_reject_invalid_addresses_and_header_newlines(self):
        self._login(self.lead_user)
        invalid_payloads = (
            (
                {
                    "action": "update_email_settings",
                    "notification_from_email": "not-an-email",
                    "reply_to_email": "reply@example.test",
                },
                "valid email",
            ),
            (
                {
                    "action": "update_email_settings",
                    "notification_from_email": "sender@example.test",
                    "sender_display_name": "Team\r\nBcc: victim@example.test",
                },
                "line breaks",
            ),
        )

        for payload, expected_message in invalid_payloads:
            with self.subTest(payload=payload):
                response = self._post_email_settings(payload)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected_message)
                self.assertNotEqual(
                    self._stored_email_settings().get("notification_from_email"),
                    payload.get("notification_from_email"),
                )

    def test_sender_account_requires_valid_email_and_display_name(self):
        self._login(self.lead_user)

        response = self._post_email_settings(
            {
                "action": "add_sender_account",
                "key": "bad-sender",
                "email": "not-an-email",
                "reply_to": "reply@example.test",
                "display_name": "Sender",
            }
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "valid email")

        response = self._post_email_settings(
            {
                "action": "add_sender_account",
                "key": "bad-display",
                "email": "sender@example.test",
                "reply_to": "reply@example.test",
                "display_name": "Sender\nBcc: victim@example.test",
            }
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "line breaks")
        self.assertFalse(self._stored_email_settings().get("sender_accounts"))

    def test_sender_account_update_cannot_change_to_unverified_from_domain(self):
        self._login(self.lead_user)
        organization = self.program.organization
        self._active_sender_domain(organization, "mail.settings-team.example")
        self._post_email_settings(
            {
                "action": "add_sender_account",
                "key": "notifications",
                "email": "notices@mail.settings-team.example",
                "reply_to": "replies@external.example",
                "display_name": "Notifications",
            }
        )

        response = self._post_email_settings(
            {
                "action": "update_sender_account",
                "key": "notifications",
                "email": "notices@foreign.example",
                "reply_to": "replies@external.example",
                "display_name": "Notifications",
            }
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "sending domain approved")
        accounts = self._stored_email_settings(organization)["sender_accounts"]
        self.assertEqual(accounts[0]["email"], "notices@mail.settings-team.example")

        response = self._post_email_settings(
            {
                "action": "update_sender_account",
                "key": "notifications",
                "email": "",
                "reply_to": "replies@external.example",
                "display_name": "Notifications",
            }
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "valid email")
        accounts = self._stored_email_settings(organization)["sender_accounts"]
        self.assertEqual(accounts[0]["email"], "notices@mail.settings-team.example")

    def test_legacy_domain_fields_cannot_authorize_foreign_sender(self):
        self._login(self.lead_user)
        domain = "shared.settings-team.example"
        other = Organization.objects.create(
            name="Email Domain Owner", subdomain="email-domain-owner"
        )
        OrganizationSettings.objects.create(
            organization=other,
            data={
                "email_settings": {
                    "custom_domain": {
                        "enabled": False,
                        "domain": domain,
                        "from_email": "",
                    }
                }
            },
        )

        response = self._post_email_settings(
            {
                "action": "update_email_settings",
                "custom_domain_enabled": "on",
                "custom_domain_domain": domain,
                "custom_domain_from_email": f"sender@{domain}",
                "notification_from_email": f"sender@{domain}",
            }
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "sending domain approved")
        self.assertNotEqual(
            self._stored_email_settings().get("notification_from_email"),
            f"sender@{domain}",
        )

    def test_org_email_domain_rejects_invalid_and_public_provider_domains(self):
        self._login(self.lead_user)
        for domain, message in (
            ("gmail.com", "public email provider"),
            ("not a hostname", "valid organization email hostname"),
        ):
            with self.subTest(domain=domain):
                response = self.client.post(
                    reverse("portal_org_account_settings"),
                    {
                        "org_account_enabled": "on",
                        "org_email_domain": domain,
                    },
                    follow=True,
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
                self.assertNotEqual(
                    get_organization_settings(self.program.organization).get(
                        "org_email_domain"
                    ),
                    domain,
                )

    def test_branding_urls_must_use_https(self):
        self._login(self.lead_user)

        for field in ("logo_url", "wordmark_url", "host_logo_url"):
            with self.subTest(field=field):
                response = self._post_email_settings(
                    {
                        "action": "update_branding",
                        field: "http://images.example.test/logo.png",
                    }
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "https")
                self.assertNotEqual(
                    self._stored_email_settings().get(field),
                    "http://images.example.test/logo.png",
                )

    @patch("programs.utils.notifications.send_templated_notification")
    def test_test_email_is_sent_only_to_the_acting_user(self, send_notification):
        self._login(self.lead_user)
        send_notification.return_value = True

        response = self._post_email_settings(
            {
                "action": "send_test_email",
                "test_recipient": "attacker@example.test",
            }
        )

        self.assertEqual(response.status_code, 200)
        send_notification.assert_called_once()
        self.assertEqual(
            send_notification.call_args.kwargs["recipient_list"],
            [self.lead_user.email],
        )

    def test_sliding_scale_review_list_ui(self):
        """Sliding scale review list should render modern queue cards."""
        self._login(self.lead_user)
        url = reverse("sliding_scale_review_list")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Sliding Scale Applications")
        self.assertContains(response, "Pending Review")
        self.assertContains(response, "Active Sliding Scales")

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_portal_settings_branding_logo_upload_valid_and_path_traversal(self):
        """Uploading logo validates image format and rejects path traversal or invalid files."""
        self._login(self.lead_user)
        url = reverse("portal_email_settings")

        # 1. Valid PNG upload
        img_byte_arr = io.BytesIO()
        img = Image.new("RGBA", (100, 100), (255, 0, 0, 0))
        img.save(img_byte_arr, format="PNG")
        img_byte_arr.seek(0)
        valid_file = SimpleUploadedFile(
            "logo.png", img_byte_arr.getvalue(), content_type="image/png"
        )

        resp = self.client.post(
            url,
            {
                "action": "update_branding",
                "organization_name": "Test Org",
                "logo_file": valid_file,
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, "Email branding &amp; template settings updated successfully."
        )
        self.assertIn("tab=branding", resp.redirect_chain[-1][0])

        # 2. Invalid / malicious non-image file with traversal attempts
        invalid_file = SimpleUploadedFile(
            "../../etc/passwd.png",
            b"not a valid image content",
            content_type="image/png",
        )
        resp_invalid = self.client.post(
            url,
            {
                "action": "update_branding",
                "organization_name": "Test Org",
                "logo_file": invalid_file,
            },
            follow=True,
        )
        self.assertEqual(resp_invalid.status_code, 200)
        self.assertContains(resp_invalid, "Invalid logo image file")
