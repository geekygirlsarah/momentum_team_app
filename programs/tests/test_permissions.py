"""Comprehensive permission tests: object-level access, program-scoped
permissions, finance permissions, mentor adult access, role protection,
portal permissions updates, and get_user_role."""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    RolePermission,
    Student,
)
from programs.permission_views import can_user_read


class ProfilePermissionsTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.student_user = User.objects.create_user(
            username="student_user", email="student@example.com"
        )
        self.student = Student.objects.create(
            organization=self.organization,
            user=self.student_user,
            preferred_first_name="Student",
            last_name="One",
            personal_email="student@example.com",
        )
        self.other_student_user = User.objects.create_user(
            username="other_student",
            email="other-student@example.com",
        )
        self.other_student = Student.objects.create(
            organization=self.organization,
            user=self.other_student_user,
            preferred_first_name="Other",
            last_name="Student",
        )
        self.parent_user = User.objects.create_user(
            username="parent_user",
            email="parent@example.com",
        )
        self.parent = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="One",
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent, student=self.student, relationship_to_student="parent"
        )
        self.other_parent_user = User.objects.create_user(
            username="other_parent",
            email="other-parent@example.com",
        )
        self.other_parent = Adult.objects.create(
            organization=self.organization,
            user=self.other_parent_user,
            legal_first_name="Other",
            last_name="Parent",
            is_parent=True,
        )
        self.mentor_user = User.objects.create_user(
            username="mentor_user",
            email="mentor@example.com",
        )
        self.mentor = Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="One",
            is_mentor=True,
        )
        self.alumni_user = User.objects.create_user(
            username="alumni_user",
            email="alumni@example.com",
        )
        self.alumni = Adult.objects.create(
            organization=self.organization,
            user=self.alumni_user,
            legal_first_name="Alumni",
            last_name="One",
            is_alumni=True,
            student_record=self.other_student,
        )
        self.lead_mentor_user = User.objects.create_user(
            username="lead_mentor",
            email="lead@example.com",
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor_user.groups.add(lead_group)
        RolePermission.objects.update_or_create(
            role="Student",
            section="student_info",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Student",
            section="parents_emergency",
            defaults={"can_read": True, "can_write": False},
        )
        RolePermission.objects.update_or_create(
            role="Parent",
            section="student_info",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Parent",
            section="adult_info",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Mentor",
            section="adult_info",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Alumni",
            section="adult_info",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Alumni",
            section="student_info",
            defaults={"can_read": True, "can_write": True},
        )
        self.change_student_perm = Permission.objects.get(codename="change_student")
        self.change_adult_perm = Permission.objects.get(codename="change_adult")
        self.lead_mentor_user.user_permissions.add(
            self.change_student_perm, self.change_adult_perm
        )

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_student_can_view_own_profile(self):
        self._login_as(self.student_user, "Student")
        url = reverse("student_detail", args=[self.student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student One")

    def test_student_cannot_view_other_student_profile(self):
        self._login_as(self.student_user, "Student")
        url = reverse("student_detail", args=[self.other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_student_can_edit_own_profile(self):
        self.student_user.user_permissions.add(self.change_student_perm)
        self._login_as(self.student_user, "Student")
        url = reverse("student_edit", args=[self.student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "To add, remove, or modify parent/guardian relationships and emergency contacts, please reach out to team leadership",
        )
        self.assertContains(response, "mailto:leads@girlsofsteelrobotics.org")

    def test_student_editing_own_profile_cannot_remove_parents(self):
        self.student.primary_contact = self.parent
        self.student.save()
        self.student_user.user_permissions.add(self.change_student_perm)
        self._login_as(self.student_user, "Student")
        url = reverse("student_edit", args=[self.student.pk])
        post_data = {
            "legal_first_name": "Student",
            "preferred_first_name": "Stew",
            "last_name": "One",
            "date_of_birth": "2008-01-01",
            "parents": [],
            "primary_contact": "",
            "secondary_contact": "",
        }
        response = self.client.post(url, post_data)
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.preferred_first_name, "Stew")
        self.assertEqual(self.student.primary_contact, self.parent)
        self.assertIn(self.parent, self.student.adults.all())

    def test_student_cannot_edit_other_student_profile(self):
        self.student_user.user_permissions.add(self.change_student_perm)
        self._login_as(self.student_user, "Student")
        url = reverse("student_edit", args=[self.other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_parent_can_view_own_profile(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("adult_detail", args=[self.parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_cannot_view_other_adult_profile(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("adult_detail", args=[self.other_parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_parent_can_edit_own_profile(self):
        self.parent_user.user_permissions.add(self.change_adult_perm)
        self._login_as(self.parent_user, "Parent")
        url = reverse("parent_edit", args=[self.parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "To link or unlink students from your profile, please reach out to team leadership",
        )
        self.assertContains(response, "mailto:leads@girlsofsteelrobotics.org")

    def test_lead_mentor_editing_student_sees_editable_parents_fields(self):
        self._login_as(self.lead_mentor_user, "LeadMentor")
        url = reverse("student_edit", args=[self.student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response,
            "To add, remove, or modify parent/guardian relationships and emergency contacts, please reach out to team leadership",
        )

    def test_parent_cannot_edit_other_adult_profile(self):
        self.parent_user.user_permissions.add(self.change_adult_perm)
        self._login_as(self.parent_user, "Parent")
        url = reverse("parent_edit", args=[self.other_parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_parent_can_view_linked_student(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_detail", args=[self.student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_cannot_view_unlinked_student(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_detail", args=[self.other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_mentor_can_view_own_profile(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("adult_detail", args=[self.mentor.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_mentor_cannot_view_other_adult_profile(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("adult_detail", args=[self.other_parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_alumni_can_view_own_profile(self):
        self._login_as(self.alumni_user, "Alumni")
        url = reverse("adult_detail", args=[self.alumni.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_alumni_cannot_view_other_adult_profile(self):
        self._login_as(self.alumni_user, "Alumni")
        url = reverse("adult_detail", args=[self.parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_alumni_can_view_own_student_record(self):
        self._login_as(self.alumni_user, "Alumni")
        url = reverse("student_detail", args=[self.other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_lead_mentor_can_view_any_profile(self):
        self._login_as(self.lead_mentor_user, "LeadMentor")
        url = reverse("student_detail", args=[self.student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        url = reverse("adult_detail", args=[self.parent.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_student_list_is_filtered_for_parent(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_list")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student One")
        self.assertNotContains(response, "Other Student")

    def test_student_list_is_filtered_for_student(self):
        self._login_as(self.student_user, "Student")
        url = reverse("student_list")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student One")
        self.assertNotContains(response, "Other Student")

    def test_emergency_contacts_is_filtered_for_parent(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_emergency_contacts")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Student One")
        self.assertNotContains(response, "Other Student")

    def test_background_checks_read_only_for_non_lead_mentors(self):
        from programs.permission_views import can_user_write

        RolePermission.objects.update_or_create(
            role="Parent",
            section="background_checks",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Mentor",
            section="background_checks",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Alumni",
            section="background_checks",
            defaults={"can_read": True, "can_write": True},
        )
        RolePermission.objects.update_or_create(
            role="Student",
            section="background_checks",
            defaults={"can_read": True, "can_write": True},
        )
        # Parents/mentors/alumni/students can never write background checks,
        # even for their own profiles or children, even if can_write is set.
        self.assertFalse(
            can_user_write(self.parent_user, "background_checks", self.student)
        )
        self.assertFalse(
            can_user_write(self.parent_user, "background_checks", self.parent)
        )
        self.assertFalse(
            can_user_write(self.mentor_user, "background_checks", self.mentor)
        )
        self.assertFalse(
            can_user_write(self.student_user, "background_checks", self.student)
        )
        self.assertFalse(
            can_user_write(self.alumni_user, "background_checks", self.alumni)
        )

    def test_lead_mentor_can_write_background_checks(self):
        from programs.permission_views import can_user_write

        self.assertTrue(
            can_user_write(self.lead_mentor_user, "background_checks", self.student)
        )
        self.assertTrue(
            can_user_write(self.lead_mentor_user, "background_checks", self.parent)
        )


class ParentStudentEditTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.parent_user = User.objects.create_user(
            username="parent_user",
            email="parent@example.com",
        )
        self.parent_adult = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="One",
            is_parent=True,
        )
        self.child = Student.objects.create(
            organization=self.organization, legal_first_name="Child", last_name="One"
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult,
            student=self.child,
            relationship_to_student="parent",
        )
        self.other_student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Other",
            last_name="Student",
        )
        RolePermission.objects.update_or_create(
            role="Parent",
            section="student_info",
            defaults={"can_read": True, "can_write": False},
        )

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_parent_can_view_child_detail(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_detail", args=[self.child.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_cannot_view_other_student_detail(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_detail", args=[self.other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_parent_can_edit_child_student_even_if_can_write_is_false(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_edit", args=[self.child.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_can_edit_child_student_if_can_write_is_true(self):
        RolePermission.objects.filter(role="Parent", section="student_info").update(
            can_write=True
        )
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_edit", args=[self.child.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_cannot_edit_other_student_even_if_can_write_is_true(self):
        RolePermission.objects.filter(role="Parent", section="student_info").update(
            can_write=True
        )
        self._login_as(self.parent_user, "Parent")
        url = reverse("student_edit", args=[self.other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_parent_cannot_write_background_checks_for_own_child(self):
        from programs.permission_views import can_user_write

        RolePermission.objects.update_or_create(
            role="Parent",
            section="background_checks",
            defaults={"can_read": True, "can_write": True},
        )
        self.assertFalse(
            can_user_write(self.parent_user, "background_checks", self.child)
        )

    def test_parent_cannot_write_background_checks_for_own_adult_profile(self):
        from programs.permission_views import can_user_write

        RolePermission.objects.update_or_create(
            role="Parent",
            section="background_checks",
            defaults={"can_read": True, "can_write": True},
        )
        self.assertFalse(
            can_user_write(self.parent_user, "background_checks", self.parent_adult)
        )


class StudentEditUpdatesExistingRecordTest(TestCase):
    """Editing a Student via StudentUpdateView must update the existing record."""

    def setUp(self):
        self.organization = Organization.objects.get(
            subdomain=settings.DEFAULT_ORGANIZATION_SLUG
        )
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.user = User.objects.create_user(
            username="staff",
            email="staff@example.com",
        )
        perm = Permission.objects.get(codename="change_student")
        self.user.user_permissions.add(perm)
        group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(group)
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            login_email=self.user.email,
        )
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Jane",
            last_name="SMITH",
            date_of_birth=timezone.datetime(2008, 5, 15).date(),
        )

    def test_edit_updates_existing_student_not_creates_new(self):
        url = reverse("student_edit", args=[self.student.pk])
        data = {
            "legal_first_name": "Jane",
            "last_name": "Smith",
            "date_of_birth": "2008-05-15",
        }
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 302)
        self.assertRedirects(resp, reverse("student_detail", args=[self.student.pk]))
        self.assertEqual(Student.objects.count(), 1)
        self.student.refresh_from_db()
        self.assertEqual(self.student.last_name, "Smith")

    def test_edit_all_caps_last_name_updates_in_place(self):
        original_pk = self.student.pk
        url = reverse("student_edit", args=[self.student.pk])
        data = {
            "legal_first_name": "Jane",
            "last_name": "SMITH",
            "date_of_birth": "2008-05-15",
        }
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Student.objects.count(), 1)
        self.assertEqual(Student.objects.first().pk, original_pk)


class ApplicationConversionDeduplicatesStudentTest(TestCase):
    """Application conversion must not create a duplicate Student."""

    def setUp(self):
        self.program = Program.objects.create(name="Robotics 2026")
        self.existing_student = Student.objects.create(
            legal_first_name="Jane",
            last_name="SMITH",
            date_of_birth=timezone.datetime(2008, 5, 15).date(),
        )

    def _make_application(self, last_name):
        from applications.models import Application

        app = Application.objects.create(
            email="jane.smith.applicant@example.com",
            program=self.program,
            applicant_type=Application.Type.STUDENT,
            status=Application.Status.APPROVED_SIGNED,
            data={
                "step5-student": {
                    "legal_first_name": "Jane",
                    "last_name": last_name,
                    "date_of_birth": "2008-05-15",
                    "personal_email": "different@example.com",
                },
            },
        )
        return app

    def test_conversion_matches_existing_student_case_insensitive(self):
        from applications.services import convert_application_to_student

        app = self._make_application("Smith")
        result = convert_application_to_student(app)
        self.assertEqual(Student.objects.count(), 1)
        self.assertEqual(result.pk, self.existing_student.pk)

    def test_conversion_does_not_create_duplicate_for_all_caps_name(self):
        from applications.services import convert_application_to_student

        app = self._make_application("SMITH")
        result = convert_application_to_student(app)
        self.assertEqual(Student.objects.count(), 1)
        self.assertEqual(result.pk, self.existing_student.pk)


class ProgramPermissionTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(
            subdomain=settings.DEFAULT_ORGANIZATION_SLUG
        )
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.lead_mentor_user = User.objects.create_user(
            username="lead_mentor",
            email="lead@example.com",
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor_user.groups.add(lm_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor_user,
            organization=Organization.objects.get(
                subdomain=settings.DEFAULT_ORGANIZATION_SLUG
            ),
            role="LeadMentor",
            is_active=True,
        )
        self.mentor_user = User.objects.create_user(
            username="mentor_user",
            email="mentor@example.com",
        )
        self.mentor_adult = Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )
        self.parent_user = User.objects.create_user(
            username="parent_user",
            email="parent@example.com",
        )
        self.parent_adult = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="User",
            is_parent=True,
        )
        self.student_user = User.objects.create_user(
            username="student_user",
            email="student@example.com",
        )
        self.student_profile = Student.objects.create(
            organization=self.organization,
            user=self.student_user,
            preferred_first_name="Student",
            last_name="User",
        )
        today = timezone.now().date()
        self.active_program = Program.objects.create(
            organization=self.organization,
            name="Active Program",
            active=True,
            start_date=today - timedelta(days=10),
            end_date=today + timedelta(days=10),
        )
        self.past_program = Program.objects.create(
            organization=self.organization,
            name="Past Program",
            active=True,
            start_date=today - timedelta(days=30),
            end_date=today - timedelta(days=10),
        )
        self.upcoming_program = Program.objects.create(
            organization=self.organization,
            name="Upcoming Program",
            active=True,
            start_date=today + timedelta(days=10),
            end_date=today + timedelta(days=30),
        )
        self.inactive_program = Program.objects.create(
            organization=self.organization,
            name="Inactive Program",
            active=False,
            start_date=today - timedelta(days=10),
            end_date=today + timedelta(days=10),
        )
        sections = RolePermission.SECTION_CHOICES
        roles = ["Mentor", "Parent", "Student"]
        for role in roles:
            for section_code, section_name in sections:
                RolePermission.objects.get_or_create(role=role, section=section_code)

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_student_cannot_view_program_detail(self):
        self._login_as(self.student_user, "Student")
        url = reverse("program_detail", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_parent_cannot_view_program_detail(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse("program_detail", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_mentor_can_view_active_program(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_detail", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_mentor_cannot_view_past_program(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_detail", args=[self.past_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_mentor_can_view_upcoming_program(self):
        # Mentors get the same access to upcoming programs as current ones
        # (e.g. to review rosters and send emails before a program starts).
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_detail", args=[self.upcoming_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_mentor_cannot_view_inactive_program(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_detail", args=[self.inactive_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_lead_mentor_can_view_all_programs(self):
        self._login_as(self.lead_mentor_user, "LeadMentor")
        for prog in [
            self.active_program,
            self.past_program,
            self.upcoming_program,
            self.inactive_program,
        ]:
            url = reverse("program_detail", args=[prog.pk])
            response = self.client.get(url)
            self.assertEqual(
                response.status_code, 200, f"Lead mentor should view {prog.name}"
            )

    def test_mentor_restricted_actions_in_context(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_detail", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("can_add_payment"))
        self.assertFalse(response.context.get("can_view_payments"))
        self.assertFalse(response.context.get("can_view_attendance"))
        self.assertFalse(response.context.get("can_manage_fees"))
        self.assertFalse(response.context.get("can_manage_students"))
        self.assertFalse(response.context.get("can_view_documents"))

    def test_program_list_filtered_for_mentor(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_list")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        programs = response.context["programs"]
        self.assertIn(self.active_program, programs)
        self.assertIn(self.upcoming_program, programs)
        # Past programs are listed read-only (names/dates only, no access).
        self.assertIn(self.past_program, programs)
        self.assertNotIn(self.inactive_program, programs)

    def test_mentor_home_lists_past_programs_without_links(self):
        self._login_as(self.mentor_user, "Mentor")
        response = self.client.get(reverse("program_list"))
        self.assertEqual(response.status_code, 200)
        # Past programs are listed ...
        self.assertContains(response, "Past Program")
        # ... but are not clickable for mentors.
        self.assertNotContains(response, f'href="/programs/{self.past_program.pk}/"')
        # Current and upcoming programs remain clickable.
        self.assertContains(response, f'href="/programs/{self.active_program.pk}/"')
        self.assertContains(response, f'href="/programs/{self.upcoming_program.pk}/"')
        # Inactive programs are still hidden entirely.
        self.assertNotContains(response, "Inactive Program")

    def test_mentor_navbar_shows_programs_link(self):
        self._login_as(self.mentor_user, "Mentor")
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, 'href="/programs/">Programs</a>')

    def test_program_list_empty_for_student(self):
        self._login_as(self.student_user, "Student")
        url = reverse("program_list")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["programs"]), 0)

    def test_mentor_can_access_program_email_for_active_program(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_email", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_mentor_can_send_email_for_upcoming_program(self):
        from django.core import mail

        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_email", args=[self.upcoming_program.pk])
        data = {
            "program": self.upcoming_program.pk,
            "recipient_groups": ["mentors"],
            "subject": "Upcoming Program Kickoff",
            "body": "<p>Hello mentors</p>",
            "from_account": "DEFAULT",
            "test_email": "check@example.com",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("check@example.com", mail.outbox[0].to)

    def test_mentor_cannot_access_program_email_for_past_program(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_email", args=[self.past_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_parent_cannot_access_program_email_even_for_own_childs_program(self):
        child = Student.objects.create(
            preferred_first_name="Child", last_name="OfParent"
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult, student=child, relationship_to_student="parent"
        )
        Enrollment.objects.create(student=child, program=self.active_program)
        self._login_as(self.parent_user, "Parent")
        url = reverse("program_email", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    def test_student_cannot_access_program_email(self):
        Enrollment.objects.create(
            student=self.student_profile, program=self.active_program
        )
        self._login_as(self.student_user, "Student")
        url = reverse("program_email", args=[self.active_program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))


class FinancePermissionTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(
            subdomain=settings.DEFAULT_ORGANIZATION_SLUG
        )
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.lead_mentor_user = User.objects.create_user(
            username="lead_mentor",
            email="lead@example.com",
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor_user.groups.add(lm_group)
        self.mentor_user = User.objects.create_user(
            username="mentor_user",
            email="mentor@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )
        self.parent_user = User.objects.create_user(
            username="parent_user",
            email="parent@example.com",
        )
        self.parent_adult = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="User",
            is_parent=True,
        )
        self.student_user = User.objects.create_user(
            username="student_user",
            email="student@example.com",
        )
        self.student_profile = Student.objects.create(
            organization=self.organization,
            user=self.student_user,
            preferred_first_name="Student",
            last_name="User",
        )
        self.alumni_user = User.objects.create_user(
            username="alumni_user",
            email="alumni@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=self.alumni_user,
            legal_first_name="Alumni",
            last_name="User",
            is_alumni=True,
        )
        self.program = Program.objects.create(
            name="Test Program", active=True, organization=self.organization
        )
        Enrollment.objects.create(
            student=self.student_profile, program=self.program, active=True
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult,
            student=self.student_profile,
            relationship_to_student="parent",
        )

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_mentor_cannot_view_balance_sheet(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse(
            "program_student_balance", args=[self.program.pk, self.student_profile.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_student_cannot_view_own_balance_sheet(self):
        self._login_as(self.student_user, "Student")
        url = reverse(
            "program_student_balance", args=[self.program.pk, self.student_profile.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_alumni_cannot_view_balance_sheet(self):
        self._login_as(self.alumni_user, "Alumni")
        url = reverse(
            "program_student_balance", args=[self.program.pk, self.student_profile.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_parent_can_view_child_balance_sheet(self):
        self._login_as(self.parent_user, "Parent")
        url = reverse(
            "program_student_balance", args=[self.program.pk, self.student_profile.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_cannot_view_other_student_balance_sheet(self):
        other_student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Other",
            last_name="Student",
        )
        self._login_as(self.parent_user, "Parent")
        url = reverse(
            "program_student_balance", args=[self.program.pk, other_student.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_parent_mentor_can_view_child_balance_sheet(self):
        """A parent who is also a mentor keeps parent finance access."""
        parent_mentor_user = User.objects.create_user(
            username="parent_mentor_user",
            email="parent-mentor@example.com",
        )
        parent_mentor = Adult.objects.create(
            organization=self.organization,
            user=parent_mentor_user,
            legal_first_name="Parent",
            last_name="Mentor",
            is_parent=True,
            is_mentor=True,
        )
        AdultStudentRelationship.objects.create(
            adult=parent_mentor,
            student=self.student_profile,
            relationship_to_student="parent",
        )
        self._login_as(parent_mentor_user, "Parent")
        url = reverse(
            "program_student_balance", args=[self.program.pk, self.student_profile.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_parent_mentor_cannot_view_other_student_balance_sheet(self):
        """A parent+mentor must still be scoped to their own students for finance."""
        parent_mentor_user = User.objects.create_user(
            username="parent_mentor_user2",
            email="parent-mentor2@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=parent_mentor_user,
            legal_first_name="Parent",
            last_name="Mentor",
            is_parent=True,
            is_mentor=True,
        )
        other_student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Other",
            last_name="Student",
        )
        self._login_as(parent_mentor_user, "Parent")
        url = reverse(
            "program_student_balance", args=[self.program.pk, other_student.pk]
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_parent_mentor_can_read_sliding_scale(self):
        """Parent+mentor can read sliding scale (used on the Payments page)."""
        from programs.permission_views import can_user_read

        user = User.objects.create_user(
            username="parent_mentor_user3",
            email="parent-mentor3@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=user,
            legal_first_name="Parent",
            last_name="Mentor",
            is_parent=True,
            is_mentor=True,
        )
        self.assertTrue(
            can_user_read(user, "sliding_scale", org=self.program.organization)
        )
        self.assertTrue(can_user_read(user, "payments", org=self.program.organization))

    def test_mentor_cannot_view_payments_create(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_payment_create", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_mentor_cannot_view_dues_owed(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_dues_owed", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

    def test_mentor_cannot_view_email_balances(self):
        self._login_as(self.mentor_user, "Mentor")
        url = reverse("program_dues_email", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)


class MentorAdultAccessTests(TestCase):
    """Mentors should only see Adults who are parents with a student in an active program."""

    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.mentor_user = User.objects.create_user(
            username="mentor_user",
            email="mentor@example.com",
        )
        self.mentor = Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.mentor_user,
            organization=self.organization,
            role="Mentor",
            defaults={"is_active": True},
        )
        RolePermission.objects.update_or_create(
            role="Mentor",
            section="adult_info",
            defaults={"can_read": True, "can_write": False},
        )
        self.active_program = Program.objects.create(
            name="Active Program", active=True, organization=self.organization
        )
        self.inactive_program = Program.objects.create(
            name="Inactive Program", active=False, organization=self.organization
        )
        self.parent_with_active = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Parent",
            last_name="Active",
            is_parent=True,
        )
        self.student_active = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Active",
            last_name="Student",
        )
        self.parent_with_active.students.add(self.student_active)
        Enrollment.objects.create(
            student=self.student_active, program=self.active_program
        )
        self.parent_with_inactive = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Parent",
            last_name="Inactive",
            is_parent=True,
        )
        self.student_inactive = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Inactive",
            last_name="Student",
        )
        self.parent_with_inactive.students.add(self.student_inactive)
        Enrollment.objects.create(
            student=self.student_inactive, program=self.inactive_program
        )
        self.non_parent_adult = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Just",
            last_name="Mentor",
            is_mentor=True,
        )
        scoped_login(
            self.client,
            self.mentor_user,
            organization=self.organization,
            login_email=self.mentor_user.email,
        )

    def test_queryset_includes_parent_with_active_program_student(self):
        response = self.client.get(reverse("adult_list"))
        self.assertEqual(response.status_code, 200)
        adults = list(response.context["adults"])
        self.assertIn(self.parent_with_active, adults)

    def test_queryset_excludes_parent_without_active_program_student(self):
        response = self.client.get(reverse("adult_list"))
        adults = list(response.context["adults"])
        self.assertNotIn(self.parent_with_inactive, adults)

    def test_queryset_excludes_non_parent_adult(self):
        response = self.client.get(reverse("adult_list"))
        adults = list(response.context["adults"])
        self.assertNotIn(self.non_parent_adult, adults)

    def test_object_level_read_allowed_for_parent_with_active_program(self):
        self.assertTrue(
            can_user_read(self.mentor_user, "adult_info", obj=self.parent_with_active)
        )

    def test_object_level_read_denied_for_parent_without_active_program(self):
        self.assertFalse(
            can_user_read(self.mentor_user, "adult_info", obj=self.parent_with_inactive)
        )

    def test_object_level_read_denied_for_non_parent_adult(self):
        self.assertFalse(
            can_user_read(self.mentor_user, "adult_info", obj=self.non_parent_adult)
        )


class RoleProtectionTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.mentor_user = User.objects.create_user(
            username="mentor", email="mentor@example.com"
        )
        self.mentor_profile = Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Regular",
            last_name="Mentor",
            is_mentor=True,
        )
        perm = Permission.objects.get(codename="change_adult")
        self.mentor_user.user_permissions.add(perm)
        self.lead_user = User.objects.create_user(
            username="lead", email="lead@example.com"
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_user.groups.add(lead_group)
        UserOrganizationMembership.objects.get_or_create(
            user=self.lead_user,
            organization=self.organization,
            role="LeadMentor",
            defaults={"is_active": True},
        )
        self.lead_user.user_permissions.add(perm)
        RolePermission.objects.update_or_create(
            role="Mentor",
            section="adult_info",
            defaults={"can_read": True, "can_write": True},
        )
        self._login_as(self.mentor_user, "Mentor")

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_mentor_cannot_uncheck_is_mentor_flag(self):
        url = reverse("adult_edit", args=[self.mentor_profile.pk])
        data = {
            "legal_first_name": "Regular",
            "last_name": "Mentor Updated",
            "personal_email": "mentor@example.com",
        }
        self._login_as(self.mentor_user, "Mentor")
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 302)
        self.mentor_profile.refresh_from_db()
        self.assertEqual(self.mentor_profile.last_name, "Mentor Updated")
        self.assertTrue(self.mentor_profile.is_mentor)
        self.assertTrue(self.mentor_profile.login_enabled)

    def test_parent_cannot_change_students(self):
        parent_user = User.objects.create_user(
            username="parent_user",
            email="parent@example.com",
        )
        parent_profile = Adult.objects.create(
            organization=self.organization,
            user=parent_user,
            legal_first_name="Parent",
            last_name="User",
            is_parent=True,
        )
        perm = Permission.objects.get(codename="change_adult")
        parent_user.user_permissions.add(perm)
        RolePermission.objects.update_or_create(
            role="Parent",
            section="adult_info",
            defaults={"can_read": True, "can_write": True},
        )
        self._login_as(parent_user, "Parent")
        url = reverse("parent_edit", args=[parent_profile.pk])
        data = {
            "legal_first_name": "Parent",
            "last_name": "Updated",
            "personal_email": "parent@example.com",
            "students": [1, 2, 3],
        }
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 302)
        parent_profile.refresh_from_db()
        self.assertEqual(parent_profile.last_name, "Updated")
        self.assertEqual(parent_profile.students.count(), 0)

    def test_lead_mentor_CAN_change_flags(self):
        self._login_as(self.lead_user, "LeadMentor")
        url = reverse("adult_edit", args=[self.mentor_profile.pk])
        data = {
            "legal_first_name": "Regular",
            "last_name": "Mentor",
            "personal_email": "mentor@example.com",
            "is_mentor": "on",
            "is_parent": "on",
            "login_enabled": "on",
        }
        resp = self.client.post(url, data)
        self.assertEqual(resp.status_code, 302)
        self.mentor_profile.refresh_from_db()
        self.assertTrue(self.mentor_profile.is_parent)


class PortalPermissionsUpdateTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(
            subdomain=settings.DEFAULT_ORGANIZATION_SLUG
        )
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.lead_mentor = User.objects.create_user(
            username="lead_mentor_user",
            email="lead@example.com",
        )
        self.lead_mentor_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor.groups.add(self.lead_mentor_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor,
            organization=Organization.objects.get(
                subdomain=settings.DEFAULT_ORGANIZATION_SLUG
            ),
            role="LeadMentor",
            is_active=True,
        )
        self.mentor_user = User.objects.create_user(
            username="mentor_user_perm",
            email="mentor@example.com",
        )
        Adult.objects.create(
            organization=self.organization,
            user=self.mentor_user,
            legal_first_name="Mentor",
            last_name="User",
            is_mentor=True,
        )
        self.mentor_group, _ = Group.objects.get_or_create(name="Mentor")
        self.mentor_user.groups.add(self.mentor_group)
        self.url = reverse("portal_permissions_update")

    def _login_as(self, user, role):
        UserOrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            role=role,
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

    def test_lead_mentor_can_update_permissions(self):
        self._login_as(self.lead_mentor, "LeadMentor")
        perm, _ = RolePermission.objects.get_or_create(
            role="Mentor", section="attendance"
        )
        perm.can_read = False
        perm.can_write = False
        perm.save()
        response = self.client.post(
            self.url,
            {f"perm_{perm.id}": "read"},
        )
        self.assertEqual(response.status_code, 302)
        perm.refresh_from_db()
        self.assertTrue(perm.can_read)
        self.assertFalse(perm.can_write)

        response = self.client.post(
            self.url,
            {f"perm_{perm.id}": "write"},
        )
        self.assertEqual(response.status_code, 302)
        perm.refresh_from_db()
        self.assertTrue(perm.can_read)
        self.assertTrue(perm.can_write)

        response = self.client.post(
            self.url,
            {f"perm_{perm.id}": "none"},
        )
        self.assertEqual(response.status_code, 302)
        perm.refresh_from_db()
        self.assertFalse(perm.can_read)
        self.assertFalse(perm.can_write)

    def test_lead_mentor_can_update_permissions_legacy_fallback(self):
        self._login_as(self.lead_mentor, "LeadMentor")
        perm, _ = RolePermission.objects.get_or_create(
            role="Mentor", section="attendance"
        )
        perm.can_read = False
        perm.can_write = False
        perm.save()
        response = self.client.post(
            self.url,
            {f"read_{perm.id}": "on"},
        )
        self.assertEqual(response.status_code, 302)
        perm.refresh_from_db()
        self.assertTrue(perm.can_read)
        self.assertFalse(perm.can_write)

    def test_non_lead_mentor_cannot_update_permissions(self):
        self._login_as(self.mentor_user, "Mentor")
        perm, _ = RolePermission.objects.get_or_create(
            role="Mentor", section="attendance"
        )
        perm.can_read = False
        perm.save()
        response = self.client.post(
            self.url,
            {f"perm_{perm.id}": "read"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        perm.refresh_from_db()
        self.assertFalse(perm.can_read)

    def test_orders_rows_default_off_for_parents_and_alumni(self):
        self._login_as(self.lead_mentor, "LeadMentor")
        response = self.client.get(reverse("portal_settings"), {"tab": "permissions"})
        self.assertEqual(response.status_code, 200)

        sections = ["orders-view", "orders-request", "orders-manage", "orders-shipping"]
        for section in sections:
            for role in ("Mentor", "Student"):
                perm = RolePermission.objects.get(role=role, section=section)
                self.assertTrue(perm.can_read)
                self.assertTrue(perm.can_write)

            for role in ("Parent", "Alumni"):
                perm = RolePermission.objects.get(role=role, section=section)
                self.assertFalse(perm.can_read)
                self.assertFalse(perm.can_write)

    def test_orders_parent_toggles_are_disabled_on_settings_page(self):
        self._login_as(self.lead_mentor, "LeadMentor")
        response = self.client.get(reverse("portal_settings"), {"tab": "permissions"})
        self.assertContains(response, "See requested orders")
        self.assertContains(response, "View requested orders and their details.")

        # Parents/alumni toggles are disabled for every granular orders section.
        for section in (
            "orders-view",
            "orders-request",
            "orders-manage",
            "orders-shipping",
        ):
            parent = RolePermission.objects.get(role="Parent", section=section)
            self.assertContains(
                response,
                f'name="perm_{parent.id}" id="perm_{parent.id}_none" value="none" checked disabled',
            )


class GetUserRoleTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")

    def test_superuser_is_lead_mentor(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_superuser(username="admin")
        self.assertEqual(get_user_role(user), "LeadMentor")

    def test_lead_mentor_group_is_lead_mentor(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="lm")
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        user.groups.add(lm_group)
        self.assertEqual(get_user_role(user, org=self.organization), "LeadMentor")

    def test_mentor_priority_over_parent_and_alumni(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="mentor_parent_alumni")
        Adult.objects.create(
            user=user,
            legal_first_name="Test",
            last_name="User",
            is_mentor=True,
            is_parent=True,
            is_alumni=True,
        )
        self.assertEqual(get_user_role(user, org=self.organization), "Mentor")

    def test_parent_priority_over_alumni(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="parent_alumni")
        Adult.objects.create(
            user=user,
            legal_first_name="Test",
            last_name="User",
            is_mentor=False,
            is_parent=True,
            is_alumni=True,
        )
        self.assertEqual(get_user_role(user, org=self.organization), "Parent")

    def test_alumni_role(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="alumni_only")
        Adult.objects.create(
            user=user,
            legal_first_name="Test",
            last_name="User",
            is_mentor=False,
            is_parent=False,
            is_alumni=True,
        )
        self.assertEqual(get_user_role(user, org=self.organization), "Alumni")

    def test_student_profile_role(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="stu")
        Student.objects.create(
            user=user, preferred_first_name="Student", last_name="User"
        )
        self.assertEqual(get_user_role(user, org=self.organization), "Student")

    def test_lead_mentor_group_overrides_profiles(self):
        # A legacy group no longer overrides an active organization membership.
        from organizations.models import UserOrganizationMembership
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="lm_with_profile")
        Adult.objects.create(
            user=user, legal_first_name="Test", last_name="User", is_mentor=True
        )
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        user.groups.add(lm_group)
        self.assertTrue(
            UserOrganizationMembership.objects.filter(
                user=user, role="Mentor", is_active=True
            ).exists()
        )
        self.assertEqual(get_user_role(user, org=self.organization), "Mentor")

    def test_no_profile_or_group_returns_none(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="nobody")
        self.assertIsNone(get_user_role(user, org=self.organization))

    def test_group_fallback_mentor(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="mentor_group")
        group, _ = Group.objects.get_or_create(name="Mentor")
        user.groups.add(group)
        self.assertEqual(get_user_role(user, org=self.organization), "Mentor")

    def test_group_fallback_parent(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="parent_group")
        group, _ = Group.objects.get_or_create(name="Parent")
        user.groups.add(group)
        self.assertEqual(get_user_role(user, org=self.organization), "Parent")

    def test_group_fallback_student(self):
        from programs.permission_views import get_user_role

        user = User.objects.create_user(username="student_group")
        group, _ = Group.objects.get_or_create(name="Student")
        user.groups.add(group)
        self.assertEqual(get_user_role(user, org=self.organization), "Student")


class UserRoleFlagTests(TestCase):
    """user_is_parent / user_is_mentor / user_is_alumni helpers.

    These check a single Adult role flag independently of role priority, so a
    parent who also mentors (or is an alumni) is still recognized as a parent.
    """

    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")

    def test_parent_only(self):
        from programs.permission_views import (
            user_is_alumni,
            user_is_mentor,
            user_is_parent,
        )

        user = User.objects.create_user(username="parent_only")
        Adult.objects.create(
            user=user, legal_first_name="Test", last_name="User", is_parent=True
        )
        self.assertTrue(user_is_parent(user, org=self.organization))
        self.assertFalse(user_is_mentor(user, org=self.organization))
        self.assertFalse(user_is_alumni(user, org=self.organization))

    def test_parent_and_mentor(self):
        from programs.permission_views import (
            user_is_alumni,
            user_is_mentor,
            user_is_parent,
        )

        user = User.objects.create_user(username="parent_mentor")
        Adult.objects.create(
            user=user,
            legal_first_name="Test",
            last_name="User",
            is_parent=True,
            is_mentor=True,
        )
        self.assertTrue(user_is_parent(user, org=self.organization))
        self.assertTrue(user_is_mentor(user, org=self.organization))
        self.assertFalse(user_is_alumni(user, org=self.organization))

    def test_all_three_flags(self):
        from programs.permission_views import (
            user_is_alumni,
            user_is_mentor,
            user_is_parent,
        )

        user = User.objects.create_user(username="all_three")
        Adult.objects.create(
            user=user,
            legal_first_name="Test",
            last_name="User",
            is_parent=True,
            is_mentor=True,
            is_alumni=True,
        )
        self.assertTrue(user_is_parent(user, org=self.organization))
        self.assertTrue(user_is_mentor(user, org=self.organization))
        self.assertTrue(user_is_alumni(user, org=self.organization))

    def test_mentor_only(self):
        from programs.permission_views import user_is_parent

        user = User.objects.create_user(username="mentor_only")
        Adult.objects.create(
            user=user, legal_first_name="Test", last_name="User", is_mentor=True
        )
        self.assertFalse(user_is_parent(user, org=self.organization))

    def test_anonymous_and_unlinked_users(self):
        from django.contrib.auth.models import AnonymousUser

        from programs.permission_views import (
            user_is_alumni,
            user_is_mentor,
            user_is_parent,
        )

        self.assertFalse(user_is_parent(AnonymousUser()))
        self.assertFalse(user_is_mentor(AnonymousUser()))
        self.assertFalse(user_is_alumni(AnonymousUser()))

        user = User.objects.create_user(username="nobody")
        self.assertFalse(user_is_parent(user))
        self.assertFalse(user_is_mentor(user))
        self.assertFalse(user_is_alumni(user))

    def test_parent_group_fallback(self):
        from programs.permission_views import user_is_parent

        user = User.objects.create_user(username="parent_group")
        group, _ = Group.objects.get_or_create(name="Parent")
        user.groups.add(group)
        self.assertTrue(user_is_parent(user, org=self.organization))

    def test_mentor_group_fallback(self):
        from programs.permission_views import user_is_mentor

        user = User.objects.create_user(username="mentor_group")
        group, _ = Group.objects.get_or_create(name="Mentor")
        user.groups.add(group)
        self.assertTrue(user_is_mentor(user, org=self.organization))


class SignalGroupAssignmentTests(TestCase):
    """Tests that post_save receivers for Adult and Student fire correctly."""

    def test_mentor_adult_added_to_mentor_group_on_save(self):
        user = User.objects.create_user(username="mentor1")
        adult = Adult.objects.create(
            legal_first_name="Mel",
            last_name="Mentor",
            is_mentor=True,
            user=user,
        )
        adult.save()
        user.refresh_from_db()
        self.assertTrue(user.groups.filter(name="Mentor").exists())

    def test_parent_adult_added_to_parent_group_on_save(self):
        user = User.objects.create_user(username="parent1")
        adult = Adult.objects.create(
            legal_first_name="Pat",
            last_name="Parent",
            is_parent=True,
            user=user,
        )
        adult.save()
        user.refresh_from_db()
        self.assertTrue(user.groups.filter(name="Parent").exists())

    def test_student_with_user_added_to_student_group_on_save(self):
        user = User.objects.create_user(username="student1")
        student = Student.objects.create(
            legal_first_name="Sam",
            last_name="Student",
            user=user,
        )
        student.save()
        user.refresh_from_db()
        self.assertTrue(user.groups.filter(name="Student").exists())


class UnlinkedStudentOutreachPermissionsTests(TestCase):
    """A Student-group user whose Student.user link is NULL must not crash
    can_user_write / can_operate_checkin on outreach objects (GitHub prod 500)."""

    def setUp(self):
        from datetime import time as t
        from datetime import timedelta

        from django.utils import timezone

        from outreach.models import OutreachEvent, OutreachShift
        from programs.models import Program, ProgramFeature

        self.group_student, _ = Group.objects.get_or_create(name="Student")
        self.user = User.objects.create_user(username="unlinked")
        self.user.groups.add(self.group_student)
        # Explicitly ensure no student_profile exists
        from programs.models import Student

        self.assertFalse(Student.objects.filter(user=self.user).exists())

        self.program = Program.objects.create(name="Test Outreach Program")
        feature, _ = ProgramFeature.objects.get_or_create(
            key="outreach", defaults={"name": "Outreach"}
        )
        self.program.features.add(feature)
        future = timezone.now().date() + timedelta(days=1)
        self.event = OutreachEvent.objects.create(
            program=self.program,
            name="Test Event",
            location_name="Loc",
            location_address="Addr",
        )
        self.shift = OutreachShift.objects.create(
            event=self.event,
            date=future,
            start_time=t(14, 0),
            end_time=t(16, 0),
        )

    def test_can_user_write_outreach_shift_does_not_crash(self):
        from programs.permission_views import can_user_write

        # Should return False, not raise RelatedObjectDoesNotExist
        self.assertFalse(can_user_write(self.user, "outreach", self.shift))
        self.assertFalse(can_user_write(self.user, "outreach", self.event))

    def test_can_operate_checkin_does_not_crash(self):
        from outreach.utils import can_operate_checkin

        # Should return False, not raise RelatedObjectDoesNotExist
        self.assertFalse(can_operate_checkin(self.user, self.shift))
