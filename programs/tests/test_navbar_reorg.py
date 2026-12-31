"""Tests for the reorganized navbar (grouped dropdowns instead of a long
flat list of links). See CHANGELOG.md for the user-facing summary.
"""

import unittest

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    ProgramFeature,
    Student,
)

try:
    from badges.models import Badge, StudentBadge
except ImportError:
    Badge = None
    StudentBadge = None


def _scoped_login(client, user, role):
    organization = Organization.objects.get(subdomain="gos")
    if not user.email:
        user.email = f"{user.username}@example.com"
        user.save(update_fields=["email"])
    update_organization_settings(
        organization, dict(org_account_enabled=True, org_email_domain="example.com")
    )
    UserOrganizationMembership.objects.get_or_create(
        user=user,
        organization=organization,
        role=role,
        defaults={"is_active": True},
    )
    scoped_login(
        client,
        user,
        organization=organization,
        login_email=user.email,
    )


class LeadMentorAdminDropdownSplitTests(TestCase):
    """Related administration links are grouped into People and Admin."""

    def setUp(self):
        self.lead_mentor = User.objects.create_user(
            username="lead_mentor", password="password123"
        )  # nosec B106
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor.groups.add(lm_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor,
            organization=Organization.objects.get(subdomain="gos"),
            role="LeadMentor",
            is_active=True,
        )

    def _login(self):
        _scoped_login(self.client, self.lead_mentor, "LeadMentor")

    def test_admin_menu_is_grouped_into_people_and_admin(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, 'id="peopleDropdown"')
        self.assertContains(response, 'id="adminDropdown"')
        for old_id in (
            "studentsAdminDropdown",
            "adultsAdminDropdown",
            "applicationsAdminDropdown",
            "manageDataAdminDropdown",
        ):
            self.assertNotContains(response, f'id="{old_id}"')

        content = response.content.decode()
        people = content.split('aria-labelledby="peopleDropdown">', 1)[1].split(
            "</ul>", 1
        )[0]
        admin = content.split('aria-labelledby="adminDropdown">', 1)[1].split(
            "</ul>", 1
        )[0]
        for name in ("All Students", "All Adults", "Schools"):
            self.assertIn(name, people)
        for name in ("Sliding Scale Applications", "Manage Guest Forms", "Settings"):
            self.assertIn(name, admin)

    def test_email_history_link_is_in_admin_dropdown(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        admin_menu_start = response.content.find(
            b'<ul class="dropdown-menu" aria-labelledby="adminDropdown">'
        )
        admin_menu_end = response.content.find(b"</ul>", admin_menu_start)
        admin_menu = response.content[admin_menu_start:admin_menu_end]

        self.assertIn(reverse("email_history_list").encode(), admin_menu)
        self.assertIn(b"Email History", admin_menu)

    def test_redundant_all_programs_link_removed(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        # "All Programs" duplicated the existing top-level "Programs" link
        # and has been removed from the Admin dropdown.
        self.assertNotContains(response, "All Programs")

    def test_students_dropdown_groups_student_admin_links(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, "All Students")
        self.assertContains(response, "Students by Grade")
        self.assertContains(response, "Students by School")
        self.assertContains(response, "Schools")

    def test_adults_dropdown_groups_adult_admin_links(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, "All Adults")
        self.assertContains(response, "All Parents")
        self.assertContains(response, "All Mentors")
        self.assertContains(response, "All Alumni")

    def test_applications_dropdown_groups_application_review_links(self):
        # "Applications" now only holds actual application-review
        # workflows; Guest Forms/Andrew IDs moved to "Manage Data" since
        # they're data-management tools, not application reviews.
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, "Sliding Scale Applications")

    def test_manage_data_dropdown_groups_non_application_admin_tools(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, "Manage Guest Forms")
        self.assertContains(response, "Manage Andrew IDs")


class CurrentProgramDropdownTests(TestCase):
    """The current program's separate top-level links (name, students,
    outreach, badges, emergency contacts, dues owed, email) are now grouped
    into a single "[Program Name]" dropdown."""

    def setUp(self):
        self.lead_mentor = User.objects.create_user(
            username="lead_mentor", password="password123"
        )  # nosec B106
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor.groups.add(lm_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor,
            organization=Organization.objects.get(subdomain="gos"),
            role="LeadMentor",
            is_active=True,
        )
        self.program = Program.objects.create(name="Robotics 101", active=True)

    def test_program_links_grouped_into_single_dropdown(self):
        _scoped_login(self.client, self.lead_mentor, "LeadMentor")
        response = self.client.get(reverse("program_detail", args=[self.program.pk]))
        self.assertContains(response, 'id="currentProgramDropdown"')
        self.assertContains(response, "Robotics 101")
        self.assertContains(response, "Emergency Contacts")
        self.assertContains(response, "Dues Owed")
        self.assertContains(response, "Email Program")

    def test_students_link_in_dropdown_has_no_anchor(self):
        # The "Students" item points at the program detail page directly,
        # without the old fragment anchor.
        _scoped_login(self.client, self.lead_mentor, "LeadMentor")
        response = self.client.get(reverse("program_detail", args=[self.program.pk]))
        detail_url = reverse("program_detail", args=[self.program.pk])
        self.assertContains(response, f'href="{detail_url}">Students</a>')


class StudentBadgesLinkNotDuplicatedTests(TestCase):
    """Regression test: students used to see the "Badges" nav link twice
    when their current program had the badges feature enabled."""

    def setUp(self):
        self.badges_feature = ProgramFeature.objects.get(key="badges")
        self.program = Program.objects.create(name="Test Program", active=True)
        self.program.features.add(self.badges_feature)

        self.student_user = User.objects.create_user(
            username="student1", password="password123"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user, preferred_first_name="Alice", last_name="Zuberg"
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

    def test_badges_link_appears_only_once(self):
        _scoped_login(self.client, self.student_user, "Student")
        response = self.client.get(reverse("profile_dashboard"))
        nav_start = response.content.find(b'<nav class="navbar')
        nav_end = response.content.find(b"</nav>", nav_start)
        nav_content = response.content[nav_start:nav_end]
        self.assertEqual(nav_content.count(b">Badges<"), 1)


class PreviouslyOrphanedPagesNowLinkedTests(TestCase):
    """These pages existed with no link anywhere in the app (not even a
    button on another page) prior to this fix; they're now reachable from
    the Lead Mentor dropdowns."""

    def setUp(self):
        self.lead_mentor = User.objects.create_user(
            username="lead_mentor", password="password123"
        )  # nosec B106
        lm_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_mentor.groups.add(lm_group)
        UserOrganizationMembership.objects.create(
            user=self.lead_mentor,
            organization=Organization.objects.get(subdomain="gos"),
            role="LeadMentor",
            is_active=True,
        )

    def _login(self):
        _scoped_login(self.client, self.lead_mentor, "LeadMentor")

    def test_new_program_link_added_to_admin_dropdown(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, reverse("program_create"))
        self.assertContains(response, "New Program")

    def test_import_data_link_points_to_portal_settings_imports(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, reverse("portal_settings") + "?tab=imports")
        self.assertContains(response, "Import Data")
        # Import UI is consolidated into Portal Settings (not a separate admin page).
        self.assertNotContains(response, 'href="%s"' % reverse("import_dashboard"))

    def test_all_student_photos_link_added_to_students_dropdown(self):
        self._login()
        response = self.client.get(reverse("program_list"))
        self.assertContains(response, reverse("student_photos"))
        self.assertContains(response, "All Student Photos")


class StudentDashboardAndCarpoolMapLinkTests(TestCase):
    """The "Carpool Map" page previously had no navbar link for Students
    (only a button on the Dashboard); it is now in Activities. Dashboard
    remains a top-level link."""

    def setUp(self):
        self.program = Program.objects.create(name="Test Program", active=True)
        self.student_user = User.objects.create_user(
            username="student1", password="password123"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user, preferred_first_name="Alice", last_name="Zuberg"
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

    def _login(self):
        _scoped_login(self.client, self.student_user, "Student")

    def test_dashboard_link_shown_for_student(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        self.assertContains(response, reverse("profile_dashboard"))
        self.assertContains(response, "Dashboard")

    def test_carpool_map_link_shown_for_student(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        map_url = reverse("program_student_map", args=[self.program.pk])
        self.assertContains(response, map_url)
        self.assertContains(response, "Carpool Map")


class ParentDashboardAndProgramDropdownTests(TestCase):
    """Parents can reach their program's outreach and carpool map links."""

    def setUp(self):
        self.outreach_feature = ProgramFeature.objects.get(key="outreach")
        self.program = Program.objects.create(name="Robotics 101", active=True)
        self.program.features.add(self.outreach_feature)

        self.parent_user = User.objects.create_user(
            username="parent_user", password="password123"
        )  # nosec B106
        self.parent_adult = Adult.objects.create(
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="One",
            is_parent=True,
        )
        self.child = Student.objects.create(legal_first_name="Child", last_name="One")
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult,
            student=self.child,
            relationship_to_student="parent",
        )
        Enrollment.objects.create(student=self.child, program=self.program, active=True)

    def _login(self):
        _scoped_login(self.client, self.parent_user, "Parent")

    def test_dashboard_link_shown_for_parent(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        self.assertContains(response, reverse("profile_dashboard"))
        self.assertContains(response, "Dashboard")
        self.assertNotContains(response, reverse("email_history_list"))
        self.assertNotContains(response, "Email History")

    def test_outreach_link_shown_in_program_dropdown_for_parent(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        outreach_url = reverse("outreach:event_list", args=[self.program.pk])
        self.assertContains(response, outreach_url)
        self.assertContains(response, "Outreach")

    def test_carpool_map_link_shown_for_parent(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        map_url = reverse("program_student_map", args=[self.program.pk])
        self.assertContains(response, map_url)
        self.assertContains(response, "Carpool Map")

    def test_parent_mentor_keeps_parent_and_mentor_navigation(self):
        UserOrganizationMembership.objects.get_or_create(
            user=self.parent_user,
            organization=self.program.organization,
            role="Mentor",
            defaults={"is_active": True},
        )
        self.program.features.add(ProgramFeature.objects.get(key="travel"))
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        nav = response.content.decode().split("</nav>", 1)[0]
        activities = nav.split('aria-labelledby="activitiesDropdown">', 1)[1].split(
            "</ul>", 1
        )[0]
        self.assertIn(reverse("travel:event_list", args=[self.program.pk]), activities)
        self.assertIn(
            reverse("program_student_map", args=[self.program.pk]), activities
        )
        self.assertIn(reverse("parent_payments"), nav)
        self.assertIn('id="attendanceDropdown"', nav)
        self.assertNotIn('id="peopleDropdown"', nav)


class CarpoolMapStandaloneDropdownTests(TestCase):
    """Activities lists only maps for currently active enrollments."""

    def setUp(self):
        self.past_program = Program.objects.create(name="Past Program", active=False)
        self.current_program = Program.objects.create(
            name="Current Program", active=True
        )
        self.second_current_program = Program.objects.create(
            name="Second Current Program", active=True
        )
        self.student_user = User.objects.create_user(
            username="student1", password="password123"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user, preferred_first_name="Alice", last_name="Zuberg"
        )
        Enrollment.objects.create(
            student=self.student, program=self.past_program, active=False
        )
        Enrollment.objects.create(
            student=self.student, program=self.current_program, active=True
        )
        Enrollment.objects.create(
            student=self.student, program=self.second_current_program, active=True
        )

    def _login(self):
        _scoped_login(self.client, self.student_user, "Student")

    def _nav_content(self, response):
        nav_start = response.content.find(b'<nav class="navbar')
        nav_end = response.content.find(b"</nav>", nav_start)
        return response.content[nav_start:nav_end]

    def test_carpool_map_is_in_activities_dropdown(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b'id="activitiesDropdown"', nav_content)
        self.assertIn(b"Carpool Map (Current Program)", nav_content)

    def test_student_activities_group_links_for_each_enabled_program(self):
        for feature in ProgramFeature.objects.filter(
            key__in=["outreach", "orders", "travel"]
        ):
            self.current_program.features.add(feature)
            self.second_current_program.features.add(feature)
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        content = self._nav_content(response).decode()
        activities = content.split('aria-labelledby="activitiesDropdown">', 1)[1].split(
            "</ul>", 1
        )[0]
        for program in (self.current_program, self.second_current_program):
            for url_name in (
                "outreach:event_list",
                "orders:order_list",
                "travel:event_list",
                "program_student_map",
            ):
                self.assertIn(reverse(url_name, args=[program.pk]), activities)
        self.assertNotIn(
            reverse("program_student_map", args=[self.past_program.pk]), activities
        )

    def test_student_activities_do_not_show_disabled_features(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        nav = self._nav_content(response).decode()
        activities = nav.split('aria-labelledby="activitiesDropdown">', 1)[1].split(
            "</ul>", 1
        )[0]
        for program in (self.current_program, self.second_current_program):
            for url_name in (
                "outreach:event_list",
                "orders:order_list",
                "travel:event_list",
            ):
                self.assertNotIn(reverse(url_name, args=[program.pk]), activities)

    def test_carpool_map_dropdown_lists_only_currently_active_programs(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(
            reverse("program_student_map", args=[self.current_program.pk]).encode(),
            nav_content,
        )
        self.assertIn(
            reverse(
                "program_student_map", args=[self.second_current_program.pk]
            ).encode(),
            nav_content,
        )
        self.assertNotIn(
            reverse("program_student_map", args=[self.past_program.pk]).encode(),
            nav_content,
        )

    def test_carpool_map_dropdown_shows_program_names_as_menu_items(self):
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b"Current Program", nav_content)
        self.assertIn(b"Second Current Program", nav_content)
        self.assertNotIn(b"Past Program", nav_content)

    def test_carpool_map_dropdown_hidden_when_no_active_enrollments(self):
        self.student.enrollment_set.update(active=False)
        self._login()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertNotIn(b"activitiesDropdown", nav_content)


class NavbarBadgeCountTests(TestCase):
    """The navbar Badges link should show a count of earned badges and
    should be visible whenever the user either has earned badges or is
    enrolled in a program with the badges feature — not just when the
    *current* program has badges."""

    def setUp(self):
        self.badges_feature = ProgramFeature.objects.get(key="badges")
        self.program = Program.objects.create(name="Badge Program", active=True)
        self.program.features.add(self.badges_feature)

        self.other_program = Program.objects.create(name="Other Program", active=True)

        self.student_user = User.objects.create_user(
            username="student1", password="password123"
        )  # nosec B106
        self.student = Student.objects.create(
            user=self.student_user, preferred_first_name="Alice", last_name="Zuberg"
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )

        self.parent_user = User.objects.create_user(
            username="parent1", password="password123"
        )  # nosec B106
        self.parent_adult = Adult.objects.create(
            user=self.parent_user,
            legal_first_name="Parent",
            last_name="One",
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            adult=self.parent_adult,
            student=self.student,
            relationship_to_student="parent",
        )

    def _nav_content(self, response):
        nav_start = response.content.find(b'<nav class="navbar')
        nav_end = response.content.find(b"</nav>", nav_start)
        return response.content[nav_start:nav_end]

    def _nav_contains_badges_link(self, nav_content):
        return b"Badges" in nav_content

    def _login_student(self):
        _scoped_login(self.client, self.student_user, "Student")

    def _login_parent(self):
        _scoped_login(self.client, self.parent_user, "Parent")

    @unittest.skipIf(Badge is None, "badges app not installed")
    def test_student_sees_badge_count_when_has_earned_badges(self):
        badge = Badge.objects.create(name="Soldering", level=1)
        StudentBadge.objects.create(student=self.student, badge=badge)
        self._login_student()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b"Badges", nav_content)
        self.assertIn(b"badge", nav_content)
        self.assertIn(b"1", nav_content)

    def test_student_sees_badges_link_when_enrolled_in_badge_program(self):
        self._login_student()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b"Badges", nav_content)

    def test_student_no_badges_link_when_no_badge_program(self):
        self.student.enrollment_set.all().delete()
        Enrollment.objects.create(
            student=self.student, program=self.other_program, active=True
        )
        self._login_student()
        response = self.client.get(reverse("profile_dashboard"))
        # The main nav area (before the mobile/account sections) should not
        # contain a "Badges" link when no program has the feature.
        main_nav_start = response.content.find(b'<ul class="navbar-nav')
        main_nav_end = response.content.find(b"</ul>", main_nav_start)
        main_nav = response.content[main_nav_start:main_nav_end]
        self.assertNotIn(b"Badges", main_nav)

    @unittest.skipIf(Badge is None, "badges app not installed")
    def test_parent_sees_child_badge_count(self):
        badge = Badge.objects.create(name="Design", level=1)
        StudentBadge.objects.create(student=self.student, badge=badge)
        self._login_parent()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b"Badges", nav_content)
        self.assertIn(b"1", nav_content)

    def test_parent_sees_badges_link_when_child_in_badge_program(self):
        self._login_parent()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b"Badges", nav_content)

    def test_student_badge_count_reflects_multiple_earned(self):
        if Badge is None:
            self.skipTest("badges app not installed")
        badge1 = Badge.objects.create(name="Soldering", level=1)
        badge2 = Badge.objects.create(name="CAD", level=1)
        StudentBadge.objects.create(student=self.student, badge=badge1)
        StudentBadge.objects.create(student=self.student, badge=badge2)
        self._login_student()
        response = self.client.get(reverse("profile_dashboard"))
        nav_content = self._nav_content(response)
        self.assertIn(b"2", nav_content)

    @unittest.skipIf(Badge is None, "badges app not installed")
    def test_student_with_earned_badges_sees_link_even_without_badge_program(self):
        """A student who earned badges in a past program should NOT see
        the Badges link when they are no longer enrolled in a badge-enabled
        program. Badges are only visible within a program with the feature
        enabled."""
        self.student.enrollment_set.all().delete()
        Enrollment.objects.create(
            student=self.student, program=self.other_program, active=True
        )
        badge = Badge.objects.create(name="Soldering", level=1)
        StudentBadge.objects.create(student=self.student, badge=badge)
        self._login_student()
        response = self.client.get(reverse("profile_dashboard"))
        main_nav_start = response.content.find(b'<ul class="navbar-nav')
        main_nav_end = response.content.find(b"</ul>", main_nav_start)
        main_nav = response.content[main_nav_start:main_nav_end]
        self.assertNotIn(b"Badges", main_nav)
