from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from attendance.models import KioskConfig
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationInvitation,
    UserOrganizationMembership,
)
from programs.models import Enrollment, Group, Program, SlidingScale, Student, Team
from programs.views.portal_settings import (
    PortalGroupView,
    PortalSettingsView,
    PortalTeamView,
)


class PortalSettingsTenantIsolationTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="Settings Alpha",
            slug="settings-alpha",
            subdomain="settings-alpha",
        )
        self.beta = Organization.objects.create(
            name="Settings Beta",
            slug="settings-beta",
            subdomain="settings-beta",
        )
        self.alpha_program = Program.objects.create(
            organization=self.alpha,
            name="Alpha Program",
        )
        self.beta_program = Program.objects.create(
            organization=self.beta,
            name="Beta Program",
        )
        self.user = get_user_model().objects.create_user(
            username="settings-alpha-lead",
            email="settings-alpha-lead@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.alpha,
            role="LeadMentor",
            is_active=True,
        )
        self.host = "settings-alpha.localhost"
        scoped_login(
            self.client,
            self.user,
            organization=self.alpha,
            host=self.host,
        )
        self.alpha_team = Team.objects.create(
            organization=self.alpha,
            team_type="FRC",
            number=101,
            name="Alpha Team",
        )
        self.beta_team = Team.objects.create(
            organization=self.beta,
            team_type="FRC",
            number=202,
            name="Beta Team",
        )
        self.alpha_group = Group.objects.create(
            organization=self.alpha,
            program=self.alpha_program,
            name="Alpha Group",
        )
        self.beta_group = Group.objects.create(
            organization=self.beta,
            program=self.beta_program,
            name="Beta Group",
        )
        self.alpha_kiosk = KioskConfig.objects.create(
            organization=self.alpha,
            program=self.alpha_program,
            label="Alpha Kiosk",
        )
        self.beta_kiosk = KioskConfig.objects.create(
            organization=self.beta,
            program=self.beta_program,
            label="Beta Kiosk",
        )

    def post(self, route, data):
        return self.client.post(reverse(route), data, HTTP_HOST=self.host)

    def _settings_section_badge(self, response, section_key):
        return next(
            section["badge"]
            for group in response.context["settings_nav_groups"]
            for section in group["sections"]
            if section["key"] == section_key
        )

    def _create_lead_mentor_invitation(self, organization, email, status=None):
        return OrganizationInvitation.objects.create(
            organization=organization,
            email=email,
            role="LeadMentor",
            status=status or OrganizationInvitation.STATUS_PENDING,
            expires_at=timezone.now() + timedelta(days=14),
        )

    def _create_domain(self, organization, hostname, status=None):
        return OrganizationDomain.objects.create(
            organization=organization,
            hostname=hostname,
            status=status or OrganizationDomain.STATUS_PENDING_VERIFICATION,
            dns_verified_at=(
                timezone.now()
                if status == OrganizationDomain.STATUS_DNS_VERIFIED
                else None
            ),
        )

    def test_settings_page_lists_only_request_organization_records(self):
        teams_response = self.client.get(
            reverse("portal_settings"), {"tab": "teams"}, HTTP_HOST=self.host
        )
        groups_response = self.client.get(
            reverse("portal_settings"), {"tab": "groups"}, HTTP_HOST=self.host
        )
        kiosk_response = self.client.get(
            reverse("portal_settings"), {"tab": "kiosk_configs"}, HTTP_HOST=self.host
        )

        for response in (teams_response, groups_response, kiosk_response):
            self.assertEqual(response.status_code, 200)
        self.assertEqual(list(teams_response.context["teams"]), [self.alpha_team])
        self.assertEqual(list(groups_response.context["groups"]), [self.alpha_group])
        self.assertEqual(
            list(groups_response.context["programs"]), [self.alpha_program]
        )
        self.assertEqual(
            list(kiosk_response.context["kiosk_configs"]), [self.alpha_kiosk]
        )

    def test_sliding_scale_badge_counts_only_request_organization(self):
        alpha_student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Alpha",
            last_name="Student",
        )
        beta_student = Student.objects.create(
            organization=self.beta,
            legal_first_name="Beta",
            last_name="Student",
        )
        SlidingScale.objects.create(
            organization=self.alpha,
            student=alpha_student,
            status=SlidingScale.STATUS_PENDING,
        )
        SlidingScale.objects.create(
            organization=self.beta,
            student=beta_student,
            status=SlidingScale.STATUS_PENDING,
        )

        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        sliding_scale_section = next(
            section
            for group in response.context["settings_nav_groups"]
            for section in group["sections"]
            if section["key"] == "sliding_scale_settings"
        )
        self.assertEqual(sliding_scale_section["badge"], 1)

    def test_sliding_scale_badge_is_absent_when_zero(self):
        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._settings_section_badge(response, "sliding_scale_settings"), 0
        )
        self.assertNotContains(response, "Pending sliding-scale applications:")

    def test_lead_mentor_invitation_badge_counts_only_request_organization(self):
        self._create_lead_mentor_invitation(self.alpha, "alpha-invite@example.test")
        self._create_lead_mentor_invitation(self.beta, "beta-invite@example.test")
        self._create_lead_mentor_invitation(
            self.alpha,
            "accepted-invite@example.test",
            status=OrganizationInvitation.STATUS_ACCEPTED,
        )

        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._settings_section_badge(response, "lead_mentors"), 1)
        self.assertContains(response, "Unaccepted Lead Mentor invitations: ")

    def test_badges_are_available_on_other_settings_tabs(self):
        self._create_lead_mentor_invitation(self.alpha, "alpha-invite@example.test")
        self._create_domain(self.alpha, "alpha-pending.example.test")

        for tab in ("teams", "email"):
            response = self.client.get(
                reverse("portal_settings"), {"tab": tab}, HTTP_HOST=self.host
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["active_tab"], tab)
            self.assertEqual(self._settings_section_badge(response, "lead_mentors"), 1)
            self.assertEqual(
                self._settings_section_badge(response, "portal_address"), 1
            )

    def test_lead_mentor_invitation_badge_is_absent_when_zero(self):
        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._settings_section_badge(response, "lead_mentors"), 0)
        self.assertNotContains(response, "Unaccepted Lead Mentor invitations:")

    def test_lead_mentor_invitation_badge_denies_foreign_pending_rows(self):
        self._create_lead_mentor_invitation(self.beta, "beta-invite@example.test")

        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._settings_section_badge(response, "lead_mentors"), 0)
        self.assertNotContains(response, "Unaccepted Lead Mentor invitations:")

    def test_domain_verification_badge_counts_only_request_organization(self):
        self._create_domain(self.alpha, "alpha-pending.example.test")
        self._create_domain(self.beta, "beta-pending.example.test")
        self._create_domain(
            self.alpha,
            "alpha-verified.example.test",
            status=OrganizationDomain.STATUS_DNS_VERIFIED,
        )

        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._settings_section_badge(response, "portal_address"), 1)
        self.assertContains(response, "Domains awaiting DNS verification: ")

    def test_domain_verification_badge_is_absent_when_zero(self):
        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._settings_section_badge(response, "portal_address"), 0)
        self.assertNotContains(response, "Domains awaiting DNS verification:")

    def test_domain_verification_badge_denies_foreign_pending_rows(self):
        self._create_domain(self.beta, "beta-pending.example.test")

        response = self.client.get(reverse("portal_settings"), HTTP_HOST=self.host)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._settings_section_badge(response, "portal_address"), 0)
        self.assertNotContains(response, "Domains awaiting DNS verification:")

    def test_settings_badge_query_count_does_not_scale_with_pending_rows(self):
        with CaptureQueriesContext(connection) as empty_queries:
            empty_response = self.client.get(
                reverse("portal_settings"), HTTP_HOST=self.host
            )

        self.assertEqual(empty_response.status_code, 200)
        for index in range(5):
            self._create_lead_mentor_invitation(
                self.alpha, f"alpha-invite-{index}@example.test"
            )
            self._create_domain(self.alpha, f"alpha-pending-{index}.example.test")

        with CaptureQueriesContext(connection) as populated_queries:
            populated_response = self.client.get(
                reverse("portal_settings"), HTTP_HOST=self.host
            )

        self.assertEqual(populated_response.status_code, 200)
        self.assertEqual(len(populated_queries), len(empty_queries))

    def test_settings_and_actions_fail_closed_without_organization(self):
        request = RequestFactory().get(reverse("portal_settings"))
        request.user = self.user
        request.organization = None
        with self.assertRaises(Http404):
            PortalSettingsView().get(request)

        post_request = RequestFactory().post(
            reverse("portal_team"),
            {"action": "delete_team", "team_id": self.alpha_team.pk},
        )
        post_request.user = self.user
        post_request.organization = None
        with self.assertRaises(Http404):
            PortalTeamView().post(post_request)

        group_request = RequestFactory().post(
            reverse("portal_groups"),
            {"action": "delete_group", "group_id": self.alpha_group.pk},
        )
        group_request.user = self.user
        group_request.organization = None
        with self.assertRaises(Http404):
            PortalGroupView().post(group_request)

    def test_non_lead_member_cannot_change_settings_records(self):
        mentor = get_user_model().objects.create_user(
            username="settings-alpha-mentor",
            email="settings-alpha-mentor@example.test",
        )
        UserOrganizationMembership.objects.create(
            user=mentor,
            organization=self.alpha,
            role="Mentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            mentor,
            organization=self.alpha,
            host=self.host,
        )

        self.post(
            "portal_team",
            {"action": "delete_team", "team_id": self.alpha_team.pk},
        )

        self.assertTrue(Team.objects.filter(pk=self.alpha_team.pk).exists())

    def test_foreign_team_update_and_delete_are_denied(self):
        self.post(
            "portal_team",
            {
                "action": "update_team",
                "team_id": self.beta_team.pk,
                "team_type": "FRC",
                "number": "202",
                "name": "Tampered Beta Team",
                "color": "#ffffff",
            },
        )
        self.post(
            "portal_team",
            {"action": "delete_team", "team_id": self.beta_team.pk},
        )

        self.beta_team.refresh_from_db()
        self.assertEqual(self.beta_team.name, "Beta Team")
        self.assertTrue(Team.objects.filter(pk=self.beta_team.pk).exists())

    def test_foreign_group_update_and_delete_are_denied(self):
        self.post(
            "portal_groups",
            {
                "action": "update_group",
                "group_id": self.beta_group.pk,
                "name": "Tampered Beta Group",
                "color": "#ffffff",
            },
        )
        self.post(
            "portal_groups",
            {"action": "delete_group", "group_id": self.beta_group.pk},
        )

        self.beta_group.refresh_from_db()
        self.assertEqual(self.beta_group.name, "Beta Group")
        self.assertTrue(Group.objects.filter(pk=self.beta_group.pk).exists())

    def test_foreign_kiosk_toggle_and_delete_are_denied(self):
        self.post(
            "portal_kiosk",
            {
                "action": "toggle_kiosk_config",
                "kiosk_config_id": self.beta_kiosk.pk,
            },
        )
        self.post(
            "portal_kiosk",
            {
                "action": "delete_kiosk_config",
                "kiosk_config_id": self.beta_kiosk.pk,
            },
        )

        self.beta_kiosk.refresh_from_db()
        self.assertTrue(self.beta_kiosk.is_active)
        self.assertTrue(KioskConfig.objects.filter(pk=self.beta_kiosk.pk).exists())

    def test_add_actions_assign_local_owner_and_require_local_programs(self):
        self.client.raise_request_exception = False
        self.post(
            "portal_team",
            {
                "action": "add_team",
                "team_type": "FRC",
                "number": "303",
                "name": "New Alpha Team",
                "color": "#123456",
            },
        )
        self.post(
            "portal_groups",
            {
                "action": "add_group",
                "program_id": self.alpha_program.pk,
                "name": "New Alpha Group",
                "color": "#123456",
            },
        )
        self.post(
            "portal_kiosk",
            {
                "action": "add_kiosk_config",
                "program_id": self.alpha_program.pk,
                "label": "New Alpha Kiosk",
            },
        )

        self.assertTrue(
            Team.objects.filter(
                organization=self.alpha, team_type="FRC", number=303
            ).exists()
        )
        self.assertTrue(
            Group.objects.filter(
                organization=self.alpha,
                program=self.alpha_program,
                name="New Alpha Group",
            ).exists()
        )
        self.assertTrue(
            KioskConfig.objects.filter(
                organization=self.alpha,
                program=self.alpha_program,
                label="New Alpha Kiosk",
            ).exists()
        )

    def test_foreign_program_ids_are_rejected_for_program_children(self):
        self.client.raise_request_exception = False
        self.post(
            "portal_groups",
            {
                "action": "add_group",
                "program_id": self.beta_program.pk,
                "name": "Invalid Group",
                "color": "#123456",
            },
        )
        self.post(
            "portal_kiosk",
            {
                "action": "add_kiosk_config",
                "program_id": self.beta_program.pk,
                "label": "Invalid Kiosk",
            },
        )

        self.assertFalse(Group.objects.filter(name="Invalid Group").exists())
        self.assertFalse(KioskConfig.objects.filter(label="Invalid Kiosk").exists())

    def test_deleting_local_team_does_not_change_foreign_enrollment(self):
        beta_student = Student.objects.create(
            organization=self.beta,
            legal_first_name="Beta",
            last_name="Student",
        )
        enrollment = Enrollment.objects.create(
            organization=self.beta,
            student=beta_student,
            program=self.beta_program,
            team=self.alpha_team,
        )

        self.post(
            "portal_team",
            {"action": "delete_team", "team_id": self.alpha_team.pk},
        )

        self.assertTrue(Team.objects.filter(pk=self.alpha_team.pk).exists())
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.team_id, self.alpha_team.pk)

    def test_deleting_local_group_does_not_change_foreign_enrollment(self):
        beta_student = Student.objects.create(
            organization=self.beta,
            legal_first_name="Beta",
            last_name="Student",
        )
        enrollment = Enrollment.objects.create(
            organization=self.beta,
            student=beta_student,
            program=self.beta_program,
        )
        enrollment.groups.add(self.alpha_group)

        self.post(
            "portal_groups",
            {"action": "delete_group", "group_id": self.alpha_group.pk},
        )

        self.assertTrue(Group.objects.filter(pk=self.alpha_group.pk).exists())
        enrollment.refresh_from_db()
        self.assertSetEqual(
            set(enrollment.groups.values_list("pk", flat=True)),
            {self.alpha_group.pk},
        )
