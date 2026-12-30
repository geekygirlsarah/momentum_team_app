"""
TDD tests for the Add/Edit Adult form improvements:
  1. ParentCreateView must allow duplicate emails (no unique-email error).
  2. AdultCreateView (adults/new/) must exist and be accessible.
  3. AdultForm must include mentor-specific and alumni-specific fields.
  4. adults/form.html must render role-specific sections.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase
from django.urls import reverse

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.forms import AdultForm
from programs.models import Adult
from programs.models.email_claims import ProfileEmailClaim

User = get_user_model()


def _make_staff(username="staff"):
    password = "pass12345"  # nosec B105
    user = User.objects.create_user(
        username=username, password=password, email=f"{username}@example.com"
    )
    return user, password


def _scoped_staff_login(client, user, organization, permission_codenames):
    organization_settings = dict(organization.settings or {})
    organization_settings.update(
        org_account_enabled=True, org_email_domain="example.com"
    )
    organization.settings = organization_settings
    organization.save(update_fields=["settings"])
    lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
    user.groups.add(lead_group)
    UserOrganizationMembership.objects.get_or_create(
        user=user,
        organization=organization,
        role="LeadMentor",
        defaults={"is_active": True},
    )
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="programs", codename__in=permission_codenames
        )
    )
    scoped_login(
        client,
        user,
        organization=organization,
        login_email=user.email,
    )


class ParentFormDuplicateEmailTest(TestCase):
    """ParentForm must not raise a validation error when two adults share an email."""

    def test_parent_form_allows_duplicate_email(self):
        # Pre-existing adult with the shared email
        Adult.objects.create(
            legal_first_name="Mary",
            last_name="Smith",
            personal_email="shared@example.com",
            is_parent=True,
        )
        # A second adult form submission with the same email should be valid
        form = AdultForm(
            data={
                "legal_first_name": "John",
                "last_name": "Smith",
                "personal_email": "shared@example.com",
                "email_updates": False,
                "is_parent": True,
                "is_mentor": False,
                "is_alumni": False,
                "login_enabled": True,
            }
        )
        self.assertTrue(
            form.is_valid(),
            f"AdultForm should allow duplicate email but got errors: {form.errors}",
        )

    def test_adult_form_allows_duplicate_email(self):
        Adult.objects.create(
            legal_first_name="Mary",
            last_name="Smith",
            personal_email="shared@example.com",
            is_parent=True,
        )
        form = AdultForm(
            data={
                "legal_first_name": "John",
                "last_name": "Smith",
                "personal_email": "shared@example.com",
                "email_updates": False,
                "is_parent": True,
                "is_mentor": False,
                "is_alumni": False,
                "login_enabled": True,
            }
        )
        self.assertTrue(
            form.is_valid(),
            f"AdultForm should allow duplicate email but got errors: {form.errors}",
        )


class AdultCreateViewTest(TestCase):
    """adults/new/ must exist, require login, and create an Adult on POST."""

    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.user, self.password = _make_staff()
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        self.user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="programs", codename="add_adult"
            )
        )
        scoped_login(
            self.client,
            self.user,
            organization=self.organization,
            login_email=self.user.email,
        )

    def test_get_adult_create_view(self):
        url = reverse("adult_create")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Add Adult")

    def test_anonymous_user_cannot_create_adult(self):
        response = Client().post(
            reverse("adult_create"),
            {
                "legal_first_name": "Anonymous",
                "last_name": "User",
                "personal_email": "anonymous@example.com",
            },
        )

        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(
            Adult.objects.filter(personal_email="anonymous@example.com").exists()
        )

    def test_non_lead_member_cannot_create_adult(self):
        user, _ = _make_staff("non_lead")
        UserOrganizationMembership.objects.create(
            user=user,
            organization=self.organization,
            role="Mentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            user,
            organization=self.organization,
            login_email=user.email,
        )

        response = self.client.post(
            reverse("adult_create"),
            {
                "legal_first_name": "Unauthorized",
                "last_name": "Member",
                "personal_email": "unauthorized@example.com",
            },
        )

        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(
            Adult.objects.filter(personal_email="unauthorized@example.com").exists()
        )

    def test_post_adult_create_view_creates_adult(self):
        url = reverse("adult_create")
        response = self.client.post(
            url,
            {
                "legal_first_name": "Jane",
                "last_name": "Doe",
                "personal_email": "jane@example.com",
                "email_updates": False,
                "is_parent": True,
                "is_mentor": False,
                "is_alumni": False,
                "login_enabled": True,
            },
        )
        # Should redirect on success
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Adult.objects.filter(personal_email="jane@example.com").exists()
        )

    def test_post_adult_create_duplicate_email_allowed(self):
        """Two adults with the same email must both be creatable via the view."""
        Adult.objects.create(
            legal_first_name="Mary",
            last_name="Smith",
            personal_email="shared@example.com",
            is_parent=True,
        )
        url = reverse("adult_create")
        response = self.client.post(
            url,
            {
                "legal_first_name": "John",
                "last_name": "Smith",
                "personal_email": "shared@example.com",
                "email_updates": False,
                "is_parent": True,
                "is_mentor": False,
                "is_alumni": False,
                "login_enabled": True,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Adult.objects.filter(personal_email="shared@example.com").count(), 2
        )

    def test_post_adult_create_claims_email_for_coordination(self):
        """Saving must take the cross-writer email lock so a concurrent
        writer (e.g. the application wizard) can't race this save."""
        url = reverse("adult_create")
        response = self.client.post(
            url,
            {
                "legal_first_name": "Casey",
                "last_name": "Reed",
                "personal_email": "casey.reed@example.com",
                "email_updates": False,
                "is_parent": True,
                "is_mentor": False,
                "is_alumni": False,
                "login_enabled": True,
            },
        )
        self.assertEqual(response.status_code, 302)
        adult = Adult.objects.get(personal_email="casey.reed@example.com")
        self.assertTrue(
            ProfileEmailClaim.objects.filter(
                organization=adult.organization,
                normalized_email="casey.reed@example.com",
            ).exists()
        )


class AdultFormFieldsTest(TestCase):
    """AdultForm must include mentor-specific and alumni-specific fields."""

    def test_adult_form_has_mentor_fields(self):
        form = AdultForm()
        mentor_fields = [
            "start_year",
            "emergency_contact_name",
            "emergency_contact_phone",
            "on_discord",
            "discord_username",
        ]
        for field in mentor_fields:
            self.assertIn(
                field,
                form.fields,
                f"AdultForm is missing mentor field: {field}",
            )

    def test_adult_form_does_not_include_legacy_role(self):
        form = AdultForm()
        self.assertNotIn("role", form.fields)
        self.assertNotIn("role", [field.name for field in Adult._meta.get_fields()])

    def test_adult_form_no_clearance_fields(self):
        form = AdultForm()
        for field in (
            "has_paca_clearance",
            "has_patch_clearance",
            "has_fbi_clearance",
            "pa_clearances_expiration_date",
        ):
            self.assertNotIn(
                field,
                form.fields,
                f"AdultForm should not contain removed clearance field: {field}",
            )

    def test_adult_form_has_alumni_fields(self):
        form = AdultForm()
        alumni_fields = [
            "college",
            "field_of_study",
            "employer",
            "job_title",
            "ok_to_contact",
        ]
        for field in alumni_fields:
            self.assertIn(
                field, form.fields, f"AdultForm is missing alumni field: {field}"
            )


class AdultEditViewRoleFieldsTest(TestCase):
    """The adults/form.html template must render mentor and alumni sections."""

    def setUp(self):
        self.organization = Organization.objects.get(subdomain="gos")
        self.user, self.password = _make_staff()
        _scoped_staff_login(
            self.client,
            self.user,
            self.organization,
            ("add_adult", "change_adult"),
        )
        self.adult = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Test",
            last_name="Adult",
            is_mentor=True,
        )

    def test_edit_page_shows_mentor_section(self):
        url = reverse("adult_edit", args=[self.adult.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        # Mentor section should be present
        self.assertContains(response, "Clearances")

    def test_edit_page_shows_alumni_section(self):
        url = reverse("adult_edit", args=[self.adult.pk])
        response = self.client.get(url)
        self.assertContains(response, "Alumni")

    def test_create_page_title_says_add(self):
        url = reverse("adult_create")
        response = self.client.get(url)
        self.assertContains(response, "Add Adult")

    def test_foreign_adult_cannot_be_opened_for_edit(self):
        foreign_org = Organization.objects.create(
            name="Foreign Adult Org", subdomain="foreign-adult-org"
        )
        foreign_adult = Adult.objects.create(
            organization=foreign_org,
            legal_first_name="Private",
            last_name="Adult",
            is_mentor=True,
        )

        response = self.client.get(reverse("adult_edit", args=[foreign_adult.pk]))

        self.assertIn(response.status_code, (302, 404))
        self.assertNotContains(
            response, "Private Adult", status_code=response.status_code
        )
        response = self.client.post(
            reverse("adult_edit", args=[foreign_adult.pk]),
            {"legal_first_name": "Changed", "last_name": "Name"},
        )
        foreign_adult.refresh_from_db()
        self.assertIn(response.status_code, (302, 404))
        self.assertEqual(foreign_adult.legal_first_name, "Private")


class AdultEditUntickParentTest(TestCase):
    """Unticking Parent sticks, keeps student links, and warns the editor."""

    def setUp(self):
        from programs.models import AdultStudentRelationship, Student

        self.organization = Organization.objects.get(subdomain="gos")
        self.user, self.password = _make_staff()
        _scoped_staff_login(
            self.client,
            self.user,
            self.organization,
            ("change_adult",),
        )
        self.adult = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Pat",
            last_name="Parent",
            personal_email="pat.parent@example.com",
            is_parent=True,
            is_mentor=True,
        )
        self.student = Student.objects.create(
            legal_first_name="Kid",
            last_name="Parent",
            organization=self.organization,
        )
        self.link = AdultStudentRelationship.objects.create(
            organization=self.adult.organization,
            adult=self.adult,
            student=self.student,
        )

    def test_untick_parent_keeps_links_and_warns(self):
        response = self.client.post(
            reverse("adult_edit", args=[self.adult.pk]),
            {
                "legal_first_name": "Pat",
                "last_name": "Parent",
                "personal_email": "pat.parent@example.com",
                "email_updates": False,
                "is_mentor": True,
                "is_alumni": False,
                "login_enabled": True,
                "students": [self.student.pk],
                # The edit page always re-posts existing student links.
                f"student_rel_{self.student.pk}": "parent",
            },
            follow=True,
        )

        self.adult.refresh_from_db()
        self.assertFalse(self.adult.is_parent)
        self.assertTrue(
            self.adult.adultstudentrelationship_set.filter(
                student=self.student
            ).exists()
        )
        self.assertContains(response, "still linked to 1 student(s)")

    def test_all_adults_flags_linked_adult_without_parent_role(self):
        Adult.objects.filter(pk=self.adult.pk).update(is_parent=False)

        response = self.client.get(reverse("adult_list"))

        self.assertContains(response, "Students linked, not Parent")
