"""Team and program-group management tests."""

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from audit.events import AuditEvent
from audit.models import AuditLog
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Enrollment,
)
from programs.models import Group as ProgramGroup
from programs.models import (
    Program,
    ProgramFeature,
    Student,
    Team,
)


def _add_lead_mentor_membership(user):
    UserOrganizationMembership.objects.create(
        user=user,
        organization=Organization.objects.get(subdomain="gos"),
        role="LeadMentor",
        is_active=True,
    )


def _scoped_lead_mentor_login(client, user, organization):
    if not user.email:
        user.email = f"{user.username}@example.com"
        user.save(update_fields=["email"])
    organization_settings = dict(organization.settings or {})
    organization_settings.update(
        org_account_enabled=True, org_email_domain="example.com"
    )
    organization.settings = organization_settings
    organization.save(update_fields=["settings"])
    UserOrganizationMembership.objects.get_or_create(
        user=user,
        organization=organization,
        role="LeadMentor",
        defaults={"is_active": True},
    )
    scoped_login(
        client,
        user,
        organization=organization,
        login_email=user.email,
    )


class TeamSettingsTests(TestCase):
    def setUp(self):
        self.password = "password"  # nosec B105
        self.organization = Organization.objects.get(subdomain="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.user = User.objects.create_user(
            username="admin", password=self.password, email="admin@example.com"
        )
        self.lead_mentor_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(self.lead_mentor_group)
        _add_lead_mentor_membership(self.user)
        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            login_email=self.user.email,
        )

    def test_settings_page_accessible(self):
        url = reverse("portal_settings")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "programs/settings.html")

    def test_add_team(self):
        url = reverse("portal_team")
        resp = self.client.post(
            url,
            {
                "action": "add_team",
                "team_type": "FRC",
                "number": "3054",
                "name": "Girls of Steel",
                "color": "#ff0000",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            Team.objects.filter(
                team_type="FRC", number=3054, name="Girls of Steel"
            ).exists()
        )
        team = Team.objects.get(team_type="FRC", number=3054)
        self.assertEqual(team.color, "#ff0000")
        self.assertEqual(team.name, "Girls of Steel")

    def test_update_team(self):
        team = Team.objects.create(
            team_type="FTC", number=9820, name="Original Name", color="#0000ff"
        )
        url = reverse("portal_team")
        resp = self.client.post(
            url,
            {
                "action": "update_team",
                "team_id": team.id,
                "team_type": "FTC",
                "number": "9820",
                "name": "New Name",
                "color": "#00ff00",
            },
        )
        self.assertEqual(resp.status_code, 302)
        team.refresh_from_db()
        self.assertEqual(team.color, "#00ff00")
        self.assertEqual(team.name, "New Name")

    def test_delete_team(self):
        team = Team.objects.create(
            team_type="FLL_CHALLENGE", number=1234, color="#0000ff"
        )
        url = reverse("portal_team")
        resp = self.client.post(url, {"action": "delete_team", "team_id": team.id})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Team.objects.filter(id=team.id).exists())

    def test_assign_team_to_student_in_program(self):
        program = Program.objects.create(name="Summer 2025")
        student = Student.objects.create(legal_first_name="Test", last_name="Student")
        enrollment = Enrollment.objects.create(program=program, student=student)
        team = Team.objects.create(team_type="FRC", number=3054, color="#ff0000")
        url = reverse("program_enrollment_update", args=[program.pk])
        resp = self.client.post(
            url, {"enrollment_id": enrollment.id, "team_id": team.id}
        )
        self.assertEqual(resp.status_code, 302)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.team, team)

    def test_attendance_import_program_option_includes_date_range(self):
        attendance_feature, _ = ProgramFeature.objects.get_or_create(
            key="attendance", defaults={"name": "Attendance"}
        )
        program = Program.objects.create(
            name="Build Season",
            start_date="2026-01-10",
            end_date="2026-04-20",
        )
        program.features.add(attendance_feature)
        resp = self.client.get(reverse("portal_settings") + "?tab=imports")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp,
            f'<option value="{program.id}">Build Season (2026-01-10 - 2026-04-20)</option>',
            html=True,
        )


class AssignmentTests(TestCase):
    def setUp(self):
        self.password = "test_pass_123"  # nosec B105
        self.user = User.objects.create_user(
            username="leadmentor",
            password=self.password,
            email="leadmentor@example.com",
        )
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(self.lead_group)
        _add_lead_mentor_membership(self.user)
        _scoped_lead_mentor_login(
            self.client, self.user, Organization.objects.get(subdomain="gos")
        )
        self.program = Program.objects.create(name="FLL 2025")
        self.student1 = Student.objects.create(
            legal_first_name="Alex", last_name="Smith"
        )
        self.student2 = Student.objects.create(
            legal_first_name="Bob", last_name="Jones"
        )
        self.enrollment1 = Enrollment.objects.create(
            student=self.student1, program=self.program
        )
        self.enrollment2 = Enrollment.objects.create(
            student=self.student2, program=self.program
        )
        self.assignment_group = ProgramGroup.objects.create(
            name="Chassis",
            program=self.program,
            organization=self.program.organization,
        )
        self.enrollment1.groups.add(self.assignment_group)
        self.team = Team.objects.create(
            team_type="FLL_CHALLENGE", number=123, name="Cool Bots"
        )

    def test_assignment_page_get(self):
        url = reverse("program_assignment", args=[self.program.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.student1.last_name)
        self.assertContains(response, self.student2.last_name)
        self.assertContains(response, self.team.name)
        self.assertContains(response, self.assignment_group.name)

    def test_bulk_assign_team(self):
        url = reverse("program_assignment", args=[self.program.id])
        data = {
            "assignment_type": "team",
            "target_id": self.team.id,
            "student_ids": [self.student1.id, self.student2.id],
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.enrollment1.refresh_from_db()
        self.enrollment2.refresh_from_db()
        self.assertEqual(self.enrollment1.team, self.team)
        self.assertEqual(self.enrollment2.team, self.team)

    def test_bulk_unassign_team(self):
        self.enrollment1.team = self.team
        self.enrollment1.save()
        url = reverse("program_assignment", args=[self.program.id])
        data = {
            "assignment_type": "team",
            "target_id": "",
            "student_ids": [self.student1.id],
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.enrollment1.refresh_from_db()
        self.assertIsNone(self.enrollment1.team)

    def test_bulk_group_assignment_adds_multiple_groups_without_removing_existing(self):
        existing_group = ProgramGroup.objects.create(
            name="Existing",
            program=self.program,
            organization=self.program.organization,
        )
        new_groups = [
            ProgramGroup.objects.create(
                name=name, program=self.program, organization=self.program.organization
            )
            for name in ("Build", "Outreach")
        ]
        self.enrollment1.groups.add(existing_group)

        response = self.client.post(
            reverse("program_assignment", args=[self.program.pk]),
            {
                "assignment_type": "group",
                "target_id": [str(group.pk) for group in new_groups],
                "student_ids": [str(self.student1.pk)],
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [message.message for message in response.context["messages"]],
            ["Added Build, Outreach to 1 student(s)."],
        )
        self.enrollment1.refresh_from_db()
        self.assertSetEqual(
            set(self.enrollment1.groups.values_list("pk", flat=True)),
            {
                self.assignment_group.pk,
                existing_group.pk,
                *(group.pk for group in new_groups),
            },
        )
        audit = AuditLog.objects.get(
            event=AuditEvent.ENROLLMENT_CHANGED,
            resource_type="Enrollment",
            resource_id=str(self.enrollment1.pk),
        )
        self.assertEqual(
            audit.before,
            {"group_ids": sorted([self.assignment_group.pk, existing_group.pk])},
        )
        self.assertEqual(
            audit.after,
            {
                "group_ids": sorted(
                    [
                        self.assignment_group.pk,
                        existing_group.pk,
                        *(g.pk for g in new_groups),
                    ]
                )
            },
        )

    def test_bulk_unassign_groups_clears_all_groups(self):
        added_group = ProgramGroup.objects.create(
            name="Build",
            program=self.program,
            organization=self.program.organization,
        )
        self.enrollment1.groups.add(added_group)
        response = self.client.post(
            reverse("program_assignment", args=[self.program.pk]),
            {
                "assignment_type": "group",
                "target_id": "",
                "student_ids": [str(self.student1.pk)],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.enrollment1.groups.exists())
        audit = AuditLog.objects.get(
            event=AuditEvent.ENROLLMENT_CHANGED,
            resource_type="Enrollment",
            resource_id=str(self.enrollment1.pk),
        )
        self.assertEqual(
            audit.before,
            {"group_ids": sorted([self.assignment_group.pk, added_group.pk])},
        )
        self.assertEqual(audit.after, {"group_ids": []})

    def test_single_enrollment_group_changes_are_audited(self):
        selected_group = ProgramGroup.objects.create(
            name="Outreach",
            program=self.program,
            organization=self.program.organization,
        )
        response = self.client.post(
            reverse("program_enrollment_update", args=[self.program.pk]),
            {
                "enrollment_id": self.enrollment1.pk,
                "group_ids": [str(selected_group.pk)],
            },
        )
        self.assertEqual(response.status_code, 302)

        audit = AuditLog.objects.get(
            event=AuditEvent.ENROLLMENT_CHANGED,
            resource_type="Enrollment",
            resource_id=str(self.enrollment1.pk),
        )
        self.assertEqual(audit.before, {"group_ids": [self.assignment_group.pk]})
        self.assertEqual(audit.after, {"group_ids": [selected_group.pk]})

    def test_bulk_group_assignment_rejects_group_from_another_program(self):
        other_program = Program.objects.create(name="Other Program")
        other_group = ProgramGroup.objects.create(
            name="Private Group",
            program=other_program,
            organization=other_program.organization,
        )
        response = self.client.post(
            reverse("program_assignment", args=[self.program.pk]),
            {
                "assignment_type": "group",
                "target_id": [str(other_group.pk)],
                "student_ids": [str(self.student1.pk)],
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertSetEqual(
            set(self.enrollment1.groups.values_list("pk", flat=True)),
            {self.assignment_group.pk},
        )
        self.assertContains(response, "not in this program")

    def test_single_enrollment_can_be_assigned_multiple_groups(self):
        groups = [
            ProgramGroup.objects.create(
                name=name,
                program=self.program,
                organization=self.program.organization,
            )
            for name in ("Mechanical", "Outreach")
        ]
        response = self.client.post(
            reverse("program_enrollment_update", args=[self.program.pk]),
            {
                "enrollment_id": self.enrollment1.pk,
                "group_ids": [str(group.pk) for group in groups],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertSetEqual(
            set(self.enrollment1.groups.values_list("pk", flat=True)),
            {group.pk for group in groups},
        )

    def test_bulk_unassign_no_students_selected(self):
        url = reverse("program_assignment", args=[self.program.id])
        data = {
            "assignment_type": "team",
            "target_id": "",
            "student_ids": [],
        }
        response = self.client.post(url, data, follow=True)
        self.assertEqual(response.status_code, 200)
        messages_list = list(response.context["messages"])
        self.assertTrue(any("No students selected" in str(m) for m in messages_list))

    def test_assignment_page_students_sorted_by_display_name(self):
        # Create a fresh program and students in non-alphabetical order
        program = Program.objects.create(name="Sorting Test Program")
        s_zach = Student.objects.create(legal_first_name="Zach", last_name="Adams")
        s_beth = Student.objects.create(
            legal_first_name="Alice",
            preferred_first_name="Beth",
            last_name="Clark",
        )
        s_charlie = Student.objects.create(
            legal_first_name="Charlie", last_name="Brown"
        )
        s_aaron = Student.objects.create(legal_first_name="Aaron", last_name="Davis")

        # Inactive students
        s_zoe = Student.objects.create(legal_first_name="Zoe", last_name="Taylor")
        s_adam = Student.objects.create(legal_first_name="Adam", last_name="Wilson")

        # Active enrollments created in ID order: Zach, Beth, Charlie, Aaron
        Enrollment.objects.create(student=s_zach, program=program, active=True)
        Enrollment.objects.create(student=s_beth, program=program, active=True)
        Enrollment.objects.create(student=s_charlie, program=program, active=True)
        Enrollment.objects.create(student=s_aaron, program=program, active=True)

        # Inactive enrollments in ID order: Zoe, Adam
        Enrollment.objects.create(student=s_zoe, program=program, active=False)
        Enrollment.objects.create(student=s_adam, program=program, active=False)

        url = reverse("program_assignment", args=[program.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        active_enrollments = list(response.context["active_enrollments"])
        self.assertEqual(
            [e.student.display_name for e in active_enrollments],
            ["Aaron Davis", "Beth Clark", "Charlie Brown", "Zach Adams"],
        )

        inactive_enrollments = list(response.context["inactive_enrollments"])
        self.assertEqual(
            [e.student.display_name for e in inactive_enrollments],
            ["Adam Wilson", "Zoe Taylor"],
        )


class GroupBadgeRenderingTests(TestCase):
    """Team and program-group badges render on student-facing pages."""

    def setUp(self):
        self.password = "password"  # nosec B105
        self.organization = Organization.objects.get(subdomain="gos")
        self.program = Program.objects.create(
            name="Badge Program", organization=self.organization
        )
        self.user = User.objects.create_user(
            username="badgeadmin", password=self.password, email="admin@example.com"
        )
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(self.lead_group)
        _scoped_lead_mentor_login(self.client, self.user, self.organization)
        self.team = Team.objects.create(
            team_type="FRC", number=1, name="Steel", color="#c1121f"
        )
        self.build_group = ProgramGroup.objects.create(
            name="Build Crew",
            program=self.program,
            organization=self.program.organization,
            color="#2a9d8f",
        )
        self.drivetrain_group = ProgramGroup.objects.create(
            name="Drivetrain",
            program=self.program,
            organization=self.program.organization,
            color="#3a86ff",
        )
        self.student = Student.objects.create(
            legal_first_name="Ada", last_name="Lovelace"
        )
        self.enrollment = Enrollment.objects.create(
            student=self.student,
            program=self.program,
            active=True,
            team=self.team,
        )
        self.enrollment.groups.add(self.build_group, self.drivetrain_group)

    def test_photo_grid_shows_group_badges(self):
        url = reverse("program_student_photos", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "FRC 1 Steel")
        self.assertContains(response, "Build Crew")
        self.assertContains(response, "Drivetrain")
        self.assertContains(response, "team-badge")
        self.assertContains(response, "group-badge")

    def test_program_detail_shows_group_badges(self):
        url = reverse("program_detail", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "FRC 1 Steel")
        self.assertContains(response, "Build Crew")
        self.assertContains(response, "Drivetrain")
