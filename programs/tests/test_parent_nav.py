from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, AdultStudentRelationship, RolePermission, Student


class ParentNavigationTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        # Create a parent user
        self.parent_user = User.objects.create_user(
            username="parent_user",
            password="password123",
            email="parent@example.com",
        )  # nosec B106
        self.parent_adult = Adult.objects.create(
            organization=self.organization,
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="One",
            is_parent=True,
        )

        # Create their child
        self.child = Student.objects.create(
            organization=self.organization, legal_first_name="Child", last_name="One"
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.parent_user,
            organization=self.organization,
            role="Parent",
            defaults={"is_active": True},
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=self.parent_adult,
            student=self.child,
            relationship_to_student="parent",
        )

        # Ensure RolePermission allows Parents to see student_info
        RolePermission.objects.update_or_create(
            role="Parent",
            section="student_info",
            defaults={"can_read": True, "can_write": True},
        )

    def _login(self):
        scoped_login(
            self.client,
            self.parent_user,
            organization=self.organization,
            login_email=self.parent_user.email,
        )

    def test_parent_navbar_has_students_link(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        self.assertContains(response, 'href="/programs/students/"')
        self.assertContains(response, "Students")

    def test_parent_dashboard_has_view_profile_link(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        # Check if there's a link to the student's detail page
        detail_url = reverse("student_detail", args=[self.child.pk])
        self.assertContains(response, f'href="{detail_url}"')
        self.assertContains(response, "View Profile")
