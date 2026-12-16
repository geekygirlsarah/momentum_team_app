from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from applications.models import Application
from organizations.models import Organization, UserOrganizationMembership
from programs.models import (
    Adult,
    BackgroundCheck,
    BackgroundCheckType,
    MentorAgreement,
    MentorAgreementAcceptance,
    MentorOnboardingApprovalConfirmation,
    MentorOnboardingStep,
    MentorOnboardingStepCompletion,
)


@override_settings(ALLOWED_HOSTS=["testserver", "gos.localhost", "other.localhost"])
class MentorOnboardingTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.organization = Organization.objects.get(slug="gos")
        self.other_organization = Organization.objects.create(
            name="Other Organization", slug="other"
        )
        BackgroundCheckType.objects.filter(organization=self.organization).update(
            is_active=False
        )
        self.lead = User.objects.create_user(username="onboarding-lead")
        UserOrganizationMembership.objects.get_or_create(
            user=self.lead, organization=self.organization, role="LeadMentor"
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.lead, organization=self.other_organization, role="LeadMentor"
        )
        self.mentor_user = User.objects.create_user(username="onboarding-mentor")
        UserOrganizationMembership.objects.get_or_create(
            user=self.mentor_user, organization=self.organization, role="Mentor"
        )
        self.mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
            is_mentor=True,
            user=self.mentor_user,
        )
        self.other_mentor_user = User.objects.create_user(
            username="other-onboarding-mentor"
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.other_mentor_user,
            organization=self.other_organization,
            role="Mentor",
        )
        self.other_mentor = Adult.objects.create(
            organization=self.other_organization,
            legal_first_name="Grace",
            last_name="Hopper",
            is_mentor=True,
            user=self.other_mentor_user,
        )
        self.client.force_login(self.lead)

    def create_step(self, **overrides):
        defaults = {
            "organization": self.organization,
            "title": "Read the mentor handbook",
            "description": "Read the current handbook.",
            "display_order": 1,
            "mentor_can_complete": True,
            "is_active": True,
        }
        defaults.update(overrides)
        return MentorOnboardingStep.objects.create(**defaults)

    def assert_denied(self, response):
        self.assertIn(
            response.status_code,
            (302, 403, 404),
            f"Unexpected response {response.status_code}: {getattr(response, 'url', None)!r}",
        )

    def test_profile_and_mentor_list_show_tracking_only_progress(self):
        self.create_step()
        Adult.objects.create(
            organization=self.organization,
            legal_first_name="Inactive",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=False,
        )

        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.status_code, 200)
        self.assertContains(profile, "Mentor onboarding")
        self.assertContains(profile, "Read the mentor handbook")
        self.assertEqual(profile.context["adult"].onboarding_total, 2)
        self.assertEqual(profile.context["adult"].onboarding_completed, 0)

        roster = self.client.get(reverse("mentor_list"))
        self.assertEqual(roster.status_code, 200)
        self.assertContains(roster, "0 of 2 complete")
        self.assertContains(roster, reverse("adult_detail", args=[self.mentor.pk]))
        self.assertContains(roster, "Onboarding")
        self.assertContains(
            roster,
            'aria-label="Incomplete: 0 of 2 onboarding steps"',
            count=2,
        )
        self.assertContains(roster, "bi-exclamation-circle-fill", count=2)

    def test_completed_onboarding_has_a_checkmark_in_the_roster(self):
        step = self.create_step()
        self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.mentor.pk, "step_pk": step.pk},
            ),
            {"completed": "true"},
        )
        self.client.post(
            reverse("mentor_onboarding_application_approval", args=[self.mentor.pk]),
            {"confirmed": "true"},
        )

        roster = self.client.get(reverse("mentor_list"))

        self.assertContains(roster, "2 of 2 complete")
        self.assertContains(roster, 'aria-label="Complete: 2 of 2 onboarding steps"')
        self.assertContains(roster, "bi-check-circle-fill")

    def test_mentor_roster_shows_only_the_mentors_own_onboarding(self):
        self.create_step()
        BackgroundCheckType.objects.create(
            organization=self.organization,
            name="Mentor clearance",
            applies_to_mentors=True,
            applies_to_lead_mentors=False,
        )
        another_mentor_user = get_user_model().objects.create_user(
            username="another-onboarding-mentor"
        )
        UserOrganizationMembership.objects.create(
            user=another_mentor_user,
            organization=self.organization,
            role="Mentor",
        )
        another_mentor = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Another",
            last_name="Mentor",
            is_mentor=True,
            user=another_mentor_user,
        )
        Adult.objects.create(
            organization=self.organization,
            legal_first_name="Inactive",
            last_name="Mentor",
            is_mentor=True,
            mentor_active=False,
        )

        self.client.force_login(self.mentor_user)
        roster = self.client.get(reverse("mentor_list"))

        self.assertEqual(roster.status_code, 200)
        self.assertContains(roster, "0 of 3 complete", count=1)
        self.assertContains(
            roster,
            'aria-label="Onboarding status unavailable"',
            count=2,
        )
        self.assertContains(roster, "BG Check Needed", count=1)
        self.assertNotContains(roster, "Clearances Needed")

        own_profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(own_profile.status_code, 200)
        self.assertTrue(own_profile.context["can_view_onboarding"])
        self.assertContains(own_profile, "Mentor onboarding")

        another_profile = self.client.get(
            reverse("adult_detail", args=[another_mentor.pk])
        )
        self.assert_denied(another_profile)

    def test_lead_role_in_another_organization_does_not_show_roster_progress(self):
        self.create_step()
        outside_lead = get_user_model().objects.create_user(
            username="outside-onboarding-lead"
        )
        UserOrganizationMembership.objects.create(
            user=outside_lead,
            organization=self.organization,
            role="Mentor",
        )
        UserOrganizationMembership.objects.create(
            user=outside_lead,
            organization=self.other_organization,
            role="LeadMentor",
        )

        self.client.force_login(outside_lead)
        roster = self.client.get(reverse("mentor_list"), HTTP_HOST="gos.localhost")

        self.assertEqual(roster.status_code, 200)
        self.assertNotContains(roster, "0 of 2 complete")
        self.assertNotContains(roster, "Clearances Needed")
        self.assertContains(
            roster,
            'aria-label="Onboarding status unavailable"',
        )

    def test_clearance_step_is_conditional_and_expires_with_its_record(self):
        check_type = BackgroundCheckType.objects.create(
            organization=self.organization,
            name="Mentor clearance",
            validity_years=5,
            applies_to_mentors=True,
            applies_to_lead_mentors=True,
        )
        check = BackgroundCheck.objects.create(
            organization=self.organization,
            adult=self.mentor,
            check_type=check_type,
            cleared=True,
            obtained_date=date(2019, 1, 1),
        )

        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.context["adult"].onboarding_total, 2)
        self.assertEqual(profile.context["adult"].onboarding_completed, 0)
        self.assertContains(profile, "Background clearances")

        check.obtained_date = date.today()
        check.save(update_fields=["obtained_date"])
        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.context["adult"].onboarding_completed, 1)

    def test_agreement_step_counts_only_active_agreements_and_acceptances(self):
        agreement = MentorAgreement.objects.create(
            organization=self.organization,
            slug="data-agreement",
            version=1,
            title="Mentor data agreement",
            effective_date=date.today(),
            is_active=True,
        )
        newer_agreement = MentorAgreement.objects.create(
            organization=self.organization,
            slug="data-agreement",
            version=2,
            title="Updated mentor data agreement",
            effective_date=date.today(),
            is_active=True,
        )

        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.context["adult"].onboarding_total, 2)
        self.assertEqual(profile.context["adult"].onboarding_completed, 0)
        self.assertContains(profile, "Organization agreements")

        MentorAgreementAcceptance.objects.create(
            organization=self.organization,
            adult=self.mentor,
            agreement=agreement,
        )
        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.context["adult"].onboarding_completed, 0)

        MentorAgreementAcceptance.objects.create(
            organization=self.organization,
            adult=self.mentor,
            agreement=newer_agreement,
        )
        profile = self.client.get(reverse("adult_detail", args=[self.mentor.pk]))
        self.assertEqual(profile.context["adult"].onboarding_completed, 1)

    def test_lead_can_confirm_legacy_application_approval_and_revoke_it(self):
        url = reverse("mentor_onboarding_application_approval", args=[self.mentor.pk])

        response = self.client.post(url, {"confirmed": "true"})
        self.assertEqual(response.status_code, 302)
        confirmation = MentorOnboardingApprovalConfirmation.objects.get(
            adult=self.mentor
        )
        self.assertEqual(confirmation.confirmed_by, self.lead)
        self.assertIsNotNone(confirmation.confirmed_at)

        self.client.post(url, {"confirmed": "false"})
        self.assertFalse(
            MentorOnboardingApprovalConfirmation.objects.filter(
                adult=self.mentor
            ).exists()
        )

    def test_mentor_can_complete_only_an_allowed_step_for_their_profile(self):
        step = self.create_step()
        self.client.force_login(self.mentor_user)
        url = reverse(
            "mentor_onboarding_step",
            kwargs={"pk": self.mentor.pk, "step_pk": step.pk},
        )

        response = self.client.post(url, {"completed": "true"})
        self.assertEqual(response.status_code, 302)
        completion = MentorOnboardingStepCompletion.objects.get(
            adult=self.mentor, step=step
        )
        self.assertEqual(completion.completed_by, self.mentor_user)
        self.assertIsNotNone(completion.completed_at)

        response = self.client.post(url, {"completed": "false"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            MentorOnboardingStepCompletion.objects.filter(
                adult=self.mentor, step=step
            ).exists()
        )

        response = self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.other_mentor.pk, "step_pk": step.pk},
            ),
            {"completed": "true"},
        )
        self.assert_denied(response)

    def test_mentor_cannot_complete_a_lead_only_step(self):
        step = self.create_step(mentor_can_complete=False)
        response = self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.mentor.pk, "step_pk": step.pk},
            ),
            {"completed": "true"},
        )
        self.assertEqual(response.status_code, 302)
        completion = MentorOnboardingStepCompletion.objects.get(
            adult=self.mentor, step=step
        )
        self.assertEqual(completion.completed_by, self.lead)

        self.client.force_login(self.mentor_user)
        response = self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.mentor.pk, "step_pk": step.pk},
            ),
            {"completed": "false"},
        )

        self.assert_denied(response)
        self.assertTrue(
            MentorOnboardingStepCompletion.objects.filter(
                adult=self.mentor, step=step, completed_by=self.lead
            ).exists()
        )

    def test_foreign_organization_cannot_read_or_manage_onboarding(self):
        step = self.create_step()
        response = self.client.get(
            reverse("adult_detail", args=[self.other_mentor.pk]),
            HTTP_HOST="gos.localhost",
        )
        self.assert_denied(response)

        response = self.client.post(
            reverse(
                "mentor_onboarding_step",
                kwargs={"pk": self.other_mentor.pk, "step_pk": step.pk},
            ),
            {"completed": "true"},
            HTTP_HOST="gos.localhost",
        )
        self.assert_denied(response)

    def test_lead_can_configure_steps_for_their_organization_only(self):
        response = self.client.post(
            reverse("portal_onboarding_steps"),
            {
                "action": "add_step",
                "title": "Get an organization email",
                "description": "Request an account.",
                "display_order": "2",
                "mentor_can_complete": "on",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        step = MentorOnboardingStep.objects.get(title="Get an organization email")
        self.assertEqual(step.organization, self.organization)

        other_settings = self.client.get(
            reverse("portal_settings"),
            {"tab": "onboarding"},
            HTTP_HOST="other.localhost",
        )
        self.assertEqual(other_settings.status_code, 200)
        self.assertEqual(
            other_settings.context["organization"], self.other_organization
        )

        response = self.client.post(
            reverse("portal_onboarding_steps"),
            {"action": "toggle_step", "step_id": step.pk},
            HTTP_HOST="other.localhost",
        )
        self.assert_denied(response)
        step.refresh_from_db()
        self.assertTrue(step.is_active)

    def test_application_approval_confirmation_is_not_available_for_linked_application(
        self,
    ):
        application = Application.objects.create(
            organization=self.organization,
            applicant_type=Application.Type.MENTOR,
            email="ada@example.org",
            status=Application.Status.CONVERTED,
            converted_mentor_adult=self.mentor,
        )
        url = reverse("mentor_onboarding_application_approval", args=[self.mentor.pk])

        response = self.client.post(url, {"confirmed": "true"})

        self.assert_denied(response)
        self.assertFalse(
            MentorOnboardingApprovalConfirmation.objects.filter(
                adult=self.mentor
            ).exists()
        )
        self.assertEqual(application.converted_mentor_adult, self.mentor)

    def test_only_mentor_applications_can_link_mentor_profiles(self):
        application = Application(
            organization=self.organization,
            applicant_type=Application.Type.STUDENT,
            email="ada@example.org",
            converted_mentor_adult=self.mentor,
        )

        with self.assertRaises(ValidationError):
            application.save()
