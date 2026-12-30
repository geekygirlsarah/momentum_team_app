from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Enrollment, Program, Student, Team


class FirstStatusManagementTests(TestCase):
    def setUp(self):
        self.alpha = Organization.objects.create(
            name="FIRST Alpha", slug="first-alpha", subdomain="first-alpha"
        )
        self.beta = Organization.objects.create(
            name="FIRST Beta", slug="first-beta", subdomain="first-beta"
        )
        alpha_settings = dict(self.alpha.settings or {})
        alpha_settings.update(org_account_enabled=True, org_email_domain="example.test")
        self.alpha.settings = alpha_settings
        self.alpha.save(update_fields=["settings"])
        user_model = get_user_model()
        self.lead = user_model.objects.create_user(
            username="first-alpha-lead", email="lead@example.test"
        )
        UserOrganizationMembership.objects.create(
            user=self.lead,
            organization=self.alpha,
            role="LeadMentor",
            is_active=True,
        )
        self.mentor = user_model.objects.create_user(
            username="first-alpha-mentor", email="mentor@example.test"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor,
            organization=self.alpha,
            role="Mentor",
            is_active=True,
        )

        self.program = Program.objects.create(organization=self.alpha, name="FRC 2026")
        self.other_program = Program.objects.create(
            organization=self.alpha, name="FTC 2026"
        )
        self.foreign_program = Program.objects.create(
            organization=self.beta, name="Private FRC 2026"
        )
        self.team = Team.objects.create(
            organization=self.alpha, team_type="FRC", number=1234
        )
        self.other_team = Team.objects.create(
            organization=self.alpha, team_type="FTC", number=5678
        )
        self.foreign_team = Team.objects.create(
            organization=self.beta, team_type="FRC", number=9999
        )
        self.student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Ada",
            last_name="Lovelace",
        )
        self.other_student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Grace",
            last_name="Hopper",
        )
        self.foreign_student = Student.objects.create(
            organization=self.beta,
            legal_first_name="Private",
            last_name="Student",
        )
        self.enrollment = Enrollment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=self.student,
            team=self.team,
        )
        self.other_enrollment = Enrollment.objects.create(
            organization=self.alpha,
            program=self.other_program,
            student=self.student,
        )
        self.grace_enrollment = Enrollment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=self.other_student,
        )
        self.inactive_student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Inactive",
            last_name="Student",
        )
        self.inactive_enrollment = Enrollment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=self.inactive_student,
            active=False,
        )
        self.graduated_student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Graduated",
            last_name="Student",
            graduated=True,
        )
        self.graduated_enrollment = Enrollment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=self.graduated_student,
        )
        self.active_student = Student.objects.create(
            organization=self.alpha,
            legal_first_name="Zed",
            last_name="Active",
        )
        self.active_enrollment = Enrollment.objects.create(
            organization=self.alpha,
            program=self.program,
            student=self.active_student,
        )
        self.foreign_enrollment = Enrollment.objects.create(
            organization=self.beta,
            program=self.foreign_program,
            student=self.foreign_student,
        )
        self.url = reverse("first_status_management")
        self.host = "first-alpha.localhost"
        self._login_as(self.lead)

    def _login_as(self, user):
        scoped_login(
            self.client,
            user,
            organization=self.alpha,
            host=self.host,
            login_email=user.email,
        )

    def tenant_get(self, data=None):
        return self.client.get(self.url, data=data or {}, HTTP_HOST=self.host)

    def tenant_post(self, data):
        return self.client.post(self.url, data, HTTP_HOST=self.host)

    def test_anonymous_user_is_redirected(self):
        self.client.logout()

        response = self.tenant_get()

        self.assertEqual(response.status_code, 302)

    def test_selected_program_roster_is_scoped_to_its_enrollments(self):
        response = self.tenant_get({"program": self.program.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ada Lovelace")
        self.assertContains(response, "Grace Hopper")
        self.assertNotContains(response, "Private Student")
        self.assertNotContains(response, "Private FRC 2026")

    def test_registered_team_choices_are_scoped_and_default_to_program_team(self):
        response = self.tenant_get({"program": self.program.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["teams"], [self.team, self.other_team])
        enrollment = response.context["enrollments"][0]
        self.assertEqual(enrollment.first_registered_team_ids, [self.team.pk])
        self.assertContains(
            response,
            f'name="first_registered_teams_{self.enrollment.pk}" value="{self.team.pk}"',
            html=False,
        )
        self.assertContains(
            response,
            f'id="first-team-{self.enrollment.pk}-{self.team.pk}" checked',
            html=False,
        )
        self.assertContains(response, 'data-bs-auto-close="outside"')
        self.assertContains(response, str(self.other_team))
        self.assertNotContains(response, str(self.foreign_team))

    def test_inactive_students_are_sorted_last_and_labeled(self):
        response = self.tenant_get({"program": self.program.pk})

        self.assertEqual(response.status_code, 200)
        student_names = [
            enrollment.student.display_name
            for enrollment in response.context["enrollments"]
        ]
        self.assertEqual(
            student_names[:3], ["Ada Lovelace", "Grace Hopper", "Zed Active"]
        )
        self.assertEqual(
            set(student_names[3:]), {"Graduated Student", "Inactive Student"}
        )
        self.assertEqual(response.content.count(b">Inactive</span>"), 2)

    def test_roster_table_has_scroll_container_and_sticky_header_class(self):
        response = self.tenant_get({"program": self.program.pk})

        self.assertContains(
            response, 'class="table-responsive first-status-table-scroll"'
        )
        self.assertContains(response, 'class="table-light first-status-table-header"')

    def test_program_dropdown_groups_active_upcoming_and_past_with_toggle(self):
        today = timezone.now().date()
        upcoming_program = Program.objects.create(
            organization=self.alpha,
            name="Upcoming FIRST Program",
            start_date=today + timedelta(days=1),
            end_date=today + timedelta(days=30),
        )
        past_program = Program.objects.create(
            organization=self.alpha,
            name="Past FIRST Program",
            start_date=today - timedelta(days=30),
            end_date=today - timedelta(days=1),
        )

        response = self.tenant_get()

        self.assertEqual(response.status_code, 200)
        program_groups = response.context["program_groups"]
        self.assertIn(self.program, program_groups["active"])
        self.assertIn(upcoming_program, program_groups["upcoming"])
        self.assertIn(past_program, program_groups["past"])
        self.assertContains(response, '<optgroup label="Past / Archived Programs">')
        self.assertContains(response, "Show past &amp; archived programs")
        self.assertContains(response, "js-toggle-past-programs")

    def test_past_program_can_still_be_selected_directly(self):
        today = timezone.now().date()
        past_program = Program.objects.create(
            organization=self.alpha,
            name="Past FIRST Program",
            start_date=today - timedelta(days=30),
            end_date=today - timedelta(days=1),
        )

        response = self.tenant_get({"program": past_program.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_program"], past_program)
        self.assertContains(response, f'value="{past_program.pk}" selected')
        self.assertContains(response, "js-toggle-past-programs")

    def test_bulk_changes_apply_only_to_the_selected_program_enrollments(self):
        response = self.tenant_post(
            {
                "program": self.program.pk,
                "first_has_account": [str(self.enrollment.pk)],
                "first_signed_cr": [str(self.enrollment.pk)],
                f"first_registered_teams_{self.enrollment.pk}": [str(self.team.pk)],
            }
        )

        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.other_enrollment.refresh_from_db()
        self.assertTrue(self.enrollment.first_has_account)
        self.assertFalse(self.enrollment.first_attached_to_parent_account)
        self.assertTrue(self.enrollment.first_signed_cr)
        self.assertEqual(self.enrollment.first_registered_teams, "FRC 1234")
        self.assertFalse(self.other_enrollment.first_has_account)
        self.assertFalse(self.other_enrollment.first_signed_cr)

    def test_multiple_registered_teams_can_be_selected(self):
        response = self.tenant_post(
            {
                "program": self.program.pk,
                f"first_registered_teams_{self.enrollment.pk}": [
                    str(self.team.pk),
                    str(self.other_team.pk),
                ],
            }
        )

        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.first_registered_teams, "FRC 1234, FTC 5678")

        response = self.tenant_get({"program": self.program.pk})
        enrollment = response.context["enrollments"][0]
        self.assertEqual(
            enrollment.first_registered_team_ids,
            [self.team.pk, self.other_team.pk],
        )

    def test_explicitly_empty_registered_teams_do_not_default_again(self):
        response = self.tenant_post({"program": self.program.pk})

        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.first_registered_teams, "None")

        response = self.tenant_get({"program": self.program.pk})
        enrollment = response.context["enrollments"][0]
        self.assertEqual(enrollment.first_registered_team_ids, [])

    def test_legacy_team_number_selects_matching_configured_team(self):
        self.enrollment.first_registered_teams = "1234"
        self.enrollment.save(update_fields=["first_registered_teams"])

        response = self.tenant_get({"program": self.program.pk})

        enrollment = response.context["enrollments"][0]
        self.assertEqual(enrollment.first_registered_team_ids, [self.team.pk])

    def test_foreign_team_registration_is_rejected_without_writes(self):
        response = self.tenant_post(
            {
                "program": self.program.pk,
                "first_has_account": [str(self.enrollment.pk)],
                f"first_registered_teams_{self.enrollment.pk}": [
                    str(self.foreign_team.pk)
                ],
            }
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Select registered teams from your portal settings."
        )
        self.enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.first_has_account)
        self.assertEqual(self.enrollment.first_registered_teams, "")

    def test_unchecking_a_status_clears_it_for_the_selected_program(self):
        self.enrollment.first_has_account = True
        self.enrollment.save(update_fields=["first_has_account"])

        response = self.tenant_post({"program": self.program.pk})

        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.first_has_account)

    def test_overlong_registered_team_list_is_rejected_without_writes(self):
        teams = [
            Team.objects.create(
                organization=self.alpha,
                team_type="FRC",
                number=2000 + index,
            )
            for index in range(25)
        ]
        response = self.tenant_post(
            {
                "program": self.program.pk,
                "first_has_account": [str(self.enrollment.pk)],
                f"first_registered_teams_{self.enrollment.pk}": [
                    str(team.pk) for team in teams
                ],
            }
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "200 characters or fewer")
        self.enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.first_has_account)
        self.assertEqual(self.enrollment.first_registered_teams, "")

    def test_non_lead_mentor_cannot_view_or_change_statuses(self):
        self._login_as(self.mentor)

        get_response = self.tenant_get({"program": self.program.pk})
        self.assertEqual(get_response.status_code, 302)

        response = self.tenant_post(
            {
                "program": self.program.pk,
                "first_has_account": [str(self.enrollment.pk)],
            }
        )

        self.assertEqual(response.status_code, 302)
        self.enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.first_has_account)

    def test_foreign_program_cannot_be_viewed_or_updated(self):
        response = self.tenant_get({"program": self.foreign_program.pk})
        self.assertNotEqual(response.status_code, 200)

        post_response = self.tenant_post(
            {
                "program": self.foreign_program.pk,
                "first_has_account": [str(self.foreign_enrollment.pk)],
            }
        )
        self.assertNotEqual(post_response.status_code, 200)
        self.tenant_post(
            {
                "program": self.program.pk,
                "first_has_account": [str(self.foreign_enrollment.pk)],
            }
        )
        self.enrollment.refresh_from_db()
        self.foreign_enrollment.refresh_from_db()
        self.assertFalse(self.enrollment.first_has_account)
        self.assertFalse(self.foreign_enrollment.first_has_account)

    def test_student_profile_shows_program_specific_statuses(self):
        self.enrollment.first_has_account = True
        self.enrollment.first_attached_to_parent_account = True
        self.enrollment.first_signed_cr = True
        self.enrollment.first_registered_teams = "1234"
        self.enrollment.save()
        self._login_as(self.lead)

        response = self.client.get(
            reverse("student_detail", args=[self.student.pk]),
            HTTP_HOST=self.host,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "FIRST Status by Program")
        self.assertContains(response, "FRC 2026")
        self.assertContains(response, "Registered teams")
        self.assertContains(response, "1234")

    def test_first_status_fields_are_owned_by_enrollment_not_student(self):
        student_fields = {field.name for field in Student._meta.fields}
        enrollment_fields = {field.name for field in Enrollment._meta.fields}

        for field in (
            "first_has_account",
            "first_attached_to_parent_account",
            "first_signed_cr",
            "first_registered_teams",
        ):
            with self.subTest(field=field):
                self.assertNotIn(field, student_fields)
                self.assertIn(field, enrollment_fields)
