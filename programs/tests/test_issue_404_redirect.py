from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, RolePermission, Student


class Redirect404Tests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.user = User.objects.create_user(
            username="testuser",
            password="password123",
            email="parent@example.com",
        )  # nosec B106
        # Give them Parent role so they have general permission to view student_info section
        RolePermission.objects.update_or_create(
            role="Parent",
            section="student_info",
            defaults={"can_read": True, "can_write": True},
        )
        # Give them Parent role (via profile) so they have general permission to view adult_info
        RolePermission.objects.update_or_create(
            role="Parent",
            section="adult_info",
            defaults={"can_read": True, "can_write": True},
        )

        # Link user to an Adult profile with Parent role
        self.adult = Adult.objects.create(
            organization=self.organization,
            user=self.user,
            legal_first_name="Test",
            last_name="Parent",
            is_parent=True,
        )

    def _login(self):
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.organization,
            role="Parent",
            defaults={"is_active": True},
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            login_email=self.user.email,
        )

    def test_non_existent_student_redirects_to_home(self):
        self._login()
        # Student with ID 9999 does not exist
        url = reverse("student_detail", args=[9999])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

        # Check message
        messages = list(response.wsgi_request._messages)
        self.assertEqual(len(messages), 1)
        self.assertEqual(
            str(messages[0]),
            "You do not have permission to view that student, or it does not exist.",
        )

    def test_non_existent_adult_redirects_to_home(self):
        self._login()
        # Adult with ID 9999 does not exist
        url = reverse("adult_detail", args=[9999])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

        # Check message
        messages = list(response.wsgi_request._messages)
        self.assertEqual(len(messages), 1)
        self.assertEqual(
            str(messages[0]),
            "You do not have permission to view that adult, or it does not exist.",
        )

    def test_unauthorized_student_redirects(self):
        other_student = Student.objects.create(
            organization=self.organization,
            preferred_first_name="Other",
            last_name="Student",
        )
        self._login()
        url = reverse("student_detail", args=[other_student.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

        # Check message
        messages = list(response.wsgi_request._messages)
        self.assertEqual(len(messages), 1)
        self.assertEqual(
            str(messages[0]),
            "You do not have permission to view that student, or it does not exist.",
        )

    def test_non_existent_student_edit_redirects_to_home(self):
        self._login()
        # Student with ID 9999 does not exist
        url = reverse("student_edit", args=[9999])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

        # Check message
        messages = list(response.wsgi_request._messages)
        self.assertEqual(len(messages), 1)
        self.assertEqual(
            str(messages[0]),
            "You do not have permission to view that student, or it does not exist.",
        )
