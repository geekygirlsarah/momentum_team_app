from django.contrib.auth import get_user_model
from django.test import TestCase

from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, Student


class AlumniProfileUserSyncTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Local", subdomain="profile-sync-local"
        )
        self.foreign_organization = Organization.objects.create(
            name="Foreign", subdomain="profile-sync-foreign"
        )
        self.user = get_user_model().objects.create_user(username="alumni")
        self.student = Student.objects.create(
            organization=self.organization,
            user=self.user,
            legal_first_name="Student",
            last_name="Historical",
        )
        self.adult = Adult.objects.create(
            organization=self.organization,
            user=self.user,
            legal_first_name="Adult",
            preferred_first_name="Current",
            last_name="Alumni",
            is_alumni=True,
        )

    def test_graduation_preserves_active_account_and_uses_adult_name(self):
        self.student.graduated = True
        self.student.save()
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertEqual(
            (self.user.first_name, self.user.last_name), ("Current", "Alumni")
        )
        self.assertFalse(
            UserOrganizationMembership.objects.get(
                user=self.user, organization=self.organization, role="Student"
            ).is_active
        )
        self.assertTrue(
            UserOrganizationMembership.objects.get(
                user=self.user, organization=self.organization, role="Alumni"
            ).is_active
        )
        self.adult.save()
        self.student.save()
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertEqual(
            (self.user.first_name, self.user.last_name), ("Current", "Alumni")
        )

    def test_disabled_account_stays_disabled_after_either_profile_save(self):
        self.student.graduated = True
        self.student.save()
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
        self.adult.last_name = "Updated"
        self.adult.save()
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.student.save()
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual(
            (self.user.first_name, self.user.last_name), ("Current", "Updated")
        )

    def test_graduating_admin_disabled_account_does_not_activate_it(self):
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
        self.student.graduated = True
        self.student.save()
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual(
            (self.user.first_name, self.user.last_name), ("Current", "Alumni")
        )

    def test_creating_alumni_adult_after_graduation_does_not_reactivate_account(self):
        user = get_user_model().objects.create_user(username="already-graduated")
        Student.objects.create(
            organization=self.organization,
            user=user,
            legal_first_name="Student",
            last_name="Historical",
            graduated=True,
        )
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        Adult.objects.create(
            organization=self.organization,
            user=user,
            legal_first_name="Adult",
            last_name="Alumni",
            is_alumni=True,
        )
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertEqual((user.first_name, user.last_name), ("Adult", "Alumni"))

    def test_graduated_student_without_local_alumni_adult_is_deactivated(self):
        for is_alumni, organization in (
            (False, self.organization),
            (True, self.foreign_organization),
        ):
            with self.subTest(is_alumni=is_alumni, organization=organization.pk):
                Adult.objects.filter(pk=self.adult.pk).update(
                    is_alumni=is_alumni, organization=organization
                )
                get_user_model().objects.filter(pk=self.user.pk).update(is_active=True)
                self.student.user.refresh_from_db()
                self.student.graduated = True
                self.student.save()
                self.user.refresh_from_db()
                self.assertFalse(self.user.is_active)
