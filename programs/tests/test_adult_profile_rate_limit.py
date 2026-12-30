import logging
import time
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse

from audit.events import AuditEvent
from audit.models import AuditLog
from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Program,
    RolePermission,
    Student,
)
from programs.utils.profile_rate_limit import check_profile_rate_limit


@override_settings(
    ALLOWED_HOSTS=["testserver", ".localhost"],
    MOMENTUM_ROOT_DOMAIN="localhost",
    TESTING=True,
    PROFILE_RATE_LIMIT_ENABLED=True,
    PROFILE_RATE_LIMIT_COUNT=2,
    PROFILE_RATE_LIMIT_WINDOW_SECONDS=60,
)
class AdultProfileRateLimitTests(TestCase):
    def setUp(self):
        caches["security"].clear()
        self.organization = Organization.objects.get(slug="gos")
        organization_settings = dict(self.organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        self.organization.settings = organization_settings
        self.organization.save(update_fields=["settings"])
        self.mentor = self.create_user("mentor", "Mentor")
        RolePermission.objects.update_or_create(
            organization=self.organization,
            role="Mentor",
            section="adult_info",
            defaults={"can_read": True},
        )
        program = Program.objects.create(
            organization=self.organization, name="Active program", active=True
        )
        self.student = Student.objects.create(
            organization=self.organization, legal_first_name="Student", last_name="Test"
        )
        Enrollment.objects.create(
            organization=self.organization, student=self.student, program=program
        )
        self.adults = []
        for index in range(3):
            adult = Adult.objects.create(
                organization=self.organization,
                legal_first_name=f"Parent{index}",
                last_name="Test",
                is_parent=True,
            )
            AdultStudentRelationship.objects.create(
                organization=self.organization, adult=adult, student=self.student
            )
            self.adults.append(adult)
        self._login_as(self.mentor, self.organization)

    def create_user(self, username, role, *, is_superuser=False, organization=None):
        organization = organization or self.organization
        user = User.objects.create_user(
            username=username,
            is_superuser=is_superuser,
            email=f"{username}@example.com",
        )
        if not is_superuser:
            group, _ = Group.objects.get_or_create(name=role)
            user.groups.add(group)
            UserOrganizationMembership.objects.create(
                user=user, organization=organization, role=role, is_active=True
            )
        return user

    def _login_as(self, user, organization=None, host=None, platform=False):
        if platform:
            scoped_login(self.client, user, platform=True, host="localhost")
            return
        organization = organization or self.organization
        organization_settings = dict(organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.com"
        )
        organization.settings = organization_settings
        organization.save(update_fields=["settings"])
        scoped_login(
            self.client,
            user,
            organization=organization,
            host=host,
            login_email=user.email,
        )

    def get_adult(self, adult, **kwargs):
        return self.client.get(reverse("adult_detail", args=[adult.pk]), **kwargs)

    def test_limit_returns_cooldown_and_only_successful_views_are_audited(self):
        for adult in self.adults[:2]:
            self.assertEqual(self.get_adult(adult).status_code, 200)
        with self.assertLogs(
            "programs.utils.profile_rate_limit", level=logging.WARNING
        ) as captured:
            response = self.get_adult(self.adults[2])
        self.assertEqual(response.status_code, 429)
        self.assertGreaterEqual(int(response["Retry-After"]), 1)
        self.assertLessEqual(int(response["Retry-After"]), 60)
        self.assertContains(response, "adult directory", status_code=429)
        self.assertContains(response, "wait", status_code=429)
        self.assertContains(response, "approved in-portal workflow", status_code=429)
        self.assertTrue(any("adult" in line.lower() for line in captured.output))
        self.assertEqual(
            AuditLog.objects.filter(
                event=AuditEvent.SENSITIVE_DATA_VIEW,
                actor=self.mentor,
                resource_type="Adult",
            ).count(),
            2,
        )

    def test_student_and_adult_budgets_are_independent(self):
        student_url = reverse("student_detail", args=[self.student.pk])
        self.assertEqual(self.client.get(student_url).status_code, 200)
        self.assertEqual(self.client.get(student_url).status_code, 200)
        self.assertEqual(self.get_adult(self.adults[0]).status_code, 200)
        self.assertEqual(self.get_adult(self.adults[1]).status_code, 200)
        self.assertEqual(self.get_adult(self.adults[2]).status_code, 429)
        self.assertEqual(self.client.get(student_url).status_code, 429)

    def test_organization_profile_limit_overrides_platform_default(self):
        self.organization.set_setting("profile_rate_limit_count", 5)
        self.organization.set_setting("profile_rate_limit_window_seconds", 120)
        adults = list(self.adults)
        for index in range(3):
            adult = Adult.objects.create(
                organization=self.organization,
                legal_first_name=f"ExtraParent{index}",
                last_name="Test",
                is_parent=True,
            )
            AdultStudentRelationship.objects.create(
                organization=self.organization,
                adult=adult,
                student=self.student,
            )
            adults.append(adult)

        responses = [self.get_adult(adult) for adult in adults[:5]]

        self.assertEqual([response.status_code for response in responses], [200] * 5)
        with self.assertLogs(
            "programs.utils.profile_rate_limit", level=logging.WARNING
        ):
            response = self.get_adult(adults[5])
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 60)
        self.assertLessEqual(int(response["Retry-After"]), 120)

    def test_denied_and_foreign_adults_do_not_consume_budget(self):
        foreign_org = Organization.objects.create(name="Foreign", slug="foreign")
        foreign = Adult.objects.create(
            organization=foreign_org, legal_first_name="Foreign", last_name="Adult"
        )
        denied = Adult.objects.create(
            organization=self.organization, legal_first_name="Denied", last_name="Adult"
        )
        for adult in (foreign, denied):
            response = self.get_adult(adult)
            self.assertEqual(response.status_code, 302)
            self.assertNotContains(response, adult.legal_first_name, status_code=302)
        self.assertEqual(self.get_adult(self.adults[0]).status_code, 200)
        self.assertEqual(self.get_adult(self.adults[1]).status_code, 200)
        self.assertEqual(self.get_adult(self.adults[2]).status_code, 429)
        self.assertEqual(self.get_adult(foreign).status_code, 302)

    def test_lead_mentor_and_superuser_are_exempt(self):
        lead = self.create_user("lead", "LeadMentor")
        self._login_as(lead, self.organization)
        self.assertEqual(
            [self.get_adult(adult).status_code for adult in self.adults],
            [200, 200, 200],
        )

        platform_admin = self.create_user("admin", "LeadMentor", is_superuser=True)
        self._login_as(platform_admin, platform=True)
        response = self.get_adult(self.adults[0], HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    @override_settings(PROFILE_RATE_LIMIT_ENABLED=False)
    def test_disabled_limiter_allows_requests(self):
        self.assertEqual(
            [self.get_adult(adult).status_code for adult in self.adults],
            [200, 200, 200],
        )

    def test_cache_failure_is_unavailable_without_audit(self):
        with patch.object(
            caches["security"],
            "add",
            side_effect=RuntimeError("cache unavailable"),
        ):
            response = self.get_adult(self.adults[0])
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "temporarily unavailable", status_code=503)
        self.assertContains(
            response, "Profile access is temporarily unavailable", status_code=503
        )
        self.assertNotContains(response, "Adult profile", status_code=503)
        self.assertFalse(
            AuditLog.objects.filter(
                event=AuditEvent.SENSITIVE_DATA_VIEW,
                actor=self.mentor,
                resource_type="Adult",
            ).exists()
        )

    def test_other_mentors_have_independent_budgets(self):
        for adult in self.adults[:2]:
            self.assertEqual(self.get_adult(adult).status_code, 200)
        other = self.create_user("other", "Mentor")
        self._login_as(other, self.organization)
        self.assertEqual(self.get_adult(self.adults[0]).status_code, 200)

    def test_rate_limit_service_separates_same_user_budgets_by_organization(self):
        other_org = Organization.objects.create(
            name="Other", slug="adult-throttle-other", subdomain="adult-throttle-other"
        )
        for _ in range(2):
            allowed, retry_after = check_profile_rate_limit(
                self.mentor.pk,
                self.organization.pk,
                profile_type="adult",
                organization=self.organization,
            )
            self.assertTrue(allowed)
            self.assertEqual(retry_after, 0)
        allowed, _ = check_profile_rate_limit(
            self.mentor.pk,
            self.organization.pk,
            profile_type="adult",
            organization=self.organization,
        )
        self.assertFalse(allowed)

        other_allowed, other_retry_after = check_profile_rate_limit(
            self.mentor.pk,
            other_org.pk,
            profile_type="adult",
            organization=other_org,
        )
        self.assertTrue(other_allowed)
        self.assertEqual(other_retry_after, 0)

    def test_parent_own_profile_is_not_throttled(self):
        parent = self.create_user("parent", "Parent")
        self.adults[0].user = parent
        self.adults[0].save(update_fields=["user"])
        self._login_as(parent, self.organization)
        self.assertEqual(
            [self.get_adult(self.adults[0]).status_code for _ in range(3)],
            [200, 200, 200],
        )

    @override_settings(
        PROFILE_RATE_LIMIT_COUNT=1,
        PROFILE_RATE_LIMIT_WINDOW_SECONDS=1,
    )
    def test_expired_adult_slot_reopens(self):
        self.assertEqual(self.get_adult(self.adults[0]).status_code, 200)
        self.assertEqual(self.get_adult(self.adults[1]).status_code, 429)
        time.sleep(1.1)
        self.assertEqual(self.get_adult(self.adults[1]).status_code, 200)
