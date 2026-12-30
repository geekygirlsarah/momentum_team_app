from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult


class AdultSortingTest(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.admin = User.objects.create_user(
            username="admin",
            email="admin@example.com",
        )
        lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.admin.groups.add(lead_group)
        UserOrganizationMembership.objects.create(
            user=self.admin,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        scoped_login(
            self.client,
            self.admin,
            organization=self.organization,
            login_email=self.admin.email,
        )

        # Create adults with varying names
        # Sort by First (Preferred if exists) then Last
        # 1. Aaron (pref: Zander) Smith -> Zander Smith
        # 2. Bob (pref: "") Jones -> Bob Jones
        # 3. Charlie (pref: Alice) Brown -> Alice Brown

        self.a1 = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Aaron",
            preferred_first_name="Zander",
            last_name="Smith",
        )
        self.a2 = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Bob",
            preferred_first_name="",
            last_name="Jones",
        )
        self.a3 = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Charlie",
            preferred_first_name="Alice",
            last_name="Brown",
        )

    def test_adults_list_sorting_default(self):
        """Test that AdultsListView default sorting sorts by preferred first name then last name."""
        response = self.client.get(reverse("adult_list"))
        self.assertEqual(response.status_code, 200)

        adults = response.context["adults"]
        names = [a.full_name for a in adults]

        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_mentor_list_does_not_show_legacy_role_column(self):
        Adult.objects.all().update(is_mentor=True)
        response = self.client.get(reverse("mentor_list"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "sort=role")

    def test_adults_list_sorting_explicit(self):
        """Test that AdultsListView sorts by preferred first name then last name when sort=name."""
        response = self.client.get(
            reverse("adult_list"), {"sort": "name", "dir": "asc"}
        )
        self.assertEqual(response.status_code, 200)

        adults = response.context["adults"]
        names = [a.full_name for a in adults]

        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_parent_list_sorting_default(self):
        Adult.objects.all().update(is_parent=True)
        response = self.client.get(reverse("parent_list"))
        self.assertEqual(response.status_code, 200)
        parents = response.context["parents"]
        names = [p.full_name for p in parents]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_parent_list_sorting_explicit(self):
        Adult.objects.all().update(is_parent=True)
        response = self.client.get(
            reverse("parent_list"), {"sort": "name", "dir": "asc"}
        )
        self.assertEqual(response.status_code, 200)
        parents = response.context["parents"]
        names = [p.full_name for p in parents]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_mentor_list_sorting_default(self):
        Adult.objects.all().update(is_mentor=True)
        response = self.client.get(reverse("mentor_list"))
        self.assertEqual(response.status_code, 200)
        mentors = response.context["mentors"]
        names = [m.full_name for m in mentors]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_mentor_list_sorting_explicit(self):
        Adult.objects.all().update(is_mentor=True)
        response = self.client.get(
            reverse("mentor_list"), {"sort": "name", "dir": "asc"}
        )
        self.assertEqual(response.status_code, 200)
        mentors = response.context["mentors"]
        names = [m.full_name for m in mentors]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_alumni_list_sorting_default(self):
        Adult.objects.all().update(is_alumni=True)
        response = self.client.get(reverse("alumni_list"))
        self.assertEqual(response.status_code, 200)
        alumni = response.context["alumni"]
        names = [a.full_name for a in alumni]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_alumni_list_sorting_explicit(self):
        Adult.objects.all().update(is_alumni=True)
        response = self.client.get(
            reverse("alumni_list"), {"sort": "name", "dir": "asc"}
        )
        self.assertEqual(response.status_code, 200)
        alumni = response.context["alumni"]
        names = [a.full_name for a in alumni]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_adults_list_sorting_descending(self):
        """Test that AdultsListView sorts descending by preferred first name then last name when sort=name&dir=desc."""
        response = self.client.get(
            reverse("adult_list"), {"sort": "name", "dir": "desc"}
        )
        self.assertEqual(response.status_code, 200)

        adults = response.context["adults"]
        names = [a.full_name for a in adults]

        expected_names = ["Zander Smith", "Bob Jones", "Alice Brown"]
        self.assertEqual(names, expected_names)

    def test_parent_merge_screen_sorting(self):
        """Test that ParentMergeView displays parents sorted by preferred first name then last name."""
        Adult.objects.all().update(is_parent=True)
        response = self.client.get(reverse("parent_merge"))
        self.assertEqual(response.status_code, 200)
        parents = response.context["parents"]
        names = [p.full_name for p in parents]
        expected_names = ["Alice Brown", "Bob Jones", "Zander Smith"]
        self.assertEqual(names, expected_names)

    def test_secondary_sort_by_last_name(self):
        """Test that adults with the same preferred first name are sorted secondarily by last name."""
        Adult.objects.create(
            organization=self.organization,
            legal_first_name="Charles",
            preferred_first_name="Alice",
            last_name="Adams",
        )
        Adult.objects.all().update(is_parent=True)

        response = self.client.get(reverse("parent_list"))
        self.assertEqual(response.status_code, 200)
        parents = response.context["parents"]
        names = [p.full_name for p in parents]
        expected_names = [
            "Alice Adams",
            "Alice Brown",
            "Bob Jones",
            "Zander Smith",
        ]
        self.assertEqual(names, expected_names)

        response = self.client.get(reverse("parent_merge"))
        self.assertEqual(response.status_code, 200)
        parents = response.context["parents"]
        names = [p.full_name for p in parents]
        self.assertEqual(names, expected_names)
